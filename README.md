# Help Desk Ticket System

A real help desk product for small businesses, built by Melanie Kennon.

Each business signs up for its own workspace — business name plus
an account — and only sees **its own** tickets, customers, staff
and dashboard. Other businesses cannot see them. A business can
add more logins for its own team, and download its own tickets as
an Excel file.

This started as the web version of my CSC-221 Help Desk Tracking
System. The class project was a Python program that ran in the
terminal. This one is a real website a small business can use in a
browser: sign up, see the dashboard, open tickets, assign them to
staff, and change their status until they are done.

## What it does

- **Sign up a business** — business name, your name, email and
  password. The business starts on a 30-day free trial, then the
  Starter plan (see Billing below). Passwords are hashed with
  Werkzeug (`generate_password_hash` / `check_password_hash`).
  Passwords are never stored as plain text.
- **Private by business** — every ticket, customer, staff member
  and team login belongs to one business. If you are not logged in,
  you cannot see the dashboard, tickets, customers or staff pages —
  you are sent to the login page. A business can never open, change
  or export another business's tickets.
- **Dashboard** — total tickets, open tickets, in progress, waiting,
  resolved / closed, and customer count; an alert for urgent open
  tickets; Tickets by Status bar chart and Tickets by Category
  doughnut chart (Chart.js); and the 5 most recent tickets.
- **Tickets** — create a ticket with title, description, customer,
  category (Hardware / Software / Network / Account / Other),
  priority (Low / Medium / High / Urgent) and status. Search by
  words in the title or description, and filter by status, priority
  or category. Open one ticket to see all its details.
- **Ticket detail** — change the status (Open / In Progress /
  Waiting / Resolved / Closed), assign it to a staff member, or
  delete it.
- **Customers** — add and list customers.
- **Staff** — add and list staff members, so tickets can be assigned
  to a real person.
- **Team** — add more logins for your own business, so extra staff
  can work the same tickets.
- **Billing** — shows the plan, the trial end date, and the monthly
  price. Payment setup is still in progress, so businesses pay
  nothing while their trial runs.
- **Reports** — Export to Excel button downloads a spreadsheet with
  all of this business's tickets.
- **Owner admin** — Melanie only. The owner can see every business,
  its users and its tickets, from `/admin`. Business accounts are
  ordinary workspace accounts and cannot open any owner page.

## Owner access — Melanie only

The owner account is the only system admin. Its password comes
from the `ADMIN_PASSWORD` setting on the host, never from this
repo. The key that signs login sessions comes from `SECRET_KEY`
the same way. On Render, set both in the service settings under
Environment. Until they are set, no owner password works on the
live site — the owner account gets a random password nobody knows.

Demo logins exist only for local testing. Set
`ALLOW_DEMO_LOGINS=1` before you start the app on your own
computer and the login page shows a demo account to try, with
14 sample tickets. Without that setting there is no demo account
and no demo data, on purpose.

## Billing

Billing is config only for now — no Stripe product, price or key
is created here. The settings live in `config.py`:

- Plan: **Starter — $19 a month** (suggested price, to confirm)
- Free trial: **30 days** for every new business
- `STRIPE_PAYMENT_LINK` is empty until Melanie confirms the price
  and creates the payment link in Stripe

## Database — Turso in production, SQLite locally

Local work uses a plain SQLite file (`helpdesk.db`), exactly like
before. When `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are both
set (on Render), the app talks to the Turso database instead, with
Turso's official `libsql` Python client. Either way the app code
sees the same thing, so no query has to change. The database is
set up lazily on first use inside the worker, never at import time.

If either variable is missing, the app falls back to the local
SQLite file, so local development keeps working with nothing set.
Never put the Turso token in the repo, in a file, or in a chat
message — set it in the Render dashboard.

A database made by the old single-business version is migrated
automatically: each old user gets their own business named after
them, and their tickets, customers and staff are pointed at it,
so nothing they made is lost.

## How to run it in PyCharm

1. In PyCharm, open the `help-desk-ticket-system` folder as a project.
2. In the PyCharm Terminal:
   ```
   python3 -m pip install -r requirements.txt
   ```
   (If PyCharm shows `<No interpreter>` on the Run button, use the
   Terminal instead — it already works.)
3. In the Terminal:
   ```
   python3 app.py
   ```
   To try the demo account as well:
   ```
   ALLOW_DEMO_LOGINS=1 python3 app.py
   ```
4. Open your browser and go to: **http://127.0.0.1:5000**
5. Create your own business account, or log in with the demo
   account shown on the login page (demo logins on only).
6. To stop it, press **Ctrl+C** in the Terminal.

The database file `helpdesk.db` is created automatically on the first run.
To start over with a fresh demo account, stop the app, delete `helpdesk.db`,
and run it again.

## Deploying it for real (for later)

1. Create a Turso database for this app, and copy its database URL.
2. In Render, create a web service from this repo (see
   `render.yaml`). Add in the service settings under Environment:
   `TURSO_DATABASE_URL` (the URL from step 1),
   `TURSO_AUTH_TOKEN` (a token from Turso, never expiring),
   `ADMIN_PASSWORD` (a password only Melanie knows) and
   `SECRET_KEY` (a long random value, for example from
   `openssl rand -hex 32` on a Mac).
3. Deploy. The live site starts with no businesses and no demo
   data — only the owner account. Businesses sign up from the
   live site.

## Files

- `app.py` — the whole website: signup, login, owner admin,
  dashboard, tickets, ticket detail, customers, staff, team,
  billing, Excel export
- `db.py` — database connections: Turso when the two Turso
  settings are set, otherwise local SQLite
- `config.py` — billing settings: plan name, monthly price,
  trial days, Stripe payment link
- `templates/` — `base.html`, `login.html`, `register.html`,
  `dashboard.html`, `tickets.html`, `new_ticket.html`,
  `ticket_detail.html`, `customers.html`, `staff.html`,
  `team.html`, `billing.html`, `admin.html`, `admin_business.html`
- `static/style.css` — the look of the site
- `requirements.txt` — Flask 3.1.0, openpyxl 3.1.2, libsql 0.1.11,
  gunicorn 23.0.0
- `render.yaml` — Render deploy settings (no secrets in it)
- `test_app.py` — automatic tests (run with `python3 test_app.py`)
- `test_multitenant.py` — workspace, isolation, team, billing,
  owner admin and old-database migration tests
- `test_admin_lockdown.py` — owner lockdown tests on a live-style
  config (no demo logins, no owner password set)

## Tests

Run the checks with:

```
python3 test_app.py
python3 test_multitenant.py
python3 test_admin_lockdown.py
```

They test: registering a new business (business row, 30-day trial,
first user is a member of that business), logging in with the right
and wrong password, unauthenticated access to every business page
redirecting to login, the demo dashboard totals and the urgent open
tickets alert, the charts data (tickets by status and by category),
searching and filtering tickets by status, priority and category,
creating a ticket, changing its status, assigning it to a staff
member, that a new business starts empty and cannot see, open or
change another business's tickets, customers, staff, charts or
Excel export, adding a customer and a staff member, adding a team
member who shares the business's tickets, the billing page (Starter
plan, $19 a month, payment setup in progress), deleting a ticket,
the Excel export, logging out, that passwords in the database are
hashed, not plain text, that registering with an email that already
exists is refused, that a business user is refused the owner admin
pages, that the owner logs in with `ADMIN_PASSWORD` and sees every
business, that on a live-style config there is no demo account or
demo data and the old demo logins are rejected, and that an old
single-business database migrates with all its data kept.

## Resume bullet

> Help Desk Ticket System — real multi-business help desk product
> in Flask, with Turso in production and SQLite locally. Each
> business signs up for its own workspace and only sees its own
> tickets, customers and staff; added a dashboard with ticket
> totals, urgent open ticket alerts and Chart.js charts, ticket
> pages to create, search, filter, assign and change the status
> of tickets, customer and staff lists, team logins, a 30-day free
> trial with a monthly plan, and an Excel export for reports. The
> owner admin is locked to Melanie only, with the password from
> the host settings.

## Fiverr gig idea (draft only — not published)

Title: "I will build you a help desk ticket system website with login"

- **Basic — $300 / 7 days:** ticket website with login for one help
  desk worker, create / search / filter tickets, change status.
  (You keep $240 after Fiverr's 20%.)
- **Standard — $450 / 10 days:** everything in Basic, plus assign
  tickets to staff, customer and staff lists, dashboard charts and
  urgent ticket alerts, and Excel export. (You keep $360.)
- **Premium — $600 / 14 days:** everything in Standard, plus extra
  staff accounts, the business name and colours, and extra features
  the buyer asks for. (You keep $480.)

Do not promise a $600 website in 3 days — the Premium package takes
about 2 weeks. Do not click Seller Plus, do not pay to list, and do
not move off Fiverr to get paid.
