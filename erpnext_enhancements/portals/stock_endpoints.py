# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""ERPNext's own supplier-portal endpoints refuse portal accounts (portals step S1).

ERPNext v16.61.0 ships two POST endpoints behind its stock supplier pages. ``route_guard`` closes
the pages to portal accounts, but an endpoint is not a page: anyone signed in can still post to it
by name. Suppliers answer requests on this app's ``/supplier`` page instead
(``portals.supplier.answer_request``), so both are refused for a portal account (a Website User):

* ``make_purchase_invoice_from_portal`` saves a draft **Purchase Invoice** from one of the
  supplier's Purchase Orders. A supplier has no business drafting Sapphire's bills.
* ``create_supplier_quotation`` saves a draft Supplier Quotation from the request body. Our
  ``answer_request`` replaces it, with an explicit field allowlist and the price fields cleared.

Both find the supplier through ``Supplier.portal_users``, which this app never fills. ERPNext's own
RFQ email can still add such a row (when someone ticks a supplier row's "Send Email" box), so the
refusal does not rest on nobody ticking it.

Staff are untouched: each wrapper calls ERPNext's function unchanged for anyone who is not a portal
account, with the same signature and HTTP method.

**The originals are sealed** (:func:`seal_originals`, ``before_request``). An override matches a
dotted NAME; frappe's whitelist matches the function OBJECT, so the original stays callable under
any other dotted name that reaches it. Taking the function off the whitelist while it is
overridden closes every such alias; the canonical name resolves to the wrapper here. The same
mechanism as ``portal_login.seal_original``.
"""

import frappe
from frappe import _

from erpnext_enhancements.portals.route_guard import is_portal_account

PURCHASE_INVOICE_FROM_PORTAL = (
	"erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice_from_portal"
)
SUPPLIER_QUOTATION_FROM_PORTAL = (
	"erpnext.buying.doctype.request_for_quotation.request_for_quotation.create_supplier_quotation"
)
ORIGINALS = (PURCHASE_INVOICE_FROM_PORTAL, SUPPLIER_QUOTATION_FROM_PORTAL)

_SEALED = set()
_seal_failure_logged = False


def _refuse_portal_accounts():
	if is_portal_account(frappe.session.user):
		frappe.throw(_("Not permitted."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def make_purchase_invoice_from_portal(purchase_order_name):
	"""ERPNext's, unchanged, for anyone but a portal account."""
	_refuse_portal_accounts()
	return frappe.get_attr(PURCHASE_INVOICE_FROM_PORTAL)(purchase_order_name)


@frappe.whitelist(methods=["POST"])
def create_supplier_quotation(doc):
	"""ERPNext's, unchanged, for anyone but a portal account."""
	_refuse_portal_accounts()
	return frappe.get_attr(SUPPLIER_QUOTATION_FROM_PORTAL)(doc)


def seal_originals():
	"""``before_request``: take ERPNext's originals off the whitelist while they are overridden.

	Each goes back on when its override is gone. Never raises: a before_request hook that raises
	fails every request on the site, so a failure is logged once per process and the alias stays
	callable, which is ERPNext's stock behaviour.
	"""
	global _seal_failure_logged
	for name in ORIGINALS:
		try:
			fn = frappe.get_attr(name)
			if frappe.override_whitelisted_method(name) != name:
				if fn in frappe.whitelisted:
					frappe.whitelisted.discard(fn)
					_SEALED.add(fn)
			elif fn in _SEALED:
				frappe.whitelisted.add(fn)
				_SEALED.discard(fn)
		except Exception:
			if not _seal_failure_logged:
				_seal_failure_logged = True
				try:
					frappe.log_error(
						title="Supplier portal: sealing ERPNext's portal endpoints failed",
						message=frappe.get_traceback(),
						defer_insert=True,
					)
				except Exception:
					pass
