# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Customers sign in with an emailed link; staff never can (v1.565.0).

Nik's design (2026-09-29): customers reach the portal (``/rentals``, ``/pay``) through Frappe's
**Login with Email Link**. Sign-up stays disabled: an account is created only when a customer
signs an Events Agreement (:func:`ensure_portal_user`), or when staff invite a contact to the portal.
A random visitor typing a real customer's email only sends a link to that customer's inbox, and an
email with no account gets nothing (frappe's own ``_generate_temporary_login_link`` refuses it).

**Why staff must be refused.** Frappe v16's ``login_via_key`` calls ``LoginManager.login_as()``
for *any* user: no password, no 2FA, no Google. The setting is site-wide, so switched on as it
ships, whoever can read a staff member's inbox could sign in as them — on a site whose
Administrator login was abused in August. Staff stay Google-only. Two layers:

1. :func:`send_login_link` overrides frappe's (``override_whitelisted_methods``) and mints no link
   for any account that is not a Website User. It answers exactly as frappe does for an unknown
   email — nothing — so it does not reveal which addresses are staff.
2. :func:`refuse_staff_email_link_login` (``on_login``) refuses a sign-in through
   ``login_via_key`` for any account that is not a Website User, whatever minted the key.

**An email link is not the only emailed key (v1.755.0).** In frappe 16.53.0 two more routes sign an
account in with a key sent by email: a password reset (``update_password`` with ``key``) and a User
Invitation (``accept_invitation``). Staff stay Google-only there too, so the guard refuses a staff
sign-in through either. A signed-in person changing their own password (``update_password`` with
``old_password`` and no key) is already that person and is left alone. This guard is the only
control on these routes: frappe never asks for 2FA on an email link or an invitation, so
``security_alerts.check_two_factor_coverage`` (which watches the routes that do ask) is no
substitute for any branch here.

**The override is sealed** (:func:`seal_original`, ``before_request``). An override matches the
dotted NAME; frappe's whitelist matches the function OBJECT. ``frappe.www.login`` holds a
reference to the ``frappe`` package, so ``frappe.www.login.frappe.www.login.send_login_link`` is a
second name for frappe's original that the override does not catch. Taking the original off the
whitelist closes every alias at once; the canonical name keeps working because it resolves to the
wrapper here. The same mechanism as ``fieldlevel_read.seal_wrapped_originals``.
"""

import re

import frappe
from frappe import _
from frappe.utils import validate_email_address

ORIGINAL = "frappe.www.login.send_login_link"
KEY_LOGIN = "login_via_key"
# frappe 16.53.0's other sign-ins by emailed key: frappe.core.doctype.user.user.update_password (a
# reset, when it carries ``key``) and frappe.core.api.user_invitation.accept_invitation.
PASSWORD_RESET = "update_password"
INVITATION = "accept_invitation"
WEBSITE_USER = "Website User"
CUSTOMER_ROLE = "Customer"
SUPPLIER_ROLE = "Supplier"
#: The role a portal account gets for each kind of party it is linked to (portals step S1 added
#: suppliers). Both roles are ERPNext's own and carry no Desk access, so the account stays a
#: Website User.
PARTY_ROLES = {"Customer": CUSTOMER_ROLE, "Supplier": SUPPLIER_ROLE}

_SEALED = set()
_seal_failure_logged = False


def is_portal_account(user):
	"""True only for an enabled Website User — the one kind of account email links may sign in."""
	if not user or user in ("Administrator", "Guest"):
		return False
	row = frappe.db.get_value("User", user, ["user_type", "enabled"], as_dict=True)
	return bool(row and row.enabled and row.user_type == WEBSITE_USER)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def send_login_link(email: str):
	"""frappe's Login with Email Link, for customer accounts only.

	Same signature and HTTP method as the original, which it calls unchanged for a Website User
	(that call keeps frappe's own rate limit and "does this user exist" check). Anything else —
	staff, Administrator, an unknown address — gets the same silence frappe gives an unknown one.
	"""
	email = (email or "").strip()
	if not is_portal_account(email):
		return
	from frappe.www.login import send_login_link as original

	return original(email)


def _names(route, text):
	"""True when ``route`` is a whole segment of ``text`` (after start, ``.`` or ``/``; before end or ``/``).

	Not a substring test: ``login_via_key`` must not match ``login_via_keycloak``, which would refuse
	every staff sign-in through a Keycloak social login if one were ever set up.
	"""
	return re.search(rf"(^|[./]){re.escape(route)}($|/)", text) is not None


def emailed_key_route():
	"""The emailed-key sign-in route this request is on, or "" for any other way in.

	Matched by the method's name as a whole segment of the path or ``cmd``, so an aliased path
	(``frappe.www.login.frappe.www.login.login_via_key``), the v2 form
	(``/api/v2/method/User/update_password``) and the legacy ``?cmd=`` route match too. A reset counts
	only when it carries a key.
	"""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return ""
	path = getattr(request, "path", "") or ""
	form = frappe.local.form_dict or {}
	cmd = str(form.get("cmd") or "")
	for route in (KEY_LOGIN, INVITATION, PASSWORD_RESET):
		if not _names(route, path) and not _names(route, cmd):
			continue
		if route == PASSWORD_RESET and not form.get("key"):
			return ""
		return route
	return ""


def refuse_staff_email_link_login(login_manager=None):
	"""``on_login``: a sign-in by emailed key (link, password reset, invitation) is for Website Users only.

	Raised before frappe makes the session, so no session is created. It does not undo what the
	route did before signing in: ``accept_invitation`` has already accepted the invitation, created or
	updated the account and committed, and ``login_via_key`` has already used up its key, so a refused staff
	member is left with a spent link and frappe's plain 401 answer. A reset raises inside its request,
	which frappe rolls back. Staff then sign in with Google, which is what the message says.
	"""
	if not emailed_key_route():
		return
	user = getattr(login_manager, "user", None) or frappe.session.user
	if not is_portal_account(user):
		frappe.throw(_("Staff accounts sign in with Google."), frappe.AuthenticationError)


def seal_original():
	"""``before_request``: take frappe's own ``send_login_link`` off the whitelist while it is overridden.

	Never raises: a before_request hook that raises fails every request on the site.
	"""
	global _seal_failure_logged
	try:
		fn = frappe.get_attr(ORIGINAL)
		if frappe.override_whitelisted_method(ORIGINAL) != ORIGINAL:
			if fn in frappe.whitelisted:
				frappe.whitelisted.discard(fn)
				_SEALED.add(fn)
		elif fn in _SEALED:
			frappe.whitelisted.add(fn)
			_SEALED.discard(fn)
	except Exception:
		if not _seal_failure_logged:
			_seal_failure_logged = True
			try:
				frappe.log_error(title="Portal login: sealing send_login_link failed", message=frappe.get_traceback(), defer_insert=True)
			except Exception:
				pass


# ---------------------------------------------------------------- portal accounts


def ensure_portal_user(customer, email, full_name=None, party_type="Customer"):
	"""A portal account for ``email``, linked to a party; returns the User name or None.

	``customer`` is the party's name; ``party_type`` is ``"Customer"`` (the default, and the only
	kind before portals step S1) or ``"Supplier"``. The account gets that party type's role
	(:data:`PARTY_ROLES`).

	* An existing **staff** account is never touched and never linked: returns None.
	* An existing Website User gets the party's role if it lacks it.
	* A new account is a Website User holding only that role, with **no welcome email** — the
	  person signs in with an emailed link, and the email that led here says how.
	* The Contact with that email is linked to the party, and its ``user`` set, which is how
	  ``get_portal_customers`` (and ``portals.supplier.portal_suppliers``) find the party for this
	  account.
	"""
	email = (email or "").strip().lower()
	role = PARTY_ROLES.get(party_type)
	if not role or not customer or not email or not validate_email_address(email):
		return None
	existing = frappe.db.get_value("User", email, ["name", "user_type"], as_dict=True)
	if existing and existing.user_type != WEBSITE_USER:
		return None
	first, _sep, last = (full_name or "").strip().partition(" ")
	if existing:
		user = frappe.get_doc("User", existing.name)
		if role not in {r.role for r in user.roles}:
			user.append("roles", {"role": role})
			user.flags.ignore_permissions = True
			user.save()
	else:
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first or email.split("@")[0],
				"last_name": last or None,
				"user_type": WEBSITE_USER,
				"send_welcome_email": 0,
				"roles": [{"role": role}],
			}
		)
		user.flags.ignore_permissions = True
		user.flags.no_welcome_mail = True
		user.insert()
	_link_contact(customer, email, user.name, first or email.split("@")[0], last, party_type)
	return user.name


def _link_contact(customer, email, user, first, last, party_type="Customer"):
	name = frappe.db.get_value("Contact Email", {"email_id": email, "parenttype": "Contact"}, "parent")
	if name:
		contact = frappe.get_doc("Contact", name)
	else:
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": first,
				"last_name": last or None,
				"email_ids": [{"email_id": email, "is_primary": 1}],
			}
		)
	if not any(l.link_doctype == party_type and l.link_name == customer for l in contact.links):
		contact.append("links", {"link_doctype": party_type, "link_name": customer})
	if not contact.user:
		contact.user = user
	contact.flags.ignore_permissions = True
	if name:
		contact.save()
	else:
		contact.insert()
