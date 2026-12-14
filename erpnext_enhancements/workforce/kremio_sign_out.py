# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Flag an open interval when the person's Kremio sign-in ends (v1.920.0).

Signing out of the Kremio app, or an admin revoking or deleting its sign-in in the desk, used to
leave the person's Job Interval open with nothing to say so, until the hourly auto-close
(``workforce/sweeper.py``) ended it ``auto_close_after_hours`` after the clock-in. Kremio Connect
now tells the time clock provider at once (its feature ``sign_in_ended``, 0.13.0), and the
provider (``kremio_actions/time_clock.py``) calls :func:`flag_open_intervals`.

**It only flags and tells people. It never clocks anyone out.** A sign-out says nothing about when
the person stopped working: they may still be on the job, or about to sign in again. So
``end_time``, ``status`` and everything else the clock-out, the auto-close and a manager decide are
left as they are, and so is the row's ``modified``, so a clock-out that loaded the interval before
this ran still saves (and ``JobInterval.before_save`` keeps such a stale copy from saving the flag
away). What it writes:

* ``kremio_signed_out`` (the flag), ``kremio_signed_out_at`` and ``kremio_sign_out_note`` on each of
  the person's Open or Paused Job Intervals, with ``db.set_value``, so no controller runs;
* one email per interval to the person and their ``reports_to``, built like the auto-close's.

The flag then reaches the places the auto-close's does: the supervisor digest, My Day's badges and
the Job Interval form.

**Once per interval.** An interval already flagged is skipped, and it is read under a row lock, so
two endings at the same moment (two phones) can't both flag it. A later sign-out during the same
interval changes nothing: the first one is the one to look at.

**Another live sign-in still flags.** ``signed_in_elsewhere``, Kremio Connect's hint that the
person holds another recent Kremio sign-in (a second phone, say), is not proof: it misses a phone
idle for an hour and counts the same phone's previous token for a minute after a refresh. And a
phone that is signed in can still clock them out, which ends the interval the normal way. So the
interval is flagged either way, and the note and the email say which it was.

Kremio Connect calls this inside the request that ended the sign-in, as whoever made it (Guest for
the app's sign-out), so every write ignores permissions; ``user`` comes from the token, not the
session. It never commits. Before the columns exist (a deploy, before its migrate) it does nothing.
"""

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from erpnext_enhancements.workforce import time_clock

FLAG_FIELDS = ("kremio_signed_out", "kremio_signed_out_at", "kremio_sign_out_note")

#: How each ending Kremio Connect reports reads in the note and the email.
HOW = {
	"signed_out": "Signed out of the Kremio app",
	"revoked": "Kremio sign-in revoked in the desk",
	"deleted": "Kremio sign-in deleted in the desk",
}


def has_flag_columns():
	"""False in the minutes between a deploy's new code and its ``bench migrate``."""
	try:
		return all(frappe.db.has_column("Job Interval", field) for field in FLAG_FIELDS)
	except Exception:
		return False


def note_text(reason, signed_in_elsewhere):
	how = _(HOW.get(reason) or "Kremio sign-in ended")
	elsewhere = (
		_("Another recent Kremio sign-in remained (a second phone, perhaps), which can still clock them out.")
		if signed_in_elsewhere
		else _("No other recent Kremio sign-in remained.")
	)
	return _(
		"{0} while still clocked in. Nothing was changed: check whether they were still working. {1}"
	).format(how, elsewhere)


def flag_open_intervals(user, reason, ended_ms, signed_in_elsewhere=False):
	"""Flag ``user``'s Open and Paused Job Intervals for review and email about each one.

	Returns the names flagged now; an interval flagged before is left alone and not returned.
	"""
	if not user or not has_flag_columns():
		return []
	found = time_clock.employee_for(user)
	if not found:
		return []
	employee, employee_name = found
	try:
		ended_at = time_clock.ms_to_site_naive(ended_ms)
	except time_clock.BadInput:  # Kremio Connect sends an int; if not, the flag still matters more
		ended_at = now_datetime()
	note = note_text(reason, signed_in_elsewhere)

	flagged = []
	candidates = frappe.get_all(
		"Job Interval",
		filters={"employee": employee, "status": ["in", ["Open", "Paused"]]},
		fields=["name"],
		order_by="start_time asc",
	)
	for row in candidates:
		current = frappe.db.get_value(
			"Job Interval",
			row.name,
			["name", "employee", "project", "start_time", "status", "kremio_signed_out"],
			as_dict=True,
			for_update=True,
		)
		if not current or current.status not in ("Open", "Paused") or cint(current.kremio_signed_out):
			continue
		frappe.db.set_value(
			"Job Interval",
			current.name,
			{"kremio_signed_out": 1, "kremio_signed_out_at": ended_at, "kremio_sign_out_note": note},
			update_modified=False,
		)
		_notify(current, employee_name, reason, ended_at, signed_in_elsewhere)
		flagged.append(current.name)
	return flagged


def _notify(row, employee_name, reason, ended_at, signed_in_elsewhere):
	"""Tell the employee and their supervisor, as the auto-close does. Never raises."""
	try:
		from frappe.utils import format_datetime, get_url_to_form

		from erpnext_enhancements import email_style
		from erpnext_enhancements.workforce.sweeper import notify_recipients

		recipients = notify_recipients(row.employee)
		if not recipients:
			return
		project = frappe.db.get_value("Project", row.project, "project_name") or row.project
		body = (
			email_style.callout(
				_(
					"{0} is no longer signed in to Kremio but is still clocked in on {1}. The clock-in is still open: nothing has been changed."
				).format(employee_name, project),
				"warning",
			)
			+ email_style.kv(
				[
					(_("Interval"), row.name),
					(_("Started"), format_datetime(row.start_time)),
					(_("How the sign-in ended"), _(HOW.get(reason) or "Kremio sign-in ended")),
					(_("When"), format_datetime(ended_at)),
					(
						_("Another Kremio sign-in"),
						_("Yes, recent: it can still clock them out")
						if signed_in_elsewhere
						else _("None recent"),
					),
				]
			)
			+ email_style.p(
				_(
					"If they have stopped working, they can clock out in the kiosk, or a manager can set the end time. If nobody does, the hourly auto-close ends it with a guessed end."
				)
			)
			+ email_style.button(get_url_to_form("Job Interval", row.name), _("Open the interval"))
		)
		frappe.sendmail(
			recipients=recipients,
			subject=_("Signed out of Kremio while clocked in: {0} on {1}").format(employee_name, project),
			message=email_style.wrap(body, title=_("Signed out while clocked in"), eyebrow=_("Time Kiosk")),
			reference_doctype="Job Interval",
			reference_name=row.name,
		)
	except Exception:
		frappe.log_error(title=f"Kremio sign-out email: {row.name}")
