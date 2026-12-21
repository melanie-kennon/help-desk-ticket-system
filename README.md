# TicketTidy

Tickets, kept tidy — a simple help desk for small businesses, built by Melanie Kennon.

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
  tickets; an Overdue list naming tickets past their first-reply or
  fix time; Tickets by Status bar chart and Tickets by Category
  doughnut chart (Chart.js); and the 5 most recent tickets.
- **Tickets** — create a ticket with title, description, customer,
  category (Hardware / Software / Network / Account / Other),
  priority (Low / Medium / High / Urgent) and status. Search by
  words in the title or description, and filter by status, priority,
  category, assigned staff, customer, tag, or date. Open one ticket
  to see all its details.
- **Ticket detail** — change the status (Open / In Progress /
  Waiting / Resolved / Closed), assign it to a staff member, or
  delete it. Everything below lives here too.
- **Replies and internal notes** — staff reply on a ticket and the
  customer sees the reply in their portal. Staff also keep internal
  notes on a ticket that the customer never sees.
- **Canned replies** — write answers you reuse, then drop one into
  a reply in one click.
- **Customer portal** — a customer logs in with the email and portal
  password their business set, and sees only their own tickets,
  replies, and ratings. They can reply and rate a resolved ticket.
  They never see staff pages or internal notes.
- **Satisfaction ratings** — when a ticket is resolved or closed,
  the customer rates it happy, okay or unhappy, with an optional
  comment. One rating per ticket. Staff see it on the ticket, and
  the reports page totals it up.
- **Reply and fix timers** — plain clock math, no AI. Every priority
  has a first-reply time and a fix time (Urgent 1 hour / 8 hours,
  High 4 / 24, Medium 8 / 48, Low 24 / 72). The dashboard lists
  tickets that are overdue, and each ticket shows what it is due.
- **Tags** — add tags to a ticket, see them in the list, and filter
  by tag.
- **Time tracking** — log minutes spent on a ticket with an optional
  note. The ticket shows the total as hours and minutes.
- **Simple rules** — if-this-then-that triggers that run when a
  ticket is created: a word in the title or description can assign
  the ticket, set its priority, or tag it. They are plain rules,
  not AI — the product has no AI, no machine learning, and no
  language model anywhere.
- **Files** — attach files to a ticket (up to 5 MB: pictures, PDF,
  text, spreadsheets, documents, zip). Files live on the app's own
  disk, so on the free plan they can disappear when the app restarts
  or is redeployed — the ticket page says so plainly.
- **Merge and link tickets** — merge a duplicate into another
  ticket (its replies, files, tags and time move over, and it stays
  closed), or link related tickets together.
- **Knowledge base** — staff write help articles, grouped by
  topic, and publish them. Anyone can read the published articles
  on the business's public help page, search them by words, and
  staff can drop a link to one into a ticket reply in one click.
  Drafts stay private to staff, and one business never sees
  another business's articles. The articles are plain written
  help — no AI anywhere.
- **Reports page** — tickets by status, agent, customer and
  category; average first response and resolution times; a
  satisfaction summary (happy / okay / unhappy counts and an
  average out of 5). A date range narrows the numbers.
- **Custom ticket fields** — each business defines its own extra
  fields (text, dropdown, date) and they show on the new-ticket
  form and the ticket page.
- **Notifications** — in the app only, no email. The team is told
  when a ticket is created, replied to, has its status changed, or
  is assigned. Everyone gets their own copy, so one person marking
  it read does not clear it for the rest of the team.
- **Customers** — add and list customers.
- **Staff** — add and list staff members, so tickets can be assigned
  to a real person.
- **Team** — add more logins for your own business, so extra staff
  can work the same tickets.
- **Billing** — shows the plan, the trial end date, and the monthly
  price, with a Subscribe link to the Stripe payment link. Paying
  does not switch a plan on by itself — the owner turns it on from
  the owner admin page once the payment shows in Stripe.
- **Owner notification emails** — the owner (Melanie) gets one
  plain email when a new business signs up, when a business adds
  a new team login, and when a Starter payment arrives through
  Stripe (a signed webhook at `/stripe/webhook` — see Billing
  below). The emails go through Resend and are set up entirely
  with host settings; with no settings filled in they are
  skipped quietly and the site works exactly as before. There is
  no public contact or support form on the site, so there is no
  form-submission email.
- **Reports** — Export to Excel button downloads a spreadsheet with
  all of this business's tickets. The Reports page (above) shows the
  numbers on screen.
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

Payment runs through one Stripe payment link — no Stripe key or
secret lives in this app. The settings live in `config.py`:

- Plan: **Starter — $19 a month** (confirmed by Melanie on
  Dec 20, 2026; the "TicketTidy Starter" product, its $19/month
  price, and the payment link were created in her Stripe
  account that day)
- Free trial: **30 days** for every new business
- `STRIPE_PAYMENT_LINK` holds the public payment link URL
- Activation is by hand: paying starts the subscription in
  Stripe, and the owner then sets the business's plan to
  "starter" on the owner admin page. Nothing is switched on
  automatically.

## Owner notification emails

One email to the owner when a business signs up, when a team
login is added, and when a Starter payment arrives. Set these
in the Render dashboard under Environment (all are `sync: false`
in `render.yaml`, so Render never overwrites them):

- `RESEND_API_KEY` — from the Resend dashboard (API Keys →
  Create API Key). **Without this, no owner emails are sent**
  and the site works exactly as before.
- `STRIPE_WEBHOOK_SECRET` — shown by Stripe when the webhook
  endpoint is created (starts with `whsec_`). The endpoint is
  `https://ticket-tidy.onrender.com/stripe/webhook`, listening
  for `checkout.session.completed` and `invoice.paid`. Without
  it, the webhook route safely does nothing. Signup and
  team-login emails work without it; only the payment email
  needs it.
- `OWNER_NOTIFY_EMAIL` — optional. Defaults to Melanie's
  preferred email.
- `EMAIL_FROM` — optional. Defaults to
  `TicketTidy <hello@mail.verifiedaid.org>` (Melanie's verified
  Resend domain; these notices go only to Melanie herself). A
  TicketTidy-owned domain could be verified in Resend later and
  used here instead.

A send failure never breaks a signup, a team add, or a webhook:
the worst case is a log line. Stripe can also email about
successful payments on its own — in the Stripe dashboard that
is a notification setting (Settings → Notifications / email
receipts and payment notifications for the account owner); the
in-app emails above work either way and also cover signups,
which Stripe knows nothing about.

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

- `owner_notify.py` — the owner notification emails (Resend,
  host settings only, quiet skip when not set up)
- `app.py` — the whole website: signup, login, owner admin,
  dashboard, tickets, ticket detail, replies and internal notes,
  canned replies, customer portal and ratings, SLA timers, tags,
  time tracking, simple rules, file attachments, merge and links,
  reports, custom fields, notifications, knowledge base, customers,
  staff, team, billing, Excel export
- `db.py` — database connections: Turso when the two Turso
  settings are set, otherwise local SQLite
- `config.py` — billing settings: plan name, monthly price,
  trial days, Stripe payment link; and the SLA first-reply and
  fix times by priority
- `templates/` — `base.html`, `login.html`, `register.html`,
  `dashboard.html`, `tickets.html`, `new_ticket.html`,
  `ticket_detail.html`, `customers.html`, `staff.html`,
  `team.html`, `billing.html`, `admin.html`, `admin_business.html`,
  `canned.html`, `rules.html`, `reports.html`, `fields.html`,
  `custom_field_inputs.html`, `notifications.html`,
  `portal_login.html`, `portal.html`, `portal_ticket.html`,
  `articles.html`, `article_edit.html`, `help_list.html`,
  `help_article.html`
- `static/style.css` — the look of the site
- `requirements.txt` — Flask 3.1.0, openpyxl 3.1.2, libsql 0.1.11,
  gunicorn 23.0.0
- `render.yaml` — Render deploy settings (no secrets in it)
- `test_app.py` — automatic tests (run with `python3 test_app.py`)
- `test_multitenant.py` — workspace, isolation, team, billing,
  owner admin and old-database migration tests
- `test_admin_lockdown.py` — owner lockdown tests on a live-style
  config (no demo logins, no owner password set)
- `test_replies.py` — replies, internal notes, canned replies,
  customer portal and satisfaction ratings tests
- `test_power.py` — simple rules, file attachments, ticket merge
  and linked ticket tests
- `test_sla.py` — reply and fix timers, tags, advanced filters
  and time tracking tests
- `test_reports.py` — reports page, custom fields and
  notifications tests
- `test_integration.py` — the wiring between the feature groups:
  notification fan-out, reply notifications, first-reply timer
  from a real staff reply, and reports reading real ratings
- `test_kb.py` — knowledge base tests: staff article CRUD,
  publish/unpublish, public read and search, draft invisibility,
  cross-business blocking, the article picker on tickets, and
  portal customers reading published articles

## Tests

Run the checks with:

```
python3 test_app.py
python3 test_multitenant.py
python3 test_admin_lockdown.py
python3 test_replies.py
python3 test_power.py
python3 test_sla.py
python3 test_reports.py
python3 test_integration.py
python3 test_kb.py
python3 test_owner_notify.py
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
plan, $19 a month, with the Stripe subscribe link), deleting a ticket,
the Excel export, logging out, that passwords in the database are
hashed, not plain text, that registering with an email that already
exists is refused, that a business user is refused the owner admin
pages, that the owner logs in with `ADMIN_PASSWORD` and sees every
business, that on a live-style config there is no demo account or
demo data and the old demo logins are rejected, and that an old
single-business database migrates with all its data kept — plus
every new feature: staff replies and internal notes (and that a
customer can never see an internal note), canned replies, the
customer portal (own tickets only, own replies only, one rating
per resolved ticket), reply and fix timers with overdue flags and
per-priority targets, tags and the extra filters (staff, customer,
tag, date range), time logging and totals, simple rules firing on
keywords (assign, priority, tag) and staying off when turned off,
file uploads with size and type limits and wrong-business downloads
blocked, merging a ticket (rows move, source stays closed) and
linking related tickets, the reports page counts and averages and
its date filter, custom fields (text, dropdown, date) with dropdown
choices checked, in-app notifications (created on ticket create,
reply, status change and assignment, one copy per team member, so
one person marking it read leaves the rest alone), and the wiring
between the groups (a real staff reply sets the first-reply time,
an internal note does not, and reports read real portal ratings).

## Resume bullet

> TicketTidy — real multi-business help desk product
> in Flask, with Turso in production and SQLite locally. Each
> business signs up for its own workspace and only sees its own
> tickets, customers and staff; added a dashboard with ticket
> totals, urgent open ticket alerts and Chart.js charts, ticket
> pages to create, search, filter, assign and change the status
> of tickets, customer and staff lists, team logins, a 30-day free
> trial with a monthly plan, and an Excel export for reports.
> Then built it out to cover the whole job: ticket replies with
> staff-only internal notes, canned replies, a customer portal
> with satisfaction ratings, reply and fix timers by priority
> with overdue flags, tags and advanced filters, time tracking,
> simple if-this-then-that rules, file attachments, ticket merge
> and linking, a reports page with response times and satisfaction,
> custom ticket fields, and in-app notifications. The owner admin
> is locked to Melanie only, with the password from the host
> settings.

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
