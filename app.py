"""
Help Desk Ticket System
========================
A Flask website for a small help desk, with accounts.

What it does:
- Register / log in / log out. Passwords are hashed with Werkzeug,
  never stored as plain text.
- Each account only sees its OWN tickets, customers and staff.
  If you are not logged in, you cannot see any business pages —
  you are sent to the login page.
- Tickets: create a ticket (title, description, customer, category,
  priority, status), assign it to a staff member, change its status,
  search and filter by status, priority or category, view one ticket.
- Dashboard: total tickets, open, in progress, resolved/closed,
  tickets by status chart and by category chart (Chart.js),
  recent tickets, and an alert for urgent open tickets.
- Customers: add and list customers. Staff: add and list staff.
- Reports: download this account's tickets as an Excel file.

How it works:
- Plain Python + Flask + SQLite (no extra database to install).
- The database file helpdesk.db is created automatically on the
  first run, with a demo account and sample data, so you can
  log in straight away and see the dashboard working.
- Run it with:  python3 app.py
  Then open:    http://127.0.0.1:5000
  Demo login:   demo@helpdesk.com / demo1234
"""

import os
import sqlite3
from datetime import date
from functools import wraps

from flask import (
    Flask, flash, g, jsonify, redirect, render_template,
    request, send_file, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
# A real site on the internet needs a long random secret key kept private.
# This is a local learning project, so a fixed development key is fine.
app.secret_key = "helpdesk-ticket-dev-key-change-this-before-going-live"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "helpdesk.db")

CATEGORIES = ["Hardware", "Software", "Network", "Account", "Other"]
PRIORITIES = ["Low", "Medium", "High", "Urgent"]
STATUSES = ["Open", "In Progress", "Waiting", "Resolved", "Closed"]


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db():
    """Open a database connection for this request, or reuse the open one."""
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """Create the tables and add the demo account + sample data if empty."""
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            email TEXT,
            role TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            email TEXT,
            phone TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            customer_id INTEGER,
            staff_id INTEGER,
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            status TEXT NOT NULL,
            created_date TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id),
            FOREIGN KEY (customer_id) REFERENCES customers (id),
            FOREIGN KEY (staff_id) REFERENCES staff (id)
        );
        """
    )
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed_data(db)
    db.commit()
    db.close()


def seed_data(db):
    """Demo account + realistic sample data, so the dashboard works at once.

    Demo login: demo@helpdesk.com / demo1234
    The password is stored as a hash, never as plain text.
    """
    demo_hash = generate_password_hash("demo1234")
    cur = db.execute(
        "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
        ("Demo Help Desk", "demo@helpdesk.com", demo_hash),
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
        "INSERT INTO staff (user_id, name, email, role) VALUES (?, ?, ?, ?)",
        [(user_id,) + s for s in staff],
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
        "INSERT INTO customers (user_id, name, email, phone) VALUES (?, ?, ?, ?)",
        [(user_id,) + c for c in customers],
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
        ("Old laptop needs a new battery", "Battery only lasts 20 minutes and the laptop shuts down.", 2, 1, "Software", "High", "Closed", "2026-11-27"),
    ]
    # Fix the last ticket's category to keep the category mix honest:
    # it is a hardware battery problem, so correct it below before insert.
    tickets[-1] = ("Old laptop needs a new battery", "Battery only lasts 20 minutes and the laptop shuts down.", 2, 1, "Hardware", "High", "Closed", "2026-11-27")
    db.executemany(
        "INSERT INTO tickets (user_id, title, description, customer_id, staff_id,"
        " category, priority, status, created_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(user_id,) + t for t in tickets],
    )


# ---------------------------------------------------------------------------
# Login / accounts
# ---------------------------------------------------------------------------

def login_required(view):
    """Send anyone who is not logged in to the login page."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


@app.context_processor
def inject_user():
    """Make the logged-in user's name available in every template."""
    user = None
    if "user_id" in session:
        user = get_db().execute(
            "SELECT * FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
    return {"current_user": user}


@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        if not name or not email or not password:
            flash("Please fill in your name, email and password.")
            return redirect(url_for("register"))
        if len(password) < 6:
            flash("Your password needs to be at least 6 characters.")
            return redirect(url_for("register"))
        db = get_db()
        existing = db.execute(
            "SELECT id FROM users WHERE email = ?", (email,)
        ).fetchone()
        if existing:
            flash("An account with that email already exists. Try logging in.")
            return redirect(url_for("login"))
        cur = db.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            (name, email, generate_password_hash(password)),
        )
        db.commit()
        session["user_id"] = cur.lastrowid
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
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    uid = session["user_id"]

    def count(where, args=()):
        return db.execute(
            f"SELECT COUNT(*) FROM tickets WHERE user_id = ? {where}",
            (uid,) + tuple(args),
        ).fetchone()[0]

    total = count("")
    open_count = count("AND status = ?", ("Open",))
    in_progress = count("AND status = ?", ("In Progress",))
    waiting = count("AND status = ?", ("Waiting",))
    resolved = count("AND status IN ('Resolved', 'Closed')")
    urgent_open = db.execute(
        "SELECT * FROM tickets WHERE user_id = ? AND priority = 'Urgent'"
        " AND status = 'Open' ORDER BY created_date",
        (uid,),
    ).fetchall()
    total_customers = db.execute(
        "SELECT COUNT(*) FROM customers WHERE user_id = ?", (uid,)
    ).fetchone()[0]
    recent = db.execute(
        """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.user_id = ?
        ORDER BY t.created_date DESC, t.id DESC LIMIT 5
        """,
        (uid,),
    ).fetchall()
    return render_template(
        "dashboard.html",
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
    uid = session["user_id"]
    by_status = db.execute(
        "SELECT status, COUNT(*) AS n FROM tickets WHERE user_id = ?"
        " GROUP BY status",
        (uid,),
    ).fetchall()
    by_category = db.execute(
        "SELECT category, COUNT(*) AS n FROM tickets WHERE user_id = ?"
        " GROUP BY category ORDER BY n DESC",
        (uid,),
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

def ticket_list_query(uid, search="", status="", priority="", category=""):
    """Build the filtered ticket list query. Returns (sql, args)."""
    sql = """
        SELECT t.*, c.name AS customer_name, s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.user_id = ?
    """
    args = [uid]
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
    uid = session["user_id"]
    search = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    priority = request.args.get("priority", "")
    category = request.args.get("category", "")
    sql, args = ticket_list_query(uid, search, status, priority, category)
    rows = db.execute(sql, args).fetchall()
    customers = db.execute(
        "SELECT * FROM customers WHERE user_id = ? ORDER BY name", (uid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE user_id = ? ORDER BY name", (uid,)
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
            "INSERT INTO tickets (user_id, title, description, customer_id,"
            " staff_id, category, priority, status, created_date)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'Open', ?)",
            (uid, title, description, customer_id, staff_id,
             category, priority, date.today().isoformat()),
        )
        db.commit()
        return redirect(url_for("ticket_detail", ticket_id=cur.lastrowid))
    customers = db.execute(
        "SELECT * FROM customers WHERE user_id = ? ORDER BY name", (uid,)
    ).fetchall()
    staff = db.execute(
        "SELECT * FROM staff WHERE user_id = ? ORDER BY name", (uid,)
    ).fetchall()
    return render_template(
        "new_ticket.html", customers=customers, staff=staff,
        categories=CATEGORIES, priorities=PRIORITIES,
    )


@app.route("/tickets/<int:ticket_id>")
@login_required
def ticket_detail(ticket_id):
    db = get_db()
    ticket = db.execute(
        """
        SELECT t.*, c.name AS customer_name, c.email AS customer_email,
               s.name AS staff_name
        FROM tickets t
        LEFT JOIN customers c ON c.id = t.customer_id
        LEFT JOIN staff s ON s.id = t.staff_id
        WHERE t.id = ? AND t.user_id = ?
        """,
        (ticket_id, session["user_id"]),
    ).fetchone()
    if ticket is None:
        flash("That ticket was not found.")
        return redirect(url_for("tickets"))
    staff = db.execute(
        "SELECT * FROM staff WHERE user_id = ? ORDER BY name",
        (session["user_id"],),
    ).fetchall()
    return render_template(
        "ticket_detail.html", ticket=ticket, staff=staff, statuses=STATUSES,
    )


@app.route("/tickets/<int:ticket_id>/status", methods=["POST"])
@login_required
def change_status(ticket_id):
    new_status = request.form["status"]
    if new_status not in STATUSES:
        flash("That is not a valid status.")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db = get_db()
    db.execute(
        "UPDATE tickets SET status = ? WHERE id = ? AND user_id = ?",
        (new_status, ticket_id, session["user_id"]),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/assign", methods=["POST"])
@login_required
def assign_ticket(ticket_id):
    staff_id = request.form.get("staff_id") or None
    db = get_db()
    # Only assign to staff on this account — check the staff member exists
    # and belongs to the logged-in user first.
    if staff_id:
        member = db.execute(
            "SELECT id FROM staff WHERE id = ? AND user_id = ?",
            (staff_id, session["user_id"]),
        ).fetchone()
        if member is None:
            flash("That staff member was not found.")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))
    db.execute(
        "UPDATE tickets SET staff_id = ? WHERE id = ? AND user_id = ?",
        (staff_id, ticket_id, session["user_id"]),
    )
    db.commit()
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/tickets/<int:ticket_id>/delete", methods=["POST"])
@login_required
def delete_ticket(ticket_id):
    db = get_db()
    db.execute(
        "DELETE FROM tickets WHERE id = ? AND user_id = ?",
        (ticket_id, session["user_id"]),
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
        "SELECT * FROM customers WHERE user_id = ? ORDER BY name",
        (session["user_id"],),
    ).fetchall()
    return render_template("customers.html", customers=rows)


@app.route("/customers/add", methods=["POST"])
@login_required
def add_customer():
    db = get_db()
    db.execute(
        "INSERT INTO customers (user_id, name, email, phone) VALUES (?, ?, ?, ?)",
        (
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
        "SELECT * FROM staff WHERE user_id = ? ORDER BY name",
        (session["user_id"],),
    ).fetchall()
    return render_template("staff.html", staff=rows)


@app.route("/staff/add", methods=["POST"])
@login_required
def add_staff():
    db = get_db()
    db.execute(
        "INSERT INTO staff (user_id, name, email, role) VALUES (?, ?, ?, ?)",
        (
            session["user_id"],
            request.form["name"].strip(),
            request.form.get("email", "").strip(),
            request.form.get("role", "").strip(),
        ),
    )
    db.commit()
    return redirect(url_for("staff_list"))


# ---------------------------------------------------------------------------
# Reports — Excel export
# ---------------------------------------------------------------------------

@app.route("/reports/export")
@login_required
def export_excel():
    """Download this account's tickets as an Excel workbook."""
    from openpyxl import Workbook

    db = get_db()
    uid = session["user_id"]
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
        WHERE t.user_id = ?
        ORDER BY t.created_date DESC, t.id DESC
        """,
        (uid,),
    ):
        sheet.append(
            [row["id"], row["title"], row["description"], row["customer_name"],
             row["staff_name"], row["category"], row["priority"],
             row["status"], row["created_date"]]
        )
    path = os.path.join(BASE_DIR, "helpdesk-report.xlsx")
    wb.save(path)
    return send_file(
        path, as_attachment=True, download_name="helpdesk-report.xlsx"
    )


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
