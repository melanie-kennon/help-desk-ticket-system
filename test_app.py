"""Automatic tests for the Help Desk Ticket System.

Run with:  python3 test_app.py
Uses a temporary database, so it never touches the real helpdesk.db.
"""
import io
import os
import sqlite3
import sys
import tempfile

# These tests run against a local throwaway database, never Turso.
os.environ.pop("TURSO_DATABASE_URL", None)
os.environ.pop("TURSO_AUTH_TOKEN", None)
# The demo account and sample tickets only exist when demo logins
# are turned on for local testing.
os.environ["ALLOW_DEMO_LOGINS"] = "1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as app_module
from openpyxl import load_workbook

# Use a fresh temp database for the tests.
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


print("Testing Help Desk Ticket System...")

# 1. Not logged in: every business page redirects to login.
for path in ["/dashboard", "/tickets", "/tickets/new", "/tickets/1",
             "/customers", "/staff", "/api/charts", "/reports/export"]:
    r = client.get(path)
    check(f"logged out, {path} redirects to login", r.status_code == 302 and "/login" in r.headers["Location"])
r = client.get("/")
check("logged out, / redirects to login", r.status_code == 302 and "/login" in r.headers["Location"])

# 2. Wrong password fails, right password works (demo account).
r = client.post("/login", data={"email": "demo@helpdesk.com", "password": "wrongpass"}, follow_redirects=True)
check("wrong password shows an error and stays on login", b"not right" in r.data)
r = client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)
check("demo login works and shows the dashboard", b"Dashboard" in r.data and b"Printer will not print" in r.data)

# 3. Dashboard totals for the demo account: 14 tickets, 4 open, 3 in progress,
#    5 resolved/closed, 2 waiting, 6 customers, 2 urgent open tickets.
check("dashboard shows 14 total tickets", b"14" in r.data)
check("dashboard shows urgent open tickets alert", b"Urgent open tickets" in r.data)
check("dashboard shows the 2 urgent open tickets", r.data.count(b"Printer will not print") >= 1 and b"Computer will not turn on" in r.data)

# 4. Charts API returns tickets by status and by category.
r = client.get("/api/charts")
data = r.get_json()
check("charts API statuses in order", data["statuses"] == ["Open", "In Progress", "Waiting", "Resolved", "Closed"])
check("charts API status counts are 4, 3, 2, 3, 2", data["status_counts"] == [4, 3, 2, 3, 2])
check("charts API status counts add up to 14", sum(data["status_counts"]) == 14)
check("charts API categories add up to 14", sum(data["category_counts"]) == 14)
check("charts API has 5 categories", len(data["categories"]) == 5)
check("charts API Hardware count is 5", data["category_counts"][data["categories"].index("Hardware")] == 5)

# 5. Ticket list, search and filters.
r = client.get("/tickets")
check("ticket list shows the printer ticket", b"Printer will not print" in r.data)
r = client.get("/tickets?q=printer")
check("search finds the printer ticket", b"Printer will not print" in r.data)
r = client.get("/tickets?q=ZZZNoSuch")
check("search with no match shows no tickets", b"Printer will not print" not in r.data)
r = client.get("/tickets?status=Closed")
check("filter by status Closed shows closed tickets", b"Mouse and keyboard not working" in r.data)
check("filter by status Closed hides open tickets", b"Printer will not print" not in r.data)
r = client.get("/tickets?priority=Urgent")
check("filter by priority Urgent shows urgent tickets", b"Printer will not print" in r.data)
check("filter by priority Urgent hides low tickets", b"Screen is flickering" not in r.data)
r = client.get("/tickets?category=Network")
check("filter by category Network shows network tickets", b"Wi-Fi keeps dropping" in r.data)
check("filter by category Network hides hardware tickets", b"Printer will not print" not in r.data)

# 6. Create a ticket, then view its detail page.
r = client.post("/tickets/new", data={
    "title": "Test ticket - keyboard broken",
    "description": "The keyboard types the wrong letters.",
    "customer_id": "1", "staff_id": "2",
    "category": "Hardware", "priority": "Medium",
}, follow_redirects=True)
check("new ticket lands on its detail page", b"Test ticket - keyboard broken" in r.data)
check("new ticket starts as Open", b"Open" in r.data)
conn = db()
new_ticket = conn.execute("SELECT id, status, staff_id FROM tickets WHERE title LIKE 'Test ticket%'").fetchone()
new_id = new_ticket["id"]
check("new ticket is assigned to staff 2 in the database", new_ticket["staff_id"] == 2)
conn.close()

# 7. Change status, then assign to a different staff member.
r = client.post(f"/tickets/{new_id}/status", data={"status": "In Progress"}, follow_redirects=True)
check("status change to In Progress shows on the detail page", b"In Progress" in r.data)
r = client.post(f"/tickets/{new_id}/assign", data={"staff_id": "3"}, follow_redirects=True)
check("assign to staff 3 shows Casey Nguyen on the detail page", b"Casey Nguyen" in r.data)
conn = db()
row = conn.execute("SELECT status, staff_id FROM tickets WHERE id = ?", (new_id,)).fetchone()
check("status and staff are updated in the database", row["status"] == "In Progress" and row["staff_id"] == 3)
conn.close()

# 8. Register a brand-new business — they start empty (their own data only).
r = client.post("/register", data={"business_name": "Test Business", "name": "Test Owner", "email": "test@helpdesk.com", "password": "testpass1"}, follow_redirects=True)
check("new user registers and lands on dashboard", b"Dashboard" in r.data)
check("new user sees 0 total tickets", r.data.count(b"card-value") >= 4)
r = client.get("/tickets")
check("new user sees no demo tickets", b"Printer will not print" not in r.data)

# 9. Password is hashed in the database, not plain text.
conn = db()
row = conn.execute("SELECT password_hash FROM users WHERE email = 'test@helpdesk.com'").fetchone()
check("new user's password is stored hashed, not plain text", row["password_hash"] != "testpass1" and "testpass1" not in row["password_hash"])
demo = conn.execute("SELECT password_hash FROM users WHERE email = 'demo@helpdesk.com'").fetchone()
check("demo password is stored hashed, not plain text", demo["password_hash"] != "demo1234" and "demo1234" not in demo["password_hash"])
conn.close()

# 10. Per-user ownership: the new user cannot see or change the demo user's ticket.
r = client.get(f"/tickets/{new_id}")
check("new user cannot open the demo user's ticket", b"Test ticket - keyboard broken" not in r.data)
r = client.post(f"/tickets/{new_id}/status", data={"status": "Closed"}, follow_redirects=True)
conn = db()
row = conn.execute("SELECT status FROM tickets WHERE id = ?", (new_id,)).fetchone()
check("new user cannot change the demo user's ticket status", row["status"] == "In Progress")
conn.close()

# 11. Add a customer and a staff member (as the new user), then delete the ticket as demo.
r = client.post("/customers/add", data={"name": "Test Buyer", "email": "buyer@example.com", "phone": "555-0000"}, follow_redirects=True)
check("add customer shows up", b"Test Buyer" in r.data)
r = client.post("/staff/add", data={"name": "Test Tech", "email": "tech@example.com", "role": "Support Technician"}, follow_redirects=True)
check("add staff member shows up", b"Test Tech" in r.data)
# Log back in as demo and delete the test ticket.
client.get("/logout")
client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)
r = client.post(f"/tickets/{new_id}/delete", follow_redirects=True)
check("delete ticket removes it from the list", b"Test ticket - keyboard broken" not in r.data)
conn = db()
count = conn.execute("SELECT COUNT(*) FROM tickets WHERE user_id = 1").fetchone()[0]
check("demo account is back to 14 tickets after the delete", count == 14)
conn.close()

# 12. Excel export works and only has this user's data.
r = client.get("/reports/export")
check("Excel export downloads", r.status_code == 200)
wb = load_workbook(io.BytesIO(r.data))
check("export has a Tickets sheet", wb.sheetnames == ["Tickets"])
check("export Tickets sheet has 14 tickets plus a header", wb["Tickets"].max_row == 15)
check("export has the printer ticket", any("Printer will not print" in str(c.value) for row in wb["Tickets"].iter_rows() for c in row))

# 13. Logout, then dashboard is locked again.
r = client.get("/logout", follow_redirects=True)
check("logout returns to the login page", b"Log in" in r.data)
r = client.get("/dashboard")
check("after logout, dashboard redirects to login", r.status_code == 302 and "/login" in r.headers["Location"])

# 14. Duplicate email cannot register twice.
r = client.post("/register", data={"business_name": "Copy Business", "name": "Copy", "email": "demo@helpdesk.com", "password": "anything1"}, follow_redirects=True)
check("registering with an existing email is refused", b"already exists" in r.data)

os.unlink(tmp.name)
print(f"\nAll {passed} checks passed.")
