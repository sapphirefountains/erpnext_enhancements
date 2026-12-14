"""Controller for the Time Kiosk Settings Single doctype.

App-wide tuning for the Time Kiosk PWA's location tracking (``issingle``):
the master ``enable_tracking`` switch, sampling trade-offs (distance filter,
heartbeat interval, high-accuracy GPS, min accuracy, max batch size), the screen
wake-lock, the ``retention_days`` window for purging old Time Kiosk Logs, and —
since v1.480.0 — the reliability dials (auto-close limit, tracking-gap threshold,
low-accuracy retention, anchor accuracy, off-site warning), the payroll/costing
dials (workweek start, weekly overtime threshold, default burden), the
supervisor digest switch and — since v1.912.0 — the location notice the Kremio app
shows before it records location (``tracking_consent_text`` and its version,
``tracking_policy_version``; answers are Time Clock Consent rows).

Exposes ``get_settings()``, a defensive reader used by the kiosk bootstrap
(``api.time_kiosk.get_kiosk_bootstrap``) that falls back to ``DEFAULTS`` for any
unset field, so it is safe even before the Single has ever been saved.

A ``default`` on a NEW field of a Single never reaches the row that already
exists (CLAUDE.md), so every field added here ships with a row in
``patches/backfill_time_kiosk_settings_defaults.py``; ``DEFAULTS`` below is the
in-process safety net for the window before that patch runs. A patch that has run
never runs again, so the v1.912.0 fields are filled by a later one,
``patches/backfill_time_clock_notice_defaults.py``, which calls the same function.

Every save that changes ``enable_tracking`` or ``tracking_policy_version`` writes a **Tracking
Setting Change** row with both values before and after (``on_update``, v1.912.0), so Kremio's time
clock can tell what was in force when each point was recorded (``time_clock.tracking_spans``).
"""

import frappe
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

# Defaults used when the Single doc has never been saved or a field is blank.
# Kept in sync with the field defaults in time_kiosk_settings.json so the client
# bootstrap (api.time_kiosk.get_kiosk_bootstrap) always has sane numbers.
DEFAULTS = {
	"enable_tracking": 1,
	"distance_filter_m": 25,
	"heartbeat_seconds": 300,
	"high_accuracy": 0,
	"min_accuracy_m": 100,
	"max_batch_size": 50,
	# Both flipped 2026-09-17 (v1.480.0), the operations manager's decision: a sleeping phone stops
	# reporting, and a 90-day purge deleted the trail before anyone asked about it.
	"keep_wake_lock": 1,
	"retention_days": 0,
	# Reliability (v1.480.0).
	"auto_close_after_hours": 14,
	"tracking_gap_minutes": 15,
	"keep_low_accuracy_fixes": 1,
	"anchor_accuracy_m": 50,
	"offsite_warn": 1,
	# Payroll & costing (v1.480.0).
	"overtime_week_start": "Sunday",
	"overtime_weekly_hours": 40.0,
	"default_burden_pct": 0.0,
	"default_time_category": "",
	# Supervision (v1.480.0).
	"send_supervisor_digest": 1,
	# Job photo capture gate (v1.241.0). Off by default — the app's staged-rollout
	# convention, and a gate that arrives switched on without warning is how a
	# field rollout gets rejected on day one.
	"require_job_photos": 0,
	"min_photos_per_interval": 1,
	"allow_photo_skip": 1,
	"require_skip_reason": 1,
	# The off switch for browser Back/Forward in the kiosk (v1.534.0). 0 is also what a site that
	# never saved the field reads, so no backfill is needed.
	"disable_browser_back": 0,
	# The location notice Kremio's time clock shows before it asks for location permission, and
	# the version each person's acceptance is recorded against (Time Clock Consent, v1.912.0).
	# Shipped with patches/backfill_time_clock_notice_defaults.py. The text starts from the kiosk's own
	# note ("recorded only while you are clocked in and active"), extended to background collection.
	"tracking_policy_version": "1",
	"tracking_consent_text": (
		"**Your location while you are on the clock**\n\n"
		"While you are clocked in and working, the Kremio app records your phone's location, "
		"including when the screen is off or you are using other apps. Your phone shows a "
		"notification the whole time it is recording.\n\n"
		"Recording stops when you take a break and when you clock out, whether you clock out "
		"in the app, at the kiosk, or a manager or the system ends your shift.\n\n"
		"Kremio also records your location once when you clock in, switch jobs or clock out, "
		"as the kiosk does. That happens even if you don't accept this notice.\n\n"
		"Your location is used to confirm your time on job sites and to check that tracking "
		"worked. You can see your own trail, and so can the managers who review time and job sites.\n\n"
		"Turning location off never stops you from clocking in or out."
	),
}


class TimeKioskSettings(Document):
	def on_update(self):
		record_tracking_change(self.get_doc_before_save(), self)


def tracking_state(doc):
	"""``(tracking on, notice version)`` as ``get_settings`` and the time clock read them: a blank
	value is its default. ``doc`` None (never saved) reads as the defaults."""
	get = doc.get if doc is not None else {}.get
	enabled = get("enable_tracking")
	version = get("tracking_policy_version")
	enabled = DEFAULTS["enable_tracking"] if enabled in (None, "") else enabled
	version = DEFAULTS["tracking_policy_version"] if version in (None, "") else version
	return bool(cint(enabled)), str(version)


def record_tracking_change(before, after):
	"""Write a Tracking Setting Change row when the switch or the notice version changed.

	The row carries the values before as well as after, so the history needs no baseline row.
	Runs in the save's own transaction: if the row can't be written, the save fails rather than
	leave a change with no history. Skipped only while the table does not exist yet (a migrate
	that has synced the settings but not the new DocType)."""
	old, new = tracking_state(before), tracking_state(after)
	if old == new or not frappe.db.table_exists("Tracking Setting Change"):
		return None
	row = frappe.get_doc(
		{
			"doctype": "Tracking Setting Change",
			"changed_at": now_datetime(),
			"changed_by": frappe.session.user,
			"enable_tracking": 1 if new[0] else 0,
			"tracking_policy_version": new[1],
			"previous_enable_tracking": 1 if old[0] else 0,
			"previous_policy_version": old[1],
		}
	)
	row.insert(ignore_permissions=True)
	return row


def get_settings():
	"""Return Time Kiosk Settings as a dict, falling back to DEFAULTS for any
	field that is unset/blank. Safe to call before the Single has ever been saved."""
	doc = frappe.get_cached_doc("Time Kiosk Settings")
	resolved = {}
	for key, default in DEFAULTS.items():
		value = doc.get(key)
		# Checks come back as 0/1; ints may be 0 legitimately, so only fall back on None/"".
		resolved[key] = default if value in (None, "") else value
	return resolved
