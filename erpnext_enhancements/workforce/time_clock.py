# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Sapphire's rules for Kremio's time clock (v1.912.0, late clock-out after the auto-close v1.913.0).

Kremio is Infinary's mobile app for Frappe; its server app, Kremio Connect, offers a time clock
with background location to any site app that implements its provider interface (Kremio
Connect's ``docs/TIMECLOCK.md``, protocol "1"). ``kremio_actions/time_clock.py`` is that provider
for this app, and it is only an adapter: every rule is here, in plain functions that never import
``kremio_connect``, so this module loads, and its suite runs, on a site and a test runner
without it.

**Nothing is stored anywhere new.** Intervals are Job Intervals, points are Time Kiosk Log rows,
photos are Job Interval Photo rows (decision A), so the Location Timeline, tracking health, the
photo reports, labor cost and payroll read Kremio's records exactly as they read the kiosk's. The
one new table is Time Clock Consent (decision E). Each function calls the kiosk's own code
(``api/time_kiosk.py``) instead of copying it: clocking goes through ``_log_time``, the same
function the kiosk's ``log_time`` runs; photos through ``record_job_photo``; points reuse the
batch ingest's id handling.

**Self only.** Every function takes ``user``, the signed-in user, and acts on that user's own
Employee. No input names an employee. ``user`` must be the session user too, because the kiosk
functions read ``frappe.session.user`` (:func:`_assert_session`).

**Times.** Every instant this module receives or returns is epoch milliseconds, UTC (the
contract's ``*_ms``), apart from the ``*_at`` strings in ``status``, which are ISO 8601 with the
site's offset. A time that is not a finite number is refused, never let through (:func:`epoch_ms`).
Job Interval's Datetime columns hold naive site-local times, so a conversion happens at every
read and write; across the autumn daylight-saving change the repeated hour reads as its first
occurrence, a limit of the columns rather than of this code.

**Two kinds of refusal.** :class:`Refusal` is a clock refusal (``not_in``, ``photos_required``,
``event_out_of_order`` ...), which the adapter raises as Kremio's ``conflict`` with
``details.reason``. :class:`BadInput` is a malformed value, raised as Kremio's ``invalid_input``.
Neither message ever repeats a location, a note or anything else the person sent: Kremio Connect
writes them to its Action Log.

**Never commits.** Kremio Connect runs each call in a savepoint with its exactly-once event row.
"""

import json
import math
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, get_system_timezone, now_datetime

#: Stamped as ``opened_via`` / ``closed_via`` on the intervals Kremio opens and closes, and as the
#: ``source`` of a Time Clock Consent row.
SOURCE = "Kremio"

#: Decision D (Kremio-on-Sapphire plan, accepted 2026-12-11): an offline clock event keeps the
#: phone's time when it is at most 12 hours old and not before the person's latest event, and is
#: held for a manager's approval when it reaches the site more than 10 minutes after it happened.
#: A clock-out older than 12 hours is held too, never refused (the operations manager, 2026-12-14):
#: refusing it left the person on the clock with nothing for a manager to approve.
OFFLINE_MAX_AGE_MINUTES = 12 * 60
OFFLINE_REVIEW_AFTER_MINUTES = 10

#: A phone's clock may run this far ahead of the site's: Kremio Connect's own allowance for an
#: open span, so a point it let through is never refused here for the same reason.
FUTURE_SKEW_MS = 5 * 60 * 1000

#: An online event keeps the phone's time only within this of the site's clock: Kremio Connect's
#: ``ONLINE_TOLERANCE_MS``. So an online event that lands before the person's latest event, when
#: that event is not after the site's clock, is a live tap racing another client's event, and
#: :func:`check_event_time` records it at that event's time rather than refusing it (v1.914.2).
ONLINE_TOLERANCE_MS = 2 * 60 * 1000

#: Before 2000-01-01 is a phone with no clock, not a time anyone worked.
EARLIEST_MS = 946_684_800_000

#: The contract's fix sources, as Time Kiosk Log stores them (``api.time_kiosk.FIX_SOURCES``).
FIX_SOURCE_BY_KREMIO = {
	"background": "Background",
	"anchor": "Anchor",
	"heartbeat": "Heartbeat",
	"watch": "Watch",
	"catch_up": "Catch-up",
}

#: Photos the app may upload: the file types a phone camera writes. The extension and the first
#: bytes must both say image (:func:`_photo_kind`).
PHOTO_EXTENSIONS = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "heic": "heic", "heif": "heic", "webp": "webp"}
#: A cap of this module's own, under the site's maximum file size that Kremio Connect checks first.
MAX_PHOTO_BYTES = 25 * 1024 * 1024

_ACTIVE = ("Open", "Paused")

# The Error Log title of a failed Nearest computation (_nearest), which carries nothing else.
NEAREST_FAILED = "Kremio time clock: Nearest sites failed"
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class Refusal(Exception):
	"""A clock refusal the app understands: Kremio's ``conflict`` with ``details.reason``."""

	def __init__(self, reason, message, **details):
		super().__init__(message)
		self.reason = reason
		self.message = message
		self.details = details


class BadInput(Exception):
	"""A malformed value: Kremio's ``invalid_input``."""

	def __init__(self, message, **details):
		super().__init__(message)
		self.message = message
		self.details = details


# --------------------------------------------------------------------------- times


def epoch_ms(value, what="time"):
	"""``value`` as an int of epoch milliseconds, or :class:`BadInput`.

	Refuses what is not a finite number (a string, a bool, None, NaN, infinity) and what falls
	before 2000. Kremio Connect validates its inputs too; this module does not rely on that.
	"""
	if isinstance(value, bool) or not isinstance(value, int | float):
		raise BadInput(_("The {0} must be a number of milliseconds.").format(what), field=what)
	if isinstance(value, float) and not math.isfinite(value):
		raise BadInput(_("The {0} must be a finite number.").format(what), field=what)
	ms = int(value)
	if ms < EARLIEST_MS:
		raise BadInput(_("The {0} is before the year 2000.").format(what), field=what)
	return ms


def _finite(value):
	return not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(value)


def now_ms():
	return site_naive_to_ms(now_datetime())


def _zone():
	return ZoneInfo(get_system_timezone())


def ms_to_site_naive(ms):
	"""Epoch ms as the naive site-local datetime a Datetime column stores. Checked first
	(:func:`epoch_ms`), so a non-finite or non-numeric value never becomes a time."""
	ms = epoch_ms(ms)
	return datetime.fromtimestamp(ms / 1000, tz=UTC).astimezone(_zone()).replace(tzinfo=None)


def site_naive_to_ms(value):
	"""A Datetime column's naive site-local value (or its string) as epoch ms."""
	value = get_datetime(value)
	aware = value if value.tzinfo else value.replace(tzinfo=_zone())
	return int(aware.timestamp() * 1000)


def site_iso(value):
	"""A naive site-local datetime (or its string) as ISO 8601 with the site's offset."""
	if not value:
		return None
	value = get_datetime(value)
	aware = value if value.tzinfo else value.replace(tzinfo=_zone())
	return aware.astimezone(_zone()).isoformat()


def _site_label(ms):
	return ms_to_site_naive(ms).strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------- who


def _assert_session(user):
	"""The kiosk functions this module calls read ``frappe.session.user``: refuse to act for
	anybody else, so ``user`` and the session can never disagree."""
	if not user or user != frappe.session.user:
		frappe.throw(_("The time clock acts only for the signed-in user."), frappe.PermissionError)


def employee_for(user):
	"""``(name, employee_name)`` of ``user``'s Employee, or None. The kiosk's own lookup."""
	row = frappe.db.get_value("Employee", {"user_id": user}, ["name", "employee_name"], as_dict=True)
	if not row:
		return None
	return row.get("name"), row.get("employee_name") or row.get("name")


def require_employee(user):
	_assert_session(user)
	found = employee_for(user)
	if not found:
		raise Refusal("no_employee", _("You have no Employee record on this site."))
	return found[0]


def _time_kiosk():
	from erpnext_enhancements.api import time_kiosk

	return time_kiosk


def _settings():
	from erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings import get_settings

	return get_settings()


def _active_interval(employee, for_update=False):
	return frappe.db.get_value(
		"Job Interval",
		{"employee": employee, "status": ["in", list(_ACTIVE)]},
		["name", "status"],
		as_dict=True,
		for_update=for_update,
	)


def _state(active):
	if not active:
		return "out"
	return "paused" if active.get("status") == "Paused" else "in"


# --------------------------------------------------------------------------- policy


def policy():
	"""How the app tracks (decision F): Time Kiosk Settings as they are, never hard-coded here."""
	settings = _settings()
	return {
		"distance_m": flt(settings.get("distance_filter_m")) or 25,
		"heartbeat_s": cint(settings.get("heartbeat_seconds")) or 300,
		"min_accuracy_m": flt(settings.get("min_accuracy_m")) or 100,
		"anchor_accuracy_m": flt(settings.get("anchor_accuracy_m")) or 50,
		"max_batch": min(max(cint(settings.get("max_batch_size")) or 50, 1), 500),
		"accuracy": "high" if cint(settings.get("high_accuracy")) else "balanced",
		"max_shift_hours": flt(settings.get("auto_close_after_hours")) or 16,
	}


def offline_events():
	"""Decision D's limits, the single source for what the app is told and what is enforced."""
	return {
		"allowed": True,
		"max_age_minutes": OFFLINE_MAX_AGE_MINUTES,
		"review_after_minutes": OFFLINE_REVIEW_AFTER_MINUTES,
	}


# --------------------------------------------------------------------------- consent


def consent_state(employee, settings=None):
	"""The notice the app shows, and when this person accepted its current version (or None)."""
	settings = settings or _settings()
	version = str(settings.get("tracking_policy_version") or "1")
	accepted_at = None
	if employee and frappe.db.table_exists("Time Clock Consent"):
		latest = frappe.get_all(
			"Time Clock Consent",
			filters={"employee": employee, "policy_version": version},
			fields=["accepted", "recorded_at"],
			order_by="recorded_at desc, creation desc",
			limit_page_length=1,
		)
		if latest and cint(latest[0].get("accepted")):
			accepted_at = site_iso(latest[0].get("recorded_at"))
	return {
		"required": True,
		"policy_version": version,
		"text_md": settings.get("tracking_consent_text") or "",
		"accepted_at": accepted_at,
	}


def record_consent(user, policy_version, accepted, device=None):
	"""Record the person's answer to the notice. Refuses an answer to a version that is no longer
	current (``notice_changed``): the app then reads the status and shows the new text."""
	employee = require_employee(user)
	current = str(_settings().get("tracking_policy_version") or "1")
	if str(policy_version or "") != current:
		raise Refusal("notice_changed", _("The location notice has changed. Read the new one."))
	device = device or {}
	frappe.get_doc(
		{
			"doctype": "Time Clock Consent",
			"employee": employee,
			"user": user,
			"policy_version": current,
			"accepted": 1 if accepted else 0,
			"recorded_at": now_datetime(),
			"source": SOURCE,
			"app_version": _text(device.get("app_version"), 32),
			"device_os": _text(device.get("os"), 64),
			"device_model": _text(device.get("model"), 140),
			"location_permission": _text(device.get("permission"), 32),
		}
	).insert(ignore_permissions=True)


def _text(value, limit):
	return str(value)[:limit] if value not in (None, "") else None


# --------------------------------------------------------------------------- tracking history


def _tracking_timeline(settings):
	"""``(initial, changes)`` for the tracking switch and the notice version, from Tracking Setting
	Change rows: ``initial`` is ``(on, version)`` before the first change, ``changes`` is
	``[(at_ms, on, version), ...]`` in time order.

	With no row, the current settings hold throughout: every save that changes either value writes
	a row, so no row means no change since the table existed. A change made around the settings
	form (``set_single_value``) leaves no row; when the current settings disagree with the last
	row, the unlogged change is placed where it refuses more, never less: tracking switched off
	counts from the last row, switched on only from now, and a new notice version from the last
	row (so acceptance of it is needed from then)."""
	from erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings import (
		tracking_state,
	)

	current = tracking_state(settings)
	rows = []
	if frappe.db.table_exists("Tracking Setting Change"):
		rows = frappe.get_all(
			"Tracking Setting Change",
			fields=[
				"changed_at",
				"enable_tracking",
				"tracking_policy_version",
				"previous_enable_tracking",
				"previous_policy_version",
			],
			order_by="changed_at asc, creation asc",
			limit_page_length=0,
		)
	if not rows:
		return current, []
	first = rows[0]
	initial = (
		bool(cint(first.get("previous_enable_tracking"))),
		str(first.get("previous_policy_version") or "1"),
	)
	changes = [
		(
			site_naive_to_ms(row.get("changed_at")),
			bool(cint(row.get("enable_tracking"))),
			str(row.get("tracking_policy_version") or "1"),
		)
		for row in rows
	]
	last_ms, last_on, last_version = changes[-1]
	if current[1] != last_version:
		changes.append((last_ms, last_on, current[1]))
		last_version = current[1]
	if current[0] != last_on:
		changes.append((last_ms if not current[0] else now_ms(), current[0], last_version))
	return initial, changes


def _windows(initial, changes, from_ms, to_ms):
	"""The windows in which a yes/no state held, as ``[[start_ms, end_ms or None], ...]``. Pure.

	``initial`` is the state before the first change; ``changes`` is ``[(at_ms, state), ...]`` in
	time order. Only windows overlapping ``[from_ms, to_ms]`` are returned. A start before
	``from_ms`` is given as ``from_ms``; an end is the moment the state changed (exclusive, and it
	may be after ``to_ms``), or None while it still holds. A window that opens and closes at the same
	moment holds no time and is left out."""
	found, state, since = [], bool(initial), None
	for at_ms, on in changes:
		on = bool(on)
		if on == state:
			continue
		if state and (since is None or since < at_ms):
			found.append([since, at_ms])
		state, since = on, at_ms
	if state:
		found.append([since, None])
	out = []
	for start, end in found:
		if end is not None and end <= from_ms:
			continue
		if start is not None and start > to_ms:
			continue
		out.append([from_ms if start is None or start < from_ms else start, end])
	return out


def _consent_changes(employee, initial_version, version_changes):
	"""``(initial, changes)`` for "holds an acceptance of the notice version then in force".

	At any moment the person holds consent when their latest Time Clock Consent row for the version
	in force then, recorded at or before that moment, is an acceptance: the rule ``consent_state``
	applies to the current version, applied to every moment."""
	rows = []
	if employee and frappe.db.table_exists("Time Clock Consent"):
		rows = frappe.get_all(
			"Time Clock Consent",
			filters={"employee": employee},
			fields=["policy_version", "accepted", "recorded_at"],
			order_by="recorded_at asc, creation asc",
			limit_page_length=0,
		)
	answers = [
		(
			site_naive_to_ms(row.get("recorded_at")),
			str(row.get("policy_version") or ""),
			bool(cint(row.get("accepted"))),
		)
		for row in rows
		if row.get("recorded_at")
	]

	def version_at(t_ms):
		version = initial_version
		for at_ms, changed_to in version_changes:
			if at_ms > t_ms:
				break
			version = changed_to
		return version

	def holds_at(t_ms):
		version, held = version_at(t_ms), False
		for at_ms, answered, accepted in answers:
			if at_ms > t_ms:
				break
			if answered == version:
				held = accepted
		return held

	moments = sorted({at_ms for at_ms, _v in version_changes} | {at_ms for at_ms, _v, _a in answers})
	return False, [(t_ms, holds_at(t_ms)) for t_ms in moments]


def tracking_spans(user, from_ms, to_ms):
	"""When the caller's points may be kept, judged at each point's own time (v1.912.0).

	``{"tracking": [[start_ms, end_ms or None], ...], "consent": [...]}``: ``tracking`` lists the
	windows overlapping ``[from_ms, to_ms]`` in which Time Kiosk Settings' Enable Tracking was on,
	``consent`` those in which the caller held an acceptance of the location notice version then in
	force. Ends are exclusive; None means it still holds. Kremio Connect refuses a point outside
	``tracking`` as ``tracking_off`` and one outside ``consent`` as ``no_consent``, so a point
	recorded while tracking was on reaches the site and is kept even after the switch went off, and
	a point recorded before a notice change is judged by the notice in force when it was recorded.

	The history is Tracking Setting Change (:func:`_tracking_timeline`) and the caller's Time Clock
	Consent rows. Sapphire always requires the notice (``consent_state``), so ``consent`` always
	comes from those rows and never stands open for the whole range. A caller with no Employee holds
	no consent.
	"""
	_assert_session(user)
	from_ms = epoch_ms(from_ms, "range start")
	to_ms = epoch_ms(to_ms, "range end")
	if to_ms < from_ms:
		raise BadInput(_("The range ends before it starts."), field="to_ms")
	(initial_on, initial_version), changes = _tracking_timeline(_settings())
	tracking = _windows(initial_on, [(at_ms, on) for at_ms, on, _v in changes], from_ms, to_ms)
	found = employee_for(user)
	consent_initial, consent_changes = _consent_changes(
		found[0] if found else None,
		initial_version,
		[(at_ms, version) for at_ms, _on, version in changes],
	)
	consent = _windows(consent_initial, consent_changes, from_ms, to_ms)
	return {"tracking": tracking, "consent": consent}


# --------------------------------------------------------------------------- status


def status(user):
	"""The person's clock, in ``ProviderStatus``'s shape and nothing more.

	From the kiosk's own ``get_current_status`` and its photo gate. Kremio Connect's contract
	models refuse any key they do not declare, so one extra field would fail every clock call.
	When the person is out, ``state`` is ``out`` and ``interval`` is None, whoever clocked them out
	(the kiosk, a manager, the hourly auto-close): that is how the app learns to stop recording.
	Instants are ISO 8601 with the site's offset (:func:`site_iso`).
	"""
	_assert_session(user)
	settings = _settings()
	found = employee_for(user)
	tracking = {
		"enabled": bool(cint(settings.get("enable_tracking"))),
		"consent": consent_state(found[0] if found else None, settings),
	}
	if not found:
		return {"employee": None, "state": "out", "interval": None, "tracking": tracking}

	from erpnext_enhancements.workforce import photo_gate

	employee, employee_name = found
	gate = photo_gate.bootstrap_payload(settings)
	current = _time_kiosk().get_current_status() or {}
	interval = _interval_payload(current) if current.get("name") else None
	return {
		"employee": {"name": employee, "title": employee_name},
		"state": ("paused" if current.get("status") == "Paused" else "in") if interval else "out",
		"interval": interval,
		"tracking": tracking,
		"photos": {
			"required": bool(gate["require_job_photos"]),
			"min": cint(gate["min_photos_per_interval"]) if gate["require_job_photos"] else 0,
			"allow_skip": bool(gate["allow_photo_skip"]),
			"require_reason": bool(gate["require_skip_reason"]),
		},
	}


def _interval_payload(row):
	time_kiosk = _time_kiosk()
	project = row.get("project")
	target = {"doctype": "Project", "name": project, "title": row.get("project_title") or project}
	if target["title"] != project:
		target["subtitle"] = project
	if row.get("site_latitude") or row.get("site_longitude"):
		target["site"] = {
			"lat": flt(row.get("site_latitude")),
			"lng": flt(row.get("site_longitude")),
			"radius_m": flt(row.get("site_radius_m")),
		}
	paused = row.get("status") == "Paused"
	return {
		"id": row.get("name"),
		"target": target,
		"task": {"name": row["task"], "title": row.get("task_title") or row["task"]}
		if row.get("task")
		else None,
		"activity": {"name": row["time_category"], "title": row["time_category"]}
		if row.get("time_category")
		else None,
		"started_at": site_iso(row.get("start_time")),
		"paused_at": site_iso(row.get("last_pause_time")) if paused else None,
		"break_minutes": cint(row.get("planned_break_minutes")) or None,
		"worked_seconds": int(time_kiosk._worked_seconds(row)),
		"photo_count": uploaded_photo_count(row.get("name")),
	}


# --------------------------------------------------------------------------- targets


def targets(user, q=None, near=None, limit=20):
	"""What the kiosk's picker offers (``get_kiosk_options``): Recent, Nearest (the five closest
	sites to ``near``, which the kiosk works out in the browser and this works out here) and every
	active Project matching ``q``, with the activity types and the site's default activity.

	``near`` is where the person stands, and it is transient (decision M): it is used once, by
	:func:`_nearest`, and never stored, logged, cached or enqueued.
	"""
	require_employee(user)
	limit = min(max(cint(limit) or 20, 1), 50)
	options = _time_kiosk().get_kiosk_options()
	radius = flt(options.get("radius_m"))
	by_name = {}
	for project in options.get("projects") or []:
		target = {
			"doctype": "Project",
			"name": project["value"],
			"title": project.get("label") or project["value"],
		}
		if target["title"] != target["name"]:
			target["subtitle"] = target["name"]
		if project.get("lat") is not None and project.get("lng") is not None:
			target["site"] = {"lat": flt(project["lat"]), "lng": flt(project["lng"]), "radius_m": radius}
		by_name[target["name"]] = target

	recent = [by_name[name] for name in options.get("recent_projects") or [] if name in by_name]

	nearby = _nearest(by_name.values(), near)

	needle = (q or "").strip().lower()
	results = sorted(
		(
			t
			for t in by_name.values()
			if not needle or needle in t["title"].lower() or needle in t["name"].lower()
		),
		key=lambda t: t["title"].lower(),
	)
	activities = [
		{"name": a["value"], "title": a.get("label") or a["value"]}
		for a in options.get("activity_types") or []
	]
	default_activity = _settings().get("default_time_category") or None
	return {
		"recent": recent[:limit],
		"nearby": nearby,
		"results": results[:limit],
		"activities": activities,
		"default_activity": default_activity,
	}


def _nearest(candidates, near):
	"""The five sites closest to ``near``, nearest first, each with ``distance_m``.

	A failure answers no Nearest rather than failing the picker, and logs the exception's type and
	nothing else: the exception's own text, or a traceback with its frames' locals, could carry the
	point. The row is written here rather than through ``frappe.log_error``, which also stores
	whatever the request's ``form_dict`` holds as metadata (read at v16.63.2). Kremio Connect takes a
	clock call's inputs out of the form_dict before the provider runs; this does not rely on that.
	"""
	try:
		from erpnext_enhancements.workforce.tracking_health import haversine_m

		lat, lng = (near or {}).get("lat"), (near or {}).get("lng")
		if not (_finite(lat) and _finite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
			return []
		nearby = [
			{
				**target,
				"distance_m": round(haversine_m(lat, lng, target["site"]["lat"], target["site"]["lng"])),
			}
			for target in candidates
			if target.get("site")
		]
		nearby.sort(key=lambda t: t["distance_m"])
		return nearby[:5]
	except Exception as exc:
		_log_type_only(NEAREST_FAILED, exc)
		return []


def _log_type_only(title, exc):
	"""One Error Log row: ``title`` and the exception's type name. No message, traceback or
	request metadata, because those are where a location would be."""
	try:
		row = frappe.get_doc({"doctype": "Error Log", "method": title, "error": type(exc).__name__})
		if frappe.flags.read_only or getattr(frappe.db, "in_read_only_transaction", False):
			row.deferred_insert()
		else:
			row.insert(ignore_permissions=True)
	except Exception:
		pass


def tasks(user, doctype, name):
	"""The open tasks under a Project, as the kiosk's task picker lists them."""
	require_employee(user)
	project = _project_target(doctype, name)
	return [
		{"name": t["value"], "title": t.get("label") or t["value"]}
		for t in _time_kiosk().get_tasks_for_project(project)
	]


def _project_target(doctype, name):
	"""The Project a target names, which the caller may read. Only Projects are clocked onto."""
	if doctype != "Project" or not isinstance(name, str) or not name:
		raise BadInput(_("Only a Project can be clocked onto here."), field="target")
	_time_kiosk()._require_project_read(name)
	return name


# --------------------------------------------------------------------------- events


def last_event_ms(user, lock=False):
	"""When the person's latest clock event happened, on any client, as epoch ms (or None).

	The latest start, end or pause of any of their intervals, and the resumes ``pause_log``
	records for the most recent one. Kremio Connect refuses an event before it as out of order,
	so an offline event can never land before something the kiosk or a manager already did. For a
	clock-out, a Kremio Connect that knows the ``auto_close_end`` feature leaves that to ``clock``
	(:func:`check_event_time`, after :func:`_late_clock_out`), and it is unchanged by the feature.

	``lock`` makes every read a locking one, as ``clock`` asks after it has locked the Employee
	row. Under REPEATABLE READ a plain read sees the snapshot the transaction took at its first
	read, which Kremio Connect has already made, so it could miss a kiosk event committed a moment
	ago. A locking read is a current read, and the provider can't commit to refresh the snapshot.
	It adds no lock ``clock`` doesn't take anyway: ``_active_interval(for_update=True)`` scans the
	same rows (Job Interval has no index on ``employee``).
	"""
	found = employee_for(user)
	if not found:
		return None
	suffix = " for update" if lock else ""
	rows = frappe.db.sql(
		f"""
		select max(start_time), max(end_time), max(last_pause_time)
		from `tabJob Interval`
		where employee = %(employee)s{suffix}
		""",
		{"employee": found[0]},
	)
	times = [t for t in (rows[0] if rows else ()) if t]
	if _has_pause_log():
		latest = frappe.db.sql(
			f"""
			select pause_log
			from `tabJob Interval`
			where employee = %(employee)s
			order by start_time desc
			limit 1{suffix}
			""",
			{"employee": found[0]},
		)
		raw = latest[0][0] if latest else None
		for paused_at, resumed_at in _time_kiosk()._pause_log_entries(raw):
			times.extend(t for t in (paused_at, resumed_at) if t)
	if not times:
		return None
	return max(site_naive_to_ms(t) for t in times)


def _has_pause_log():
	"""False in the minutes between a deploy's new code and its ``bench migrate``."""
	try:
		return bool(frappe.db.has_column("Job Interval", "pause_log"))
	except Exception:
		return False


def check_event_time(at_ms, received_ms, online, review_required, latest_ms, now, kind=None):
	"""Decision D's rules, applied again here: ``(at_ms, hold)``, or a :class:`Refusal`.

	Kremio Connect applies them before the provider is called. This module does not rely on that:
	it refuses an offline event older than ``OFFLINE_MAX_AGE_MINUTES`` (``event_too_old``) and any
	event before the person's latest one (``event_out_of_order``), and holds an offline event that
	arrived more than ``OFFLINE_REVIEW_AFTER_MINUTES`` late, as well as any event Kremio Connect
	flagged. Pure, on epoch ms only, so the rules read the same across a daylight-saving change.

	A clock-out (``kind`` ``out``) older than ``OFFLINE_MAX_AGE_MINUTES`` is the one exception: it
	is held for approval, not refused. Refusing it left the person on the clock until the hourly
	auto-close guessed an end; held, the time the phone recorded reaches a manager. It is still
	refused as ``event_out_of_order`` when it falls before the person's latest event.

	An online event before the person's latest one is moved, not refused, as Kremio Connect moves it
	(:func:`_live_tap`, v1.914.2): it is recorded at the latest event's time. Kremio Connect makes
	that move itself against ``last_event_ms``, except for a clock-out to a provider with the
	``auto_close_end`` feature, which this one declares: there it checks only its own log and leaves
	the rest to this check. Without the move here, a live clock-out tapped within two minutes of a
	kiosk event, on a phone whose clock runs slow, was refused and the person told to add the time
	as missed time (the kremio-connect#44 review's R2-L2). It applies to every kind, so this check
	and Kremio Connect's agree for an event committed between Kremio Connect's read and the locking
	read here.
	"""
	at_ms, too_old, hold = _lateness(at_ms, received_ms, online, review_required, now)
	if too_old and kind != "out":
		raise Refusal(
			"event_too_old",
			_("This clock event is more than {0} minutes old. Add the time as missed time.").format(
				OFFLINE_MAX_AGE_MINUTES
			),
			max_age_minutes=OFFLINE_MAX_AGE_MINUTES,
		)
	if latest_ms is not None and at_ms < latest_ms:
		if _live_tap(at_ms, received_ms, online, latest_ms):
			return latest_ms, hold
		raise Refusal(
			"event_out_of_order",
			_("This clock event happened before your latest one. Add the time as missed time."),
			last_event_at=site_iso(ms_to_site_naive(latest_ms)),
		)
	return at_ms, hold


def _live_tap(at_ms, received_ms, online, latest_ms):
	"""Whether an event before the person's latest one (``at_ms < latest_ms``) is a live tap, to be
	recorded at ``latest_ms`` rather than refused.

	Kremio Connect's rule (``timeclock/actions.event_time``, kremio-connect#44): an online event, and
	the latest event not after the site's clock (``received_ms``). An online ``at_ms`` is at most
	``ONLINE_TOLERANCE_MS`` before ``received_ms``, so the move is never more than that and never past
	now. This module doesn't rely on Kremio Connect for the bound, so it checks it as well: a time
	further back than that is not a live tap, whatever the event says. A latest event after the site's
	clock (a phone that ran fast, say) is still refused, as Kremio Connect refuses it, and an offline
	event is never moved.
	"""
	received_ms = epoch_ms(received_ms, "received time")
	return bool(online) and latest_ms <= received_ms and received_ms - at_ms <= ONLINE_TOLERANCE_MS


def _lateness(at_ms, received_ms, online, review_required, now):
	"""``(at_ms, too_old, hold)``: the event's time, never after ``now``, and decision D's verdicts on
	how late it reached the site. Shared by :func:`check_event_time` and :func:`_late_clock_out`, so
	the two can never disagree about which events are held."""
	at_ms = min(epoch_ms(at_ms, "event time"), now)
	received_ms = epoch_ms(received_ms, "received time")
	late_ms = max(received_ms - at_ms, 0)
	too_old = not online and late_ms > OFFLINE_MAX_AGE_MINUTES * 60_000
	hold = (
		bool(review_required) or too_old or (not online and late_ms > OFFLINE_REVIEW_AFTER_MINUTES * 60_000)
	)
	return at_ms, too_old, hold


def _late_text(at_ms, received_ms):
	"""How late an event reached the site, for a person: minutes below two hours, then hours."""
	minutes = max((received_ms - at_ms) // 60_000, 0)
	if minutes < 120:
		return _("{0} minutes").format(minutes)
	return _("{0} h {1} min").format(minutes // 60, minutes % 60)


def _hold_reason(kind, at_ms, received_ms):
	"""What the approver reads (``time_edit_reason``). ``record_edit`` keeps only the start and end
	before the change, so for a break, which changes neither, the note itself says what changed."""
	late = _late_text(at_ms, received_ms)
	event = {
		"in": _("clock-in"),
		"pause": _("break start"),
		"resume": _("break end"),
		"switch": _("job switch"),
		"out": _("clock-out"),
	}[kind]
	text = _(
		"Kremio: a {0} at {1} was made in the app while it was offline and reached the site {2} later, "
		"so it waits for approval."
	).format(event, _site_label(at_ms), late)
	if kind in ("pause", "resume"):
		text += " " + _("The start and end don't change; the break does.")
	return text


def clock(
	user,
	kind,
	event,
	target=None,
	task=None,
	activity=None,
	note=None,
	offsite_acknowledged=False,
	break_minutes=None,
	skip_reason=None,
):
	"""Record a clock event at the time Kremio Connect accepted (``event["at_ms"]``).

	``kind`` is ``in``, ``pause``, ``resume``, ``switch`` or ``out``; ``event`` is the
	``AcceptedEvent`` as a dict. Goes through the kiosk's ``_log_time``, so every rule the kiosk
	keeps (one open interval, the site and off-site verdict, the photo gate, tracking health, the
	Timesheet sync, overlap, the submitted-day lock) holds the same way. A late offline event is
	held through the time-edit approval (``_log_time``'s ``hold_reason``), and so is a clock-out
	older than ``OFFLINE_MAX_AGE_MINUTES`` (:func:`check_event_time`).

	A held clock-out made while the interval was still open, but reaching the site after the
	hourly auto-close had ended it, replaces the auto-close's guessed end, held for approval
	(:func:`_late_clock_out`, v1.913.0). Any other clock-out after the auto-close gets the answer
	it always did: ``not_in``, or ``event_out_of_order`` when a later event exists.

	Off-site is flagged and never refused, as at the kiosk: ``offsite_unacknowledged`` is never
	raised. Returns ``ClockOutcome``'s shape.
	"""
	employee = require_employee(user)
	if kind not in ("in", "pause", "resume", "switch", "out"):
		raise BadInput(_("Unknown clock event."), field="kind")
	now = now_ms()
	received_ms = (
		epoch_ms(event.get("received_ms"), "received time") if event.get("received_ms") is not None else now
	)
	online = bool(event.get("online"))
	# Serialize this person's clock events, then read their state as it is now.
	frappe.db.get_value("Employee", employee, "name", for_update=True)
	if kind == "out":
		outcome = _late_clock_out(employee, event, received_ms, online, now)
		if outcome is not None:
			return outcome
	at_ms, hold = check_event_time(
		event.get("at_ms"),
		received_ms,
		online,
		event.get("review_required"),
		last_event_ms(user, lock=True),
		now,
		kind=kind,
	)
	active = _active_interval(employee, for_update=True)
	state = _state(active)

	lat, lng, accuracy = _anchor_fix(event)

	project = None
	if kind in ("in", "switch"):
		project = _project_target(*(target or (None, None)))
		if task:
			task_project = frappe.db.get_value("Task", task, "project")
			if task_project != project:
				raise BadInput(_("That task is not under the chosen project."), field="task")

	if kind == "in" and state != "out":
		raise Refusal("already_in", _("You're already clocked in."))
	if kind in ("pause", "switch", "out") and state == "out":
		raise Refusal("not_in", _("You're not on the clock."))
	if kind == "pause" and state != "in":
		raise Refusal("not_in", _("You're not working right now: resume first."))
	if kind == "resume" and state != "paused":
		raise Refusal("not_paused", _("You're not paused."))
	photo_status = _check_photo_gate(active["name"], skip_reason) if kind in ("switch", "out") else None

	action = {"in": "Start", "pause": "Pause", "resume": "Resume", "switch": "Switch", "out": "Stop"}[kind]
	result = _time_kiosk()._log_time(
		project=project,
		action=action,
		lat=lat,
		lng=lng,
		description=note,
		task=task,
		time_category=activity,
		skip_reason=skip_reason,
		accuracy=accuracy,
		offsite_acknowledged=1 if offsite_acknowledged else 0,
		break_minutes=break_minutes,
		at=ms_to_site_naive(at_ms),
		hold_reason=_hold_reason(kind, at_ms, received_ms) if hold else None,
		via=SOURCE,
		photo_status=photo_status,
	)
	offsite = None
	if kind in ("in", "switch", "out"):
		offsite = _offsite(result.get("offsite"))
	return {"held_for_review": hold, "offsite": offsite}


def _anchor_fix(event):
	"""The event's ``anchor`` as ``(lat, lng, accuracy)``; three Nones when it is missing, not a
	finite number or out of range."""
	anchor = event.get("anchor") or None
	if (
		anchor
		and _finite(anchor.get("lat"))
		and _finite(anchor.get("lng"))
		and _finite(anchor.get("accuracy_m"))
	):
		if -90 <= anchor["lat"] <= 90 and -180 <= anchor["lng"] <= 180 and anchor["accuracy_m"] >= 0:
			return anchor["lat"], anchor["lng"], anchor["accuracy_m"]
	return None, None, None


def _offsite(block):
	"""``log_time``'s off-site block as the contract's ``Offsite``; None when unknown."""
	if not block or block.get("flagged") is None:
		return None
	radius = flt(block.get("radius_m"))
	distance = block.get("distance_m")
	return {
		"flagged": bool(block.get("flagged")),
		"distance_m": flt(distance) if distance is not None else None,
		"radius_m": radius or None,
		"site_title": block.get("site") or None,
	}


def _check_photo_gate(interval_name, skip_reason):
	"""Refuse ``photos_required`` before ``_log_time`` runs, with the numbers the app needs.

	``photo_gate.check`` decides with the kiosk's rules, but on the uploaded photos alone: a photo
	the app still holds, or gave up on, does not count toward a clock-out made from the app. Its
	plain refusal is turned into the contract's, and the message it queued is cleared so it never
	reaches the person twice.

	Returns the verdict, which ``clock`` hands to ``_log_time`` as ``photo_status``: the kiosk's
	gate runs again there and counts a photo still on the phone, so without it a clock-out with
	too few uploaded photos and a skip reason would be stamped Captured and the reason lost.
	"""
	from erpnext_enhancements.workforce import photo_gate

	settings = _settings()
	doc = frappe.get_doc("Job Interval", interval_name)
	# The kiosk's rules, applied to the photos whose bytes are on the site (uploaded_photo_count).
	uploaded = _UploadedPhotos(doc.name, _uploaded(doc.get("photos")))
	try:
		return photo_gate.check(uploaded, skip_reason=skip_reason, settings=settings)
	except frappe.ValidationError:
		try:
			frappe.clear_last_message()
		except Exception:
			pass
		raise Refusal(
			"photos_required",
			_("Take at least {0} photo(s) of this job first.").format(photo_gate.minimum_photos(settings)),
			min=photo_gate.minimum_photos(settings),
			have=len(uploaded.photos),
			allow_skip=bool(cint(settings.get("allow_photo_skip"))),
			require_reason=bool(cint(settings.get("require_skip_reason"))),
		) from None


# --------------------------------------------------------------------------- a clock-out after the auto-close

#: Read from each candidate by :func:`_auto_closed_for`; the verdict is :func:`_auto_close_verdict`'s.
_AUTO_CLOSE_FIELDS = ["name", "start_time", "auto_close_end"]


def _auto_close_columns():
	"""False in the minutes between a deploy's new code and its ``bench migrate``."""
	try:
		return bool(frappe.db.has_column("Job Interval", "auto_close_end")) and bool(
			frappe.db.has_column("Job Interval", "late_clock_out")
		)
	except Exception:
		return False


def _late_clock_out(employee, event, received_ms, online, now):
	"""A held clock-out for an interval the auto-close already ended: the ``ClockOutcome``, or None.

	The hourly auto-close (``workforce/sweeper.py``) ends an interval nobody clocked out of with a
	guessed end, ``auto_close_end``. When the phone was offline, its clock-out can reach the site
	after that. Without this, Kremio's answer is ``not_in`` or ``event_out_of_order`` and the time
	the phone recorded is lost. With it, the phone's time replaces the guessed end, held for a
	manager's approval (:func:`_replace_auto_close_end`), and the answer is ``held_for_review``.

	All of these must hold, and anything else returns None, so ``clock`` gives the answer it always
	did:

	* the clock-out is held (:func:`_lateness`): it reached the site more than
	  ``OFFLINE_REVIEW_AFTER_MINUTES`` late while offline, is older than ``OFFLINE_MAX_AGE_MINUTES``,
	  or Kremio Connect flagged it ``review_required``. An on-time clock-out never moves an end that
	  a manager may already have read;
	* it belongs to exactly one interval, by ``event["interval_id"]`` when the event carries one,
	  else by its time (:func:`_auto_closed_for`);
	* that interval's end is still the auto-close's, the phone's time is strictly inside it, and
	  its hours are not on a submitted Timesheet (:func:`_auto_close_verdict`).

	This skips :func:`check_event_time`, on purpose: the auto-close's end, and any event after it,
	is later than the phone's clock-out by definition, so ``event_out_of_order`` would always refuse
	it. Nothing else is skipped, and only a clock-out that passes every check above gets here.

	It needs a Kremio Connect that knows the provider feature ``auto_close_end`` (0.12.0,
	kremio-connect#44 at ``924e14e``). With it, Kremio Connect checks a clock-out's order only
	against its own log for the person and no longer folds in :func:`last_event_ms`, so every other
	clock-out before it still gets ``event_out_of_order`` from :func:`check_event_time` here, except
	an online one within two minutes, which is moved to the latest event's time as Kremio Connect
	moves it (:func:`_live_tap`, v1.914.2). An older Kremio Connect ignores the feature and refuses
	such a clock-out itself, before this runs, as before.

	A repeated delivery of a clock-out already applied changes nothing and gets the same answer.
	The answer carries no off-site verdict, for that reason; the interval's end anchor has it.
	"""
	at_ms, _too_old, hold = _lateness(
		event.get("at_ms"), received_ms, online, event.get("review_required"), now
	)
	if not hold:
		return None
	found = _auto_closed_for(employee, at_ms, event.get("interval_id"))
	if found is None:
		return None
	doc, verdict = found
	if verdict == "replace":
		_replace_auto_close_end(doc, at_ms, received_ms, *_anchor_fix(event))
	return {"held_for_review": True, "offsite": None}


def _auto_closed_for(employee, at_ms, interval_id=None):
	"""``(doc, verdict)`` for the one auto-closed interval of ``employee`` whose span holds
	``at_ms``, locked for update; None when there is no such interval, more than one, or the
	verdict is None.

	``interval_id``, when the event carries one, narrows the search to that interval; it must
	still hold ``at_ms``. The candidates are found on a plain read, then the one interval is read
	again with a lock (a current read) and judged on what that read returns, so an edit a manager
	committed a moment ago is seen.
	"""
	if not _auto_close_columns():
		return None
	at = ms_to_site_naive(at_ms)
	filters = {
		"employee": employee,
		"status": "Completed",
		"auto_closed": 1,
		"start_time": ["<", at],
		"auto_close_end": [">", at],
	}
	if interval_id is not None:
		if not isinstance(interval_id, str) or not interval_id:
			return None
		filters["name"] = interval_id
	rows = frappe.get_all("Job Interval", filters=filters, fields=_AUTO_CLOSE_FIELDS, limit=2)
	if len(rows) != 1:
		return None
	doc = frappe.get_doc("Job Interval", rows[0].name, for_update=True)
	verdict = _auto_close_verdict(doc, employee, at)
	return (doc, verdict) if verdict else None


def _auto_close_verdict(doc, employee, at):
	"""What a held clock-out at ``at`` (naive site time) may do to ``doc``: ``"replace"`` its end,
	``"replay"`` (this very clock-out was already applied), or None (leave it alone).

	``"replace"`` only when the auto-close ended ``doc`` and nobody has changed its end since:

	* it is ``employee``'s, Completed and ``auto_closed``;
	* it has an ``auto_close_end`` (v1.913.0; an interval auto-closed before that has none, so it
	  never qualifies) and its ``end_time`` still equals it. A person's correction or a manager's
	  edit of the end moves ``end_time`` away from it;
	* it is not ``corrected`` (an approved Time Correction Request) and no edit of its times is
	  waiting or sent back;
	* ``start_time < at < auto_close_end``, strictly. A clock-out at the start would leave nothing,
	  and one at or after the guessed end would not move it earlier;
	* no late clock-out has replaced its end before. One does once; the same time again is a
	  repeated delivery (``"replay"``), and any other time is left alone;
	* its hours are not on a submitted Timesheet (``timesheet_lock.submitted_timesheet_for``,
	  v1.914.1). A manager's edit there is refused until the Timesheet is canceled or amended, and
	  so is the phone's clock-out, with the ``event_out_of_order`` it got before v1.913.0 and that
	  Kremio Connect's contract asks of a provider for any clock-out before ``last_event_ms`` it
	  does not take (TIMECLOCK.md, section 9). Left to :func:`_replace_auto_close_end`'s
	  ``assert_not_locked``, it was a ``frappe.ValidationError`` raised out of the provider, which
	  Kremio Connect answers as a generic ``validation_error`` rather than a clock refusal with a
	  reason. Checked last, as the only read, and after the replay check: a repeated delivery of a
	  clock-out already applied changes nothing, so it still gets its answer once the day is
	  submitted.
	"""
	from erpnext_enhancements.workforce import time_edits, timesheet_lock

	at = get_datetime(at)
	if (
		doc.get("employee") != employee
		or doc.get("status") != "Completed"
		or not cint(doc.get("auto_closed"))
		or not doc.get("auto_close_end")
		or not doc.get("start_time")
	):
		return None
	auto_close_end = get_datetime(doc.auto_close_end)
	if not get_datetime(doc.start_time) < at < auto_close_end:
		return None
	if doc.get("late_clock_out"):
		return "replay" if get_datetime(doc.late_clock_out) == at else None
	if (
		not doc.get("end_time")
		or get_datetime(doc.end_time) != auto_close_end
		or cint(doc.get("corrected"))
		or time_edits.is_held(doc)
		or timesheet_lock.submitted_timesheet_for(doc.name)
	):
		return None
	return "replace"


def _auto_close_note(at_ms, received_ms, auto_close_end):
	"""What the approver reads (``time_edit_reason``) for a late clock-out that replaced the end."""
	at = _site_label(at_ms)
	end = get_datetime(auto_close_end).strftime("%Y-%m-%d %H:%M")
	return _(
		"Kremio: the app's clock-out at {0} reached the site {1} later, after the auto-close had "
		"already ended this interval at {2}. Approving sets the end to the app's clock-out, {0}; "
		"sending it back keeps the auto-close's end, {2}."
	).format(at, _late_text(at_ms, received_ms), end)


def _replace_auto_close_end(doc, at_ms, received_ms, lat, lng, accuracy):
	"""Set ``doc``'s end to the phone's clock-out, held for approval like a hand edit.

	On a day already on a submitted Timesheet it is refused exactly as a manager's edit is
	(``timesheet_lock.assert_not_locked``), before anything changes. :func:`_auto_close_verdict`
	declines such a day first, so this only catches a Timesheet submitted in the moment between
	the two reads. Otherwise
	``time_edits.record_edit`` runs first, so the auto-close's end is what the approver sees the
	edit change from, then the end, the phone's end anchor with the kiosk's off-site verdict, and
	tracking health for the shorter span are written. The save holds the interval (Waiting, out
	of payroll), ``JobInterval.on_update`` tells the approver, and the resync takes its Timesheet
	line off until somebody decides. ``closed_via`` stays as the auto-close left it;
	``late_clock_out`` says where the end came from.

	Approving keeps this end (``time_edits.approve_time_edit``); sending it back puts the
	auto-close's end back (``time_edits.send_back_time_edit``).
	"""
	from erpnext_enhancements.workforce import time_edits, timesheet_lock

	timesheet_lock.assert_not_locked(doc)
	kiosk = _time_kiosk()
	at = ms_to_site_naive(at_ms)
	time_edits.record_edit(doc, waits=True)
	doc.time_edit_reason = _auto_close_note(at_ms, received_ms, doc.auto_close_end)
	doc.late_clock_out = at
	doc.end_time = at
	if kiosk._valid_coords(lat, lng):
		doc.end_latitude = flt(lat)
		doc.end_longitude = flt(lng)
		doc.end_accuracy = flt(accuracy)
		distance = kiosk._distance_to_site(doc, lat, lng)
		doc.end_distance_m = distance
		offsite = kiosk._is_offsite(doc, distance)
		doc.offsite_end = 1 if offsite else 0 if offsite is False else None
	kiosk._stamp_tracking_health(doc)
	doc.save(ignore_permissions=True)
	kiosk.resync_interval_timesheet(doc)


# --------------------------------------------------------------------------- open time and points


def _own_interval(employee, interval_id, fields):
	if not employee or not isinstance(interval_id, str) or not interval_id:
		return None
	return frappe.db.get_value(
		"Job Interval", {"name": interval_id, "employee": employee}, fields, as_dict=True
	)


def _span_fields():
	fields = ["name", "status", "start_time", "end_time", "last_pause_time"]
	return [*fields, "pause_log"] if _has_pause_log() else fields


def spans_for(row):
	"""The interval's open time as ``[[start_ms, end_ms or None], ...]``. Pure.

	Start to the first pause, each resume to the next pause, the last resume to the end. ``None``
	as the last end means open now. A Paused interval ends at its pause; a Completed one at its
	``end_time``, whoever closed it. An interval paused and resumed before ``pause_log`` existed
	(before v1.912.0) has no record of when, so it reads as one span from start to end.
	"""
	start = get_datetime(row.get("start_time")) if row.get("start_time") else None
	if start is None:
		return []
	if row.get("status") == "Completed":
		end = get_datetime(row["end_time"]) if row.get("end_time") else start
	elif row.get("status") == "Paused" and row.get("last_pause_time"):
		end = get_datetime(row["last_pause_time"])
	else:
		end = None

	pauses = []
	for paused_at, resumed_at in _time_kiosk()._pause_log_entries(row.get("pause_log")):
		try:
			pauses.append((get_datetime(paused_at), get_datetime(resumed_at) if resumed_at else None))
		except Exception:
			continue
	pauses.sort(key=lambda p: p[0])

	spans, cursor = [], start
	for paused_at, resumed_at in pauses:
		if cursor is None:
			break
		if paused_at > cursor:
			spans.append([cursor, paused_at])
		if resumed_at is None:
			cursor = None
		elif resumed_at > cursor:
			cursor = resumed_at
	if cursor is not None:
		spans.append([cursor, end])

	out = []
	for span_start, span_end in spans:
		if end is not None:
			if span_start >= end:
				continue
			span_end = end if span_end is None or span_end > end else span_end
		out.append([site_naive_to_ms(span_start), site_naive_to_ms(span_end) if span_end else None])
	return out


def open_spans(user, interval_id):
	"""The caller's interval's open time, read fresh on every call; None when it is not theirs."""
	_assert_session(user)
	found = employee_for(user)
	row = _own_interval(found[0] if found else None, interval_id, _span_fields())
	if not row:
		return None
	return [{"start_ms": start, "end_ms": end} for start, end in spans_for(row)]


def _inside(t_ms, spans, now):
	return any(start <= t_ms <= (end if end is not None else now + FUTURE_SKEW_MS) for start, end in spans)


def _fix_problem(fix):
	"""``invalid`` when a fix's numbers can't be a position, else None."""
	numbers = [fix.get(k) for k in ("t_ms", "lat", "lng", "accuracy_m")]
	if not all(_finite(n) for n in numbers):
		return "invalid"
	for key in ("altitude_m", "speed_mps", "heading_deg"):
		if fix.get(key) is not None and not _finite(fix.get(key)):
			return "invalid"
	if not (-90 <= fix["lat"] <= 90 and -180 <= fix["lng"] <= 180) or fix["accuracy_m"] < 0:
		return "invalid"
	if fix["t_ms"] < EARLIEST_MS:
		return "invalid"
	if FIX_SOURCE_BY_KREMIO.get(fix.get("source")) is None:
		return "invalid"
	return None


def device_summary(device):
	"""The batch's ``device`` block as one line for ``Time Kiosk Log.device_agent``, where a
	manager reading a row (or the Location Timeline's export) can tell a refused permission or a
	power saver from a dead zone."""
	device = device or {}
	parts = [f"{SOURCE} {device.get('app_version') or '?'}", str(device.get("os") or "?")]
	if device.get("model"):
		parts.append(str(device["model"]))
	parts.append(f"permission={device.get('permission') or 'unknown'}")
	parts.append(f"precise={'yes' if device.get('precise') else 'no'}")
	if device.get("power_saver") is not None:
		parts.append(f"power_saver={'yes' if device.get('power_saver') else 'no'}")
	if device.get("app_state"):
		parts.append(f"app_state={device['app_state']}")
	return "; ".join(parts)[:1000]


def points(user, interval_id, fixes, device=None, batch_uid=None):
	"""Store the caller's points for their interval, each ``uid`` once. Returns ``PointsOutcome``.

	**Never trusts the caller.** Kremio Connect keeps only points inside :func:`open_spans`; this
	refuses them again: a point of an interval that is not the caller's, or whose time is not
	inside the interval's open time, is ``outside_interval``. That includes every point after a
	clock-out made anywhere else (the kiosk, a manager, the auto-close), however the phone came
	to send it. A point whose numbers are not finite, or out of range, is ``invalid``.

	A ``uid`` already stored, or repeated in the batch, is ``duplicate`` (the app treats it as
	accepted). The id handling is the batch ingest's (``_storable_client_id``,
	``_known_client_ids``, the ``UniqueValidationError`` race). **Accuracy, inclusive:** a point
	whose ``accuracy_m`` is at or below ``min_accuracy_m`` is kept; one above it is refused
	``low_accuracy``, unless ``keep_low_accuracy_fixes`` is on, when it is stored as ``Low Accuracy``
	instead, as the kiosk stores it. Each stored point is a Time Kiosk Log row with the
	``uid`` as ``client_id``, the source mapped (``background`` is ``Background``, ``catch_up``
	``Catch-up`` ...) and the batch's device in ``device_agent``. Every point given gets exactly one
	answer.
	"""
	_assert_session(user)
	time_kiosk = _time_kiosk()
	found = employee_for(user)
	employee = found[0] if found else None
	row = _own_interval(employee, interval_id, _span_fields())
	spans = spans_for(row) if row else []
	settings = _settings()
	min_accuracy = flt(settings.get("min_accuracy_m"))
	keep_low_accuracy = bool(cint(settings.get("keep_low_accuracy_fixes")))
	now = now_ms()
	agent = device_summary(device)

	accepted, rejected, candidates, seen = [], [], [], set()
	for fix in fixes or []:
		uid = str(fix.get("uid") or "")
		key = uid.lower()
		if key in seen:
			rejected.append({"uid": uid, "reason": "duplicate"})
			continue
		seen.add(key)
		problem = _fix_problem(fix)
		if problem:
			rejected.append({"uid": uid, "reason": problem})
		elif not row or not _inside(int(fix["t_ms"]), spans, now):
			rejected.append({"uid": uid, "reason": "outside_interval"})
		else:
			candidates.append((uid, fix))

	dedupe = time_kiosk._client_id_column_exists()
	known = (
		time_kiosk._known_client_ids(
			[i for i in (time_kiosk._storable_client_id(u) for u, _f in candidates) if i]
		)
		if dedupe and candidates
		else set()
	)
	count, latest = 0, None
	for uid, fix in candidates:
		stored_id = time_kiosk._storable_client_id(uid) if dedupe else None
		if stored_id and stored_id.lower() in known:
			rejected.append({"uid": uid, "reason": "duplicate"})
			continue
		log_status = "Success"
		if min_accuracy and fix["accuracy_m"] > min_accuracy:
			if not keep_low_accuracy:
				rejected.append({"uid": uid, "reason": "low_accuracy"})
				continue
			log_status = "Low Accuracy"
		timestamp = ms_to_site_naive(int(fix["t_ms"]))
		values = {
			"doctype": "Time Kiosk Log",
			"employee": employee,
			"user": user,
			"job_interval": row.get("name"),
			"timestamp": timestamp,
			"latitude": fix["lat"],
			"longitude": fix["lng"],
			"accuracy": fix["accuracy_m"],
			"speed": fix.get("speed_mps"),
			"heading": fix.get("heading_deg"),
			"altitude": fix.get("altitude_m"),
			"device_agent": agent,
			"log_status": log_status,
			"fix_source": FIX_SOURCE_BY_KREMIO[fix["source"]],
		}
		if stored_id:
			values["client_id"] = stored_id
		try:
			frappe.get_doc(values).insert(ignore_permissions=True)
		except frappe.UniqueValidationError:
			if not stored_id:
				raise
			# A request carrying this point stored it between the look-up and this insert. Its
			# queued "must be unique" message is for nobody.
			frappe.clear_last_message()
			rejected.append({"uid": uid, "reason": "duplicate"})
			known.add(stored_id.lower())
			continue
		accepted.append(uid)
		if stored_id:
			known.add(stored_id.lower())
		if log_status in time_kiosk.TRACKED_STATUSES:
			count += 1
			latest = timestamp if latest is None or timestamp > latest else latest
	if count:
		time_kiosk._touch_interval_fixes(row.get("name"), count, latest)

	active = _active_interval(employee) if employee else None
	return {
		"accepted": accepted,
		"rejected": rejected,
		"state": _state(active),
		"interval_id": active.get("name") if active else None,
	}


# --------------------------------------------------------------------------- summary


def summary(user):
	"""What the kiosk's clock-out sheet shows (``get_shift_summary``), for the app's."""
	require_employee(user)
	from erpnext_enhancements.workforce import photo_gate

	data = _time_kiosk().get_shift_summary()
	settings = _settings()
	gate_on = photo_gate.gate_enabled(settings)
	minimum = photo_gate.minimum_photos(settings) if gate_on else 0
	have = uploaded_photo_count(data.get("interval"))
	paused = 0
	if data.get("interval"):
		row = (
			frappe.db.get_value(
				"Job Interval",
				data["interval"],
				["status", "total_paused_seconds", "last_pause_time"],
				as_dict=True,
			)
			or {}
		)
		paused = flt(row.get("total_paused_seconds"))
		if row.get("status") == "Paused" and row.get("last_pause_time"):
			paused += max((now_datetime() - get_datetime(row["last_pause_time"])).total_seconds(), 0)
	return {
		"worked_seconds": cint(data.get("today_seconds")),
		"interval_seconds": cint(data.get("interval_seconds")),
		"paused_seconds": int(paused),
		"intervals": [data["interval"]] if data.get("interval") else [],
		"sites": list(data.get("sites") or []),
		"photos": {"min": minimum, "have": have},
		"tracking": {
			"fix_count": cint(data.get("fix_count")),
			"last_fix_at": site_iso(data.get("last_fix_at")),
			"coverage_pct": data.get("coverage_pct"),
		},
		"warnings": ["photos_required"] if gate_on and have < minimum else [],
	}


# --------------------------------------------------------------------------- photos


class _UploadedPhotos:
	"""A Job Interval as ``photo_gate`` reads it (``name``, ``photos``), holding only the uploaded
	photos, so the gate's own rules decide a Kremio clock-out without being copied here."""

	def __init__(self, name, photos):
		self.name = name
		self.photos = photos


def _uploaded(rows):
	"""The photo rows whose bytes are on the site."""
	return [r for r in rows or [] if getattr(r, "upload_status", None) == "Uploaded"]


def uploaded_photo_count(interval_name):
	"""Photos on the interval whose bytes are on the site: the one figure the Kremio app is told
	(``interval.photo_count``, ``summary.photos.have``, every photo answer) and the one its
	clock-out is held to (:func:`_check_photo_gate`), so the app's gate and ``clock`` never
	disagree. Pending and Failed photos don't count here. The kiosk's own gate still counts Pending
	(``photo_gate.CAPTURED_STATES``): it registers a photo at the shutter and uploads it later."""
	if not interval_name:
		return 0
	try:
		return cint(
			frappe.db.count(
				"Job Interval Photo",
				{"parenttype": "Job Interval", "parent": interval_name, "upload_status": "Uploaded"},
			)
		)
	except Exception:
		return 0


def _own_interval_doc(employee, interval_id):
	if not _own_interval(employee, interval_id, "name"):
		frappe.throw(_("You can only add photos to your own jobs."), frappe.PermissionError)
	return frappe.get_doc("Job Interval", interval_id)


def _photo_result(response, interval_id):
	return {
		"status": str(response.get("upload_status") or "Pending").lower(),
		"photo_count": uploaded_photo_count(interval_id),
	}


def photo(user, interval_id, uid, captured_ms, fix=None, caption=None, failed=False):
	"""Register a job photo before its bytes arrive, through the kiosk's ``record_job_photo``
	(idempotent on ``uid``). It counts toward ``photo_count`` and the clock-out's photo gate once its
	bytes arrive (:func:`photo_upload`); the kiosk's own gate counts it from now."""
	employee = require_employee(user)
	captured_ms = epoch_ms(captured_ms, "capture time")
	_own_interval_doc(employee, interval_id)
	lat = lng = None
	if fix and not _fix_problem({**fix, "source": fix.get("source") or "anchor"}):
		lat, lng = fix["lat"], fix["lng"]
	response = _time_kiosk().record_job_photo(
		job_interval=interval_id,
		client_uid=str(uid),
		caption=caption,
		captured_on=captured_ms,
		lat=lat,
		lng=lng,
		upload_failed=1 if failed else None,
	)
	return _photo_result(response, interval_id)


def _photo_kind(file_name, content):
	"""The image type ``content`` is, when its extension and its first bytes agree; else None."""
	ext = PHOTO_EXTENSIONS.get(file_name.rsplit(".", 1)[-1].lower() if "." in file_name else "")
	head = bytes(content[:16])
	sniffed = None
	if head.startswith(b"\xff\xd8\xff"):
		sniffed = "jpg"
	elif head.startswith(b"\x89PNG\r\n\x1a\n"):
		sniffed = "png"
	elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
		sniffed = "webp"
	elif head[4:8] == b"ftyp" and head[8:12] in (
		b"heic",
		b"heix",
		b"hevc",
		b"heim",
		b"heis",
		b"mif1",
		b"msf1",
	):
		sniffed = "heic"
	return ext if ext and ext == sniffed else None


def photo_upload(user, interval_id, uid, file_name, content):
	"""Store a registered photo's bytes on the caller's own interval, private, and mark it uploaded.

	Kremio Connect's generic attachment upload needs write permission on the document, and a
	technician only reads Job Interval, so this writes the File itself: after checking the interval
	is the caller's and the photo was registered on it, with ``ignore_permissions``, private, an
	image by both name and content, and no bigger than ``MAX_PHOTO_BYTES`` (Kremio Connect has
	already held it to the site's maximum file size). The File is attached to the interval, which is
	what the kiosk's ``record_job_photo`` then accepts (``_assert_kiosk_file``). A photo already
	uploaded answers the same again and stores nothing twice.
	"""
	employee = require_employee(user)
	doc = _own_interval_doc(employee, interval_id)
	uid = str(uid)
	row = next((r for r in (doc.get("photos") or []) if r.client_uid == uid), None)
	if row is None:
		raise BadInput(_("Register the photo before uploading it."), field="uid")
	if row.upload_status == "Uploaded" and row.file_doc:
		file_url = frappe.db.get_value("File", row.file_doc, "file_url")
		return {"status": "uploaded", "photo_count": len(_uploaded(doc.get("photos"))), "file_url": file_url}

	content = bytes(content or b"")
	if not content or len(content) > MAX_PHOTO_BYTES:
		raise BadInput(_("The photo is empty or too large."), max_bytes=MAX_PHOTO_BYTES)
	if not isinstance(file_name, str) or "/" in file_name or "\\" in file_name or file_name.startswith("."):
		raise BadInput(_("The file name can't contain a path."), field="file_name")
	kind = _photo_kind(file_name, content)
	if not kind:
		raise BadInput(_("Only JPEG, PNG, HEIC or WebP photos can be uploaded."), field="file_name")

	safe_uid = _SAFE_NAME.sub("", uid)[:36] or "photo"
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{_SAFE_NAME.sub('-', interval_id)}-{safe_uid}.{kind}",
			"attached_to_doctype": "Job Interval",
			"attached_to_name": interval_id,
			"is_private": 1,
			"content": content,
		}
	)
	file_doc.insert(ignore_permissions=True)
	response = _time_kiosk().record_job_photo(
		job_interval=interval_id, client_uid=uid, file_name=file_doc.name
	)
	result = _photo_result(response, interval_id)
	result["file_url"] = file_doc.file_url
	return result


# --------------------------------------------------------------------------- the kiosk in Kremio's Apps

_KREMIO_REQUEST = re.compile(r"^/api/(v\d+/)?method/kremio_connect\.")


def kiosk_in_kremio_apps():
	"""``has_permission`` of the ``/kiosk`` entry in ``hooks.kremio_web_apps``.

	True only for a user with an Employee, and only during a request to Kremio Connect's API. The
	entry lives in a Kremio-only hook rather than ``add_to_apps_screen``, which Frappe reads for its
	own apps screen, for where a person lands after signing in (``apps.get_default_path``) and for
	the Flow launcher (``flow/launcher.get_app_roots``, which calls no ``has_permission``), all at
	v16.63.2. Nothing else reads ``kremio_web_apps``, so this check is the second guard, not the
	only one.
	"""
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", None) or ""
	if not _KREMIO_REQUEST.match(path):
		return False
	return bool(employee_for(frappe.session.user))
