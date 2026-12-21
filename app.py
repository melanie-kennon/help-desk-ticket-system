"""
TicketTidy — tickets, kept tidy. A simple help desk for small businesses.
Built by Melanie Kennon.

What it does:
- Each business signs up for its own workspace (business name +
  admin account). Users belong to a business. Tickets, customers,
  staff, dashboard stats and Excel exports are strictly isolated
  per business — a business never sees another business's data.
- One owner account (Melanie only) can see and manage all
  businesses from /admin. The owner password comes from the
  ADMIN_PASSWORD setting on the host, never from this file.
- Tickets: create a ticket (title, description, customer, category,
  priority, status), assign it to a staff member, change its status,
  search and filter by status, priority or category, view one ticket.
- Dashboard: total tickets, open, in progress, resolved/closed,
  tickets by status chart and by category chart (Chart.js),
  recent tickets, and an alert for urgent open tickets.
- Customers: add and list customers. Staff: add and list staff.
  Team: add more logins to your own business.
- Replies: staff and customers talk on a ticket, staff keep
  internal notes customers never see, and staff reuse canned
  replies. Customers log in to their own portal to see only
  their tickets, and rate a resolved ticket happy, okay or unhappy.
- Billing: every new business gets a 30-day free trial, then the
  Starter plan at $19/month (see config.py). Businesses pay
  through a Stripe payment link — no Stripe key lives in this
  app. Paying does not change a plan by itself: the owner turns
  the plan on by hand from the owner admin page.
- Reports: download your business's tickets as an Excel file.
- Reply and fix timers (SLA): plain clock math by priority,
  with an Overdue list on the dashboard. Tags on tickets, and
  time logged on tickets, shown as hours and minutes.
- Reports page: tickets by status, agent, customer and category,
  response and resolution times, and a satisfaction summary, with
  a date range filter. Custom ticket fields (text, dropdown, date)
  your business defines itself. In-app notifications (no email)
  when a ticket is created, its status changes, or it is assigned.
- Knowledge base: staff write help articles, grouped by topic,
  and publish them. Anyone can read the published articles on the
  business's public help page, and staff can drop a link to one
  into a ticket reply. Drafts stay private to staff.

How it works:
- Plain Python + Flask. Turso in production when TURSO_DATABASE_URL
  and TURSO_AUTH_TOKEN are set, otherwise a local SQLite file
  (helpdesk.db) created automatically on the first run.
- Demo data (demo@helpdesk.com / demo1234, 14 sample tickets)
  only exists for local testing, when ALLOW_DEMO_LOGINS=1. It is
  never seeded on a live deploy, and it is removed if the flag
  is off.
- Run it with:  python3 app.py
  Then open:    http://127.0.0.1:5000
  Local demo:   ALLOW_DEMO_LOGINS=1 python3 app.py
  Demo login:   demo@helpdesk.com / demo1234
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask, flash, g, jsonify, redirect, render_template,
    request, send_file, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import config
import db as dbmod
import owner_notify

app = Flask(__name__)
# A real site on the internet needs a long random secret key kept private.
# It comes from the SECRET_KEY setting on the host. The fallback is only
# for running it on Melanie's own computer.
app.secret_key = os.environ.get(
    "SECRET_KEY", "tickettidy-dev-key-change-this-before-going-live"
)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "helpdesk.db")

# The owner (Melanie) account. It is a login name only — there is no
# mailbox at this address. Businesses log in with their own email.
OWNER_EMAIL = "admin@helpdesk-tickets.com"
# Demo logins, local testing only. They are never used on a live site
# unless ALLOW_DEMO_LOGINS=1 is set on the host.
DEMO_EMAIL = "demo@helpdesk.com"
DEMO_PASSWORD = "demo1234"
OWNER_DEMO_PASSWORD = "admin123"

CATEGORIES = ["Hardware", "Software", "Network", "Account", "Other"]
PRIORITIES = ["Low", "Medium", "High", "Urgent"]
STATUSES = ["Open", "In Progress", "Waiting", "Resolved", "Closed"]

# File attachments: files larger than this are refused, and only
# these file types are allowed.
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
ALLOWED_ATTACHMENT_EXTENSIONS = {
    "png", "jpg", "jpeg", "gif", "pdf", "txt", "csv", "xlsx", "docx", "zip",
}
RULE_ACTIONS = ["assign", "priority", "tag"]


def demo_logins_enabled():
    """True only when demo logins are turned on for local testing."""
    return os.environ.get("ALLOW_DEMO_LOGINS") == "1"


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

_db_ready = False


def get_db():
    """Open a database connection for this request, or reuse the open one."""
    if "db" not in g:
        # Turso when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set,
        # otherwise the local SQLite file. See db.py.
        g.db = dbmod.connect(DB_PATH)
        # First use in this process: make sure the tables exist.
        # This runs here, inside the worker that will use the
        # connection — never at import time. The Turso client spins
        # up a Rust tokio runtime when it is created, and a runtime
        # made before gunicorn forks its workers deadlocks in the
        # child: the worker hangs and never answers a request.
        global _db_ready
        if not _db_ready:
            _db_ready = True
            try:
                init_db()
            except Exception as exc:  # noqa: BLE001 - keep serving
                _db_ready = False
                print("warning: could not set up the database: %s" % (exc,))
            # Owner access is set up separately, so a hiccup in the
            # table setup above can never lock the owner out.
            try:
                ensure_owner_access()
            except Exception as exc:  # noqa: BLE001 - keep serving
                print("warning: could not set up owner access: %s" % (exc,))
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _table_columns(db, table):
    rows = db.execute("PRAGMA table_info(%s)" % table).fetchall()
    cols = set()
    for row in rows:
        # Read the name by position as well as by key: over a network
        # connection (Turso) the column labels on a PRAGMA result are
        # not always reliable, but the order never changes.
        try:
            cols.add(row["name"])
        except Exception:  # noqa: BLE001 - fall back to position
            cols.add(row[1])
    return cols


def _add_column(db, table, col, ddl):
    """Add a column, tolerating a database that already has it.

    Some backends report a table's columns unreliably, so a column
    that is already there can look missing; the ALTER then fails
    with "duplicate column name". That one failure is harmless —
    the column exists, which is all the migration wants — so it is
    ignored and the rest of the migration still runs.
    """
    try:
        db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, ddl))
    except Exception as exc:  # noqa: BLE001 - re-raised unless duplicate
        if "duplicate column" not in str(exc).lower():
            raise


def _table_exists(db, table):
    """True when a table exists. Used for tables other teams own,
    which may not be there yet — never assume they are."""
    row = db.execute(
        "SELECT COUNT(*) FROM sqlite_master"
        " WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row[0] > 0


def _business_dict(row):
    """Turn a businesses row into a plain dict, read by position.

    Over a network connection (Turso) the column labels a result
    comes back with are not always reliable, and a label that does
    not match makes the value render as blank — the dashboard
    showed "— plan." for a business that was on its free trial.
    The values themselves always arrive in table order, so read
    them by position and give them their names here. The first
    seven values are the businesses columns; anything after them
    (counts added by the admin list query) is passed through by
    the caller.
    """
    if row is None:
        return None
    return {
        "id": row[0],
        "name": row[1],
        "plan": row[2],
        "trial_ends": row[3],
        "subscription_status": row[4],
        "is_demo": row[5],
        "created_date": row[6],
    }


def migrate_old_db(db):
    """Bring a database made by the single-business version up to date.

    Old databases have no businesses table and no business_id on
    users, staff, customers or tickets. Each old user gets their own
    business named after them, and their rows are pointed at it, so
    nothing they made is lost and nothing leaks to anyone else.
    """
    users_cols = _table_columns(db, "users")
    if "business_id" not in users_cols:
        _add_column(db, "users", "business_id", "INTEGER")
    if "role" not in users_cols:
        _add_column(
            db, "users", "role", "TEXT NOT NULL DEFAULT 'member'"
        )
    for table in ("staff", "customers", "tickets"):
        if "business_id" not in _table_columns(db, table):
            _add_column(db, table, "business_id", "INTEGER")
    # Portal login: customers get a password only when staff set one.
    if "password_hash" not in _table_columns(db, "customers"):
        _add_column(db, "customers", "password_hash", "TEXT")
    if "merged_into_id" not in _table_columns(db, "tickets"):
        _add_column(db, "tickets", "merged_into_id", "INTEGER")
    ticket_cols = _table_columns(db, "tickets")
    for col, ddl in (
        ("created_at", "TEXT"),
        ("first_response_at", "TEXT"),
        ("resolved_at", "TEXT"),
    ):
        if col not in ticket_cols:
            _add_column(db, "tickets", col, ddl)
    # Old tickets only have a date. Treat them as made at midnight
    # on that date, so the reply and fix timers still work.
    db.execute(
        "UPDATE tickets SET created_at = created_date || 'T00:00:00'"
        " WHERE created_at IS NULL"
    )
    biz_cols = _table_columns(db, "businesses")
    for col, ddl in (
        ("plan", "TEXT NOT NULL DEFAULT 'trial'"),
        ("trial_ends", "TEXT"),
        ("subscription_status", "TEXT NOT NULL DEFAULT 'trial'"),
        ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in biz_cols:
            _add_column(db, "businesses", col, ddl)
    for user in db.execute(
        "SELECT id, name FROM users WHERE role != 'owner'"
        " AND business_id IS NULL"
    ).fetchall():
        trial_ends = (date.today() + timedelta(days=config.TRIAL_DAYS)).isoformat()
        cur = db.execute(
            "INSERT INTO businesses (name, plan, trial_ends,"
            " subscription_status, is_demo, created_date)"
            " VALUES (?, 'trial', ?, 'trial', 0, ?)",
            ("%s's Help Desk" % user["name"], trial_ends,
             date.today().isoformat()),
        )
        bid = cur.lastrowid
        db.execute(
            "UPDATE users SET business_id = ? WHERE id = ?",
            (bid, user["id"]),
        )
        for table in ("staff", "customers", "tickets"):
            db.execute(
                "UPDATE %s SET business_id = ? WHERE user_id = ?"
                " AND business_id IS NULL" % table,
                (bid, user["id"]),
            )
    db.commit()


def init_db():
    """Create the tables, migrate an old database, and seed demo data
    for local testing only (never on a live deploy)."""
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS businesses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            plan TEXT NOT NULL DEFAULT 'trial',
            trial_ends TEXT,
            subscription_status TEXT NOT NULL DEFAULT 'trial',
            is_demo INTEGER NOT NULL DEFAULT 0,
            created_date TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member'
        );
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            email TEXT,
            role TEXT,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            email TEXT,
            phone TEXT,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            customer_id INTEGER,
            staff_id INTEGER,
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            status TEXT NOT NULL,
            created_date TEXT NOT NULL,
            merged_into_id INTEGER,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (user_id) REFERENCES users (id),
            FOREIGN KEY (customer_id) REFERENCES customers (id),
            FOREIGN KEY (staff_id) REFERENCES staff (id)
        );
        """
    )
    # Replies / portal tables
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS ticket_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            author_type TEXT NOT NULL,
            author_name TEXT NOT NULL,
            body TEXT NOT NULL,
            is_internal INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id)
        );
        CREATE TABLE IF NOT EXISTS canned_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id)
        );
        CREATE TABLE IF NOT EXISTS ticket_ratings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            customer_id INTEGER NOT NULL,
            score TEXT NOT NULL,
            comment TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id),
            FOREIGN KEY (customer_id) REFERENCES customers (id)
        );
        """
    )
    migrate_old_db(db)
    # Power tables (rules, attachments, links)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS automation_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            keyword TEXT NOT NULL,
            action TEXT NOT NULL,
            action_value TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (business_id) REFERENCES businesses (id)
        );
        CREATE TABLE IF NOT EXISTS ticket_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            stored_name TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            uploaded_at TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id)
        );
        CREATE TABLE IF NOT EXISTS ticket_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_a_id INTEGER NOT NULL,
            ticket_b_id INTEGER NOT NULL,
            relation TEXT NOT NULL DEFAULT 'related',
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_a_id) REFERENCES tickets (id),
            FOREIGN KEY (ticket_b_id) REFERENCES tickets (id)
        );
        """
    )
    # Reports tables (custom fields, notifications)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS custom_fields (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            field_type TEXT NOT NULL,
            options TEXT NOT NULL DEFAULT '',
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (business_id) REFERENCES businesses (id)
        );
        CREATE TABLE IF NOT EXISTS ticket_field_values (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            field_id INTEGER NOT NULL,
            value TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id),
            FOREIGN KEY (field_id) REFERENCES custom_fields (id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            user_id INTEGER,
            message TEXT NOT NULL,
            link TEXT,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        """
    )
    if demo_logins_enabled():
        if db.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == 0:
            seed_data(db)
    # SLA / tags / time tables
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS ticket_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id)
        );
        CREATE TABLE IF NOT EXISTS time_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            minutes INTEGER NOT NULL,
            note TEXT,
            entry_date TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (ticket_id) REFERENCES tickets (id),
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        """
    )
    # Knowledge base tables (help articles)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'General',
            is_published INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (business_id) REFERENCES businesses (id)
        );
        """
    )
    db.commit()


def seed_data(db):
    """Demo business + demo account + realistic sample data, so the
    dashboard works at once for local testing.

    Only runs when ALLOW_DEMO_LOGINS=1. Demo login:
    demo@helpdesk.com / demo1234. The password is stored as a hash,
    never as plain text.
    """
    trial_ends = (date.today() + timedelta(days=config.TRIAL_DAYS)).isoformat()
    cur = db.execute(
        "INSERT INTO businesses (name, plan, trial_ends,"
        " subscription_status, is_demo, created_date)"
        " VALUES (?, 'trial', ?, 'trial', 1, ?)",
        ("Demo Help Desk", trial_ends, date.today().isoformat()),
    )
    business_id = cur.lastrowid
    cur = db.execute(
        "INSERT INTO users (business_id, name, email, password_hash, role)"
        " VALUES (?, ?, ?, ?, 'member')",
        (business_id, "Demo Help Desk", DEMO_EMAIL,
         generate_password_hash(DEMO_PASSWORD)),
    )
    user_id = cur.lastrowid

    staff = [
        ("Alex Rivera", "alex.r@example.com", "Help Desk Lead"),
        ("Jordan Smith", "jordan.s@example.com", "Support Technician"),
        ("Casey Nguyen", "casey.n@example.com", "Support Technician"),
        ("Taylor Brooks", "taylor.b@example.com", "Network Support"),
        ("Sam Carter", "sam.c@example.com", "Support Technician"),
    ]
    db.executemany(
        "INSERT INTO staff (business_id, user_id, name, email, role)"
        " VALUES (?, ?, ?, ?, ?)",
        [(business_id, user_id) + s for s in staff],
    )

    customers = [
        ("Sarah Johnson", "sarah.j@example.com", "336-555-0142"),
        ("Marcus Lee", "marcus.lee@example.com", "336-555-0187"),
        ("Emily Davis", "emily.d@example.com", "336-555-0119"),
        ("James Wilson", "james.w@example.com", "336-555-0163"),
        ("Priya Patel", "priya.p@example.com", "336-555-0128"),
        ("Tom Baker", "tom.b@example.com", "336-555-0195"),
    ]
    db.executemany(
        "INSERT INTO customers (business_id, user_id, name, email, phone)"
        " VALUES (?, ?, ?, ?, ?)",
        [(business_id, user_id) + c for c in customers],
    )

    # (title, description, customer_id, staff_id, category, priority, status, date)
    # customer_ids 1-6 and staff_ids 1-5 in the order listed above.
    # Totals: 14 tickets — Open 4, In Progress 3, Waiting 2, Resolved 3, Closed 2.
    # Urgent open tickets: 2 (tickets 1 and 5).
    tickets = [
        ("Printer will not print", "Office printer shows an error light and will not print any jobs.", 1, 1, "Hardware", "Urgent", "Open", "2026-12-01"),
        ("Email password reset", "User is locked out of email and needs a password reset.", 2, 2, "Account", "Medium", "In Progress", "2026-12-01"),
        ("Wi-Fi keeps dropping", "Wi-Fi drops every few minutes on the second floor.", 3, 4, "Network", "High", "Open", "2026-12-02"),
        ("Software will not open", "The billing program crashes as soon as it opens.", 4, 3, "Software", "High", "In Progress", "2026-12-02"),
        ("Computer will not turn on", "Desktop PC has no power at all, even with a new cable.", 5, 1, "Hardware", "Urgent", "Open", "2026-12-03"),
        ("New starter needs an account", "New starter starts Monday and needs an email account and a login.", 6, 2, "Account", "Medium", "Waiting", "2026-12-03"),
        ("Slow internet in the office", "Internet is very slow in the mornings for the whole office.", 1, 4, "Network", "Medium", "In Progress", "2026-12-04"),
        ("Screen is flickering", "Laptop screen flickers and goes black for a second at a time.", 2, 3, "Hardware", "Low", "Resolved", "2026-12-04"),
        ("Update keeps failing", "The latest software update fails at 80% every time.", 3, 5, "Software", "Medium", "Waiting", "2026-12-05"),
        ("Mouse and keyboard not working", "USB mouse and keyboard stopped working after a restart.", 4, 1, "Hardware", "Low", "Closed", "2026-11-28"),
        ("Cannot log in to the shared drive", "User gets access denied when opening the shared drive.", 5, 2, "Network", "High", "Open", "2026-12-05"),
        ("Printer is out of ink", "Colour printer is out of ink and needs a new cartridge.", 6, 5, "Other", "Low", "Resolved", "2026-11-29"),
        ("App freezes when saving", "The stock app freezes every time a sale is saved.", 1, 3, "Software", "Urgent", "Resolved", "2026-12-03"),
        ("Old laptop needs a new battery", "Battery only lasts 20 minutes and the laptop shuts down.", 2, 1, "Hardware", "High", "Closed", "2026-11-27"),
    ]
    db.executemany(
        "INSERT INTO tickets (business_id, user_id, title, description,"
        " customer_id, staff_id, category, priority, status, created_date,"
        " created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(business_id, user_id) + t + (t[7] + "T00:00:00",)
         for t in tickets],
    )


def ensure_owner_access():
    """Lock the product to Melanie only. Runs on first database use.

    If ADMIN_PASSWORD is set, the owner account uses that password,
    even when the database already exists, so changing the password
    never needs the data wiped. Without it, the owner gets a random
    password nobody knows — unless demo logins are turned on for
    local testing, when the demo password is used. The demo account
    and demo business are removed unless demo logins are turned on.
    """
    db = get_db()
    owner_password = os.environ.get("ADMIN_PASSWORD")
    demo = demo_logins_enabled()
    if not owner_password and demo:
        owner_password = OWNER_DEMO_PASSWORD
    if not owner_password:
        owner_password = secrets.token_urlsafe(32)
    owner = db.execute(
        "SELECT id FROM users WHERE email = ?", (OWNER_EMAIL,)
    ).fetchone()
    if owner is None:
        db.execute(
            "INSERT INTO users (business_id, name, email, password_hash, role)"
            " VALUES (NULL, ?, ?, ?, 'owner')",
            ("Melanie Kennon", OWNER_EMAIL,
             generate_password_hash(owner_password)),
        )
    elif os.environ.get("ADMIN_PASSWORD") or demo:
        # Only overwrite the password when one was given in the
        # settings (or demo logins are on). A random password from
        # an earlier boot is left alone.
        db.execute(
            "UPDATE users SET password_hash = ?, role = 'owner'"
            " WHERE email = ?",
            (generate_password_hash(owner_password), OWNER_EMAIL),
        )
    if not demo:
        demo_user = db.execute(
            "SELECT business_id FROM users WHERE email = ?", (DEMO_EMAIL,)
        ).fetchone()
        if demo_user is not None:
            demo_bid = demo_user["business_id"]
            db.execute("DELETE FROM users WHERE email = ?", (DEMO_EMAIL,))
            if demo_bid:
                db.execute(
                    "DELETE FROM tickets WHERE business_id = ?", (demo_bid,)
                )
                db.execute(
                    "DELETE FROM staff WHERE business_id = ?", (demo_bid,)
                )
                db.execute(
                    "DELETE FROM customers WHERE business_id = ?", (demo_bid,)
                )
                db.execute(
                    "DELETE FROM businesses WHERE id = ? AND is_demo = 1",
                    (demo_bid,),
                )
    db.commit()


# ---------------------------------------------------------------------------
# Login / accounts
# ---------------------------------------------------------------------------

def login_required(view):
    """Send anyone who is not logged in to the login page.

    Business pages are for business accounts only — the owner goes
    to /admin instead.
    """
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        user = get_db().execute(
            "SELECT role FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if user is None:
            session.clear()
            return redirect(url_for("login"))
        if user["role"] == "owner":
            return redirect(url_for("admin"))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """Only the owner (Melanie) can open owner pages. Business
    accounts are ordinary workspace accounts, not system admins."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        user = get_db().execute(
            "SELECT role FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if user is None or user["role"] != "owner":
            flash("Admins only.")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def current_business_id():
    """The logged-in business account's workspace, or None."""
    return session.get("business_id")


@app.context_processor
def inject_user():
    """Make the logged-in user and their business available in every
    template, plus whether demo logins are turned on, and how many
    unread notifications the user has (0 when the table is not
    there yet)."""
    user = None
    business = None
    unread_notifications = 0
    if "user_id" in session:
        user = get_db().execute(
            "SELECT * FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if user is not None and user["business_id"]:
            business = get_db().execute(
                "SELECT * FROM businesses WHERE id = ?",
                (user["business_id"],),
            ).fetchone()
        if (user is not None and user["business_id"]
                and user["role"] != "owner"):
            try:
                db = get_db()
                if _table_exists(db, "notifications"):
                    unread_notifications = db.execute(
                        "SELECT COUNT(*) FROM notifications"
                        " WHERE business_id = ? AND is_read = 0"
                        " AND (user_id IS NULL OR user_id = ?)",
                        (user["business_id"], user["id"]),
                    ).fetchone()[0]
            except Exception:  # noqa: BLE001 - no bell is better than a crash
                unread_notifications = 0
    return {
        "current_user": user,
        "current_business": business,
        "demo_logins_enabled": demo_logins_enabled(),
        "unread_notifications": unread_notifications,
    }


@app.route("/")
def index():
    if "portal_customer_id" in session:
        return redirect(url_for("portal"))
    if "user_id" in session:
        user = get_db().execute(
            "SELECT role FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if user is not None and user["role"] == "owner":
            return redirect(url_for("admin"))
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    """Sign a business up for its own workspace: business name plus
    the first admin account for that business. Starts a free trial."""
    if request.method == "POST":
        business_name = request.form.get("business_name", "").strip()
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        if not name or not email or not password:
            flash("Please fill in your name, email and password.")
            return redirect(url_for("register"))
        if len(password) < 6:
            flash("Your password needs to be at least 6 characters.")
            return redirect(url_for("register"))
        if not business_name:
            business_name = "%s's Help Desk" % name
        db = get_db()
        existing = db.execute(
            "SELECT id FROM users WHERE email = ?", (email,)
        ).fetchone()
        if existing:
            flash("An account with that email already exists. Try logging in.")
            return redirect(url_for("login"))
        trial_ends = (
            date.today() + timedelta(days=config.TRIAL_DAYS)
        ).isoformat()
        cur = db.execute(
            "INSERT INTO businesses (name, plan, trial_ends,"
            " subscription_status, is_demo, created_date)"
            " VALUES (?, 'trial', ?, 'trial', 0, ?)",
            (business_name, trial_ends, date.today().isoformat()),
        )
        bid = cur.lastrowid
        cur = db.execute(
            "INSERT INTO users (business_id, name, email, password_hash, role)"
            " VALUES (?, ?, ?, ?, 'member')",
            (bid, name, email, generate_password_hash(password)),
        )
        db.commit()
        session["user_id"] = cur.lastrowid
        session["business_id"] = bid
        # Tell the owner a new business signed up. This never
        # raises and is skipped when email is not set up.
        owner_notify.notify_new_business(business_name, name, email)
        return redirect(url_for("dashboard"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        db = get_db()
        user = db.execute(
            "SELECT * FROM users WHERE email = ?", (email,)
        ).fetchone()
        if user is None or not check_password_hash(user["password_hash"], password):
            flash("That email or password is not right. Please try again.")
            return redirect(url_for("login"))
        session["user_id"] = user["id"]
        session["business_id"] = user["business_id"]
        if user["role"] == "owner":
            return redirect(url_for("admin"))
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Owner admin — Melanie only
# ---------------------------------------------------------------------------

@app.route("/admin")
@admin_required
def admin():
    """List every business on the product, with user and ticket counts."""
    db = get_db()
    rows = db.execute(
        """
        SELECT b.*,
          (SELECT COUNT(*) FROM users u WHERE u.business_id = b.id)
            AS user_count,
          (SELECT COUNT(*) FROM tickets t WHERE t.business_id = b.id)
            AS ticket_count
        FROM businesses b
        ORDER BY b.created_date DESC, b.id DESC
        """
    ).fetchall()
    businesses = []
    for row in rows:
        business = _business_dict(row)
        business["user_count"] = row[7]
        business["ticket_count"] = row[8]
        businesses.append(business)
    return render_template("admin.html", businesses=businesses)


@app.route("/admin/business/<int:business_id>")
@admin_required
def admin_business(business_id):
    """One business, as the owner sees it: its users and its tickets."""
    db = get_db()
    business = _business_dict(db.execute(
        "SELECT * FROM businesses WHERE id = ?", (business_id,)
    ).fetchone())
    if business is None:
        flash("That business was not found.")
        return redirect(url_for("admin"))
    users = db.execute(
        "SELECT * FROM users WHERE business_id = ? ORDER BY name",
        (business_id,),
    ).fetchall()
    tickets = db.execute(
        """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.business_id = ?
        ORDER BY t.created_date DESC, t.id DESC LIMIT 20
        """,
        (business_id,),
    ).fetchall()
    return render_template(
        "admin_business.html", business=business, users=users,
        tickets=tickets,
    )


@app.route("/admin/business/<int:business_id>/plan", methods=["POST"])
@admin_required
def admin_business_plan(business_id):
    """Set a business's plan by hand (owner only).

    Paying the Stripe payment link never changes a plan by
    itself — the owner checks Stripe, then switches the plan
    here. Only the two real plan values are accepted.
    """
    plan = request.form.get("plan", "")
    if plan not in ("trial", "starter"):
        flash("That plan is not one of the plan choices.")
        return redirect(url_for("admin_business", business_id=business_id))
    db = get_db()
    business = db.execute(
        "SELECT id FROM businesses WHERE id = ?", (business_id,)
    ).fetchone()
    if business is None:
        flash("That business was not found.")
        return redirect(url_for("admin"))
    db.execute(
        "UPDATE businesses SET plan = ? WHERE id = ?", (plan, business_id)
    )
    db.commit()
    flash("Plan saved.")
    return redirect(url_for("admin_business", business_id=business_id))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    bid = current_business_id()
    business = _business_dict(db.execute(
        "SELECT * FROM businesses WHERE id = ?", (bid,)
    ).fetchone())

    def count(where, args=()):
        return db.execute(
            "SELECT COUNT(*) FROM tickets WHERE business_id = ? %s" % where,
            (bid,) + tuple(args),
        ).fetchone()[0]

    total = count("")
    open_count = count("AND status = ?", ("Open",))
    in_progress = count("AND status = ?", ("In Progress",))
    waiting = count("AND status = ?", ("Waiting",))
    resolved = count("AND status IN ('Resolved', 'Closed')")
    urgent_open = db.execute(
        "SELECT * FROM tickets WHERE business_id = ? AND priority = 'Urgent'"
        " AND status = 'Open' ORDER BY created_date",
        (bid,),
    ).fetchall()
    total_customers = db.execute(
        "SELECT COUNT(*) FROM customers WHERE business_id = ?", (bid,)
    ).fetchone()[0]
    # Overdue tickets: past the first-reply time with no reply yet,
    # or past the fix time and still not fixed. Plain clock math.
    overdue_tickets = []
    for row in db.execute(
        "SELECT * FROM tickets WHERE business_id = ?", (bid,)
    ).fetchall():
        info = sla_info(row)
        if info["overdue"]:
            missed = []
            if info["response_overdue"]:
                missed.append("first reply")
            if info["resolve_overdue"]:
                missed.append("fix")
            overdue_tickets.append(
                {"ticket": row, "missed": " and ".join(missed)}
            )
    recent = db.execute(
        """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.business_id = ?
        ORDER BY t.created_date DESC, t.id DESC LIMIT 5
        """,
        (bid,),
    ).fetchall()
    return render_template(
        "dashboard.html",
        business=business,
        total_tickets=total,
        open_tickets=open_count,
        in_progress=in_progress,
        waiting=waiting,
        resolved_closed=resolved,
        urgent_open=urgent_open,
        overdue_tickets=overdue_tickets,
        total_customers=total_customers,
        recent_tickets=recent,
    )


@app.route("/api/charts")
@login_required
def chart_data():
    """JSON for the two dashboard charts: tickets by status, by category."""
    db = get_db()
    bid = current_business_id()
    by_status = db.execute(
        "SELECT status, COUNT(*) AS n FROM tickets WHERE business_id = ?"
        " GROUP BY status",
        (bid,),
    ).fetchall()
    by_category = db.execute(
        "SELECT category, COUNT(*) AS n FROM tickets WHERE business_id = ?"
        " GROUP BY category ORDER BY n DESC",
        (bid,),
    ).fetchall()
    # Keep statuses in a fixed order so the chart is easy to read.
    status_order = {s: i for i, s in enumerate(STATUSES)}
    by_status = sorted(by_status, key=lambda r: status_order.get(r["status"], 99))
    return jsonify(
        {
            "statuses": [row["status"] for row in by_status],
            "status_counts": [row["n"] for row in by_status],
            "categories": [row["category"] for row in by_category],
            "category_counts": [row["n"] for row in by_category],
        }
    )


# ---------------------------------------------------------------------------
# Tickets
# ---------------------------------------------------------------------------

def ticket_list_query(bid, search="", status="", priority="", category="",
                      staff_id="", customer_id="", tag="",
                      date_from="", date_to=""):
    """Build the filtered ticket list query. Returns (sql, args)."""
    sql = """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.business_id = ?
    """
    args = [bid]
    if search:
        sql += " AND (t.title LIKE ? OR t.description LIKE ?)"
        args += ["%" + search + "%", "%" + search + "%"]
    if status:
        sql += " AND t.status = ?"
        args.append(status)
    if priority:
        sql += " AND t.priority = ?"
        args.append(priority)
    if category:
        sql += " AND t.category = ?"
        args.append(category)
    if staff_id:
        sql += " AND t.staff_id = ?"
        args.append(staff_id)
    if customer_id:
        sql += " AND t.customer_id = ?"
        args.append(customer_id)
    if tag:
        sql += (
            " AND EXISTS (SELECT 1 FROM ticket_tags tt"
            " WHERE tt.ticket_id = t.id AND tt.business_id = ?"
            " AND tt.tag = ?)"
        )
        args += [bid, tag]
    if date_from:
        sql += " AND t.created_date >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND t.created_date <= ?"
        args.append(date_to)
    sql += " ORDER BY t.created_date DESC, t.id DESC"
    return sql, args


@app.route("/tickets")
@login_required
def tickets():
    db = get_db()
    bid = current_business_id()
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    priority = request.args.get("priority", "")
    category = request.args.get("category", "")
    staff_id = request.args.get("staff_id", "")
    customer_id = request.args.get("customer_id", "")
    tag = request.args.get("tag", "").strip()
    date_from = request.args.get("from", "")
    date_to = request.args.get("to", "")
    sql, args = ticket_list_query(
        bid, search, status, priority, category,
        staff_id, customer_id, tag, date_from, date_to,
    )
    rows = db.execute(sql, args).fetchall()
    customers = db.execute(
        "SELECT * FROM customers WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    # Tags and reply/fix timers for each ticket on this page.
    ticket_tags = {}
    sla_labels = {}
    if rows:
        ids = [row["id"] for row in rows]
        placeholders = ",".join("?" * len(ids))
        for row in db.execute(
            "SELECT ticket_id, tag FROM ticket_tags"
            " WHERE business_id = ? AND ticket_id IN (%s)"
            " ORDER BY tag" % placeholders,
            (bid,) + tuple(ids),
        ).fetchall():
            ticket_tags.setdefault(row["ticket_id"], []).append(row["tag"])
        for row in rows:
            sla_labels[row["id"]] = sla_info(row)["due_text"]
    return render_template(
        "tickets.html", tickets=rows, search=search, status=status,
        priority=priority, category=category,
        staff_id=staff_id, customer_id=customer_id, tag=tag,
        date_from=date_from, date_to=date_to,
        ticket_tags=ticket_tags, sla_labels=sla_labels,
        statuses=STATUSES, priorities=PRIORITIES, categories=CATEGORIES,
        customers=customers, staff=staff,
    )


@app.route("/tickets/new", methods=["GET", "POST"])
@login_required
def new_ticket():
    db = get_db()
    bid = current_business_id()
    uid = session["user_id"]
    if request.method == "POST":
        title = request.form["title"].strip()
        description = request.form["description"].strip()
        category = request.form["category"]
        priority = request.form["priority"]
        customer_id = request.form.get("customer_id") or None
        staff_id = request.form.get("staff_id") or None
        if not title or not description:
            flash("Please give the ticket a title and a description.")
            return redirect(url_for("new_ticket"))
        if category not in CATEGORIES:
            category = "Other"
        if priority not in PRIORITIES:
            priority = "Medium"
        cur = db.execute(
            "INSERT INTO tickets (business_id, user_id, title, description,"
            " customer_id, staff_id, category, priority, status, created_date,"
            " created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?, ?)",
            (bid, uid, title, description, customer_id, staff_id,
             category, priority, date.today().isoformat(),
             datetime.now().isoformat()),
        )
        # Simple rules run on every new ticket (see
        # apply_automation_rules below).
        apply_automation_rules(db, bid, cur.lastrowid, title, description)
        ticket_id = cur.lastrowid
        _save_ticket_field_values(db, bid, ticket_id, request.form)
        notify(
            db, bid, None, "New ticket: %s." % title,
            url_for("ticket_detail", ticket_id=ticket_id),
        )
        db.commit()
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    customers = db.execute(
        "SELECT * FROM customers WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    return render_template(
        "new_ticket.html", customers=customers, staff=staff,
        categories=CATEGORIES, priorities=PRIORITIES,
        custom_fields=_custom_field_dicts(db, bid), field_values={},
    )


@app.route("/tickets/<int:ticket_id>")
@login_required
def ticket_detail(ticket_id):
    db = get_db()
    bid = current_business_id()
    ticket = db.execute(
        """
        SELECT t.*, c.name AS customer_name, c.email AS customer_email,
               s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.id = ? AND t.business_id = ?
        """,
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name",
        (bid,),
    ).fetchall()
    replies = db.execute(
        "SELECT * FROM ticket_replies WHERE ticket_id = ?"
        " AND business_id = ? AND is_internal = 0"
        " ORDER BY created_at, id",
        (ticket_id, bid),
    ).fetchall()
    internal_notes = db.execute(
        "SELECT * FROM ticket_replies WHERE ticket_id = ?"
        " AND business_id = ? AND is_internal = 1"
        " ORDER BY created_at, id",
        (ticket_id, bid),
    ).fetchall()
    rating = db.execute(
        "SELECT * FROM ticket_ratings WHERE ticket_id = ?"
        " AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    canned = db.execute(
        "SELECT * FROM canned_replies WHERE business_id = ? ORDER BY title",
        (bid,),
    ).fetchall()
    # A canned reply picked on the page comes back as ?canned=<id>
    # and fills in the reply box.
    prefill = ""
    canned_id = request.args.get("canned", type=int)
    if canned_id:
        chosen = db.execute(
            "SELECT * FROM canned_replies WHERE id = ? AND business_id = ?",
            (canned_id, bid),
        ).fetchone()
        if chosen is not None:
            prefill = chosen["body"]
    # A help article picked on the page comes back as ?article=<id>
    # and fills the reply box with the article's title and link,
    # so staff can point the customer at written help.
    articles = db.execute(
        "SELECT * FROM articles WHERE business_id = ? AND is_published = 1"
        " ORDER BY category, title",
        (bid,),
    ).fetchall()
    article_id = request.args.get("article", type=int)
    if article_id:
        chosen = db.execute(
            "SELECT * FROM articles WHERE id = ? AND business_id = ?"
            " AND is_published = 1",
            (article_id, bid),
        ).fetchone()
        if chosen is not None:
            prefill = (
                "This help article may help: %s\n%s"
                % (
                    chosen["title"],
                    url_for(
                        "help_article",
                        business_id=bid,
                        article_id=chosen["id"],
                        _external=True,
                    ),
                )
            )
    attachments = db.execute(
        "SELECT * FROM ticket_attachments"
        " WHERE ticket_id = ? AND business_id = ? ORDER BY uploaded_at, id",
        (ticket_id, bid),
    ).fetchall()
    other_tickets = db.execute(
        "SELECT id, title, status FROM tickets"
        " WHERE business_id = ? AND id != ? AND merged_into_id IS NULL"
        " ORDER BY created_date DESC, id DESC",
        (bid, ticket_id),
    ).fetchall()
    merged_target = None
    if ticket["merged_into_id"] is not None:
        merged_target = db.execute(
            "SELECT id, title FROM tickets WHERE id = ? AND business_id = ?",
            (ticket["merged_into_id"], bid),
        ).fetchone()
    # Links in either direction, with the other ticket's title.
    links = []
    for link in db.execute(
        "SELECT * FROM ticket_links WHERE business_id = ?"
        " AND (ticket_a_id = ? OR ticket_b_id = ?)",
        (bid, ticket_id, ticket_id),
    ).fetchall():
        other_id = (
            link["ticket_b_id"]
            if link["ticket_a_id"] == ticket_id
            else link["ticket_a_id"]
        )
        other = db.execute(
            "SELECT id, title FROM tickets WHERE id = ? AND business_id = ?",
            (other_id, bid),
        ).fetchone()
        if other is not None:
            links.append((link, other))
    tags = db.execute(
        "SELECT tag FROM ticket_tags"
        " WHERE business_id = ? AND ticket_id = ? ORDER BY tag",
        (bid, ticket_id),
    ).fetchall()
    time_entries = db.execute(
        """
        SELECT te.*, u.name AS user_name
        FROM time_entries te
        LEFT JOIN users u ON u.id = te.user_id
        WHERE te.business_id = ? AND te.ticket_id = ?
        ORDER BY te.entry_date DESC, te.id DESC
        """,
        (bid, ticket_id),
    ).fetchall()
    total_minutes = db.execute(
        "SELECT COALESCE(SUM(minutes), 0) FROM time_entries"
        " WHERE business_id = ? AND ticket_id = ?",
        (bid, ticket_id),
    ).fetchone()[0]
    ticket_field_values = db.execute(
        """
        SELECT f.id AS field_id, f.name AS name, v.value AS value
        FROM ticket_field_values v
        JOIN custom_fields f ON f.id = v.field_id
        WHERE v.ticket_id = ? AND v.business_id = ?
        ORDER BY f.sort_order, f.id
        """,
        (ticket_id, bid),
    ).fetchall()
    field_values = {
        row["field_id"]: row["value"] for row in ticket_field_values
    }
    return render_template(
        "ticket_detail.html", ticket=ticket, staff=staff, statuses=STATUSES,
        replies=replies, internal_notes=internal_notes, rating=rating,
        canned=canned, prefill=prefill, rating_labels=RATING_LABELS,
        articles=articles,
        attachments=attachments, other_tickets=other_tickets,
        merged_target=merged_target, links=links,
        sla=sla_info(ticket), tags=tags, time_entries=time_entries,
        total_minutes=total_minutes,
        total_time_text=format_minutes(total_minutes),
        custom_fields=_custom_field_dicts(db, bid),
        field_values=field_values,
        ticket_field_values=ticket_field_values,
    )


@app.route("/tickets/<int:ticket_id>/status", methods=["POST"])
@login_required
def change_status(ticket_id):
    new_status = request.form["status"]
    if new_status not in STATUSES:
        flash("That is not a valid status.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db = get_db()
    bid = current_business_id()
    ticket = db.execute(
        "SELECT merged_into_id, resolved_at, title FROM tickets"
        " WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    # A ticket that was merged into another ticket stays closed.
    if ticket["merged_into_id"] is not None and new_status != "Closed":
        flash(
            "This ticket was merged into ticket #%d and cannot be"
            " reopened." % ticket["merged_into_id"]
        )
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    if new_status in ("Resolved", "Closed"):
        # Fixed now, unless it was already marked fixed before.
        resolved_at = ticket["resolved_at"] or datetime.now().isoformat()
    else:
        # Reopened: the fix timer starts again.
        resolved_at = None
    db.execute(
        "UPDATE tickets SET status = ?, resolved_at = ?"
        " WHERE id = ? AND business_id = ?",
        (new_status, resolved_at, ticket_id, bid),
    )
    notify(
        db, bid, None,
        "Ticket '%s' is now %s." % (ticket["title"], new_status),
        url_for("ticket_detail", ticket_id=ticket_id),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/assign", methods=["POST"])
@login_required
def assign_ticket(ticket_id):
    staff_id = request.form.get("staff_id") or None
    db = get_db()
    bid = current_business_id()
    ticket = db.execute(
        "SELECT id, title FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    # Only assign to staff in this business — check the staff member
    # exists and belongs to this business first.
    staff_name = "Unassigned"
    if staff_id:
        member = db.execute(
            "SELECT id, name FROM staff WHERE id = ? AND business_id = ?",
            (staff_id, bid),
        ).fetchone()
        if member is None:
            flash("That staff member was not found.")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))
        staff_name = member["name"]
    db.execute(
        "UPDATE tickets SET staff_id = ? WHERE id = ? AND business_id = ?",
        (staff_id, ticket_id, bid),
    )
    notify(
        db, bid, None,
        "Ticket '%s' is now assigned to %s." % (ticket["title"], staff_name),
        url_for("ticket_detail", ticket_id=ticket_id),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/delete", methods=["POST"])
@login_required
def delete_ticket(ticket_id):
    db = get_db()
    bid = current_business_id()
    db.execute(
        "DELETE FROM ticket_replies WHERE ticket_id = ? AND business_id = ?",
        (ticket_id, bid),
    )
    db.execute(
        "DELETE FROM ticket_ratings WHERE ticket_id = ? AND business_id = ?",
        (ticket_id, bid),
    )
    db.execute(
        "DELETE FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    )
    db.commit()
    return redirect(url_for("tickets"))


# ---------------------------------------------------------------------------
# --- Replies, canned replies, customer portal ---
# ---------------------------------------------------------------------------

RATING_SCORES = ["happy", "okay", "unhappy"]
RATING_LABELS = {"happy": "Happy", "okay": "Okay", "unhappy": "Unhappy"}


def portal_required(view):
    """Only a logged-in portal customer can open portal pages."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "portal_customer_id" not in session:
            return redirect(url_for("portal_login"))
        return view(*args, **kwargs)
    return wrapped


def _portal_customer(db):
    """The logged-in portal customer, or None if they are gone."""
    if "portal_customer_id" not in session:
        return None
    return db.execute(
        "SELECT * FROM customers WHERE id = ? AND business_id = ?",
        (session["portal_customer_id"], session["portal_business_id"]),
    ).fetchone()


def _own_ticket(db, ticket_id, customer_id, bid):
    """A ticket that belongs to this business and this customer."""
    return db.execute(
        """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.id = ? AND t.business_id = ? AND t.customer_id = ?
        """,
        (ticket_id, bid, customer_id),
    ).fetchone()


def _staff_ticket(db, ticket_id, bid):
    """A ticket that belongs to this business, for staff pages."""
    return db.execute(
        "SELECT * FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()


@app.route("/tickets/<int:ticket_id>/reply", methods=["POST"])
@login_required
def add_reply(ticket_id):
    """Staff reply on a ticket — a public reply the customer sees,
    or an internal note only staff can see."""
    db = get_db()
    bid = current_business_id()
    ticket = _staff_ticket(db, ticket_id, bid)
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    body = request.form.get("body", "").strip()
    is_internal = 1 if request.form.get("is_internal") == "1" else 0
    if not body:
        flash("Write something first.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    user = db.execute(
        "SELECT name FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()
    db.execute(
        "INSERT INTO ticket_replies (business_id, ticket_id, author_type,"
        " author_name, body, is_internal, created_at)"
        " VALUES (?, ?, 'staff', ?, ?, ?, ?)",
        (bid, ticket_id, user["name"], body, is_internal,
         datetime.now().isoformat()),
    )
    db.commit()
    if not is_internal:
        # A public staff reply is the first reply: the reply timer
        # stops here (see record_first_response).
        record_first_response(db, bid, ticket_id)
        notify(
            db, bid, None,
            "New reply on ticket '%s'." % ticket["title"],
            url_for("ticket_detail", ticket_id=ticket_id),
        )
        db.commit()
    flash("Internal note saved." if is_internal else "Reply sent.")
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/canned")
@login_required
def canned_replies():
    """List the business's saved replies."""
    db = get_db()
    rows = db.execute(
        "SELECT * FROM canned_replies WHERE business_id = ? ORDER BY title",
        (current_business_id(),),
    ).fetchall()
    return render_template("canned.html", canned=rows)


@app.route("/canned/add", methods=["POST"])
@login_required
def add_canned_reply():
    title = request.form.get("title", "").strip()
    body = request.form.get("body", "").strip()
    if not title or not body:
        flash("Give the canned reply a title and some words.")
        return redirect(url_for("canned_replies"))
    db = get_db()
    db.execute(
        "INSERT INTO canned_replies (business_id, title, body)"
        " VALUES (?, ?, ?)",
        (current_business_id(), title, body),
    )
    db.commit()
    return redirect(url_for("canned_replies"))


@app.route("/canned/<int:canned_id>/delete", methods=["POST"])
@login_required
def delete_canned_reply(canned_id):
    db = get_db()
    db.execute(
        "DELETE FROM canned_replies WHERE id = ? AND business_id = ?",
        (canned_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("canned_replies"))


# ---------------------------------------------------------------------------
# Knowledge base (help articles)
# ---------------------------------------------------------------------------

def _staff_article(db, article_id, bid):
    """An article that belongs to this business, for staff pages."""
    return db.execute(
        "SELECT * FROM articles WHERE id = ? AND business_id = ?",
        (article_id, bid),
    ).fetchone()


@app.route("/articles")
@login_required
def articles_list():
    """Staff list of the business's help articles, drafts included."""
    db = get_db()
    rows = db.execute(
        "SELECT * FROM articles WHERE business_id = ?"
        " ORDER BY category, title",
        (current_business_id(),),
    ).fetchall()
    return render_template("articles.html", articles=rows)


@app.route("/articles/add", methods=["POST"])
@login_required
def add_article():
    title = request.form.get("title", "").strip()
    body = request.form.get("body", "").strip()
    category = request.form.get("category", "").strip() or "General"
    publish = 1 if request.form.get("is_published") == "1" else 0
    if not title or not body:
        flash("Give the article a title and some words.")
        return redirect(url_for("articles_list"))
    db = get_db()
    now = datetime.now().isoformat()
    db.execute(
        "INSERT INTO articles (business_id, title, body, category,"
        " is_published, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (current_business_id(), title, body, category, publish, now, now),
    )
    db.commit()
    flash("Article saved.")
    return redirect(url_for("articles_list"))


@app.route("/articles/<int:article_id>/edit", methods=["GET", "POST"])
@login_required
def edit_article(article_id):
    """Change a help article: title, words, topic, or whether it is
    published. Only the business that owns it can open this page."""
    db = get_db()
    bid = current_business_id()
    article = _staff_article(db, article_id, bid)
    if article is None:
        flash("That article was not found.")
        return redirect(url_for("articles_list"))
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        category = request.form.get("category", "").strip() or "General"
        publish = 1 if request.form.get("is_published") == "1" else 0
        if not title or not body:
            flash("Give the article a title and some words.")
            return redirect(
                url_for("edit_article", article_id=article_id)
            )
        db.execute(
            "UPDATE articles SET title = ?, body = ?, category = ?,"
            " is_published = ?, updated_at = ?"
            " WHERE id = ? AND business_id = ?",
            (title, body, category, publish,
             datetime.now().isoformat(), article_id, bid),
        )
        db.commit()
        flash("Article saved.")
        return redirect(url_for("articles_list"))
    return render_template("article_edit.html", article=article)


@app.route("/articles/<int:article_id>/publish", methods=["POST"])
@login_required
def publish_article(article_id):
    db = get_db()
    db.execute(
        "UPDATE articles SET is_published = 1, updated_at = ?"
        " WHERE id = ? AND business_id = ?",
        (datetime.now().isoformat(), article_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("articles_list"))


@app.route("/articles/<int:article_id>/unpublish", methods=["POST"])
@login_required
def unpublish_article(article_id):
    db = get_db()
    db.execute(
        "UPDATE articles SET is_published = 0, updated_at = ?"
        " WHERE id = ? AND business_id = ?",
        (datetime.now().isoformat(), article_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("articles_list"))


@app.route("/articles/<int:article_id>/delete", methods=["POST"])
@login_required
def delete_article(article_id):
    db = get_db()
    db.execute(
        "DELETE FROM articles WHERE id = ? AND business_id = ?",
        (article_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("articles_list"))


def _public_business(db, business_id):
    """A business by id, for the public help pages."""
    return db.execute(
        "SELECT * FROM businesses WHERE id = ?", (business_id,)
    ).fetchone()


def _published_articles(db, bid, search=""):
    """Published articles for one business. A search matches every
    word in the title, the words, or the topic."""
    words = [word for word in search.split() if word]
    sql = (
        "SELECT * FROM articles WHERE business_id = ?"
        " AND is_published = 1"
    )
    args = [bid]
    for word in words:
        like = "%%%s%%" % word
        sql += " AND (title LIKE ? OR body LIKE ? OR category LIKE ?)"
        args.extend([like, like, like])
    sql += " ORDER BY category, title"
    return db.execute(sql, args).fetchall()


@app.route("/help/<int:business_id>")
def help_list(business_id):
    """The business's public help page: published articles only,
    grouped by topic, with a word search. No login needed."""
    db = get_db()
    business = _public_business(db, business_id)
    if business is None:
        flash("That help page was not found.")
        return redirect(url_for("index"))
    search = request.args.get("q", "").strip()
    articles = _published_articles(db, business_id, search)
    grouped = {}
    for article in articles:
        grouped.setdefault(article["category"], []).append(article)
    return render_template(
        "help_list.html", business=business, grouped=grouped,
        search=search,
    )


@app.route("/help/<int:business_id>/<int:article_id>")
def help_article(business_id, article_id):
    """Read one published article. Drafts, and other businesses'
    articles, are never shown here."""
    db = get_db()
    business = _public_business(db, business_id)
    if business is None:
        flash("That help page was not found.")
        return redirect(url_for("index"))
    article = db.execute(
        "SELECT * FROM articles WHERE id = ? AND business_id = ?"
        " AND is_published = 1",
        (article_id, business_id),
    ).fetchone()
    if article is None:
        flash("That article was not found.")
        return redirect(url_for("help_list", business_id=business_id))
    return render_template(
        "help_article.html", business=business, article=article,
    )


@app.route("/portal/login", methods=["GET", "POST"])
def portal_login():
    """Customers log in here to see their own tickets. They use the
    email and portal password their business set for them. A
    customer with no portal password cannot log in at all."""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        customer = None
        for row in db.execute(
            "SELECT * FROM customers WHERE email = ?"
            " AND password_hash IS NOT NULL",
            (email,),
        ).fetchall():
            if check_password_hash(row["password_hash"], password):
                customer = row
                break
        if customer is None:
            flash("That email or password is not right. Please try again.")
            return redirect(url_for("portal_login"))
        session["portal_customer_id"] = customer["id"]
        session["portal_business_id"] = customer["business_id"]
        return redirect(url_for("portal"))
    return render_template("portal_login.html")


@app.route("/portal/logout")
def portal_logout():
    session.pop("portal_customer_id", None)
    session.pop("portal_business_id", None)
    return redirect(url_for("portal_login"))


@app.route("/portal")
@portal_required
def portal():
    """The customer's own tickets — never anyone else's."""
    db = get_db()
    customer = _portal_customer(db)
    if customer is None:
        session.pop("portal_customer_id", None)
        session.pop("portal_business_id", None)
        return redirect(url_for("portal_login"))
    business = db.execute(
        "SELECT * FROM businesses WHERE id = ?",
        (customer["business_id"],),
    ).fetchone()
    tickets = db.execute(
        """
        SELECT t.*, s.name AS staff_name
        FROM tickets t
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.business_id = ? AND t.customer_id = ?
        ORDER BY t.created_date DESC, t.id DESC
        """,
        (customer["business_id"], customer["id"]),
    ).fetchall()
    return render_template(
        "portal.html", customer=customer, business=business,
        tickets=tickets,
    )


@app.route("/portal/tickets/<int:ticket_id>")
@portal_required
def portal_ticket(ticket_id):
    """One of the customer's own tickets, with public replies only.
    Internal notes are never shown here."""
    db = get_db()
    customer = _portal_customer(db)
    if customer is None:
        session.pop("portal_customer_id", None)
        session.pop("portal_business_id", None)
        return redirect(url_for("portal_login"))
    ticket = _own_ticket(
        db, ticket_id, customer["id"], customer["business_id"]
    )
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("portal"))
    replies = db.execute(
        "SELECT * FROM ticket_replies WHERE ticket_id = ?"
        " AND business_id = ? AND is_internal = 0"
        " ORDER BY created_at, id",
        (ticket_id, customer["business_id"]),
    ).fetchall()
    rating = db.execute(
        "SELECT * FROM ticket_ratings WHERE ticket_id = ?"
        " AND business_id = ?",
        (ticket_id, customer["business_id"]),
    ).fetchone()
    return render_template(
        "portal_ticket.html", customer=customer, ticket=ticket,
        replies=replies, rating=rating, rating_labels=RATING_LABELS,
    )


@app.route("/portal/tickets/<int:ticket_id>/reply", methods=["POST"])
@portal_required
def portal_reply(ticket_id):
    """A customer replies on their own ticket. The reply is public —
    customers can never write internal notes."""
    db = get_db()
    customer = _portal_customer(db)
    if customer is None:
        return redirect(url_for("portal_login"))
    ticket = _own_ticket(
        db, ticket_id, customer["id"], customer["business_id"]
    )
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("portal"))
    body = request.form.get("body", "").strip()
    if not body:
        flash("Write something first.")
        return redirect(url_for("portal_ticket", ticket_id=ticket_id))
    db.execute(
        "INSERT INTO ticket_replies (business_id, ticket_id, author_type,"
        " author_name, body, is_internal, created_at)"
        " VALUES (?, ?, 'customer', ?, ?, 0, ?)",
        (customer["business_id"], ticket_id, customer["name"], body,
         datetime.now().isoformat()),
    )
    notify(
        db, customer["business_id"], None,
        "Customer %s replied on ticket '%s'."
        % (customer["name"], ticket["title"]),
        url_for("ticket_detail", ticket_id=ticket_id),
    )
    db.commit()
    flash("Reply sent.")
    return redirect(url_for("portal_ticket", ticket_id=ticket_id))


@app.route("/portal/tickets/<int:ticket_id>/rate", methods=["POST"])
@portal_required
def portal_rate(ticket_id):
    """Rate a resolved or closed ticket: happy, okay or unhappy.
    One rating per ticket — a second try is turned away."""
    db = get_db()
    customer = _portal_customer(db)
    if customer is None:
        return redirect(url_for("portal_login"))
    ticket = _own_ticket(
        db, ticket_id, customer["id"], customer["business_id"]
    )
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("portal"))
    if ticket["status"] not in ("Resolved", "Closed"):
        flash("You can rate this ticket once it is resolved.")
        return redirect(url_for("portal_ticket", ticket_id=ticket_id))
    existing = db.execute(
        "SELECT id FROM ticket_ratings WHERE ticket_id = ?"
        " AND business_id = ?",
        (ticket_id, customer["business_id"]),
    ).fetchone()
    if existing is not None:
        flash("You already rated this ticket.")
        return redirect(url_for("portal_ticket", ticket_id=ticket_id))
    score = request.form.get("score", "")
    comment = request.form.get("comment", "").strip()
    if score not in RATING_SCORES:
        flash("Pick happy, okay or unhappy.")
        return redirect(url_for("portal_ticket", ticket_id=ticket_id))
    db.execute(
        "INSERT INTO ticket_ratings (business_id, ticket_id, customer_id,"
        " score, comment, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (customer["business_id"], ticket_id, customer["id"], score,
         comment, datetime.now().isoformat()),
    )
    db.commit()
    flash("Thanks for rating us.")
    return redirect(url_for("portal_ticket", ticket_id=ticket_id))


# ---------------------------------------------------------------------------
# Customers and staff
# ---------------------------------------------------------------------------

@app.route("/customers")
@login_required
def customers():
    db = get_db()
    rows = db.execute(
        "SELECT * FROM customers WHERE business_id = ? ORDER BY name",
        (current_business_id(),),
    ).fetchall()
    return render_template("customers.html", customers=rows)


@app.route("/customers/add", methods=["POST"])
@login_required
def add_customer():
    # A portal password is optional: give one and the customer can
    # log in to the portal to see their own tickets. Leave it blank
    # and the customer has no portal login.
    portal_password = request.form.get("portal_password", "")
    password_hash = None
    if portal_password:
        if len(portal_password) < 6:
            flash("The portal password needs to be at least 6 characters.")
            return redirect(url_for("customers"))
        password_hash = generate_password_hash(portal_password)
    db = get_db()
    db.execute(
        "INSERT INTO customers (business_id, user_id, name, email, phone,"
        " password_hash) VALUES (?, ?, ?, ?, ?, ?)",
        (
            current_business_id(),
            session["user_id"],
            request.form["name"].strip(),
            request.form.get("email", "").strip(),
            request.form.get("phone", "").strip(),
            password_hash,
        ),
    )
    db.commit()
    return redirect(url_for("customers"))


@app.route("/staff")
@login_required
def staff_list():
    db = get_db()
    rows = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name",
        (current_business_id(),),
    ).fetchall()
    return render_template("staff.html", staff=rows)


@app.route("/staff/add", methods=["POST"])
@login_required
def add_staff():
    db = get_db()
    db.execute(
        "INSERT INTO staff (business_id, user_id, name, email, role)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            current_business_id(),
            session["user_id"],
            request.form["name"].strip(),
            request.form.get("email", "").strip(),
            request.form.get("role", "").strip(),
        ),
    )
    db.commit()
    return redirect(url_for("staff_list"))


# --- Automation rules, attachments, merge/link ---

def _table_exists(db, table):
    """True when a table exists in this database. Other teams own
    ticket_replies, ticket_tags and time_entries, so they may not
    exist here yet — every use of them checks first."""
    return len(_table_columns(db, table)) > 0


def apply_automation_rules(db, bid, ticket_id, title, description):
    """Run this business's active simple rules on a new ticket.

    A rule is a plain if-this-then-that trigger: if its keyword
    appears anywhere in the ticket's title or description (any
    case), apply its action. Rules run in the order they were
    created. TicketTidy has no AI — these are simple rules only.
    """
    rules = db.execute(
        "SELECT * FROM automation_rules WHERE business_id = ?"
        " AND is_active = 1 ORDER BY id",
        (bid,),
    ).fetchall()
    text = ((title or "") + " " + (description or "")).lower()
    for rule in rules:
        keyword = (rule["keyword"] or "").strip().lower()
        if not keyword or keyword not in text:
            continue
        if rule["action"] == "assign":
            # Only assign to a staff member in this business.
            member = db.execute(
                "SELECT id FROM staff WHERE id = ? AND business_id = ?",
                (rule["action_value"], bid),
            ).fetchone()
            if member is not None:
                db.execute(
                    "UPDATE tickets SET staff_id = ?"
                    " WHERE id = ? AND business_id = ?",
                    (member["id"], ticket_id, bid),
                )
        elif rule["action"] == "priority":
            if rule["action_value"] in PRIORITIES:
                db.execute(
                    "UPDATE tickets SET priority = ?"
                    " WHERE id = ? AND business_id = ?",
                    (rule["action_value"], ticket_id, bid),
                )
        elif rule["action"] == "tag":
            # Tags belong to another team: only use the table if it
            # is there, and only with the columns it actually has.
            # If it is missing, the rule is skipped quietly.
            cols = _table_columns(db, "ticket_tags")
            if "ticket_id" in cols and "tag" in cols:
                if "business_id" in cols:
                    db.execute(
                        "INSERT INTO ticket_tags"
                        " (business_id, ticket_id, tag) VALUES (?, ?, ?)",
                        (bid, ticket_id, rule["action_value"]),
                    )
                else:
                    db.execute(
                        "INSERT INTO ticket_tags (ticket_id, tag)"
                        " VALUES (?, ?)",
                        (ticket_id, rule["action_value"]),
                    )


@app.route("/rules")
@login_required
def rules_list():
    """List this business's simple rules, and the form to add one."""
    db = get_db()
    bid = current_business_id()
    rules = db.execute(
        "SELECT * FROM automation_rules WHERE business_id = ? ORDER BY id",
        (bid,),
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name",
        (bid,),
    ).fetchall()
    return render_template(
        "rules.html", rules=rules, staff=staff, priorities=PRIORITIES,
    )


@app.route("/rules/add", methods=["POST"])
@login_required
def add_rule():
    db = get_db()
    bid = current_business_id()
    name = request.form.get("name", "").strip()
    keyword = request.form.get("keyword", "").strip()
    action = request.form.get("action", "")
    action_value = request.form.get("action_value", "").strip()
    if not name or not keyword or not action_value:
        flash("Give the rule a name, a keyword and a value.")
        return redirect(url_for("rules_list"))
    if action not in RULE_ACTIONS:
        flash("That is not a valid rule action.")
        return redirect(url_for("rules_list"))
    if action == "assign":
        member = db.execute(
            "SELECT id FROM staff WHERE id = ? AND business_id = ?",
            (action_value, bid),
        ).fetchone()
        if member is None:
            flash("That staff member was not found.")
            return redirect(url_for("rules_list"))
    if action == "priority" and action_value not in PRIORITIES:
        flash("That is not a valid priority.")
        return redirect(url_for("rules_list"))
    db.execute(
        "INSERT INTO automation_rules"
        " (business_id, name, keyword, action, action_value, is_active)"
        " VALUES (?, ?, ?, ?, ?, 1)",
        (bid, name, keyword, action, action_value),
    )
    db.commit()
    return redirect(url_for("rules_list"))


@app.route("/rules/<int:rule_id>/delete", methods=["POST"])
@login_required
def delete_rule(rule_id):
    db = get_db()
    db.execute(
        "DELETE FROM automation_rules WHERE id = ? AND business_id = ?",
        (rule_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("rules_list"))


@app.route("/rules/<int:rule_id>/toggle", methods=["POST"])
@login_required
def toggle_rule(rule_id):
    db = get_db()
    bid = current_business_id()
    rule = db.execute(
        "SELECT is_active FROM automation_rules"
        " WHERE id = ? AND business_id = ?",
        (rule_id, bid),
    ).fetchone()
    if rule is None:
        flash("That rule was not found.")
        return redirect(url_for("rules_list"))
    db.execute(
        "UPDATE automation_rules SET is_active = ?"
        " WHERE id = ? AND business_id = ?",
        (0 if rule["is_active"] else 1, rule_id, bid),
    )
    db.commit()
    return redirect(url_for("rules_list"))


def _attachment_path(bid, stored_name):
    return os.path.join(BASE_DIR, "uploads", str(bid), stored_name)


@app.route("/tickets/<int:ticket_id>/attachments", methods=["POST"])
@login_required
def upload_attachment(ticket_id):
    """Save a file onto a ticket. Files are kept under
    uploads/<business_id>/, and the file name is cleaned up and
    given a random prefix so two files can never clash.

    Note: on the free hosting plan the disk is temporary, so an
    uploaded file can vanish when the app restarts or is redeployed.
    """
    db = get_db()
    bid = current_business_id()
    ticket = db.execute(
        "SELECT id FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Choose a file to upload.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    safe_name = secure_filename(upload.filename)
    if not safe_name or "." not in safe_name:
        flash("That file name is not allowed.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    ext = safe_name.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
        flash(
            "That file type is not allowed. Allowed types: %s."
            % ", ".join(sorted(ALLOWED_ATTACHMENT_EXTENSIONS))
        )
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    upload.seek(0, os.SEEK_END)
    size = upload.tell()
    upload.seek(0)
    if size == 0:
        flash("That file is empty.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    if size > MAX_ATTACHMENT_BYTES:
        flash("That file is too big. Files must be 5 MB or smaller.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    stored_name = secrets.token_hex(8) + "_" + safe_name
    folder = os.path.join(BASE_DIR, "uploads", str(bid))
    os.makedirs(folder, exist_ok=True)
    upload.save(_attachment_path(bid, stored_name))
    db.execute(
        "INSERT INTO ticket_attachments"
        " (business_id, ticket_id, user_id, filename, stored_name,"
        " size_bytes, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (bid, ticket_id, session["user_id"], safe_name, stored_name,
         size, datetime.now().isoformat()),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route(
    "/tickets/<int:ticket_id>/attachments/<int:attachment_id>/download"
)
@login_required
def download_attachment(ticket_id, attachment_id):
    """Send a file back. The attachment must belong to a ticket in
    this business — another business's files are never served."""
    db = get_db()
    bid = current_business_id()
    row = db.execute(
        "SELECT * FROM ticket_attachments"
        " WHERE id = ? AND ticket_id = ? AND business_id = ?",
        (attachment_id, ticket_id, bid),
    ).fetchone()
    if row is None:
        flash("That file was not found.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    path = _attachment_path(bid, row["stored_name"])
    if not os.path.isfile(path):
        flash("That file is no longer on the server.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    return send_file(path, as_attachment=True, download_name=row["filename"])


@app.route(
    "/tickets/<int:ticket_id>/attachments/<int:attachment_id>/delete",
    methods=["POST"],
)
@login_required
def delete_attachment(ticket_id, attachment_id):
    db = get_db()
    bid = current_business_id()
    row = db.execute(
        "SELECT * FROM ticket_attachments"
        " WHERE id = ? AND ticket_id = ? AND business_id = ?",
        (attachment_id, ticket_id, bid),
    ).fetchone()
    if row is None:
        flash("That file was not found.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db.execute(
        "DELETE FROM ticket_attachments"
        " WHERE id = ? AND ticket_id = ? AND business_id = ?",
        (attachment_id, ticket_id, bid),
    )
    db.commit()
    try:
        os.remove(_attachment_path(bid, row["stored_name"]))
    except OSError:
        pass
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/merge", methods=["POST"])
@login_required
def merge_ticket(ticket_id):
    """Merge this ticket into another ticket in the same business.

    The source ticket closes and points at the target, and its
    replies, files, tags and time entries move to the target —
    but only for the tables that exist here. Other teams own some
    of those tables, so each one is checked first.
    """
    db = get_db()
    bid = current_business_id()
    target_id = request.form.get("target_id") or None
    source = db.execute(
        "SELECT * FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if source is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    if source["merged_into_id"] is not None:
        flash("That ticket was already merged into another ticket.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    target = None
    if target_id:
        target = db.execute(
            "SELECT * FROM tickets WHERE id = ? AND business_id = ?",
            (target_id, bid),
        ).fetchone()
    if target is None or target["id"] == ticket_id:
        flash("Pick another ticket from your business to merge into.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    if target["merged_into_id"] is not None:
        flash("You cannot merge into a ticket that was itself merged.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    for table in (
        "ticket_replies", "ticket_attachments", "ticket_tags",
        "time_entries",
    ):
        cols = _table_columns(db, table)
        if "ticket_id" not in cols:
            continue
        if "business_id" in cols:
            db.execute(
                "UPDATE %s SET ticket_id = ? WHERE ticket_id = ?"
                " AND business_id = ?" % table,
                (target["id"], ticket_id, bid),
            )
        else:
            db.execute(
                "UPDATE %s SET ticket_id = ? WHERE ticket_id = ?" % table,
                (target["id"], ticket_id),
            )
    db.execute(
        "UPDATE tickets SET status = 'Closed', merged_into_id = ?"
        " WHERE id = ? AND business_id = ?",
        (target["id"], ticket_id, bid),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=target["id"]))


@app.route("/tickets/<int:ticket_id>/links/add", methods=["POST"])
@login_required
def add_ticket_link(ticket_id):
    db = get_db()
    bid = current_business_id()
    other_id = request.form.get("other_id") or None
    relation = request.form.get("relation", "").strip() or "related"
    ticket = db.execute(
        "SELECT id FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    other = None
    if other_id:
        other = db.execute(
            "SELECT id FROM tickets WHERE id = ? AND business_id = ?",
            (other_id, bid),
        ).fetchone()
    if ticket is None or other is None or other["id"] == ticket_id:
        flash("Pick another ticket from your business to link to.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    existing = db.execute(
        "SELECT id FROM ticket_links WHERE business_id = ?"
        " AND ((ticket_a_id = ? AND ticket_b_id = ?)"
        " OR (ticket_a_id = ? AND ticket_b_id = ?))",
        (bid, ticket_id, other["id"], other["id"], ticket_id),
    ).fetchone()
    if existing is None:
        db.execute(
            "INSERT INTO ticket_links"
            " (business_id, ticket_a_id, ticket_b_id, relation)"
            " VALUES (?, ?, ?, ?)",
            (bid, ticket_id, other["id"], relation),
        )
        db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route(
    "/tickets/<int:ticket_id>/links/<int:link_id>/delete", methods=["POST"]
)
@login_required
def delete_ticket_link(ticket_id, link_id):
    db = get_db()
    db.execute(
        "DELETE FROM ticket_links WHERE id = ? AND business_id = ?"
        " AND (ticket_a_id = ? OR ticket_b_id = ?)",
        (link_id, current_business_id(), ticket_id, ticket_id),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


# ---------------------------------------------------------------------------
# Team — more logins for your own business
# ---------------------------------------------------------------------------

@app.route("/team")
@login_required
def team():
    db = get_db()
    rows = db.execute(
        "SELECT * FROM users WHERE business_id = ? ORDER BY name",
        (current_business_id(),),
    ).fetchall()
    return render_template("team.html", members=rows)


@app.route("/team/add", methods=["POST"])
@login_required
def add_team_member():
    name = request.form["name"].strip()
    email = request.form["email"].strip().lower()
    password = request.form["password"]
    if not name or not email or not password or len(password) < 6:
        flash("Give a name, an email and a password of at least 6 characters.")
        return redirect(url_for("team"))
    db = get_db()
    if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
        flash("An account with that email already exists.")
        return redirect(url_for("team"))
    db.execute(
        "INSERT INTO users (business_id, name, email, password_hash, role)"
        " VALUES (?, ?, ?, ?, 'member')",
        (current_business_id(), name, email,
         generate_password_hash(password)),
    )
    db.commit()
    # Tell the owner a new team login was added (never raises,
    # skipped when email is not set up).
    business = db.execute(
        "SELECT name FROM businesses WHERE id = ?",
        (current_business_id(),),
    ).fetchone()
    owner_notify.notify_new_team_member(
        business["name"] if business else "Unknown business",
        name, email,
    )
    return redirect(url_for("team"))


# --- Reports, custom fields, notifications ---

def notify(db, bid, user_id, message, link):
    """Save an in-app notification for a business.

    user_id None means everyone on the team gets their own copy, so
    one person marking it read does not clear it for the rest of
    the team. This is in-app only — the separate owner emails
    (signups and Stripe payments) live in owner_notify.py.
    The caller commits.
    """
    now = datetime.now().isoformat(timespec="seconds")
    if user_id is None:
        users = db.execute(
            "SELECT id FROM users WHERE business_id = ?", (bid,)
        ).fetchall()
        targets = [u["id"] for u in users]
    else:
        targets = [user_id]
    for target in targets:
        db.execute(
            "INSERT INTO notifications (business_id, user_id, message, link,"
            " is_read, created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (bid, target, message, link, now),
        )


# --- Custom ticket fields ---

FIELD_TYPES = ("text", "dropdown", "date")


def _business_custom_fields(db, bid):
    """This business's extra ticket fields, in the order they were added."""
    return db.execute(
        "SELECT * FROM custom_fields WHERE business_id = ?"
        " ORDER BY sort_order, id",
        (bid,),
    ).fetchall()


def _field_options(field):
    """A dropdown field's choices as a list of words."""
    options = field["options"] or ""
    return [o.strip() for o in options.split(",") if o.strip()]


def _custom_field_dicts(db, bid):
    """This business's extra fields as plain dicts, ready for templates."""
    fields = []
    for row in _business_custom_fields(db, bid):
        fields.append({
            "id": row["id"],
            "name": row["name"],
            "field_type": row["field_type"],
            "options": _field_options(row),
            "sort_order": row["sort_order"],
        })
    return fields


def _save_ticket_field_values(db, bid, ticket_id, form):
    """Save the extra field values from a ticket form.

    Only this business's own fields are read, so a value posted
    for another business's field is ignored. A dropdown value that
    is not one of the field's choices is ignored too. An empty
    value clears the saved value. The caller commits.
    """
    for field in _business_custom_fields(db, bid):
        raw = form.get("field_%d" % field["id"], "")
        value = raw.strip() if isinstance(raw, str) else ""
        if field["field_type"] == "dropdown" and value:
            if value not in _field_options(field):
                continue
        if not value:
            db.execute(
                "DELETE FROM ticket_field_values"
                " WHERE ticket_id = ? AND field_id = ? AND business_id = ?",
                (ticket_id, field["id"], bid),
            )
            continue
        existing = db.execute(
            "SELECT id FROM ticket_field_values"
            " WHERE ticket_id = ? AND field_id = ? AND business_id = ?",
            (ticket_id, field["id"], bid),
        ).fetchone()
        if existing:
            db.execute(
                "UPDATE ticket_field_values SET value = ? WHERE id = ?",
                (value, existing["id"]),
            )
        else:
            db.execute(
                "INSERT INTO ticket_field_values"
                " (business_id, ticket_id, field_id, value)"
                " VALUES (?, ?, ?, ?)",
                (bid, ticket_id, field["id"], value),
            )


@app.route("/settings/fields", methods=["GET", "POST"])
@login_required
def custom_fields():
    """Add extra fields to your tickets, or see the ones you have."""
    db = get_db()
    bid = current_business_id()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        field_type = request.form.get("field_type", "text")
        if not name:
            flash("Give the field a name.")
            return redirect(url_for("custom_fields"))
        if field_type not in FIELD_TYPES:
            field_type = "text"
        options = ""
        if field_type == "dropdown":
            options = ", ".join(
                o.strip()
                for o in request.form.get("options", "").split(",")
                if o.strip()
            )
            if not options:
                flash("A dropdown field needs at least one choice.")
                return redirect(url_for("custom_fields"))
        max_order = db.execute(
            "SELECT MAX(sort_order) FROM custom_fields WHERE business_id = ?",
            (bid,),
        ).fetchone()[0]
        db.execute(
            "INSERT INTO custom_fields"
            " (business_id, name, field_type, options, sort_order)"
            " VALUES (?, ?, ?, ?, ?)",
            (bid, name, field_type, options, (max_order or 0) + 1),
        )
        db.commit()
        return redirect(url_for("custom_fields"))
    return render_template(
        "fields.html", custom_fields=_custom_field_dicts(db, bid),
    )


@app.route("/settings/fields/<int:field_id>/delete", methods=["POST"])
@login_required
def delete_custom_field(field_id):
    """Delete one of your business's extra fields and its saved values."""
    db = get_db()
    bid = current_business_id()
    db.execute(
        "DELETE FROM ticket_field_values"
        " WHERE field_id = ? AND business_id = ?",
        (field_id, bid),
    )
    db.execute(
        "DELETE FROM custom_fields WHERE id = ? AND business_id = ?",
        (field_id, bid),
    )
    db.commit()
    return redirect(url_for("custom_fields"))


@app.route("/tickets/<int:ticket_id>/fields", methods=["POST"])
@login_required
def update_ticket_fields(ticket_id):
    """Save the extra field values on a ticket."""
    db = get_db()
    bid = current_business_id()
    ticket = db.execute(
        "SELECT id FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    _save_ticket_field_values(db, bid, ticket_id, request.form)
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


# --- Reports ---

def _parse_date_param(value):
    """A ?from= / ?to= date as an ISO date string, or None when it
    is missing or not a real date."""
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except (ValueError, AttributeError):
        return None


def _format_duration(total_seconds):
    """Seconds as plain words, like '3 hours 20 minutes'."""
    minutes = int(round(total_seconds / 60))
    if minutes < 60:
        return "%d minutes" % minutes
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return "%d hours %d minutes" % (hours, mins)
    days, hours = divmod(hours, 24)
    return "%d days %d hours" % (days, hours)


def _rating_bucket(value):
    """Sort one satisfaction rating into happy, okay or unhappy.

    Ratings can be words (happy / okay / unhappy) or numbers
    (5 down to 1). Anything else is ignored.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if value >= 4:
            return "happy"
        if value == 3:
            return "okay"
        return "unhappy"
    text = str(value).strip().lower()
    if text in ("happy", "satisfied", "good", "great", "positive"):
        return "happy"
    if text in ("okay", "ok", "neutral", "fine", "average"):
        return "okay"
    if text in ("unhappy", "unsatisfied", "bad", "poor", "negative"):
        return "unhappy"
    try:
        return _rating_bucket(float(text))
    except ValueError:
        return None


def _rating_score(value):
    """A rating as a number out of 5, for the average. Words count
    as happy = 5, okay = 3, unhappy = 1."""
    if isinstance(value, (int, float)):
        return float(value)
    bucket = _rating_bucket(value)
    return {"happy": 5.0, "okay": 3.0, "unhappy": 1.0}.get(bucket)


@app.route("/reports")
@login_required
def reports():
    """How this business's tickets are doing: counts by status,
    agent, customer and category, response and resolution times,
    and a satisfaction summary. A ?from= / ?to= date range narrows
    the counts to tickets created in that range.

    Response times and ratings come from other teams' tables
    (tickets.created_at / first_response_at / resolved_at and
    ticket_ratings). They may not exist yet — when they do not,
    the page says so instead of crashing.
    """
    db = get_db()
    bid = current_business_id()
    date_from = _parse_date_param(request.args.get("from", ""))
    date_to = _parse_date_param(request.args.get("to", ""))
    clauses = []
    args = [bid]
    if date_from:
        clauses.append("t.created_date >= ?")
        args.append(date_from)
    if date_to:
        clauses.append("t.created_date <= ?")
        args.append(date_to)
    date_sql = (" AND " + " AND ".join(clauses)) if clauses else ""

    total = db.execute(
        "SELECT COUNT(*) FROM tickets t WHERE t.business_id = ?" + date_sql,
        args,
    ).fetchone()[0]

    by_status_rows = db.execute(
        "SELECT status, COUNT(*) AS n FROM tickets t"
        " WHERE t.business_id = ?" + date_sql + " GROUP BY status",
        args,
    ).fetchall()
    by_status = {row["status"]: row["n"] for row in by_status_rows}
    status_counts = [(s, by_status.get(s, 0)) for s in STATUSES]

    by_agent = db.execute(
        "SELECT COALESCE(s.name, 'Unassigned') AS name, COUNT(*) AS n"
        " FROM tickets t LEFT JOIN staff s ON s.id = t.staff_id"
        " WHERE t.business_id = ?" + date_sql
        + " GROUP BY s.id ORDER BY n DESC, name",
        args,
    ).fetchall()
    by_customer = db.execute(
        "SELECT COALESCE(c.name, 'No customer') AS name, COUNT(*) AS n"
        " FROM tickets t LEFT JOIN customers c ON c.id = t.customer_id"
        " WHERE t.business_id = ?" + date_sql
        + " GROUP BY c.id ORDER BY n DESC, name",
        args,
    ).fetchall()
    by_category = db.execute(
        "SELECT category, COUNT(*) AS n FROM tickets t"
        " WHERE t.business_id = ?" + date_sql
        + " GROUP BY category ORDER BY n DESC, category",
        args,
    ).fetchall()

    # Response and resolution times — only when the other team has
    # added the SLA columns to tickets.
    ticket_cols = _table_columns(db, "tickets")
    sla_tracked = {"created_at", "first_response_at", "resolved_at"} <= ticket_cols
    avg_first_response = None
    avg_resolution = None
    if sla_tracked:
        first_seconds = []
        resolve_seconds = []
        for row in db.execute(
            "SELECT created_at, first_response_at, resolved_at"
            " FROM tickets t WHERE t.business_id = ?" + date_sql,
            args,
        ).fetchall():
            try:
                created = (
                    datetime.fromisoformat(row["created_at"])
                    if row["created_at"] else None
                )
                first = (
                    datetime.fromisoformat(row["first_response_at"])
                    if row["first_response_at"] else None
                )
                resolved = (
                    datetime.fromisoformat(row["resolved_at"])
                    if row["resolved_at"] else None
                )
            except (ValueError, TypeError):
                continue
            if created and first and first >= created:
                first_seconds.append((first - created).total_seconds())
            if created and resolved and resolved >= created:
                resolve_seconds.append((resolved - created).total_seconds())
        if first_seconds:
            avg_first_response = _format_duration(
                sum(first_seconds) / len(first_seconds)
            )
        if resolve_seconds:
            avg_resolution = _format_duration(
                sum(resolve_seconds) / len(resolve_seconds)
            )

    # Satisfaction — only when the other team's ticket_ratings
    # table exists. The real table stores the rating in a `score`
    # column (happy/okay/unhappy); accept `rating` too, for any
    # older table that used that name.
    ratings = None
    if _table_exists(db, "ticket_ratings"):
        rating_cols = _table_columns(db, "ticket_ratings")
        rating_col = None
        if "score" in rating_cols:
            rating_col = "score"
        elif "rating" in rating_cols:
            rating_col = "rating"
        if rating_col and "ticket_id" in rating_cols:
            counts = {"happy": 0, "okay": 0, "unhappy": 0}
            scores = []
            for row in db.execute(
                "SELECT r.%s AS rating_value FROM ticket_ratings r"
                " JOIN tickets t ON t.id = r.ticket_id"
                " WHERE t.business_id = ?" % rating_col + date_sql,
                args,
            ).fetchall():
                bucket = _rating_bucket(row["rating_value"])
                if bucket:
                    counts[bucket] += 1
                score = _rating_score(row["rating_value"])
                if score is not None:
                    scores.append(score)
            ratings = {
                "happy": counts["happy"],
                "okay": counts["okay"],
                "unhappy": counts["unhappy"],
                "average": (
                    sum(scores) / len(scores) if scores else None
                ),
                "total": sum(counts.values()),
            }

    return render_template(
        "reports.html",
        date_from=date_from,
        date_to=date_to,
        total_tickets=total,
        status_counts=status_counts,
        by_agent=by_agent,
        by_customer=by_customer,
        by_category=by_category,
        sla_tracked=sla_tracked,
        avg_first_response=avg_first_response,
        avg_resolution=avg_resolution,
        ratings=ratings,
    )


# --- Notifications ---

@app.route("/notifications")
@login_required
def notifications():
    """Your business's notifications, newest first."""
    db = get_db()
    rows = db.execute(
        "SELECT * FROM notifications"
        " WHERE business_id = ? AND (user_id IS NULL OR user_id = ?)"
        " ORDER BY created_at DESC, id DESC",
        (current_business_id(), session["user_id"]),
    ).fetchall()
    return render_template("notifications.html", notifications=rows)


@app.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    """Mark every notification for this user as read."""
    db = get_db()
    db.execute(
        "UPDATE notifications SET is_read = 1"
        " WHERE business_id = ? AND is_read = 0"
        " AND (user_id IS NULL OR user_id = ?)",
        (current_business_id(), session["user_id"]),
    )
    db.commit()
    return redirect(url_for("notifications"))


@app.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def notification_read(notification_id):
    """Mark one notification as read."""
    db = get_db()
    db.execute(
        "UPDATE notifications SET is_read = 1"
        " WHERE id = ? AND business_id = ?"
        " AND (user_id IS NULL OR user_id = ?)",
        (notification_id, current_business_id(), session["user_id"]),
    )
    db.commit()
    return redirect(url_for("notifications"))


# ---------------------------------------------------------------------------
# Billing — trial and plan. Payment is a Stripe payment link
# (config.STRIPE_PAYMENT_LINK); the plan itself is switched on
# by hand from the owner admin page after payment.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Stripe webhook — Stripe tells this app when a Starter payment
# lands, and the owner gets an email (owner_notify). The plan is
# still switched on by hand; the webhook only sends the notice.
#
# The signing secret comes from the STRIPE_WEBHOOK_SECRET host
# setting and is never in this file. When it is not set, the
# route answers 200 and does nothing, so nothing can crash
# before the webhook is fully set up. Signatures are checked
# with plain HMAC-SHA256, the way Stripe signs (t=...,v1=...)
# over "<timestamp>.<raw body>".
# ---------------------------------------------------------------------------

STRIPE_WEBHOOK_TOLERANCE_SECONDS = 300


def _verify_stripe_signature(payload, sig_header, secret):
    """True when a Stripe-Signature header really signs payload."""
    if not sig_header or not secret:
        return False
    timestamp = None
    signatures = []
    for part in sig_header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not signatures:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > STRIPE_WEBHOOK_TOLERANCE_SECONDS:
        return False
    signed = ("%s." % timestamp).encode("utf-8") + payload
    expected = hmac.new(
        secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def _money_text(amount_cents, currency):
    """Stripe counts in cents: 1900 + 'usd' -> '$19.00 USD'."""
    if amount_cents is None:
        return "amount not given by Stripe"
    return "$%.2f %s" % (amount_cents / 100.0, (currency or "usd").upper())


@app.route("/stripe/webhook", methods=["POST"])
def stripe_webhook():
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
    if not secret:
        # Not set up yet: accept and ignore, so a stray call can
        # never crash anything. No email can be trusted without
        # the signature check anyway.
        print("stripe webhook: ignored (STRIPE_WEBHOOK_SECRET not set)")
        return jsonify({"received": True, "configured": False}), 200
    payload = request.get_data()
    if not _verify_stripe_signature(
        payload, request.headers.get("Stripe-Signature", ""), secret
    ):
        return jsonify({"error": "signature check failed"}), 400
    try:
        event = json.loads(payload.decode("utf-8"))
    except Exception:  # noqa: BLE001 - a bad body is a client error
        return jsonify({"error": "bad json"}), 400
    event_type = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    try:
        if event_type == "checkout.session.completed":
            # A payment-link checkout finished: this is the first
            # Starter payment. The buyer email lives on the
            # session's customer details.
            details = obj.get("customer_details") or {}
            buyer = details.get("email") or obj.get("customer_email")
            owner_notify.notify_payment(
                buyer,
                _money_text(obj.get("amount_total"), obj.get("currency")),
                "new subscription",
                "Stripe checkout session: %s" % obj.get("id", ""),
            )
        elif event_type == "invoice.paid":
            # The first invoice of a new subscription also fires
            # this event; the checkout notice above already covers
            # that payment, so only email for later months
            # (renewals), which have no checkout session.
            if obj.get("billing_reason") == "subscription_cycle":
                owner_notify.notify_payment(
                    obj.get("customer_email"),
                    _money_text(
                        obj.get("amount_paid"), obj.get("currency")
                    ),
                    "renewal",
                    "Stripe invoice: %s" % obj.get("id", ""),
                )
        # Any other event type is accepted and ignored.
    except Exception as exc:  # noqa: BLE001 - a mail hiccup must not
        # make Stripe think the webhook itself failed.
        print("stripe webhook: notice failed: %s" % (exc,))
    return jsonify({"received": True}), 200


@app.route("/billing")
@login_required
def billing():
    db = get_db()
    business = _business_dict(db.execute(
        "SELECT * FROM businesses WHERE id = ?", (current_business_id(),)
    ).fetchone())
    return render_template(
        "billing.html",
        business=business,
        plan_name=config.PLAN_NAME,
        plan_price=config.PLAN_PRICE_DOLLARS,
        trial_days=config.TRIAL_DAYS,
        payment_link=config.STRIPE_PAYMENT_LINK,
    )


# ---------------------------------------------------------------------------
# Reports — Excel export
# ---------------------------------------------------------------------------

@app.route("/reports/export")
@login_required
def export_excel():
    """Download this business's tickets as an Excel workbook."""
    from openpyxl import Workbook

    db = get_db()
    bid = current_business_id()
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Tickets"
    sheet.append(["ID", "Title", "Description", "Customer", "Assigned To",
                  "Category", "Priority", "Status", "Created"])
    for row in db.execute(
        """
        SELECT t.id, t.title, t.description, c.name AS customer_name,
               s.name AS staff_name, t.category, t.priority, t.status,
               t.created_date
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.business_id = ?
        ORDER BY t.created_date DESC, t.id DESC
        """,
        (bid,),
    ):
        sheet.append(
            [row["id"], row["title"], row["description"], row["customer_name"],
             row["staff_name"], row["category"], row["priority"],
             row["status"], row["created_date"]]
        )
    path = os.path.join(BASE_DIR, "tickettidy-report.xlsx")
    wb.save(path)
    return send_file(
        path, as_attachment=True, download_name="tickettidy-report.xlsx"
    )


# --- SLA, tags, time tracking ---

def _parse_datetime(value):
    """An ISO datetime string as a datetime, or None if it is not one."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _ticket_created_at(ticket):
    """When a ticket was made, as a datetime.

    New tickets store the full date and time. Old ones only have a
    date, so they count as made at midnight on that date.
    """
    created = _parse_datetime(ticket["created_at"]) if _has_key(ticket, "created_at") else None
    if created is not None:
        return created
    created_date = ticket["created_date"] if _has_key(ticket, "created_date") else None
    if created_date:
        return _parse_datetime(created_date + "T00:00:00")
    return None


def _has_key(row, name):
    """True when a database row (or plain dict) has this column."""
    try:
        row[name]
    except (KeyError, IndexError, TypeError):
        return False
    return True


def _format_wait(delta):
    """A time left as plain words: '2d 3h', '5h 10m' or '45m'."""
    seconds = int(delta.total_seconds())
    if seconds <= 0:
        return "0m"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return "%dd %dh" % (days, hours)
    if hours:
        return "%dh %dm" % (hours, minutes)
    return "%dm" % minutes


def sla_due_times(ticket):
    """(first reply due, fix due) as datetimes, from when the ticket
    was made. Plain clock math from config.py — no AI here."""
    created = _ticket_created_at(ticket)
    if created is None:
        return None, None
    priority = ticket["priority"]
    response_hours = config.SLA_FIRST_RESPONSE_HOURS.get(priority, 8)
    resolve_hours = config.SLA_RESOLVE_HOURS.get(priority, 48)
    return (
        created + timedelta(hours=response_hours),
        created + timedelta(hours=resolve_hours),
    )


def sla_info(ticket, now=None):
    """Reply and fix timers for one ticket.

    Returns the two due times, whether each one is missed, and a
    short label for the list: 'Due in 3h', 'Overdue', or '' when the
    ticket is already fixed. A fixed ticket is never overdue.
    """
    now = now or datetime.now()
    response_due, resolve_due = sla_due_times(ticket)
    info = {
        "first_response_due": response_due,
        "resolve_due": resolve_due,
        "response_overdue": False,
        "resolve_overdue": False,
        "overdue": False,
        "due_text": "",
    }
    if response_due is None:
        return info
    done = ticket["status"] in ("Resolved", "Closed")
    first_response_at = None
    if _has_key(ticket, "first_response_at"):
        first_response_at = _parse_datetime(ticket["first_response_at"])
    if not done:
        if first_response_at is None and now > response_due:
            info["response_overdue"] = True
        if now > resolve_due:
            info["resolve_overdue"] = True
    info["overdue"] = info["response_overdue"] or info["resolve_overdue"]
    if done:
        info["due_text"] = ""
    elif info["overdue"]:
        info["due_text"] = "Overdue"
    else:
        next_due = resolve_due if first_response_at else response_due
        info["due_text"] = "Due in " + _format_wait(next_due - now)
    return info


def record_first_response(db, bid, ticket_id):
    """Mark the first reply time on a ticket, if it has none yet.

    Only runs when the ticket_replies table exists — replies belong
    to another team, so this checks first and does nothing when
    their table is not there yet. The replies team calls this when
    a staff reply is saved. Returns True when the time was set.
    """
    table = db.execute(
        "SELECT name FROM sqlite_master"
        " WHERE type = 'table' AND name = 'ticket_replies'"
    ).fetchone()
    if table is None:
        return False
    ticket = db.execute(
        "SELECT first_response_at FROM tickets"
        " WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None or ticket["first_response_at"]:
        return False
    db.execute(
        "UPDATE tickets SET first_response_at = ?"
        " WHERE id = ? AND business_id = ?",
        (datetime.now().isoformat(), ticket_id, bid),
    )
    db.commit()
    return True


def format_minutes(minutes):
    """Minutes as plain words: 90 becomes '1h 30m'."""
    minutes = int(minutes or 0)
    hours, mins = divmod(minutes, 60)
    return "%dh %dm" % (hours, mins)


@app.route("/tickets/<int:ticket_id>/tags/add", methods=["POST"])
@login_required
def add_tag(ticket_id):
    tag = request.form.get("tag", "").strip()
    db = get_db()
    bid = current_business_id()
    if _staff_ticket(db, ticket_id, bid) is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    if not tag:
        flash("Type a tag first.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    existing = db.execute(
        "SELECT id FROM ticket_tags"
        " WHERE business_id = ? AND ticket_id = ? AND tag = ?",
        (bid, ticket_id, tag),
    ).fetchone()
    if existing is None:
        db.execute(
            "INSERT INTO ticket_tags (business_id, ticket_id, tag)"
            " VALUES (?, ?, ?)",
            (bid, ticket_id, tag),
        )
        db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/tags/remove", methods=["POST"])
@login_required
def remove_tag(ticket_id):
    tag = request.form.get("tag", "").strip()
    db = get_db()
    bid = current_business_id()
    if _staff_ticket(db, ticket_id, bid) is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    db.execute(
        "DELETE FROM ticket_tags"
        " WHERE business_id = ? AND ticket_id = ? AND tag = ?",
        (bid, ticket_id, tag),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/time/add", methods=["POST"])
@login_required
def add_time_entry(ticket_id):
    """Log time spent on a ticket. Only logged-in team members can
    add time — there is no customer login in this product, so every
    login here is a staff login."""
    db = get_db()
    bid = current_business_id()
    if _staff_ticket(db, ticket_id, bid) is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    try:
        minutes = int(request.form.get("minutes", ""))
    except (TypeError, ValueError):
        minutes = 0
    note = request.form.get("note", "").strip()
    if minutes <= 0:
        flash("Enter how many minutes you spent, more than 0.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db.execute(
        "INSERT INTO time_entries"
        " (business_id, ticket_id, user_id, minutes, note, entry_date)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (bid, ticket_id, session["user_id"], minutes,
         note or None, date.today().isoformat()),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


# No database work happens at import time. The tables are created
# on first use inside the worker (see get_db above). Creating the
# Turso client at import would build its Rust tokio runtime in the
# gunicorn master process, before it forks its workers — and the
# forked runtime deadlocks, so no worker ever answers a request.
# (That was the Dec 9 crash loop on Verified Textbooks: workers
# booted, then hung until the 120s timeout killed them.)


if __name__ == "__main__":
    with app.app_context():
        init_db()
        ensure_owner_access()
    app.run(debug=True)
