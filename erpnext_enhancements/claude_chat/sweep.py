# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Requests a deploy or a restart cut off (scheduler, every five minutes).

A merge to ``main`` flushes Redis and restarts the bench (see the repository CLAUDE.md), which drops
every queued job and kills a running one, silently. So a request is never assumed to have run:

* **Queued** for more than five minutes: queued again, once (``attempts``). The job's ``_claim`` makes a
  second copy harmless. Still Queued after that, or Queued past ``constants.STUCK_AFTER_MINUTES``: the
  person is told to ask again.
* **Running** for longer than the job's timeout plus a margin: the worker died under it. The person
  is told to ask again.

Nothing here raises: one bad row is logged and the rest are still handled.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat.logs import log_failure

REQUEUE_AFTER_MINUTES = 5
#: The job's timeout is 600 seconds (``events.queue_question``); a Running request older than this died.
RUNNING_LIMIT_MINUTES = 15
INTERRUPTED = "I was restarted partway through this one, sorry. Please ask again."


def sweep():
	"""Scheduler entry point."""
	try:
		rows = frappe.get_all(
			"Claude Chat Request",
			filters={"status": ["in", ["Queued", "Running"]]},
			fields=[
				"name",
				"status",
				"creation",
				"started_at",
				"attempts",
				"space",
				"thread_name",
				"reply_message",
			],
			order_by="creation asc",
			limit=100,
		)
	except Exception as e:
		log_failure(
			"Claude Chat: sweep could not read requests", f"{type(e).__name__}: {str(e)[:300]}", commit=True
		)
		return
	now = now_datetime()
	for row in rows:
		try:
			action = decide(row, now)
			if action == "requeue":
				_requeue(row)
			elif action == "interrupt":
				_interrupt(row)
			frappe.db.commit()
		except Exception as e:
			frappe.db.rollback()
			log_failure(
				"Claude Chat: sweep failed on a request",
				f"{row.name}: {type(e).__name__}: {str(e)[:300]}",
				commit=True,
			)


def decide(row, now):
	"""What the sweep does with one Queued or Running request: "requeue", "interrupt" or None. Pure."""
	if row.get("status") == "Running":
		started = get_datetime(row.get("started_at") or row.get("creation"))
		return "interrupt" if started < add_to_date(now, minutes=-RUNNING_LIMIT_MINUTES) else None
	created = get_datetime(row.get("creation"))
	if created < add_to_date(now, minutes=-c.STUCK_AFTER_MINUTES):
		return "interrupt"
	if created < add_to_date(now, minutes=-REQUEUE_AFTER_MINUTES) and not (row.get("attempts") or 0):
		return "requeue"
	return None


def _requeue(row):
	frappe.db.set_value("Claude Chat Request", row.name, "attempts", (row.get("attempts") or 0) + 1)
	frappe.enqueue(
		"erpnext_enhancements.claude_chat.agent.run",
		queue="long",
		timeout=600,
		request=row.name,
		job_id=f"claude_chat::{row.name}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def _interrupt(row):
	frappe.db.set_value(
		"Claude Chat Request",
		row.name,
		{
			"status": "Interrupted",
			"finished_at": now_datetime(),
			"error": "Cut off by a restart or a flushed queue.",
		},
	)
	try:
		from erpnext_enhancements.claude_chat import chat_api

		text = _(INTERRUPTED)
		if row.get("reply_message"):
			chat_api.update_message(row.reply_message, {"text": text})
		elif row.get("space"):
			chat_api.create_message(row.space, {"text": text}, thread_name=row.get("thread_name") or None)
	except Exception as e:
		log_failure("Claude Chat: could not tell a person to ask again", f"{row.name}: {str(e)[:300]}")
