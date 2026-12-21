"""Tests for the owner notification emails: new signups, new
team logins, and the Stripe payment webhook.

Run with:  python3 test_owner_notify.py
Uses a temporary database, so it never touches the real
helpdesk.db. The mailer is stood in for by a capturing fake, so
no real email is ever sent and no network is needed.
"""
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time

# These tests run against a local throwaway database, never Turso.
os.environ.pop("TURSO_DATABASE_URL", None)
os.environ.pop("TURSO_AUTH_TOKEN", None)
os.environ["ALLOW_DEMO_LOGINS"] = "1"
os.environ["ADMIN_PASSWORD"] = "owner-test-pass"
os.environ.pop("RESEND_API_KEY", None)
os.environ.pop("STRIPE_WEBHOOK_SECRET", None)
os.environ.pop("OWNER_NOTIFY_EMAIL", None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as app_module
import owner_notify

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


print("Testing owner notification emails...")

# --- The mailer is replaced with a capturing fake ---------------
sent = []
real_send = owner_notify.send_owner_email


def fake_send(subject, text):
    sent.append({"subject": subject, "text": text})
    return True


owner_notify.send_owner_email = fake_send

# 1. Signing up a business emails the owner.
r = client.post("/register", data={
    "business_name": "Notify Repairs", "name": "Nora Owner",
    "email": "nora@notify.example", "password": "norapass1",
}, follow_redirects=True)
check("signup still lands on the dashboard", b"Dashboard" in r.data)
check("signup sent exactly one owner email", len(sent) == 1)
check("signup email names the business",
      "Notify Repairs" in sent[0]["subject"])
check("signup email names the person and their email",
      "Nora Owner" in sent[0]["text"]
      and "nora@notify.example" in sent[0]["text"])

# 2. Adding a team login emails the owner too.
r = client.post("/team/add", data={
    "name": "Tim Helper", "email": "tim@notify.example",
    "password": "timpass1",
}, follow_redirects=True)
check("team add still works", r.status_code == 200)
check("team add sent one more owner email", len(sent) == 2)
check("team email names the business and the new login",
      "Notify Repairs" in sent[1]["subject"]
      and "tim@notify.example" in sent[1]["text"])

# 3. No Resend key = graceful skip, never a crash, with the real
#    sender back in place.
owner_notify.send_owner_email = real_send
check("unconfigured sender reports not-configured",
      owner_notify.email_configured() is False)
check("unconfigured send is a quiet False",
      owner_notify.send_owner_email("Test", "Body") is False)
check("default owner address is Melanie's preferred email",
      owner_notify.owner_notify_email() == "Mkennon3@icloud.com")
os.environ["OWNER_NOTIFY_EMAIL"] = "owner@elsewhere.example"
check("OWNER_NOTIFY_EMAIL setting wins over the default",
      owner_notify.owner_notify_email() == "owner@elsewhere.example")
os.environ.pop("OWNER_NOTIFY_EMAIL", None)

# A failing mail transport also returns False, never raises.
os.environ["RESEND_API_KEY"] = "test-key-not-real"


def boom(api_key, payload):
    raise RuntimeError("network is down")


real_post = owner_notify._post_to_resend
owner_notify._post_to_resend = boom
check("a failed send is a quiet False",
      owner_notify.send_owner_email("Test", "Body") is False)
owner_notify._post_to_resend = real_post
os.environ.pop("RESEND_API_KEY", None)

# A mailer that raises must never break a signup either: the
# notify helpers swallow it because send_owner_email does.
owner_notify.send_owner_email = fake_send

# --- Stripe webhook ---------------------------------------------
sent.clear()

# 4. No webhook secret configured: the route no-ops with a 200.
r = client.post("/stripe/webhook", data=b"{}",
                content_type="application/json")
check("webhook with no secret configured answers 200",
      r.status_code == 200)
check("webhook with no secret sends no email", len(sent) == 0)

# 5. With a secret: a properly signed checkout event emails the
#    owner with the buyer email; a bad signature is refused.
SECRET = "whsec_test_secret_for_tests"
os.environ["STRIPE_WEBHOOK_SECRET"] = SECRET


def signed_post(event):
    payload = json.dumps(event).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(
        SECRET.encode("utf-8"),
        ("%s." % ts).encode("utf-8") + payload,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/stripe/webhook", data=payload,
        content_type="application/json",
        headers={"Stripe-Signature": "t=%s,v1=%s" % (ts, sig)},
    )


checkout_event = {
    "type": "checkout.session.completed",
    "data": {"object": {
        "id": "cs_test_123",
        "amount_total": 1900,
        "currency": "usd",
        "customer_details": {"email": "buyer@shop.example"},
    }},
}
r = signed_post(checkout_event)
check("signed checkout webhook answers 200", r.status_code == 200)
check("checkout webhook sent one owner email", len(sent) == 1)
check("payment email names the buyer and the amount",
      "buyer@shop.example" in sent[0]["text"]
      and "$19.00" in sent[0]["text"])
check("payment email says the plan is switched on by hand",
      "by hand" in sent[0]["text"]
      or "never switches a plan on by itself" in sent[0]["text"])

# Bad signature: refused, no email.
payload = json.dumps(checkout_event).encode("utf-8")
r = client.post(
    "/stripe/webhook", data=payload, content_type="application/json",
    headers={"Stripe-Signature": "t=%d,v1=deadbeef" % int(time.time())},
)
check("webhook with a bad signature is refused with 400",
      r.status_code == 400)
check("bad signature sent no email", len(sent) == 1)

# No signature header at all: refused too.
r = client.post("/stripe/webhook", data=payload,
                content_type="application/json")
check("webhook with no signature is refused with 400",
      r.status_code == 400)

# 6. invoice.paid: the first invoice (subscription_create) does
#    not double-email; a renewal (subscription_cycle) does.
sent.clear()
first_invoice = {
    "type": "invoice.paid",
    "data": {"object": {
        "id": "in_test_first", "billing_reason": "subscription_create",
        "customer_email": "buyer@shop.example",
        "amount_paid": 1900, "currency": "usd",
    }},
}
r = signed_post(first_invoice)
check("first-invoice webhook answers 200", r.status_code == 200)
check("first invoice does not double-email", len(sent) == 0)

renewal_invoice = {
    "type": "invoice.paid",
    "data": {"object": {
        "id": "in_test_renewal", "billing_reason": "subscription_cycle",
        "customer_email": "buyer@shop.example",
        "amount_paid": 1900, "currency": "usd",
    }},
}
r = signed_post(renewal_invoice)
check("renewal webhook answers 200", r.status_code == 200)
check("renewal invoice emails the owner once", len(sent) == 1)
check("renewal email says renewal",
      "renewal" in sent[0]["subject"].lower()
      or "renewal" in sent[0]["text"].lower())

# An unrelated event type is accepted and ignored.
r = signed_post({"type": "payment_intent.created",
                 "data": {"object": {"id": "pi_test"}}})
check("unrelated event answers 200 and emails nobody",
      r.status_code == 200 and len(sent) == 1)

owner_notify.send_owner_email = real_send
os.environ.pop("STRIPE_WEBHOOK_SECRET", None)

print(f"\nAll {passed} owner-notify checks passed.")
