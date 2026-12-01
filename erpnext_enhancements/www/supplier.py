# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Web-page controller for the supplier's quote requests at ``/supplier`` (portals step S1).

**The filename matters.** Frappe imports a page's controller by the template's basename with
hyphens turned into underscores; ``supplier.html`` has none, so ``supplier.py`` is the plain name
(``scripts/check_www_controllers.py`` fails the build on a hyphen).

Three answers, as on ``/my-account``:

* **A guest** goes to ``/login?redirect-to=`` this page, query kept, where a supplier asks for a
  sign-in link.
* **Staff** (a System User) go to the Desk, where Requests for Quotation and Supplier Quotations
  live for them.
* **A Website User** sees the submitted Requests for Quotation sent to their Suppliers
  (``portals.supplier.list_requests``). ``?rfq=`` opens one with its answer form
  (``portals.supplier.request_detail``), and ``&supplier=`` says which of their Suppliers is
  answering when the request went to more than one of them. A request that is not theirs reads
  exactly like one that does not exist.

The form posts to ``portals.supplier.answer_request`` with the session's CSRF token, which only
reaches the template because this sets ``context.csrf_token``.
"""

from urllib.parse import quote, urlencode

import frappe

from erpnext_enhancements.portals import supplier as supplier_portal

no_cache = 1


def _arg(name):
	value = frappe.form_dict.get(name)
	return value.strip() if isinstance(value, str) else ""


def get_context(context):
	user = frappe.session.user
	rfq = _arg("rfq")
	supplier = _arg("supplier")
	if user == "Guest":
		query = {key: value for key, value in (("rfq", rfq), ("supplier", supplier)) if value}
		path = supplier_portal.PAGE + ("?" + urlencode(query) if query else "")
		frappe.local.flags.redirect_location = "/login?redirect-to=" + quote(path, safe="")
		raise frappe.Redirect
	if frappe.get_cached_value("User", user, "user_type") != "Website User":
		frappe.local.flags.redirect_location = "/desk"
		raise frappe.Redirect

	from erpnext_enhancements.stripe_payments.core.api import get_portal_customers

	context.no_cache = 1
	context.show_sidebar = False
	context.csrf_token = frappe.sessions.get_csrf_token()
	context.suppliers = supplier_portal.portal_suppliers(user)
	# The nav bar offers My Account too when the same sign-in is also a customer's.
	context.portal_also_customer = bool(get_portal_customers(user))
	context.limits = frappe._dict(
		note=supplier_portal.MAX_NOTE,
		reference=supplier_portal.MAX_REFERENCE,
		lead_days=supplier_portal.MAX_LEAD_DAYS,
	)
	context.detail = None
	context.not_found = False
	context.requests = []
	context.requests_more = False
	if rfq:
		context.detail = supplier_portal.request_detail(rfq, supplier or None, user)
		context.not_found = context.detail is None
	else:
		context.requests, context.requests_more = supplier_portal.list_requests(user)
	return context
