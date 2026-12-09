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
- Reply and fix timers (SLA): plain clock math by priority,
  with an Overdue list on the dashboard. Tags on tickets, and
  time logged on tickets, shown as hours and minutes.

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
    ticket_cols = _table_columns(db, "tickets")
    for col, ddl in (
        ("created_at", "TEXT"),
        ("first_response_at", "TEXT"),
        ("resolved_at", "TEXT"),
    ):
        if col not in ticket_cols:
            db.execute("ALTER TABLE tickets ADD COLUMN %s %s" % (col, ddl))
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
    template, plus whether demo logins are turned on."""
    user = None
    business = None
    if "user_id" in session:
        user = get_db().execute(
            "SELECT * FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if user is not None and user["business_id"]:
            business = get_db().execute(
                "SELECT * FROM businesses WHERE id = ?",
                (user["business_id"],),
            ).fetchone()
    return {
        "current_user": user,
        "current_business": business,
        "demo_logins_enabled": demo_logins_enabled(),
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
        db.commit()
        return redirect(url_for("ticket_detail", ticket_id=cur.lastrowid))
    customers = db.execute(
        "SELECT * FROM customers WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE business_id = ? ORDER BY name", (bid,)
    ).fetchall()
    return render_template(
        "new_ticket.html", customers=customers, staff=staff,
        categories=CATEGORIES, priorities=PRIORITIES,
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
    return render_template(
        "ticket_detail.html", ticket=ticket, staff=staff, statuses=STATUSES,
        sla=sla_info(ticket), tags=tags, time_entries=time_entries,
        total_minutes=total_minutes,
        total_time_text=format_minutes(total_minutes),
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
        "SELECT resolved_at FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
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
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/assign", methods=["POST"])
@login_required
def assign_ticket(ticket_id):
    staff_id = request.form.get("staff_id") or None
    db = get_db()
    bid = current_business_id()
    # Only assign to staff in this business — check the staff member
    # exists and belongs to this business first.
    if staff_id:
        member = db.execute(
            "SELECT id FROM staff WHERE id = ? AND business_id = ?",
            (staff_id, bid),
        ).fetchone()
        if member is None:
            flash("That staff member was not found.")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db.execute(
        "UPDATE tickets SET staff_id = ? WHERE id = ? AND business_id = ?",
        (staff_id, ticket_id, bid),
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


def _own_ticket(db, bid, ticket_id):
    """The ticket, or None when it is not in this business."""
    return db.execute(
        "SELECT id FROM tickets WHERE id = ? AND business_id = ?",
        (ticket_id, bid),
    ).fetchone()


@app.route("/tickets/<int:ticket_id>/tags/add", methods=["POST"])
@login_required
def add_tag(ticket_id):
    tag = request.form.get("tag", "").strip()
    db = get_db()
    bid = current_business_id()
    if _own_ticket(db, bid, ticket_id) is None:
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
    if _own_ticket(db, bid, ticket_id) is None:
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
    if _own_ticket(db, bid, ticket_id) is None:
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
