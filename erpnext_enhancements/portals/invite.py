# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Invite a customer's contact to the customer portal (portals step 1, Nik's pick 2026-12-01).

A staff member presses **Invite to customer portal** on a Contact. That makes (or reuses) the
person's portal account and gives it access through this Contact, with a Portal Access Grant
(``portals.access.grant_portal_access``: a Website User holding only its party roles, no welcome email,
the Contact bound), and emails them an invitation from the shared email shell. Before this, a customer got an account only by signing an events agreement.

Every refusal is a rule, checked on the server whatever the form showed:

* **Invitations must be open.** ``Portal Access Settings.invitations_open`` is ticked by a System
  Manager once the portal's safety checks are done. Inviting a real customer is a production write
  and a message to a customer, so it waits for that switch, never for a code change.
* **Who may press it:** :data:`INVITE_ROLES`, and only with write permission on that Contact.
* **The Contact must be linked to a Customer** and carry an email address. The account shows every
  Customer the Contact is linked to, so the confirmation lists them before anything is sent.
* **Never a staff address.** The grant already refuses to touch a System User; this says so instead
  of failing quietly. An emailed sign-in link can never open a staff account
  (``portal_login``), so a staff address could not use the invitation anyway.
* **ERPNext's own portal door stays shut** (:func:`second_door_open`): no ``Portal User`` row and no
  Payment Gateway Account, and staff or the system made the Contact.
* **One sign-in per Contact, one Contact per email.** A Contact whose ``user`` is already another
  account is refused rather than re-pointed, and so is an email that sits on more than one Contact
  (frappe binds a Contact's blank ``user`` to the User with that email, which could be the other one).
* **A disabled portal account stays disabled.** Enabling it again is a decision made in the Desk.

Both endpoints declare ``methods=``: the preview is a read (GET), the invite a write (POST). Neither
is open to guests.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import get_url, validate_email_address

from erpnext_enhancements.portals.access import contact_email, contacts_with_email
from erpnext_enhancements.portals.customer import get_settings
from erpnext_enhancements.portals.parties import parties_for_user, untrusted_owners

#: Staff roles that may invite a customer's contact once invitations are open.
INVITE_ROLES = frozenset({"System Manager", "Sales Manager", "Accounts Manager"})

TEMPLATE = "erpnext_enhancements/templates/emails/portals/invite.html"
ACCOUNT_PATH = "/my-account"


def _require_inviter():
	if frappe.session.user == "Guest" or not (INVITE_ROLES & set(frappe.get_roles())):
		frappe.throw(
			_("Only a Sales Manager, Accounts Manager or System Manager can invite to the customer portal."),
			frappe.PermissionError,
		)


def _linked_customers(contact):
	names = []
	for link in contact.get("links") or []:
		if link.get("link_doctype") == "Customer" and link.get("link_name") and link.link_name not in names:
			names.append(link.link_name)
	return names


def second_door_open():
	"""Why ERPNext's own portal access is not closed, or "". Never raises (fails closed).

	ERPNext's stock print, list and payment-request endpoints decide access through
	``Customer.portal_users`` / ``Supplier.portal_users`` rows, which the route guard never sees, and
	its shopping-cart payment request needs a Payment Gateway Account. Production had none of
	either on 2026-12-01. ``parties.refuse_new_portal_users`` refuses new rows from a form, but
	ERPNext's RFQ flow adds Supplier rows past validation, so the invite checks the tables.
	"""
	try:
		if frappe.db.count("Portal User"):
			return _(
				"ERPNext's own Portal Users table has rows, which open ERPNext's stock portal pages. Remove them first."
			)
		if frappe.db.table_exists("Payment Gateway Account") and frappe.db.count("Payment Gateway Account"):
			return _(
				"A Payment Gateway Account exists, which opens ERPNext's own portal payment requests. Ask Nik before inviting."
			)
	except Exception:
		return _("The portal's safety check could not run. Try again, or ask Nik.")
	return ""


def check_invite(contact_name):
	"""``(problem, details)`` for inviting this Contact: ``problem`` is "" when it may go ahead.

	``details`` holds the email, the account it would use, and the Customers (names and display
	names) the account would show, its other Contacts' customers included when the account already
	exists. Raises only for the caller's own permission.
	"""
	_require_inviter()
	frappe.has_permission("Contact", "write", doc=contact_name, throw=True)
	contact = frappe.get_doc("Contact", contact_name)
	# The Contact's own address: email_id, else the older custom_email, where most of the customer list
	# keeps it (portals.access.contact_email).
	email = contact_email(contact)
	customers = _linked_customers(contact)
	details = frappe._dict(
		contact=contact.name,
		email=email,
		customers=customers,
		customer_names=[frappe.db.get_value("Customer", c, "customer_name") or c for c in customers],
		user=None,
	)

	if not get_settings().invitations_open:
		return _(
			"Customer portal invitations are not open yet. A System Manager opens them in Portal Access Settings once the portal's safety checks are done."
		), details
	door = second_door_open()
	if door:
		return door, details
	if not customers:
		return _("This contact is not linked to a customer. Link it to the customer first."), details
	if untrusted_owners({contact.get("owner")}):
		return _(
			"This contact wasn't made by staff, so it can't give access. Make a new contact for the person."
		), details
	if not email or not validate_email_address(email):
		return _("This contact has no valid email address. Add one first."), details

	# frappe binds a Contact's blank user to the User with this email. With the email on two Contacts
	# the account could end up on the other one too, so the person merges them first.
	holders = contacts_with_email(email)
	if holders - {contact.name}:
		return _(
			"{0} is on more than one contact. Merge the contacts first, so the account belongs to one person."
		).format(email), details
	if contact.name not in holders:
		return _(
			"{0} is not saved on this contact. Add it to the contact's email list and save the contact first."
		).format(email), details

	existing = frappe.db.get_value("User", email, ["name", "user_type", "enabled"], as_dict=True)
	if existing and existing.user_type != "Website User":
		return _("{0} is a staff account. Staff can't be invited to the customer portal.").format(
			email
		), details
	if existing and not existing.enabled:
		return _(
			"The portal account {0} is disabled. Enable it in the Desk first if they should have access again."
		).format(email), details
	if contact.get("user") and contact.user.lower() != email:
		return _(
			"This contact already signs in as {0}. Change the contact's email or its user in the Desk first."
		).format(contact.user), details

	details.user = existing.name if existing else None
	if details.user:
		# An account that already signs in sees its other Contacts' customers too; say so before
		# anything is sent.
		shown = list(dict.fromkeys(customers + parties_for_user(details.user)))
		details.customer_names = [frappe.db.get_value("Customer", c, "customer_name") or c for c in shown]
	return "", details


@frappe.whitelist(methods=["GET"])
def invite_preview(contact):
	"""What inviting this Contact would do, for the confirmation dialog. Reads only."""
	problem, details = check_invite(contact)
	return {
		"ok": not problem,
		"problem": problem,
		"email": details.email,
		"customers": details.customer_names,
		"has_account": bool(details.user),
	}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60 * 60)
def invite_contact(contact):
	"""Make or reuse the person's portal account and email them the invitation."""
	problem, details = check_invite(contact)
	if problem:
		frappe.throw(problem)

	from erpnext_enhancements.portals.access import grant_portal_access

	doc = frappe.get_doc("Contact", details.contact)
	# One grant per Customer the confirmation listed for this Contact, and only for this address.
	user = grant_portal_access(
		details.contact, "Invite", parties=[("Customer", c) for c in details.customers], email=details.email
	)
	if not user:
		frappe.throw(_("The portal account could not be made for {0}.").format(details.email))

	from erpnext_enhancements import email_style

	frappe.sendmail(
		recipients=[details.email],
		subject=_("Your Sapphire Fountains account"),
		message=email_style.render(
			TEMPLATE,
			{
				"greeting_name": doc.get("first_name") or "",
				"customers": details.customer_names,
				"account_url": get_url(ACCOUNT_PATH),
			},
			title=_("Your account is ready"),
			eyebrow=_("Customer portal"),
			tagline=True,
		),
		reference_doctype="Contact",
		reference_name=details.contact,
	)
	doc.add_comment(
		"Info",
		_("{0} invited {1} to the customer portal. The account shows: {2}.").format(
			frappe.session.user, details.email, ", ".join(details.customer_names)
		),
	)
	return {"user": user, "email": details.email, "customers": details.customer_names}
