"""Web-page controller for the customer self-service payment portal at ``/pay``.

Authenticated (Customer-role users only; guests bounce to login). Lists the logged-
in customer's outstanding Sales Invoices and lets them start a hosted Stripe
Checkout for any one of them. The actual session creation + ownership check live in
``stripe_payments.core.api.portal_create_payment``; this controller only builds the
list and the CSRF token the page's fetch needs. Mirrors the auth gate in
``www/kiosk.py``.
"""

import frappe
from frappe.utils import fmt_money, formatdate

from erpnext_enhancements.portals.customer import drop_hidden, invoice_filters
from erpnext_enhancements.portals.customer import get_settings as portal_settings
from erpnext_enhancements.stripe_payments.core.api import get_portal_customers
from erpnext_enhancements.stripe_payments.core.card_element import invoice_payment_blocks
from erpnext_enhancements.stripe_payments.core.saved_methods import autopay_consent_text
from erpnext_enhancements.stripe_payments.core.utils import get_settings, is_enabled

no_cache = 1


def get_context(context):
	# Auth gate: bounce guests to login and return here afterwards.
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/pay"
		raise frappe.Redirect

	context.no_cache = 1
	context.csrf_token = frappe.sessions.get_csrf_token()

	settings = get_settings()
	context.enabled = bool(is_enabled(settings))

	context.invoices = []
	customers = get_portal_customers()
	if context.enabled and customers:
		# Only the invoices the portal shows (commerce plan D17, portals step 1): from Accounts'
		# cut-off date once it is set, and until then none that came from QuickBooks.
		shown = portal_settings()
		filters = invoice_filters(customers, shown)
		filters["outstanding_amount"] = [">", 0]
		invoices = frappe.get_all(
			"Sales Invoice",
			filters=filters,
			fields=[
				"name",
				"posting_date",
				"due_date",
				"outstanding_amount",
				"currency",
			],
			order_by="due_date asc",
			limit_page_length=200,
		)
		invoices = drop_hidden(invoices, shown)
		# Which invoices get Card and Bank is decided by the rule the endpoints behind them
		# enforce (card_element.invoice_payment_block), not by the invoice's
		# custom_stripe_payment_status stamp, which hid both buttons for good after an
		# abandoned or failed 3-D Secure (nothing un-stamps those). "Paid" is a payment
		# received on an invoice that still shows a balance (this list holds nothing else),
		# "Awaiting" a card payment waiting on the payer's bank, and any other verdict one
		# still settling or not yet confirmed — every verdict hides both buttons (pay.html).
		# The invoice an amended one was made from counts as the same bill. Read-only:
		# rendering the page cancels nothing. A tab loaded before a payment started still
		# shows its buttons; checkout.create_payment and the card endpoints refuse them with
		# the same verdict. Each Stripe lookup gets a few seconds (card_element.READ_TIMEOUT);
		# one that does not answer reads as "Processing…" (safe), and after it none of the
		# rest is attempted.
		blocks = invoice_payment_blocks([inv["name"] for inv in invoices])
		for inv in invoices:
			inv["amount_display"] = fmt_money(inv["outstanding_amount"], currency=inv["currency"])
			inv["due_display"] = formatdate(inv["due_date"]) if inv["due_date"] else "—"
			inv["payment_block"] = blocks.get(inv["name"])
		context.invoices = invoices

	context.enable_card = bool(settings.enable_card)
	context.enable_ach = bool(settings.enable_ach)

	# Autopay / saved-method (Phase 2): consent text + current enrollment state.
	# Same composed text the Stripe page shows and the consent record stores.
	context.autopay_consent = autopay_consent_text(settings)
	context.autopay_enrolled = False
	context.autopay_label = None
	for cust in customers:
		if frappe.db.get_value("Customer", cust, "custom_stripe_autopay_enabled"):
			context.autopay_enrolled = True
			context.autopay_label = frappe.db.get_value("Customer", cust, "custom_stripe_payment_method_label")
			break

	return context
