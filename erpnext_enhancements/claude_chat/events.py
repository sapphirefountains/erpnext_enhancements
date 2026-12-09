# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The endpoint Google Chat sends events to, and what each event gets back.

Chat sends an event when someone @mentions the app in a space, writes to it in a direct message, adds
it to a space or removes it. Only those: the app never sees a message that does not mention it, so no
Workspace Events subscription is needed (the September 2026 integration's renewals were what failed).

Events arrive in one of two shapes, and :func:`normalize` reads both: a **Google Workspace add-on**
event (``{"chat": {"messagePayload": …}}``, Google's default for new Chat apps) or a **Chat API
app** event (``{"type": "MESSAGE", "message": …}``). The reply goes back in the same shape
(:func:`respond`).

What happens, in this first version (direct messages only):

* **A question from a linked person:** a **Claude Chat Request** is recorded (one per Chat message, so
  a delivery Google retries is answered once), a "Working on it" message is posted in the thread, and
  the work goes to a background job (:mod:`claude_chat.agent`). Chat waits at most 30 seconds for this
  endpoint; the job edits that message as it goes. One question per person at a time, and at most
  Claude Chat Settings' hourly number: this bench has one background worker, and an answer holds it
  (``constants.JOB_TIMEOUT_SECONDS``), so the limits are what keep one person from queueing every other
  background job behind theirs. A question over either limit is answered with a sentence and recorded
  nowhere.
* **Anyone not linked yet:** a private button to link their ERPNext account (:mod:`claude_chat.link`).
  A linked person whose account has Assistant Access off is told so, with no button.
* **Outside the organization:** when an allowed domain is set, an event from another domain, or one
  that does not say whose email it is, gets a refusal.
* **In a space:** a short note that spaces come in the next update. Spaces need the room rule (an
  answer goes in the thread only if every member may read what it came from), which is not built yet.

The request is signed in as the gateway account by the auth hook; this module refuses anything the
hook did not verify, and never acts as the person who asked.
"""

import json

import frappe
from frappe import _
from werkzeug.wrappers import Response

from erpnext_enhancements.claude_chat import auth
from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat import settings as chat_settings
from erpnext_enhancements.claude_chat.logs import log_failure

HELP = (
	"I'm Claude, connected to ERPNext. Ask me about projects, maintenance, rentals, crews, inventory, "
	"suppliers, training and the company knowledge base. I look things up as you, so I see only what you "
	"can see in ERPNext.\n\n"
	"For now I only read: I don't change anything in ERPNext yet.\n"
	"Type *unlink* to disconnect your ERPNext account."
)

_ADDON_KINDS = (
	("messagePayload", "message"),
	("addedToSpacePayload", "added"),
	("removedFromSpacePayload", "removed"),
	("appCommandPayload", "command"),
	("buttonClickedPayload", "click"),
)
_CLASSIC_KINDS = {
	"MESSAGE": "message",
	"ADDED_TO_SPACE": "added",
	"REMOVED_FROM_SPACE": "removed",
	"APP_COMMAND": "command",
	"CARD_CLICKED": "click",
}


@frappe.whitelist(methods=["POST"])
def receive():
	"""Google Chat's event endpoint. Only requests the auth hook verified get past the first line."""
	if not auth.is_verified():
		frappe.throw(_("Not a verified Google Chat event."), frappe.PermissionError)
	payload = frappe.request.get_json(silent=True) if frappe.request else None
	event = normalize(payload if isinstance(payload, dict) else {})
	try:
		reply = handle(event)
	except Exception as e:
		frappe.db.rollback()
		log_failure(
			"Claude Chat: event failed", f"{event.get('kind')} event: {type(e).__name__}: {str(e)[:500]}"
		)
		reply = {"text": _("Something went wrong on my side. Please try again in a minute.")}
	return respond(reply, event)


def normalize(payload):
	"""The fields this module uses, from either event shape. Pure."""
	chat = payload.get("chat") if isinstance(payload.get("chat"), dict) else None
	if chat is not None:
		shape = "addon"
		kind, inner = "other", {}
		for key, name in _ADDON_KINDS:
			if isinstance(chat.get(key), dict):
				kind, inner = name, chat[key]
				break
		user = chat.get("user") or {}
		message = inner.get("message") or {}
		space = inner.get("space") or message.get("space") or {}
	else:
		shape = "classic"
		kind = _CLASSIC_KINDS.get(payload.get("type"), "other")
		user = payload.get("user") or {}
		message = payload.get("message") or {}
		space = payload.get("space") or message.get("space") or {}

	argument_text = message.get("argumentText")
	text = argument_text if isinstance(argument_text, str) else (message.get("text") or "")
	space_type = space.get("spaceType") or ""
	legacy_type = space.get("type") or ""
	return {
		"shape": shape,
		"kind": kind,
		"user_name": user.get("name") or "",
		"display_name": user.get("displayName") or "",
		"email": (user.get("email") or "").strip().lower(),
		"user_type": user.get("type") or "",
		"space_name": space.get("name") or "",
		"is_dm": space_type == "DIRECT_MESSAGE" or legacy_type == "DM" or bool(space.get("singleUserBotDm")),
		"message_name": message.get("name") or "",
		"thread_name": (message.get("thread") or {}).get("name") or "",
		"text": (text or "").strip(),
		"has_attachment": bool(message.get("attachment")),
	}


def respond(reply, event):
	"""The HTTP response Chat expects for ``reply`` (a Chat Message dict, or None for no reply)."""
	if not reply:
		body = {}
	elif event.get("shape") == "addon":
		body = {"hostAppDataAction": {"chatDataAction": {"createMessageAction": {"message": reply}}}}
	else:
		body = reply
	return Response(json.dumps(body), status=200, mimetype="application/json")


def outside_domain(event, allowed_domain):
	"""Whether the event may not be served under the allowed domain. Pure.

	With a domain set, an event must name an email in it: an event with no email is refused too, rather
	than trusted, so nothing outside the domain gets in because Chat left the field out."""
	if not allowed_domain:
		return False
	email = (event.get("email") or "").strip().lower()
	return not email.endswith("@" + allowed_domain)


def handle(event):
	"""Decide what an event gets back, recording and queueing a question. Returns a reply or None."""
	from erpnext_enhancements.claude_chat import link

	if (
		event["kind"] in ("removed", "other", "click")
		or event["user_type"] == "BOT"
		or not event["user_name"]
	):
		return None
	settings = chat_settings.get()
	if outside_domain(event, settings.allowed_domain):
		return {"text": _("Sorry, I can only help accounts in this organization.")}

	if event["kind"] == "added":
		if not event["is_dm"]:
			return {
				"text": _("Thanks for adding me. For now I answer in direct messages only; spaces come next.")
			}
		user, refusal = link.check(event["user_name"])
		if user:
			return {"text": HELP}
		return {"text": refusal} if refusal else link_prompt(event, link)

	if not event["is_dm"]:
		return {"text": _("For now I answer in direct messages only. Message me directly and I'll help.")}

	user, refusal = link.check(event["user_name"])
	command = event["text"].lower().strip(" /.!")
	if command == "unlink" and (user or refusal):
		frappe.db.set_value(
			"Claude Chat Link", {"chat_user": event["user_name"], "status": "Linked"}, "status", "Revoked"
		)
		return {"text": _("Done: your Google Chat account is no longer linked to ERPNext.")}
	if refusal:
		return {"text": refusal}
	if not user:
		return link_prompt(event, link)

	if command in ("help", "hi", "hello"):
		return {"text": HELP}
	if not event["text"]:
		if event["has_attachment"]:
			return {"text": _("I can't read files yet. Send your question as text.")}
		return None
	return queue_question(event, user)


def link_prompt(event, link):
	token = link.issue_token(event)
	return {
		"text": _(
			"First, link your Google Chat account to your ERPNext account, so I see only what you can see. "
			"The button opens ERPNext; sign in if it asks, then press *Link*. It works for {0} minutes."
		).format(c.LINK_TOKEN_MINUTES),
		"cardsV2": [
			{
				"cardId": "claude-chat-link",
				"card": {
					"sections": [
						{
							"widgets": [
								{
									"buttonList": {
										"buttons": [
											{
												"text": _("Link my ERPNext account"),
												"onClick": {"openLink": {"url": link.link_url(token)}},
											}
										]
									}
								}
							]
						}
					]
				},
			}
		],
	}


def busy_reply(user):
	"""The sentence for a question over a per-person limit, or None when it may be queued."""
	if frappe.db.exists("Claude Chat Request", {"asker": user, "status": ["in", ["Queued", "Running"]]}):
		return {
			"text": _("I'm still working on your last question. Ask this one again when I've answered that.")
		}
	per_hour = chat_settings.get().questions_per_hour
	asked = frappe.db.count(
		"Claude Chat Request",
		{"asker": user, "creation": [">", frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-1)]},
	)
	if asked >= per_hour:
		return {
			"text": _(
				"You've asked {0} questions in the last hour, which is the most I take. Try again a little later."
			).format(per_hour)
		}
	return None


def queue_question(event, user):
	"""Record the question, post the "working" message, and hand the work to a background job."""
	if event["message_name"] and frappe.db.exists(
		"Claude Chat Request", {"message_name": event["message_name"]}
	):
		return None  # Google delivered the same message again
	busy = busy_reply(user)
	if busy:
		return busy
	question = event["text"]
	truncated = len(question) > c.QUESTION_LIMIT
	doc = frappe.new_doc("Claude Chat Request")
	doc.update(
		{
			"asker": user,
			"chat_user": event["user_name"],
			"space": event["space_name"],
			"space_kind": "Direct message" if event["is_dm"] else "Space",
			"thread_name": event["thread_name"],
			"message_name": event["message_name"] or None,
			"question": question[: c.QUESTION_LIMIT],
			"question_truncated": 1 if truncated else 0,
			"status": "Queued",
		}
	)
	doc.flags.ignore_permissions = True
	try:
		doc.insert()
	except frappe.DuplicateEntryError:
		frappe.db.rollback()
		return None

	from erpnext_enhancements.claude_chat import chat_api, formatting

	message_id = chat_api.client_message_id(doc.name)
	try:
		created = chat_api.create_message(
			event["space_name"],
			{"text": formatting.checklist([])},
			message_id=message_id,
			thread_name=event["thread_name"] or None,
		)
		doc.db_set("reply_message", created.get("name") or f"{event['space_name']}/messages/{message_id}")
	except Exception as e:
		doc.db_set("error", f"Could not post the working message: {str(e)[:300]}")

	enqueue(doc.name)
	return None


def job_id(request):
	"""The background job's id for a request. frappe prefixes it with the site when it enqueues."""
	return f"claude_chat::{request}"


def enqueue(request):
	"""Queue the job that answers ``request``. Used here and by the sweep, so both queue it alike."""
	frappe.enqueue(
		c.JOB_METHOD,
		queue=c.JOB_QUEUE,
		timeout=c.JOB_TIMEOUT_SECONDS,
		request=request,
		job_id=job_id(request),
		deduplicate=True,
		enqueue_after_commit=True,
	)
