# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Portal Settings for the customer and supplier portals (portals, step 1).

Two changes, made once by ``patches/portal_home_and_stock_menu_off.py``:

1. **The portal home becomes ``/my-account``.** In frappe 16.61.0 an emailed sign-in link ends in
   ``redirect_post_login``, which sends a Website User to ``get_home_page()``: a home page set on
   one of the user's Roles, else Portal Settings ``default_portal_home``. Production's is ``/desk``,
   which refuses Website Users, so a customer who signs in by email link lands on "not permitted"
   (commerce plan D21). A Role home page is not the fix: staff hold the Customer role, and frappe
   reads role home pages for System Users too. ``/`` on the website also resolves to
   ``get_home_page()`` for every user, staff included, so ``/my-account`` sends a System User on
   to the Desk.

   Only a home that still points at the Desk (``/desk``, ``desk``, ``/app``, ``app``) or is blank is
   changed: any other value was chosen by someone, and is printed and left alone.

2. **ERPNext's stock portal menu rows are unticked.** Customers and suppliers use this app's pages.
   The rows are kept, only disabled, so ERPNext's ``sync_menu`` (which adds missing routes and never
   touches ``enabled``) has nothing to re-add. Unticking a row hides it from the menu and closes
   nothing; ``route_guard.StockPortalRouteGuard`` closes the pages themselves.

Never raises: a patch that raises aborts ``bench migrate``, which on this repository is the deploy.
"""

import frappe

from erpnext_enhancements.portals.route_guard import PORTAL_HOME

#: Portal homes that point at the Desk, which refuses Website Users, or at nothing.
DESK_HOMES = ("", "desk", "app", "me")

#: ERPNext's standard portal menu routes for the Customer and Supplier roles (erpnext/hooks.py
#: ``standard_portal_menu_items`` at v16.61.0). Issues and Addresses are already off (v1.755.0).
STOCK_MENU_ROUTES = (
	"/project",
	"/quotations",
	"/orders",
	"/invoices",
	"/shipments",
	"/timesheets",
	"/material-requests",
	"/rfq",
	"/supplier-quotations",
	"/purchase-orders",
	"/purchase-invoices",
)


def apply_portal_settings():
	"""Point the portal home at ``/my-account`` and untick the stock menu rows. Never raises."""
	try:
		changed = False
		current = frappe.db.get_single_value("Portal Settings", "default_portal_home") or ""
		if current.strip("/ ").lower() in DESK_HOMES:
			frappe.db.set_single_value("Portal Settings", "default_portal_home", PORTAL_HOME)
			print(f"[erpnext_enhancements] portal home {current or '(blank)'!r} -> {PORTAL_HOME!r}")
			changed = True
		else:
			print(f"[erpnext_enhancements] portal home left at {current!r} (not the Desk)")

		rows = frappe.get_all(
			"Portal Menu Item",
			filters={"parent": "Portal Settings", "route": ("in", STOCK_MENU_ROUTES), "enabled": 1},
			fields=["name", "route"],
		)
		for row in rows:
			frappe.db.set_value("Portal Menu Item", row.name, "enabled", 0, update_modified=False)
			print(f"[erpnext_enhancements] disabled the stock portal menu row for {row.route}")
			changed = True

		if changed:
			frappe.clear_document_cache("Portal Settings", "Portal Settings")
			# get_home_page() is cached per user in the redis hash "home_page".
			frappe.cache.delete_key("home_page")
			from frappe.website.utils import clear_cache

			clear_cache()
	except Exception:
		frappe.log_error(title="Portal settings not applied", message=frappe.get_traceback())
