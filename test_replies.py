"""Tests for ticket replies, internal notes, canned replies,
the customer portal, and satisfaction ratings.

Run with:  python3 test_replies.py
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


print("Testing ticket replies, portal and ratings...")

# 0. The new tables and the portal password column exist.
conn = db()
tables = {r["name"] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type = 'table'")}
check("ticket_replies table exists", "ticket_replies" in tables)
check("canned_replies table exists", "canned_replies" in tables)
check("ticket_ratings table exists", "ticket_ratings" in tables)
cols = {r["name"] for r in conn.execute("PRAGMA table_info(customers)")}
check("customers has a password_hash column", "password_hash" in cols)
conn.close()

# 1. Acme signs up, adds two customers with portal passwords and
#    one customer without, and a ticket for each portal customer.
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up and lands on dashboard", b"Dashboard" in r.data)
r = client.post("/customers/add", data={
    "name": "Dana Buyer", "email": "dana@example.com", "phone": "555-0100",
    "portal_password": "danapass1",
}, follow_redirects=True)
check("Acme adds Dana with a portal password", b"Dana Buyer" in r.data)
check("customers page shows Dana has a portal login", b"Yes" in r.data)
r = client.post("/customers/add", data={
    "name": "Eli Buyer", "email": "eli@example.com", "phone": "555-0101",
    "portal_password": "elipass12",
}, follow_redirects=True)
check("Acme adds Eli with a portal password", b"Eli Buyer" in r.data)
r = client.post("/customers/add", data={
    "name": "No Portal", "email": "noportal@example.com",
    "phone": "555-0102",
}, follow_redirects=True)
check("Acme adds a customer with no portal password", b"No Portal" in r.data)
conn = db()
dana = conn.execute("SELECT * FROM customers WHERE name = 'Dana Buyer'").fetchone()
eli = conn.execute("SELECT * FROM customers WHERE name = 'Eli Buyer'").fetchone()
noportal = conn.execute("SELECT * FROM customers WHERE name = 'No Portal'").fetchone()
check("Dana's portal password is stored hashed, not plain text",
      dana["password_hash"] != "danapass1"
      and "danapass1" not in dana["password_hash"])
check("customer with no portal password has no hash",
      noportal["password_hash"] is None)
conn.close()
r = client.post("/tickets/new", data={
    "title": "Dana printer jam",
    "description": "The front printer keeps jamming on thick paper.",
    "customer_id": str(dana["id"]), "staff_id": "",
    "category": "Hardware", "priority": "High",
}, follow_redirects=True)
check("Acme creates Dana's ticket", b"Dana printer jam" in r.data)
r = client.post("/tickets/new", data={
    "title": "Eli wifi down",
    "description": "Wi-Fi is down in the back office.",
    "customer_id": str(eli["id"]), "staff_id": "",
    "category": "Network", "priority": "Medium",
}, follow_redirects=True)
check("Acme creates Eli's ticket", b"Eli wifi down" in r.data)
conn = db()
dana_ticket = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Dana printer jam'").fetchone()["id"]
eli_ticket = conn.execute(
    "SELECT id FROM tickets WHERE title = 'Eli wifi down'").fetchone()["id"]
conn.close()


def reply_count(ticket_id):
    conn = db()
    n = conn.execute(
        "SELECT COUNT(*) FROM ticket_replies WHERE ticket_id = ?",
        (ticket_id,)).fetchone()[0]
    conn.close()
    return n


def rating_count(ticket_id):
    conn = db()
    n = conn.execute(
        "SELECT COUNT(*) FROM ticket_ratings WHERE ticket_id = ?",
        (ticket_id,)).fetchone()[0]
    conn.close()
    return n


# 2. A staff reply shows on the ticket detail page.
r = client.post(f"/tickets/{dana_ticket}/reply", data={
    "body": "We are looking into it.",
}, follow_redirects=True)
check("staff reply shows on the ticket page", b"We are looking into it." in r.data)
conn = db()
row = conn.execute(
    "SELECT * FROM ticket_replies WHERE ticket_id = ?",
    (dana_ticket,)).fetchone()
check("staff reply is saved as a public staff reply",
      row["author_type"] == "staff" and row["is_internal"] == 0)
check("staff reply is signed with the staff member's name",
      row["author_name"] == "Alice Owner")
check("staff reply has an ISO datetime stamp", "T" in row["created_at"])
conn.close()

# 3. An internal note shows for staff, never for the customer.
r = client.post(f"/tickets/{dana_ticket}/reply", data={
    "body": "Secret staff note: check the toner first.",
    "is_internal": "1",
}, follow_redirects=True)
check("internal note shows on the staff ticket page",
      b"Secret staff note" in r.data)
conn = db()
row = conn.execute(
    "SELECT * FROM ticket_replies WHERE is_internal = 1").fetchone()
check("internal note is saved with is_internal = 1",
      row is not None and row["ticket_id"] == dana_ticket)
conn.close()

# 4. Canned replies: create, list, use to fill the reply box, delete.
r = client.post("/canned/add", data={
    "title": "Thanks", "body": "Thanks for getting in touch.",
}, follow_redirects=True)
check("canned reply shows on the canned page", b"Thanks for getting in touch." in r.data)
conn = db()
canned_id = conn.execute(
    "SELECT id FROM canned_replies WHERE title = 'Thanks'").fetchone()["id"]
conn.close()
r = client.get(f"/tickets/{dana_ticket}?canned={canned_id}")
check("using a canned reply fills in the reply box",
      b"Thanks for getting in touch." in r.data)
r = client.get("/tickets/%d?canned=99999" % dana_ticket)
check("a canned reply from nowhere does not fill the box",
      b"Thanks for getting in touch." not in r.data)

# 5. Portal login: wrong password fails, right password works, and
#    a customer with no portal password cannot log in at all.
client.get("/logout")
r = client.post("/portal/login", data={
    "email": "dana@example.com", "password": "wrongpass",
}, follow_redirects=True)
check("portal login with the wrong password stays on the login page",
      b"not right" in r.data)
r = client.post("/portal/login", data={
    "email": "noportal@example.com", "password": "anything1",
}, follow_redirects=True)
check("customer with no portal password cannot log in",
      b"not right" in r.data)
r = client.post("/portal/login", data={
    "email": "dana@example.com", "password": "danapass1",
}, follow_redirects=True)
check("portal login works and shows Dana's name", b"Dana Buyer" in r.data)
check("portal lists Dana's own ticket", b"Dana printer jam" in r.data)
check("portal does not list Eli's ticket", b"Eli wifi down" not in r.data)

# 6. The portal ticket page shows the public reply but never the
#    internal note, and Dana can add her own reply.
r = client.get(f"/portal/tickets/{dana_ticket}")
check("portal ticket page shows the staff reply",
      b"We are looking into it." in r.data)
check("portal ticket page never shows the internal note",
      b"Secret staff note" not in r.data)
check("portal ticket page has no rating form while the ticket is open",
      b"How did we do?" not in r.data)
r = client.post(f"/portal/tickets/{dana_ticket}/reply", data={
    "body": "Thanks, it is still jamming.",
}, follow_redirects=True)
check("customer reply shows on the portal page",
      b"Thanks, it is still jamming." in r.data)
conn = db()
row = conn.execute(
    "SELECT * FROM ticket_replies WHERE author_type = 'customer'").fetchone()
check("customer reply is saved as a public customer reply",
      row is not None and row["is_internal"] == 0
      and row["author_name"] == "Dana Buyer")
conn.close()
client.get("/logout")
client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
r = client.get(f"/tickets/{dana_ticket}")
check("staff sees the customer's reply on the ticket page",
      b"Thanks, it is still jamming." in r.data)

# 7. A customer cannot open, reply to, or rate another customer's ticket.
client.get("/logout")
client.post("/portal/login", data={
    "email": "dana@example.com", "password": "danapass1",
}, follow_redirects=True)
r = client.get(f"/portal/tickets/{eli_ticket}", follow_redirects=True)
check("Dana cannot open Eli's ticket", b"Eli wifi down" not in r.data)
check("Dana is sent back to her own tickets", b"Dana printer jam" in r.data)
before = reply_count(eli_ticket)
r = client.post(f"/portal/tickets/{eli_ticket}/reply", data={
    "body": "Sneaky reply.",
}, follow_redirects=True)
check("Dana cannot reply to Eli's ticket", reply_count(eli_ticket) == before)
before = rating_count(eli_ticket)
r = client.post(f"/portal/tickets/{eli_ticket}/rate", data={
    "score": "happy", "comment": "Sneaky rating.",
}, follow_redirects=True)
check("Dana cannot rate Eli's ticket", rating_count(eli_ticket) == before)

# 8. A portal customer cannot reach staff pages.
r = client.get("/tickets")
check("portal customer is sent to the staff login for /tickets",
      r.status_code == 302 and "/login" in r.headers["Location"])
r = client.get("/dashboard")
check("portal customer is sent to the staff login for /dashboard",
      r.status_code == 302 and "/login" in r.headers["Location"])
r = client.get("/canned")
check("portal customer is sent to the staff login for /canned",
      r.status_code == 302 and "/login" in r.headers["Location"])
r = client.get("/")
check("portal customer going to / is sent to their portal",
      r.status_code == 302 and "/portal" in r.headers["Location"])

# 9. Ratings: no form until the ticket is resolved, then one
#    rating only, and staff can see it.
client.get("/portal/logout")
client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
r = client.post(f"/tickets/{dana_ticket}/status",
                data={"status": "Resolved"}, follow_redirects=True)
check("staff marks Dana's ticket Resolved", b"Resolved" in r.data)
client.get("/logout")
client.post("/portal/login", data={
    "email": "dana@example.com", "password": "danapass1",
}, follow_redirects=True)
r = client.get(f"/portal/tickets/{dana_ticket}")
check("rating form shows once the ticket is resolved",
      b"How did we do?" in r.data)
r = client.post(f"/portal/tickets/{dana_ticket}/rate", data={
    "score": "happy", "comment": "Fixed fast!",
}, follow_redirects=True)
check("rating is saved and shown on the portal page",
      b"Happy" in r.data and b"Fixed fast!" in r.data)
check("rating form is gone after rating",
      b"How did we do?" not in r.data)
r = client.post(f"/portal/tickets/{dana_ticket}/rate", data={
    "score": "unhappy", "comment": "Changed my mind.",
}, follow_redirects=True)
check("a second rating is turned away",
      b"already rated" in r.data)
check("still only one rating in the database",
      rating_count(dana_ticket) == 1)
conn = db()
row = conn.execute(
    "SELECT * FROM ticket_ratings WHERE ticket_id = ?",
    (dana_ticket,)).fetchone()
check("the first rating is kept, not overwritten",
      row["score"] == "happy" and row["comment"] == "Fixed fast!")
check("rating is tied to Dana and her business",
      row["customer_id"] == dana["id"])
conn.close()
client.get("/portal/logout")
client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
r = client.get(f"/tickets/{dana_ticket}")
check("staff sees the rating on the ticket page",
      b"Happy" in r.data and b"Fixed fast!" in r.data)

# 10. Cross-business isolation: Beta sees none of Acme's replies,
#     canned replies or ratings, and cannot touch Acme's tickets.
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Beta Cafe", "name": "Ben Owner",
    "email": "ben@beta.example", "password": "benpass12",
}, follow_redirects=True)
check("Beta signs up and lands on dashboard", b"Dashboard" in r.data)
r = client.get("/canned")
check("Beta cannot see Acme's canned reply", b"Thanks for getting in touch." not in r.data)
r = client.get(f"/tickets/{dana_ticket}", follow_redirects=True)
check("Beta cannot open Acme's ticket", b"Dana printer jam" not in r.data)
before = reply_count(dana_ticket)
r = client.post(f"/tickets/{dana_ticket}/reply", data={
    "body": "Beta sneaky reply.",
}, follow_redirects=True)
check("Beta cannot reply to Acme's ticket",
      reply_count(dana_ticket) == before)
r = client.post(f"/tickets/{dana_ticket}/status",
                data={"status": "Closed"}, follow_redirects=True)
conn = db()
row = conn.execute(
    "SELECT status FROM tickets WHERE id = ?", (dana_ticket,)).fetchone()
check("Beta cannot change Acme's ticket status", row["status"] == "Resolved")
conn.close()
r = client.post("/canned/add", data={
    "title": "Beta hello", "body": "Hello from Beta.",
}, follow_redirects=True)
check("Beta adds its own canned reply", b"Hello from Beta." in r.data)
client.get("/logout")
client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
r = client.get("/canned")
check("Acme cannot see Beta's canned reply", b"Hello from Beta." not in r.data)
check("Acme still sees its own canned reply",
      b"Thanks for getting in touch." in r.data)

# 11. Deleting a canned reply removes it.
r = client.post(f"/canned/{canned_id}/delete", follow_redirects=True)
check("deleted canned reply is gone from the list",
      b"Thanks for getting in touch." not in r.data)
conn = db()
row = conn.execute(
    "SELECT id FROM canned_replies WHERE id = ?", (canned_id,)).fetchone()
check("deleted canned reply is gone from the database", row is None)
conn.close()

# 12. Deleting a ticket removes its replies and ratings too.
r = client.post(f"/tickets/{dana_ticket}/delete", follow_redirects=True)
check("deleted ticket is gone from the list", b"Dana printer jam" not in r.data)
check("deleted ticket's replies are gone", reply_count(dana_ticket) == 0)
check("deleted ticket's rating is gone", rating_count(dana_ticket) == 0)

os.unlink(tmp.name)
print(f"\nAll {passed} checks passed.")
