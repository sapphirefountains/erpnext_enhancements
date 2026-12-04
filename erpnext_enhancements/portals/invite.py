# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Invite a customer's or supplier's contact to the portal (portals steps C1 and S1).

A staff member presses **Invite to customer portal** on a Contact (the operations manager's pick 2026-12-01), or
**Invite to supplier portal** on one linked to a Supplier (portals S1), or **Invite to portal** on one
linked to both. That makes (or reuses) the person's portal account and gives it access through this
Contact, with Portal Access Grants (``portals.access.grant_portal_access``: a Website User holding only
its party roles, no welcome email, the Contact bound): one grant per Customer, source ``Invite``, and
one per Supplier, source ``Supplier Invite``. Then it emails an invitation from the shared email shell.
Before this, a customer got an account only by signing an events agreement, and a supplier only
through ERPNext's RFQ email, which sends a set-your-password link.

Every refusal is a rule, checked on the server whatever the form showed:

* **Invitations must be open.** ``Portal Access Settings.invitations_open`` is ticked by a System
  Manager once the portal's safety checks are done. Inviting a real customer is a production write
  and a message to a customer, so it waits for that switch, never for a code change.
* **Who may press it:** :data:`CUSTOMER_INVITE_ROLES` for a contact linked to a Customer,
  :data:`SUPPLIER_INVITE_ROLES` for one linked to a Supplier (both, for one linked to both), and only
  with write permission on that Contact.
* **The Contact must be linked to a Customer or a Supplier** and carry an email address. The account
  shows every Customer and Supplier the Contact is linked to, so the confirmation lists them before
  anything is sent.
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
from frappe.utils import get_url

from erpnext_enhancements.portals.access import contact_email, contacts_with_email, single_address
from erpnext_enhancements.portals.customer import get_settings
from erpnext_enhancements.portals.parties import parties_for_user, untrusted_owners

#: Staff roles that may invite a customer's contact once invitations are open.
CUSTOMER_INVITE_ROLES = frozenset({"System Manager", "Sales Manager", "Accounts Manager"})
#: Staff roles that may invite a supplier's contact (portals S1): purchasing sends the requests.
SUPPLIER_INVITE_ROLES = frozenset({"System Manager", "Purchase Manager", "Accounts Manager"})
#: Everyone who may press the button for some contact. The form shows it only to these.
INVITE_ROLES = CUSTOMER_INVITE_ROLES | SUPPLIER_INVITE_ROLES
SUPPLIER_PATH = "/supplier"

TEMPLATE = "erpnext_enhancements/templates/emails/portals/invite.html"
ACCOUNT_PATH = "/my-account"


def _require_inviter():
	if frappe.session.user == "Guest" or not (INVITE_ROLES & set(frappe.get_roles())):
		frappe.throw(
			_("Only a Sales, Purchase, Accounts or System Manager can invite to the portal."),
			frappe.PermissionError,
		)


def _linked(contact, doctype):
	names = []
	for link in contact.get("links") or []:
		if link.get("link_doctype") == doctype and link.get("link_name") and link.link_name not in names:
			names.append(link.link_name)
	return names


def _linked_customers(contact):
	return _linked(contact, "Customer")


def _linked_suppliers(contact):
	return _linked(contact, "Supplier")


def _names(doctype, field, names):
	return [frappe.db.get_value(doctype, n, field) or n for n in names]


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
				"A Payment Gateway Account exists, which opens ERPNext's own portal payment requests. Ask the operations manager before inviting."
			)
	except Exception:
		return _("The portal's safety check could not run. Try again, or ask the operations manager.")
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
	suppliers = _linked_suppliers(contact)
	details = frappe._dict(
		contact=contact.name,
		email=email,
		customers=customers,
		customer_names=_names("Customer", "customer_name", customers),
		suppliers=suppliers,
		supplier_names=_names("Supplier", "supplier_name", suppliers),
		user=None,
	)

	if not get_settings().invitations_open:
		return _(
			"Portal invitations are not open yet. A System Manager opens them in Portal Access Settings once the portal's safety checks are done."
		), details
	door = second_door_open()
	if door:
		return door, details
	if not customers and not suppliers:
		return _(
			"This contact is not linked to a customer or a supplier. Link it to the customer or supplier first."
		), details
	roles = set(frappe.get_roles())
	if customers and not (roles & CUSTOMER_INVITE_ROLES):
		return _(
			"This contact is linked to a customer. Only a Sales Manager, Accounts Manager or System Manager can invite a customer's contact."
		), details
	if suppliers and not (roles & SUPPLIER_INVITE_ROLES):
		return _(
			"This contact is linked to a supplier. Only a Purchase Manager, Accounts Manager or System Manager can invite a supplier's contact."
		), details
	if untrusted_owners({contact.get("owner")}):
		return _(
			"This contact wasn't made by staff, so it can't give access. Make a new contact for the person."
		), details
	# One bare address only: frappe's own check passes "a@x.com, b@x.com" (portals.access.single_address).
	if not email or single_address(email) != email:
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
		return _("{0} is a staff account. Staff can't be invited to the portal.").format(email), details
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
		# An account that already signs in keeps the customers and suppliers it was granted through
		# other Contacts; say so before anything is sent.
		shown = list(dict.fromkeys(customers + parties_for_user(details.user)))
		details.customer_names = _names("Customer", "customer_name", shown)
		shown = list(dict.fromkeys(suppliers + parties_for_user(details.user, "Supplier")))
		details.supplier_names = _names("Supplier", "supplier_name", shown)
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
		"suppliers": details.supplier_names,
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
	# One grant per Customer and one per Supplier the confirmation listed for this Contact, and only
	# for this address. A supplier's grants name the Supplier (source "Supplier Invite"), so the
	# supplier page follows a supplier grant and never a customer's. A refusal throws, and the throw
	# rolls back any grant made before it.
	user = None
	if details.customers:
		user = grant_portal_access(
			details.contact,
			"Invite",
			parties=[("Customer", c) for c in details.customers],
			email=details.email,
		)
		if not user:
			frappe.throw(_("The portal account could not be made for {0}.").format(details.email))
	if details.suppliers:
		user = grant_portal_access(
			details.contact,
			"Supplier Invite",
			parties=[("Supplier", s) for s in details.suppliers],
			email=details.email,
		)
		if not user:
			frappe.throw(_("The portal account could not be made for {0}.").format(details.email))

	from erpnext_enhancements import email_style

	if details.customers and details.suppliers:
		eyebrow = _("Portal")
	elif details.suppliers:
		eyebrow = _("Supplier portal")
	else:
		eyebrow = _("Customer portal")
	frappe.sendmail(
		recipients=[details.email],
		subject=_("Your Sapphire Fountains account"),
		message=email_style.render(
			TEMPLATE,
			{
				"greeting_name": doc.get("first_name") or "",
				"customers": details.customer_names,
				"suppliers": details.supplier_names,
				# /my-account sends a supplier-only account on to /supplier; the email links there
				# directly.
				"account_url": get_url(ACCOUNT_PATH if details.customers else SUPPLIER_PATH),
			},
			title=_("Your account is ready"),
			eyebrow=eyebrow,
			tagline=True,
		),
		reference_doctype="Contact",
		reference_name=details.contact,
	)
	doc.add_comment(
		"Info",
		_("{0} invited {1} to the portal. The account shows: {2}.").format(
			frappe.session.user, details.email, ", ".join(details.customer_names + details.supplier_names)
		),
	)
	return {
		"user": user,
		"email": details.email,
		"customers": details.customer_names,
		"suppliers": details.supplier_names,
	}
