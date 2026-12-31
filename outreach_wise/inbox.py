"""Inbox polling: detects replies, bounces, unsubscribes and auto-replies, and stops sequences.

A message counts as related to a lead when it is in a thread we started (Gmail thread, or an
In-Reply-To / References header naming one of our Message-IDs), or comes from a lead's address.
Unrelated mail is only remembered by id (no content is stored).

Gmail inboxes are read through the Gmail API; SMTP/IMAP inboxes over IMAP (see transports/).
"""

import html
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr

from . import db, tracking, transports
from .config import Config
from .google import Google
from .security import decrypt
from .text import fold

BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@", "mail-daemon@")
BOUNCE_SUBJECTS = (
    "delivery status notification",
    "undeliverable",
    "undelivered mail",
    "mail delivery failed",
    "delivery failure",
    "returned mail",
    "failure notice",
    "message not delivered",
)
AUTO_REPLY_SUBJECTS = (
    "automatic reply",
    "auto-reply",
    "autoreply",
    "auto reply",
    "out of office",
    "out of the office",
    "away from the office",
    "on vacation",
    "otomatik yanıt",
)
UNSUBSCRIBE = re.compile(
    r"\b(unsubscribe|remove me|opt[ -]?out|stop (emailing|contacting|sending)|take me off|do not (email|contact))\b",
    re.IGNORECASE,
)
# Turkish asks, matched on folded text (text.fold: "çıkarın" -> "cikarin"), so replies typed
# without Turkish letters count too. Only requests and wishes match, never their negations
# ("çıkarmayın", "çıkmak istemiyorum") or a creator's "abonelikten çıkanlar" (unsubscribed viewers).
_WANT = r"ist(?:iyoru[mz]|eri[mz])"  # istiyorum, istiyoruz, isterim, isteriz
_CAN = r"(?:\s*mi\w*|siniz|seniz)"  # çıkarabilir misiniz, çıkarabilirsiniz, çıkarabilirseniz
_REMOVE = rf"""(?:
      cik(?:mak\s+{_WANT}|iyoru[mz]|is\s+yap(?:mak\s+{_WANT}|in(?:iz)?))?
    | (?:cikart?|kaldir)(?:in(?:iz)?|ir\s*mi\w*|abilir{_CAN}|irsaniz|manizi|ilma(?:mi|sini)|ilmak\s+{_WANT})?
    | sil(?:in(?:iz)?|er\s*mi\w*|ebilir{_CAN}|erseniz|menizi|inme(?:mi|sini)|inmek\s+{_WANT})?
    )\b(?!\s+istem)"""
UNSUBSCRIBE_TR = re.compile(
    rf"""\b(?:
      # (beni) (mail) listenizden çıkarın / silin / kaldırın, abonelikten çık(mak istiyorum)
      (?:abonelikten|liste(?:den|nden|nizden|lerden|lerinizden)|bulten(?:den|inden|inizden)
        |(?:e[-\s]?posta|e-?mail|mail|gonderim|dagitim)\s+listesinden)
      (?:\s+\S+){{0,2}}?\s+{_REMOVE}
    | (?:beni|bizi)\s+(?:lutfen\s+)?{_REMOVE}
      # bana e-posta göndermeyin, mail atmayın, maillerinizi göndermeyi bırakın, e-posta almak istemiyorum
    | (?:e[-\s]?posta|e-?mail|mail|ileti|mesaj)(?:l[ae]r\w*)?\s+(?:\S+\s+)?
      (?:(?:gonder|at|yolla)m[ae](?:yin(?:iz)?\b|yi\s+(?:birak|kes|durdur))|almak\s+istem(?:iyoru[mz]|em)\b)
      # bir daha yazmayın, artık göndermeyin
    | (?:bir\s+daha|artik)\s+(?:bana\s+|bize\s+)?(?:gonder|at|yolla|yaz)m[ae]yin(?:iz)?\b
      # benimle iletişime geçmeyin
    | (?:benimle|bizimle|bir\s+daha|artik|lutfen)\s+(?:\S+\s+)?(?:iletisime|irtibata)\s+gecmeyin(?:iz)?\b
      # aboneliğimi iptal edin
    | aboneligimi\s+(?:\S+\s+)?iptal\s+
      (?:edin(?:iz)?|eder\s*mi\w*|edebilir{_CAN}|ederseniz|etmenizi|etmek\s+{_WANT})\b(?!\s+istem)
    )""",
    re.IGNORECASE | re.VERBOSE,
)
# Where quoted history starts in a reply; our own footer must not trigger an unsubscribe.
# Turkish clients write "… tarihinde … yazdı:", "Kimden: … Gönderildi:" and "-----Özgün İleti-----".
QUOTE_START = re.compile(
    r"\bOn .{0,200}?wrote:|-----\s*Original Message|\bFrom: .{0,100}\bSent: |^>"
    r"|\btarihinde .{0,200}?yazdı:|-----\s*(?:Özgün|Orijinal) (?:İleti|Mesaj)|\bKimden: .{0,100}\bGönderildi: ",
    re.S | re.M,
)
EMAIL_IN_TEXT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
OUTCOME_STATUS = {"reply": "replied", "unsubscribe": "unsubscribed", "bounce": "bounced"}


def sender_of(message: dict) -> str:
    return parseaddr(message["headers"].get("from", ""))[1].lower()


def asks_to_unsubscribe(text: str) -> bool:
    text = fold(text)
    return bool(UNSUBSCRIBE.search(text) or UNSUBSCRIBE_TR.search(text))


def own_text(snippet: str, own_email: str = "") -> str:
    """The reply's own words, without quoted history. The quote header names our address in
    every language ("On … <me@x> wrote:", "<me@x>, 12 Kas 2026 … yazdı:"), so cut there too."""
    cut = len(snippet)
    match = QUOTE_START.search(snippet)
    if match:
        cut = match.start()
    if own_email:
        position = snippet.lower().find(own_email.lower())
        if position != -1:
            cut = min(cut, position)
    return snippet[:cut]


def classify(message: dict, own_email: str = "") -> str:
    headers = message["headers"]
    sender = sender_of(message)
    subject = headers.get("subject", "").strip().lower()
    if message.get("bounced"):  # a parsed delivery report naming a permanently failed address
        return "bounce"
    if message.get("temporary_failure"):  # "mailbox full, still trying": not a bounce yet
        return "auto_reply"
    if sender.startswith(BOUNCE_SENDERS) or subject.startswith(BOUNCE_SUBJECTS):
        return "bounce"
    automatic = (
        headers.get("auto-submitted", "no").strip().lower() != "no"
        or "x-autoreply" in headers
        or "x-autorespond" in headers
        or headers.get("precedence", "").strip().lower() == "auto_reply"
    )
    if automatic or subject.startswith(AUTO_REPLY_SUBJECTS):
        return "auto_reply"
    if asks_to_unsubscribe(subject) or asks_to_unsubscribe(
        own_text(html.unescape(message["snippet"]), own_email)
    ):
        return "unsubscribe"
    return "reply"


def handle(conn: sqlite3.Connection, account: sqlite3.Row, message: dict, moment: datetime) -> str:
    """Classify one inbound message, record it, and apply its effect. Returns its kind."""
    sender = sender_of(message)
    match = conn.execute(
        "SELECT enrollment_id, lead_id FROM messages WHERE gmail_thread_id = ? AND account_id = ?"
        " AND mode = 'live' ORDER BY id DESC LIMIT 1",
        (message["thread_id"], account["id"]),
    ).fetchone()
    references = message.get("references") or []
    if not match and references:
        # A reply quoting one of our Message-IDs (how IMAP mail is threaded).
        match = conn.execute(
            f"SELECT enrollment_id, lead_id, gmail_thread_id FROM messages WHERE account_id = ? AND mode = 'live'"
            f" AND rfc_message_id IN ({','.join('?' * len(references))}) ORDER BY id DESC LIMIT 1",
            (account["id"], *references),
        ).fetchone()
        if match:
            message = {**message, "thread_id": match["gmail_thread_id"]}
    lead_id = match["lead_id"] if match else None
    enrollment_id = match["enrollment_id"] if match else None
    kind = classify(message, account["email"])
    snippet = html.unescape(message["snippet"])

    if lead_id is None:
        # Not in one of our threads: match by the sender (or, for bounces, the failed address).
        if kind == "bounce":
            candidates = message.get("bounced") or EMAIL_IN_TEXT.findall(snippet)
        else:
            candidates = [sender]
        for email in candidates:
            row = conn.execute("SELECT id FROM leads WHERE email = ?", (email.lower(),)).fetchone()
            if row:
                lead_id = row["id"]
                break
        if lead_id is not None:
            latest = conn.execute(
                "SELECT enrollment_id FROM messages WHERE lead_id = ? AND mode = 'live' ORDER BY id DESC LIMIT 1",
                (lead_id,),
            ).fetchone()
            enrollment_id = latest["enrollment_id"] if latest else None
    if lead_id is None:
        kind = "ignored"

    received = datetime.fromtimestamp(message["internal_date"], UTC) if message["internal_date"] else moment
    related = kind != "ignored"
    conn.execute(
        "INSERT OR IGNORE INTO inbound (gmail_id, account_id, thread_id, kind, from_email, subject, snippet,"
        " lead_id, enrollment_id, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            message["id"],
            account["id"],
            message["thread_id"] if related else None,
            kind,
            sender if related else None,
            message["headers"].get("subject") if related else None,
            snippet if related else None,
            lead_id,
            enrollment_id,
            db.iso(received),
        ),
    )
    if kind in OUTCOME_STATUS:
        apply_outcome(conn, lead_id, kind, received, enrollment_id, snippet)
    elif kind == "auto_reply":
        db.log_event(
            conn,
            "auto_reply",
            f"Auto-reply from {sender} (sequence continues)",
            lead_id=lead_id,
            account_id=account["id"],
        )
    return kind


def apply_outcome(
    conn: sqlite3.Connection,
    lead_id: int,
    kind: str,
    at: datetime,
    enrollment_id: int | None = None,
    note: str = "",
) -> None:
    """A reply, unsubscribe or bounce: stop every active sequence for this lead."""
    status = OUTCOME_STATUS[kind]
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    stamp = db.iso(at)
    if not (lead["status"] == "unsubscribed" and kind == "reply"):
        conn.execute("UPDATE leads SET status = ?, updated_at = ? WHERE id = ?", (status, stamp, lead_id))
        tracking.refresh(conn, lead_id)
    if enrollment_id:
        # The sequence that got the reply counts it, even if it had already finished.
        conn.execute(
            "UPDATE enrollments SET status = ?, stop_reason = ?, updated_at = ?"
            " WHERE id = ? AND status IN ('active', 'completed')",
            (status, kind, stamp, enrollment_id),
        )
    conn.execute(
        "UPDATE enrollments SET status = ?, stop_reason = ?, updated_at = ? WHERE lead_id = ? AND status = 'active'",
        (status, kind, stamp, lead_id),
    )
    if kind in ("reply", "bounce") and enrollment_id:
        # Attribute it to the last email sent before it (per-step / A/B stats, the Emails page).
        column = "replied_at" if kind == "reply" else "bounced_at"
        conn.execute(
            f"""
            UPDATE messages SET {column} = ? WHERE id = (
                SELECT id FROM messages WHERE enrollment_id = ? AND mode = 'live' AND status = 'sent'
                ORDER BY sent_at <= ? DESC, sent_at DESC, id DESC LIMIT 1
            ) AND {column} IS NULL
            """,
            (stamp, enrollment_id, stamp),
        )
    if kind in ("unsubscribe", "bounce"):
        db.suppress(conn, lead["email"], status)
    labels = {"reply": "Reply from", "unsubscribe": "Unsubscribe from", "bounce": "Bounce for"}
    text = f"{labels[kind]} {lead['email']}" + (f": “{note[:140]}”" if note and kind != "bounce" else "")
    db.log_event(conn, kind, text, lead_id=lead_id, level="info" if kind == "reply" else "warning")


def disable_account(conn: sqlite3.Connection, account: sqlite3.Row, error: Exception) -> None:
    conn.execute("UPDATE accounts SET enabled = 0, last_error = ? WHERE id = ?", (str(error), account["id"]))
    db.log_event(
        conn,
        "account",
        f"Inbox {account['email']} paused: {error}. Reconnect it in Settings.",
        level="error",
        account_id=account["id"],
    )
    conn.commit()


def _known(conn: sqlite3.Connection, ids: list[str]) -> set[str]:
    known = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        rows = conn.execute(
            f"SELECT gmail_id FROM inbound WHERE gmail_id IN ({','.join('?' * len(chunk))})", chunk
        )
        known.update(row[0] for row in rows)
    return known


def poll(
    conn: sqlite3.Connection,
    cfg: Config,
    google: Google,
    account: sqlite3.Row,
    moment: datetime | None = None,
) -> Counter:
    """Look at everything that arrived since the last poll (with 1h overlap; ids are deduplicated)."""
    moment = moment or db.now()
    if transports.reads_imap(account):
        return _poll_imap(conn, cfg, account, moment)
    refresh = decrypt(cfg.secret_key, account["refresh_token"])
    since = db.parse(account["inbox_checked_at"] or account["created_at"]) - timedelta(hours=1)
    listed = google.list_messages(refresh, f"-from:me after:{int(since.timestamp())}")
    known = _known(conn, [m["id"] for m in listed])
    counts: Counter = Counter()
    for item in reversed(listed):  # oldest first
        if item["id"] in known:
            continue
        counts[handle(conn, account, google.message(refresh, item["id"]), moment)] += 1
        conn.commit()
    conn.execute(
        "UPDATE accounts SET inbox_checked_at = ?, last_error = NULL WHERE id = ?",
        (db.iso(moment), account["id"]),
    )
    conn.commit()
    return counts


def _poll_imap(conn: sqlite3.Connection, cfg: Config, account: sqlite3.Row, moment: datetime) -> Counter:
    """IMAP: new messages by UID since the last poll (state kept in kv), first poll by date."""
    transport = transports.for_account(account, cfg.secret_key, None)
    key = f"imap_state:{account['id']}"
    since = db.parse(account["inbox_checked_at"] or account["created_at"]) - timedelta(days=1)
    messages, state = transport.fetch_new(db.get_kv(conn, key), since)
    own = account["email"].lower()
    messages = [m for m in messages if sender_of(m) != own]
    known = _known(conn, [m["id"] for m in messages])
    counts: Counter = Counter()
    for message in messages:
        if message["id"] in known:
            continue
        counts[handle(conn, account, message, moment)] += 1
        conn.commit()
    db.set_kv(conn, key, state)
    conn.execute(
        "UPDATE accounts SET inbox_checked_at = ?, last_error = NULL WHERE id = ?",
        (db.iso(moment), account["id"]),
    )
    conn.commit()
    return counts


def check_thread(
    conn: sqlite3.Connection, cfg: Config, google: Google, account: sqlite3.Row, enrollment: sqlite3.Row
) -> bool:
    """Process any new messages in this enrollment's thread. True if the sequence must stop."""
    if transports.reads_imap(account):
        # IMAP has no thread lookup; an incremental poll of the inbox is just as cheap.
        _poll_imap(conn, cfg, account, db.now())
        status = conn.execute("SELECT status FROM enrollments WHERE id = ?", (enrollment["id"],)).fetchone()
        return status["status"] != "active"
    refresh = decrypt(cfg.secret_key, account["refresh_token"])
    messages = [
        m for m in google.thread(refresh, enrollment["thread_id"]) if sender_of(m) != account["email"]
    ]
    known = _known(conn, [m["id"] for m in messages])
    for message in messages:
        if message["id"] not in known:
            handle(conn, account, message, db.now())
    conn.commit()
    status = conn.execute("SELECT status FROM enrollments WHERE id = ?", (enrollment["id"],)).fetchone()[
        "status"
    ]
    return status != "active"
