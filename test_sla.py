"""Tests for SLA timers, ticket tags, advanced search and filters,
and time tracking.

Run with:  python3 test_sla.py
Uses a temporary database, so it never touches the real helpdesk.db.
Demo logins are on here (local testing).
"""
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta

# These tests run against a local throwaway database, never Turso.
os.environ.pop("TURSO_DATABASE_URL", None)
os.environ.pop("TURSO_AUTH_TOKEN", None)
os.environ["ALLOW_DEMO_LOGINS"] = "1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as app_module

tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp.close()
app_module.DB_PATH = tmp.name
app_module.app.config["TESTING"] = True
with app_module.app.app_context():
    app_module.init_db()

client = app_module.app.test_client()
passed = 0


def check(name, condition):
    global passed
    assert condition, f"FAILED: {name}"
    passed += 1
    print(f"  ok — {name}")


def db():
    conn = sqlite3.connect(tmp.name)
    conn.row_factory = sqlite3.Row
    return conn


def make_ticket(created_at, priority, status="Open", first_response_at=None):
    """A plain ticket row for the SLA maths, made at created_at."""
    return {
        "created_at": created_at,
        "created_date": created_at[:10],
        "priority": priority,
        "status": status,
        "first_response_at": first_response_at,
    }


print("Testing SLA timers, tags, filters and time tracking...")

# 1. SLA due times per priority, counted from when the ticket was made.
#    Urgent 1h/8h, High 4h/24h, Medium 8h/48h, Low 24h/72h.
base = "2026-12-09T10:00:00"
due = app_module.sla_due_times(make_ticket(base, "Urgent"))
check("Urgent first reply due in 1 hour",
      due[0] == datetime(2026, 12, 9, 11, 0))
check("Urgent fix due in 8 hours",
      due[1] == datetime(2026, 12, 9, 18, 0))
due = app_module.sla_due_times(make_ticket(base, "High"))
check("High first reply due in 4 hours",
      due[0] == datetime(2026, 12, 9, 14, 0))
check("High fix due in 24 hours",
      due[1] == datetime(2026, 12, 10, 10, 0))
due = app_module.sla_due_times(make_ticket(base, "Medium"))
check("Medium first reply due in 8 hours",
      due[0] == datetime(2026, 12, 9, 18, 0))
check("Medium fix due in 48 hours",
      due[1] == datetime(2026, 12, 11, 10, 0))
due = app_module.sla_due_times(make_ticket(base, "Low"))
check("Low first reply due in 24 hours",
      due[0] == datetime(2026, 12, 10, 10, 0))
check("Low fix due in 72 hours",
      due[1] == datetime(2026, 12, 12, 10, 0))

# 2. Overdue flags: before the time is up it says "Due in ...",
#    after it says "Overdue". A fixed ticket is never overdue.
info = app_module.sla_info(
    make_ticket(base, "Urgent"), now=datetime(2026, 12, 9, 10, 30))
check("Urgent ticket 30 minutes in says Due in 30m",
      info["due_text"] == "Due in 30m" and not info["overdue"])
info = app_module.sla_info(
    make_ticket(base, "Urgent"), now=datetime(2026, 12, 9, 12, 0))
check("Urgent ticket past the reply time is overdue",
      info["overdue"] and info["response_overdue"]
      and info["due_text"] == "Overdue")
info = app_module.sla_info(
    make_ticket(base, "Urgent", status="Resolved"),
    now=datetime(2026, 12, 9, 12, 0))
check("resolved ticket is never overdue",
      not info["overdue"] and info["due_text"] == "")
info = app_module.sla_info(
    make_ticket(base, "Urgent", first_response_at="2026-12-09T10:30:00"),
    now=datetime(2026, 12, 9, 12, 0))
check("ticket with a first reply is not reply-overdue",
      not info["response_overdue"] and not info["overdue"])
check("ticket with a first reply counts down to the fix time",
      info["due_text"] == "Due in 6h 0m")
info = app_module.sla_info(
    make_ticket(base, "Urgent", first_response_at="2026-12-09T10:30:00"),
    now=datetime(2026, 12, 9, 19, 0))
check("ticket past the fix time is fix-overdue",
      info["resolve_overdue"] and info["overdue"])
# An old ticket with only a date counts as made at midnight.
old = {"created_date": "2026-12-01", "priority": "Medium",
       "status": "Open", "first_response_at": None}
due = app_module.sla_due_times(old)
check("old ticket with only a date counts from midnight",
      due[0] == datetime(2026, 12, 1, 8, 0))
check("old open ticket is overdue",
      app_module.sla_info(old, now=datetime(2026, 12, 9))["overdue"])

# 3. Log in as demo, then create a ticket: it gets a created_at time.
r = client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)
check("demo login works", b"Dashboard" in r.data)
r = client.post("/tickets/new", data={
    "title": "SLA test ticket",
    "description": "A ticket to test the timers on.",
    "customer_id": "1", "staff_id": "2",
    "category": "Hardware", "priority": "Urgent",
}, follow_redirects=True)
check("new ticket lands on its detail page", b"SLA test ticket" in r.data)
conn = db()
sla_ticket = conn.execute(
    "SELECT id, created_at, created_date, resolved_at FROM tickets"
    " WHERE title = 'SLA test ticket'").fetchone()
sla_id = sla_ticket["id"]
check("new ticket has a created_at time",
      sla_ticket["created_at"] is not None
      and sla_ticket["created_at"].startswith(date.today().isoformat()))
check("new ticket has no resolved_at yet", sla_ticket["resolved_at"] is None)
conn.close()

# 4. resolved_at is set when a ticket is fixed, cleared on reopen.
r = client.post(f"/tickets/{sla_id}/status", data={"status": "Resolved"}, follow_redirects=True)
conn = db()
row = conn.execute("SELECT status, resolved_at FROM tickets WHERE id = ?", (sla_id,)).fetchone()
check("Resolved sets resolved_at", row["status"] == "Resolved" and row["resolved_at"] is not None)
conn.close()
r = client.post(f"/tickets/{sla_id}/status", data={"status": "Open"}, follow_redirects=True)
conn = db()
row = conn.execute("SELECT status, resolved_at FROM tickets WHERE id = ?", (sla_id,)).fetchone()
check("reopening clears resolved_at", row["status"] == "Open" and row["resolved_at"] is None)
conn.close()
r = client.post(f"/tickets/{sla_id}/status", data={"status": "Closed"}, follow_redirects=True)
conn = db()
row = conn.execute("SELECT status, resolved_at FROM tickets WHERE id = ?", (sla_id,)).fetchone()
check("Closed sets resolved_at too", row["status"] == "Closed" and row["resolved_at"] is not None)
conn.close()

# 5. Overdue list on the dashboard: an old open Urgent ticket shows
#    up with the target it missed; an old fixed ticket does not.
conn = db()
conn.execute("UPDATE tickets SET created_at = ?, status = 'Open'"
             " WHERE id = ?", ("2026-12-06T09:00:00", sla_id))
conn.execute(
    "INSERT INTO tickets (business_id, user_id, title, description,"
    " customer_id, staff_id, category, priority, status, created_date,"
    " created_at, resolved_at)"
    " VALUES (1, 1, 'SLA old resolved', 'Fixed long ago.', 1, 1,"
    " 'Hardware', 'Urgent', 'Resolved', '2026-12-01',"
    " '2026-12-01T09:00:00', '2026-12-01T10:00:00')")
conn.commit()
conn.close()
r = client.get("/dashboard")
check("dashboard has an Overdue section", b"Overdue" in r.data)
check("overdue ticket lists the missed first reply",
      "SLA test ticket</a> — missed first reply".encode() in r.data)
check("old fixed ticket is not in the Overdue list",
      "SLA old resolved</a> — missed".encode() not in r.data)

# 6. The ticket list shows Due in / Overdue, and the detail page
#    shows the two due times.
r = client.get("/tickets")
check("ticket list shows Overdue for old open tickets", b"Overdue" in r.data)
r = client.post("/tickets/new", data={
    "title": "SLA fresh low ticket",
    "description": "Made just now, so nothing is overdue.",
    "customer_id": "1", "staff_id": "",
    "category": "Other", "priority": "Low",
}, follow_redirects=True)
check("fresh ticket detail shows its due times",
      b"First reply due" in r.data and b"Fix due" in r.data)
r = client.get("/tickets")
check("ticket list shows Due in for a fresh ticket", b"Due in" in r.data)

# 7. Tags: add, no duplicates, filter by tag, remove.
r = client.post("/tickets/1/tags/add", data={"tag": "printer"}, follow_redirects=True)
check("tag shows on the ticket detail page", b"<span>printer</span>" in r.data)
conn = db()
count = conn.execute(
    "SELECT COUNT(*) FROM ticket_tags WHERE ticket_id = 1 AND tag = 'printer'").fetchone()[0]
check("tag saved once in the database", count == 1)
conn.close()
r = client.post("/tickets/1/tags/add", data={"tag": "printer"}, follow_redirects=True)
conn = db()
count = conn.execute(
    "SELECT COUNT(*) FROM ticket_tags WHERE ticket_id = 1 AND tag = 'printer'").fetchone()[0]
check("adding the same tag twice does not duplicate it", count == 1)
conn.close()
r = client.get("/tickets?tag=printer")
check("filter by tag shows the tagged ticket", b"Printer will not print" in r.data)
check("filter by tag hides untagged tickets", b"Email password reset" not in r.data)
r = client.get("/tickets?tag=nosuchtag")
check("filter by a tag nobody has shows no tickets", b"Printer will not print" not in r.data)
r = client.post("/tickets/1/tags/remove", data={"tag": "printer"}, follow_redirects=True)
check("removed tag is gone from the detail page", b"<span>printer</span>" not in r.data)
conn = db()
count = conn.execute("SELECT COUNT(*) FROM ticket_tags WHERE ticket_id = 1").fetchone()[0]
check("removed tag is gone from the database", count == 0)
conn.close()
# Tag again for the combined-filter checks below.
client.post("/tickets/1/tags/add", data={"tag": "printer"}, follow_redirects=True)

# 8. Advanced filters, each alone.
r = client.get("/tickets?staff_id=1")
check("filter by staff shows that staff member's tickets", b"Printer will not print" in r.data)
check("filter by staff hides other staff tickets", b"Email password reset" not in r.data)
r = client.get("/tickets?customer_id=1")
check("filter by customer shows that customer's tickets", b"Printer will not print" in r.data)
check("filter by customer hides other customers' tickets", b"Email password reset" not in r.data)
r = client.get("/tickets?from=2026-12-03&to=2026-12-03")
check("date range shows tickets from that day", b"Computer will not turn on" in r.data)
check("date range hides tickets from other days", b"Printer will not print" not in r.data)
r = client.get("/tickets?from=2026-12-05")
check("from date alone shows that day and later", b"Cannot log in to the shared drive" in r.data)
check("from date alone hides earlier tickets", b"Printer will not print" not in r.data)
r = client.get("/tickets?to=2026-11-28")
check("to date alone shows that day and earlier", b"Mouse and keyboard not working" in r.data)
check("to date alone hides later tickets", b"Printer will not print" not in r.data)

# 9. Filters combined.
r = client.get("/tickets?staff_id=1&customer_id=1")
check("staff + customer shows only tickets matching both", b"Printer will not print" in r.data)
check("staff + customer hides a ticket matching only one", b"Slow internet in the office" not in r.data)
r = client.get("/tickets?staff_id=1&status=Closed")
check("staff + status shows the closed ticket for that staff", b"Old laptop needs a new battery" in r.data)
check("staff + status hides the open ticket for that staff", b"Printer will not print" not in r.data)
r = client.get("/tickets?tag=printer&status=Closed")
check("tag + status hides a tagged ticket with the wrong status", b"Printer will not print" not in r.data)
r = client.get("/tickets?tag=printer&status=Open")
check("tag + status shows a tagged ticket with the right status", b"Printer will not print" in r.data)
r = client.get("/tickets?q=printer&staff_id=1&from=2026-12-01&to=2026-12-01")
check("search + staff + date range together still find the ticket", b"Printer will not print" in r.data)
r = client.get("/tickets?q=printer&staff_id=2")
check("search + staff together hide a ticket with the wrong staff", b"Printer will not print" not in r.data)

# 10. Time tracking: add time, totals add up, bad input is refused.
r = client.post("/tickets/1/time/add", data={"minutes": "90", "note": "Replaced the cable"}, follow_redirects=True)
check("time entry shows the total as 1h 30m", b"Time spent: 1h 30m" in r.data)
check("time entry note shows on the detail page", b"Replaced the cable" in r.data)
r = client.post("/tickets/1/time/add", data={"minutes": "30", "note": ""}, follow_redirects=True)
check("second entry brings the total to 2h 0m", b"Time spent: 2h 0m" in r.data)
conn = db()
total = conn.execute(
    "SELECT COALESCE(SUM(minutes), 0) FROM time_entries WHERE ticket_id = 1").fetchone()[0]
entry = conn.execute(
    "SELECT * FROM time_entries WHERE ticket_id = 1 AND minutes = 90").fetchone()
check("time entries add up to 120 minutes in the database", total == 120)
check("time entry records who logged it and today's date",
      entry["user_id"] == 1 and entry["entry_date"] == date.today().isoformat())
conn.close()
r = client.post("/tickets/1/time/add", data={"minutes": "0", "note": "Nothing"}, follow_redirects=True)
check("0 minutes is refused with a plain message", b"more than 0" in r.data)
conn = db()
count = conn.execute("SELECT COUNT(*) FROM time_entries WHERE ticket_id = 1").fetchone()[0]
check("refused time entry is not saved", count == 2)
conn.close()
client.get("/logout")
r = client.post("/tickets/1/time/add", data={"minutes": "15"}, follow_redirects=False)
check("logged out, adding time redirects to login", r.status_code == 302 and "/login" in r.headers["Location"])
client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)

# 11. record_first_response: does nothing while the replies table
#     does not exist, then works once it does.
conn = db()
demo_bid = conn.execute("SELECT business_id FROM users WHERE email = 'demo@helpdesk.com'").fetchone()["business_id"]
conn.close()
check("no first reply time without the replies table",
      app_module.record_first_response(db(), demo_bid, 1) is False)
conn = db()
conn.execute("CREATE TABLE ticket_replies (id INTEGER PRIMARY KEY, ticket_id INTEGER, body TEXT)")
conn.commit()
conn.close()
check("first reply time is set once the replies table exists",
      app_module.record_first_response(db(), demo_bid, 1) is True)
conn = db()
row = conn.execute("SELECT first_response_at FROM tickets WHERE id = 1").fetchone()
check("first_response_at is saved in the database", row["first_response_at"] is not None)
conn.close()
check("a second first reply does not overwrite the first",
      app_module.record_first_response(db(), demo_bid, 1) is False)

# 12. Cross-business isolation: a second business sees none of the
#     demo business's tags, time, or overdue tickets.
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Other Shop", "name": "Other Owner",
    "email": "other@shop.example", "password": "otherpass1",
}, follow_redirects=True)
check("second business signs up", b"Other Shop" in r.data)
r = client.get("/tickets/1")
check("second business cannot open the demo ticket", b"Printer will not print" not in r.data)
r = client.post("/tickets/1/tags/add", data={"tag": "sneaky"}, follow_redirects=True)
conn = db()
count = conn.execute("SELECT COUNT(*) FROM ticket_tags WHERE tag = 'sneaky'").fetchone()[0]
check("second business cannot add a tag to the demo ticket", count == 0)
conn.close()
r = client.post("/tickets/1/time/add", data={"minutes": "60", "note": "Sneaky"}, follow_redirects=True)
conn = db()
count = conn.execute("SELECT COUNT(*) FROM time_entries WHERE note = 'Sneaky'").fetchone()[0]
check("second business cannot log time on the demo ticket", count == 0)
conn.close()
r = client.get("/dashboard")
check("second business dashboard shows no demo overdue tickets", b"Printer will not print" not in r.data)
check("second business dashboard has no Overdue section", b"Overdue" not in r.data)
r = client.get("/tickets?tag=printer")
check("second business tag filter shows no demo tickets", b"Printer will not print" not in r.data)
check("second business cannot record a first reply on the demo ticket",
      app_module.record_first_response(db(), 999999, 1) is False)
conn = db()
other_bid = conn.execute("SELECT business_id FROM users WHERE email = 'other@shop.example'").fetchone()["business_id"]
conn.close()
check("record_first_response with the wrong business does nothing",
      app_module.record_first_response(db(), other_bid, 1) is False)

# 13. An old database without the new columns migrates: created_at
#     is backfilled from created_date at midnight, and the new
#     tables exist.
from werkzeug.security import generate_password_hash as _gen_hash
old = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
old.close()
conn = sqlite3.connect(old.name)
conn.executescript(
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL
    );
    CREATE TABLE staff (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL, email TEXT, role TEXT,
        FOREIGN KEY (user_id) REFERENCES users (id)
    );
    CREATE TABLE customers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL, email TEXT, phone TEXT,
        FOREIGN KEY (user_id) REFERENCES users (id)
    );
    CREATE TABLE tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL, description TEXT NOT NULL,
        customer_id INTEGER, staff_id INTEGER,
        category TEXT NOT NULL, priority TEXT NOT NULL,
        status TEXT NOT NULL, created_date TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users (id)
    );
    """
)
conn.execute("INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
             ("Old Owner", "old2@owner.example", _gen_hash("oldpass1")))
conn.execute(
    "INSERT INTO tickets (user_id, title, description, category, priority, status, created_date)"
    " VALUES (1, 'Old ticket', 'From the old version.', 'Other', 'Low', 'Open', '2026-12-01')")
conn.commit()
conn.close()
app_module.DB_PATH = old.name
app_module._db_ready = False
with app_module.app.app_context():
    app_module.init_db()
conn = sqlite3.connect(old.name)
conn.row_factory = sqlite3.Row
old_ticket = conn.execute("SELECT * FROM tickets WHERE title = 'Old ticket'").fetchone()
check("old ticket created_at backfilled from created_date at midnight",
      old_ticket["created_at"] == "2026-12-01T00:00:00")
check("old ticket has empty first_response_at and resolved_at",
      old_ticket["first_response_at"] is None and old_ticket["resolved_at"] is None)
tables = {r[0] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
check("ticket_tags table exists after migration", "ticket_tags" in tables)
check("time_entries table exists after migration", "time_entries" in tables)
conn.close()

os.unlink(tmp.name)
os.unlink(old.name)
print(f"\nAll {passed} checks passed.")
