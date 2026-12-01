# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Web-page controller for the customer's account home at ``/my-account`` (portals, step 1).

**The filename matters.** Frappe imports a page's controller by the template's basename with
hyphens turned into underscores, so ``my-account.html`` needs ``my_account.py``
(``scripts/check_www_controllers.py`` fails the build on a hyphen).

This is the portal home: Portal Settings ``default_portal_home`` points here, so a customer who
signs in with an emailed link lands here, and so does anyone who opens ``/``. Three answers:

* **A guest** goes to ``/login?redirect-to=/my-account``, where customers ask for a sign-in link.
* **Staff** (a System User) go to the Desk. ``/`` resolves to the portal home for every user, so
  without this a staff member opening the site's root would land on a customer page.
* **A Website User** sees their own invoices, orders, visit reports and rentals
  (``portals.customer.account_context``, which scopes everything to their Customers). An account
  linked to no Customer yet gets a page that says so and how to reach us, unless its Contact is
  linked to a Supplier: then it goes on to ``/supplier`` (portals step S1), and an account that is
  both gets a Quote Requests link here and in the nav bar.

Read-only, with no form and no script, so there is nothing here to post to.
"""

import frappe

from erpnext_enhancements.portals import customer, supplier

no_cache = 1


def get_context(context):
	user = frappe.session.user
	if user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/my-account"
		raise frappe.Redirect
	if frappe.get_cached_value("User", user, "user_type") != "Website User":
		frappe.local.flags.redirect_location = "/desk"
		raise frappe.Redirect

	context.no_cache = 1
	context.show_sidebar = False
	context.account = customer.account_context(user)
	# portals step S1: a supplier's contact signs in here too (this is the portal home). With no
	# customer behind the account, the supplier page is the whole of it.
	context.portal_also_supplier = bool(supplier.portal_suppliers(user))
	if context.portal_also_supplier and not context.account.customers:
		frappe.local.flags.redirect_location = supplier.PAGE
		raise frappe.Redirect
	return context
