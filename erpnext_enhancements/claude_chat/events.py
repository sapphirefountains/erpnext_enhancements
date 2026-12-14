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

What happens:

* **A question from a linked person,** in a direct message or with an @mention in a space: a **Claude Chat Request** is recorded (one per Chat message, so
  a delivery Google retries is answered once), a "Working on it" message is posted in the thread, and
  the work goes to a background job (:mod:`claude_chat.agent`). Chat waits at most 30 seconds for this
  endpoint; the job edits that message as it goes. One question per person at a time, and at most
  Claude Chat Settings' hourly number: an answer holds a ``long`` queue worker for up to
  ``constants.JOB_TIMEOUT_SECONDS``, so the limits are what keep one person from queueing the other jobs
  on that queue behind theirs. Both are checked under a lock per asker (:func:`lock_asker`). A question
  over either limit is answered with a sentence and recorded nowhere.
* **Anyone not linked yet:** in a direct message, a button to link their ERPNext account
  (:mod:`claude_chat.link`). A linked person whose account has Assistant Access off is told so, with no
  button. In a space, neither: a link button there could be pressed by someone else, and a refusal
  would tell the room about one person's account, so the reply only asks them to message Claude
  directly.
* **Outside the organization:** when an allowed domain is set, an event from another domain, or one
  that does not say whose email it is, gets a refusal.
* **A space Claude is not switched on in** gets nothing at all, whatever the event: a space is on only
  while a System Manager has its row ticked in Claude Chat Settings' space table. Someone adding the app
  to a space does not switch it on there. A direct message counts as one only when it is the asker and
  the app alone (:func:`direct_with_app`); one with another person in it is a space.
* **In a space it is on in,** the answer goes in the thread only if everyone in the space may read what
  it came from, and to the asker privately otherwise (:mod:`claude_chat.room`). Being added to such a
  space gets a short note on how that works.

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
	"When changes are switched on, I can propose one for you to confirm in ERPNext; I never make a "
	"change on my own.\n"
	"Type *unlink* to disconnect your ERPNext account."
)

SPACE_HELP = (
	"I'm Claude, connected to ERPNext. Mention me with a question and I'll answer in the thread. I look "
	"things up as the person who asks, and I answer in the thread only when everyone here can see what "
	"the answer draws on; otherwise I answer that person privately.\n\n"
	"To use me here, first message me directly once to link your ERPNext account."
)
SPACE_NOT_READY = "I can't answer you here yet. Message me directly and I'll tell you what's needed."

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
		"app_dm": bool(space.get("singleUserBotDm")),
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
	if event["is_dm"] and not direct_with_app(event):
		event = {**event, "is_dm": False}  # a direct message with someone else in it is a space here
	if not event["is_dm"] and not chat_settings.space_on("Space", event["space_name"], settings):
		return None  # Not ticked in Claude Chat Settings' space table: nothing is posted in this space.
	if outside_domain(event, settings.allowed_domain):
		return {"text": _("Sorry, I can only help accounts in this organization.")}

	if event["kind"] == "added":
		if not event["is_dm"]:
			return {"text": _(SPACE_HELP)}
		user, refusal = link.check(event["user_name"])
		if user:
			return {"text": HELP}
		return {"text": refusal} if refusal else link_prompt(event, link)

	user, refusal = link.check(event["user_name"])
	command = event["text"].lower().strip(" /.!")
	if not event["is_dm"]:
		return handle_in_space(event, user, refusal, command)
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


def direct_with_app(event):
	"""Whether a conversation Chat calls a direct message is the asker and this app alone. Chat marks those
	``singleUserBotDm``. One it does not mark is checked against its member list, and anything but the
	asker alone, or a list that cannot be read, is treated as a space: switched off unless ticked, and
	under the room rule if it is. Never raises."""
	if event.get("app_dm"):
		return True
	try:
		from erpnext_enhancements.claude_chat import chat_api, room

		others, problem = room.classify_members(
			chat_api.list_members(event["space_name"]), event["user_name"]
		)
	except Exception:
		return False
	return not problem and not others


def handle_in_space(event, user, refusal, command):
	"""An @mention in a space. Nothing here names the person's account state or carries a link token."""
	if command == "unlink":
		return {"text": _("Message me directly to unlink your account.")}
	if refusal or not user:
		return {"text": _(SPACE_NOT_READY)}
	if command in ("help", "hi", "hello", ""):
		if not event["text"] and event["has_attachment"]:
			return {"text": _("I can't read files yet. Send your question as text.")}
		return {"text": _(SPACE_HELP)}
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


def lock_asker(event, user):
	"""Take the row lock that makes one person's questions wait for each other. Returns whether the
	person is still linked.

	Without it, two messages a second apart both pass :func:`busy_reply` before either has recorded
	anything. The lock is the person's Claude Chat Link row, found by ``chat_user`` (unique, so InnoDB
	locks that one row), and a Linked row is one per ERPNext account (the link's ``on_update`` revokes
	the others), so it is a lock per asker. It is held until the next commit, which
	:func:`queue_question` makes right after the insert.

	The commit first is what makes the checks after it see anything: MariaDB's default isolation is
	REPEATABLE READ, so a transaction that has already read keeps reading its first snapshot even after
	it waits for a lock, and the second message would never see the row the first one committed. frappe's
	commit starts the next transaction at once, but InnoDB takes its snapshot at the first plain read,
	not at START TRANSACTION, and a locking read takes none. So the lock is plain SQL, the first
	statement after the commit (``get_value`` may read DocType meta from the database first, which would
	take the snapshot before the wait), and the checks after it read a snapshot taken once the lock is
	held."""
	frappe.db.commit()
	rows = frappe.db.sql(
		"select `user`, `status` from `tabClaude Chat Link` where `chat_user` = %s for update",
		(event["user_name"],),
		as_dict=True,
	)
	return bool(rows) and rows[0].status == "Linked" and rows[0].user == user


def queue_question(event, user):
	"""Record the question, post the "working" message, and hand the work to a background job."""
	if not lock_asker(event, user):
		return {
			"text": _("Your Google Chat account was just unlinked from ERPNext. Message me again to link it.")
		}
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
	# Recorded: release the asker's lock before the slow part. Should anything below fail, the row is
	# Queued with no job, which the sweep finds and queues again.
	frappe.db.commit()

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
