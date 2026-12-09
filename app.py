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
- Billing: every new business gets a 30-day free trial, then the
  Starter plan (see config.py). Billing is config only for now —
  no Stripe product or key is created here.
- Reports: download your business's tickets as an Excel file.
- Reports page: tickets by status, agent, customer and category,
  response and resolution times, and a satisfaction summary, with
  a date range filter. Custom ticket fields (text, dropdown, date)
  your business defines itself. In-app notifications (no email)
  when a ticket is created, its status changes, or it is assigned.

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

import os
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask, flash, g, jsonify, redirect, render_template,
    request, send_file, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

import config
import db as dbmod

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
                ensure_owner_access()
            except Exception as exc:  # noqa: BLE001 - keep serving
                _db_ready = False
                print("warning: could not set up the database: %s" % (exc,))
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _table_columns(db, table):
    rows = db.execute("PRAGMA table_info(%s)" % table).fetchall()
    return {row["name"] for row in rows}


def _table_exists(db, table):
    """True when a table exists. Used for tables other teams own,
    which may not be there yet — never assume they are."""
    row = db.execute(
        "SELECT COUNT(*) FROM sqlite_master"
        " WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row[0] > 0


def migrate_old_db(db):
    """Bring a database made by the single-business version up to date.

    Old databases have no businesses table and no business_id on
    users, staff, customers or tickets. Each old user gets their own
    business named after them, and their rows are pointed at it, so
    nothing they made is lost and nothing leaks to anyone else.
    """
    users_cols = _table_columns(db, "users")
    if "business_id" not in users_cols:
        db.execute("ALTER TABLE users ADD COLUMN business_id INTEGER")
    if "role" not in users_cols:
        db.execute(
            "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'member'"
        )
    for table in ("staff", "customers", "tickets"):
        if "business_id" not in _table_columns(db, table):
            db.execute(
                "ALTER TABLE %s ADD COLUMN business_id INTEGER" % table
            )
    biz_cols = _table_columns(db, "businesses")
    for col, ddl in (
        ("plan", "TEXT NOT NULL DEFAULT 'trial'"),
        ("trial_ends", "TEXT"),
        ("subscription_status", "TEXT NOT NULL DEFAULT 'trial'"),
        ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in biz_cols:
            db.execute("ALTER TABLE businesses ADD COLUMN %s %s" % (col, ddl))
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
            FOREIGN KEY (business_id) REFERENCES businesses (id),
            FOREIGN KEY (user_id) REFERENCES users (id),
            FOREIGN KEY (customer_id) REFERENCES customers (id),
            FOREIGN KEY (staff_id) REFERENCES staff (id)
        );
        """
    )
    migrate_old_db(db)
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
        " customer_id, staff_id, category, priority, status, created_date)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(business_id, user_id) + t for t in tickets],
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
    businesses = db.execute(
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
    return render_template("admin.html", businesses=businesses)


@app.route("/admin/business/<int:business_id>")
@admin_required
def admin_business(business_id):
    """One business, as the owner sees it: its users and its tickets."""
    db = get_db()
    business = db.execute(
        "SELECT * FROM businesses WHERE id = ?", (business_id,)
    ).fetchone()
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


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    bid = current_business_id()
    business = db.execute(
        "SELECT * FROM businesses WHERE id = ?", (bid,)
    ).fetchone()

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

def ticket_list_query(bid, search="", status="", priority="", category=""):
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
    sql, args = ticket_list_query(bid, search, status, priority, category)
    rows = db.execute(sql, args).fetchall()
    customers = db.execute(
        "SELECT * FROM customers WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    return render_template(
        "tickets.html", tickets=rows, search=search, status=status,
        priority=priority, category=category,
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
            " customer_id, staff_id, category, priority, status, created_date)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?)",
            (bid, uid, title, description, customer_id, staff_id,
             category, priority, date.today().isoformat()),
        )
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
        "SELECT id, title FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    db.execute(
        "UPDATE tickets SET status = ? WHERE id = ? AND business_id = ?",
        (new_status, ticket_id, bid),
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
    db.execute(
        "DELETE FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, current_business_id()),
    )
    db.commit()
    return redirect(url_for("tickets"))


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
    db = get_db()
    db.execute(
        "INSERT INTO customers (business_id, user_id, name, email, phone)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            current_business_id(),
            session["user_id"],
            request.form["name"].strip(),
            request.form.get("email", "").strip(),
            request.form.get("phone", "").strip(),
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
    return redirect(url_for("team"))


# --- Reports, custom fields, notifications ---

def notify(db, bid, user_id, message, link):
    """Save an in-app notification for a business.

    user_id None means everyone on the team sees it. No email is
    sent — this product has no email set up. The caller commits.
    """
    db.execute(
        "INSERT INTO notifications (business_id, user_id, message, link,"
        " is_read, created_at) VALUES (?, ?, ?, ?, 0, ?)",
        (bid, user_id, message, link,
         datetime.now().isoformat(timespec="seconds")),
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
    # table exists and has a rating column.
    ratings = None
    if _table_exists(db, "ticket_ratings"):
        rating_cols = _table_columns(db, "ticket_ratings")
        if "rating" in rating_cols and "ticket_id" in rating_cols:
            counts = {"happy": 0, "okay": 0, "unhappy": 0}
            scores = []
            for row in db.execute(
                "SELECT r.rating FROM ticket_ratings r"
                " JOIN tickets t ON t.id = r.ticket_id"
                " WHERE t.business_id = ?" + date_sql,
                args,
            ).fetchall():
                bucket = _rating_bucket(row["rating"])
                if bucket:
                    counts[bucket] += 1
                score = _rating_score(row["rating"])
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
# Billing — trial and plan (config only, no live payments yet)
# ---------------------------------------------------------------------------

@app.route("/billing")
@login_required
def billing():
    db = get_db()
    business = db.execute(
        "SELECT * FROM businesses WHERE id = ?", (current_business_id(),)
    ).fetchone()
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
