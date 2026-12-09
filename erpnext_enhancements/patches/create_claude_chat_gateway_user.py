# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Create the account a verified Google Chat event runs as (Claude Chat, v1.895.0).

frappe v16 refuses a request that carries ``Authorization: Bearer`` unless something signs a user in,
and Google Chat always sends one. ``claude_chat/auth.py`` (an ``auth_hooks`` entry) signs a verified
event in as this account, and only that. It is a **Website User with no roles**: no Desk, no DocPerm
anywhere, no password and no API key, so nothing but the hook can ever sign it in. The background job
that answers a question switches to the person who asked.

Insert-only: an existing account is left exactly as it is, whatever it looks like (a System Manager may
have disabled it to switch the module off hard). Never raises: a patch that raises aborts
``bench migrate``, which on this repository is the deploy.
"""

import frappe

GATEWAY_USER = "claude-chat-gateway@erpnext-enhancements.invalid"


def execute():
	try:
		if frappe.db.exists("User", GATEWAY_USER):
			print(f"create_claude_chat_gateway_user: {GATEWAY_USER} already exists; left as it is")
			return
		user = frappe.new_doc("User")
		user.email = GATEWAY_USER
		user.first_name = "Claude Chat Gateway"
		user.user_type = "Website User"
		user.enabled = 1
		user.send_welcome_email = 0
		user.flags.no_welcome_mail = True
		user.flags.ignore_permissions = True
		user.insert()
		frappe.db.commit()
		print(f"create_claude_chat_gateway_user: created {GATEWAY_USER} (Website User, no roles)")
	except Exception as e:
		frappe.db.rollback()
		print(f"create_claude_chat_gateway_user: could not create the account ({type(e).__name__}: {e})")
