# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for ``/claude-chat-link``: join a Google Chat account to the signed-in ERPNext account.

**The filename matters.** Frappe imports a ``www`` controller by the template's basename with hyphens
turned into underscores, so ``claude-chat-link.html`` needs ``claude_chat_link.py``
(``scripts/check_www_controllers.py`` guards it in CI).

Query parameters: ``t``, the one-time token from Claude's message in Google Chat; ``done=1`` after the
Link button. A signed-out visitor is sent to sign in and comes back to the same address. Rendering the
page changes nothing; the button posts to ``claude_chat.link.confirm`` with frappe's CSRF token. The
rules the button applies are shown here first, so a refusal is explained before anyone presses it.
"""

from urllib.parse import quote

import frappe

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat import link

# One person's names and a one-time token: never serve one visitor's render to another.
no_cache = 1


def get_context(context):
	if frappe.session.user in ("", None, "Guest"):
		full_path = frappe.request.full_path if frappe.request else c.LINK_ROUTE
		frappe.local.flags.redirect_location = "/login?redirect-to=" + quote(
			full_path or c.LINK_ROUTE, safe="/"
		)
		raise frappe.Redirect

	args = frappe.request.args if frappe.request else {}
	context.no_cache = 1
	context.confirm_method = c.LINK_CONFIRM_METHOD
	if args.get("done"):
		context.state = "done"
		return context

	token = (args.get("t") or "").strip()
	doc = None if args.get("expired") else link.pending_for_token(token)
	if not doc:
		context.state = "expired"
		return context

	user = frappe.session.user
	context.state = "confirm"
	context.token = token
	context.chat_name = doc.chat_display_name or doc.chat_user
	context.chat_email = doc.chat_email or ""
	context.user = user
	context.user_name = frappe.utils.get_fullname(user)
	context.problem = link.problem_for(doc, user)
	context.csrf_token = frappe.sessions.get_csrf_token()
	return context
