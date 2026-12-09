# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Create the account a verified Google Chat event runs as (Claude Chat, v1.896.0).

The account, why it exists and what it may do are described in ``claude_chat/gateway.py``, whose
:func:`ensure` this runs. Insert-only: an existing account is left exactly as it is, so a System Manager
who disabled it (the hard off switch: the auth hook refuses a disabled gateway) keeps it disabled.

Never raises: a patch that raises aborts ``bench migrate``, which on this repository is the deploy. If
it fails, ``tabPatch Log`` still records it and migrate will not run it again; run
``bench --site <site> execute erpnext_enhancements.claude_chat.gateway.ensure`` instead.
"""


def execute():
	try:
		from erpnext_enhancements.claude_chat.gateway import ensure

		ensure()
	except Exception as e:
		print(f"create_claude_chat_gateway_user: could not run ({type(e).__name__}: {e})")
