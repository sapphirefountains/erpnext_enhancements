# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Who a Google Chat user is in ERPNext: the one-tap account link.

Chat names a person by a stable id (``users/123…``) and does not promise their email in an event, so
the binding is made once, by the person, while they are signed in to ERPNext:

1. An unlinked person messages the app. :func:`issue_token` stores a random token's SHA-256 (never the
   token) on their **Claude Chat Link** row, valid for ``constants.LINK_TOKEN_MINUTES``, and the app
   answers in the direct message with a button opening ``/claude-chat-link?t=<token>``.
2. That page asks them to sign in if they are not, shows which Chat account and which ERPNext account
   would be joined, and has one **Link** button: a POST with Frappe's CSRF token to :func:`confirm`.
   Opening the page changes nothing, so a link sent to someone else cannot join accounts by being
   opened.
3. :func:`confirm` applies :func:`link_problem`: never Administrator, Guest or the gateway account, a
   disabled account or a Website User; the account's email must be in the allowed domain; and when
   Chat shared the person's email it must be the account's own. When Chat did not share it, the Chat
   display name must match the account's full name; otherwise a System Manager links them from the
   Desk (a Claude Chat Link row with status Linked).

One Chat identity links to one ERPNext account and the other way round: linking revokes any other
link either side had. A link stops working the moment its account is disabled or becomes a Website
User; :func:`linked_user` checks on every request.
"""

import hashlib
import secrets
import unicodedata

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat.logs import log_failure


def token_hash(token):
	return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def linked_user(chat_user):
	"""The ERPNext account linked to ``chat_user`` and still allowed to use Claude, or None."""
	if not chat_user:
		return None
	user = frappe.db.get_value("Claude Chat Link", {"chat_user": chat_user, "status": "Linked"}, "user")
	if not user or user in c.NEVER_LINKED:
		return None
	row = frappe.db.get_value("User", user, ["enabled", "user_type"], as_dict=True)
	if not row or not row.enabled or row.user_type != "System User":
		return None
	return user


def issue_token(event):
	"""Store a fresh link token for the event's Chat user and return the token itself."""
	token = secrets.token_urlsafe(32)
	name = frappe.db.get_value("Claude Chat Link", {"chat_user": event["user_name"]}, "name")
	doc = frappe.get_doc("Claude Chat Link", name) if name else frappe.new_doc("Claude Chat Link")
	doc.chat_user = event["user_name"]
	doc.chat_display_name = (event.get("display_name") or "")[:140]
	doc.chat_email = (event.get("email") or "")[:140]
	doc.dm_space = event.get("space_name") or doc.get("dm_space")
	if doc.get("status") != "Linked":
		doc.status = "Pending"
	doc.token_hash = token_hash(token)
	doc.token_expires = add_to_date(now_datetime(), minutes=c.LINK_TOKEN_MINUTES)
	doc.flags.ignore_permissions = True
	doc.save() if name else doc.insert()
	return token


def link_url(token):
	return frappe.utils.get_url(f"{c.LINK_ROUTE}?t={token}")


def pending_for_token(token):
	"""The Claude Chat Link a token belongs to, if it is still usable; otherwise None."""
	if not token or len(token) < 20:
		return None
	name = frappe.db.get_value("Claude Chat Link", {"token_hash": token_hash(token)}, "name")
	if not name:
		return None
	doc = frappe.get_doc("Claude Chat Link", name)
	if not doc.token_expires or get_datetime(doc.token_expires) < now_datetime():
		return None
	return doc


def _normal(text):
	text = unicodedata.normalize("NFKC", text or "").casefold()
	return " ".join(text.split())


def account_problem(user, user_email, enabled, user_type, allowed_domain, chat_email):
	"""Why this ERPNext account may never be linked to this Chat identity, or None. Pure.

	Applies to the link page and to a System Manager linking someone from the Desk alike."""
	if not user or user in c.NEVER_LINKED:
		return _("This account cannot be linked to Google Chat.")
	if not enabled:
		return _("This account is disabled.")
	if user_type != "System User":
		return _("Only staff accounts can use Claude in Google Chat.")
	user_email = (user_email or "").strip().lower()
	if allowed_domain and not user_email.endswith("@" + allowed_domain):
		return _("Only {0} accounts can use Claude in Google Chat.").format(allowed_domain)
	chat_email = (chat_email or "").strip().lower()
	if chat_email and chat_email != user_email:
		return _("This Google Chat account belongs to {0}, not to this ERPNext account.").format(chat_email)
	return None


def link_problem(
	chat_email, chat_display_name, user, user_email, user_full_name, enabled, user_type, allowed_domain
):
	"""Why this Chat identity may not be linked by the person on the link page, or None. Pure.

	:func:`account_problem`, and then, when Chat shared no email, the Chat name must be the account's."""
	problem = account_problem(user, user_email, enabled, user_type, allowed_domain, chat_email)
	if problem:
		return problem
	if (chat_email or "").strip():
		return None
	if _normal(chat_display_name) and _normal(chat_display_name) == _normal(user_full_name):
		return None
	return _(
		"Google Chat did not share this account's email, and its name ({0}) does not match yours ({1}). "
		"Ask a System Manager to link it for you."
	).format(chat_display_name or _("no name"), user_full_name or user)


def problem_for(doc, user):
	""":func:`link_problem` for a Claude Chat Link row and an ERPNext account."""
	row = (
		frappe.db.get_value(
			"User", user, ["name", "email", "full_name", "enabled", "user_type"], as_dict=True
		)
		or frappe._dict()
	)
	from erpnext_enhancements.claude_chat import settings as chat_settings

	return link_problem(
		doc.chat_email,
		doc.chat_display_name,
		row.get("name"),
		row.get("email") or row.get("name"),
		row.get("full_name"),
		row.get("enabled"),
		row.get("user_type"),
		chat_settings.get().allowed_domain,
	)


@frappe.whitelist(methods=["POST"])
def confirm(token=None):
	"""The link page's **Link** button. Joins the token's Chat identity to the signed-in account."""
	user = frappe.session.user
	if user in c.NEVER_LINKED:
		frappe.throw(_("Sign in to ERPNext first."), frappe.PermissionError)
	if frappe.get_request_header("Authorization"):
		frappe.throw(_("Linking is done from the page, signed in."), frappe.PermissionError)
	doc = pending_for_token(token)
	if not doc:
		return _redirect(f"{c.LINK_ROUTE}?expired=1")
	if problem_for(doc, user):
		# Back to the page, which shows the same refusal in words; nothing is linked.
		return _redirect(f"{c.LINK_ROUTE}?t={token}")

	doc.user = user
	doc.status = "Linked"
	doc.linked_on = now_datetime()
	doc.token_hash = ""
	doc.token_expires = None
	doc.flags.ignore_permissions = True
	doc.save()
	frappe.db.commit()
	_tell_linked(doc)
	return _redirect(f"{c.LINK_ROUTE}?done=1")


def _redirect(location):
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = location


def _tell_linked(doc):
	"""Say so in the direct message. A failure here does not undo the link."""
	if not doc.get("dm_space"):
		return
	try:
		from erpnext_enhancements.claude_chat import chat_api

		chat_api.create_message(
			doc.dm_space,
			{
				"text": _(
					"You're linked to ERPNext. Ask me anything, for example: *What's on the maintenance board today?*"
				)
			},
		)
	except Exception as e:
		log_failure("Claude Chat: could not confirm a link in Chat", f"{type(e).__name__}: {str(e)[:300]}")
