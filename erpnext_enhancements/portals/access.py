# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The one way a portal account gets access: an explicit grant per Contact and party (portals, v1.869.0).

**Why a grant.** A portal account sees the records of the Customers (or Suppliers) it may see. The
first version of this module trusted any staff-made Contact whose ``user`` was the account. But
frappe's ``Contact.validate`` (``set_user``, contact.py:131-133 at v16.61.0) binds a blank ``user``
to any User with the same email on **every** save, and staff can link a Contact to more customers at
any time. So typing a person's email onto a customer's Contact, or linking their Contact to one more
customer, was enough to open that customer's records. Access is now a deliberate act, recorded as a
**Portal Access Grant** row per (Contact, account, party), and ``parties.parties_for_user`` counts a
party only while that Contact is still bound to the account and still links to that party.

**Every way an account is given access comes through** :func:`grant_portal_access`:

* staff press **Invite to customer portal** (``portals.invite``, gated by Invitations Open): one grant
  per Customer the Contact links to, all of which the confirmation listed;
* staff press the rental's **Invite to portal** (``asset_management.rental_portal.invite_to_portal``):
  the booking's Customer only, on the Contact staff picked;
* a signed events agreement opens the signer's rentals (``rental_portal.open_portal_for_signer`` →
  ``portal_login.ensure_portal_user``): the booking's Customer only, and only through a Contact whose
  email is the address the signer confirmed;
* customer training logins, which are switched off, but would come here if reinstated.

**The Contact's email.** Most of the customer list keeps its email in the older ``custom_email``
field rather than the Contact Email table (on 2026-12-01, 1,154 of the 1,911 Contacts linked to a
Customer had an address only there, and 265 had ``email_id``). :func:`contact_email` reads
``email_id`` first, then ``custom_email``. Both are staff-entered, and only Contacts that staff or
the system made can carry a grant, so the two are trusted alike.

**The stale-Contact trap.** Inserting a new User runs ERPNext's ``User.after_insert`` hook
``frappe.contacts.doctype.contact.contact.update_contact`` (erpnext hooks.py:430-431 at v16.61.0),
which loads and saves the Contact holding that email. Saving the copy this function loaded earlier
would then fail ``check_if_latest`` (``TimestampMismatchError``) and roll the whole request back. So
the Contact is loaded again after the account step, just before it is bound.
"""

import frappe
from frappe.utils import now_datetime, validate_email_address

GRANT = "Portal Access Grant"
WEBSITE_USER = "Website User"
#: Each way of giving access, and the one kind of party it may grant. A rental or a signed agreement can
#: never give supplier access, however the Contact is linked; only the supplier invite (S1) can.
SOURCE_PARTY_TYPES = {
	"Invite": "Customer",
	"Rental Invite": "Customer",
	"Events Agreement": "Customer",
	"Training": "Customer",
	"Supplier Invite": "Supplier",
}
SOURCES = tuple(SOURCE_PARTY_TYPES)
PARTY_TYPES = ("Customer", "Supplier")


def _has_custom_email():
	try:
		return bool(frappe.db.has_column("Contact", "custom_email"))
	except Exception:
		return False


#: Characters that never appear in one bare address but do in a list or a "Name <address>" form.
_NOT_ONE_ADDRESS = frozenset(",;<>\"'")


def single_address(value):
	"""``value`` lower-cased when it is exactly one bare email address, else "".

	frappe's ``validate_email_address`` (16.61.0) returns every address it finds, joined with ", ", so
	"Bob <bob@x.com>" comes back as "bob@x.com" and "a@x.com, b@x.com" comes back unchanged: a check that
	it returns something, or even that it returns the input, lets a list through. ``custom_email`` is a
	plain Data field where such text sits, and a portal account named after two addresses would be
	emailed at both. So a separator, bracket, quote or space refuses outright, and what is left must be
	what frappe's own check returns.
	"""
	value = (value or "").strip().lower()
	if not value or any(c in _NOT_ONE_ADDRESS or c.isspace() for c in value):
		return ""
	return value if validate_email_address(value) == value else ""


def contact_email(contact):
	"""The Contact's address for its portal account: ``email_id``, else the older ``custom_email``.

	"" when the address in use is not exactly one bare address (:func:`single_address`). A messy
	``email_id`` is not passed over for ``custom_email``: the Contact's own address is the one in use.
	"""
	raw = (contact.get("email_id") or "").strip()
	if not raw:
		raw = (contact.get("custom_email") or "").strip()
	return single_address(raw)


def contacts_with_email(email):
	"""Every Contact carrying ``email``: in its email list or in ``custom_email``."""
	email = (email or "").strip().lower()
	if not email:
		return set()
	holders = set(
		frappe.get_all("Contact Email", filters={"email_id": email, "parenttype": "Contact"}, pluck="parent")
	)
	if _has_custom_email():
		holders |= set(frappe.get_all("Contact", filters={"custom_email": email}, pluck="name"))
	return holders


def account_refusal(email):
	"""Why ``email`` can't have a portal account, or "": a staff account or a disabled portal account."""
	row = frappe.db.get_value("User", email, ["name", "user_type", "enabled"], as_dict=True)
	if row and row.user_type != WEBSITE_USER:
		return "staff"
	if row and not row.enabled:
		return "disabled"
	return ""


def contact_for(customer, email, full_name=None):
	"""The Contact on ``customer`` whose own address is ``email``, else a new one; None to refuse.

	* A Contact linked to this Customer whose :func:`contact_email` is ``email`` is used.
	* If a Contact of this Customer carries ``email`` only as a secondary address, nothing is made and
	  None is returned: the person's account must come from the Contact whose address it is, and
	  making a second Contact with the same address would only refuse every later invite.
	* Otherwise a new Contact linked only to this Customer is made. Another customer's Contact with the
	  same address is never used.
	"""
	email = (email or "").strip().lower()
	if not customer or not single_address(email):
		return None
	holders = sorted(contacts_with_email(email))
	if holders:
		on_customer = set(
			frappe.get_all(
				"Dynamic Link",
				filters={
					"parenttype": "Contact",
					"parent": ["in", holders],
					"link_doctype": "Customer",
					"link_name": customer,
				},
				pluck="parent",
			)
		)
		if on_customer:
			rows = frappe.get_all(
				"Contact",
				filters={"name": ["in", sorted(on_customer)]},
				fields=["name", "email_id"] + (["custom_email"] if _has_custom_email() else []),
				order_by="creation asc",
			)
			own = [row.get("name") for row in rows if contact_email(row) == email]
			return own[0] if own else None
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


def _linked_parties(contact):
	return [
		(link.get("link_doctype"), link.get("link_name"))
		for link in contact.get("links") or []
		if link.get("link_doctype") in PARTY_TYPES and link.get("link_name")
	]


def _insert_grant(contact_name, user, party_type, party, source):
	from erpnext_enhancements.portals.doctype.portal_access_grant.portal_access_grant import grant_name

	if frappe.db.exists(GRANT, grant_name(contact_name, user, party_type, party)):
		return
	try:
		frappe.get_doc(
			{
				"doctype": GRANT,
				"contact": contact_name,
				"user": user,
				"party_type": party_type,
				"party": party,
				"source": source,
				"granted_by": frappe.session.user,
				"granted_on": now_datetime(),
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# Another request made the same grant first: the derived name is the primary key.
		pass


def grant_portal_access(contact_name, source, parties=None, email=None):
	"""Give the person on ``contact_name`` portal access to ``parties`` through that Contact.

	``parties`` is a list of ``(party_type, party)``; each must be one the Contact links to, and of the
	one party type ``source`` may grant (:data:`SOURCE_PARTY_TYPES`). Left out, it is every party of that
	type the Contact links to. ``email``, when given, must be the Contact's
	own address (:func:`contact_email`): the signer path passes the address the signer confirmed.

	Returns the account, or None, having made nothing, for: a missing or bad address, an address other
	than ``email``, a staff or disabled account, a Contact already signed in as a different account, a
	Contact that staff or the system did not make, or no party to grant. Otherwise:

	1. the account is the Contact's address: a Website User with no welcome email if new, holding the
	   roles its parties call for (Customer, Supplier);
	2. the Contact is **loaded again** (a new User's ``after_insert`` saves it, see the module notes);
	3. one Portal Access Grant per party is written;
	4. the Contact's ``user`` is bound, flagged so the binding guard keeps it.
	"""
	from erpnext_enhancements.portals.parties import untrusted_owners

	if source not in SOURCES:
		frappe.throw(f"Unknown portal access source: {source}")
	contact = frappe.get_doc("Contact", contact_name)
	address = contact_email(contact)
	if not address or single_address(address) != address:
		return None
	if email and address != (email or "").strip().lower():
		return None
	if untrusted_owners({contact.get("owner")}):
		return None
	if account_refusal(address):
		return None
	if contact.get("user") and contact.user.lower() != address:
		return None
	kind = SOURCE_PARTY_TYPES[source]
	linked = {(t, p) for t, p in _linked_parties(contact) if t == kind}
	wanted = list(dict.fromkeys(parties)) if parties is not None else sorted(linked)
	wanted = [(t, p) for t, p in wanted if (t, p) in linked]
	if not wanted:
		return None

	# The roles the granted party type needs, never ones the Contact's other links would suggest.
	roles = [kind]
	existing = frappe.db.get_value("User", address, "name")
	if existing:
		user = frappe.get_doc("User", existing)
		missing = [r for r in roles if r not in {row.role for row in user.roles}]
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
				"email": address,
				"first_name": first or address.split("@")[0],
				"last_name": last or None,
				"user_type": WEBSITE_USER,
				"send_welcome_email": 0,
				"roles": [{"role": r} for r in roles],
			}
		)
		user.flags.ignore_permissions = True
		user.flags.no_welcome_mail = True
		user.insert()

	# A new User's after_insert (ERPNext's update_contact) saves this Contact: never save the old copy.
	contact = frappe.get_doc("Contact", contact.name)
	if contact.get("user") and contact.user != user.name:
		return None

	for party_type, party in wanted:
		_insert_grant(contact.name, user.name, party_type, party, source)

	if contact.get("user") != user.name:
		contact.user = user.name
		contact.flags.ignore_permissions = True
		contact.flags.portal_access_grant = True
		contact.save()
	return user.name
