# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Endpoints of the web store sync.

``woocommerce_webhook`` is the store's delivery URL (guest, POST, signature-checked in
``webhook.handle``). The rest back the Web Order form's buttons and the settings page, are POST
only, and check permission on the record they act on: a whitelisted function is reachable by any
signed-in user, so frappe applies no permission for us.

None of them processes an order inside the request. They queue it, because processing calls the
store and Stripe and runs as Administrator, which must never happen in a web request
(``frappe.set_user`` replaces the caller's session).
"""

from __future__ import annotations

import frappe
from frappe import _

from erpnext_enhancements.web_store import rules
from erpnext_enhancements.web_store.orders import WO, create_customer, enqueue_process


@frappe.whitelist(allow_guest=True, methods=["POST"])
def woocommerce_webhook(**kwargs):
	"""WooCommerce order webhook. ``kwargs`` absorbs the body frappe also parses into form_dict."""
	from erpnext_enhancements.web_store.webhook import handle

	return handle()


def _writable_order(name):
	doc = frappe.get_doc(WO, name)
	if not frappe.has_permission(WO, "write", doc):
		frappe.throw(_("You can't change web orders."), frappe.PermissionError)
	return doc


@frappe.whitelist(methods=["POST"])
def process_now(web_order: str):
	"""Queue the order again now: the Retry button. Resets the attempt count.

	Works on every status but Done, Ignored included, so a person can take back an Ignore.
	"""
	doc = _writable_order(web_order)
	if doc.status == rules.DONE:
		frappe.throw(_("This web order is already recorded."))
	status = rules.RECEIVED if doc.status in (rules.ERROR, rules.IGNORED, rules.NOT_PAID) else doc.status
	doc.db_set({"attempts": 0, "status": status})
	frappe.db.commit()
	enqueue_process(doc.name, force=True)
	return {"queued": True}


@frappe.whitelist(methods=["POST"])
def use_customer(web_order: str, customer: str):
	"""Record the order against a Customer a person picked, then continue."""
	doc = _writable_order(web_order)
	if doc.sales_order:
		frappe.throw(_("The Sales Order is already made; the customer can't change here."))
	if not frappe.has_permission("Customer", "read", customer):
		frappe.throw(_("You can't open that customer."), frappe.PermissionError)
	doc.db_set({"customer": customer, "status": rules.RECEIVED, "review_reason": None, "attempts": 0})
	doc.add_comment("Comment", _("Customer set to {0} by {1}.").format(customer, frappe.session.user))
	frappe.db.commit()
	enqueue_process(doc.name, force=True)
	return {"queued": True}


@frappe.whitelist(methods=["POST"])
def create_customer_from_order(web_order: str, as_company: int = 0):
	"""Make a new Customer from the order's buyer (or the company they named), then continue."""
	import json

	doc = _writable_order(web_order)
	if doc.sales_order or doc.customer:
		frappe.throw(_("This web order already has a customer."))
	if not frappe.has_permission("Customer", "create"):
		frappe.throw(_("You can't create customers."), frappe.PermissionError)
	from erpnext_enhancements.web_store.settings import get_settings

	order = json.loads(doc.payload or "{}")
	if not order:
		frappe.throw(_("The order has not been read from the store yet. Press Retry first."))
	customer = create_customer(order, get_settings(), as_company=bool(int(as_company or 0)))
	doc.db_set({"customer": customer, "status": rules.RECEIVED, "review_reason": None, "attempts": 0})
	doc.add_comment("Comment", _("New customer {0} created by {1}.").format(customer, frappe.session.user))
	frappe.db.commit()
	enqueue_process(doc.name, force=True)
	return {"customer": customer, "queued": True}


@frappe.whitelist(methods=["POST"])
def ignore_order(web_order: str, reason: str):
	"""Mark an order as not to be recorded (a test, a duplicate). Only before a Sales Order exists."""
	doc = _writable_order(web_order)
	if doc.sales_order:
		frappe.throw(_("A Sales Order exists for this web order. Cancel it in ERPNext instead."))
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why the order is ignored."))
	doc.db_set({"status": rules.IGNORED, "review_reason": reason[:500]})
	doc.add_comment("Comment", _("Ignored by {0}: {1}").format(frappe.session.user, reason[:500]))
	return {"status": rules.IGNORED}


@frappe.whitelist(methods=["POST"])
def test_connection():
	"""Settings page button: read one order from the store with the saved key."""
	frappe.only_for("System Manager")
	from erpnext_enhancements.web_store import client
	from erpnext_enhancements.web_store.settings import get_settings

	try:
		return client.check_connection(get_settings())
	except client.WooCommerceError as exc:
		return {"ok": False, "message": str(exc)}
