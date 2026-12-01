# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Which Contacts may tie a portal account to a Customer, and who may write them (portals, v1.863.0).

Every customer page in this app answers "whose records" the same way: the signed-in user's Contact
(``Contact.user``, else a Contact carrying the user's email), then that Contact's Customer links.
That is only as good as the Contacts it reads. On production the ``All`` role, which every Website
User holds, has a Custom DocPerm granting **create** and owner-only write on Contact and Address,
and frappe's own Contact permission hook allows a Contact with no account link. So, before this, a
portal account could create a Contact naming itself as ``user`` with a link to any Customer, and
every portal page would then show it that customer's invoices, orders, visits and rentals.
Customer names come from a series, so they are easy to guess.

Two layers close it:

1. **Portal accounts never write a Contact or an Address** (:func:`has_permission`, the
   ``has_permission`` hook, and :func:`refuse_portal_writes`, a ``validate`` hook). A Website User,
   or a guest, is refused create, write, delete, submit, cancel, amend and share. Reading is left to
   the existing rules. Framework and app flows that make a customer's Contact on their behalf (an
   events agreement's signer, the web store's buyer, frappe's own User-to-Contact sync, staff
   invites) all save with ``ignore_permissions`` and are not affected; the validate hook steps aside
   for exactly that flag.
2. **Only Contacts that staff or the system made count** (:func:`contacts_for_user`). A Contact
   owned by a Website User is ignored whatever it links to. ``Guest`` and ``Administrator`` count as
   the system: an events agreement signed through its emailed link makes the signer's Contact while
   the session is Guest, with ``ignore_permissions``. The rule reads ``owner`` and not
   ``modified_by``: frappe's User-to-Contact sync saves the person's own Contact as them whenever
   they edit their profile, and that must not cost them their account. Since layer 1 a portal
   account cannot write any Contact through a permission-checked path at all.

Layer 2 is what every resolver calls: ``stripe_payments.core.api.get_portal_customers`` (the
customer pages, ``/pay``, ``/rentals``), ``sapphire_maintenance.permissions._customers_for_user``,
and the training resolvers. Production on 2026-12-01 had three enabled Website Users (the
mailbox accounts), none of which owned or had modified any Contact or Address.

**ERPNext's second door.** ERPNext's stock portal decides access through ``Customer.portal_users``
and ``Supplier.portal_users`` rows, which this app never fills. :func:`refuse_new_portal_users`
refuses a save that adds one, so the stock print, list and payment-request endpoints that read
those rows have nothing to read. ERPNext's RFQ flow adds Supplier rows with ``ignore_validate``,
past any validate hook, which is why the invite precheck also refuses while any row exists
(``portals.invite``).
"""

import frappe
from frappe import _

#: Accounts that act for the system, never for a portal user.
SYSTEM_OWNERS = frozenset({"Administrator", "Guest"})

#: What a portal account may never do to a Contact or an Address.
DENIED = frozenset({"create", "write", "delete", "submit", "cancel", "amend", "share"})


def is_portal_or_guest(user):
	"""True for a guest or a Website User. Administrator and staff are never portal accounts."""
	if not user or user == "Guest":
		return True
	if user == "Administrator":
		return False
	return frappe.get_cached_value("User", user, "user_type") == "Website User"


# ---------------------------------------------------------------------------------------------
# Layer 1: portal accounts never write a Contact or an Address
# ---------------------------------------------------------------------------------------------


def has_permission(doc, ptype=None, user=None, debug=False):
	"""``has_permission`` hook for Contact and Address. Denies writes by a portal account or guest.

	frappe 16.61.0 treats any falsy answer from a controller hook as a denial
	(``permissions.has_controller_permissions``), so everything this does not refuse answers True,
	and the role permissions decide as before.
	"""
	if (ptype or "read") not in DENIED:
		return True
	return not is_portal_or_guest(user or frappe.session.user)


def refuse_portal_writes(doc, method=None):
	"""``validate`` hook for Contact and Address: the second wall behind :func:`has_permission`.

	Steps aside when the save was made with ``ignore_permissions``: that is how the system makes a
	customer's Contact for them, and no request parameter can set it.
	"""
	if doc.flags.ignore_permissions:
		return
	if is_portal_or_guest(frappe.session.user):
		frappe.throw(
			_(
				"Your account can't change contacts or addresses. Reply to any email from us and we'll update them."
			),
			frappe.PermissionError,
		)


def refuse_new_portal_users(doc, method=None):
	"""``validate`` hook for Customer and Supplier: no new ``portal_users`` row.

	ERPNext's stock portal reads those rows; this app ties accounts to customers through Contacts.
	Removing a row is allowed. Compared by user, so re-saving an existing row is not "new".
	"""
	rows = doc.get("portal_users") or []
	if not rows:
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	old = {(r.get("user") or "").lower() for r in ((before.get("portal_users") if before else None) or [])}
	added = sorted({(r.get("user") or "").lower() for r in rows} - old)
	if added:
		frappe.throw(
			_(
				"Portal access is not given through Portal Users here. Use Invite to customer portal on the person's Contact."
			)
		)


# ---------------------------------------------------------------------------------------------
# Layer 2: only Contacts that staff or the system made count
# ---------------------------------------------------------------------------------------------


def portal_owned(owners):
	"""The subset of ``owners`` that are Website Users (never ``Guest`` or ``Administrator``)."""
	owners = {o for o in owners if o and o not in SYSTEM_OWNERS}
	if not owners:
		return set()
	return set(
		frappe.get_all(
			"User", filters={"name": ["in", sorted(owners)], "user_type": "Website User"}, pluck="name"
		)
	)


def _trusted(rows):
	untrusted = portal_owned({row.get("owner") for row in rows})
	return [row.get("name") for row in rows if row.get("owner") not in untrusted]


def contacts_for_user(user, by_email=True):
	"""The Contacts that tie ``user`` to its parties, newest first, made by staff or the system.

	The Contacts whose ``user`` is this account; failing those, and only with ``by_email``, the
	Contacts carrying this account's email address. A Contact a Website User owns never counts.
	"""
	if not user or user in SYSTEM_OWNERS:
		return []
	rows = frappe.get_all(
		"Contact", filters={"user": user}, fields=["name", "owner"], order_by="creation desc"
	)
	names = _trusted(rows)
	if names or not by_email:
		return names
	parents = frappe.get_all(
		"Contact Email", filters={"email_id": user, "parenttype": "Contact"}, pluck="parent"
	)
	if not parents:
		return []
	rows = frappe.get_all(
		"Contact",
		filters={"name": ["in", sorted(set(parents))]},
		fields=["name", "owner"],
		order_by="creation desc",
	)
	return _trusted(rows)


def linked(contacts, doctype="Customer"):
	"""The ``doctype`` records (Customer, Supplier) those Contacts link to, each once, in order."""
	if not contacts:
		return []
	names = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Contact", "parent": ["in", list(contacts)], "link_doctype": doctype},
		pluck="link_name",
	)
	return list(dict.fromkeys(n for n in names if n))
