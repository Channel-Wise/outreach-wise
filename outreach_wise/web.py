"""Web UI: server-rendered Flask app. Single admin user, password from ADMIN_PASSWORD."""

import json
import os
import re
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from . import campaigns, db, inbox, library, lists, sender, sheets, tables
from .config import Config
from .google import SCOPES, Google, GoogleError
from .security import encrypt, password_matches, read_unsubscribe_token

PUBLIC_ENDPOINTS = {"login", "unsubscribe", "healthz", "static"}
PAGE_SIZE = 50
THEMES = ("dark", "light", "system")
LEAD_STATUSES = ("new", "contacted", "replied", "bounced", "unsubscribed")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def create_app(cfg: Config, google: Google | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_NAME="outreach_wise",
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=cfg.base_url.startswith("https://"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )
    google = google or Google(cfg.google_client_id, cfg.google_client_secret, cfg.oauth_redirect_uri)
    failed_logins: dict[str, list[float]] = defaultdict(list)

    def conn():
        if "db" not in g:
            g.db = db.connect(cfg.database_path)
        return g.db

    @app.teardown_appcontext
    def close_db(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.before_request
    def guard():
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        if not session.get("auth"):
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", ""), session.get("csrf", "")
        ):
            abort(400, "Invalid form token. Reload the page and try again.")
        return None

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.url_defaults
    def static_cache_buster(endpoint, values):
        # /static/app.js?v=<mtime>: browsers fetch the new file after an update instead of a stale copy.
        if endpoint == "static" and "filename" in values and "v" not in values:
            path = os.path.join(app.static_folder, values["filename"])
            if os.path.isfile(path):
                values["v"] = int(os.path.getmtime(path))

    @app.context_processor
    def template_globals():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        context = {"csrf_token": session["csrf"], "cfg": cfg, "weekdays": WEEKDAYS}
        # Every page, signed in or not, is drawn in the chosen theme (Settings → Appearance).
        theme = db.get_settings(conn()).get("theme", "dark")
        context["theme"] = theme if theme in THEMES else "dark"
        if session.get("auth"):
            c = conn()
            context["settings"] = db.get_settings(c)
            context["inbox_count"] = c.execute("SELECT COUNT(*) FROM accounts WHERE enabled = 1").fetchone()[
                0
            ]
        return context

    # --- template filters -------------------------------------------------------------------

    def tz() -> ZoneInfo:
        return ZoneInfo(db.get_settings(conn())["timezone"])

    @app.template_filter("local")
    def local_time(value: str | datetime | None, fmt: str = "%b %d, %H:%M") -> str:
        if not value:
            return "—"
        moment = value if isinstance(value, datetime) else db.parse(value)
        return moment.astimezone(tz()).strftime(fmt)

    @app.template_filter("pct")
    def pct(value: float) -> str:
        return f"{value * 100:.1f}%"

    @app.template_filter("fields")
    def fields(value: str) -> dict:
        return json.loads(value or "{}")

    @app.template_filter("days")
    def days(values: list[int]) -> str:
        return ", ".join(WEEKDAYS[d] for d in values)

    def back(default: str):
        target = request.form.get("next") or default
        return redirect(target if target.startswith("/") and not target.startswith("//") else default)

    # --- auth -------------------------------------------------------------------------------

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            # Behind a proxy every visitor shares its address, so one bot would lock everyone out.
            ip = request.headers.get(cfg.client_ip_header) if cfg.client_ip_header else None
            ip = ip or request.remote_addr or "?"
            recent = [t for t in failed_logins[ip] if t > time.time() - 900]
            failed_logins[ip] = recent
            if len(recent) >= 10:
                error = "Too many attempts. Try again in 15 minutes."
            elif password_matches(request.form.get("password", ""), cfg.admin_password):
                failed_logins.pop(ip, None)
                session.clear()
                session.update(auth=True, csrf=secrets.token_urlsafe(32))
                session.permanent = True
                target = request.args.get("next", "/")
                return redirect(target if target.startswith("/") and not target.startswith("//") else "/")
            else:
                recent.append(time.time())
                time.sleep(1)
                error = "Wrong password."
        return render_template("login.html", error=error)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/healthz")
    def healthz():
        conn().execute("SELECT 1")
        return {"ok": True}

    # --- dashboard --------------------------------------------------------------------------

    @app.get("/")
    def dashboard():
        c = conn()
        settings = db.get_settings(c)
        moment = db.now()
        today = db.iso(sender.day_start(moment, settings))
        lead_counts = dict(c.execute("SELECT status, COUNT(*) FROM leads GROUP BY status").fetchall())
        accounts = c.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        reached = c.execute(
            "SELECT COUNT(DISTINCT lead_id) FROM messages WHERE mode = 'live' AND status = 'sent'"
        ).fetchone()[0]
        replied = c.execute(
            "SELECT COUNT(*) FROM leads WHERE status = 'replied'"
            " AND id IN (SELECT lead_id FROM messages WHERE mode = 'live' AND status = 'sent')"
        ).fetchone()[0]
        totals = {
            "leads": sum(lead_counts.values()),
            "new_today": c.execute("SELECT COUNT(*) FROM leads WHERE created_at >= ?", (today,)).fetchone()[
                0
            ],
            "sent_today": c.execute(
                "SELECT COUNT(*) FROM messages WHERE mode = 'live' AND status IN ('sent', 'sending', 'unknown')"
                " AND created_at >= ?",
                (today,),
            ).fetchone()[0],
            "capacity": sum(a["daily_limit"] for a in accounts if a["enabled"]),
            "reached": reached,
            "replied": replied,
            "reply_rate": replied / reached if reached else 0.0,
            "unsubscribed": lead_counts.get("unsubscribed", 0),
            "bounced": lead_counts.get("bounced", 0),
        }

        # Last 14 local days: emails sent and replies received.
        zone = ZoneInfo(settings["timezone"])
        days = [(moment.astimezone(zone).date() - timedelta(days=i)) for i in range(13, -1, -1)]
        since = db.iso(datetime.combine(days[0], datetime.min.time(), tzinfo=zone))
        series = {day: {"sent": 0, "replies": 0} for day in days}
        for (stamp,) in c.execute(
            "SELECT sent_at FROM messages WHERE mode = 'live' AND status = 'sent' AND sent_at >= ?", (since,)
        ):
            day = db.parse(stamp).astimezone(zone).date()
            if day in series:
                series[day]["sent"] += 1
        for (stamp,) in c.execute(
            "SELECT received_at FROM inbound WHERE kind = 'reply' AND received_at >= ?", (since,)
        ):
            day = db.parse(stamp).astimezone(zone).date()
            if day in series:
                series[day]["replies"] += 1
        chart = [
            {"label": day.strftime("%b %d"), "weekday": day.strftime("%a"), **series[day]} for day in days
        ]
        chart_top = _nice_ceiling(max(point["sent"] for point in chart))

        rows = []
        for campaign in c.execute(
            "SELECT * FROM campaigns ORDER BY status = 'active' DESC, id DESC"
        ).fetchall():
            rows.append({"campaign": campaign, "stats": campaigns.stats(c, campaign)})
        replies = c.execute(
            "SELECT i.*, a.email AS account_email FROM inbound i LEFT JOIN accounts a ON a.id = i.account_id"
            " WHERE i.kind IN ('reply', 'unsubscribe') ORDER BY i.received_at DESC LIMIT 8"
        ).fetchall()
        events = c.execute("SELECT * FROM events ORDER BY id DESC LIMIT 8").fetchall()
        return render_template(
            "dashboard.html",
            totals=totals,
            chart=chart,
            chart_top=chart_top,
            campaign_rows=rows,
            replies=replies,
            events=events,
            accounts=accounts,
            in_window=sender.in_window(moment, settings),
            last_sync=db.get_kv(c, "last_sync"),
        )

    # --- emails: everything sent, and the queue of what's next -------------------------------

    @app.get("/queue")
    def queue():
        return redirect(url_for("emails", view="queue"))

    @app.get("/emails")
    def emails():
        c = conn()
        settings = db.get_settings(c)
        view = request.args.get("view", "sent")
        q = sender.upcoming(c, db.now(), settings)
        campaign_list = c.execute("SELECT id, name FROM campaigns ORDER BY id DESC").fetchall()
        sent_total = c.execute("SELECT COUNT(*) FROM messages WHERE mode = 'live'").fetchone()[0]
        if view == "queue":
            return render_template(
                "emails.html", view=view, q=q, campaign_list=campaign_list, sent_total=sent_total
            )

        filters = {k: request.args.get(k, "").strip() for k in ("campaign", "mode", "status", "q")}
        if filters["mode"] not in ("live", "dry_run", "all"):
            filters["mode"] = "live"
        where, params = [], []
        if filters["mode"] != "all":
            where.append("m.mode = ?")
            params.append(filters["mode"])
        if filters["campaign"].isdigit():
            where.append("m.campaign_id = ?")
            params.append(int(filters["campaign"]))
        if filters["status"] == "replied":
            where.append("m.replied_at IS NOT NULL")
        elif filters["status"] == "bounced":
            where.append("m.bounced_at IS NOT NULL")
        elif filters["status"] == "sent":
            where.append("m.status = 'sent' AND m.bounced_at IS NULL")
        elif filters["status"] in ("failed", "dry_run"):
            where.append("m.status = ?")
            params.append(filters["status"])
        if filters["q"]:
            where.append("(m.to_email LIKE ? OR m.subject LIKE ? OR m.body LIKE ?)")
            params += [f"%{filters['q']}%"] * 3
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        page = max(int(request.args.get("page", 1) or 1), 1)
        total = c.execute(f"SELECT COUNT(*) FROM messages m {clause}", params).fetchone()[0]
        fields_available = tables.leads_fields(
            c, f"WHERE id IN (SELECT m.lead_id FROM messages m {clause})", params
        )
        sort = tables.sort_state(
            request.args, ["to", *EMAIL_BUILTIN_COLUMNS, *fields_available], ("@when", True), ["@when"]
        )
        d = "DESC" if sort["desc"] else "ASC"
        order_params: list = []
        if sort["col"] == "@when":
            order = f"COALESCE(m.sent_at, m.created_at) {d}"
        elif sort["col"] == "to":
            order = f"m.to_email COLLATE NOCASE {d}"
        elif sort["col"] == "@campaign":
            order = f"ca.name COLLATE NOCASE {d}"
        elif sort["col"] == "@step":
            order = f"s.position {d}, v.label {d}"
        elif sort["col"] == "@email":
            order = f"m.subject COLLATE NOCASE {d}"
        elif sort["col"] == "@status":
            # Same order as the badges read: bounced, replied, then the send status.
            order = (
                "CASE WHEN m.bounced_at IS NOT NULL THEN 'bounced' WHEN m.replied_at IS NOT NULL THEN 'replied'"
                f" ELSE m.status END {d}"
            )
        else:
            order, order_params = tables.order_by(
                "json_extract(l.fields, ?)", sort["desc"], [tables.field_path(sort["col"])]
            )
        rows = c.execute(
            "SELECT m.*, s.position, v.label, ca.name AS campaign_name, a.email AS account_email, l.fields,"
            " (SELECT i.snippet FROM inbound i WHERE i.enrollment_id = m.enrollment_id AND i.kind = 'reply'"
            "  ORDER BY i.received_at DESC LIMIT 1) AS reply_snippet,"
            " (SELECT i.snippet FROM inbound i WHERE i.enrollment_id = m.enrollment_id AND i.kind = 'bounce'"
            "  ORDER BY i.received_at DESC LIMIT 1) AS bounce_snippet"
            " FROM messages m JOIN steps s ON s.id = m.step_id JOIN variants v ON v.id = m.variant_id"
            " JOIN campaigns ca ON ca.id = m.campaign_id LEFT JOIN accounts a ON a.id = m.account_id"
            " LEFT JOIN leads l ON l.id = m.lead_id"
            f" {clause} ORDER BY {order}, m.id DESC LIMIT ? OFFSET ?",
            [*params, *order_params, PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        return render_template(
            "emails.html",
            view="sent",
            q=q,
            rows=rows,
            total=total,
            filters=filters,
            sort=sort,
            cols=tables.picker(
                c, "#emails-table", fields_available, EMAIL_BUILTIN_COLUMNS, scope="emails", default_count=0
            ),
            page=page,
            pages=max(1, -(-total // PAGE_SIZE)),
            campaign_list=campaign_list,
            sent_total=sent_total,
        )

    @app.post("/inbox/check")
    def check_inbox_now():
        c = conn()
        c.execute("DELETE FROM kv WHERE key = 'job:inbox'")  # the worker polls on its next tick
        c.commit()
        flash("Checking inboxes for replies now — refresh in a few seconds.", "success")
        return back(url_for("dashboard"))

    # --- leads ------------------------------------------------------------------------------

    @app.get("/leads")
    def leads():
        c = conn()
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "")
        list_id = _optional_id(request.args.get("list"))
        page = max(int(request.args.get("page", 1) or 1), 1)
        where, params = [], []
        if list_id:
            where.append("id IN (SELECT lead_id FROM lead_list_members WHERE list_id = ?)")
            params.append(list_id)
        if q:
            where.append("(email LIKE ? OR fields LIKE ?)")
            params += [f"%{q}%", f"%{q}%"]
        if status in LEAD_STATUSES:
            where.append("status = ?")
            params.append(status)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        total = c.execute(f"SELECT COUNT(*) FROM leads {clause}", params).fetchone()[0]
        fields_available = tables.leads_fields(c, clause, params)
        sort = tables.sort_state(
            request.args, ["email", "@status", "@added", *fields_available], ("@added", True), ["@added"]
        )
        if sort["col"] == "@added":
            order, order_params = ("id DESC" if sort["desc"] else "id ASC"), []
        elif sort["col"] == "email":
            order, order_params = f"email COLLATE NOCASE {'DESC' if sort['desc'] else 'ASC'}", []
        elif sort["col"] == "@status":
            order, order_params = tables.order_by("status", sort["desc"])
        else:
            order, order_params = tables.order_by(
                "json_extract(fields, ?)", sort["desc"], [tables.field_path(sort["col"])]
            )
        rows = c.execute(
            f"SELECT * FROM leads {clause} ORDER BY {order}, id DESC LIMIT ? OFFSET ?",
            [*params, *order_params, PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        member_sql = (
            " WHERE id IN (SELECT lead_id FROM lead_list_members WHERE list_id = ?)" if list_id else ""
        )
        counts = dict(
            c.execute(
                f"SELECT status, COUNT(*) FROM leads{member_sql} GROUP BY status",
                (list_id,) if list_id else (),
            ).fetchall()
        )
        all_lists = lists.all_lists(c)
        return render_template(
            "leads.html",
            list_id=list_id,
            all_lists=all_lists,
            list_names={r["id"]: r["name"] for r in all_lists},
            memberships=lists.lists_of(c, {r["id"] for r in rows}),
            has_sheet=any(r["sheet_url"] for r in all_lists),
            rows=rows,
            sort=sort,
            cols=tables.picker(
                c,
                "#leads-table",
                fields_available,
                {k: v for k, v in LEAD_BUILTIN_COLUMNS.items() if k != "@lists" or len(all_lists) > 1},
            ),
            total=total,
            page=page,
            pages=max(1, -(-total // PAGE_SIZE)),
            q=q,
            status=status,
            statuses=LEAD_STATUSES,
            counts=counts,
            last_sync=db.get_kv(c, "last_sync"),
        )

    @app.get("/leads/<int:lead_id>")
    def lead(lead_id: int):
        c = conn()
        row = c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone() or abort(404)
        return render_template(
            "lead.html",
            lead=row,
            suppressed=db.is_suppressed(c, row["email"]),
            in_lists=c.execute(
                "SELECT ll.id, ll.name FROM lead_lists ll JOIN lead_list_members m ON m.list_id = ll.id"
                " WHERE m.lead_id = ? ORDER BY ll.name",
                (lead_id,),
            ).fetchall(),
            enrollments=c.execute(
                "SELECT e.*, c.name AS campaign_name, c.mode FROM enrollments e"
                " JOIN campaigns c ON c.id = e.campaign_id WHERE e.lead_id = ? ORDER BY e.id DESC",
                (lead_id,),
            ).fetchall(),
            messages=c.execute(
                "SELECT m.*, s.position, v.label FROM messages m JOIN steps s ON s.id = m.step_id"
                " JOIN variants v ON v.id = m.variant_id WHERE m.lead_id = ? ORDER BY m.id DESC",
                (lead_id,),
            ).fetchall(),
            inbound_rows=c.execute(
                "SELECT * FROM inbound WHERE lead_id = ? ORDER BY received_at DESC", (lead_id,)
            ).fetchall(),
        )

    @app.post("/leads/<int:lead_id>/suppress")
    def suppress_lead(lead_id: int):
        c = conn()
        row = c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone() or abort(404)
        db.suppress(c, row["email"], "manual")
        c.execute(
            "UPDATE enrollments SET status = 'stopped', stop_reason = 'suppressed' WHERE lead_id = ? AND status = 'active'",
            (lead_id,),
        )
        db.log_event(c, "suppression", f"Suppressed {row['email']}", lead_id=lead_id)
        c.commit()
        flash(f"{row['email']} will never be emailed.", "success")
        return redirect(url_for("lead", lead_id=lead_id))

    @app.post("/leads/columns")
    def lead_columns():
        """Save which columns a table shows. Every lead table shares one choice ("leads" scope)."""
        c = conn()
        scope = request.form.get("scope", "leads")
        if scope not in tables.SCOPES:
            abort(400)
        if request.form.get("action") == "reset":
            tables.reset(c, scope)
        else:
            offered = [col[:200] for col in request.form.getlist("offered")][:1000]
            tables.save_choices(c, offered, request.form.getlist("col"), scope)
        c.commit()
        if request.headers.get("X-Requested-With") == "fetch":
            return {"ok": True}
        return back(url_for("leads"))

    @app.post("/leads/delete")
    def delete_leads():
        c = conn()
        ids = sorted({int(v) for v in request.form.getlist("lead_id") if v.isdigit()})
        deleted, kept = lists.delete_leads(c, ids)
        c.commit()
        if deleted:
            flash(f"Deleted {deleted} lead{'s' if deleted != 1 else ''}.", "success")
        if kept:
            flash(
                f"Kept {len(kept)} lead{'s' if len(kept) != 1 else ''} that already got a real email"
                f" ({', '.join(kept[:3])}{'…' if len(kept) > 3 else ''}). Suppress them instead.",
                "error",
            )
        back = request.form.get("next", "")
        return redirect(back if back.startswith("/leads") else url_for("leads"))

    @app.post("/leads/sync")
    def sync_leads():
        c = conn()
        try:
            stats = sheets.sync(c, cfg, google)
            db.set_kv(c, "job:sync", db.iso(db.now()))
            c.commit()
            flash(
                f"Synced: {stats['created']} new, {stats['updated']} updated, {stats['duplicates']} duplicates and "
                f"{stats['invalid']} invalid rows skipped, {stats['no_email']} rows without an email.",
                "success",
            )
        except (sheets.SyncError, GoogleError, ValueError) as err:
            c.rollback()
            flash(f"Sync failed: {err}", "error")
        return back(url_for("leads"))

    # --- campaigns --------------------------------------------------------------------------

    @app.get("/campaigns")
    def campaign_list():
        c = conn()
        rows = [
            {"campaign": row, "stats": campaigns.stats(c, row)}
            for row in c.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        ]
        return render_template("campaigns.html", rows=rows)

    @app.post("/campaigns")
    def campaign_create():
        name = request.form.get("name", "").strip()[:120]
        if not name:
            flash("Give the campaign a name.", "error")
            return redirect(url_for("campaign_list"))
        c = conn()
        campaign_id = campaigns.create(c, name)
        c.commit()
        flash("Campaign created in dry-run mode. Write your emails, enroll leads, then start it.", "success")
        return redirect(url_for("campaign", campaign_id=campaign_id))

    def load_campaign(campaign_id: int):
        return campaigns.get(conn(), campaign_id) or abort(404)

    @app.get("/campaigns/<int:campaign_id>")
    def campaign(campaign_id: int):
        c = conn()
        row = load_campaign(campaign_id)
        start_local = (
            db.parse(row["start_at"]).astimezone(tz()).strftime("%Y-%m-%dT%H:%M") if row["start_at"] else ""
        )
        picker = _lead_picker(c, campaign_id, row["list_id"])
        enrolled = c.execute(
            "SELECT e.status, e.next_step, e.next_send_at, e.stop_reason, l.id, l.email, l.fields"
            " FROM enrollments e JOIN leads l ON l.id = e.lead_id WHERE e.campaign_id = ?"
            " ORDER BY e.id DESC LIMIT 500",
            (campaign_id,),
        ).fetchall()
        with_ai = db.get_settings(c)["ai_enabled"] and row["playbook_id"]
        enrolled_builtins = {k: v for k, v in ENROLLED_BUILTIN_COLUMNS.items() if k != "@ai" or with_ai}
        return render_template(
            "campaign.html",
            campaign=row,
            stats=campaigns.stats(c, row),
            ab=campaigns.ab_results(c, row),
            steps=campaigns.steps_with_variants(c, campaign_id),
            eligible=campaigns.count_eligible(c, campaign_id),
            eligible_contacted=campaigns.count_eligible(c, campaign_id, include_contacted=True),
            start_local=start_local,
            variables=_template_variables(c),
            sequence=campaigns.sequence(c, row),
            report=_campaign_report(c, row, tz()),
            templates=library.all_templates(c),
            template_categories=library.CATEGORIES,
            picker=picker,
            picker_cols=tables.picker(c, "#picker-table", picker["columns"], PICKER_BUILTIN_COLUMNS),
            all_lists=lists.all_lists(c),
            inboxes=campaigns.inboxes(c, campaign_id),
            enrolled=enrolled,
            enrolled_cols=tables.picker(c, "#enrolled-table", tables.fields_of(enrolled), enrolled_builtins),
            stop_reasons=c.execute(
                "SELECT stop_reason, COUNT(*) AS n FROM enrollments WHERE campaign_id = ? AND status = 'stopped'"
                " GROUP BY stop_reason ORDER BY n DESC LIMIT 6",
                (campaign_id,),
            ).fetchall(),
            messages=c.execute(
                "SELECT m.*, s.position, v.label FROM messages m JOIN steps s ON s.id = m.step_id"
                " JOIN variants v ON v.id = m.variant_id WHERE m.campaign_id = ? AND m.mode = ?"
                " ORDER BY m.id DESC LIMIT 15",
                (campaign_id, row["mode"]),
            ).fetchall(),
        )

    def save_inboxes(campaign_id: int) -> str | None:
        """Save the inbox picker, if the submitted form has one. Returns an error or None."""
        if "inboxes" not in request.form:
            return None
        ids = [int(i) for i in request.form.getlist("account_id") if i.isdigit()]
        return campaigns.set_inboxes(conn(), campaign_id, request.form["inboxes"] == "all", ids)

    @app.post("/campaigns/<int:campaign_id>/inboxes")
    def campaign_inboxes(campaign_id: int):
        load_campaign(campaign_id)
        error = save_inboxes(campaign_id)
        if not error:
            conn().commit()
        flash(error or "Inboxes saved.", "error" if error else "success")
        return redirect(url_for("campaign_preview", campaign_id=campaign_id))

    @app.post("/campaigns/<int:campaign_id>/settings")
    def campaign_settings(campaign_id: int):
        c = conn()
        load_campaign(campaign_id)
        name = request.form.get("name", "").strip()[:120]
        start_at = None
        if request.form.get("start_at"):
            try:
                local = datetime.strptime(request.form["start_at"], "%Y-%m-%dT%H:%M").replace(tzinfo=tz())
                start_at = db.iso(local)
            except ValueError:
                flash("Invalid start date.", "error")
                return redirect(url_for("campaign", campaign_id=campaign_id))
        list_id = _optional_id(request.form.get("list_id"))
        if list_id and not lists.get(c, list_id):
            list_id = None
        error = save_inboxes(campaign_id)
        if error:
            flash(error, "error")
            return redirect(url_for("campaign", campaign_id=campaign_id) + "#settings")
        c.execute(
            "UPDATE campaigns SET name = COALESCE(NULLIF(?, ''), name), auto_enroll = ?, start_at = ?, list_id = ?"
            " WHERE id = ?",
            (name, int(request.form.get("auto_enroll") == "on"), start_at, list_id, campaign_id),
        )
        c.commit()
        flash("Campaign settings saved.", "success")
        return redirect(url_for("campaign", campaign_id=campaign_id))

    @app.post("/campaigns/<int:campaign_id>/status")
    def campaign_status(campaign_id: int):
        c = conn()
        row = load_campaign(campaign_id)
        action = request.form.get("action")
        new_status = {"start": "active", "resume": "active", "pause": "paused"}.get(action)
        if not new_status:
            abort(400)
        c.execute("UPDATE campaigns SET status = ? WHERE id = ?", (new_status, campaign_id))
        mode = "LIVE" if row["mode"] == "live" else "dry run"
        verb = {"start": "Started", "resume": "Resumed", "pause": "Paused"}[action]
        db.log_event(c, "campaign", f'{verb} campaign "{row["name"]}" ({mode})', campaign_id=campaign_id)
        c.commit()
        flash(f"{verb} ({mode}).", "success")
        return redirect(url_for("campaign", campaign_id=campaign_id))

    @app.post("/campaigns/<int:campaign_id>/enroll")
    def campaign_enroll(campaign_id: int):
        c = conn()
        load_campaign(campaign_id)
        how = request.form.get("how", "first")
        limit = request.form.get("limit", "").strip()
        limit_n = int(limit) if limit.isdigit() and int(limit) > 0 else None
        include_contacted = request.form.get("include_contacted") == "on"
        list_id = _optional_id(request.form.get("list_id"))
        if how == "pick":
            ids = [int(i) for i in request.form.get("lead_ids", "").split(",") if i.strip().isdigit()]
            if not ids:
                flash("Select at least one lead.", "error")
                return redirect(url_for("campaign", campaign_id=campaign_id) + "#leads")
            # Hand-picked contacted leads are allowed: picking them is the explicit opt-in.
            count = campaigns.enroll(c, campaign_id, include_contacted=True, lead_ids=ids)
        else:
            count = campaigns.enroll(
                c,
                campaign_id,
                limit_n,
                include_contacted=include_contacted,
                shuffle=how == "random",
                list_id=list_id,
            )
        c.commit()
        flash(f"Enrolled {count} leads.", "success" if count else "info")
        return redirect(url_for("campaign", campaign_id=campaign_id) + "#leads")

    @app.post("/campaigns/<int:campaign_id>/unenroll")
    def campaign_unenroll(campaign_id: int):
        c = conn()
        load_campaign(campaign_id)
        ids = [int(i) for i in request.form.getlist("lead_id") if i.isdigit()]
        count = campaigns.unenroll(c, campaign_id, ids)
        c.commit()
        flash(
            f"Removed {count} lead{'s' if count != 1 else ''} from this campaign.",
            "success" if count else "info",
        )
        return redirect(url_for("campaign", campaign_id=campaign_id) + "#leads")

    @app.post("/campaigns/<int:campaign_id>/steps")
    def step_add(campaign_id: int):
        c = conn()
        load_campaign(campaign_id)
        step_id = campaigns.add_step(c, campaign_id, delay_days=3)
        return done(campaign_id, None, "Follow-up added.", f"step-{step_id}", step_id=step_id)

    @app.get("/campaigns/<int:campaign_id>/sequence")
    def campaign_sequence(campaign_id: int):
        return sequence_json(campaign_id)

    @app.post("/campaigns/<int:campaign_id>/delete")
    def campaign_delete(campaign_id: int):
        c = conn()
        row = load_campaign(campaign_id)
        error = campaigns.delete(c, campaign_id)
        if error:
            flash(error, "error")
            return redirect(url_for("campaign", campaign_id=campaign_id))
        db.log_event(c, "campaign", f'Deleted campaign "{row["name"]}"')
        c.commit()
        flash("Campaign deleted.", "success")
        return redirect(url_for("campaign_list"))

    def step_campaign(step_id: int) -> int:
        row = conn().execute("SELECT campaign_id FROM steps WHERE id = ?", (step_id,)).fetchone() or abort(
            404
        )
        return row["campaign_id"]

    def variant_campaign(variant_id: int) -> int:
        row = conn().execute(
            "SELECT s.campaign_id FROM variants v JOIN steps s ON s.id = v.step_id WHERE v.id = ?",
            (variant_id,),
        ).fetchone() or abort(404)
        return row["campaign_id"]

    def wants_json() -> bool:
        return request.headers.get("X-Requested-With") == "fetch"

    def sequence_json(campaign_id: int, error: str | None = None, **extra):
        row = load_campaign(campaign_id)
        payload = {
            "ok": not error,
            "error": error,
            "steps": campaigns.sequence(conn(), row),
            "stats": campaigns.stats(conn(), row),
        }
        return jsonify({**payload, **extra}), (400 if error else 200)

    def done(campaign_id: int, error: str | None, success: str, anchor: str = "sequence", **extra):
        if wants_json():
            if error:
                conn().rollback()
            else:
                conn().commit()
            return sequence_json(campaign_id, error, message=success, **extra)
        if error:
            conn().rollback()
            flash(error, "error")
        else:
            conn().commit()
            flash(success, "success")
        return redirect(url_for("campaign", campaign_id=campaign_id) + f"#{anchor}")

    @app.post("/steps/<int:step_id>")
    def step_update(step_id: int):
        campaign_id = step_campaign(step_id)
        try:
            delay = max(0, min(int(request.form.get("delay_days", 3)), 365))
        except ValueError:
            return done(campaign_id, "Delay must be a number of days.", "")
        conn().execute("UPDATE steps SET delay_days = ? WHERE id = ? AND position > 1", (delay, step_id))
        return done(campaign_id, None, "Delay saved.", f"step-{step_id}")

    @app.post("/steps/<int:step_id>/delete")
    def step_delete(step_id: int):
        campaign_id = step_campaign(step_id)
        return done(campaign_id, campaigns.delete_step(conn(), step_id), "Step deleted.")

    @app.post("/steps/<int:step_id>/variants")
    def variant_add(step_id: int):
        campaign_id = step_campaign(step_id)
        return done(
            campaign_id,
            campaigns.add_variant(conn(), step_id, _optional_id(request.form.get("parent_id"))),
            "Variant added. Edit it to test something different.",
            f"step-{step_id}",
        )

    @app.post("/variants/<int:variant_id>")
    def variant_update(variant_id: int):
        campaign_id = variant_campaign(variant_id)
        error = campaigns.update_variant(
            conn(),
            variant_id,
            request.form.get("subject", ""),
            request.form.get("body", ""),
            active=request.form.get("active") == "on",
        )
        return done(campaign_id, error, "Email saved.", f"variant-{variant_id}")

    @app.post("/steps/<int:step_id>/split")
    def step_split(step_id: int):
        """Set the % split for leads coming from one previous variant (or for the first email)."""
        campaign_id = step_campaign(step_id)
        percents = {}
        for key, value in request.form.items():
            if key.startswith("share_") and key[6:].isdigit():
                if not value.strip().isdigit():
                    return done(campaign_id, "Shares must be whole numbers.", "")
                percents[int(key[6:])] = int(value)
        error = campaigns.set_split(conn(), step_id, _optional_id(request.form.get("parent_id")), percents)
        return done(campaign_id, error, "Split saved.", f"step-{step_id}")

    @app.post("/variants/<int:variant_id>/links")
    def variant_link(variant_id: int):
        """Connect / disconnect a follow-up and a variant of the previous step (canvas drag & click)."""
        campaign_id = variant_campaign(variant_id)
        parent_id = _optional_id(request.form.get("parent_id"))
        if parent_id is None:
            return done(campaign_id, "Choose an email to connect.", "")
        connect = request.form.get("action", "connect") != "disconnect"
        error = campaigns.link(conn(), variant_id, parent_id, connect)
        return done(campaign_id, error, "Connected." if connect else "Disconnected.", f"variant-{variant_id}")

    @app.post("/variants/<int:variant_id>/delete")
    def variant_delete(variant_id: int):
        campaign_id = variant_campaign(variant_id)
        return done(campaign_id, campaigns.delete_variant(conn(), variant_id), "Variant deleted.")

    # --- template library -------------------------------------------------------------------

    @app.get("/templates")
    def template_list():
        return render_template(
            "templates.html",
            templates=library.all_templates(conn()),
            categories=library.CATEGORIES,
            variables=_template_variables(conn()),
        )

    def template_saved(template_id: int | None, error: str | None, success: str):
        c = conn()
        if error:
            c.rollback()
        else:
            c.commit()
        if wants_json():
            return jsonify(
                {"ok": not error, "error": error, "message": success, "templates": library.all_templates(c)}
            ), (400 if error else 200)
        flash(error or success, "error" if error else "success")
        return back(url_for("template_list") + (f"#template-{template_id}" if template_id else ""))

    @app.post("/templates")
    def template_create():
        f = request.form
        template_id, error = library.save(
            conn(), f.get("name", ""), f.get("category", ""), f.get("subject", ""), f.get("body", "")
        )
        return template_saved(template_id, error, "Template saved to your library.")

    @app.post("/templates/<int:template_id>")
    def template_update(template_id: int):
        f = request.form
        _, error = library.save(
            conn(),
            f.get("name", ""),
            f.get("category", ""),
            f.get("subject", ""),
            f.get("body", ""),
            template_id,
        )
        return template_saved(template_id, error, "Template updated.")

    @app.post("/templates/<int:template_id>/delete")
    def template_delete(template_id: int):
        library.delete(conn(), template_id)
        return template_saved(None, None, "Template deleted.")

    @app.get("/campaigns/<int:campaign_id>/preview")
    def campaign_preview(campaign_id: int):
        c = conn()
        row = load_campaign(campaign_id)
        settings = db.get_settings(c)
        return render_template(
            "preview.html",
            campaign=row,
            preview=campaigns.preview(c, cfg, campaign_id, settings["footer"]),
            blockers=campaigns.go_live_blockers(c, campaign_id),
            inboxes=campaigns.inboxes(c, campaign_id),
            dry_run_sent=c.execute(
                "SELECT COUNT(*) FROM messages WHERE campaign_id = ? AND mode = 'dry_run'", (campaign_id,)
            ).fetchone()[0],
        )

    @app.post("/campaigns/<int:campaign_id>/go-live")
    def campaign_go_live(campaign_id: int):
        c = conn()
        row = load_campaign(campaign_id)
        if row["mode"] == "live":
            return redirect(url_for("campaign", campaign_id=campaign_id))
        # The picker is part of this form, so what was on screen is what gets approved.
        error = save_inboxes(campaign_id)
        blockers = [error] if error else campaigns.go_live_blockers(c, campaign_id)
        if blockers:
            c.rollback()
            flash(blockers[0], "error")
            return redirect(url_for("campaign_preview", campaign_id=campaign_id))
        if (
            request.form.get("approve") != "yes"
            or request.form.get("confirm_name", "").strip() != row["name"]
        ):
            flash("To approve live sending, tick the box and type the campaign name exactly.", "error")
            return redirect(url_for("campaign_preview", campaign_id=campaign_id))
        count = campaigns.go_live(c, campaign_id)
        c.commit()
        flash(
            f"Approved. {count} leads will receive real emails within your sending window and limits.",
            "success",
        )
        return redirect(url_for("campaign", campaign_id=campaign_id))

    # --- activity & suppressions -----------------------------------------------------------

    @app.get("/activity")
    def activity():
        c = conn()
        kind = request.args.get("kind", "")
        level = request.args.get("level", "")
        page = max(int(request.args.get("page", 1) or 1), 1)
        where, params = [], []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if level:
            where.append("level = ?")
            params.append(level)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        total = c.execute(f"SELECT COUNT(*) FROM events {clause}", params).fetchone()[0]
        sort = tables.sort_state(request.args, ["@when", "@type", "@what"], ("@when", True), ["@when"])
        d = "DESC" if sort["desc"] else "ASC"
        order = {"@when": f"id {d}", "@type": f"kind {d}, level {d}", "@what": f"message COLLATE NOCASE {d}"}[
            sort["col"]
        ]
        rows = c.execute(
            f"SELECT * FROM events {clause} ORDER BY {order}, id DESC LIMIT ? OFFSET ?",
            [*params, PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        kinds = [r[0] for r in c.execute("SELECT DISTINCT kind FROM events ORDER BY kind")]
        return render_template(
            "activity.html",
            rows=rows,
            sort=sort,
            kinds=kinds,
            kind=kind,
            level=level,
            page=page,
            pages=max(1, -(-total // PAGE_SIZE)),
            total=total,
        )

    @app.get("/suppressions")
    def suppressions():
        c = conn()
        q = request.args.get("q", "").strip().lower()
        rows = c.execute(
            "SELECT * FROM suppressions WHERE value LIKE ? ORDER BY id DESC LIMIT 500", (f"%{q}%",)
        ).fetchall()
        total = c.execute("SELECT COUNT(*) FROM suppressions").fetchone()[0]
        return render_template("suppressions.html", rows=rows, total=total, q=q)

    @app.post("/suppressions")
    def suppression_add():
        c = conn()
        added = invalid = 0
        for line in re.split(r"[\s,;]+", request.form.get("values", "")):
            value = line.strip().lower()
            if not value:
                continue
            if "@" not in value:
                value = "@" + value
            if not re.fullmatch(r"[^@\s]*@[^@\s]+\.[^@\s]+", value):
                invalid += 1
                continue
            added += db.suppress(c, value, "manual")
        if added:
            db.log_event(c, "suppression", f"Added {added} suppression entries")
        c.commit()
        flash(f"Added {added} entries" + (f", skipped {invalid} invalid" if invalid else "") + ".", "success")
        return redirect(url_for("suppressions"))

    @app.post("/suppressions/<int:suppression_id>/delete")
    def suppression_delete(suppression_id: int):
        c = conn()
        row = c.execute("SELECT * FROM suppressions WHERE id = ?", (suppression_id,)).fetchone() or abort(404)
        c.execute("DELETE FROM suppressions WHERE id = ?", (suppression_id,))
        db.log_event(c, "suppression", f"Removed {row['value']} from suppressions")
        c.commit()
        flash(f"Removed {row['value']}.", "success")
        return redirect(url_for("suppressions"))

    # --- settings & inboxes -----------------------------------------------------------------

    @app.get("/settings")
    def settings_page():
        c = conn()
        return render_template(
            "settings.html",
            accounts=c.execute("SELECT * FROM accounts ORDER BY id").fetchall(),
            last_sync=db.get_kv(c, "last_sync"),
            redirect_uri=cfg.oauth_redirect_uri,
            timezones=["UTC"]
            + sorted(
                z
                for z in available_timezones()
                if "/" in z and not z.startswith(("Etc/", "SystemV/", "build/"))
            ),
        )

    @app.post("/settings")
    def settings_save():
        c = conn()
        form = request.form
        section = form.get("section")
        updates: dict = {}
        try:
            if section == "sheet":  # Google Sheets are set per list now (Leads → Lists)
                updates = {"sync_interval_minutes": _bounded(form, "sync_interval_minutes", 5, 1440)}
            elif section == "sending":
                ZoneInfo(form.get("timezone", "UTC"))
                start, end = form.get("window_start", ""), form.get("window_end", "")
                if not (
                    re.fullmatch(r"\d\d:\d\d", start) and re.fullmatch(r"\d\d:\d\d", end) and start < end
                ):
                    raise ValueError("The sending window must end after it starts.")
                days = sorted({int(d) for d in form.getlist("send_days") if d.isdigit() and int(d) < 7})
                if not days:
                    raise ValueError("Pick at least one sending day.")
                updates = {
                    "timezone": form["timezone"],
                    "window_start": start,
                    "window_end": end,
                    "send_days": days,
                    "daily_limit": _bounded(form, "daily_limit", 1, 2000),
                    "min_gap_seconds": _bounded(form, "min_gap_seconds", 10, 3600),
                    "inbox_poll_minutes": _bounded(form, "inbox_poll_minutes", 1, 60),
                }
            elif section == "appearance":
                if form.get("theme") not in THEMES:
                    raise ValueError("Pick dark, light or match system.")
                updates = {"theme": form["theme"]}
            elif section == "email":
                updates = {
                    "from_name": " ".join(form.get("from_name", "").split())[:100],
                    "footer": form.get("footer", "").replace("\r\n", "\n"),
                }
            else:
                abort(400)
        except (ValueError, ZoneInfoNotFoundError) as err:
            flash(f"Not saved: {err or 'invalid value'}", "error")
            return redirect(url_for("settings_page"))
        db.save_settings(c, updates)
        db.log_event(c, "settings", f"Updated {section} settings")
        c.commit()
        if request.headers.get("X-Requested-With") == "fetch":  # the theme switch saves in place
            return {"ok": True}
        flash("Settings saved.", "success")
        return redirect(url_for("settings_page") + f"#{section}")

    @app.post("/settings/pause")
    def toggle_pause():
        c = conn()
        paused = not db.get_settings(c)["sending_paused"]
        db.save_settings(c, {"sending_paused": paused})
        db.log_event(c, "settings", "All sending PAUSED" if paused else "Sending resumed", level="warning")
        c.commit()
        flash("All sending is paused." if paused else "Sending resumed.", "success")
        return back(url_for("dashboard"))

    @app.get("/accounts/connect")
    def account_connect():
        if not cfg.google_configured:
            flash("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET first (see README → Google setup).", "error")
            return redirect(url_for("settings_page"))
        session["oauth_state"] = secrets.token_urlsafe(24)
        return redirect(google.auth_url(session["oauth_state"]))

    @app.get("/oauth/callback")
    def oauth_callback():
        expected = session.pop("oauth_state", None)
        if not expected or not secrets.compare_digest(request.args.get("state", ""), expected):
            abort(400, "OAuth state mismatch. Start the connection again.")
        if request.args.get("error"):
            flash(f"Google connection cancelled ({request.args['error']}).", "error")
            return redirect(url_for("settings_page"))
        c = conn()
        try:
            result = google.exchange_code(request.args.get("code", ""))
        except GoogleError as err:
            flash(str(err), "error")
            return redirect(url_for("settings_page"))
        missing = [scope.rsplit("/", 1)[-1] for scope in SCOPES if scope not in result["scopes"].split()]
        if missing:
            flash(f"Please allow all requested permissions (missing: {', '.join(missing)}).", "error")
            return redirect(url_for("settings_page"))
        c.execute(
            "INSERT INTO accounts (email, refresh_token, scopes, daily_limit, created_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(email) DO UPDATE SET refresh_token = excluded.refresh_token, scopes = excluded.scopes,"
            # An inbox added with an app password switches to the Gmail API; its password is dropped.
            " transport = 'gmail_api', username = NULL, secret = NULL, smtp_host = NULL, imap_host = NULL,"
            " enabled = 1, last_error = NULL",
            (
                result["email"],
                encrypt(cfg.secret_key, result["refresh_token"]),
                result["scopes"],
                db.get_settings(c)["daily_limit"],
                db.iso(db.now()),
            ),
        )
        db.log_event(c, "account", f"Connected inbox {result['email']}")
        c.commit()
        flash(f"Connected {result['email']}.", "success")
        return redirect(url_for("settings_page"))

    callback_path = urlparse(cfg.oauth_redirect_uri).path
    if callback_path != "/oauth/callback":  # reuse a redirect URI already registered on the client
        app.add_url_rule(callback_path, "oauth_callback_registered", oauth_callback)

    @app.post("/accounts/<int:account_id>")
    def account_update(account_id: int):
        c = conn()
        row = c.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone() or abort(404)
        try:
            limit = _bounded(request.form, "daily_limit", 1, 2000)
        except ValueError as err:
            flash(str(err), "error")
            return redirect(url_for("settings_page"))
        enabled = request.form.get("enabled") == "on"
        c.execute(
            "UPDATE accounts SET daily_limit = ?, enabled = ?, last_error = CASE WHEN ? THEN NULL ELSE last_error END"
            " WHERE id = ?",
            (limit, int(enabled), int(enabled and not row["enabled"]), account_id),
        )
        db.log_event(
            c,
            "account",
            f"Updated inbox {row['email']} (limit {limit}/day, {'enabled' if enabled else 'disabled'})",
            account_id=account_id,
        )
        c.commit()
        flash("Inbox updated.", "success")
        return redirect(url_for("settings_page") + "#inboxes")

    @app.post("/accounts/<int:account_id>/delete")
    def account_delete(account_id: int):
        c = conn()
        row = c.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone() or abort(404)
        # Follow-ups must come from the same inbox/thread; stop sequences that already started there.
        c.execute(
            "UPDATE enrollments SET status = 'stopped', stop_reason = 'inbox removed'"
            " WHERE account_id = ? AND status = 'active'",
            (account_id,),
        )
        c.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        db.log_event(c, "account", f"Removed inbox {row['email']}")
        c.commit()
        flash(f"Removed {row['email']}. Also revoke access at myaccount.google.com/permissions.", "success")
        return redirect(url_for("settings_page"))

    # --- public: unsubscribe ----------------------------------------------------------------

    @app.route("/u/<token>", methods=["GET", "POST"])
    def unsubscribe(token: str):
        c = conn()
        lead_id = read_unsubscribe_token(cfg.secret_key, token)
        row = c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone() if lead_id else None
        sender_name = db.get_settings(c)["from_name"] or "us"
        if row is None:
            return render_template("unsubscribe.html", state="invalid", sender_name=sender_name), 404
        if request.method == "POST":  # also RFC 8058 one-click unsubscribe from mail clients
            if row["status"] != "unsubscribed":
                inbox.apply_outcome(c, row["id"], "unsubscribe", db.now(), note="via unsubscribe link")
                c.commit()
            return render_template("unsubscribe.html", state="done", sender_name=sender_name)
        return render_template("unsubscribe.html", state="confirm", token=token, sender_name=sender_name)

    from .ai.web import register as register_ai  # optional AI personalization (outreach_wise/ai/)

    register_ai(app, cfg)
    from .smtp_web import register as register_smtp  # SMTP/IMAP inboxes + domain health

    register_smtp(app, cfg)
    from .lists_web import register as register_lists  # lead lists and their sources

    register_lists(app, cfg, google)
    return app


# Built-in (non-field) columns of each lead table; see columns.py. "@" keeps them apart from
# field names.
LEAD_BUILTIN_COLUMNS = {"@lists": "Lists", "@status": "Status", "@added": "Added"}
ENROLLED_BUILTIN_COLUMNS = {
    "@status": "Status",
    "@ai": "AI fields",
    "@next_step": "Next step",
    "@next_send": "Next send",
}
PICKER_BUILTIN_COLUMNS = {"@status": "Status"}
EMAIL_BUILTIN_COLUMNS = {
    "@when": "When",
    "@campaign": "Campaign",
    "@step": "Step",
    "@email": "Email",
    "@status": "Status",
}


def _optional_id(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _campaign_report(conn, campaign, zone: ZoneInfo) -> dict:
    """Data for the Results dashboard: daily activity, per-step funnel and where leads are now."""
    cid, mode = campaign["id"], campaign["mode"]
    today = db.now().astimezone(zone).date()
    first = conn.execute(
        "SELECT MIN(COALESCE(sent_at, created_at)) FROM messages WHERE campaign_id = ? AND mode = ?",
        (cid, mode),
    ).fetchone()[0]
    start = db.parse(first).astimezone(zone).date() if first else today
    span = min(max((today - start).days + 1, 14), 60)
    days = [today - timedelta(days=i) for i in range(span - 1, -1, -1)]
    series = {day: {"sent": 0, "replies": 0} for day in days}
    for sent_at, replied_at in conn.execute(
        "SELECT COALESCE(sent_at, created_at), replied_at FROM messages"
        " WHERE campaign_id = ? AND mode = ? AND status IN ('sent', 'dry_run')",
        (cid, mode),
    ):
        for key, stamp in (("sent", sent_at), ("replies", replied_at)):
            if stamp:
                day = db.parse(stamp).astimezone(zone).date()
                if day in series:
                    series[day][key] += 1
    daily = [{"label": d.strftime("%b %d"), "weekday": d.strftime("%a"), **series[d]} for d in days]

    funnel = [
        dict(row) | {"rate": row["replies"] / row["sent"] if row["sent"] else 0.0}
        for row in conn.execute(
            "SELECT s.position, COUNT(CASE WHEN m.status IN ('sent', 'dry_run') THEN 1 END) AS sent,"
            " COUNT(m.replied_at) AS replies FROM steps s"
            " LEFT JOIN messages m ON m.step_id = s.id AND m.mode = ?"
            " WHERE s.campaign_id = ? GROUP BY s.id ORDER BY s.position",
            (mode, cid),
        )
    ]
    return {
        "daily": daily,
        "daily_top": _nice_ceiling(max(max(d["sent"], d["replies"]) for d in daily)),
        "funnel": funnel,
        "funnel_top": max([f["sent"] for f in funnel] + [1]),
        "rate_top": max([f["rate"] for f in funnel] + [0.0001]),
    }


def _lead_picker(conn, campaign_id: int, list_id: int | None = None) -> dict:
    """Eligible leads for the picker: id, email, status, sheet columns and lists; plus the lists
    to filter by (the campaign's own list first selected)."""
    rows = campaigns.eligible_leads(conn, campaign_id, include_contacted=True)
    memberships = lists.lists_of(conn)
    leads, columns = [], []
    for row in rows:
        fields = json.loads(row["fields"])
        for key in fields:
            if key not in columns:
                columns.append(key)
        leads.append(
            {
                "id": row["id"],
                "email": row["email"],
                "status": row["status"],
                "fields": fields,
                "lists": memberships.get(row["id"], []),
            }
        )
    return {
        "leads": leads,
        "columns": columns,
        "capped": len(rows) >= 5000,
        "lists": [{"id": r["id"], "name": r["name"]} for r in lists.all_lists(conn)],
        "list_id": list_id,
    }


def _template_variables(conn) -> list[str]:
    """Column names seen on recent leads, offered as {{variables}} in the editor."""
    keys = {"email"}
    for (fields,) in conn.execute("SELECT fields FROM leads ORDER BY id DESC LIMIT 200"):
        keys.update(json.loads(fields))
    return sorted(keys) + ["unsubscribe_url"]


def _bounded(form, key: str, low: int, high: int) -> int:
    try:
        value = int(form.get(key, ""))
    except ValueError:
        raise ValueError(f"{key.replace('_', ' ')} must be a number") from None
    if not low <= value <= high:
        raise ValueError(f"{key.replace('_', ' ')} must be between {low} and {high}")
    return value


def _nice_ceiling(value: int) -> int:
    """Smallest of 10, 20, 50, 100, 200, 500, ... that is >= value (a clean axis maximum)."""
    magnitude = 10
    while True:
        for step in (1, 2, 5):
            if step * magnitude >= value:
                return step * magnitude
        magnitude *= 10
