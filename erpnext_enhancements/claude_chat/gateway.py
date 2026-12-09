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
"""

import frappe

from erpnext_enhancements.claude_chat import constants as c


def ensure():
	"""Create the gateway account if it does not exist. Returns a sentence saying what happened."""
	try:
		if frappe.db.exists("User", c.GATEWAY_USER):
			message = f"{c.GATEWAY_USER} already exists; left as it is"
		else:
			user = frappe.new_doc("User")
			user.email = c.GATEWAY_USER
			user.first_name = "Claude Chat Gateway"
			# No user_type here: frappe's User.set_system_user makes an account with no desk role a
			# Website User on every save, and only portals/access.py may write one by hand
			# (tests/test_customer_account_portal.py). The auth hook refuses anything else.
			user.enabled = 1
			user.send_welcome_email = 0
			user.flags.no_welcome_mail = True
			user.flags.ignore_permissions = True
			user.insert()
			frappe.db.commit()
			message = f"created {c.GATEWAY_USER} (Website User, no roles)"
	except Exception as e:
		frappe.db.rollback()
		message = f"could not create the account ({type(e).__name__}: {e})"
	print(f"claude_chat.gateway.ensure: {message}")
	return message
