# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The one way a portal account gets access: an explicit grant on one Contact (portals, v1.866.0).

**Why a grant.** A portal account sees the records of the Customers its Contact links to. The first
version of this module trusted any staff-made Contact whose ``user`` was the account. But frappe's
``Contact.validate`` (``set_user``, contact.py:131-133 at v16.61.0) binds a blank ``user`` to any
User with the same email on **every** save. So typing a person's email onto a customer's Contact,
in the Desk or through the web store's "Use a Customer", was enough to open that customer's records
to whoever already held a portal account at that address. No invite, no gate. Access is now a
deliberate act, recorded as a **Portal Access Grant** row (contact, account, how, who, when), and
``parties.contacts_for_user`` counts only Contacts that hold one.

**Every way an account is given access comes through** :func:`grant_portal_access`:

* staff press **Invite to customer portal** (``portals.invite``, gated by Invitations Open);
* staff press the rental's **Invite to portal** (``asset_management.rental_portal.invite_to_portal``);
* a signed events agreement opens the signer's rentals
  (``rental_portal.open_portal_for_signer`` → ``portal_login.ensure_portal_user``);
* customer training logins, which are switched off, but would come here if reinstated.

The rental paths are existing staff features and keep working while Invitations Open is off, but
they write the grant too. ``parties.keep_portal_binding_explicit`` undoes any other binding of a
Contact to a portal account (frappe's ``set_user``, a Desk edit, frappe's own "Invite as User"),
so a binding without a grant cannot even sit on the record.

Each call binds exactly the Contact it was given. The old ``ensure_portal_user`` linked whichever
Contact it found by email, which could be a different one than the one staff picked.
"""

import frappe
from frappe.utils import now_datetime, validate_email_address

GRANT = "Portal Access Grant"
WEBSITE_USER = "Website User"
#: How a grant was made. "Supplier Invite" (portals S1) is Invite to supplier portal on a supplier-only Contact.
SOURCES = ("Invite", "Rental Invite", "Events Agreement", "Training", "Supplier Invite")


def contact_for(customer, email, full_name=None):
	"""The Contact for ``email`` on ``customer``: an existing one linked to that Customer, else a new one.

	Never another customer's Contact, even with the same email: the grant goes on a Contact linked to
	the customer this access is for. Returns the Contact name, or None for a bad address.
	"""
	email = (email or "").strip().lower()
	if not customer or not email or not validate_email_address(email):
		return None
	holders = frappe.get_all(
		"Contact Email", filters={"email_id": email, "parenttype": "Contact"}, pluck="parent"
	)
	if holders:
		linked = frappe.get_all(
			"Dynamic Link",
			filters={
				"parenttype": "Contact",
				"parent": ["in", sorted(set(holders))],
				"link_doctype": "Customer",
				"link_name": customer,
			},
			pluck="parent",
		)
		if linked:
			return sorted(set(linked))[0]
	first, _sep, last = (full_name or "").strip().partition(" ")
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first or email.split("@")[0],
			"last_name": last or None,
			"email_ids": [{"email_id": email, "is_primary": 1}],
			"links": [{"link_doctype": "Customer", "link_name": customer}],
		}
	)
	contact.flags.ignore_permissions = True
	contact.insert()
	return contact.name


def _party_roles(contact):
	roles = []
	kinds = {link.get("link_doctype") for link in contact.get("links") or []}
	if "Customer" in kinds:
		roles.append("Customer")
	if "Supplier" in kinds:
		roles.append("Supplier")
	return roles


def grant_portal_access(contact_name, source):
	"""Give the person on ``contact_name`` portal access through that Contact. Returns the account or None.

	* The account is the Contact's email: a Website User, made with no welcome email if new.
	* Refused (None) for a staff account, a disabled portal account, a Contact that already signs in as
	  a different account, a missing or bad email, or a Contact a portal account made.
	* The account gets the party roles the Contact's links call for (Customer, Supplier).
	* A Portal Access Grant row is written, then the Contact's ``user`` is bound, in that order, so the
	  binding guard sees the grant.
	"""
	from erpnext_enhancements.portals.parties import untrusted_owners

	if source not in SOURCES:
		frappe.throw(f"Unknown portal access source: {source}")
	contact = frappe.get_doc("Contact", contact_name)
	email = (contact.get("email_id") or "").strip().lower()
	if not email or not validate_email_address(email):
		return None
	if untrusted_owners({contact.get("owner")}):
		return None
	existing = frappe.db.get_value("User", email, ["name", "user_type", "enabled"], as_dict=True)
	if existing and existing.user_type != WEBSITE_USER:
		return None
	if existing and not existing.enabled:
		return None
	if contact.get("user") and contact.user.lower() != email:
		return None

	roles = _party_roles(contact)
	if existing:
		user = frappe.get_doc("User", existing.name)
		held = {r.role for r in user.roles}
		missing = [r for r in roles if r not in held]
		if missing:
			for role in missing:
				user.append("roles", {"role": role})
			user.flags.ignore_permissions = True
			user.save()
	else:
		first, _sep, last = (
			" ".join(filter(None, [contact.get("first_name"), contact.get("last_name")])) or ""
		).partition(" ")
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first or email.split("@")[0],
				"last_name": last or None,
				"user_type": WEBSITE_USER,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		)
		user.flags.ignore_permissions = True
		user.flags.no_welcome_mail = True
		user.insert()

	if not frappe.db.exists(GRANT, {"contact": contact.name, "user": user.name}):
		frappe.get_doc(
			{
				"doctype": GRANT,
				"contact": contact.name,
				"user": user.name,
				"source": source,
				"granted_by": frappe.session.user,
				"granted_on": now_datetime(),
			}
		).insert(ignore_permissions=True)

	if contact.get("user") != user.name:
		contact.user = user.name
		contact.flags.ignore_permissions = True
		contact.flags.portal_access_grant = True
		contact.save()
	return user.name
