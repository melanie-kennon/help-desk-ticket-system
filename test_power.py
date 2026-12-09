"""Tests for the power features: simple automation rules, file
attachments, ticket merge and linked tickets.

Run with:  python3 test_power.py
Uses a temporary database, so it never touches the real helpdesk.db.
Demo logins are on here (local testing), and the owner password
comes from ADMIN_PASSWORD, exactly like a live deploy with the
setting filled in.
"""
import io
import os
import shutil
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


def make_ticket(title, description, **extra):
    data = {"title": title, "description": description,
            "category": "Hardware", "priority": "Low"}
    data.update(extra)
    r = client.post("/tickets/new", data=data, follow_redirects=True)
    assert r.status_code == 200, f"ticket create failed: {title}"
    conn = db()
    row = conn.execute(
        "SELECT * FROM tickets WHERE title = ? ORDER BY id DESC",
        (title,)).fetchone()
    conn.close()
    return row


print("Testing automation rules, attachments, merge and links...")

# --- Setup: Acme business with a staff member. -------------------------
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up", b"Acme Repairs" in r.data)
r = client.post("/staff/add", data={
    "name": "Acme Tech", "email": "tech@acme.example",
    "role": "Support Technician",
}, follow_redirects=True)
check("Acme adds a staff member", b"Acme Tech" in r.data)
conn = db()
acme = conn.execute(
    "SELECT * FROM businesses WHERE name = 'Acme Repairs'").fetchone()
staff_id = conn.execute(
    "SELECT id FROM staff WHERE name = 'Acme Tech'").fetchone()["id"]
conn.close()

# --- 1. Rules page says plainly there is no AI. ------------------------
r = client.get("/rules")
check("rules page says simple rules and no AI",
      b"Simple Rules" in r.data
      and b"TicketTidy has no AI" in r.data)
check("rules page never calls rules smart or intelligent",
      b"smart" not in r.data.lower()
      and b"intelligent" not in r.data.lower())

# --- 2. A rule fires on a keyword: assign. -----------------------------
r = client.post("/rules/add", data={
    "name": "Printers to Acme Tech", "keyword": "printer",
    "action": "assign", "action_value": str(staff_id),
}, follow_redirects=True)
check("assign rule is added", b"Printers to Acme Tech" in r.data)
ticket = make_ticket("Acme printer will not print",
                     "The office printer shows an error light.")
check("assign rule fires on keyword in the title",
      ticket["staff_id"] == staff_id)
printer_ticket_id = ticket["id"]

# --- 3. A rule fires on a keyword: priority. ---------------------------
r = client.post("/rules/add", data={
    "name": "Crashes are urgent", "keyword": "crash",
    "action": "priority", "action_value": "Urgent",
}, follow_redirects=True)
check("priority rule is added", b"Crashes are urgent" in r.data)
ticket = make_ticket("Billing program stops",
                     "The billing program will crash on save.")
check("priority rule fires on keyword in the description",
      ticket["priority"] == "Urgent")
check("priority rule does not change the assignee",
      ticket["staff_id"] is None)

# --- 4. A rule does not fire when the keyword is absent. ---------------
ticket = make_ticket("Mouse not working",
                     "The USB mouse stopped responding.")
check("no rule fires without its keyword",
      ticket["staff_id"] is None and ticket["priority"] == "Low")

# --- 5. A rule does not fire when it is turned off. --------------------
conn = db()
rule_id = conn.execute(
    "SELECT id FROM automation_rules WHERE name = 'Crashes are urgent'"
).fetchone()["id"]
conn.close()
r = client.post(f"/rules/{rule_id}/toggle", follow_redirects=True)
check("rule can be turned off", b"Turn on" in r.data)
ticket = make_ticket("Another crash", "It will crash again.")
check("turned-off rule does not fire", ticket["priority"] == "Low")
r = client.post(f"/rules/{rule_id}/toggle", follow_redirects=True)
check("rule can be turned back on", b"Turn off" in r.data)
ticket = make_ticket("Crash once more", "It will crash on open.")
check("turned-on rule fires again", ticket["priority"] == "Urgent")

# --- 6. A tag rule tags the ticket now the tags table exists. --------
conn = db()
check("ticket_tags table exists now the SLA work is merged in",
      conn.execute(
          "SELECT COUNT(*) FROM sqlite_master"
          " WHERE type = 'table' AND name = 'ticket_tags'"
      ).fetchone()[0] == 1)
conn.close()
r = client.post("/rules/add", data={
    "name": "Tag wifi tickets", "keyword": "wifi",
    "action": "tag", "action_value": "network",
}, follow_redirects=True)
check("tag rule is added", b"Tag wifi tickets" in r.data)
ticket = make_ticket("Acme wifi keeps dropping",
                     "The wifi drops every few minutes.")
check("ticket with a tag keyword is still created fine",
      ticket is not None and ticket["title"] == "Acme wifi keeps dropping")
conn = db()
check("the tag rule tagged the new ticket",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_tags"
          " WHERE ticket_id = ? AND tag = 'network'",
          (ticket["id"],),
      ).fetchone()[0] == 1)
conn.close()

# --- 7. Attachments: upload, download, delete. -------------------------
r = client.post(
    f"/tickets/{printer_ticket_id}/attachments",
    data={"file": (io.BytesIO(b"hello file"), "notes.txt")},
    content_type="multipart/form-data", follow_redirects=True)
check("attachment uploads", b"notes.txt" in r.data)
conn = db()
att = conn.execute(
    "SELECT * FROM ticket_attachments WHERE ticket_id = ?",
    (printer_ticket_id,)).fetchone()
check("attachment row is stored for this business",
      att is not None and att["business_id"] == acme["id"]
      and att["filename"] == "notes.txt" and att["size_bytes"] == 10)
att_id = att["id"]
conn.close()
r = client.get(
    f"/tickets/{printer_ticket_id}/attachments/{att_id}/download")
check("attachment downloads with its contents",
      r.status_code == 200 and r.data == b"hello file")
r = client.get(f"/tickets/{printer_ticket_id}")
check("ticket page warns files can vanish on a restart",
      b"can disappear when the app restarts" in r.data)

# --- 8. Bad extension and oversize files are refused. -------------------
r = client.post(
    f"/tickets/{printer_ticket_id}/attachments",
    data={"file": (io.BytesIO(b"bad"), "run.exe")},
    content_type="multipart/form-data", follow_redirects=True)
check("exe file is refused",
      b"not allowed" in r.data)
conn = db()
check("refused file leaves no attachment row",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_attachments"
          " WHERE filename = 'run.exe'").fetchone()[0] == 0)
conn.close()
big = b"x" * (5 * 1024 * 1024 + 1)
r = client.post(
    f"/tickets/{printer_ticket_id}/attachments",
    data={"file": (io.BytesIO(big), "big.txt")},
    content_type="multipart/form-data", follow_redirects=True)
check("file over 5 MB is refused", b"too big" in r.data)
conn = db()
check("oversize file leaves no attachment row",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_attachments"
          " WHERE filename = 'big.txt'").fetchone()[0] == 0)
conn.close()

# --- 9. Another business cannot download Acme's attachment. ------------
client.get("/logout")
r = client.post("/register", data={
    "business_name": "Beta Cafe", "name": "Ben Owner",
    "email": "ben@beta.example", "password": "benpass12",
}, follow_redirects=True)
check("Beta signs up", b"Beta Cafe" in r.data)
conn = db()
beta = conn.execute(
    "SELECT * FROM businesses WHERE name = 'Beta Cafe'").fetchone()
conn.close()
r = client.get(
    f"/tickets/{printer_ticket_id}/attachments/{att_id}/download",
    follow_redirects=True)
check("wrong-business download is blocked and serves no file",
      b"hello file" not in r.data)
beta_ticket = make_ticket("Beta till broken",
                          "The till will not open at all.")
beta_ticket_id = beta_ticket["id"]

# --- 10. Merge: rows move, source closes, reopen is refused. -----------
# Give the source ticket rows in the tables other teams own, so the
# merge has something to move. (ticket_tags did not exist before.)
conn = db()
conn.executescript(
    """
    CREATE TABLE IF NOT EXISTS ticket_replies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL, ticket_id INTEGER NOT NULL,
        body TEXT);
    CREATE TABLE IF NOT EXISTS ticket_tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL, ticket_id INTEGER NOT NULL,
        tag TEXT);
    CREATE TABLE IF NOT EXISTS time_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL, ticket_id INTEGER NOT NULL,
        minutes INTEGER);
    """
)
conn.execute(
    "INSERT INTO ticket_replies (business_id, ticket_id, author_type,"
    " author_name, body, is_internal, created_at)"
    " VALUES (?, ?, 'staff', 'Tester', ?, 0, '2026-12-09T10:00:00')",
    (acme["id"], printer_ticket_id, "Tried a restart."))
conn.execute(
    "INSERT INTO ticket_tags (business_id, ticket_id, tag)"
    " VALUES (?, ?, ?)", (acme["id"], printer_ticket_id, "printer"))
alice_id = conn.execute(
    "SELECT id FROM users WHERE email = 'alice@acme.example'"
).fetchone()["id"]
conn.execute(
    "INSERT INTO time_entries (business_id, ticket_id, user_id, minutes,"
    " entry_date) VALUES (?, ?, ?, ?, '2026-12-09')",
    (acme["id"], printer_ticket_id, alice_id, 15))
conn.commit()
conn.close()
client.get("/logout")
login("alice@acme.example", "alicepass1")
target = make_ticket("Printer keeps jamming",
                     "The front printer jams on thick paper.")
target_id = target["id"]
r = client.post(f"/tickets/{printer_ticket_id}/merge",
                data={"target_id": str(target_id)}, follow_redirects=True)
check("merge lands on the target ticket",
      b"Printer keeps jamming" in r.data)
conn = db()
source = conn.execute(
    "SELECT * FROM tickets WHERE id = ?", (printer_ticket_id,)).fetchone()
check("merged source ticket is Closed",
      source["status"] == "Closed")
check("merged source points at the target",
      source["merged_into_id"] == target_id)
check("merged attachment row moved to the target",
      conn.execute(
          "SELECT ticket_id FROM ticket_attachments WHERE id = ?",
          (att_id,)).fetchone()["ticket_id"] == target_id)
check("merged reply row moved to the target",
      conn.execute(
          "SELECT ticket_id FROM ticket_replies WHERE ticket_id = ?",
          (target_id,)).fetchone() is not None)
check("merged tag row moved to the target",
      conn.execute(
          "SELECT ticket_id FROM ticket_tags WHERE ticket_id = ?",
          (target_id,)).fetchone() is not None)
check("merged time row moved to the target",
      conn.execute(
          "SELECT ticket_id FROM time_entries WHERE ticket_id = ?",
          (target_id,)).fetchone() is not None)
check("no rows are left pointing at the source ticket",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_replies WHERE ticket_id = ?",
          (printer_ticket_id,)).fetchone()[0] == 0
      and conn.execute(
          "SELECT COUNT(*) FROM ticket_attachments WHERE ticket_id = ?",
          (printer_ticket_id,)).fetchone()[0] == 0)
conn.close()
r = client.get(f"/tickets/{printer_ticket_id}")
check("merged ticket shows where it was merged to",
      b"Merged into ticket" in r.data and b"Printer keeps jamming" in r.data)
r = client.post(f"/tickets/{printer_ticket_id}/status",
                data={"status": "Open"}, follow_redirects=True)
check("merged ticket cannot be reopened",
      b"cannot be reopened" in r.data)
conn = db()
check("merged ticket stays Closed after the reopen try",
      conn.execute(
          "SELECT status FROM tickets WHERE id = ?",
          (printer_ticket_id,)).fetchone()["status"] == "Closed")
conn.close()

# --- 11. Cross-business merge is blocked. -------------------------------
client.get("/logout")
login("ben@beta.example", "benpass12")
r = client.post(f"/tickets/{target_id}/merge",
                data={"target_id": str(beta_ticket_id)},
                follow_redirects=True)
conn = db()
row = conn.execute(
    "SELECT status, merged_into_id FROM tickets WHERE id = ?",
    (target_id,)).fetchone()
check("another business cannot merge Acme's ticket",
      row["status"] != "Closed" or row["merged_into_id"] is None)
check("Acme target ticket is unchanged by the blocked merge",
      row["merged_into_id"] is None)
conn.close()

# --- 12. Link and unlink, and cross-business link is blocked. -----------
client.get("/logout")
login("alice@acme.example", "alicepass1")
r = client.post(f"/tickets/{target_id}/links/add",
                data={"other_id": str(beta_ticket_id),
                      "relation": "related"},
                follow_redirects=True)
conn = db()
check("link to another business's ticket is refused",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_links").fetchone()[0] == 0)
conn.close()
other = make_ticket("Second printer jam",
                    "The back printer jams too.")
r = client.post(f"/tickets/{target_id}/links/add",
                data={"other_id": str(other["id"]),
                      "relation": "same printer"},
                follow_redirects=True)
check("link shows on the ticket page",
      b"Second printer jam" in r.data and b"same printer" in r.data)
conn = db()
link = conn.execute(
    "SELECT * FROM ticket_links WHERE business_id = ?",
    (acme["id"],)).fetchone()
check("link row is stored for this business",
      link is not None and link["ticket_a_id"] == target_id
      and link["ticket_b_id"] == other["id"])
link_id = link["id"]
conn.close()
r = client.post(
    f"/tickets/{target_id}/links/{link_id}/delete", follow_redirects=True)
conn = db()
check("unlink removes the link",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_links WHERE id = ?",
          (link_id,)).fetchone()[0] == 0)
conn.close()
check("unlinked ticket no longer shows as a link",
      b"same printer" not in r.data
      and b"No linked tickets yet" in r.data)

# --- 13. Attachment delete removes the row (and the file). --------------
r = client.post(
    f"/tickets/{target_id}/attachments/{att_id}/delete",
    follow_redirects=True)
conn = db()
check("attachment delete removes the row",
      conn.execute(
          "SELECT COUNT(*) FROM ticket_attachments WHERE id = ?",
          (att_id,)).fetchone()[0] == 0)
conn.close()

# --- 14. Rules can be deleted. ------------------------------------------
conn = db()
rule_id = conn.execute(
    "SELECT id FROM automation_rules WHERE name = 'Tag wifi tickets'"
).fetchone()["id"]
conn.close()
r = client.post(f"/rules/{rule_id}/delete", follow_redirects=True)
check("rule can be deleted", b"Tag wifi tickets" not in r.data)

print(f"\n{passed} checks passed in test_power.py")

# Clean up the uploaded test files, so the worktree stays tidy.
shutil.rmtree(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads"),
    ignore_errors=True)
os.unlink(tmp.name)
