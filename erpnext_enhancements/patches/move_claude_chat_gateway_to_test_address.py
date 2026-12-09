# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Move the Claude Chat gateway account off ``.invalid`` (v1.898.1).

v1.898.0 created it as ``claude-chat-gateway@erpnext-enhancements.invalid``. frappe 16.63 refuses an
email on ``.invalid`` for every user but Administrator and Guest, so a site on 16.63 could not create
it at all, and frappe skips that check under ``frappe.in_test``, so no bench test run saw it. The
account is now ``claude-chat-gateway@erpnext-enhancements.test`` (``claude_chat/constants.py``).

This runs ``gateway.ensure``, which creates the new account and keeps it disabled if the old one was
(the hard off switch), first giving the old account's Contact the new address so frappe's
``create_contact`` finds it and makes no second one. Then ``gateway.retire_old_address`` deletes the old
account once the new one exists, or disables it if frappe will not delete it. ``claude_chat/gateway.py``
says why the account is replaced rather than renamed. A site that never had the old account just gets
the new one.

Never raises: a patch that raises aborts ``bench migrate``, which on this repository is the deploy. If
it fails, ``tabPatch Log`` still records it and migrate will not run it again; run both steps by hand::

    bench --site <site> execute erpnext_enhancements.claude_chat.gateway.ensure
    bench --site <site> execute erpnext_enhancements.claude_chat.gateway.retire_old_address
"""


def execute():
	try:
		from erpnext_enhancements.claude_chat.gateway import ensure, retire_old_address

		ensure()
		retire_old_address()
	except Exception as e:
		print(f"move_claude_chat_gateway_to_test_address: could not run ({type(e).__name__}: {e})")
