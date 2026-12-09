"""Tests for the owner admin lockdown on a live-style config.

Run with:  python3 test_admin_lockdown.py
Uses temporary databases, so it never touches the real helpdesk.db.

Live-style means: no ALLOW_DEMO_LOGINS and no ADMIN_PASSWORD.
On that config there must be no demo account, no demo data, and
the old demo logins must not work. Then, with ADMIN_PASSWORD set
and a fresh database, the owner login must work.
"""
import os
import sqlite3
import sys
import tempfile

# Live-style config: no demo logins, no owner password set yet.
os.environ.pop("TURSO_DATABASE_URL", None)
os.environ.pop("TURSO_AUTH_TOKEN", None)
os.environ.pop("ALLOW_DEMO_LOGINS", None)
os.environ.pop("ADMIN_PASSWORD", None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as app_module

passed = 0


def check(name, condition):
    global passed
    assert condition, f"FAILED: {name}"
    passed += 1
    print(f"  ok — {name}")


def make_db():
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    app_module.DB_PATH = tmp.name
    app_module._db_ready = False
    with app_module.app.app_context():
        app_module.init_db()
    return tmp


def db_conn(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


print("Testing owner admin lockdown (live-style config)...")

# 1. A fresh live-style database has no demo data at all.
tmp1 = make_db()
app_module.app.config["TESTING"] = True
client = app_module.app.test_client()
conn = db_conn(tmp1.name)
users = conn.execute("SELECT * FROM users").fetchall()
check("live-style database has exactly one user, the owner",
      len(users) == 1 and users[0]["email"] == app_module.OWNER_EMAIL
      and users[0]["role"] == "owner")
check("live-style database has no businesses seeded",
      conn.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == 0)
check("live-style database has no tickets seeded",
      conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0)
conn.close()

# 2. The old demo login is rejected.
r = client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)
check("demo login is rejected on live-style config", b"not right" in r.data)
r = client.get("/login")
check("login page does not show the demo login", b"demo@helpdesk.com" not in r.data)

# 3. The old demo admin password is rejected.
r = client.post("/login", data={"email": app_module.OWNER_EMAIL, "password": "admin123"}, follow_redirects=True)
check("owner login with the old demo admin password is rejected", b"not right" in r.data)
r = client.post("/login", data={"email": app_module.OWNER_EMAIL, "password": "wrong-password"}, follow_redirects=True)
check("owner login with a guessed password is rejected", b"not right" in r.data)

# 4. A business can still sign up on live-style config, and it is
#    an ordinary workspace account — not an admin.
r = client.post("/register", data={
    "business_name": "Live Shop", "name": "Lena Owner",
    "email": "lena@liveshop.example", "password": "lenapass1",
}, follow_redirects=True)
check("business signup still works on live-style config", b"Dashboard" in r.data)
r = client.get("/admin", follow_redirects=True)
check("business user cannot reach /admin", b"Admins only" in r.data)

# 5. With ADMIN_PASSWORD set, the owner login works.
os.environ["ADMIN_PASSWORD"] = "live-owner-pass"
tmp2 = make_db()
r = client.post("/login", data={"email": app_module.OWNER_EMAIL, "password": "live-owner-pass"}, follow_redirects=True)
check("owner login works with ADMIN_PASSWORD set", b"Owner Admin" in r.data)
check("fresh database correctly shows no businesses yet", b"No businesses yet" in r.data)
r = client.post("/login", data={"email": "demo@helpdesk.com", "password": "demo1234"}, follow_redirects=True)
check("demo login is still rejected with ADMIN_PASSWORD set", b"not right" in r.data)

os.unlink(tmp1.name)
os.unlink(tmp2.name)
print(f"\nAll {passed} checks passed.")
