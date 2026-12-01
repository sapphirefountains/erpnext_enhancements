# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""ERPNext's own supplier-portal doors are shut to portal accounts (portals step S1).

A supplier sees and answers Requests for Quotation only on this app's ``/supplier`` page, through a
Portal Access Grant for that Supplier (``portals.parties``). ERPNext v16.61.0 has its own way in,
decided by ``Supplier.portal_users`` rows, and three things here keep it shut.

**1. ERPNext's RFQ email is off** (:func:`refuse_erpnext_supplier_emails`, :func:`send_supplier_emails`).
Ticking a supplier row's "Send Email" box, or pressing "Send Supplier Emails", makes ERPNext create a
Website User with a set-your-password email and add a ``Supplier.portal_users`` row past
validation, so ``parties.refuse_new_portal_users`` never sees it. That account would reach its
supplier's documents through ERPNext's own pages with no grant and nobody's decision, and while the
row exists ``invite.second_door_open`` refuses every invite. So a Request for
Quotation with "Send Email" ticked on any row is refused on save, with a message pointing at Invite
to supplier portal, and "Send Supplier Emails" is refused for everyone. Our "new request" email
(``supplier.notify_new_request``) replaces it.

**2. ERPNext's website permission refuses everyone but staff on Supplier Quotation, Purchase Order
and Purchase Invoice** (:func:`deny_portal_accounts`, a ``has_website_permission`` hook). frappe ANDs
every hook for a doctype (``frappe.has_website_permission``, v16.61.0), so this one returning False
for a Website User or a guest closes ERPNext's print view and PDF for those documents whatever its
own hook says; for staff it returns True and ERPNext's hook decides as before. Our pages never use
it.

**3. ERPNext's portal POST endpoints refuse portal accounts.** ``route_guard`` closes the stock
pages, but an endpoint is not a page: anyone signed in can still post to it by name. Suppliers answer
requests on ``/supplier`` (``portals.supplier.answer_request``), so both are refused for a portal
account (a Website User):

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
SEND_SUPPLIER_EMAILS = (
	"erpnext.buying.doctype.request_for_quotation.request_for_quotation.send_supplier_emails"
)
ORIGINALS = (PURCHASE_INVOICE_FROM_PORTAL, SUPPLIER_QUOTATION_FROM_PORTAL, SEND_SUPPLIER_EMAILS)

#: Doctypes whose ERPNext website permission a portal account never passes (has_website_permission).
#: Each already has ERPNext's own hook, so ANDing ours can only take access away.
WEBSITE_PERMISSION_DOCTYPES = ("Supplier Quotation", "Purchase Order", "Purchase Invoice")

ERPNEXT_EMAIL_OFF = (
	"ERPNext's own supplier email is off here, because it makes the supplier a password account. "
	"Invite the supplier's contact with Portal > Invite to supplier portal instead; their portal "
	"account gets our email when you submit the request."
)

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


@frappe.whitelist(methods=["POST"])
def send_supplier_emails(rfq_name):
	"""ERPNext's "Send Supplier Emails", refused for everyone (see 1 above)."""
	frappe.throw(_(ERPNEXT_EMAIL_OFF))


def refuse_erpnext_supplier_emails(doc, method=None):
	"""Request for Quotation ``validate``: no supplier row may have "Send Email" ticked (see 1 above).

	The box defaults to unticked (a Property Setter), so this only meets somebody who ticked it, or a
	draft saved before the default changed.
	"""
	rows = [
		str(row.get("idx") or n)
		for n, row in enumerate(doc.get("suppliers") or [], start=1)
		if row.get("send_email")
	]
	if rows:
		frappe.throw(_("Supplier row {0}: {1}").format(", ".join(rows), _(ERPNEXT_EMAIL_OFF)))


def deny_portal_accounts(doc=None, ptype=None, user=None, verbose=False):
	"""``has_website_permission`` hook: True only for staff (``parties.is_staff``), as C1's
	``no_stock_website_read``; ERPNext's own hook then decides for them (see 2 above).

	A portal account and a guest both answer False, so a doctype added to the hook by mistake fails
	closed rather than opening its print view to a guest. Fails closed on any error too.
	"""
	try:
		from erpnext_enhancements.portals.parties import is_staff

		return is_staff(user or frappe.session.user)
	except Exception:
		return False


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
