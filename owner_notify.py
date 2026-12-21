"""Owner notification emails for TicketTidy.

Melanie (the owner) gets one plain email when something she
needs to know about happens:

- a new business signs up for its own workspace,
- a business adds a new team login,
- a Starter payment arrives through Stripe (sent by the
  /stripe/webhook route in app.py).

Sending runs through the Resend API and is gated entirely on
settings from the host environment:

- RESEND_API_KEY      the key that lets this app send email.
                      Without it, every notification is skipped
                      (one log line) and the app works exactly
                      as before.
- OWNER_NOTIFY_EMAIL  who gets the notices. Defaults to
                      Melanie's preferred email.
- EMAIL_FROM          the From address. Defaults to Melanie's
                      already-verified Resend domain
                      (mail.verifiedaid.org) — these notices go
                      only to Melanie herself.

Nothing in here ever raises: a mail problem must never break a
signup, a team add, or a Stripe webhook. Every send is wrapped,
and a failure just logs a line and returns False.
"""

import json
import os
import urllib.error
import urllib.request

RESEND_API_URL = "https://api.resend.com/emails"

DEFAULT_OWNER_EMAIL = "Mkennon3@icloud.com"
DEFAULT_FROM = "TicketTidy <hello@mail.verifiedaid.org>"


def owner_notify_email():
    """Where owner notices go (host setting, or the default)."""
    return os.environ.get("OWNER_NOTIFY_EMAIL") or DEFAULT_OWNER_EMAIL


def email_from():
    """The From address for owner notices (host setting, or default)."""
    return os.environ.get("EMAIL_FROM") or DEFAULT_FROM


def email_configured():
    """True only when a Resend API key is set on the host."""
    return bool(os.environ.get("RESEND_API_KEY"))


def _post_to_resend(api_key, payload):
    """One POST to the Resend API. Kept separate so tests can
    stand in for it without any network."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        RESEND_API_URL,
        data=data,
        method="POST",
        headers={
            "Authorization": "Bearer %s" % api_key,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        return resp.status


def send_owner_email(subject, text):
    """Email one notice to the owner. Returns True when Resend
    accepted it, False when email is not set up or the send
    failed. Never raises."""
    api_key = os.environ.get("RESEND_API_KEY")
    if not api_key:
        print("owner notify: skipped (RESEND_API_KEY not set): %s" % subject)
        return False
    payload = {
        "from": email_from(),
        "to": [owner_notify_email()],
        "subject": subject,
        "text": text,
    }
    try:
        status = _post_to_resend(api_key, payload)
    except Exception as exc:  # noqa: BLE001 - mail must never break the app
        print("owner notify: send failed (%s): %s" % (subject, exc))
        return False
    if status and 200 <= int(status) < 300:
        return True
    print("owner notify: Resend answered %s for: %s" % (status, subject))
    return False


def notify_new_business(business_name, owner_name, owner_email):
    """A new business just signed up for its own workspace."""
    subject = "TicketTidy: new signup — %s" % business_name
    text = (
        "A new business just signed up for TicketTidy.\n\n"
        "Business: %s\n"
        "Signed up by: %s (%s)\n\n"
        "They start on the 30-day free trial. You can see them in "
        "the owner admin at https://ticket-tidy.onrender.com/admin\n"
        % (business_name, owner_name, owner_email)
    )
    return send_owner_email(subject, text)


def notify_new_team_member(business_name, member_name, member_email):
    """A business added a new team login to its workspace."""
    subject = "TicketTidy: new team login — %s" % business_name
    text = (
        "A business on TicketTidy added a new team login.\n\n"
        "Business: %s\n"
        "New login: %s (%s)\n"
        % (business_name, member_name, member_email)
    )
    return send_owner_email(subject, text)


def notify_payment(buyer_email, amount_text, kind, detail=""):
    """A Starter payment arrived through Stripe.

    kind is "new subscription" for a first payment or "renewal"
    for a later month. Activation stays by hand: the email says
    exactly what Melanie does next.
    """
    subject = "TicketTidy payment received — Starter plan (%s)" % kind
    lines = [
        "Payment received for TicketTidy Starter.",
        "",
        "Buyer email: %s" % (buyer_email or "not given by Stripe"),
        "Amount: %s" % amount_text,
        "Kind: %s" % kind,
    ]
    if detail:
        lines.append(detail)
    lines += [
        "",
        "Next step: if this is a new subscription, find the "
        "business that paid (match the buyer email above to the "
        "account that signed up), open it in the owner admin at "
        "https://ticket-tidy.onrender.com/admin and set its plan "
        "to starter. Paying never switches a plan on by itself.",
    ]
    return send_owner_email(subject, "\n".join(lines) + "\n")
