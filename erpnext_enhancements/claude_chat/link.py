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
   disabled account or a Website User; Frappe Assistant Core's **Enable Assistant Access** must be on
   for the account (``User.assistant_enabled``, the switch FAC's own endpoint checks); the account's
   email must be in the allowed domain; and Chat must have shared the person's email, which must be the
   account's own. There is no match by display name: anyone can set theirs.

**A person whose events carry no email cannot be served**, linked or not. The allowed domain is
required while Claude Chat is enabled, and ``events.outside_domain`` refuses an event that names no
email before the link is even looked at. A System Manager can still set a row to Linked in the Desk
(for someone who cannot use the page), but that does not let an email-less event through.

One Chat identity links to one ERPNext account and the other way round: linking revokes any other
link either side had, and the account's owner is emailed every time a link is made
(``ClaudeChatLink.on_update``). A link stops working the moment its account no longer passes
:func:`account_problem`; :func:`check` applies it on every event and the job applies it again before
it starts. A person whose link stopped qualifying is offered a fresh link (the old row goes back to
Pending), except when the only problem is Assistant Access: then Chat says so and offers no link,
because linking again cannot fix it.
"""

import hashlib
import secrets

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat.logs import log_failure


def token_hash(token):
	return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


#: Frappe Assistant Core's per-user switch ("Enable Assistant Access"). A Custom Field FAC installs on
#: User; FAC's own endpoint refuses a user whose value is not 1 (``fac_endpoint._check_assistant_enabled``).
ASSISTANT_FIELD = "assistant_enabled"


def assistant_off_text():
	return _(
		"Assistant Access is turned off for your ERPNext account, so I can't answer you. "
		"Ask a System Manager to turn it on."
	)


def account_facts(user):
	"""The User facts the link rules read, as a dict (empty when there is no such account).

	``assistant_enabled`` reads 0 when Frappe Assistant Core is not installed: without it there are no
	tools, and the switch it would have added cannot be on."""
	if not user:
		return frappe._dict()
	has_switch = frappe.get_meta("User").has_field(ASSISTANT_FIELD)
	fields = ["name", "email", "full_name", "enabled", "user_type"] + (
		[ASSISTANT_FIELD] if has_switch else []
	)
	row = frappe.db.get_value("User", user, fields, as_dict=True)
	if not row:
		return frappe._dict()
	row = frappe._dict(row)
	if not has_switch:
		row[ASSISTANT_FIELD] = 0
	return row


def check(chat_user):
	"""``(user, refusal)`` for a Chat identity: at most one of the two is set.

	* ``(user, None)``: linked, and the account may use Claude now.
	* ``(None, text)``: linked to an account that passes every rule but Assistant Access. The person is
	  told so and offered no link: linking again cannot turn the switch on.
	* ``(None, None)``: not linked, or linked to an account that no longer qualifies. The caller offers
	  a link, and :func:`issue_token` puts the old row back to Pending."""
	if not chat_user:
		return None, None
	row = frappe.db.get_value(
		"Claude Chat Link", {"chat_user": chat_user, "status": "Linked"}, ["user", "chat_email"], as_dict=True
	)
	user = (row or {}).get("user")
	if not user or user in c.NEVER_LINKED:
		return None, None
	facts = account_facts(user)
	from erpnext_enhancements.claude_chat import settings as chat_settings

	if identity_problem(
		user,
		facts.get("email") or user,
		facts.get("enabled"),
		facts.get("user_type"),
		chat_settings.get().allowed_domain,
		row.get("chat_email"),
	):
		return None, None
	if not cint(facts.get(ASSISTANT_FIELD)):
		return None, assistant_off_text()
	return user, None


def issue_token(event):
	"""Store a fresh link token for the event's Chat user and return the token itself.

	Called only when :func:`check` found no usable link. A row still marked Linked therefore names an
	account that no longer qualifies (disabled, a Website User, out of the domain, another email): it
	goes back to Pending, without its account, so the person can link again. Leaving it Linked would make
	every new link fail ``ClaudeChatLink.validate`` on the old account, for good."""
	token = secrets.token_urlsafe(32)
	name = frappe.db.get_value("Claude Chat Link", {"chat_user": event["user_name"]}, "name")
	doc = frappe.get_doc("Claude Chat Link", name) if name else frappe.new_doc("Claude Chat Link")
	doc.chat_user = event["user_name"]
	doc.chat_display_name = (event.get("display_name") or "")[:140]
	doc.chat_email = (event.get("email") or "")[:140]
	doc.dm_space = event.get("space_name") or doc.get("dm_space")
	if doc.get("status") == "Linked":
		doc.user = None
		doc.linked_on = None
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


def identity_problem(user, user_email, enabled, user_type, allowed_domain, chat_email):
	"""Why this ERPNext account may never stand for this Chat identity, or None. Pure.

	Every rule but Assistant Access, which :func:`account_problem` adds; :func:`check` needs them apart."""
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


def account_problem(user, user_email, enabled, user_type, allowed_domain, chat_email, assistant_enabled):
	"""Why this ERPNext account may not be linked to this Chat identity, or None. Pure.

	Applies to the link page and to a System Manager linking someone from the Desk alike."""
	problem = identity_problem(user, user_email, enabled, user_type, allowed_domain, chat_email)
	if problem:
		return problem
	if not cint(assistant_enabled):
		return _(
			"Assistant Access is turned off for this ERPNext account. Ask a System Manager to turn it on, "
			"then link again."
		)
	return None


def link_problem(chat_email, user, user_email, enabled, user_type, allowed_domain, assistant_enabled):
	"""Why this Chat identity may not be linked by the person on the link page, or None. Pure.

	:func:`account_problem`, and Chat must have shared the person's email. There is no fallback to the
	display name: anyone can set theirs to a colleague's."""
	problem = account_problem(
		user, user_email, enabled, user_type, allowed_domain, chat_email, assistant_enabled
	)
	if problem:
		return problem
	if not (chat_email or "").strip():
		return _(
			"Google Chat did not share this account's email, so it can't be linked, and I can't answer it."
		)
	return None


def problem_for(doc, user):
	""":func:`link_problem` for a Claude Chat Link row and an ERPNext account."""
	row = account_facts(user)
	from erpnext_enhancements.claude_chat import settings as chat_settings

	return link_problem(
		doc.chat_email,
		row.get("name"),
		row.get("email") or row.get("name"),
		row.get("enabled"),
		row.get("user_type"),
		chat_settings.get().allowed_domain,
		row.get(ASSISTANT_FIELD),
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
