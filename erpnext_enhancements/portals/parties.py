# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Which Contacts tie a portal account to its Customers, and who may write them (portals, v1.866.0).

Every customer page in this app answers "whose records" the same way: the signed-in account's
Contacts, then those Contacts' Customer links. That is only as safe as the Contacts it reads. Two
independent reviews of #1538 found two ways to make one point at someone else's Customer:

* **Writing one.** On production the ``All`` role, which every Website User holds, has a Custom
  DocPerm granting create and owner-only write on Contact and Address. A portal account could
  create a Contact naming itself as ``user`` with a link to any Customer.
* **Data entry.** frappe's ``Contact.validate`` (``set_user``) binds a blank ``user`` to any User
  with the same email on every save. Typing a person's email onto a customer's Contact, in the Desk
  or through the web store's "Use a Customer", bound it to that person's existing portal account.

So, four rules:

1. **Only staff write Contacts and Addresses** (:func:`has_permission`, the ``has_permission``
   hook, and :func:`refuse_portal_writes`, a ``validate`` hook). Anyone who is not a System User or
   Administrator is refused create, write, delete, submit, cancel, amend and share. Reading is left to
   the existing rules. Saves the system makes with ``ignore_permissions`` (a signer's Contact, a web
   buyer, a grant, frappe's own User-to-Contact sync) pass, except inside a web form submitted by a
   portal account: frappe saves those with ``ignore_permissions`` too.
2. **Access is an explicit grant** (:func:`contacts_for_user`). A Contact counts for an account only
   if a Portal Access Grant row names that Contact and that account, the Contact's ``user`` is that
   account, and a System User or the system made the Contact. Grants are written only by
   ``portals.access.grant_portal_access``. There is no lookup by email any more.
3. **No binding without a grant** (:func:`keep_portal_binding_explicit`, a Contact ``validate``
   hook that runs after frappe's ``set_user``). A Contact newly bound to a portal account without a
   grant has the binding undone.
4. **A portal account cannot rename itself** (:func:`refuse_user_rename`, ``before_rename`` on
   User). frappe shares every user's own User record with them for writing (``share_with_self``,
   which the edit-profile form needs), User allows rename, and a rename moves the email with it, so a
   portal account could otherwise move to an address of its choosing and be sent sign-in links there.

**Who counts as staff.** An allow-list, not a deny-list: ``Administrator``, ``Guest`` (the system,
for Contacts made in a guest session such as an emailed agreement signing) and existing System Users.
A custom User Type, a Website User and an owner whose User was deleted are not staff. Disabled System
Users still count as the makers of their Contacts: much of the customer list was entered by people
who have since left, and a disabled account can no longer act. Owners are compared without regard to
case, as MariaDB compares them.

**ERPNext's second door.** ERPNext's stock portal decides access through ``Customer.portal_users``
and ``Supplier.portal_users`` rows, which this app never fills. :func:`refuse_new_portal_users`
refuses a save that adds one. ERPNext's RFQ flow adds Supplier rows past validation, which is why the
invite also refuses while any row exists (``portals.invite``).
"""

import frappe
from frappe import _

#: Accounts that act for the system, never for a portal user (lower-cased).
SYSTEM_OWNERS = frozenset({"administrator", "guest"})

#: What only staff may do to a Contact or an Address.
DENIED = frozenset({"create", "write", "delete", "submit", "cancel", "amend", "share"})

GRANT = "Portal Access Grant"


def is_staff(user):
	"""True for Administrator and System Users. Website Users, guests and custom user types are not."""
	if not user or user == "Guest":
		return False
	if user == "Administrator":
		return True
	return frappe.get_cached_value("User", user, "user_type") == "System User"


# ---------------------------------------------------------------------------------------------
# Rule 1: only staff write Contacts and Addresses
# ---------------------------------------------------------------------------------------------


def has_permission(doc, ptype=None, user=None, debug=False):
	"""``has_permission`` hook for Contact and Address: writes are for staff only.

	frappe 16.61.0 treats any falsy answer from a controller hook as a denial
	(``permissions.has_controller_permissions``), so everything this does not refuse answers True,
	and the role permissions decide as before.
	"""
	if (ptype or "read") not in DENIED:
		return True
	return is_staff(user or frappe.session.user)


def refuse_portal_writes(doc, method=None):
	"""``validate`` hook for Contact and Address: the second wall behind :func:`has_permission`.

	Steps aside for a save made with ``ignore_permissions`` (how the system makes Contacts on a
	customer's behalf; no request parameter can set it), except inside a web form, which frappe also
	saves with ``ignore_permissions``.
	"""
	if is_staff(frappe.session.user):
		return
	if doc.flags.ignore_permissions and not frappe.flags.get("in_web_form"):
		return
	frappe.throw(
		_(
			"Your account can't change contacts or addresses. Reply to any email from us and we'll update them."
		),
		frappe.PermissionError,
	)


def refuse_new_portal_users(doc, method=None):
	"""``validate`` hook for Customer and Supplier: no new ``portal_users`` row.

	ERPNext's stock portal reads those rows; this app ties accounts to parties through granted
	Contacts. Removing a row is allowed. Compared by user, so re-saving an existing row is not "new".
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
# Rule 2: access is an explicit grant on a staff-made Contact
# ---------------------------------------------------------------------------------------------


def untrusted_owners(owners):
	"""The subset of ``owners`` that are not staff makers: not the system and not a System User.

	Returned lower-cased. A Website User, a custom User Type and an owner with no User row at all (a
	deleted account) are all untrusted.
	"""
	owners = {(o or "").lower() for o in owners} - {""}
	candidates = owners - SYSTEM_OWNERS
	if not candidates:
		return set()
	staff = {
		(n or "").lower()
		for n in frappe.get_all(
			"User", filters={"name": ["in", sorted(candidates)], "user_type": "System User"}, pluck="name"
		)
	}
	return candidates - staff


def _trusted(rows):
	untrusted = untrusted_owners({row.get("owner") for row in rows})
	return [row.get("name") for row in rows if (row.get("owner") or "").lower() not in untrusted]


def contacts_for_user(user):
	"""The Contacts that tie ``user`` to its parties, newest first.

	Each holds a Portal Access Grant for this account, has this account as its ``user``, and was made
	by staff or the system.
	"""
	if not user or user.lower() in SYSTEM_OWNERS:
		return []
	granted = frappe.get_all(GRANT, filters={"user": user}, pluck="contact")
	if not granted:
		return []
	rows = frappe.get_all(
		"Contact",
		filters={"name": ["in", sorted(set(granted))], "user": user},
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


def granted_users(party, doctype="Customer"):
	"""The portal accounts that see ``party`` through a granted Contact: the reverse of :func:`linked`."""
	if not party:
		return []
	contacts = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Contact", "link_doctype": doctype, "link_name": party},
		pluck="parent",
	)
	if not contacts:
		return []
	grants = frappe.get_all(
		GRANT, filters={"contact": ["in", sorted(set(contacts))]}, fields=["contact", "user"]
	)
	if not grants:
		return []
	rows = frappe.get_all(
		"Contact",
		filters={"name": ["in", sorted({g.get("contact") for g in grants})]},
		fields=["name", "owner", "user"],
	)
	trusted = set(_trusted(rows))
	bound = {row.get("name"): row.get("user") for row in rows if row.get("name") in trusted}
	return list(
		dict.fromkeys(
			g.get("user") for g in grants if g.get("user") and bound.get(g.get("contact")) == g.get("user")
		)
	)


# ---------------------------------------------------------------------------------------------
# Rule 3: no binding without a grant
# ---------------------------------------------------------------------------------------------


def keep_portal_binding_explicit(doc, method=None):
	"""Contact ``validate``: undo a new binding of this Contact to a portal account that has no grant.

	Runs after frappe's own ``Contact.validate``, whose ``set_user`` binds a blank ``user`` to any User
	with the same email. A binding that was already there, a staff account, and a save made by
	``portals.access.grant_portal_access`` (which writes the grant first) are left alone.
	"""
	user = doc.get("user")
	if not user or getattr(doc.flags, "portal_access_grant", False):
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before is not None and (before.get("user") or "") == user:
		return
	if frappe.get_cached_value("User", user, "user_type") != "Website User":
		return
	if doc.name and frappe.db.exists(GRANT, {"contact": doc.name, "user": user}):
		return
	doc.user = None
	if is_staff(frappe.session.user) and not frappe.flags.get("in_import"):
		frappe.msgprint(
			_(
				"{0} was not kept as this contact's portal account. Portal access is given with Portal ▸ Invite to customer portal."
			).format(user),
			indicator="orange",
			alert=True,
		)


# ---------------------------------------------------------------------------------------------
# Rule 4: a portal account cannot rename itself
# ---------------------------------------------------------------------------------------------


def refuse_user_rename(doc, method=None, old=None, new=None, merge=False, *args, **kwargs):
	"""User ``before_rename``: only a System Manager or Administrator renames a User.

	frappe shares each user's own User record with them for writing (``share_with_self``; the
	edit-profile form needs it), User allows rename, and ``after_rename`` sets the email to the new
	name. Without this a portal account could move itself to any address, be sent sign-in links there,
	and have frappe's User-to-Contact sync bind a Contact holding that address.
	"""
	user = frappe.session.user
	if user == "Administrator" or "System Manager" in frappe.get_roles(user):
		return
	frappe.throw(_("Only a System Manager can rename an account."), frappe.PermissionError)
