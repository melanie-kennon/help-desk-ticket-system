"""Settings for the Help Desk Ticket System.

Billing is config only — no Stripe product, price, or key is
created here, and no secret is ever written in this file. The
price below is the suggested price for Melanie to confirm. When
she is ready to charge, she creates the Stripe payment link
herself and its URL goes in STRIPE_PAYMENT_LINK. Until then the
billing page tells each business their trial is free and that
payment setup is still in progress.
"""

# The monthly plan every business moves to after the free trial.
PLAN_NAME = "Starter"
PLAN_PRICE_DOLLARS = 19

# A new business pays nothing for this many days after signing up.
TRIAL_DAYS = 30

# The Stripe payment link for the monthly plan. Empty until
# Melanie confirms the price and creates it in Stripe.
STRIPE_PAYMENT_LINK = ""
