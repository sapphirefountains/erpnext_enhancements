# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Turn a paid WooCommerce order into ERPNext's record of the sale (commerce plan option A).

A Web Order row exists for every store order the sync has seen (:func:`ingest`). Processing
(:func:`process`) walks it through fixed steps, each of which checks for its own result before it
creates anything, and records how far it got on the row:

1. read the order fresh from the store;
2. stop for a person when anything about it is off (``rules.review_reasons``);
3. check the Stripe PaymentIntent is this order's payment, before anything is created;
4. match or create the Customer, with Contact and Addresses (``rules.customer_decision``, D6);
5. a submitted Sales Order at the price the buyer paid (D4), carrying ``custom_web_order``;
6. its Sales Invoice, made at once (the E-Stop rule of 2026-11-18: invoiced at order);
7. a ``Stripe Payment`` row for the PaymentIntent, linked to the invoice, then the invoice is
   submitted and ``stripe_payments.core.reconcile.finalize_payment`` posts the Payment Entry into
   Stripe Clearing, allocated to the invoice.

Careful about, in the order the code meets them:

* **One run per order at a time.** A filelock keyed on the row serializes the webhook's job, the
  poll's and the sweep's. Under it, each step looks for what it would make (the Sales Order by
  ``custom_web_order``, a unique field; the invoice by its order; the Stripe Payment by the
  PaymentIntent) and adopts it. Running an order twice records it once.
* **The Stripe Payment row exists before the invoice is submitted.** Submitting a Sales Invoice
  runs autopay (``saved_methods.auto_charge_on_invoice_submit``), which charges an enrolled
  customer's saved card unless an active Stripe Payment already covers the invoice. With the row
  in place first, a web buyer who happens to be on autopay is never charged a second time, and the
  shared payment guard (``card_element.invoice_payment_block``) refuses every Pay link for it.
* **The payout stays balanced.** The store's charge lands in the same Stripe balance as every
  other. ``finalize_payment`` posts its Payment Entry into Stripe Clearing keyed on the
  PaymentIntent, so the payout Journal Entry that empties Clearing balances unchanged. Stripe's own
  ``payment_intent.succeeded`` webhook, which this module's row now lets the reconciler match, is a
  second route to the same entry and posts nothing twice.
* **The price the buyer paid wins.** Every line carries ``price_list_rate`` equal to its rate and
  the order sets ``ignore_pricing_rule``: ERPNext v16 otherwise re-prices a line from the price
  list and books the gap as an invented discount. If the Sales Order still does not total what
  Stripe charged, to the cent, it is not submitted and the order goes to a person.
* **The job runs as Administrator.** The webhook enqueues from a Guest session and the job inherits
  it; Guest cannot read the Items or submit anything. The switch happens here in the worker, never
  in a web request (``frappe.set_user`` there replaces the caller's session).
* **A failure is recorded, then retried by the sweep, five times.** The transaction is rolled back,
  the row gets the message (``error_snippet``, never a traceback with locals) and an attempt
  count, Accounts Managers are told on the first and the last failure, and the row waits for a
  person's Retry after the fifth.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import frappe
from frappe.utils import add_days, escape_html, getdate, now_datetime, nowdate

from erpnext_enhancements.web_store import client, rules
from erpnext_enhancements.web_store.settings import get_settings, is_enabled

WO = "Web Order"
QUEUE = "short"


# --- the row -----------------------------------------------------------------------------


def ingest(store_order_id, source: str, store_status: str | None = None) -> str:
	"""Make sure a Web Order row exists for a store order, commit it, and queue it if it needs work.

	Called by the webhook (as Guest) and the poll. Returns the row's name.
	"""
	name = rules.web_order_name(store_order_id)
	row = frappe.db.get_value(WO, name, ["status", "store_status"], as_dict=True)
	if not row:
		try:
			frappe.get_doc(
				{
					"doctype": WO,
					"store_order_id": int(store_order_id),
					"status": rules.RECEIVED,
					"source": source,
					"store_status": store_status or "",
				}
			).insert(ignore_permissions=True)
		except frappe.DuplicateEntryError:
			frappe.db.rollback()  # a simultaneous delivery inserted it first: same row
		frappe.db.commit()
		enqueue_process(name)
		return name

	if row.status == rules.DONE:
		if store_status in ("refunded", "cancelled") and row.store_status != store_status:
			_store_changed_after_done(name, store_status)
		return name
	if row.status in rules.RETRYABLE:
		enqueue_process(name)
	return name


def enqueue_process(name: str, force: bool = False):
	frappe.enqueue(
		"erpnext_enhancements.web_store.orders.process",
		queue=QUEUE,
		name=name,
		force=bool(force),
		job_id=f"web_store_order::{name}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def _store_changed_after_done(name, store_status):
	"""A recorded order turned refunded or canceled in the store. Refunds belong in ERPNext."""
	frappe.db.set_value(WO, name, "store_status", store_status, update_modified=False)
	doc = frappe.get_doc(WO, name)
	message = (
		f"WooCommerce now shows this order as {store_status}. Refunds are made in ERPNext: "
		"check the Stripe refund and the reversal against the invoice."
	)
	doc.add_comment("Comment", message)
	_notify(f"Web order {doc.store_order_number or name} is {store_status} in the store", message, name)
	frappe.db.commit()


# --- processing --------------------------------------------------------------------------


@contextmanager
def _as_administrator():
	"""Run the body as Administrator inside a background job, restoring the user after."""
	original = frappe.session.user
	if original != "Administrator":
		frappe.set_user("Administrator")
	try:
		yield
	finally:
		if original != "Administrator":
			frappe.set_user(original)


def process(name: str, force: bool = False):
	"""Background job: record one Web Order. Safe to run any number of times."""
	from frappe.utils.synchronization import filelock

	with _as_administrator():
		try:
			with filelock(f"web_store_order_{name}", timeout=60):
				_process(name, force=bool(force))
		except Exception as exc:
			_record_failure(name, exc)


def _process(name: str, force: bool):
	wo = frappe.get_doc(WO, name)
	if wo.status in (rules.DONE, rules.IGNORED):
		return
	if wo.status == rules.REVIEW and not force:
		return
	settings = get_settings()
	if not is_enabled(settings):
		return

	order = client.get_order(settings, wo.store_order_id)
	_record_order(wo, order)

	state = rules.order_state(order)
	if state == "waiting":
		_set(wo, status=rules.WAITING)
		return
	if state != "paid":
		if wo.sales_order:
			_needs_review(wo, [f"The store shows this order as {order.get('status')} after it was recorded."])
		else:
			_set(
				wo,
				status=rules.IGNORED,
				review_reason=f"The store shows it as {order.get('status')}; nothing was recorded.",
			)
		return

	_set(wo, status=rules.PROCESSING)
	if not wo.sales_order:
		reasons = rules.review_reasons(
			order,
			known_items=_sellable_items(order),
			has_shipping_item=bool(settings.get("shipping_item")),
			has_tax_account=bool(settings.get("tax_account")),
		)
		if reasons:
			_needs_review(wo, reasons)
			return

	pi = _verify_payment(wo, order, settings)
	if pi is None:
		return
	customer = wo.customer or _resolve_customer(wo, order, settings)
	if not customer:
		return
	sales_order = _ensure_sales_order(wo, order, settings, customer)
	if not sales_order:
		return
	invoice = _ensure_invoice(wo, sales_order)
	payment = _ensure_stripe_payment(wo, order, customer, invoice, pi)
	_submit(frappe.get_doc("Sales Invoice", invoice))
	frappe.db.commit()

	from erpnext_enhancements.stripe_payments.core.reconcile import finalize_payment

	payment_entry = finalize_payment(payment, pi)
	_set(
		wo,
		status=rules.DONE,
		payment_entry=payment_entry,
		processed_on=now_datetime(),
		review_reason=None,
		last_error=None,
	)


def _record_order(wo, order):
	values = rules.summary(order)
	values["payload"] = json.dumps(order, indent=1, sort_keys=True, default=str)
	wo.db_set(values)
	frappe.db.commit()


def _set(wo, **values):
	wo.db_set(values)
	frappe.db.commit()


def _needs_review(wo, reasons):
	first_time = wo.status != rules.REVIEW
	_set(wo, status=rules.REVIEW, review_reason="\n".join(reasons))
	if first_time:
		_notify(
			f"Web order {wo.store_order_number or wo.name} needs a person",
			"<br>".join(escape_html(r) for r in reasons),
			wo.name,
		)
		frappe.db.commit()


def _record_failure(name, exc):
	from erpnext_enhancements.stripe_payments.core.utils import error_snippet

	frappe.db.rollback()
	message = error_snippet(str(exc) or type(exc).__name__, 500)
	attempts = int(frappe.db.get_value(WO, name, "attempts") or 0) + 1
	frappe.db.set_value(
		WO,
		name,
		{
			"status": rules.ERROR,
			"attempts": attempts,
			"last_error": message,
			"last_attempt_on": now_datetime(),
		},
	)
	frappe.log_error(title=f"Web store: {name} could not be recorded", message=message)
	if attempts in (1, rules.MAX_ATTEMPTS):
		stop = (
			" It will not be tried again until someone presses Retry."
			if attempts >= rules.MAX_ATTEMPTS
			else ""
		)
		_notify(f"Web order {name} could not be recorded", escape_html(message) + stop, name)
	frappe.db.commit()


def _notify(subject, content, name):
	"""A Notification Log alert to every Accounts Manager. Never raises."""
	try:
		from erpnext_enhancements.stripe_payments.core.payouts import _accounts_managers

		for user in _accounts_managers():
			frappe.get_doc(
				{
					"doctype": "Notification Log",
					"subject": subject[:140],
					"email_content": content,
					"for_user": user,
					"type": "Alert",
					"document_type": WO,
					"document_name": name,
				}
			).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Web store: alert failed", message=frappe.get_traceback()[:2000])


# --- step 2: is every SKU a sellable item --------------------------------------------------


def _sellable_items(order) -> set:
	skus = sorted({str(line.get("sku") or "").strip() for line in order.get("line_items") or []} - {""})
	if not skus:
		return set()
	rows = frappe.get_all(
		"Item",
		filters={"name": ["in", skus], "disabled": 0, "is_sales_item": 1, "has_variants": 0},
		pluck="name",
	)
	return set(rows)


# --- step 3: the payment -----------------------------------------------------------------


def _verify_payment(wo, order, settings):
	from erpnext_enhancements.stripe_payments.core.client import retrieve_payment_intent

	pi_id = rules.payment_intent_id(order)
	if not pi_id:
		_needs_review(wo, ["The order carries no Stripe payment reference (_stripe_intent_id)."])
		return None
	pi = retrieve_payment_intent(pi_id)
	problems = rules.payment_problems(pi, order, settings.get("store_url"))
	if problems:
		_needs_review(wo, problems)
		return None
	if wo.stripe_payment_intent != pi_id:
		_set(wo, stripe_payment_intent=pi_id)
	return pi


# --- step 4: the customer ----------------------------------------------------------------


def _resolve_customer(wo, order, settings):
	details = rules.buyer(order)
	decision, value = rules.customer_decision(
		email=details.get("email", ""),
		company=details.get("company", ""),
		matches=_customers_for_email(details.get("email", "")),
		staff=_is_staff_email(details.get("email", "")),
	)
	if decision == "review":
		_needs_review(wo, [value])
		return None
	customer = value if decision == "use" else create_customer(order, settings)
	_set(wo, customer=customer)
	return customer


def _customers_for_email(email):
	if not email:
		return []
	return frappe.db.sql(
		"""
		select distinct dl.link_name as customer, c.customer_type
		from `tabContact` ct
		join `tabDynamic Link` dl
			on dl.parenttype = 'Contact' and dl.parent = ct.name and dl.link_doctype = 'Customer'
		join `tabCustomer` c on c.name = dl.link_name
		where ct.email_id = %(email)s
			or ct.name in (select ce.parent from `tabContact Email` ce where ce.email_id = %(email)s)
		""",
		{"email": email},
		as_dict=True,
	)


def _is_staff_email(email):
	if not email:
		return False
	return bool(frappe.db.exists("User", {"name": email, "user_type": "System User"})) or bool(
		frappe.db.exists("User", {"email": email, "user_type": "System User"})
	)


def create_customer(order, settings, as_company: bool = False) -> str:
	"""A new Customer for the buyer, with a Contact and the order's addresses. Returns its name.

	``as_company`` (a person's choice on the form, never the sync's) names it after the billing
	company and makes it a Company.
	"""
	details = rules.buyer(order)
	billing = order.get("billing") or {}
	company = details.get("company", "")
	as_company = bool(as_company and company)
	customer = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": company if as_company else rules.person_name(details),
			"customer_type": "Company" if as_company else "Individual",
			"customer_group": (
				settings.get("company_customer_group") if as_company else settings.get("customer_group")
			)
			or ("Commercial" if as_company else "Individual"),
			"territory": _territory(billing, settings),
		}
	)
	customer.flags.ignore_mandatory = True  # an industry is asked of commercial accounts on the Desk
	customer.insert(ignore_permissions=True)
	ensure_contact(customer.name, order)
	ensure_addresses(customer.name, order)
	return customer.name


def _territory(billing, settings):
	name = rules.territory_for(billing.get("state"), billing.get("country"))
	if name and frappe.db.exists("Territory", name):
		return name
	return settings.get("default_territory") or "All Territories"


def ensure_contact(customer, order) -> str | None:
	"""The Contact for the buyer's email on this Customer, made when there is none."""
	details = rules.buyer(order)
	email = details.get("email", "")
	if not email:
		return None
	found = frappe.db.sql(
		"""
		select ct.name from `tabContact` ct
		join `tabDynamic Link` dl
			on dl.parenttype = 'Contact' and dl.parent = ct.name
			and dl.link_doctype = 'Customer' and dl.link_name = %(customer)s
		where ct.email_id = %(email)s
			or ct.name in (select ce.parent from `tabContact Email` ce where ce.email_id = %(email)s)
		limit 1
		""",
		{"customer": customer, "email": email},
	)
	if found:
		return found[0][0]
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": details.get("first_name") or rules.person_name(details),
			"last_name": details.get("last_name") or "",
			"company_name": details.get("company") or "",
			"email_ids": [{"email_id": email, "is_primary": 1}],
			"phone_nos": (
				[{"phone": details["phone"], "is_primary_phone": 1, "is_primary_mobile_no": 1}]
				if details.get("phone")
				else []
			),
			"links": [{"link_doctype": "Customer", "link_name": customer}],
		}
	)
	contact.insert(ignore_permissions=True)
	return contact.name


def ensure_addresses(customer, order) -> dict:
	"""``{"billing": name, "shipping": name}`` for the order's addresses on this Customer.

	An address the Customer already has (same first line and ZIP) is reused. A failure to save one
	is a comment, not a failed order: the sale is still a sale without a tidy address book.
	"""
	out = {}
	shipping = order.get("shipping") or {}
	billing = order.get("billing") or {}
	for kind, data in (("billing", billing), ("shipping", shipping)):
		if not str(data.get("address_1") or "").strip():
			continue
		existing = _matching_address(customer, data)
		if existing:
			out[kind] = existing
			continue
		if kind == "shipping" and out.get("billing") and _same_place(billing, shipping):
			out[kind] = out["billing"]
			continue
		try:
			frappe.db.savepoint("web_store_address")
			address = frappe.get_doc(
				{
					"doctype": "Address",
					"address_title": frappe.db.get_value("Customer", customer, "customer_name") or customer,
					"address_type": "Billing" if kind == "billing" else "Shipping",
					"address_line1": data.get("address_1"),
					"address_line2": data.get("address_2") or "",
					"city": data.get("city") or "",
					"state": rules.state_name(data.get("state"), data.get("country")),
					"pincode": data.get("postcode") or "",
					"country": "United States"
					if str(data.get("country") or "").upper() == "US"
					else data.get("country"),
					"email_id": billing.get("email") or "",
					"phone": data.get("phone") or billing.get("phone") or "",
					"links": [{"link_doctype": "Customer", "link_name": customer}],
				}
			)
			address.insert(ignore_permissions=True)
			out[kind] = address.name
		except Exception as exc:
			frappe.db.rollback(save_point="web_store_address")
			frappe.get_doc("Customer", customer).add_comment(
				"Comment", f"The web store could not save the {kind} address from the order: {str(exc)[:200]}"
			)
	return out


def _same_place(a, b):
	keys = ("address_1", "address_2", "city", "state", "postcode", "country")
	return all(str(a.get(k) or "").strip().lower() == str(b.get(k) or "").strip().lower() for k in keys)


def _matching_address(customer, data):
	rows = frappe.db.sql(
		"""
		select a.name, a.address_line1, a.pincode from `tabAddress` a
		join `tabDynamic Link` dl
			on dl.parenttype = 'Address' and dl.parent = a.name
			and dl.link_doctype = 'Customer' and dl.link_name = %(customer)s
		where a.disabled = 0
		""",
		{"customer": customer},
		as_dict=True,
	)
	line = str(data.get("address_1") or "").strip().lower()
	zip_code = str(data.get("postcode") or "").strip()
	for row in rows:
		if (
			str(row.address_line1 or "").strip().lower() == line
			and str(row.pincode or "").strip() == zip_code
		):
			return row.name
	return None


# --- step 5: the Sales Order -------------------------------------------------------------


def _ensure_sales_order(wo, order, settings, customer):
	if wo.sales_order and frappe.db.get_value("Sales Order", wo.sales_order, "docstatus") == 1:
		return wo.sales_order
	existing = None
	if frappe.db.has_column("Sales Order", "custom_web_order"):
		existing = frappe.db.get_value(
			"Sales Order",
			{"custom_web_order": wo.name, "docstatus": ["<", 2]},
			["name", "docstatus"],
			as_dict=True,
		)
	if existing:
		so = frappe.get_doc("Sales Order", existing.name)
		_submit(so)
		_set(wo, sales_order=so.name)
		return so.name

	so = build_sales_order(wo, order, settings, customer)
	so.insert(ignore_permissions=True)
	if not rules.totals_match(so.grand_total, order.get("total")):
		frappe.db.rollback()
		_needs_review(
			wo,
			[
				f"ERPNext's Sales Order would total ${so.grand_total:,.2f} but the store charged "
				f"${float(rules.money(order.get('total'))):,.2f}. Check the prices, shipping and tax."
			],
		)
		return None
	_submit(so)
	_set(wo, sales_order=so.name)
	return so.name


def build_sales_order(wo, order, settings, customer):
	"""An unsaved Sales Order for the order, at the price the buyer paid."""
	order_date = getdate(str(order.get("date_created") or "")[:10] or nowdate())
	delivery = add_days(order_date, int(settings.get("delivery_days") or 7))
	addresses = ensure_addresses(customer, order)
	contact = ensure_contact(customer, order)
	so = frappe.new_doc("Sales Order")
	so.customer = customer
	so.company = settings.get("company") or frappe.defaults.get_global_default("company")
	so.order_type = "Sales"
	so.transaction_date = order_date
	so.delivery_date = delivery
	so.currency = "USD"
	if settings.get("price_list"):
		so.selling_price_list = settings.get("price_list")
	so.ignore_pricing_rule = 1
	so.disable_rounded_total = 1
	so.po_no = f"Web order {wo.store_order_number or wo.store_order_id}"
	so.po_date = order_date
	if addresses.get("billing"):
		so.customer_address = addresses["billing"]
	if addresses.get("shipping"):
		so.shipping_address_name = addresses["shipping"]
	if contact:
		so.contact_person = contact
		so.contact_email = rules.buyer(order).get("email")
	if frappe.db.has_column("Sales Order", "custom_web_order"):
		so.custom_web_order = wo.name
	method = rules.fulfillment_method(order)
	if method and frappe.db.has_column("Sales Order", "custom_fulfillment_method"):
		so.custom_fulfillment_method = method
	if int(settings.get("reserve_stock") or 0) and int(
		frappe.db.get_single_value("Stock Settings", "enable_stock_reservation") or 0
	):
		so.reserve_stock = 1
	for line in rules.sales_order_lines(order, settings.get("shipping_item")):
		row = {
			"item_code": line["item_code"],
			"qty": line["qty"],
			"rate": line["rate"],
			"price_list_rate": line["rate"],
			"delivery_date": delivery,
		}
		if settings.get("warehouse") and line["item_code"] != settings.get("shipping_item"):
			row["warehouse"] = settings.get("warehouse")
		so.append("items", row)
	tax = rules.tax_row(order, settings.get("tax_account"))
	if tax:
		so.append("taxes", tax)
	so.flags.ignore_permissions = True
	return so


def _submit(doc):
	if doc.docstatus == 0:
		doc.flags.ignore_permissions = True
		doc.submit()


# --- step 6: the invoice -----------------------------------------------------------------


def _ensure_invoice(wo, sales_order):
	if wo.sales_invoice and frappe.db.get_value("Sales Invoice", wo.sales_invoice, "docstatus") in (0, 1):
		return wo.sales_invoice
	found = frappe.db.sql(
		"""
		select distinct si.name from `tabSales Invoice` si
		join `tabSales Invoice Item` sii on sii.parent = si.name
		where sii.sales_order = %s and si.docstatus < 2 and si.is_return = 0
		""",
		sales_order,
	)
	if found:
		_set(wo, sales_invoice=found[0][0])
		return found[0][0]

	from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

	invoice = make_sales_invoice(sales_order)
	invoice.disable_rounded_total = 1
	invoice.flags.ignore_permissions = True
	invoice.insert()
	so_total = frappe.db.get_value("Sales Order", sales_order, "grand_total")
	if not rules.totals_match(invoice.grand_total, so_total):
		raise ValueError(
			f"The invoice for {sales_order} totals {invoice.grand_total} against the order's {so_total}."
		)
	_set(wo, sales_invoice=invoice.name)
	return invoice.name


# --- step 7: the Stripe payment ----------------------------------------------------------


def _ensure_stripe_payment(wo, order, customer, invoice, pi):
	pi_id = pi.get("id")
	existing = frappe.db.get_value(
		"Stripe Payment", {"stripe_payment_intent": pi_id}, ["name", "sales_invoice"], as_dict=True
	)
	if existing:
		if existing.sales_invoice and existing.sales_invoice != invoice:
			raise ValueError(
				f"PaymentIntent {pi_id} is already recorded against {existing.sales_invoice}, not {invoice}."
			)
		_set(wo, stripe_payment=existing.name)
		return frappe.get_doc("Stripe Payment", existing.name)

	latest = pi.get("latest_charge")
	charge_id = latest.get("id") if isinstance(latest, dict) else latest
	payment = frappe.get_doc(
		{
			"doctype": "Stripe Payment",
			"customer": customer,
			"sales_invoice": invoice,
			"amount": float(rules.money(order.get("total"))),
			"currency": "USD",
			"status": "Processing",
			"channel": "Web Store",
			"description": f"Website order {wo.store_order_number or wo.store_order_id} ({wo.name})",
			"stripe_payment_intent": pi_id,
			"stripe_charge_id": charge_id,
		}
	)
	payment.insert(ignore_permissions=True)
	_set(wo, stripe_payment=payment.name)
	return payment
