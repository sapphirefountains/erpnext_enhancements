# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""A change Claude proposed in Chat, closed: a note in Chat once its card is decided.

Claude never makes a change from Chat. It proposes one through the AI write gate, which records an **AI
Pending Action** card with ``client_id`` "claude-chat" and the Claude Chat Request as ``session_id``
(``agent._mark_cards``), and the asker confirms or cancels it in the Desk. When the card's status
moves to Executed, Failed, Cancelled or Expired, :func:`on_action_update` (a ``doc_events`` hook) queues
:func:`post_note`, which says so where the answer went:

* **A direct message, or a private answer:** the card's summary and what happened, and the error for a
  change that failed.
* **A space's thread:** what happened, without the summary or the error. The room rule cleared the
  answer for everyone in the space when it was posted; a note posted later is not checked again, so it
  names nothing.

The note is a courtesy. The card, its Desk notification and its form are the record, and a deploy that
flushes the queue loses a queued note silently, which is acceptable for a courtesy. Nothing here may
stop or slow a card's decision: the hook only queues, after the commit, and never raises.
"""

import frappe
from frappe import _

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat.logs import log_failure


def on_action_update(doc, method=None):
	"""``doc_events`` hook on AI Pending Action. Queues the note for a Chat card that just ended."""
	try:
		if (doc.get("client_id") or "") != c.CLIENT_ID or doc.get("status") not in c.DONE_STATUSES:
			return
		if not doc.has_value_changed("status") or not doc.get("session_id"):
			return
		frappe.enqueue(
			c.NOTE_JOB_METHOD,
			queue="short",
			timeout=120,
			action=doc.name,
			request=doc.get("session_id"),
			job_id=f"claude_chat_note::{doc.name}::{doc.get('status')}",
			# No deduplicate: it asks Redis whether the job exists right here, inside the request that
			# decides the card, before the commit. has_value_changed already makes it one note per outcome.
			enqueue_after_commit=True,
		)
	except Exception as e:
		log_failure("Claude Chat: could not queue a change note", f"{doc.get('name')}: {type(e).__name__}")


def post_note(action, request):
	"""Background job: post a decided card's note where its request was answered. Never raises."""
	try:
		card = frappe.db.get_value(
			"AI Pending Action",
			action,
			["status", "summary", "error", "requested_by", "client_id", "session_id"],
			as_dict=True,
		)
		asked = frappe.db.get_value(
			"Claude Chat Request",
			request,
			["asker", "space", "space_kind", "thread_name", "chat_user", "visibility"],
			as_dict=True,
		)
		if not card or not asked or not asked.space or card.status not in c.DONE_STATUSES:
			return
		if card.client_id != c.CLIENT_ID or card.session_id != request or card.requested_by != asked.asker:
			return  # not this request's card: say nothing rather than the wrong thing
		from erpnext_enhancements.claude_chat import chat_api
		from erpnext_enhancements.claude_chat import settings as chat_settings

		settings = chat_settings.get()
		if not settings.get("enabled") or not chat_settings.space_on(asked.space_kind, asked.space, settings):
			return  # Claude Chat, or this space, was switched off since: nothing more is posted there
		where = note_place(asked)
		if where == c.PRIVATELY and not asked.chat_user:
			return  # a private note with no one to show it to would post publicly: say nothing

		chat_api.create_message(
			asked.space,
			{"text": note_text(card, public=where == c.IN_THREAD)},
			thread_name=asked.thread_name or None,
			private_viewer=asked.chat_user if where == c.PRIVATELY else None,
		)
	except Exception as e:
		log_failure(
			"Claude Chat: could not post a change note", f"{action}: {type(e).__name__}: {str(e)[:300]}"
		)


def note_place(asked):
	"""Where a note goes: the direct message, the thread (only if the answer went there), else privately.
	A request still running when its card was decided has no visibility yet, so in a space it is private.
	Pure."""
	if asked.get("space_kind") == "Direct message":
		return c.IN_DIRECT_MESSAGE
	if asked.get("visibility") == c.IN_THREAD:
		return c.IN_THREAD
	return c.PRIVATELY


def note_text(card, public=False):
	"""The note for a decided card. ``public`` (a space's thread) leaves out the summary and the error.
	Pure."""
	status = card.get("status")
	if public:
		return {
			"Executed": _("✓ The change I proposed here was confirmed and made."),
			"Failed": _("✗ The change I proposed here was confirmed, but it couldn't be made."),
			"Cancelled": _("The change I proposed here was canceled, so nothing changed."),
			"Expired": _(
				"The change I proposed here expired before anyone confirmed it, so nothing changed."
			),
		}.get(status, "")
	summary = _plain(card.get("summary")) or _("the change I proposed")
	if status == "Executed":
		return _("✓ Done: {0}.").format(summary)
	if status == "Failed":
		error = _plain(card.get("error"))[:300]
		return _("✗ Confirmed, but it couldn't be made: {0}.").format(summary) + (
			f"\n{error}" if error else ""
		)
	if status == "Cancelled":
		return _("Canceled, so nothing changed: {0}.").format(summary)
	if status == "Expired":
		return _(
			"Expired before it was confirmed, so nothing changed: {0}. Ask me again if you still want it."
		).format(summary)
	return ""


def _plain(text):
	"""One line of text with Chat's link and mention markup made inert."""
	text = " ".join(str(text or "").split())
	return text.replace("<", "‹").replace(">", "›").rstrip(".")
