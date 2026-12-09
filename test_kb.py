"""Tests for the knowledge base (help articles).

Run with:  python3 test_kb.py
Uses a temporary database, so it never touches the real helpdesk.db.
"""
import os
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


def article_id(title):
    conn = db()
    row = conn.execute(
        "SELECT id FROM articles WHERE title = ?", (title,)
    ).fetchone()
    conn.close()
    return row["id"] if row else None


def business_id(name):
    conn = db()
    row = conn.execute(
        "SELECT id FROM businesses WHERE name = ?", (name,)
    ).fetchone()
    conn.close()
    return row["id"]


print("Testing the knowledge base...")

# 1. Not logged in: the staff articles page redirects to login.
r = client.get("/articles")
check("logged out, /articles redirects to login",
      r.status_code == 302 and "/login" in r.headers["Location"])

# 2. The articles table exists with the fields the task asks for.
conn = db()
tables = {
    row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
}
check("articles table exists", "articles" in tables)
cols = {
    row["name"] for row in conn.execute(
        "PRAGMA table_info(articles)"
    ).fetchall()
}
for col in ("business_id", "title", "body", "category",
            "is_published", "created_at", "updated_at"):
    check(f"articles has {col} column", col in cols)
conn.close()

# 3. Acme signs up and writes two articles: one published, one draft.
r = client.post("/register", data={
    "business_name": "Acme Repairs", "name": "Alice Owner",
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme signs up", b"Acme Repairs" in r.data)
acme_bid = business_id("Acme Repairs")

r = client.post("/articles/add", data={
    "title": "How to reset your password",
    "category": "Getting started",
    "body": "Click forgot password on the login page, then check your email for the reset link.",
    "is_published": "1",
}, follow_redirects=True)
check("Acme adds a published article",
      b"How to reset your password" in r.data)
r = client.post("/articles/add", data={
    "title": "Secret printer fix",
    "category": "Printers",
    "body": "This draft is not ready yet. It mentions the word zanzibar.",
}, follow_redirects=True)
check("Acme adds a draft article", b"Secret printer fix" in r.data)
pub_id = article_id("How to reset your password")
draft_id = article_id("Secret printer fix")
check("both articles saved in the database",
      pub_id is not None and draft_id is not None)

# 4. The staff list shows both, with their Published/Draft status.
r = client.get("/articles")
check("staff list shows the published article",
      b"How to reset your password" in r.data)
check("staff list shows the draft article",
      b"Secret printer fix" in r.data)
check("staff list marks the published one Published",
      b"Published" in r.data)
check("staff list marks the draft one Draft", b"Draft" in r.data)

# 5. The public help page shows the published article, never the draft.
r = client.get(f"/help/{acme_bid}")
check("public help page loads", r.status_code == 200)
check("public help page shows the published article",
      b"How to reset your password" in r.data)
check("public help page hides the draft article",
      b"Secret printer fix" not in r.data)
check("public help page groups by topic",
      b"Getting started" in r.data)

# 6. Reading one article: published reads fine, draft is refused.
r = client.get(f"/help/{acme_bid}/{pub_id}")
check("public read of a published article works",
      r.status_code == 200
      and b"Click forgot password" in r.data)
r = client.get(f"/help/{acme_bid}/{draft_id}", follow_redirects=True)
check("public read of a draft is refused",
      b"Secret printer fix" not in r.data
      and b"That article was not found." in r.data)
r = client.get("/help/99999", follow_redirects=True)
check("help page for a missing business is refused",
      b"That help page was not found." in r.data)

# 7. Search: finds words in the title and body, ignores drafts.
r = client.get(f"/help/{acme_bid}?q=password")
check("search finds a word in the title",
      b"How to reset your password" in r.data)
r = client.get(f"/help/{acme_bid}?q=reset+link")
check("search finds words in the body",
      b"How to reset your password" in r.data)
r = client.get(f"/help/{acme_bid}?q=zanzibar")
check("search does not find words that only live in a draft",
      b"How to reset your password" not in r.data
      and b"No help articles yet" in r.data)
r = client.get(f"/help/{acme_bid}?q=password+reset")
check("search needs every word to match",
      b"How to reset your password" in r.data)
r = client.get(f"/help/{acme_bid}?q=password+banana")
check("search with a missing word finds nothing",
      b"How to reset your password" not in r.data)

# 8. Edit: change the title, words and topic of the draft.
r = client.get(f"/articles/{draft_id}/edit")
check("edit page shows the draft's words",
      b"This draft is not ready yet." in r.data)
r = client.post(f"/articles/{draft_id}/edit", data={
    "title": "How to fix the office printer",
    "category": "Printers",
    "body": "Turn the printer off, wait ten seconds, turn it on again.",
    "is_published": "1",
}, follow_redirects=True)
check("edit saves the new title",
      b"How to fix the office printer" in r.data)
conn = db()
row = conn.execute(
    "SELECT * FROM articles WHERE id = ?", (draft_id,)
).fetchone()
conn.close()
check("edit saves the new body and topic",
      row["body"].startswith("Turn the printer off")
      and row["category"] == "Printers")
check("edit can publish the article", row["is_published"] == 1)
printer_id = draft_id
r = client.get(f"/help/{acme_bid}/{printer_id}")
check("the edited article now reads in public",
      b"Turn the printer off" in r.data)

# 9. Unpublish hides it again; publish brings it back.
r = client.post(f"/articles/{printer_id}/unpublish",
                follow_redirects=True)
r = client.get(f"/help/{acme_bid}")
check("unpublished article leaves the public page",
      b"How to fix the office printer" not in r.data)
r = client.post(f"/articles/{printer_id}/publish",
                follow_redirects=True)
r = client.get(f"/help/{acme_bid}")
check("republished article returns to the public page",
      b"How to fix the office printer" in r.data)

# 10. A ticket reply can point at a help article.
r = client.post("/tickets/new", data={
    "title": "I forgot my password",
    "description": "I cannot log in.",
    "customer_id": "", "staff_id": "",
    "category": "Account", "priority": "Medium",
}, follow_redirects=True)
check("Acme makes a ticket", b"I forgot my password" in r.data)
conn = db()
tid = conn.execute(
    "SELECT id FROM tickets WHERE title = 'I forgot my password'"
).fetchone()["id"]
conn.close()
r = client.get(f"/tickets/{tid}?article={pub_id}")
check("ticket page offers the article picker",
      b"Add help article to reply" in r.data)
check("picking an article fills the reply box with its link",
      b"This help article may help: How to reset your password" in r.data
      and f"/help/{acme_bid}/{pub_id}".encode() in r.data)
r = client.get(f"/tickets/{tid}?article={printer_id}")
check("picking another article fills in that article instead",
      b"How to fix the office printer" in r.data)
r = client.post(f"/tickets/{tid}/reply", data={
    "body": "This help article may help: How to reset your password\n"
            f"http://localhost/help/{acme_bid}/{pub_id}",
}, follow_redirects=True)
check("reply with the article link is saved on the ticket",
      b"This help article may help" in r.data
      and f"/help/{acme_bid}/{pub_id}".encode() in r.data)

# 11. A draft can never be picked into a reply.
r = client.post(f"/articles/{printer_id}/unpublish",
                follow_redirects=True)
r = client.get(f"/tickets/{tid}?article={printer_id}")
check("a draft article does not fill the reply box",
      b"This help article may help: How to fix the office printer"
      not in r.data)
r = client.post(f"/articles/{printer_id}/publish",
                follow_redirects=True)

# 12. Validation: an article with no title or no words is refused.
before = article_id("No title at all")
r = client.post("/articles/add", data={
    "title": "", "category": "General", "body": "Some words.",
    "is_published": "1",
}, follow_redirects=True)
check("article with no title is refused",
      b"Give the article a title and some words." in r.data
      and article_id("No title at all") is None)
r = client.post("/articles/add", data={
    "title": "Empty words", "category": "General", "body": "   ",
}, follow_redirects=True)
check("article with no words is refused",
      article_id("Empty words") is None)
r = client.post("/articles/add", data={
    "title": "No topic given", "category": "", "body": "Words here.",
    "is_published": "1",
}, follow_redirects=True)
conn = db()
row = conn.execute(
    "SELECT category FROM articles WHERE title = 'No topic given'"
).fetchone()
conn.close()
check("an article with no topic defaults to General",
      row is not None and row["category"] == "General")

# 13. Beta signs up: a second business must never see Acme's articles.
client.get("/logout", follow_redirects=True)
r = client.post("/register", data={
    "business_name": "Beta Shop", "name": "Ben Owner",
    "email": "ben@beta.example", "password": "benpass12",
}, follow_redirects=True)
check("Beta signs up", b"Beta Shop" in r.data)
beta_bid = business_id("Beta Shop")
r = client.get("/articles")
check("Beta's staff list hides Acme's articles",
      b"How to reset your password" not in r.data
      and b"How to fix the office printer" not in r.data)
r = client.get(f"/articles/{pub_id}/edit", follow_redirects=True)
check("Beta cannot open Acme's article to edit",
      b"That article was not found." in r.data)
r = client.post(f"/articles/{pub_id}/edit", data={
    "title": "Hacked title", "category": "General",
    "body": "Hacked words.", "is_published": "1",
}, follow_redirects=True)
check("Beta cannot change Acme's article",
      article_id("Hacked title") is None
      and article_id("How to reset your password") == pub_id)
r = client.post(f"/articles/{pub_id}/unpublish", follow_redirects=True)
conn = db()
row = conn.execute(
    "SELECT is_published FROM articles WHERE id = ?", (pub_id,)
).fetchone()
conn.close()
check("Beta cannot unpublish Acme's article",
      row["is_published"] == 1)
r = client.post(f"/articles/{pub_id}/delete", follow_redirects=True)
check("Beta cannot delete Acme's article",
      article_id("How to reset your password") == pub_id)
r = client.get(f"/help/{beta_bid}")
check("Beta's public help page hides Acme's articles",
      b"How to reset your password" not in r.data)
r = client.get(f"/help/{beta_bid}/{pub_id}", follow_redirects=True)
check("Acme's article does not read under Beta's business",
      b"Click forgot password" not in r.data)
r = client.get(f"/help/{acme_bid}?q=password")
check("Acme's public help page still works for visitors",
      b"How to reset your password" in r.data)

# 14. Portal customers can read published articles, never drafts.
client.get("/logout", follow_redirects=True)
r = client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
check("Acme logs back in", b"Acme Repairs" in r.data)
client.post("/customers/add", data={
    "name": "Dana Buyer", "email": "dana@example.com",
    "phone": "555-0100", "portal_password": "danapass1",
}, follow_redirects=True)
r = client.post(f"/articles/{printer_id}/unpublish",
                follow_redirects=True)
client.get("/logout", follow_redirects=True)
r = client.post("/portal/login", data={
    "email": "dana@example.com", "password": "danapass1",
}, follow_redirects=True)
check("Dana logs into the portal", b"Dana Buyer" in r.data)
check("portal home links to the help center",
      f"/help/{acme_bid}".encode() in r.data)
r = client.get(f"/help/{acme_bid}/{pub_id}")
check("portal customer reads a published article",
      b"Click forgot password" in r.data)
r = client.get(f"/help/{acme_bid}/{printer_id}", follow_redirects=True)
check("portal customer cannot read a draft article",
      b"Turn the printer off" not in r.data)

# 15. Delete removes the article for good.
client.get("/portal/logout", follow_redirects=True)
r = client.post("/login", data={
    "email": "alice@acme.example", "password": "alicepass1",
}, follow_redirects=True)
r = client.post(f"/articles/{printer_id}/delete", follow_redirects=True)
check("delete removes the article from the staff list",
      b"How to fix the office printer" not in r.data)
check("delete removes the article from the database",
      article_id("How to fix the office printer") is None)
r = client.get(f"/help/{acme_bid}")
check("deleted article leaves the public page too",
      b"How to fix the office printer" not in r.data)

print(f"\nAll {passed} checks passed.")
