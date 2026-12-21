"""Tests for multi-business workspaces, tenant isolation, team
accounts, billing, and the owner admin.

Run with:  python3 test_multitenant.py
Uses a temporary database, so it never touches the real helpdesk.db.
Demo logins are on here (local testing), and the owner password
comes from ADMIN_PASSWORD, exactly like a live deploy with the
setting filled in.
"""
import os
import sqlite3
import sys
import tempfile
from datetime import date, timedelta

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


print("Testing multi-business workspaces...")

# 1. Signing up creates a business with a 30-day free trial.
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up and lands on dashboard", b"Dashboard" in r.data)
check("dashboard shows the business name", b"Acme Repairs" in r.data)
conn = db()
biz = conn.execute("SELECT * FROM businesses WHERE name = 'Acme Repairs'").fetchone()
check("business row exists with trial plan",
      biz is not None and biz["plan"] == "trial")
check("trial ends 30 days from signup",
      biz["trial_ends"] == (date.today() + timedelta(days=30)).isoformat())
alice = conn.execute("SELECT * FROM users WHERE email = 'alice@acme.example'").fetchone()
check("first user is a member of the business",
      alice["role"] == "member" and alice["business_id"] == biz["id"])
conn.close()

# 2. Acme adds a customer, a staff member and a ticket.
r = client.post("/customers/add", data={"name": "Acme Buyer", "email": "buyer@acme.example", "phone": "555-0100"}, follow_redirects=True)
check("Acme adds a customer", b"Acme Buyer" in r.data)
r = client.post("/staff/add", data={"name": "Acme Tech", "email": "tech@acme.example", "role": "Support Technician"}, follow_redirects=True)
check("Acme adds a staff member", b"Acme Tech" in r.data)
conn = db()
cust_id = conn.execute("SELECT id FROM customers WHERE name = 'Acme Buyer'").fetchone()["id"]
staff_id = conn.execute("SELECT id FROM staff WHERE name = 'Acme Tech'").fetchone()["id"]
conn.close()
r = client.post("/tickets/new", data={
    "title": "Acme printer jam",
    "description": "The front printer keeps jamming on thick paper.",
    "customer_id": str(cust_id), "staff_id": str(staff_id),
    "category": "Hardware", "priority": "High",
}, follow_redirects=True)
check("Acme creates a ticket", b"Acme printer jam" in r.data)
conn = db()
acme_ticket = conn.execute("SELECT id, status, business_id FROM tickets WHERE title = 'Acme printer jam'").fetchone()
acme_ticket_id = acme_ticket["id"]
check("Acme ticket belongs to Acme's business", acme_ticket["business_id"] == biz["id"])
check("Acme ticket starts Open", acme_ticket["status"] == "Open")
conn.close()

# 3. A second business signs up and sees nothing of Acme's.
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Beta Cafe", "name": "Ben Owner",
    "email": "ben@beta.example", "password": "benpass12",
}, follow_redirects=True)
check("Beta signs up and lands on dashboard", b"Dashboard" in r.data)
check("Beta sees its own business name", b"Beta Cafe" in r.data)
check("Beta cannot see Acme's ticket", b"Acme printer jam" not in r.data)
r = client.get("/tickets")
check("Beta ticket list has no Acme ticket", b"Acme printer jam" not in r.data)
r = client.get("/api/charts")
data = r.get_json()
check("Beta charts show zero tickets", sum(data["status_counts"]) == 0)
r = client.get("/customers")
check("Beta cannot see Acme's customer", b"Acme Buyer" not in r.data)
r = client.get("/staff")
check("Beta cannot see Acme's staff member", b"Acme Tech" not in r.data)

# 4. Beta cannot open or change Acme's ticket.
r = client.get(f"/tickets/{acme_ticket_id}", follow_redirects=True)
check("Beta cannot open Acme's ticket", b"Acme printer jam" not in r.data)
r = client.post(f"/tickets/{acme_ticket_id}/status", data={"status": "Closed"}, follow_redirects=True)
conn = db()
row = conn.execute("SELECT status FROM tickets WHERE id = ?", (acme_ticket_id,)).fetchone()
check("Beta cannot change Acme's ticket status", row["status"] == "Open")
conn.close()

# 5. Beta's Excel export only has Beta's (empty) tickets.
from openpyxl import load_workbook
import io
r = client.get("/reports/export")
check("Beta export downloads", r.status_code == 200)
wb = load_workbook(io.BytesIO(r.data))
check("Beta export has only the header row", wb["Tickets"].max_row == 1)
check("Beta export has no Acme ticket",
      not any("Acme printer jam" in str(c.value) for row in wb["Tickets"].iter_rows() for c in row))

# 6. A business user cannot reach owner admin pages.
r = client.get("/admin", follow_redirects=True)
check("business user is refused /admin", b"Admins only" in r.data)
r = client.get(f"/admin/business/{biz['id']}", follow_redirects=True)
check("business user is refused a business admin page", b"Admins only" in r.data)

# 7. Acme adds a team member; the teammate sees Acme's tickets.
client.get("/logout")
client.post("/login", data={"email": "alice@acme.example", "password": "alicepass1"}, follow_redirects=True)
r = client.post("/team/add", data={"name": "Bob Helper", "email": "bob@acme.example", "password": "bobpass12"}, follow_redirects=True)
check("Acme adds a team member", b"Bob Helper" in r.data)
client.get("/logout")
r = client.post("/login", data={"email": "bob@acme.example", "password": "bobpass12"}, follow_redirects=True)
check("teammate logs in and sees Acme's ticket", b"Acme printer jam" in r.data)
check("teammate sees Acme's business name", b"Acme Repairs" in r.data)

# 8. Billing page shows the trial, the plan price, and the Stripe
#    subscribe link, and says plainly that paying does not switch
#    the plan on by itself (the owner turns it on by hand).
r = client.get("/billing")
check("billing page shows the Starter plan", b"Starter" in r.data)
check("billing page shows $19 a month", b"$19" in r.data)
check("billing page links to the Stripe payment link",
      b"buy.stripe.com" in r.data)
check("billing page says the owner turns the plan on by hand",
      b"turns your" in r.data and b"by hand" in r.data)

# 9. The same email cannot sign up twice, even for another business.
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Copy Shop", "name": "Copy",
    "email": "alice@acme.example", "password": "anything1",
}, follow_redirects=True)
check("registering with an existing email is refused", b"already exists" in r.data)

# 10. The owner logs in with ADMIN_PASSWORD and sees every business.
r = client.post("/login", data={"email": app_module.OWNER_EMAIL, "password": "owner-test-pass"}, follow_redirects=True)
check("owner login lands on the admin page", b"Owner Admin" in r.data)
check("owner sees Acme Repairs", b"Acme Repairs" in r.data)
check("owner sees Beta Cafe", b"Beta Cafe" in r.data)
r = client.get(f"/admin/business/{biz['id']}")
check("owner opens Acme's business page", b"Acme printer jam" in r.data)
check("owner sees Acme's users", b"Alice Owner" in r.data and b"Bob Helper" in r.data)

# 10b. The owner turns a business's plan on by hand (this is how a
#      business gets activated after paying the Stripe link), and
#      a made-up plan value is refused.
r = client.post(f"/admin/business/{biz['id']}/plan",
                data={"plan": "starter"}, follow_redirects=True)
check("owner sets Acme's plan to starter", b"Plan saved" in r.data)
conn = db()
check("Acme's plan is starter in the database",
      conn.execute("SELECT plan FROM businesses WHERE id = ?",
                   (biz["id"],)).fetchone()[0] == "starter")
conn.close()
r = client.post(f"/admin/business/{biz['id']}/plan",
                data={"plan": "gold"}, follow_redirects=True)
check("a made-up plan value is refused", b"not one of the plan choices" in r.data)
conn = db()
check("Acme's plan is still starter after the refused change",
      conn.execute("SELECT plan FROM businesses WHERE id = ?",
                   (biz["id"],)).fetchone()[0] == "starter")
conn.close()
client.get("/logout")
r = client.post("/login", data={"email": "alice@acme.example", "password": "alicepass1"}, follow_redirects=True)
check("Alice logs back in", b"Dashboard" in r.data)
r = client.get("/billing")
check("billing page says Acme's plan is on", b"plan is on" in r.data)
client.get("/logout")
r = client.post("/login", data={"email": app_module.OWNER_EMAIL, "password": "owner-test-pass"}, follow_redirects=True)
check("owner logs back in", b"Owner Admin" in r.data)
r = client.get("/dashboard", follow_redirects=True)
check("owner going to /dashboard is sent to /admin", b"Owner Admin" in r.data)
r = client.get("/", follow_redirects=True)
check("owner going to / is sent to /admin", b"Owner Admin" in r.data)

# 11. An old single-business database migrates: the old user gets
#     their own business and keeps all their tickets.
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
             ("Old Owner", "old@owner.example", _gen_hash("oldpass1")))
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
old_user = conn.execute("SELECT * FROM users WHERE email = 'old@owner.example'").fetchone()
check("old user gets a business on migration", old_user["business_id"] is not None)
old_biz = conn.execute("SELECT * FROM businesses WHERE id = ?", (old_user["business_id"],)).fetchone()
check("migrated business is named after the old user", old_biz["name"] == "Old Owner's Help Desk")
old_ticket = conn.execute("SELECT * FROM tickets WHERE title = 'Old ticket'").fetchone()
check("old ticket is pointed at the migrated business", old_ticket["business_id"] == old_user["business_id"])
conn.close()
client.get("/logout")
r = client.post("/login", data={"email": "old@owner.example", "password": "oldpass1"}, follow_redirects=True)
check("old user can still log in after migration", b"Dashboard" in r.data)
check("old user still sees their ticket after migration", b"Old ticket" in r.data)

os.unlink(tmp.name)
os.unlink(old.name)
print(f"\nAll {passed} checks passed.")
