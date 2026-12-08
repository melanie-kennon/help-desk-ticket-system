# Help Desk Ticket System

A Flask website for a small help desk, with accounts. A help desk
worker creates an account, logs in, and only sees **their** tickets
— other accounts cannot see them.

This is the web version of my CSC-221 Help Desk Tracking System.
The class project was a Python program that ran in the terminal.
This one is a real website, so a small business can use it in a
browser: log in, see the dashboard, open tickets, assign them to
staff, and change their status until they are done.

## What it does

- **Register / Log in / Log out** — passwords are hashed with Werkzeug
  (`generate_password_hash` / `check_password_hash`). Passwords are
  never stored as plain text.
- **Private by account** — every ticket, customer and staff member
  belongs to the logged-in user. If you are not logged in, you cannot
  see the dashboard, tickets, customers or staff pages — you are sent
  to the login page.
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
- **Reports** — Export to Excel button downloads a spreadsheet with
  all of this account's tickets.

## Demo login (ready on first run)

- Email: **demo@helpdesk.com**
- Password: **demo1234**

The demo account comes with 5 staff members, 6 customers and
**14 tickets** — 4 Open, 3 In Progress, 2 Waiting, 3 Resolved and
2 Closed — including 2 urgent open tickets (the printer that will
not print, and the computer that will not turn on), so the dashboard,
the urgent alert and both charts look real as soon as you log in.
You can also click "Create one" on the login page and register your
own account — it starts empty, with no tickets at all, which proves
each account only sees its own data.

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
4. Open your browser and go to: **http://127.0.0.1:5000**
5. Log in with **demo@helpdesk.com / demo1234**, or create your own account.
6. To stop it, press **Ctrl+C** in the Terminal.

The database file `helpdesk.db` is created automatically on the first run.
To start over with a fresh demo account, stop the app, delete `helpdesk.db`,
and run it again.

## Files

- `app.py` — the whole website: login, dashboard, tickets, ticket
  detail, customers, staff, Excel export
- `templates/` — `base.html`, `login.html`, `register.html`,
  `dashboard.html`, `tickets.html`, `new_ticket.html`,
  `ticket_detail.html`, `customers.html`, `staff.html`
- `static/style.css` — the look of the site
- `requirements.txt` — Flask 3.1.0, openpyxl 3.1.2
- `test_app.py` — automatic tests (run with `python3 test_app.py`)

## Tests

Run the checks with:

```
python3 test_app.py
```

They test: registering a new user, logging in with the right and
wrong password, unauthenticated access to every business page
redirecting to login, the demo dashboard totals and the urgent open
tickets alert, the charts data (tickets by status and by category),
searching and filtering tickets by status, priority and category,
creating a ticket, changing its status, assigning it to a staff
member, that a new user starts empty and cannot see or change
another user's tickets, adding a customer and a staff member,
deleting a ticket, the Excel export, logging out, that passwords
in the database are hashed, not plain text, and that registering
with an email that already exists is refused.

## Resume bullet

> Help Desk Ticket System — Flask web app with SQLite, user accounts
> and hashed passwords. Built a help desk website where each worker
> registers and logs in to see only their own tickets; added a
> dashboard with ticket totals, urgent open ticket alerts and
> Chart.js charts, ticket pages to create, search, filter, assign
> and change the status of tickets, customer and staff lists, and
> an Excel export for reports.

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
