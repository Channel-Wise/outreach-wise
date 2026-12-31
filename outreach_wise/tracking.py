"""Keeps a sheet's own tracking columns and what Outreach Wise did in step, both ways.

Many outreach sheets carry columns such as "Email sent" (TRUE/FALSE), "Status" ("Not
contacted"), "First contacted" or "Touches". They are imported like any other column.

- Out: refresh() / apply() bring them up to date after a send or a reply. Values only ever move
  forward: a TRUE, a later status or a higher count from the sheet is never undone, and wording
  we don't know is left alone. The sheet itself isn't written to.
- In: a lead the sheet marks as contacted is a contacted lead (sheet_status(), mark_from_sheet()),
  whoever wrote the mark, so it never gets a first email from automatic or normal enrollment.
"""

import json
import sqlite3
from datetime import date, datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from . import db

FLAGS = ("email_sent", "second_email_sent", "replied")
DATES = ("first_contacted", "last_contacted")
COLUMNS = (*FLAGS, *DATES, "touches", "status")

# "no" value -> its "yes", keeping the sheet's own style
_YES = {"FALSE": "TRUE", "False": "True", "false": "true", "NO": "YES", "No": "Yes", "no": "yes", "0": "1"}
_NOTHING = {"", "false", "no", "n", "0", "-", "none", "never", "n/a"}
_STATUS_RANK = {"not contacted": 0, "contacted": 1, "email sent": 1, "second email sent": 2, "replied": 3}
_STATUS_LABEL = {1: "Email sent", 2: "Second email sent", 3: "Replied"}
_CONTACTED = {
    *(status for status, rank in _STATUS_RANK.items() if rank),
    *("clicked link", "followed up", "bounced", "unsubscribed", "meeting booked", "ended"),
}
_DATE_FORMATS = ("%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y")


class Progress(NamedTuple):
    sent: int = 0  # real emails sent
    replied: bool = False
    first: date | None = None  # days of the first and last email, in the sending time zone
    last: date | None = None


# --- what Outreach Wise did -> the columns -----------------------------------------------------


def progress(conn: sqlite3.Connection, lead_id: int | None = None) -> dict[int, Progress]:
    """lead id -> Progress, for leads that got a real email or replied."""
    only = " WHERE l.id = ?" if lead_id is not None else ""
    rows = conn.execute(
        "SELECT l.id, COUNT(m.id) AS sent, l.status = 'replied' AS replied,"
        " MIN(m.sent_at) AS first, MAX(m.sent_at) AS last FROM leads l"
        " LEFT JOIN messages m ON m.lead_id = l.id AND m.mode = 'live' AND m.status = 'sent'"
        f"{only} GROUP BY l.id HAVING sent > 0 OR replied",
        (lead_id,) if lead_id is not None else (),
    ).fetchall()
    tz = ZoneInfo(db.get_settings(conn)["timezone"])

    def day(stamp: str | None) -> date | None:
        return db.parse(stamp).astimezone(tz).date() if stamp else None

    return {r["id"]: Progress(r["sent"], bool(r["replied"]), day(r["first"]), day(r["last"])) for r in rows}


def known_columns(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """The tracking columns that any lead has, with the values in use. Blank cells aren't stored,
    so a lead that lacks one of these has an empty cell, which can be filled."""
    marks = ",".join("?" * len(COLUMNS))
    found: dict[str, set[str]] = {}
    for key, value in conn.execute(
        f"SELECT DISTINCT j.key, j.value FROM leads l, json_each(l.fields) j WHERE j.key IN ({marks})",
        COLUMNS,
    ):
        found.setdefault(key, set()).add(str(value))
    return found


def _parse_day(value: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(value.strip(), fmt).date()
    except ValueError:
        return None


def _date_format(values: set[str]) -> str | None:
    """The format most of the values are written in (day first when it can't be told)."""
    best = max(_DATE_FORMATS, key=lambda fmt: sum(_parse_day(v, fmt) is not None for v in values))
    return best if any(_parse_day(v, best) for v in values) else None


def apply(fields: dict, done: Progress, columns: dict[str, set[str]]) -> dict:
    """`fields` with its tracking columns brought up to date. Only `columns` (from
    known_columns) are filled in when blank; a column nobody has is never invented."""
    out = dict(fields)

    for key, yes in zip(FLAGS, (done.sent >= 1, done.sent >= 2, done.replied), strict=True):
        if not yes:
            continue
        if key in out:
            out[key] = _YES.get(out[key], out[key])
        elif key in columns:
            styles = sorted({_YES.get(v, v) for v in columns[key]} & set(_YES.values()))
            out[key] = styles[0] if styles else "TRUE"

    if done.sent:
        dates = columns.get("first_contacted", set()) | columns.get("last_contacted", set())
        fmt = _date_format(dates) if dates else None
        for key, day, pick in (("first_contacted", done.first, min), ("last_contacted", done.last, max)):
            if key not in columns or not fmt or not day:
                continue
            old = _parse_day(out[key], fmt) if key in out else day
            if old and (key not in out or pick(old, day) != old):
                out[key] = pick(old, day).strftime(fmt)
        touches = str(out.get("touches", "0")).strip()
        if "touches" in columns and touches.isdecimal() and int(touches) < done.sent:
            out["touches"] = str(done.sent)

    rank = 3 if done.replied else min(done.sent, 2)
    if "status" in out:
        current = _STATUS_RANK.get(str(out["status"]).strip().lower())
    else:
        ours = any(v.strip().lower() in _STATUS_RANK for v in columns.get("status", ()))
        current = 0 if ours else None
    if current is not None and rank > current:
        out["status"] = _STATUS_LABEL[rank]
    return out


def refresh(conn: sqlite3.Connection, lead_id: int | None = None) -> None:
    """Update the stored columns of one lead, or of every lead that was emailed or replied."""
    todo = progress(conn, lead_id)
    columns = known_columns(conn) if todo else {}
    if not columns:
        return
    for id_, done in todo.items():
        old = json.loads(conn.execute("SELECT fields FROM leads WHERE id = ?", (id_,)).fetchone()[0])
        new = apply(old, done, columns)
        if new != old:
            conn.execute(
                "UPDATE leads SET fields = ? WHERE id = ?",
                (json.dumps(new, ensure_ascii=False, sort_keys=True), id_),
            )


# --- the columns -> lead status ------------------------------------------------------------------


def sheet_status(fields: dict) -> str:
    """The lead status that the tracking columns imply: new, contacted or replied."""

    def marked(key: str) -> bool:
        return str(fields.get(key, "")).strip().lower() not in _NOTHING

    status = str(fields.get("status", "")).strip().lower()
    if marked("replied") or status == "replied":
        return "replied"
    if status in _CONTACTED or any(marked(k) for k in ("email_sent", "second_email_sent", *DATES, "touches")):
        return "contacted"
    return "new"


def mark_from_sheet(conn: sqlite3.Connection) -> int:
    """New leads whose columns say they were contacted get that status, and
    leave any sequence that hasn't emailed them yet. A sequence that has keeps going, and so does
    one that a contacted lead was deliberately added to (that lead isn't new). Returns the count."""
    stamp = db.iso(db.now())
    marked = 0
    left: dict[int, int] = {}
    for row in conn.execute("SELECT id, fields FROM leads WHERE status = 'new'").fetchall():
        status = sheet_status(json.loads(row["fields"]))
        if status == "new":
            continue
        conn.execute("UPDATE leads SET status = ?, updated_at = ? WHERE id = ?", (status, stamp, row["id"]))
        marked += 1
        # Removed rather than stopped: going live restarts stopped enrollments.
        for enrollment in conn.execute(
            "SELECT id, campaign_id FROM enrollments e WHERE lead_id = ? AND NOT EXISTS (SELECT 1 FROM messages m"
            " WHERE m.enrollment_id = e.id AND m.mode = 'live' AND m.status IN ('sending', 'sent', 'unknown'))",
            (row["id"],),
        ).fetchall():
            conn.execute("DELETE FROM enrollments WHERE id = ?", (enrollment["id"],))
            left[enrollment["campaign_id"]] = left.get(enrollment["campaign_id"], 0) + 1
    for campaign_id, count in left.items():
        db.log_event(
            conn,
            "enroll",
            f"Removed {count} lead{'s' if count != 1 else ''} from the campaign: already contacted, says the sheet",
            campaign_id=campaign_id,
        )
    return marked
