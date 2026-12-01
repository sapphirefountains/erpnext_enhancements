# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Send portal accounts from ERPNext's stock portal pages to this app's own (portals, step 1).

Customers and suppliers use this app's portal pages, which share one ownership rule
(``stripe_payments.core.api.get_portal_customers`` and its supplier twin) and one look. ERPNext's
stock portal pages do not fit: they find a user's records through ``Customer.portal_users`` /
``Supplier.portal_users`` rather than Contact links, they were built for other kinds of portal
users, and some show more than a customer or supplier should see (commerce plan section 6.5,
read at erpnext v16.52.1 and re-read at v16.61.0).

**Unticking a Portal Settings menu row does not close its page.** The menu only drives the sidebar;
``/orders``, ``/project`` and the rest still render for anyone who types the address. So the
first portal build does both: a patch unticks the stock rows, and this guard answers every one of
those pages for a portal account with a redirect to the portal home (``/my-account``).

**What it matches.** frappe hands a ``page_renderer`` the *endpoint*: the path after
``website_route_rules`` have rewritten it (``/orders`` is ``Sales Order``, ``/orders/X`` is ``order``,
``/rfq/X`` is ``rfq``). Matching the endpoint rather than the typed address also covers the routes
that need no rule: frappe's list renderer serves ``/Sales Order`` for any DocType with a portal list,
and its print-view renderer serves ``/Sales Invoice/<name>``. So the first segment of the endpoint is
compared, letter case, hyphens and underscores folded, with :data:`GUARDED`.

**Who it applies to.** Website Users only, the kind of account an emailed sign-in link can open.
Staff keep every page (the Desk prints through ``/printview``). A guest is left to frappe: the stock
list pages already ask a guest to sign in. ``/printview`` with a ``key`` is how a document shared by an
emailed link opens; frappe checks the key against that one document, so it passes for everyone,
signed in or not (:func:`keyed_print`).

**What it leaves to others.** ERPNext's ``tasks``, ``issues`` and ``addresses`` web forms are kept
unpublished and their routes answer Not Found (``setup/stock_web_forms.py``); those routes are not
listed here, so the two guards never compete for a path.

frappe builds every hooked renderer for every website request and asks ``can_render`` before its own
renderers, so construction is cheap and ``can_render`` never raises: a failure leaves the request to
frappe, which is what happened before this existed.
"""

import frappe

#: Where a portal account is sent. The page itself sends staff to the Desk and a guest to sign in.
PORTAL_HOME = "/my-account"

#: Endpoint first segments, folded by :func:`fold`. Three kinds:
GUARDED = frozenset(
	{
		# DocTypes with an ERPNext portal list (frappe's list renderer) or print view.
		"sales order",
		"sales invoice",
		"quotation",
		"delivery note",
		"supplier quotation",
		"purchase order",
		"purchase invoice",
		"request for quotation",
		"material request",
		"timesheet",
		"project",
		"bom",
		# ERPNext's portal pages (erpnext/templates/pages).
		"order",
		"rfq",
		"projects",
		"material request info",
		"task info",
		"timelog info",
		# frappe's general pages that list or print any DocType a portal role can reach, and the
		# portal index that links the stock menu.
		"printview",
		"printpreview",
		"list",
		"portal",
	}
)


def fold(segment):
	"""``"Sales-Order"``, ``"sales_order"`` and ``"Sales Order"`` all fold to ``"sales order"``."""
	return " ".join((segment or "").replace("-", " ").replace("_", " ").lower().split())


def guarded_endpoint(endpoint):
	"""True when the first segment of ``endpoint`` is one of ERPNext's stock portal pages."""
	first = (endpoint or "").strip("/ ").split("/", 1)[0]
	return bool(first) and fold(first) in GUARDED


def keyed_print(endpoint):
	"""True for ``/printview`` with a ``key``: a document shared by an emailed link, which opens for its
	key alone. frappe checks the key against that one document, so a signed-in portal account opening
	the link it was sent is let through rather than sent to its account."""
	first = (endpoint or "").strip("/ ").split("/", 1)[0]
	return fold(first) == "printview" and bool((frappe.form_dict or {}).get("key"))


def is_portal_account(user=None):
	"""True for a signed-in Website User. Staff and guests are never redirected here."""
	user = user or frappe.session.user
	if not user or user in ("Guest", "Administrator"):
		return False
	return frappe.get_cached_value("User", user, "user_type") == "Website User"


class StockPortalRouteGuard:
	"""``page_renderer`` hook: a portal account on a stock portal page is sent to the portal home."""

	def __init__(self, path=None, http_status_code=None):
		self.path = (path or "").strip("/ ")
		self.http_status_code = http_status_code

	def can_render(self):
		try:
			return guarded_endpoint(self.path) and not keyed_print(self.path) and is_portal_account()
		except Exception:
			return False

	def render(self):
		from frappe.website.utils import build_response

		# 302 and no-store: the same address answers staff with the page itself, so neither the
		# browser nor anything between may keep this answer.
		return build_response(
			self.path,
			"",
			302,
			{"Location": PORTAL_HOME, "Cache-Control": "no-store"},
		)
