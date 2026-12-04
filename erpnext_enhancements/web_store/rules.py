# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Every judgement the web store sync makes about a WooCommerce order, with no frappe import.

``orders.py`` reads and writes ERPNext; this module decides. Keeping the decisions here means the
bench-free suite (``tests/test_web_store_rules.py``) can hold each one against a real order shape
without a site.

What it is careful about, including the parts that look like bugs:

* **Money is compared in cents, never as floats.** WooCommerce sends every amount as a string
  ("2165.50"); Stripe sends integer cents. :func:`cents` rounds half up through ``Decimal``, so
  "0.285" becomes 29 and not the 28 that ``round(0.285 * 100)`` gives.
* **A paid order is "processing" or "completed" AND has a paid date.** A shop manager can set an
  unpaid order to Completed by hand; without ``date_paid`` it is not money, so it waits.
* **The PaymentIntent comes from the order's ``_stripe_intent_id`` meta**, which is what
  WooCommerce's official Stripe plugin writes (read in its ``WC_Stripe_Order_Helper``,
  2026-11-30). The order's ``transaction_id`` is the CHARGE id (``ch_``) in that plugin, so it is
  used only when it is itself a PaymentIntent id.
* **The plugin's PaymentIntent metadata names the order by its order NUMBER**
  (``get_order_number()``), not its id. The two are equal unless a sequential-numbers plugin is
  installed, so the check compares against ``number``.
* **A buyer is never linked to a company Customer by email alone** (commerce plan D6). An email on
  more than one Customer, on a Company-type Customer, or a buyer who typed a company name, goes to
  a person. A portal account shows every Customer it is linked to, so a wrong link would show one
  customer another's invoices.
* **A line whose total does not divide into whole cents per unit goes to a person.** ERPNext keeps
  a rate to the cent; a coupon spread over three units can leave a fraction, and the Sales Order
  would then total a cent away from what Stripe charged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlparse

# --- statuses ----------------------------------------------------------------------------

#: Web Order statuses.
#: * Received and Processing are in flight.
#: * Not Paid: the store says the order is unpaid (pending, on-hold, failed, canceled). It is NOT
#:   final: WooCommerce reuses the same order when a declined buyer tries again, so the next webhook
#:   or poll that sees it change re-queues it.
#: * Needs Review waits for a person. Error is a failure the sweep retries up to MAX_ATTEMPTS.
#: * Done is final. Ignored is final too, and only ever a person's decision (the form's Ignore button).
RECEIVED = "Received"
PROCESSING = "Processing"
NOT_PAID = "Not Paid"
REVIEW = "Needs Review"
ERROR = "Error"
DONE = "Done"
IGNORED = "Ignored"
STATUSES = (RECEIVED, PROCESSING, NOT_PAID, REVIEW, ERROR, DONE, IGNORED)

#: The 10-minute sweep re-drives these. Not Paid is left to the store's own next change (a webhook
#: or the poll), so an abandoned checkout is not re-read every ten minutes for two weeks.
RETRYABLE = (RECEIVED, PROCESSING, ERROR)
#: A webhook or the poll re-queues these when the store reports the order again.
REQUEUE_ON_CHANGE = (RECEIVED, PROCESSING, NOT_PAID, ERROR)
#: After this many failed runs an order stops retrying and waits for a person's Retry.
MAX_ATTEMPTS = 5

#: WooCommerce order statuses worth a NEW Web Order row, from the webhook or the poll. A pending or
#: failed checkout is a cart someone abandoned (or a card tester) and would only clutter the list;
#: if it is paid later, the store's next change arrives as "processing" and makes the row then.
ROW_WORTHY = frozenset({"processing", "completed", "on-hold", "refunded"})

#: A Stripe PaymentIntent id, and nothing else: letters and digits after ``pi_``. Always used with
#: ``fullmatch``: ``$`` in ``re.match`` also accepts a trailing newline, so "pi_X\n" would pass.
PI_PATTERN = re.compile(r"pi_[A-Za-z0-9]+")


def is_payment_intent_id(value) -> bool:
	return isinstance(value, str) and PI_PATTERN.fullmatch(value) is not None


# --- fulfillment, matching product_fulfillment.shipping_rules ------------------------------

PICKUP = "Pickup at shop"
CARRIER = "Carrier shipping"
#: ``local_pickup`` is the classic checkout's method, ``pickup_location`` the block checkout's.
PICKUP_METHODS = frozenset({"local_pickup", "pickup_location"})

US_STATES = {
	"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
	"CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
	"FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
	"IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
	"ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
	"MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
	"NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
	"NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
	"PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
	"TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
	"WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip


# --- money -------------------------------------------------------------------------------


def money(value) -> Decimal:
	"""A WooCommerce amount ("2165.50", 2165.5, None) as a Decimal; anything unreadable is 0."""
	if value is None or value == "":
		return Decimal("0")
	try:
		return Decimal(str(value).strip())
	except (InvalidOperation, ValueError):
		return Decimal("0")


def cents(value) -> int:
	"""Whole cents, rounded half up."""
	return int((money(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def totals_match(a, b) -> bool:
	"""Two amounts are the same money: equal to the cent."""
	return cents(a) == cents(b)


# --- names and urls ----------------------------------------------------------------------


def web_order_name(store_order_id) -> str:
	"""``WOO-<id>``. The row is named by the store's order id, so a second insert is the same row."""
	return f"WOO-{int(store_order_id)}"


def store_host(url) -> str:
	"""The bare host of a store URL, lower case, without ``www.``: what two URLs must share."""
	host = (urlparse(str(url or "").strip()).hostname or "").lower()
	return host[4:] if host.startswith("www.") else host


# --- the webhook signature ---------------------------------------------------------------


def expected_signature(secret: str, body: bytes) -> str:
	"""WooCommerce's ``X-WC-Webhook-Signature``: base64 of HMAC-SHA256 over the raw body."""
	digest = hmac.new(secret.encode("utf-8"), body or b"", hashlib.sha256).digest()
	return base64.b64encode(digest).decode("ascii")


def signature_ok(secret, body: bytes, header) -> bool:
	"""True only for a configured secret and a header that matches it, compared in constant time."""
	if not secret or not header:
		return False
	return hmac.compare_digest(expected_signature(secret, body), str(header).strip())


def is_ping(body: bytes) -> bool:
	"""WooCommerce's delivery test when a webhook is saved: ``webhook_id=<n>``, unsigned.

	It must get a 2xx or WooCommerce refuses to activate the webhook. It carries nothing to act on,
	so answering it without a signature check is safe.
	"""
	text = (body or b"").decode("utf-8", "replace").strip()
	key, _, value = text.partition("=")
	return key == "webhook_id" and value.isdigit()


# --- reading an order --------------------------------------------------------------------


def meta_value(order: dict, key: str):
	"""The value of one ``meta_data`` entry, or None."""
	for row in order.get("meta_data") or ():
		if isinstance(row, dict) and row.get("key") == key:
			return row.get("value")
	return None


def payment_intent_id(order: dict) -> str | None:
	"""The Stripe PaymentIntent the store charged, or None. Only a well-formed ``pi_`` id counts."""
	for value in (meta_value(order, "_stripe_intent_id"), order.get("transaction_id")):
		if is_payment_intent_id(value):
			return value
	return None


def is_stripe(order: dict) -> bool:
	"""Paid through WooCommerce's Stripe plugin (``stripe``, ``stripe_klarna``, ...)."""
	return str(order.get("payment_method") or "").startswith("stripe")


def order_state(order: dict) -> str:
	"""``paid``, ``unpaid``, ``refunded`` or ``unknown_paid``.

	**A paid date wins over the status.** WooCommerce sets ``date_paid`` when the money is taken and
	does not clear it when someone changes the status afterwards. So any status other than
	processing, completed or refunded that carries a paid date is ``unknown_paid`` and goes to a
	person: a paid order the shop canceled (or trashed, or put back on hold) without refunding it
	still has the money in Stripe, and calling it unpaid would drop it with no alert. That covers a
	plugin's own status too. Only a status with no paid date is ``unpaid``.
	"""
	status = str(order.get("status") or "").lower()
	paid_on = order.get("date_paid_gmt") or order.get("date_paid")
	if status in ("processing", "completed"):
		return "paid" if paid_on else "unpaid"
	if status == "refunded":
		return "refunded"
	return "unknown_paid" if paid_on else "unpaid"


def worth_a_row(order: dict) -> bool:
	"""Whether the hourly poll should make a Web Order row for an order it has not seen."""
	return str(order.get("status") or "").lower() in ROW_WORTHY


def fulfillment_method(order: dict) -> str | None:
	"""Pickup at shop or Carrier shipping, from the order's shipping line; None when it has none."""
	lines = order.get("shipping_lines") or []
	if not lines:
		return None
	methods = {str(line.get("method_id") or "").lower() for line in lines}
	if methods and methods <= PICKUP_METHODS:
		return PICKUP
	return CARRIER


def territory_for(state_code, country) -> str | None:
	"""The ERPNext Territory named after a US state, from WooCommerce's two-letter code."""
	if str(country or "").upper() != "US":
		return None
	return US_STATES.get(str(state_code or "").upper())


def state_name(state_code, country) -> str:
	"""The state for an Address: its full name for the US, else whatever the store sent."""
	return territory_for(state_code, country) or str(state_code or "")


def buyer(order: dict) -> dict:
	"""The billing contact, tidied: email lower case, every value a stripped string."""
	billing = order.get("billing") or {}
	out = {key: str(billing.get(key) or "").strip() for key in billing}
	out["email"] = out.get("email", "").lower()
	return out


def person_name(details: dict) -> str:
	"""First and last name, or the email when the buyer gave neither."""
	name = " ".join(p for p in (details.get("first_name"), details.get("last_name")) if p).strip()
	return name or details.get("email", "")


def summary(order: dict) -> dict:
	"""The fields a Web Order shows from its order, so a person can read it without the payload."""
	details = buyer(order)
	return {
		"store_order_number": str(order.get("number") or order.get("id") or ""),
		"store_status": str(order.get("status") or ""),
		"buyer_name": person_name(details),
		"buyer_email": details.get("email", ""),
		"buyer_company": details.get("company", ""),
		"order_total": float(money(order.get("total"))),
		"currency": str(order.get("currency") or "").upper(),
		"fulfillment": fulfillment_method(order) or "",
		"order_date": str(order.get("date_created") or "")[:10] or None,
	}


# --- what a person must look at ------------------------------------------------------------


def unit_rate(line: dict) -> Decimal | None:
	"""The paid price of one unit, when the line total divides into whole cents; else None."""
	qty = money(line.get("quantity"))
	if qty <= 0:
		return None
	total = money(line.get("total"))
	rate = total / qty
	if rate != rate.quantize(Decimal("0.01")):
		return None
	return rate.quantize(Decimal("0.01"))


def review_reasons(order: dict, *, known_items, has_shipping_item: bool, has_tax_account: bool) -> list[str]:
	"""Why this paid order cannot be recorded without a person, in plain sentences; [] when it can.

	``known_items`` is the set of SKUs that are enabled, sellable ERPNext Items.
	"""
	reasons = []
	if str(order.get("currency") or "").upper() != "USD":
		reasons.append(f"The order is in {order.get('currency') or 'an unknown currency'}, not USD.")
	if not is_stripe(order):
		reasons.append(
			f"It was paid with \"{order.get('payment_method_title') or order.get('payment_method') or 'nothing'}\", "
			"not the Stripe checkout, so there is no Stripe payment to record."
		)
	elif not payment_intent_id(order):
		reasons.append("The order carries no Stripe payment reference (_stripe_intent_id).")
	if order.get("prices_include_tax"):
		reasons.append("The store entered prices including tax; the sync expects prices without tax.")
	if order.get("fee_lines"):
		reasons.append("The order has a fee line, which the sync does not record.")
	lines = order.get("line_items") or []
	if not lines:
		reasons.append("The order has no products on it.")
	for line in lines:
		sku = str(line.get("sku") or "").strip()
		label = line.get("name") or sku or "a product"
		if not sku:
			reasons.append(f'"{label}" has no SKU, so it cannot be matched to an ERPNext item.')
		elif sku not in known_items:
			reasons.append(f'SKU {sku} ("{label}") is not an enabled, sellable ERPNext item.')
		if unit_rate(line) is None:
			reasons.append(f'"{label}" does not come to a whole-cent price per unit.')
	if money(order.get("shipping_total")) > 0 and not has_shipping_item:
		reasons.append("The order charged shipping, but Web Store Settings names no shipping item.")
	if money(order.get("total_tax")) > 0 and not has_tax_account:
		reasons.append("The order charged sales tax, but Web Store Settings names no tax account.")
	return reasons


def customer_decision(*, email: str, company: str, matches, staff: bool) -> tuple[str, str | None]:
	"""``("create", None)`` or ``("review", reason)`` (commerce plan D6, as the operations manager narrowed it).

	``matches`` holds ``{"customer", "customer_type"}`` for each enabled Customer linked to a Contact
	with the buyer's email.

	**An email that matches is never used by itself** (the operations manager, 2026-11-30). Every checkout is a
	guest checkout, so the email is typed, not verified: a mistyped or borrowed address would file
	the order, its invoice and later its portal page on someone else's account. A match goes to a
	person, who links it with the Web Order's Use a Customer button. Only a buyer whose email is on
	no customer at all gets a new customer automatically.
	"""
	if not email:
		return "review", "The order has no email address to match a customer by."
	if staff:
		return "review", f"{email} belongs to a staff account. Link the order to the right customer."
	customers = {}
	for row in matches or ():
		customers[row["customer"]] = row.get("customer_type") or ""
	if company:
		return "review", (
			f'The buyer named a company, "{company}". Link the order to that company\'s customer '
			"or create a new one; a company is never matched by email alone."
		)
	if len(customers) > 1:
		return "review", f"{email} is on {len(customers)} customers. Pick the right one."
	if len(customers) == 1:
		customer, customer_type = next(iter(customers.items()))
		kind = "company customer" if customer_type == "Company" else "customer"
		return "review", (
			f"{email} is on the {kind} {customer}. The website does not verify emails, so confirm the "
			"order is theirs, then press Use a Customer."
		)
	return "create", None


# --- what to build -----------------------------------------------------------------------


def sales_order_lines(order: dict, shipping_item: str | None) -> list[dict]:
	"""``[{item_code, qty, rate, web_line}]``: each product at its paid unit price, then shipping."""
	out = []
	for line in order.get("line_items") or []:
		rate = unit_rate(line)
		out.append(
			{
				"item_code": str(line.get("sku") or "").strip(),
				"qty": float(money(line.get("quantity"))),
				"rate": float(rate if rate is not None else 0),
				"web_line": str(line.get("name") or ""),
			}
		)
	shipping = money(order.get("shipping_total"))
	if shipping > 0 and shipping_item:
		titles = ", ".join(str(s.get("method_title") or "") for s in order.get("shipping_lines") or [] if s)
		out.append({"item_code": shipping_item, "qty": 1.0, "rate": float(shipping), "web_line": titles})
	return out


def tax_row(order: dict, account: str | None) -> dict | None:
	"""One Actual tax row for what the store charged, or None when it charged no tax."""
	tax = money(order.get("total_tax"))
	if tax <= 0 or not account:
		return None
	labels = sorted(
		{str(t.get("label") or t.get("rate_code") or "") for t in order.get("tax_lines") or []} - {""}
	)
	label = ", ".join(labels) or "Sales tax"
	return {
		"charge_type": "Actual",
		"account_head": account,
		"description": f"{label} (charged at the website checkout)",
		"tax_amount": float(tax),
	}


def refund_reasons(order: dict) -> list[str]:
	"""A refund the store already shows on the order. Its total stays at the full amount (and so does
	Stripe's ``amount_received``), so recording it as it stands would book money given back."""
	refunded = sum(
		(abs(money(r.get("total"))) for r in order.get("refunds") or [] if isinstance(r, dict)), Decimal(0)
	)
	if refunded > 0:
		return [
			f"The store shows ${float(refunded):,.2f} refunded on this order. Record it by hand, with the refund."
		]
	return []


def payment_problems(pi: dict, order: dict, store_url: str, pi_id: str) -> list[str]:
	"""Why the Stripe PaymentIntent is not this order's payment; [] when it is.

	Every binding is required, not checked only when present: a PaymentIntent from the Stripe
	Dashboard, a Payment Link or ERPNext's own Pay pages carries no ``order_id`` or ``site_url``, and
	an order whose ``_stripe_intent_id`` was pointed at one (by a shop manager's mistake or a
	compromised WordPress account) must not be recorded as paid by it.
	"""
	pi = pi or {}
	problems = []
	if pi.get("object") != "payment_intent" or pi.get("id") != pi_id or not is_payment_intent_id(pi_id):
		problems.append("Stripe did not answer with the PaymentIntent the order names.")
	if pi.get("status") != "succeeded":
		problems.append(f"The Stripe payment is {pi.get('status') or 'missing'}, not succeeded.")
	if str(pi.get("currency") or "").lower() != "usd":
		problems.append("The Stripe payment is not in USD.")
	received = int(pi.get("amount_received") or 0)
	if received != cents(order.get("total")):
		problems.append(
			f"Stripe received ${received / 100:,.2f} but the order total is ${float(money(order.get('total'))):,.2f}."
		)
	metadata = pi.get("metadata") or {}
	number = str(order.get("number") or order.get("id") or "")
	if not metadata.get("order_id"):
		problems.append("The Stripe payment names no website order, so it is not this order's checkout.")
	elif str(metadata.get("order_id")) != number:
		problems.append(f"The Stripe payment belongs to order {metadata.get('order_id')}, not {number}.")
	if (
		not metadata.get("site_url")
		or not store_url
		or store_host(metadata.get("site_url")) != store_host(store_url)
	):
		problems.append("The Stripe payment was not made on this website.")
	charge = pi.get("latest_charge")
	if not isinstance(charge, dict):
		problems.append("Stripe did not return the charge, so refunds and disputes could not be checked.")
	else:
		if int(charge.get("amount_refunded") or 0) > 0 or charge.get("refunded"):
			problems.append(
				f"Stripe shows ${int(charge.get('amount_refunded') or 0) / 100:,.2f} already refunded on this charge."
			)
		if charge.get("disputed"):
			problems.append("The charge is disputed in Stripe.")
	return problems


def reuse_problems(
	pi_id: str, *, own_stripe_payment, other_web_orders, stripe_payments, payment_entries
) -> list[str]:
	"""Where else the PaymentIntent is already used; [] when only this web order uses it.

	``other_web_orders``: names of other Web Orders carrying it. ``stripe_payments``: Stripe Payment
	rows with it, as ``{name, sales_invoice, payment_entry}``. ``payment_entries``: live Payment
	Entries keyed on it. Only this order's own Stripe Payment row, and that row's own Payment Entry,
	are allowed: anything else means one charge would pay two things.
	"""
	problems = []
	for name in other_web_orders or ():
		problems.append(f"Stripe payment {pi_id} is already on web order {name}.")
	own_entry = None
	for row in stripe_payments or ():
		if own_stripe_payment and row.get("name") == own_stripe_payment:
			own_entry = row.get("payment_entry")
			continue
		problems.append(
			f"Stripe payment {pi_id} is already recorded as {row.get('name')}"
			f"{' for ' + row['sales_invoice'] if row.get('sales_invoice') else ''}."
		)
	for name in payment_entries or ():
		if own_entry and name == own_entry:
			continue
		problems.append(f"Stripe payment {pi_id} already has Payment Entry {name}.")
	return problems
