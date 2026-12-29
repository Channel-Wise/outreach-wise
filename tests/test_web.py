import re

import pytest
from conftest import add_leads, make_campaign

from outreach_wise import campaigns, db, sender
from outreach_wise.security import unsubscribe_token
from outreach_wise.web import create_app


@pytest.fixture
def client(cfg, conn, google, monkeypatch):
    monkeypatch.setattr("outreach_wise.web.time.sleep", lambda _: None)
    return create_app(cfg, google).test_client()


def login(client):
    assert client.post("/login", data={"password": "correct horse"}).status_code == 302
    with client.session_transaction() as session:
        return session["csrf"]


def test_pages_require_login(client):
    response = client.get("/campaigns")
    assert response.status_code == 302 and "/login" in response.headers["Location"]
    assert client.post("/login", data={"password": "nope"}).status_code == 200


def test_posts_require_csrf_token(client):
    login(client)
    assert client.post("/settings/pause").status_code == 400
    assert client.post("/settings/pause", data={"csrf": "wrong"}).status_code == 400


def test_every_page_renders(client, conn, cfg, google, account):
    make_campaign(conn, leads=3)
    sender.run_send_cycle(conn, cfg, google)
    login(client)
    for path in [
        "/",
        "/leads",
        "/leads?status=new&q=lead",
        "/leads/1",
        "/campaigns",
        "/campaigns/1",
        "/campaigns/1/preview",
        "/activity",
        "/activity?kind=dry_run",
        "/suppressions",
        "/settings",
        "/emails",
        "/emails?view=queue",
        "/emails?mode=all&status=failed&q=x",
        "/templates",
    ]:
        response = client.get(path)
        assert response.status_code == 200, path
    assert b"Hi Name1" in client.get("/campaigns/1/preview").data


def test_preview_points_out_renamed_columns(client, conn):
    make_campaign(conn, leads=1)
    conn.execute(
        "UPDATE variants SET body = 'Merhaba {{kanal_ad}}' WHERE id = (SELECT MIN(id) FROM variants)"
    )
    conn.execute("""UPDATE leads SET fields = '{"first_name": "Eren", "kanal_adi": "Eren''in Mutfağı"}'""")
    db.set_kv(conn, campaigns.RENAMED_COLUMNS, {"kanal_ad": "kanal_adi"})
    conn.commit()
    login(client)
    page = client.get("/campaigns/1/preview").get_data(as_text=True)
    assert "Merhaba Eren&#39;in Mutfağı" in page
    assert "<code>{{kanal_ad}}</code> is now <code>{{kanal_adi}}</code>" in page


def hidden_columns(page: str, picker: str) -> list[str]:
    """Column names a picker's generated stylesheet hides."""
    css = page.split(f'<style data-cp-style="{picker}">')[1].split("</style>")[0]
    unescape = lambda name: re.sub(r"\\([0-9a-f]+) ", lambda m: chr(int(m[1], 16)), name)  # noqa: E731
    return [unescape(rule.split('"')[1]) for rule in css.split("}") if rule]


def test_leads_table_column_picker(client, conn):
    make_campaign(conn, leads=2)
    fields = (
        '{"first_name": "Ada", "a": "1", "b": "2", "c": "3", "work_email": "x@acme.test", "zeta": "last"}'
    )
    conn.execute("UPDATE leads SET fields = ?", (fields,))
    conn.commit()
    token = login(client)

    # By default: the first four fields (extra email columns skipped). Every field is still on
    # the page, so it can be shown without a reload, and the picker lists them all.
    page = client.get("/leads").get_data(as_text=True)
    assert hidden_columns(page, "leads") == ["work_email", "zeta"]
    assert '<th data-col="zeta"' in page and 'value="zeta"' in page and "<code>{{zeta}}</code>" in page
    assert ">4/6<" in page

    response = client.post(
        "/leads/columns",
        data={
            "csrf": token,
            "offered": ["first_name", "a", "b", "c", "work_email", "zeta", "@status", "@added"],
            "col": ["zeta", "work_email", "@status"],
        },
        headers={"X-Requested-With": "fetch"},
    )
    assert response.get_json() == {"ok": True}
    page = client.get("/leads").get_data(as_text=True)
    assert hidden_columns(page, "leads") == ["first_name", "a", "b", "c", "@added"]

    # Reset goes back to the defaults.
    response = client.post("/leads/columns", data={"csrf": token, "action": "reset", "next": "/leads"})
    assert response.status_code == 302
    assert hidden_columns(client.get("/leads").get_data(as_text=True), "leads") == ["work_email", "zeta"]


def test_column_choice_is_shared_by_every_lead_table(client, conn):
    campaign_id = make_campaign(conn, leads=2)
    add_leads(conn, 1, domain="other.test")  # not enrolled, so listed in the "Add leads" picker
    conn.execute(
        """UPDATE leads SET fields = '{"first_name": "Ada", "a": "1", "b": "2", "c": "3", "zeta": "z"}'"""
    )
    conn.commit()
    token = login(client)
    page = client.get(f"/campaigns/{campaign_id}").get_data(as_text=True)
    assert "zeta" in hidden_columns(page, "enrolled")
    assert '<td class="truncate" style="max-width:220px" data-col="zeta" title="z">z</td>' in page

    # Show "zeta" and hide "Next send" from the campaign's table...
    client.post(
        "/leads/columns",
        data={
            "csrf": token,
            "offered": ["first_name", "zeta", "@status", "@next_send"],
            "col": ["zeta", "@status"],
        },
    )
    page = client.get(f"/campaigns/{campaign_id}").get_data(as_text=True)
    assert hidden_columns(page, "enrolled") == ["first_name", "@next_send"]
    assert hidden_columns(page, "picker") == ["first_name"]
    # ...and the Leads page follows; a column it never offered keeps its own default.
    assert hidden_columns(client.get("/leads").get_data(as_text=True), "leads") == ["first_name"]


def test_leads_sort_by_any_column(client, conn):
    make_campaign(conn, leads=4)
    subs = {1: "3810", 2: "1,200", 3: "", 4: "950"}
    for lead_id, value in subs.items():
        conn.execute(
            "UPDATE leads SET fields = json_set(fields, '$.subscribers', ?) WHERE id = ?", (value, lead_id)
        )
    conn.commit()
    login(client)

    def order(query):
        page = client.get(f"/leads?{query}").get_data(as_text=True)
        return [int(chunk.split('"')[0]) for chunk in page.split('name="lead_id" value="')[1:]]

    # Numbers sort by value (not as text), blanks go last in both directions.
    assert order("sort=subscribers&dir=asc") == [4, 2, 1, 3]
    assert order("sort=subscribers&dir=desc") == [1, 2, 4, 3]
    assert order("sort=email&dir=asc") == [1, 2, 3, 4]
    assert order("") == [4, 3, 2, 1]  # newest first by default
    assert order("sort=nope") == [4, 3, 2, 1]  # unknown columns are ignored
    page = client.get("/leads?sort=subscribers&dir=asc").get_data(as_text=True)
    assert 'aria-sort="ascending"' in page and "sort=subscribers&amp;dir=desc" in page  # next click flips


def test_emails_log_columns_and_sort(client, conn, cfg, google, account):
    make_campaign(conn, leads=2)
    sender.run_send_cycle(conn, cfg, google)
    conn.execute("UPDATE leads SET fields = json_set(fields, '$.tier', CASE id WHEN 1 THEN 'b' ELSE 'a' END)")
    conn.commit()
    token = login(client)
    page = client.get("/emails?mode=all").get_data(as_text=True)
    # Lead fields are offered but hidden by default here, and the choice is its own (not the
    # lead tables'): showing "tier" in the log leaves the Leads page alone.
    assert "tier" in hidden_columns(page, "emails") and 'name="scope" value="emails"' in page
    client.post(
        "/leads/columns",
        data={"csrf": token, "scope": "emails", "offered": ["tier", "first_name"], "col": ["tier"]},
    )
    page = client.get("/emails?mode=all&sort=tier&dir=asc").get_data(as_text=True)
    assert "tier" not in hidden_columns(page, "emails")
    assert page.index("lead2@leads.io") < page.index("lead1@leads.io")  # a before b
    assert db.get_kv(conn, "leads_columns") is None and db.get_kv(conn, "emails_columns")["shown"] == ["tier"]
    assert client.post("/leads/columns", data={"csrf": token, "scope": "nope"}).status_code == 400


def test_activity_sorts_on_the_server_and_tables_load_everywhere(client, conn):
    for kind, message in [("sync", "b synced"), ("send", "a sent"), ("reply", "c replied")]:
        db.log_event(conn, kind, message)
    conn.commit()
    login(client)
    page = client.get("/activity?sort=@what&dir=asc").get_data(as_text=True)
    assert page.index("a sent") < page.index("b synced") < page.index("c replied")
    assert 'aria-sort="ascending"' in page
    page = client.get("/activity").get_data(as_text=True)  # newest first by default
    assert page.index("c replied") < page.index("a sent") < page.index("b synced")
    # Every page loads the one tables module (sorting and row details for any table).
    for path in ["/activity", "/campaigns", "/emails?view=queue", "/suppressions", "/"]:
        assert "/static/tables.js" in client.get(path).get_data(as_text=True), path


def test_campaign_editing_flow(client, conn):
    token = login(client)
    response = client.post("/campaigns", data={"csrf": token, "name": "October creators"})
    assert response.status_code == 302
    step = conn.execute("SELECT * FROM steps WHERE position = 1").fetchone()
    variant = conn.execute("SELECT * FROM variants WHERE step_id = ?", (step["id"],)).fetchone()
    client.post(
        f"/variants/{variant['id']}",
        data={"csrf": token, "subject": "Hey {{first_name|there}}", "body": "Body", "active": "on"},
    )
    assert (
        conn.execute("SELECT subject FROM variants WHERE id = ?", (variant["id"],)).fetchone()[0]
        == "Hey {{first_name|there}}"
    )
    client.post(f"/steps/{step['id']}/variants", data={"csrf": token})
    assert conn.execute("SELECT COUNT(*) FROM variants WHERE step_id = ?", (step["id"],)).fetchone()[0] == 2
    client.post("/campaigns/1/steps", data={"csrf": token})
    assert conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0] == 3


def test_going_live_needs_explicit_approval(client, conn, account):
    make_campaign(conn, leads=2)
    token = login(client)
    client.post("/campaigns/1/go-live", data={"csrf": token, "approve": "yes", "confirm_name": "wrong"})
    assert conn.execute("SELECT mode FROM campaigns").fetchone()[0] == "dry_run"
    client.post("/campaigns/1/go-live", data={"csrf": token, "confirm_name": "Test campaign"})
    assert conn.execute("SELECT mode FROM campaigns").fetchone()[0] == "dry_run"
    client.post(
        "/campaigns/1/go-live", data={"csrf": token, "approve": "yes", "confirm_name": "Test campaign"}
    )
    assert conn.execute("SELECT mode, approved_at IS NOT NULL FROM campaigns").fetchone()[:] == ("live", 1)


def test_going_live_is_blocked_without_an_inbox(client, conn):
    make_campaign(conn, leads=1)
    token = login(client)
    client.post(
        "/campaigns/1/go-live", data={"csrf": token, "approve": "yes", "confirm_name": "Test campaign"}
    )
    assert conn.execute("SELECT mode FROM campaigns").fetchone()[0] == "dry_run"


def test_public_unsubscribe_page(client, conn, cfg):
    make_campaign(conn, leads=1)
    token = unsubscribe_token(cfg.secret_key, 1)
    assert b"Unsubscribe?" in client.get(f"/u/{token}").data
    assert conn.execute("SELECT status FROM leads").fetchone()[0] == "new"  # GET alone changes nothing
    assert b"unsubscribed" in client.post(f"/u/{token}").data  # also RFC 8058 one-click
    assert conn.execute("SELECT status FROM leads").fetchone()[0] == "unsubscribed"
    assert db.is_suppressed(conn, "lead1@leads.io")
    assert client.get("/u/forged-token").status_code == 404


def test_delete_leads(client, conn, cfg, google, account):
    make_campaign(conn, live=True, leads=3)
    sender.run_send_cycle(conn, cfg, google)  # one real email (lead 1), then the pacing gap
    sent = {
        r[0] for r in conn.execute("SELECT lead_id FROM messages WHERE mode = 'live' AND status = 'sent'")
    }
    assert sent
    token = login(client)
    page = client.get("/leads").get_data(as_text=True)
    assert 'name="lead_id" value="1"' in page and "Select leads to add them to a list or delete them." in page
    assert 'action="/leads/delete"' in client.get("/leads/2").get_data(as_text=True)

    response = client.post(
        "/leads/delete", data={"csrf": token, "lead_id": ["1", "2", "3"], "next": "/leads?q=x"}
    )
    assert response.status_code == 302 and response.headers["Location"].endswith("/leads?q=x")
    left = {r[0] for r in conn.execute("SELECT id FROM leads")}
    assert left == sent  # leads that got a real email are kept
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM enrollments WHERE lead_id NOT IN (SELECT id FROM leads)"
        ).fetchone()[0]
        == 0
    )
    assert "already got a real email" in client.get("/leads").get_data(as_text=True)


def test_pause_all_sending(client, conn):
    token = login(client)
    client.post("/settings/pause", data={"csrf": token})
    assert db.get_settings(conn)["sending_paused"] is True


def test_queue_page_shows_estimates_for_live_campaigns(client, conn, account):
    make_campaign(conn, live=True, leads=2)
    login(client)
    assert client.get("/queue").headers["Location"].endswith("/emails?view=queue")  # old link
    page = client.get("/emails?view=queue").data.decode()
    assert "lead1@leads.io" in page and "≈" in page and "/ 40 today" in page


def test_emails_page_lists_sent_emails(client, conn, cfg, google, account):
    make_campaign(conn, live=True, leads=2)
    sender.run_send_cycle(conn, cfg, google)
    conn.execute("UPDATE messages SET replied_at = created_at")
    message = conn.execute("SELECT * FROM messages").fetchone()
    conn.execute(
        "INSERT INTO inbound (gmail_id, kind, snippet, lead_id, enrollment_id, received_at)"
        " VALUES ('r1', 'reply', 'Sounds good, call me', ?, ?, ?)",
        (message["lead_id"], message["enrollment_id"], message["created_at"]),
    )
    conn.commit()
    login(client)
    page = client.get("/emails").data.decode()
    assert message["to_email"] in page and "Hello Name1!" in page  # the body opens in place
    assert "Sounds good, call me" in page and 'href="/emails?view=queue"' in page
    assert message["to_email"] not in client.get("/emails?mode=dry_run").data.decode()
    assert message["to_email"] not in client.get("/emails?q=nothing-matches").data.decode()
    assert message["to_email"] in client.get("/emails?status=replied&campaign=1").data.decode()

    conn.execute("UPDATE messages SET bounced_at = created_at, replied_at = NULL")
    conn.execute("UPDATE inbound SET kind = 'bounce', snippet = 'Address not found'")
    conn.commit()
    page = client.get("/emails?status=bounced").data.decode()
    assert message["to_email"] in page and "Address not found" in page and ">bounced<" in page
    assert message["to_email"] not in client.get("/emails?status=sent").data.decode()  # delivered only


def test_theme_setting_applies_to_every_page(client, conn):
    # Dark (Channel Wise's default) until changed; the sign-in page follows the setting too.
    assert 'data-theme="dark" data-mode="dark"' in client.get("/login").get_data(as_text=True)
    token = login(client)
    response = client.post(
        "/settings",
        data={"csrf": token, "section": "appearance", "theme": "light"},
        headers={"X-Requested-With": "fetch"},
    )
    assert response.get_json() == {"ok": True}
    assert db.get_settings(conn)["theme"] == "light"
    page = client.get("/settings").get_data(as_text=True)
    assert 'data-theme="light" data-mode="light"' in page and 'value="light" checked' in page
    # "Match system" is resolved in the browser, so the page starts dark and a script decides.
    client.post("/settings", data={"csrf": token, "section": "appearance", "theme": "system"})
    page = client.get("/").get_data(as_text=True)
    assert 'data-theme="system" data-mode="dark"' in page and "prefers-color-scheme: light" in page
    client.post("/settings", data={"csrf": token, "section": "appearance", "theme": "neon"})
    assert db.get_settings(conn)["theme"] == "system"  # unknown values are refused


def test_inboxes_are_chosen_when_going_live_and_in_campaign_settings(client, conn, account):
    second = conn.execute(
        "INSERT INTO accounts (email, refresh_token, daily_limit, created_at) VALUES ('second@sender.io', '', 40, ?)",
        (db.iso(db.now()),),
    ).lastrowid
    make_campaign(conn)
    token = login(client)
    page = client.get("/campaigns/1/preview").get_data(as_text=True)
    assert "Send from" in page and "second@sender.io" in page

    approve = {"csrf": token, "approve": "yes", "confirm_name": "Test campaign"}
    client.post("/campaigns/1/go-live", data={**approve, "inboxes": "chosen"})  # nothing ticked
    assert campaigns.get(conn, 1)["mode"] == "dry_run"
    client.post("/campaigns/1/go-live", data={**approve, "inboxes": "chosen", "account_id": second})
    assert campaigns.get(conn, 1)["mode"] == "live"
    assert [a["id"] for a in campaigns.inboxes(conn, 1)["usable"]] == [second]

    settings = {"csrf": token, "name": "Renamed"}
    client.post("/campaigns/1/settings", data=settings)  # a form without the picker changes nothing
    assert [a["id"] for a in campaigns.inboxes(conn, 1)["usable"]] == [second]
    client.post("/campaigns/1/settings", data={**settings, "inboxes": "all"})
    assert campaigns.inboxes(conn, 1)["all"]


def test_paused_chosen_inbox_blocks_going_live_until_another_is_saved(client, conn, account):
    second = conn.execute(
        "INSERT INTO accounts (email, refresh_token, enabled, daily_limit, created_at)"
        " VALUES ('second@sender.io', '', 0, 40, ?)",
        (db.iso(db.now()),),
    ).lastrowid
    make_campaign(conn)
    campaigns.set_inboxes(conn, 1, False, [second])
    conn.commit()
    token = login(client)
    page = client.get("/campaigns/1/preview").get_data(as_text=True)
    assert "Save inboxes" in page and "Approve &amp; go live" not in page
    client.post(
        "/campaigns/1/inboxes", data={"csrf": token, "inboxes": "chosen", "account_id": account["id"]}
    )
    assert "Approve &amp; go live" in client.get("/campaigns/1/preview").get_data(as_text=True)


def test_inbox_picker_without_inboxes_points_to_settings(client, conn):
    make_campaign(conn)
    login(client)
    page = client.get("/campaigns/1").get_data(as_text=True)
    assert "Connect an inbox" in page and 'name="inboxes"' not in page
