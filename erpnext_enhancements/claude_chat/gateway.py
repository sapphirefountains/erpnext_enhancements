# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The account a verified Google Chat event runs as, and the one way to (re)create it.

frappe v16 refuses a request that carries ``Authorization: Bearer`` unless something signs a user in,
and Google Chat always sends one. ``claude_chat/auth.py`` (an ``auth_hooks`` entry) signs a verified
event in as :data:`constants.GATEWAY_USER`, and only that. It is a **Website User with no roles**: no
Desk, no DocPerm anywhere, no password and no API key, so nothing but the hook can ever sign it in.
The background job that answers a question switches to the person who asked.

:func:`ensure` is what ``patches/create_claude_chat_gateway_user.py`` runs, and it is safe to run again
by hand, because a patch that failed once is still recorded in ``tabPatch Log`` and ``bench migrate``
never retries it::

    bench --site <site> execute erpnext_enhancements.claude_chat.gateway.ensure

Insert-only: an existing account is left exactly as it is. A System Manager who **disables** it switches
the module off hard, whatever the settings page says (the auth hook refuses a disabled gateway). Never
raises: a patch that raises aborts ``bench migrate``, which on this repository is the deploy, and
``bench execute`` runs a method again when it raises.

**The address moved in v1.898.1.** v1.898.0 created the account at
:data:`constants.RETIRED_GATEWAY_USER`, on ``.invalid``, which frappe 16.63 refuses for every user but
Administrator and Guest. ``patches/move_claude_chat_gateway_to_test_address.py`` runs :func:`ensure`,
which creates the new account, keeps it disabled if the old one was, and first gives the old account's
Contact the new address so frappe makes no second one; then :func:`retire_old_address`. Both are safe
to run again by hand::

    bench --site <site> execute erpnext_enhancements.claude_chat.gateway.ensure
    bench --site <site> execute erpnext_enhancements.claude_chat.gateway.retire_old_address

The account is replaced, not renamed. ``frappe.rename_doc`` on a User rewrites ``owner`` and
``modified_by`` in every table of the site. From frappe 16.63 a background job does that; at 16.61,
which production runs, ``User.after_rename`` does it inside the patch's own transaction: about 1,200
tables and 5 GB scanned on production, every scanned row locked until the patch commits, while the old
code is still serving requests. The account owns nothing, so that sweep would buy nothing.
"""

import frappe
from frappe.utils import cint

from erpnext_enhancements.claude_chat import constants as c

_SAVEPOINT = "claude_chat_retire_gateway"


def ensure():
	"""Create the gateway account if it does not exist. Returns a sentence saying what happened."""
	try:
		if frappe.db.exists("User", c.GATEWAY_USER):
			message = f"{c.GATEWAY_USER} already exists; left as it is"
		else:
			# Disabling the account at the old address switched the module off; the new one keeps it off.
			old = frappe.db.get_value("User", c.RETIRED_GATEWAY_USER, "enabled")
			enabled = 0 if old is not None and not cint(old) else 1
			contact_note = _repoint_contact()  # before the insert, in the same transaction
			user = frappe.new_doc("User")
			user.email = c.GATEWAY_USER
			user.first_name = "Claude Chat Gateway"
			# No user_type here: frappe's User.set_system_user makes an account with no desk role a
			# Website User on every save, and only portals/access.py may write one by hand
			# (tests/test_customer_account_portal.py). The auth hook refuses anything else.
			user.enabled = enabled
			user.send_welcome_email = 0
			user.flags.no_welcome_mail = True
			user.flags.ignore_permissions = True
			user.insert()
			frappe.db.commit()
			message = f"created {c.GATEWAY_USER} (Website User, no roles)"
			if not enabled:
				message += f", disabled like {c.RETIRED_GATEWAY_USER}"
			if contact_note:
				message += f"; {contact_note}"
	except Exception as e:
		frappe.db.rollback()
		message = f"could not create the account ({type(e).__name__}: {e})"
	print(f"claude_chat.gateway.ensure: {message}")
	return message


def _repoint_contact():
	"""Give the Contact frappe made for the old account the new address. Returns a note, or "".

	frappe's ``User.on_update`` enqueues ``create_contact`` after every save. It makes a new Contact unless
	``get_contact_name`` finds a ``Contact Email`` row (``parenttype`` Contact) with the account's email,
	which is all it reads at 16.61.0 and 16.63.2. v1.898.0's insert left one Contact on the old address,
	so without this the new account gets a second one and the old one is left behind. Written to the
	database directly, not with ``Contact.save``, so no Contact hook runs. ``Contact.user`` stays blank
	either way: ``portals.parties.keep_portal_binding_explicit`` undoes the binding that frappe's
	``Contact.set_user`` makes to a Website User without a Portal Access Grant. Runs in
	:func:`ensure`'s transaction, so a failed insert rolls it back too.
	"""
	moved = frappe.get_all(
		"Contact Email",
		filters={"parenttype": "Contact", "email_id": c.RETIRED_GATEWAY_USER},
		pluck="parent",
	)
	if not moved:
		return ""
	names = ", ".join(sorted(set(moved)))
	if frappe.get_all(
		"Contact Email",
		filters={"parenttype": "Contact", "email_id": c.GATEWAY_USER},
		pluck="parent",
		limit=1,
	):
		return f"left Contact {names} on {c.RETIRED_GATEWAY_USER}: a Contact already has {c.GATEWAY_USER}"
	frappe.db.set_value(
		"Contact Email",
		{"parenttype": "Contact", "email_id": c.RETIRED_GATEWAY_USER},
		"email_id",
		c.GATEWAY_USER,
	)
	frappe.db.set_value("Contact", {"email_id": c.RETIRED_GATEWAY_USER}, "email_id", c.GATEWAY_USER)
	return f"moved Contact {names} to {c.GATEWAY_USER}"


def retire_old_address():
	"""Remove the account at :data:`constants.RETIRED_GATEWAY_USER` once the new one exists.

	Deleted when frappe allows it. Disabled when it does not, for instance when a record links to it:
	the auth hook never signs it in either way, because it accepts exactly :data:`constants.GATEWAY_USER`.
	Left alone while the new account is missing, so a later :func:`ensure` can still carry its off switch
	over. Returns a sentence saying what happened. Never raises.
	"""
	try:
		if not frappe.db.exists("User", c.RETIRED_GATEWAY_USER):
			message = f"no account at {c.RETIRED_GATEWAY_USER}; nothing to do"
		elif not frappe.db.exists("User", c.GATEWAY_USER):
			message = f"kept {c.RETIRED_GATEWAY_USER}, because {c.GATEWAY_USER} does not exist yet"
		else:
			frappe.db.savepoint(_SAVEPOINT)
			try:
				frappe.delete_doc("User", c.RETIRED_GATEWAY_USER, ignore_permissions=True)
				message = f"deleted {c.RETIRED_GATEWAY_USER}"
			except Exception as e:
				frappe.db.rollback(save_point=_SAVEPOINT)
				frappe.db.set_value("User", c.RETIRED_GATEWAY_USER, "enabled", 0)
				message = (
					f"disabled {c.RETIRED_GATEWAY_USER}; frappe would not delete it ({type(e).__name__}: {e})"
				)
			frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		message = f"could not retire {c.RETIRED_GATEWAY_USER} ({type(e).__name__}: {e})"
	print(f"claude_chat.gateway.retire_old_address: {message}")
	return message
