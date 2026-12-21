"""Settings for TicketTidy.

Billing runs through one Stripe payment link — no Stripe key
or secret is ever written in this file, and a payment link URL
is public, so it is safe to keep here. Melanie confirmed the
$19/month Starter price on Dec 20, 2026, and the product
("TicketTidy Starter"), its $19/month price, and the payment
link below were created in her Stripe account that day.
Paying the link does NOT change a business's plan by itself:
Melanie turns the plan on by hand from the owner admin page
once she sees the payment in Stripe.
"""

# Reply and fix timers, by priority. Plain clock math — how many
# hours a business has to send a first reply, and to fix the
# ticket, counted from when the ticket was made. There is no AI
# here: a ticket is overdue when the clock runs out.
SLA_FIRST_RESPONSE_HOURS = {
    "Urgent": 1,
    "High": 4,
    "Medium": 8,
    "Low": 24,
}
SLA_RESOLVE_HOURS = {
    "Urgent": 8,
    "High": 24,
    "Medium": 48,
    "Low": 72,
}

# The monthly plan every business moves to after the free trial.
PLAN_NAME = "Starter"
PLAN_PRICE_DOLLARS = 19

# A new business pays nothing for this many days after signing up.
TRIAL_DAYS = 30

# The Stripe payment link for the monthly plan (TicketTidy
# Starter, $19/month). Created in Melanie's Stripe on
# Dec 20, 2026. Public URL — not a secret.
STRIPE_PAYMENT_LINK = "https://buy.stripe.com/7sYeVc7597qa4L4csh4Ni04"
