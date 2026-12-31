import json

import pytest
from conftest import make_campaign

from outreach_wise import campaigns, db, inbox, lists, sender, sheets, tracking
from outreach_wise.tracking import Progress

HEADER = ["Email", "First Name", "Channel Name", "Email sent", "Status", "Replied"]
ROW = ["lead1@leads.io", "Name1", "Channel 1", "FALSE", "Not contacted", "FALSE"]


def columns(conn):
    fields = json.loads(conn.execute("SELECT fields FROM leads WHERE id = 1").fetchone()[0])
    return tuple(fields.get(k) for k in ("email_sent", "second_email_sent", "status", "replied"))


@pytest.fixture
def sheet(conn, google):
    google.sheet = [HEADER, ROW]
    leads, _ = sheets.parse_rows(google.sheet)
    sheets.upsert_leads(conn, leads)
    return google.sheet


def test_sends_and_replies_update_the_sheets_columns(conn, cfg, google, account, clock, sheet):
    make_campaign(conn, live=True, leads=1, delay_days=1)
    assert columns(conn) == ("FALSE", None, "Not contacted", "FALSE")
    sender.run_send_cycle(conn, cfg, google)
    assert columns(conn) == ("TRUE", None, "Email sent", "FALSE")

    clock.advance(days=1, hours=1)
    conn.execute("UPDATE accounts SET next_send_at = NULL")
    sender.run_send_cycle(conn, cfg, google)
    assert len(google.sent) == 2
    assert columns(conn) == ("TRUE", None, "Second email sent", "FALSE")  # no such column here

    inbox.apply_outcome(conn, 1, "reply", clock())
    assert columns(conn) == ("TRUE", None, "Replied", "TRUE")


def test_a_sync_does_not_set_them_back(conn, cfg, google, account, sheet):
    make_campaign(conn, live=True, leads=1)
    sender.run_send_cycle(conn, cfg, google)
    leads, _ = sheets.parse_rows(sheet)
    assert sheets.upsert_leads(conn, leads) == (0, 0)
    assert columns(conn) == ("TRUE", None, "Email sent", "FALSE")


def test_dry_runs_change_nothing(conn, cfg, google, account, sheet):
    make_campaign(conn, leads=1)
    assert sender.run_send_cycle(conn, cfg, google) == 1
    assert columns(conn) == ("FALSE", None, "Not contacted", "FALSE")


def test_emails_sent_before_the_upgrade_are_caught_up_on_start(conn, cfg, google, account, sheet):
    make_campaign(conn, live=True, leads=1)
    sender.run_send_cycle(conn, cfg, google)
    old = json.dumps({"email": "lead1@leads.io", "email_sent": "FALSE", "status": "Not contacted"})
    conn.execute("UPDATE leads SET fields = ? WHERE id = 1", (old,))
    conn.commit()
    db.init_db(cfg.database_path)
    assert columns(conn) == ("TRUE", None, "Email sent", None)


def test_values_only_move_forward_and_other_wordings_are_kept():
    def after(fields, sent, replied=False):
        return tracking.apply(fields, Progress(sent, replied), {k: {v} for k, v in fields.items()})

    assert after({"first_name": "Jane"}, 2, True) == {"first_name": "Jane"}
    assert after({"status": "Second email sent"}, 1) == {"status": "Second email sent"}
    assert after({"status": "VIP"}, 1, True) == {"status": "VIP"}
    assert after({"email_sent": "TRUE"}, 0) == {"email_sent": "TRUE"}
    assert after({"email_sent": "no"}, 1) == {"email_sent": "yes"}
    assert after({"touches": "5"}, 2) == {"touches": "5"}
    assert after({"last_contacted": "soon"}, 1) == {"last_contacted": "soon"}


TRACKED = [
    "Email",
    "First Name",
    "Channel Name",
    "First contacted",
    "Last contacted",
    "Touches",
    "Second email sent",
]


def test_dates_and_touches_follow_the_sends(conn, cfg, google, account, clock):
    # lead2 shows the columns exist and how dates are written; lead1's cells are blank.
    rows = [
        TRACKED,
        ["lead1@leads.io", "Name1", "Channel 1"],
        ["lead2@leads.io", "Name2", "Channel 2", "05/10/2026", "18/10/2026", "1", "FALSE"],
    ]
    sheets.upsert_leads(conn, sheets.parse_rows(rows)[0])
    make_campaign(conn, live=True, leads=1, delay_days=1)

    def tracked():
        fields = json.loads(conn.execute("SELECT fields FROM leads WHERE id = 1").fetchone()[0])
        return tuple(
            fields.get(k) for k in ("first_contacted", "last_contacted", "touches", "second_email_sent")
        )

    assert tracked() == (None, None, None, None)
    sender.run_send_cycle(conn, cfg, google)
    assert tracked() == ("21/10/2026", "21/10/2026", "1", None)
    clock.advance(days=1, hours=1)
    conn.execute("UPDATE accounts SET next_send_at = NULL")
    sender.run_send_cycle(conn, cfg, google)
    assert tracked() == ("21/10/2026", "22/10/2026", "2", "TRUE")
    assert len(google.sent) == 2


def test_earlier_and_later_dates_in_the_sheet_win():
    sheet = {"first_contacted": "2026-10-01", "last_contacted": "2026-10-02"}
    done = Progress(1, False, db.parse("2026-10-21 10:00:00").date(), db.parse("2026-10-21 10:00:00").date())
    assert tracking.apply(sheet, done, {k: {v} for k, v in sheet.items()}) == {
        "first_contacted": "2026-10-01",
        "last_contacted": "2026-10-21",
    }


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"email_sent": "TRUE"}, "contacted"),
        ({"status": "Contacted"}, "contacted"),
        ({"status": "Clicked link"}, "contacted"),
        ({"touches": "1"}, "contacted"),
        ({"first_contacted": "22/10/2026"}, "contacted"),
        ({"email_sent": "TRUE", "replied": "TRUE"}, "replied"),
        ({"email_sent": "FALSE", "status": "Not contacted", "replied": "FALSE", "touches": "0"}, "new"),
        ({"status": "VIP"}, "new"),
    ],
)
def test_marks_in_the_sheet_make_a_lead_contacted(conn, fields, status):
    lists.upsert(conn, [{"email": "a@leads.io", "fields": fields}])
    assert conn.execute("SELECT status FROM leads").fetchone()[0] == status
    campaign_id = campaigns.create(conn, "Test")
    assert campaigns.enroll(conn, campaign_id) == (status == "new")


def test_a_lead_marked_in_the_sheet_after_enrolling_is_not_emailed(conn, cfg, google, account, sheet):
    campaign_id = make_campaign(conn, live=True, leads=1)
    sheets.upsert_leads(conn, sheets.parse_rows([HEADER, [*ROW[:3], "TRUE", "Email sent", "FALSE"]])[0])
    assert conn.execute("SELECT COUNT(*) FROM enrollments").fetchone()[0] == 0
    campaigns.go_live(conn, campaign_id)
    assert sender.run_send_cycle(conn, cfg, google) == 0
    assert google.sent == []


def test_our_own_marks_do_not_end_the_follow_ups(conn, cfg, google, account, sheet):
    make_campaign(conn, live=True, leads=1)
    sender.run_send_cycle(conn, cfg, google)
    # Crash between recording the send and updating the lead.
    conn.execute("UPDATE leads SET status = 'new'")
    conn.commit()
    db.init_db(cfg.database_path)
    assert conn.execute("SELECT status FROM leads").fetchone()[0] == "contacted"
    assert conn.execute("SELECT status FROM enrollments").fetchone()[0] == "active"


def test_a_contacted_lead_added_on_purpose_stays_through_a_sync(conn, cfg, google, account):
    rows = sheets.parse_rows([HEADER, [*ROW[:3], "TRUE", "Email sent", "FALSE"]])[0]
    sheets.upsert_leads(conn, rows)
    campaign_id = campaigns.create(conn, "Again")
    assert campaigns.enroll(conn, campaign_id, include_contacted=True, lead_ids=[1]) == 1
    sheets.upsert_leads(conn, rows)
    assert conn.execute("SELECT COUNT(*) FROM enrollments").fetchone()[0] == 1
