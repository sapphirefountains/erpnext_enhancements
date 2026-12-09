# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Requests a deploy or a restart cut off (scheduler, every five minutes), and old requests (daily).

A merge to ``main`` flushes Redis and restarts the bench (see the repository CLAUDE.md), which drops
every queued job and kills a running one, silently. So a request is never assumed to have run, and
never assumed to have died either:

* A request whose job RQ still holds (queued or started, ``frappe.utils.background_jobs
  .is_job_enqueued``) is left alone, however old: with one worker, a question can wait a long time
  behind other jobs. If RQ cannot be asked, the row is left for the next run.
* **Queued**, with no job, for more than five minutes: queued again, once (``attempts``). The job's
  ``_claim`` makes a second copy harmless. Still Queued after that, or Queued past
  ``constants.STUCK_AFTER_MINUTES``: the person is told to ask again.
* **Running**, with no job, for longer than the job's timeout plus a margin: the worker died under
  it. The person is told to ask again.

Telling them is conditional: :func:`_interrupt` re-reads the row under a lock (the same lock the
job's ``_claim`` takes) and does nothing unless it still has the status the sweep saw, so a job that
claimed or finished the request in the meantime wins. And the job records its answer before posting
it, so a job killed while posting leaves an Answered row, which the sweep never reads.

:func:`purge` deletes finished requests older than Claude Chat Settings' retention (90 days unless
set), every night.

Nothing here raises: one bad row is logged and the rest are still handled.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat.logs import log_failure

REQUEUE_AFTER_MINUTES = 5
#: Above the job's timeout (``constants.JOB_TIMEOUT_SECONDS``): a Running request older than this,
#: whose job RQ no longer holds, died.
RUNNING_LIMIT_MINUTES = 15
INTERRUPTED = "I was restarted partway through this one, sorry. Please ask again."
#: Statuses a request never leaves; only these are purged.
FINISHED = ("Answered", "Failed", "Interrupted")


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
			if job_alive(row.name):
				continue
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


def job_alive(request):
	"""Whether RQ still holds the request's job, queued or started. True when RQ cannot be asked, so a
	row is never given up on because Redis was briefly unreachable."""
	from erpnext_enhancements.claude_chat import events

	try:
		from frappe.utils.background_jobs import is_job_enqueued

		return bool(is_job_enqueued(events.job_id(request)))
	except Exception:
		return True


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
	from erpnext_enhancements.claude_chat import events

	frappe.db.set_value("Claude Chat Request", row.name, "attempts", (row.get("attempts") or 0) + 1)
	events.enqueue(row.name)


def _interrupt(row):
	"""Mark the request Interrupted and tell the person, unless something moved it on meanwhile."""
	status = frappe.db.get_value("Claude Chat Request", row.name, "status", for_update=True)
	if status != row.get("status"):
		return  # the job claimed or finished it after the sweep read it
	frappe.db.set_value(
		"Claude Chat Request",
		row.name,
		{
			"status": "Interrupted",
			"finished_at": now_datetime(),
			"error": "Cut off by a restart or a flushed queue.",
		},
	)
	frappe.db.commit()  # the status is settled before Chat is told, and the lock is let go
	try:
		from erpnext_enhancements.claude_chat import chat_api

		text = _(INTERRUPTED)
		if row.get("reply_message"):
			chat_api.update_message(row.reply_message, {"text": text})
		elif row.get("space"):
			chat_api.create_message(row.space, {"text": text}, thread_name=row.get("thread_name") or None)
	except Exception as e:
		log_failure("Claude Chat: could not tell a person to ask again", f"{row.name}: {str(e)[:300]}")


def purge():
	"""Scheduler entry point (daily): delete finished requests older than the retention setting."""
	try:
		from erpnext_enhancements.claude_chat import settings as chat_settings

		days = chat_settings.get().retention_days
		cutoff = add_to_date(now_datetime(), days=-days)
		frappe.db.delete("Claude Chat Request", {"status": ["in", list(FINISHED)], "creation": ["<", cutoff]})
		frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		log_failure(
			"Claude Chat: could not purge old requests", f"{type(e).__name__}: {str(e)[:300]}", commit=True
		)
