"""Integration tests: the wiring between the four feature groups.

Covers what no single group could test alone: notification fan-out
(one copy per team member, so one person marking it read does not
clear it for the rest), notifications on staff and customer replies,
the first-reply timer being set by a real staff reply (and not by
an internal note), and the reports page reading real satisfaction
ratings from the portal.

Run with:  python3 test_integration.py
Uses a temporary database, so it never touches the real helpdesk.db.
Demo logins are on here (local testing), and the owner password
comes from ADMIN_PASSWORD, exactly like a live deploy with the
setting filled in.
"""
import os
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


def login(email, password):
    return client.post("/login", data={"email": email, "password": password},
                       follow_redirects=True)


def unread(user_id):
    conn = db()
    n = conn.execute(
        "SELECT COUNT(*) FROM notifications"
        " WHERE user_id = ? AND is_read = 0",
        (user_id,),
    ).fetchone()[0]
    conn.close()
    return n


print("Testing cross-feature wiring...")

# 1. Acme signs up with two team members, a customer with a portal
#    login, and a ticket. Ticket creation notifies each of them.
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up", b"Acme Repairs" in r.data)
r = client.post("/team/add", data={
    "name": "Bob Helper", "email": "bob@acme.example",
    "password": "bobpass1",
}, follow_redirects=True)
check("Bob joins the team", b"Bob Helper" in r.data)
r = client.post("/customers/add", data={
    "name": "Acme Buyer", "email": "buyer@acme.example",
    "phone": "555-0100", "portal_password": "buyerpass1",
}, follow_redirects=True)
check("customer is added with a portal login", b"Acme Buyer" in r.data)
conn = db()
alice = conn.execute(
    "SELECT id FROM users WHERE email = 'alice@acme.example'"
).fetchone()["id"]
bob = conn.execute(
    "SELECT id FROM users WHERE email = 'bob@acme.example'"
).fetchone()["id"]
cust = conn.execute(
    "SELECT id FROM customers WHERE email = 'buyer@acme.example'"
).fetchone()["id"]
conn.close()
r = client.post("/tickets/new", data={
    "title": "Printer jam", "description": "The printer jammed again.",
    "customer_id": str(cust), "staff_id": "",
    "category": "Hardware", "priority": "High",
}, follow_redirects=True)
check("ticket is created", b"Printer jam" in r.data)
conn = db()
ticket_id = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Printer jam'"
).fetchone()["id"]
conn.close()
check("new ticket notifies Alice", unread(alice) == 1)
check("new ticket notifies Bob too (own copy each)", unread(bob) == 1)

# 2. Alice marking her copy read does not clear Bob's.
login("alice@acme.example", "alicepass1")
r = client.post("/notifications/read-all", follow_redirects=True)
check("Alice marks all read", unread(alice) == 0)
check("Bob still has his unread notification", unread(bob) == 1)

# 3. A staff reply sets the first-reply time and notifies the team.
#    An internal note does neither.
r = client.post(f"/tickets/{ticket_id}/reply", data={
    "body": "On my way to look at it.",
}, follow_redirects=True)
check("staff reply is saved", b"On my way to look at it." in r.data)
conn = db()
row = conn.execute(
    "SELECT first_response_at FROM tickets WHERE id = ?", (ticket_id,)
).fetchone()
check("staff reply sets the first reply time",
      row["first_response_at"] is not None)
conn.close()
check("staff reply notifies Bob", unread(bob) == 2)
r = client.post("/tickets/new", data={
    "title": "Wi-Fi down", "description": "Wi-Fi is down again.",
    "customer_id": str(cust), "staff_id": "",
    "category": "Network", "priority": "Low",
}, follow_redirects=True)
conn = db()
ticket2 = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Wi-Fi down'"
).fetchone()["id"]
conn.close()
before = unread(bob)
r = client.post(f"/tickets/{ticket2}/reply", data={
    "body": "Check the router first.", "is_internal": "1",
}, follow_redirects=True)
check("internal note is saved", b"Check the router first." in r.data)
conn = db()
row = conn.execute(
    "SELECT first_response_at FROM tickets WHERE id = ?", (ticket2,)
).fetchone()
check("internal note does not set the first reply time",
      row["first_response_at"] is None)
conn.close()
check("internal note sends no notification", unread(bob) == before)

# 4. A customer reply from the portal notifies the team, and the
#    customer never sees the internal note.
client.get("/logout")
r = client.post("/portal/login", data={
    "email": "buyer@acme.example", "password": "buyerpass1",
}, follow_redirects=True)
check("customer logs in to the portal", b"Printer jam" in r.data)
r = client.get(f"/portal/tickets/{ticket2}")
check("customer cannot see the internal note",
      b"Check the router first." not in r.data)
before = unread(bob)
r = client.post(f"/portal/tickets/{ticket_id}/reply", data={
    "body": "Thanks, it is working now.",
}, follow_redirects=True)
check("customer reply is saved",
      b"Thanks, it is working now." in r.data)
check("customer reply notifies the team", unread(bob) == before + 1)

# 5. The customer rates the resolved ticket, and the reports page
#    reads that real rating.
client.get("/portal/logout")
login("alice@acme.example", "alicepass1")
r = client.post(f"/tickets/{ticket_id}/status",
                data={"status": "Resolved"}, follow_redirects=True)
check("ticket is resolved", b"Resolved" in r.data)
client.get("/logout")
client.post("/portal/login", data={
    "email": "buyer@acme.example", "password": "buyerpass1",
}, follow_redirects=True)
r = client.post(f"/portal/tickets/{ticket_id}/rate", data={
    "score": "happy", "comment": "Fast and friendly.",
}, follow_redirects=True)
check("customer rates the ticket", b"Thanks for rating us." in r.data)
client.get("/portal/logout")
login("alice@acme.example", "alicepass1")
r = client.get("/reports")
check("reports page loads", r.status_code == 200)
check("reports show the happy rating",
      b"Happy</th><td>1</td>" in r.data)
check("reports average is 5.0 out of 5",
      b"5.0 out of 5" in r.data)
check("reports no longer say No ratings yet",
      b"No ratings yet" not in r.data)

print(f"\nAll {passed} checks passed.")
