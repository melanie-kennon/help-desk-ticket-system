"""Tests for reports, custom ticket fields, and in-app notifications.

Run with:  python3 test_reports.py
Uses a temporary database, so it never touches the real helpdesk.db.
"""
import os
import re
import sqlite3
import sys
import tempfile

# These tests run against a local throwaway database, never Turso.
os.environ.pop("TURSO_DATABASE_URL", None)
os.environ.pop("TURSO_AUTH_TOKEN", None)
os.environ["ALLOW_DEMO_LOGINS"] = "1"
os.environ["ADMIN_PASSWORD"] = "owner-test-pass"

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


def table_rows(html, table_id):
    """Pull (label, count) rows out of a reports table by its id."""
    m = re.search(r'<table id="%s">(.*?)</table>' % table_id, html, re.S)
    assert m, f"FAILED: table {table_id} not found"
    return dict(
        (label, int(n))
        for label, n in re.findall(
            r"<tr><td>(.*?)</td><td>(\d+)</td></tr>", m.group(1)
        )
    )


def satisfaction_rows(html):
    m = re.search(r'<table id="satisfaction">(.*?)</table>', html, re.S)
    assert m, "FAILED: satisfaction table not found"
    return dict(
        (label, value)
        for label, value in re.findall(
            r"<tr><th>(.*?)</th><td>(.*?)</td></tr>", m.group(1)
        )
    )


print("Testing reports, custom fields and notifications...")

# 1. Not logged in: the new pages redirect to login.
for path in ["/reports", "/settings/fields", "/notifications"]:
    r = client.get(path)
    check(f"logged out, {path} redirects to login",
          r.status_code == 302 and "/login" in r.headers["Location"])

# 2. The new tables exist on a fresh database.
conn = db()
tables = {
    row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
}
check("custom_fields table exists", "custom_fields" in tables)
check("ticket_field_values table exists", "ticket_field_values" in tables)
check("notifications table exists", "notifications" in tables)
conn.close()

# 3. Acme signs up, adds a customer and staff, and creates 4 tickets
#    with known dates, statuses, agents, customers and categories.
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up", b"Acme Repairs" in r.data)
client.post("/customers/add", data={"name": "Acme Buyer", "email": "buyer@acme.example", "phone": "555-0100"}, follow_redirects=True)
client.post("/customers/add", data={"name": "Second Buyer", "email": "second@acme.example", "phone": "555-0101"}, follow_redirects=True)
client.post("/staff/add", data={"name": "Acme Tech", "email": "tech@acme.example", "role": "Support Technician"}, follow_redirects=True)
conn = db()
cust1 = conn.execute("SELECT id FROM customers WHERE name = 'Acme Buyer'").fetchone()["id"]
cust2 = conn.execute("SELECT id FROM customers WHERE name = 'Second Buyer'").fetchone()["id"]
staff_id = conn.execute("SELECT id FROM staff WHERE name = 'Acme Tech'").fetchone()["id"]
conn.close()


def make_ticket(title, customer_id, staff, category, priority, created):
    r = client.post("/tickets/new", data={
        "title": title,
        "description": "Description for %s." % title,
        "customer_id": str(customer_id) if customer_id else "",
        "staff_id": str(staff) if staff else "",
        "category": category, "priority": priority,
    }, follow_redirects=True)
    assert title.encode() in r.data, f"FAILED: {title} was not created"
    conn = db()
    tid = conn.execute(
        "SELECT id FROM tickets WHERE title = ?", (title,)
    ).fetchone()["id"]
    conn.execute(
        "UPDATE tickets SET created_date = ? WHERE id = ?", (created, tid)
    )
    conn.commit()
    conn.close()
    return tid


t1 = make_ticket("T1 printer jam", cust1, staff_id, "Hardware", "High", "2026-12-01")
t2 = make_ticket("T2 software crash", None, None, "Software", "Medium", "2026-12-02")
t3 = make_ticket("T3 wifi down", cust2, None, "Network", "Low", "2026-12-05")
t4 = make_ticket("T4 old laptop", cust1, staff_id, "Hardware", "Urgent", "2026-11-20")
client.post(f"/tickets/{t3}/status", data={"status": "Resolved"}, follow_redirects=True)
client.post(f"/tickets/{t4}/status", data={"status": "Closed"}, follow_redirects=True)

# 4. Reports page: counts by status, agent, customer and category.
r = client.get("/reports")
check("reports page loads", r.status_code == 200 and b"Reports" in r.data)
check("reports total is 4 tickets", b"4 tickets in this range" in r.data)
by_status = table_rows(r.data.decode(), "by-status")
check("by status: Open 2, Resolved 1, Closed 1, others 0",
      by_status == {"Open": 2, "In Progress": 0, "Waiting": 0,
                    "Resolved": 1, "Closed": 1})
by_agent = table_rows(r.data.decode(), "by-agent")
check("by agent: Acme Tech 2, Unassigned 2",
      by_agent == {"Acme Tech": 2, "Unassigned": 2})
by_customer = table_rows(r.data.decode(), "by-customer")
check("by customer: Acme Buyer 2, Second Buyer 1, No customer 1",
      by_customer == {"Acme Buyer": 2, "Second Buyer": 1, "No customer": 1})
by_category = table_rows(r.data.decode(), "by-category")
check("by category: Hardware 2, Software 1, Network 1",
      by_category == {"Hardware": 2, "Software": 1, "Network": 1})

# 5. Date filter narrows the counts.
r = client.get("/reports?from=2026-12-01&to=2026-12-03")
check("date filter Dec 1-3 shows 2 tickets", b"2 tickets in this range" in r.data)
check("date filter Dec 1-3 by status is Open 2 only",
      table_rows(r.data.decode(), "by-status")["Open"] == 2
      and table_rows(r.data.decode(), "by-status")["Resolved"] == 0)
check("date filter Dec 1-3 by agent is Tech 1, Unassigned 1",
      table_rows(r.data.decode(), "by-agent") == {"Acme Tech": 1, "Unassigned": 1})
check("date filter Dec 1-3 by category is Hardware 1, Software 1",
      table_rows(r.data.decode(), "by-category") == {"Hardware": 1, "Software": 1})
r = client.get("/reports?from=2026-12-04&to=2026-12-31")
check("date filter Dec 4-31 shows 1 ticket", b"1 ticket in this range" in r.data)
check("date filter Dec 4-31 by status is Resolved 1",
      table_rows(r.data.decode(), "by-status")["Resolved"] == 1)
check("date filter Dec 4-31 by customer is Second Buyer 1",
      table_rows(r.data.decode(), "by-customer") == {"Second Buyer": 1})
r = client.get("/reports?from=not-a-date")
check("a bad date is ignored, all 4 tickets show",
      b"4 tickets in this range" in r.data)

# 6. SLA columns and the ratings table are here now (the other teams'
#    work is merged in): the page shows plain "no data yet" words
#    where nothing has been logged, instead of crashing.
r = client.get("/reports")
check("no first response logged yet says so plainly",
      b"No tickets with a first response time yet" in r.data)
check("satisfaction is all zeros with no ratings yet",
      satisfaction_rows(r.data.decode()) == {
          "Happy": "0", "Okay": "0", "Unhappy": "0",
          "Average": "&mdash;"})

# 7. With real first-response and resolution times and real ratings,
#    the page shows the averages. (The SLA columns already exist,
#    so no ALTER TABLE is needed; the ratings use the real table
#    with its `score` column. Clear the times the setup status
#    changes logged on t3/t4, so only t1/t2 count here.)
conn = db()
bid = conn.execute(
    "SELECT business_id FROM tickets WHERE id = ?", (t1,)
).fetchone()["business_id"]
conn.execute(
    "UPDATE tickets SET created_at = '2026-12-01T09:00:00',"
    " first_response_at = '2026-12-01T10:00:00',"
    " resolved_at = '2026-12-01T12:00:00' WHERE id = ?", (t1,))
conn.execute(
    "UPDATE tickets SET created_at = '2026-12-02T09:00:00',"
    " first_response_at = '2026-12-02T09:30:00',"
    " resolved_at = NULL WHERE id = ?", (t2,))
conn.execute(
    "UPDATE tickets SET first_response_at = NULL, resolved_at = NULL"
    " WHERE id IN (?, ?)", (t3, t4))
conn.execute(
    "INSERT INTO ticket_ratings (business_id, ticket_id, customer_id,"
    " score, comment, created_at)"
    " VALUES (?, ?, ?, 'happy', '', '2026-12-01T12:00:00')",
    (bid, t1, cust1))
conn.execute(
    "INSERT INTO ticket_ratings (business_id, ticket_id, customer_id,"
    " score, comment, created_at)"
    " VALUES (?, ?, ?, 'okay', '', '2026-12-02T09:30:00')",
    (bid, t2, cust1))
conn.execute(
    "INSERT INTO ticket_ratings (business_id, ticket_id, customer_id,"
    " score, comment, created_at)"
    " VALUES (?, ?, ?, 'unhappy', '', '2026-12-05T10:00:00')",
    (bid, t3, cust2))
conn.commit()
conn.close()
r = client.get("/reports")
check("with SLA data, no more 'no first response yet'",
      b"No tickets with a first response time yet" not in r.data)
check("average first response is 45 minutes",
      b"45 minutes" in r.data)
check("average resolution is 3 hours 0 minutes",
      b"3 hours 0 minutes" in r.data)
sat = satisfaction_rows(r.data.decode())
check("satisfaction counts happy 1, okay 1, unhappy 1",
      sat["Happy"] == "1" and sat["Okay"] == "1" and sat["Unhappy"] == "1")
check("satisfaction average is 3.0 out of 5",
      sat["Average"] == "3.0 out of 5")
check("satisfaction no longer says No ratings yet",
      b"No ratings yet" not in r.data)

# 8. Custom fields: add text, dropdown and date fields.
r = client.post("/settings/fields", data={
    "name": "Serial number", "field_type": "text", "options": "",
}, follow_redirects=True)
check("text field is added", b"Serial number" in r.data)
r = client.post("/settings/fields", data={
    "name": "Device size", "field_type": "dropdown",
    "options": "Small, Medium, Large",
}, follow_redirects=True)
check("dropdown field is added with its choices",
      b"Device size" in r.data and b"Small, Medium, Large" in r.data)
r = client.post("/settings/fields", data={
    "name": "Bought on", "field_type": "date", "options": "",
}, follow_redirects=True)
check("date field is added", b"Bought on" in r.data)
r = client.post("/settings/fields", data={
    "name": "No choices", "field_type": "dropdown", "options": " , ",
}, follow_redirects=True)
check("dropdown with no choices is refused",
      b"at least one choice" in r.data)
r = client.post("/settings/fields", data={
    "name": "", "field_type": "text", "options": "",
}, follow_redirects=True)
check("field with no name is refused", b"Give the field a name" in r.data)
conn = db()
fields = conn.execute(
    "SELECT id, name FROM custom_fields ORDER BY id"
).fetchall()
check("only the 3 good fields were saved", len(fields) == 3)
serial_id = fields[0]["id"]
size_id = fields[1]["id"]
bought_id = fields[2]["id"]
conn.close()

# 9. The fields show on the new ticket form, and values are saved
#    and shown on the ticket detail page.
r = client.get("/tickets/new")
check("new ticket form shows the custom fields",
      b"Serial number" in r.data and b"Device size" in r.data
      and b"Bought on" in r.data)
r = client.post("/tickets/new", data={
    "title": "T5 with extra details",
    "description": "A ticket with custom field values.",
    "customer_id": str(cust1), "staff_id": "",
    "category": "Other", "priority": "Low",
    f"field_{serial_id}": "SN-123",
    f"field_{size_id}": "Medium",
    f"field_{bought_id}": "2026-11-15",
}, follow_redirects=True)
check("ticket with field values is created", b"T5 with extra details" in r.data)
check("detail page shows the saved text value", b"SN-123" in r.data)
check("detail page shows the saved dropdown value", b"Medium" in r.data)
check("detail page shows the saved date value", b"2026-11-15" in r.data)
conn = db()
t5 = conn.execute(
    "SELECT id FROM tickets WHERE title = 'T5 with extra details'"
).fetchone()["id"]
saved = conn.execute(
    "SELECT field_id, value FROM ticket_field_values WHERE ticket_id = ?",
    (t5,),
).fetchall()
check("all 3 values are saved in the database",
      len(saved) == 3
      and {row["value"] for row in saved} == {"SN-123", "Medium", "2026-11-15"})
conn.close()

# 10. Dropdown values are checked against the field's choices.
r = client.post("/tickets/new", data={
    "title": "T6 bad dropdown value",
    "description": "Huge is not one of the choices.",
    "customer_id": "", "staff_id": "",
    "category": "Other", "priority": "Low",
    f"field_{serial_id}": "SN-999",
    f"field_{size_id}": "Huge",
}, follow_redirects=True)
conn = db()
t6 = conn.execute(
    "SELECT id FROM tickets WHERE title = 'T6 bad dropdown value'"
).fetchone()["id"]
saved = conn.execute(
    "SELECT field_id, value FROM ticket_field_values WHERE ticket_id = ?",
    (t6,),
).fetchall()
check("bad dropdown value is not saved, good text value is",
      len(saved) == 1 and saved[0]["value"] == "SN-999")
conn.close()

# 11. Values can be edited on the ticket detail page.
r = client.post(f"/tickets/{t5}/fields", data={
    f"field_{serial_id}": "SN-456",
    f"field_{size_id}": "Large",
    f"field_{bought_id}": "",
}, follow_redirects=True)
check("edited serial number shows on the detail page", b"SN-456" in r.data)
check("edited dropdown value shows on the detail page", b"Large" in r.data)
check("cleared date value is gone from the detail page",
      b"2026-11-15" not in r.data)

# 12. Deleting a field deletes its saved values too.
r = client.post(f"/settings/fields/{bought_id}/delete", follow_redirects=True)
check("deleted date field is gone from the settings page",
      b"Bought on" not in r.data)
conn = db()
check("deleted field is gone from the database",
      conn.execute("SELECT COUNT(*) FROM custom_fields WHERE id = ?",
                   (bought_id,)).fetchone()[0] == 0)
check("deleted field's values are gone too",
      conn.execute("SELECT COUNT(*) FROM ticket_field_values WHERE field_id = ?",
                   (bought_id,)).fetchone()[0] == 0)
conn.close()

# 13. Another business sees none of Acme's fields, tickets or reports.
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Beta Cafe", "name": "Ben Owner",
    "email": "ben@beta.example", "password": "benpass12",
}, follow_redirects=True)
check("Beta signs up", b"Beta Cafe" in r.data)
r = client.get("/settings/fields")
check("Beta cannot see Acme's custom fields", b"Serial number" not in r.data)
r = client.get("/tickets/new")
check("Beta's new ticket form has no Acme fields", b"Serial number" not in r.data)
r = client.get("/reports")
check("Beta's reports show 0 tickets", b"0 tickets in this range" in r.data)
check("Beta's reports have no Acme data",
      b"Acme Buyer" not in r.data and b"T1 printer jam" not in r.data)
r = client.get("/notifications")
check("Beta has no notifications", b"No notifications yet" in r.data)
r = client.post("/tickets/new", data={
    "title": "Beta sneaky ticket",
    "description": "Trying to save a value for Acme's field.",
    "customer_id": "", "staff_id": "",
    "category": "Other", "priority": "Low",
    f"field_{serial_id}": "SNEAKY",
}, follow_redirects=True)
conn = db()
beta_ticket = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Beta sneaky ticket'"
).fetchone()["id"]
check("a value for another business's field is ignored",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_field_values WHERE ticket_id = ?",
          (beta_ticket,),
      ).fetchone()[0] == 0)
r = client.post(f"/settings/fields/{serial_id}/delete", follow_redirects=True)
check("Beta cannot delete Acme's field",
      conn.execute("SELECT COUNT(*) FROM custom_fields WHERE id = ?",
                   (serial_id,)).fetchone()[0] == 1)
conn.close()

# 14. Notifications: created on ticket create, status change and assign.
client.get("/logout")
client.post("/login", data={"email": "alice@acme.example", "password": "alicepass1"}, follow_redirects=True)
conn = db()
conn.execute("DELETE FROM notifications")
conn.commit()
alice = conn.execute(
    "SELECT id FROM users WHERE email = 'alice@acme.example'"
).fetchone()["id"]
conn.close()
r = client.post("/tickets/new", data={
    "title": "Notify test ticket",
    "description": "For the notification checks.",
    "customer_id": str(cust1), "staff_id": "",
    "category": "Hardware", "priority": "Medium",
}, follow_redirects=True)
conn = db()
nt = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Notify test ticket'"
).fetchone()["id"]
notes = conn.execute(
    "SELECT * FROM notifications WHERE business_id = "
    "(SELECT business_id FROM users WHERE id = ?)",
    (alice,),
).fetchall()
check("creating a ticket makes one notification", len(notes) == 1)
check("create notification names the ticket",
      "Notify test ticket" in notes[0]["message"])
check("create notification links to the ticket",
      notes[0]["link"] == f"/tickets/{nt}")
conn.close()
r = client.get("/dashboard")
check("bell shows 1 unread notification", b"Notifications (1)" in r.data)
client.post(f"/tickets/{nt}/status", data={"status": "In Progress"}, follow_redirects=True)
client.post(f"/tickets/{nt}/assign", data={"staff_id": str(staff_id)}, follow_redirects=True)
conn = db()
notes = conn.execute(
    "SELECT * FROM notifications ORDER BY id"
).fetchall()
check("status change and assign each add a notification", len(notes) == 3)
check("status notification names the new status",
      "is now In Progress" in notes[1]["message"])
check("assign notification names the staff member",
      "assigned to Acme Tech" in notes[2]["message"])
conn.close()
r = client.get("/dashboard")
check("bell shows 3 unread notifications", b"Notifications (3)" in r.data)
r = client.get("/notifications")
check("notifications page lists all 3",
      r.data.count(b"Notify test ticket") == 3)
check("notifications are newest first",
      r.data.index(b"assigned to Acme Tech")
      < r.data.index(b"is now In Progress")
      < r.data.index(b"New ticket: Notify test ticket"))
check("notification links to the ticket",
      f'href="/tickets/{nt}"'.encode() in r.data)

# 15. Mark one read, then mark all read.
conn = db()
newest = conn.execute(
    "SELECT id FROM notifications ORDER BY id DESC LIMIT 1"
).fetchone()["id"]
conn.close()
r = client.post(f"/notifications/{newest}/read", follow_redirects=True)
check("marking one read shows it as read", b"(read)" in r.data)
r = client.get("/dashboard")
check("bell drops to 2 unread", b"Notifications (2)" in r.data)
r = client.post("/notifications/read-all", follow_redirects=True)
check("mark all read marks every notification read",
      r.data.count(b"(read)") == 3)
r = client.get("/dashboard")
check("bell shows no count when nothing is unread",
      b"Notifications (" not in r.data)

# 16. The notify() helper works directly, with and without a link.
conn = db()
acme_bid = conn.execute(
    "SELECT business_id FROM users WHERE id = ?", (alice,)
).fetchone()["business_id"]
conn.close()
with app_module.app.app_context():
    g_db = app_module.get_db()
    app_module.notify(g_db, acme_bid, None, "Broadcast with no link.", None)
    app_module.notify(g_db, acme_bid, alice, "Just for Alice.", "/tickets")
    g_db.commit()
r = client.get("/dashboard")
check("helper notifications raise the bell count to 2",
      b"Notifications (2)" in r.data)
r = client.get("/notifications")
check("helper notification with no link shows as plain text",
      b"Broadcast with no link." in r.data)

# 17. Cross-business isolation for notifications: Beta sees none
#    of Acme's, even the broadcast ones.
client.get("/logout")
client.post("/login", data={"email": "ben@beta.example", "password": "benpass12"}, follow_redirects=True)
r = client.get("/notifications")
check("Beta cannot see Acme's notifications",
      b"Notify test ticket" not in r.data and b"Just for Alice" not in r.data)
r = client.get("/dashboard")
check("Beta's bell shows no count", b"Notifications (" not in r.data)

os.unlink(tmp.name)
print(f"\nAll {passed} checks passed.")
