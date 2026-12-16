"""Time-tracking kiosk + geolocation backend.

Whitelisted API powering the standalone Time Kiosk PWA (``public/js/kiosk/``
and the offline service worker ``www/kiosk-sw.js``), plus the manager
"Location Timeline" Desk page
(``workforce/page/location_timeline/location_timeline.js``). The page
context ``www/kiosk.py`` calls ``get_kiosk_bootstrap``.

Core flow: ``log_time`` opens/pauses/resumes/switches/stops "Job Interval"
documents; on completion an interval is synced into a Draft Timesheet
(``sync_interval_to_timesheet``). Geolocation points are streamed in batches
into "Time Kiosk Log" and visualised per interval.

What was added in v1.480.0 (the kiosk / location overhaul), and where the
logic actually lives — this file stays the HTTP surface:

- clock-in / clock-out **anchor fixes**, the resolved **site**
  (``workforce/sites.py``) and the off-site flag;
- **tracking health** per interval (``workforce/tracking_health.py``, pure
  functions), stamped at close and kept live by ``log_geolocation_batch``;
- **position** and the permlevel-1 **pay/cost** block
  (``workforce/costing.py``), stamped at Start and recomputed by the interval's
  own ``validate``;
- the technician's own views — ``get_my_day``, ``get_my_history``,
  ``get_my_trail``, ``get_shift_summary`` — and **time correction requests**
  (``workforce/corrections.py`` reviews them);
- the manager views — ``get_live_positions``, ``get_employees_for_timeline``,
  an extended ``get_location_history`` and ``export_location_history``.

Security:
        - The employee is derived from the SESSION user, never trusted from the
          client, for every endpoint that reads or writes an employee's own data
          (``_session_employee`` / ``_resolve_employee`` rejects a mismatched
          claimed employee).
        - The legacy ``log_geolocation`` single-point endpoint also takes the
          employee from the session; a supplied ``employee`` is honoured only for
          a ``TIMELINE_MANAGER_ROLES`` holder.
        - The kiosk's project and visit lookups (``get_tasks_for_project``,
          ``get_maintenance_context``, ``get_my_visits_today``,
          ``get_nearby_visit``) answer only a session that resolves to an
          Employee, and the first two also check Project read.
        - Manager views are role-gated on ``TIMELINE_MANAGER_ROLES`` (System
          Manager / HR Manager / Projects Manager — the Location Timeline page's
          own role list, and ``tests/test_location_timeline_page.py`` pins the
          two equal); everyone else sees only their own rows.
        - Writes use ``ignore_permissions=True`` after the session-based checks.

Scheduler: ``purge_old_location_logs`` runs daily (hooks.py) to enforce the
configured retention window (0 = keep forever, the default since v1.480.0).
Settings come from the "Time Kiosk Settings" Single DocType.
"""

import csv
import io
import json
import re
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as _xml_escape

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime, nowdate

from erpnext_enhancements.workforce import client_time, costing, photo_gate, sites, tracking_health
from erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings import (
    get_settings,
)
from erpnext_enhancements.workforce.tracking_health import haversine_m

# Roles allowed to view *anyone's* location history, live positions and the
# employee picker. Everyone else can only view their own. Kept here (rather
# than in Settings) so it can't be widened from the UI. Must equal the roles on
# workforce/page/location_timeline/location_timeline.json.
TIMELINE_MANAGER_ROLES = {"System Manager", "HR Manager", "Projects Manager"}

#: Hard field allowlist for update_interval_times.
#: 36 fields on Job Interval are read_only: 1, and read_only is a Desk hint rather than a server gate.
#: A generic setter here would let a technician clear their own offsite_start, auto_closed or tracking_health.
#: ``time_category`` joined the list in v1.488.0. It is safe in a way the rest are not: it is
#: something the technician *chose* in the first place and is asked for on every clock-in, so
#: letting them correct it claims nothing they could not have claimed at the time. It is here
#: rather than only in the reviewed correction flow because the kiosk now creates intervals by
#: hand, and an activity typed into the wrong row otherwise needed a reviewer to fix.
ALLOWED_UPDATE_FIELDS = {"start_time", "end_time", "time_category"}

#: Log statuses that are real fixes. ``Offline Sync`` is a fix the phone took while it had no
#: connection (geo.js tags it from ``navigator.onLine``): a position like any other, and for a
#: long time the one status that was stored and then counted by nothing — not coverage, not the
#: trail, not the map. ``Low Accuracy`` rows prove the phone was reporting (they count toward
#: coverage) but are excluded from distance and stop detection, where a 300 m fix would invent
#: movement.
TRACKED_STATUSES = ("Success", "Offline Sync", "Low Accuracy")
#: The fixes precise enough for distance, dwell and stop detection, and for the GPX export.
#: ``log_geolocation_batch`` gives an ``Offline Sync`` fix the same coordinate and accuracy checks
#: as a ``Success`` one (a poor one is stored as ``Low Accuracy``), so it belongs here.
PRECISE_STATUSES = ("Success", "Offline Sync")
#: The statuses ``log_geolocation_batch`` holds to the coordinate and accuracy checks.
POSITION_STATUSES = PRECISE_STATUSES

#: Stop detection on the timeline: a run of fixes within this radius lasting
#: at least this long is "stayed put".
STOP_RADIUS_M = 40
STOP_MIN_MINUTES = 5

# Back-compat alias: ``_haversine_m`` moved to workforce/tracking_health.py so
# the pure trail functions have no reason to import frappe.
_haversine_m = haversine_m


@frappe.whitelist(methods=["POST"])
def log_time(project=None, action=None, lat=None, lng=None, description=None, task=None,
             time_category=None, skip_reason=None, accuracy=None, offsite_acknowledged=None,
             break_minutes=None):
    """
    Logs time for the current employee.
    action: "Start", "Stop", "Pause", "Resume", "Switch"

    ``lat``/``lng``/``accuracy`` are the ANCHOR fix the kiosk took for this
    event (a deliberate high-accuracy read, see ``KioskGeo.anchorFix``). On
    Start / Switch-new they become the start anchor and are compared against
    the project site (``workforce/sites.py``) — outside the geofence sets
    ``offsite_start``, whether or not the kiosk warned. ``offsite_acknowledged``
    records that the technician saw the warning and clocked in anyway. On
    Stop / Switch-old they become the end anchor. ``break_minutes`` is the
    preset chosen on Pause; informational only.

    ``skip_reason`` is only consulted by the two actions that END an interval
    ("Switch" and "Stop"). When the job-photo capture gate is on
    (``workforce/photo_gate.py``), those two actions throw unless the interval
    carries the configured minimum number of photos or a skip reason is supplied.

    The gate runs HERE, on the server, on purpose. The kiosk PWA prompts for a
    photo too, but that prompt runs on a field device that is offline half the
    day and serving a cached bundle of unknown age — client-side validation there
    is a suggestion, not enforcement.

    Pause/Resume are deliberately NOT gated: pausing for lunch is not the end of
    a job, and demanding a photo for it would train everybody to skip.

    Returns ``{"status", "message", "doc", "offsite": {"flagged", "distance_m",
    "radius_m", "site"}}`` — the off-site block describes the start anchor for
    Start/Switch and the end anchor for Stop.

    The work is :func:`_log_time`'s. This signature is the kiosk PWA's contract
    (and Triton's, through ``clock_in_with_stashed_fix``) and is not widened: an
    HTTP caller can never choose the time an event is recorded at.
    """
    return _log_time(
        project=project,
        action=action,
        lat=lat,
        lng=lng,
        description=description,
        task=task,
        time_category=time_category,
        skip_reason=skip_reason,
        accuracy=accuracy,
        offsite_acknowledged=offsite_acknowledged,
        break_minutes=break_minutes,
    )


def _log_time(project=None, action=None, lat=None, lng=None, description=None, task=None,
              time_category=None, skip_reason=None, accuracy=None, offsite_acknowledged=None,
              break_minutes=None, at=None, hold_reason=None, via=None, photo_status=None):
    """``log_time``'s work, with four things only server code may ask for (v1.912.0).

    Not whitelisted. Kremio's time clock (``workforce/time_clock.py``, through the
    provider in ``kremio_actions/time_clock.py``) calls it for a clock event the
    phone made, possibly offline:

    - ``at``: the naive site-local datetime to record the event at, instead of
      now. Kremio Connect has already checked it is no more than 12 h old and not
      before the person's latest event. ``None`` is now, which is what ``log_time``
      always passes; anything else that is not a ``datetime`` is refused, so a bad
      value can never quietly become now.
    - ``hold_reason``: the event reached the site too late to be applied silently
      (more than 10 minutes after it happened). Every interval it changes is held
      through the time-edit approval (``workforce/time_edits.record_edit``): it
      waits as an edit, out of payroll and off the Timesheet, until an approver
      decides it, and the reason is what the approver reads. An interval already
      waiting keeps its earlier reason, and this one is added below it.
    - ``via``: stamped as ``opened_via`` on an interval this opens and as
      ``closed_via`` on one it closes (``"Kremio"``).
    - ``photo_status``: the caller's own photo verdict for a Switch or Stop.
      Kremio counts only uploaded photos, so it can find the minimum not met
      where the kiosk's gate, which also counts a photo still on the phone,
      passes. The kiosk's gate still runs first and still refuses, and
      ``_photo_verdict`` lets the caller's verdict replace only Captured with
      Skipped, so the person's skip reason is kept. It never loosens the gate.

    Pause and Resume also keep ``pause_log``, each pause's start and end, so that
    an interval's open time can be told exactly (``workforce/time_clock.open_spans``).
    That is written for the kiosk's pauses too: the same interval may be paused at
    the kiosk and tracked from the phone.
    """
    if not action:
        frappe.throw(_("Action is required."))
    if at is not None and not isinstance(at, datetime):
        frappe.throw(_("The time of a clock event must be a date and time."))

    user = frappe.session.user
    employee = frappe.db.get_value("Employee", {"user_id": user}, "name")

    if not employee:
        frappe.throw(_("No Employee record found for this user ({0}).").format(user), frappe.PermissionError)

    now_dt = at or now_datetime()

    def hold(doc, added=False):
        # Called BEFORE the change is written: record_edit keeps the times before it.
        if not hold_reason:
            return
        from erpnext_enhancements.workforce import time_edits

        # An interval still waiting keeps the reason the approver has not read yet: a
        # held pause and then a held resume both show, and so does a hand edit's reason.
        earlier = (doc.get("time_edit_reason") or "").strip() if time_edits.is_held(doc) else ""
        time_edits.record_edit(doc, added=added)
        doc.time_edit_reason = f"{earlier}\n{hold_reason}" if earlier and hold_reason not in earlier else hold_reason

    def stamp_via(doc, field):
        if via:
            doc.set(field, via)

    if action == "Start":
        if not project:
            frappe.throw(_("Project is required to start work."))

        # Serialize concurrent "Start"s for this employee. Lock the Employee row first
        # (it always exists, so it actually serializes — a FOR UPDATE on the zero-match
        # Job Interval query would lock nothing and let both racers through), then read
        # the interval state as a current read so the second request sees the first's
        # committed insert instead of its own older snapshot. Without this, two devices
        # (or a retried request racing its original) both pass the check and both open an
        # interval, and every later Pause/Stop then acts on an arbitrary one.
        frappe.db.get_value("Employee", employee, "name", for_update=True)
        existing = frappe.db.get_value(
            "Job Interval",
            {"employee": employee, "status": ["in", ["Open", "Paused"]]},
            "name",
            for_update=True,
        )
        if existing:
            frappe.throw(_("You already have an active job interval. Please stop or switch it first."))

        resolved_time_category = time_category or frappe.db.get_single_value("Time Kiosk Settings", "default_time_category")
        if not resolved_time_category:
            frappe.throw(_("Activity type is required. Please pick one."))
        doc = _new_interval(employee, project, task, resolved_time_category, description, now_dt,
                            lat, lng, accuracy, offsite_acknowledged)
        stamp_via(doc, "opened_via")
        hold(doc, added=True)
        doc.insert(ignore_permissions=True)
        return {"status": "success", "message": "Work started.", "doc": doc.name,
                "offsite": _offsite_payload(doc, "start")}

    elif action == "Pause":
        open_interval = frappe.db.get_value("Job Interval", {"employee": employee, "status": "Open"}, "name")
        if not open_interval:
            frappe.throw(_("No open job found to pause."))

        doc = frappe.get_doc("Job Interval", open_interval)
        hold(doc)
        doc.status = "Paused"
        doc.last_pause_time = now_dt
        doc.planned_break_minutes = cint(break_minutes) or None
        doc.pause_log = _pause_log_opened(doc.get("pause_log"), now_dt)
        doc.save(ignore_permissions=True)
        return {"status": "success", "message": "Work paused.", "doc": doc.name,
                "offsite": _offsite_payload(doc, None)}

    elif action == "Resume":
        paused_interval = frappe.db.get_value("Job Interval", {"employee": employee, "status": "Paused"}, "name")
        if not paused_interval:
            frappe.throw(_("No paused job found to resume."))

        doc = frappe.get_doc("Job Interval", paused_interval)
        hold(doc)
        if doc.last_pause_time:
            pause_duration = (now_dt - get_datetime(doc.last_pause_time)).total_seconds()
            doc.total_paused_seconds = flt(doc.total_paused_seconds) + pause_duration

        doc.status = "Open"
        doc.last_pause_time = None
        doc.pause_log = _pause_log_closed(doc.get("pause_log"), now_dt)
        doc.save(ignore_permissions=True)
        return {"status": "success", "message": "Work resumed.", "doc": doc.name,
                "offsite": _offsite_payload(doc, None)}

    elif action == "Switch":
        if not project:
            frappe.throw(_("Project is required to switch work."))

        active_interval = frappe.db.get_value("Job Interval", {"employee": employee, "status": ["in", ["Open", "Paused"]]}, ["name", "status", "last_pause_time"], as_dict=True)

        if active_interval:
            doc = frappe.get_doc("Job Interval", active_interval.name)
            # Gate BEFORE any mutation: a throw here must leave the outgoing
            # interval open, or a rejected switch would silently close the job
            # the technician is still standing on.
            verdict = _photo_verdict(photo_gate.check(doc, skip_reason=skip_reason), photo_status)
            hold(doc)
            stamp_via(doc, "closed_via")
            _close_interval(doc, now_dt, lat, lng, accuracy, verdict, skip_reason)

        resolved_time_category = time_category or frappe.db.get_single_value("Time Kiosk Settings", "default_time_category")
        if not resolved_time_category:
            frappe.throw(_("Activity type is required. Please pick one."))
        new_doc = _new_interval(employee, project, task, resolved_time_category, description, now_dt,
                                lat, lng, accuracy, offsite_acknowledged)
        stamp_via(new_doc, "opened_via")
        hold(new_doc, added=True)
        new_doc.insert(ignore_permissions=True)
        return {"status": "success", "message": "Task switched.", "doc": new_doc.name,
                "offsite": _offsite_payload(new_doc, "start")}

    elif action == "Stop":
        active_interval = frappe.db.get_value("Job Interval", {"employee": employee, "status": ["in", ["Open", "Paused"]]}, ["name", "status", "last_pause_time"], as_dict=True)

        if not active_interval:
            frappe.throw(_("No active job found to stop."))

        doc = frappe.get_doc("Job Interval", active_interval.name)
        # As with Switch: gate before mutating, so a refused clock-out leaves the
        # interval open rather than half-closed.
        verdict = _photo_verdict(photo_gate.check(doc, skip_reason=skip_reason), photo_status)
        hold(doc)
        stamp_via(doc, "closed_via")
        _close_interval(doc, now_dt, lat, lng, accuracy, verdict, skip_reason)

        return {"status": "success", "message": "Work stopped.", "doc": doc.name,
                "offsite": _offsite_payload(doc, "end")}

    else:
        frappe.throw(_("Invalid action. Must be 'Start', 'Stop', 'Pause', 'Resume', or 'Switch'."))


def _photo_verdict(kiosk_verdict, caller_verdict):
    """The photo verdict to stamp: the kiosk gate's, or Skipped where a server caller
    counting fewer photos found the minimum not met (``_log_time``'s ``photo_status``).
    Only Captured becomes Skipped; nothing a caller passes can turn a refusal or a
    Skipped into a pass (v1.912.0)."""
    if caller_verdict == photo_gate.STATUS_SKIPPED and kiosk_verdict == photo_gate.STATUS_CAPTURED:
        return photo_gate.STATUS_SKIPPED
    return kiosk_verdict


def _pause_log_entries(raw):
    """``Job Interval.pause_log`` as ``[[paused_at, resumed_at or None], ...]`` strings, oldest
    first. Anything unreadable is an empty log: the log refines an interval's open time, and an
    interval with no log is read from its other fields (``workforce/time_clock.open_spans``)."""
    if not raw:
        return []
    try:
        entries = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    return [list(e[:2]) for e in entries if isinstance(e, list | tuple) and len(e) >= 2 and e[0]]


def _pause_log_opened(raw, paused_at):
    """The log with a pause starting at ``paused_at`` (v1.912.0)."""
    entries = _pause_log_entries(raw)
    entries.append([str(paused_at), None])
    return json.dumps(entries, separators=(",", ":"))


def _pause_log_closed(raw, resumed_at):
    """The log with its last open pause ended at ``resumed_at``. A log with no open pause (the
    interval was paused before the log existed) is left as it is (v1.912.0)."""
    entries = _pause_log_entries(raw)
    if entries and entries[-1][1] is None:
        entries[-1][1] = str(resumed_at)
    return json.dumps(entries, separators=(",", ":")) if entries else raw


def _pause_windows(raw):
    """``pause_log`` as ``[(paused_at, resumed_at or None), ...]`` datetimes, for tracking health:
    a break is not a gap in the trail (v1.930.1). An unreadable entry is skipped, and an interval
    with no log (paused before v1.912.0) is scored as before, from start to end."""
    windows = []
    for paused_at, resumed_at in _pause_log_entries(raw):
        try:
            windows.append((get_datetime(paused_at), get_datetime(resumed_at) if resumed_at else None))
        except Exception:
            continue
    return windows


def _with_pause_log(fields):
    """``fields`` and ``pause_log``, where Job Interval has that column (v1.912.0 added it)."""
    try:
        has_log = bool(frappe.db.has_column("Job Interval", "pause_log"))
    except Exception:
        has_log = False
    return [*fields, "pause_log"] if has_log else list(fields)



@frappe.whitelist(methods=["POST"])
def close_interval_for_employee(employee=None, skip_reason=None, source="Triton"):
    caller_emp = _session_employee()
    
    if not employee or employee == caller_emp:
        target_employee = caller_emp
    else:
        if not set(frappe.get_roles(frappe.session.user)).intersection(TIMELINE_MANAGER_ROLES):
            frappe.throw(_("Not permitted to close intervals for other employees."), frappe.PermissionError)
        target_employee = employee
        
    if not target_employee:
        frappe.throw(_("Employee is required."))

    now_dt = now_datetime()
    
    frappe.db.get_value("Employee", target_employee, "name", for_update=True)
    active = frappe.db.get_value("Job Interval", {"employee": target_employee, "status": ["in", ["Open", "Paused"]]}, "name", for_update=True)
    
    if not active:
        frappe.throw(_("No active job found to stop."))
        
    doc = frappe.get_doc("Job Interval", active)
    
    photo_status = photo_gate.resolve(doc, skip_reason=skip_reason)
    
    doc.closed_via = source
    doc.closed_requested_by = frappe.session.user if target_employee != caller_emp else None
    doc.unanchored_close = 1
    
    _close_interval(doc, now_dt, None, None, None, photo_status, skip_reason)
    
    return {
        "status": "success",
        "message": "Work stopped.",
        "doc": doc.name,
        "offsite": _offsite_payload(doc, "end"),
        "closed_via": doc.closed_via,
        "closed_requested_by": doc.closed_requested_by,
        "unanchored_close": doc.unanchored_close
    }


# ---------------------------------------------------------------------------
# The location stash (Triton clock-in)
# ---------------------------------------------------------------------------
#
# Triton may clock somebody IN, and clocking in demands a real browser fix. The
# coordinates must therefore reach the server WITHOUT passing through the
# language model.
#
# A lat/lng supplied as an MCP *tool argument* is a number the model typed. It is
# forgeable and hallucinable, which is exactly what a geofence anchor must never
# be — and it cannot physically arrive that way in any case: the widget's POST
# body is a closed contract, frappe silently drops POST keys absent from the
# Python signature, and ``triton_chat.stream_query`` flattens its structured
# context into prompt *text* before Triton ever sees it.
#
# So the browser hands the fix straight to this endpoint over the user's own
# session, and the clock-in tool reads it back server-side for the calling user
# and nobody else. There is deliberately NO way to stash a fix for another user,
# and no identifier is handed out that could travel through a transcript as a
# bearer token.
#
# The TTL is short on purpose: a fix is evidence of where somebody is standing
# now, not a standing permission.
#
# Note the stash lives in ``frappe.cache()``, which the production deploy
# FLUSHDBs. That is harmless here and fails safe — a lost stash means "share your
# location again", never a wrong anchor.

LOCATION_STASH_TTL_SEC = 120
NO_LOCATION_FIX_MSG = (
    "No recent location fix. Open the Triton widget in ERPNext, share your "
    "location, and try again."
)


def _location_stash_key(user=None):
    return f"ee_kiosk_location_fix::{user or frappe.session.user}"


@frappe.whitelist(methods=["POST"])
def stash_location_fix(lat=None, lng=None, accuracy=None):
    """Record the caller's own browser geolocation fix for ``LOCATION_STASH_TTL_SEC``.

    Keyed by ``frappe.session.user``. A caller can only ever stash for themselves.
    Returns ``{"ok": True, "expires_in": <seconds>}``.
    """
    if not _valid_coords(lat, lng):
        frappe.throw(_("A valid latitude and longitude are required."))

    payload = {
        "lat": flt(lat),
        "lng": flt(lng),
        "accuracy": flt(accuracy) if accuracy not in (None, "") else None,
        "stamped_at": str(now_datetime()),
    }
    frappe.cache().set_value(
        _location_stash_key(), json.dumps(payload), expires_in_sec=LOCATION_STASH_TTL_SEC
    )
    return {"ok": True, "expires_in": LOCATION_STASH_TTL_SEC}


def get_stashed_location_fix(user=None):
    """The caller's stashed fix, or ``None`` when there is none or it has expired.

    Not whitelisted: this is read server-side by the clock-in path. Nothing may
    ask the server to hand a location back out to a client.
    """
    raw = frappe.cache().get_value(_location_stash_key(user))
    if not raw:
        return None
    try:
        fix = json.loads(raw if isinstance(raw, str) else frappe.safe_decode(raw))
    except Exception:
        return None
    if not _valid_coords(fix.get("lat"), fix.get("lng")):
        return None
    return fix


def consume_stashed_location_fix(user=None):
    """Read the stash and delete it. A fix authorises exactly one clock-in, so a
    second attempt has to be backed by a second, freshly-taken fix."""
    fix = get_stashed_location_fix(user)
    if fix is not None:
        frappe.cache().delete_value(_location_stash_key(user))
    return fix


@frappe.whitelist(methods=["POST"])
def clock_in_with_stashed_fix(project=None, task=None, time_category=None,
                              description=None, offsite_acknowledged=None, source="Triton"):
    """Clock the CALLER in, anchored to the fix their browser stashed.

    Never accepts an ``employee`` argument: a supervisor's phone is not the crew
    member's, and opening a job is precisely what the geofence exists to prove.
    On-behalf is clock-OUT only (``close_interval_for_employee``).

    No stash, no clock-in — the refusal carries ``NO_LOCATION_FIX_MSG`` so an
    assistant can relay it verbatim.
    """
    fix = consume_stashed_location_fix()
    if not fix:
        frappe.throw(_(NO_LOCATION_FIX_MSG))

    result = log_time(
        project=project,
        action="Start",
        lat=fix["lat"],
        lng=fix["lng"],
        accuracy=fix.get("accuracy"),
        description=description,
        task=task,
        time_category=time_category,
        offsite_acknowledged=offsite_acknowledged,
    )

    if result.get("doc"):
        # Provenance, stamped after the fact rather than threaded through
        # log_time: that signature is the kiosk PWA's contract and is not widened
        # for this. db_set writes the one column without re-running validate,
        # which would recompute the pay block for no reason.
        doc = frappe.get_doc("Job Interval", result["doc"])
        doc.db_set("opened_via", source, update_modified=False)
    result["opened_via"] = source
    return result


def _new_interval(employee, project, task, time_category, description, now_dt,
                  lat, lng, accuracy, offsite_acknowledged):
    """An unsaved Job Interval for a Start / Switch-new, with the start anchor,
    the resolved site, the off-site verdict, the position and the pay rate stamped."""
    doc = frappe.get_doc({
        "doctype": "Job Interval",
        "employee": employee,
        "project": project,
        "task": task,
        "time_category": time_category,
        "start_time": now_dt,
        "status": "Open",
        "latitude": lat,
        "longitude": lng,
        "description": description,
        "total_paused_seconds": 0.0,
    })
    doc.start_accuracy = flt(accuracy) if accuracy not in (None, "") else None
    doc.offsite_acknowledged = cint(offsite_acknowledged)

    site = None
    try:
        site = sites.site_coordinates(project)
    except Exception:
        frappe.log_error(title=f"Time Kiosk: site lookup failed for {project}")
    if site:
        doc.site_latitude = site["lat"]
        doc.site_longitude = site["lng"]
        doc.site_source = site["source"]
        doc.site_radius_m = cint(site["radius_m"])
    else:
        doc.site_radius_m = sites.geofence_radius_m()

    distance = _distance_to_site(doc, lat, lng)
    doc.start_distance_m = distance
    offsite = _is_offsite(doc, distance)
    doc.offsite_start = 1 if offsite else 0 if offsite is False else None

    costing.stamp_position(doc)
    costing.stamp_cost(doc)
    return doc


def _close_interval(doc, now_dt, lat, lng, accuracy, photo_status, skip_reason):
    """Close ``doc`` (Stop / Switch-old): end time, end anchor, off-site verdict,
    photo verdict, tracking health, save (validate stamps the cost), Timesheet sync."""
    if doc.status == "Paused" and doc.last_pause_time:
        doc.end_time = doc.last_pause_time
    else:
        doc.end_time = now_dt
    doc.status = "Completed"

    if _valid_coords(lat, lng):
        doc.end_latitude = flt(lat)
        doc.end_longitude = flt(lng)
        doc.end_accuracy = flt(accuracy) if accuracy not in (None, "") else None
    else:
        doc.end_latitude = None
        doc.end_longitude = None
        doc.end_accuracy = None

    distance = _distance_to_site(doc, lat, lng)
    doc.end_distance_m = distance
    offsite = _is_offsite(doc, distance)
    doc.offsite_end = 1 if offsite else 0 if offsite is False else None

    photo_gate.stamp(doc, photo_status, skip_reason=skip_reason)
    _stamp_tracking_health(doc)
    doc.save(ignore_permissions=True)
    sync_interval_to_timesheet(doc)


def _distance_to_site(doc, lat, lng):
    # Null Island failure: previously, missing lat/lng (None) was converted to 0.0 by flt().
    # This caused the distance to be measured from the site to Null Island (0,0),
    # returning ~11,160,000 m. As a result, an unknown location silently became a confident
    # but false "off-site" verdict (offsite_end = 1). We now require valid coords.
    if not _valid_coords(lat, lng) or not (doc.site_latitude or doc.site_longitude):
        return None
    return round(haversine_m(lat, lng, doc.site_latitude, doc.site_longitude))


def _is_offsite(doc, distance):
    if distance is None:
        return None
    radius = cint(doc.site_radius_m)
    return bool(radius > 0 and distance > radius)


def _offsite_payload(doc, phase):
    """The ``offsite`` block ``log_time`` returns: the start anchor's verdict for
    Start/Switch, the end anchor's for Stop, and a neutral block for Pause/Resume."""
    radius = cint(getattr(doc, "site_radius_m", None))
    site_title = None
    if getattr(doc, "site_latitude", None) or getattr(doc, "site_longitude", None):
        site_title = frappe.db.get_value("Project", doc.project, "project_name") or doc.project
    if phase == "start":
        flagged = bool(doc.offsite_start) if doc.offsite_start is not None else None
        distance = doc.start_distance_m
    elif phase == "end":
        flagged = bool(doc.offsite_end) if doc.offsite_end is not None else None
        distance = doc.end_distance_m
    else:
        flagged, distance = False, None
    return {
        "flagged": flagged,
        "distance_m": cint(distance) if distance is not None else None,
        "radius_m": radius,
        "site": site_title,
    }


def sync_interval_to_timesheet(interval_doc):
    """
    Syncs a completed Job Interval to a Timesheet.

    The new Timesheet Detail line carries ``costing_rate`` / ``costing_amount``
    from the interval's burdened rate (``workforce/costing.py``) — ERPNext's own
    ``TimesheetDetail.update_cost`` keeps a non-zero costing_rate and, for a
    line with no activity type, computes nothing at all — and
    ``custom_job_interval`` (fixture Custom Field) so a correction can find the
    line again (``resync_interval_timesheet``).

    An interval whose hand edit is waiting for approval, or was sent back
    (``workforce/time_edits.py``), gets no line: a Timesheet is what the day's
    submit locks and what the project's labour actuals sum, and neither may count
    hours nobody has approved. Its approval re-syncs it.
    """
    from erpnext_enhancements.workforce import time_edits

    try:
        if time_edits.is_held(interval_doc):
            interval_doc.db_set("sync_status", time_edits.HELD_SYNC_STATUS)
            return

        employee = interval_doc.employee
        project = interval_doc.project

        if not project:
            interval_doc.db_set("sync_status", "Skipped - No Project")
            return

        start_time = get_datetime(interval_doc.start_time)
        end_time = get_datetime(interval_doc.end_time)

        # ERPNext v16 recomputes Timesheet Detail hours from (to_time - from_time) on
        # every save, so subtracting pause time from `hours` alone is silently discarded
        # and the paused time gets billed. Compress the LOGGED window to the billable
        # duration instead — the real clock-out stays on the Job Interval. This also makes
        # the idempotency check below match on re-sync, since stored hours now equal `hours`.
        billable_seconds = max(
            (end_time - start_time).total_seconds() - flt(interval_doc.total_paused_seconds), 0.0
        )
        hours = billable_seconds / 3600.0
        billable_end = start_time + timedelta(seconds=billable_seconds)

        date_key = start_time.date()

        # Find existing Draft Timesheet for this employee and date
        filters = {
            "employee": employee,
            "status": "Draft",
            "start_date": ["<=", date_key],
            "end_date": [">=", date_key]
        }

        timesheet_name = frappe.db.get_value("Timesheet", filters, "name")

        new_log = {
            "project": project,
            "task": interval_doc.task,
            "hours": hours,
            "activity_type": interval_doc.time_category or None,
            "from_time": start_time,
            "to_time": billable_end,
            "description": interval_doc.description or "Synced from Job Interval"
        }

        rate = flt(getattr(interval_doc, "burdened_rate", None))
        if rate:
            new_log["costing_rate"] = rate
            new_log["costing_amount"] = round(rate * hours, 2)
        if _timesheet_detail_has_interval_link():
            new_log["custom_job_interval"] = interval_doc.name

        if timesheet_name:
            # Optimized idempotency check using database lookup
            exists = frappe.db.exists("Timesheet Detail", {
                "parent": timesheet_name,
                "project": project,
                "from_time": start_time,
                "hours": ["between", [hours - 0.001, hours + 0.001]]
            })

            if not exists:
                ts_doc = frappe.get_doc("Timesheet", timesheet_name)
                ts_doc.append("time_logs", new_log)
                ts_doc.save(ignore_permissions=True)
                # Ensure ts_doc object is available for subsequent note update
            else:
                # If it already exists, we still need the name for update_timesheet_note
                ts_doc = frappe._dict({"name": timesheet_name})

        else:
            # Create new Timesheet
            ts_doc = frappe.get_doc({
                "doctype": "Timesheet",
                "employee": employee,
                "start_date": date_key,
                "end_date": date_key,
                "time_logs": [new_log]
            })
            ts_doc.insert(ignore_permissions=True)

        # Update Timesheet Note (Aggregate all notes for the day)
        if ts_doc.name:
            update_timesheet_note(ts_doc.name, employee, start_time)

        # Update Job Interval sync status
        interval_doc.db_set("sync_status", "Synced")

    except Exception as e:
        frappe.log_error(
            title="Time Kiosk Sync Error",
            message=f"Failed to sync Job Interval {interval_doc.name} to Timesheet: {e!s}",
        )
        # Update Job Interval sync status to Failed
        interval_doc.db_set("sync_status", "Failed")


def _timesheet_detail_has_interval_link():
    """``has_column`` takes a DOCTYPE and RAISES on an unknown table, hence the guard."""
    try:
        return frappe.db.has_column("Timesheet Detail", "custom_job_interval")
    except Exception:
        return False


def find_timesheet_line(interval_doc):
    """The Timesheet Detail row this interval produced, as ``{name, parent,
    docstatus}`` or None. Keyed on ``custom_job_interval`` when the column exists,
    else on the (employee, project, from_time) triple the sync writes."""
    if _timesheet_detail_has_interval_link():
        row = frappe.db.get_value(
            "Timesheet Detail",
            {"custom_job_interval": interval_doc.name, "parenttype": "Timesheet"},
            ["name", "parent", "docstatus"],
            as_dict=True,
        )
        if row:
            return row
    if not interval_doc.start_time or not interval_doc.project:
        return None
    rows = frappe.db.sql(
        """
        select td.name, td.parent, td.docstatus
        from `tabTimesheet Detail` td
        inner join `tabTimesheet` ts on ts.name = td.parent
        where ts.employee = %(employee)s and td.project = %(project)s and td.from_time = %(from_time)s
        order by td.docstatus desc
        limit 1
        """,
        {"employee": interval_doc.employee, "project": interval_doc.project,
         "from_time": get_datetime(interval_doc.start_time)},
        as_dict=True,
    )
    return rows[0] if rows else None


def resync_interval_timesheet(interval_doc):
    """Remove the Draft Timesheet line this interval produced and sync it again.

    For an approved correction: the times or project moved, so the old line is
    wrong. The line is found by ``custom_job_interval`` (or the triple), removed
    from its Draft Timesheet — the Timesheet is deleted when that was its only
    line, since ERPNext refuses to save an empty one — and ``sync_interval_to_timesheet``
    re-adds it on the right day. Refuses (returns False) when the line sits on a
    SUBMITTED Timesheet; the caller is expected to have checked and said so.
    """
    line = find_timesheet_line(interval_doc)
    if line and cint(line.docstatus) == 1:
        return False
    if line:
        try:
            ts_doc = frappe.get_doc("Timesheet", line.parent)
            remaining = [row for row in ts_doc.time_logs if row.name != line.name]
            if remaining:
                ts_doc.time_logs = []
                for row in remaining:
                    ts_doc.append("time_logs", row.as_dict())
                ts_doc.save(ignore_permissions=True)
            else:
                frappe.delete_doc("Timesheet", ts_doc.name, ignore_permissions=True)
        except Exception as e:
            frappe.log_error(
                title="Time Kiosk Sync Error",
                message=f"Failed to remove Timesheet line for {interval_doc.name}: {e!s}",
            )
            interval_doc.db_set("sync_status", "Failed")
            return False
    if interval_doc.status == "Completed" and interval_doc.end_time:
        sync_interval_to_timesheet(interval_doc)
    return True


def update_timesheet_note(timesheet_name, employee, date_obj):
    """
    Aggregates all Job Interval notes for the given employee and date,
    then updates the Timesheet's 'note' field.
    """
    try:
        if hasattr(date_obj, 'date'):
             date_val = date_obj.date()
        else:
             # If it's already a date object or string, handle accordingly
             # For robustness, we assume date_obj is datetime or date
             date_val = get_datetime(date_obj).date()

        # Define day range
        start_of_day = date_val.strftime("%Y-%m-%d 00:00:00")
        end_of_day = date_val.strftime("%Y-%m-%d 23:59:59.999999")

        intervals = frappe.get_all("Job Interval",
            filters={
                "employee": employee,
                "start_time": ["between", (start_of_day, end_of_day)]
            },
            fields=["project", "description"],
            order_by="start_time asc"
        )

        notes = []
        for interval in intervals:
            if interval.get("description"):
                project_name = interval.get("project")
                # Optional: Fetch project title if needed, but ID is standard
                # project_title = frappe.db.get_value("Project", project_name, "project_name") or project_name

                note_line = f"{project_name} - {interval.get('description')}"
                notes.append(note_line)

        if notes:
            final_note = "\n".join(notes)
            frappe.db.set_value("Timesheet", timesheet_name, "note", final_note)

    except Exception as e:
        frappe.log_error(title="Time Kiosk Sync Error", message=f"Failed to update Timesheet note: {e!s}")


# ---------------------------------------------------------------------------
# Tracking health
# ---------------------------------------------------------------------------

def _fix_times(job_interval, statuses=TRACKED_STATUSES):
    """Timestamps of the interval's real fixes, oldest first."""
    if not job_interval:
        return []
    rows = frappe.get_all(
        "Time Kiosk Log",
        filters={"job_interval": job_interval, "log_status": ["in", list(statuses)]},
        pluck="timestamp",
        order_by="timestamp asc",
    )
    return [get_datetime(t) for t in rows if t]


def _health_inputs(settings=None):
    settings = settings or get_settings()
    return {
        "gap_minutes": cint(settings.get("tracking_gap_minutes")) or 15,
        "tracking_enabled": bool(cint(settings.get("enable_tracking"))),
    }


def _stamp_tracking_health(doc, settings=None):
    """Score ``doc``'s trail and write the result onto it (not saved). Returns the
    dict ``tracking_health.compute_health`` produced. Never raises: an interval
    that cannot be scored still has to close."""
    try:
        end = get_datetime(doc.end_time) if doc.end_time else now_datetime()
        result = tracking_health.compute_health(
            get_datetime(doc.start_time), end, _fix_times(doc.name), **_health_inputs(settings),
            pauses=_pause_windows(doc.get("pause_log")),
        )
    except Exception:
        frappe.log_error(title=f"Time Kiosk: tracking health failed for {doc.name}")
        return None
    doc.fix_count = cint(result["fix_count"])
    doc.last_fix_at = result["last_fix_at"]
    doc.gap_minutes = flt(result["gap_minutes"])
    doc.tracking_coverage_pct = flt(result["coverage_pct"])
    doc.tracking_health = result["health"]
    return result


@frappe.whitelist(methods=["POST"])
def refresh_tracking_health(job_interval):
    """Recompute one interval's tracking health from the Time Kiosk Log and save
    it. Managers, or the interval's own employee. Returns the stored dict."""
    if not job_interval:
        frappe.throw(_("Job Interval is required."))
    doc = frappe.get_doc("Job Interval", job_interval)
    if not _can_view_employee_logs(doc.employee):
        frappe.throw(_("Not permitted to refresh this interval."), frappe.PermissionError)
    result = _stamp_tracking_health(doc)
    doc.save(ignore_permissions=True)
    return {
        "fix_count": doc.fix_count,
        "last_fix_at": doc.last_fix_at,
        "gap_minutes": doc.gap_minutes,
        "coverage_pct": doc.tracking_coverage_pct,
        "health": doc.tracking_health,
        "computed": bool(result),
    }


@frappe.whitelist()
def get_current_status():
    """
    Returns the current active interval for the logged in user.
    Also returns employee info even if no interval is open.
    """
    user = frappe.session.user
    employee = frappe.db.get_value("Employee", {"user_id": user}, "name")

    result = {}
    if employee:
        result["employee"] = employee

    if not employee:
        # If no employee record, we can't really do anything
        return None

    # Get open or paused interval
    interval = frappe.db.get_value("Job Interval", {
        "employee": employee,
        "status": ["in", ["Open", "Paused"]]
    }, ["name", "project", "task", "start_time", "description", "status", "time_category",
        "total_paused_seconds", "last_pause_time",
        # v1.480.0: what the Working view shows and what the tracking chip reads.
        "position", "position_tier", "planned_break_minutes", "last_fix_at", "fix_count",
        "site_latitude", "site_longitude", "site_radius_m", "start_distance_m",
        "offsite_start", "tracking_health"], as_dict=True)

    if interval:
        # Use dictionary access for compatibility with plain dicts (in case of custom queries/mocks)
        project_title = frappe.db.get_value("Project", interval.get("project"), "project_name")
        interval["project_title"] = project_title or interval.get("project")

        if interval.get("task"):
            task_title = frappe.db.get_value("Task", interval.get("task"), "subject")
            interval["task_title"] = task_title or interval.get("task")

        interval["attachments"] = frappe.get_all(
            "File",
            filters={"attached_to_doctype": "Job Interval", "attached_to_name": interval.get("name")},
            fields=["name", "file_name", "file_url"]
        )

        # Photos that count toward the capture gate. Pending rows are included:
        # the photo was taken, the bytes are still on the device. The client is
        # told the number so it can prompt accurately, but it only ever raises
        # its own count from this — an offline capture the server has not heard
        # about yet must not be un-counted by a status refresh.
        interval["photo_count"] = _gate_photo_count(interval.get("name"))

        # Merge interval data into result
        result.update(interval)
        return result

    # Return at least the employee ID if idle
    return result

@frappe.whitelist()
def get_projects():
    """
    Returns list of active projects.
    Filters by 'is_active' = 'Yes' if field exists, else 'status' = 'Open'.
    """
    try:
        meta = frappe.get_meta("Project")
        has_is_active = any(f.fieldname == 'is_active' for f in meta.fields)
    except Exception:
        # Fallback if meta cannot be loaded (unlikely)
        has_is_active = False

    if has_is_active:
        return frappe.get_list("Project",
            filters={"is_active": "Yes"},
            fields=["name", "project_name"])
    else:
        # Fallback to standard status
        return frappe.get_list("Project",
            filters={"status": "Open"},
            fields=["name", "project_name"])


@frappe.whitelist()
def get_kiosk_options():
    """Picker options for the standalone kiosk PWA (which has no desk Link controls):
    active projects and activity types as [{value, label}] lists, the employee's
    recent projects, and the geofence radius.

    Projects additionally carry ``lat``/``lng`` when a site resolves for them
    (``workforce/sites.py``: Maintenance Profile, linked Address, or the
    Project's own geocoded coordinates) — the kiosk's picker uses them to sort
    nearest-site-first and show a distance badge, and to warn before an off-site
    clock-in. ``value`` is the Project docname (PRJ-#####), which the picker also
    matches against, so technicians can search by project number as well as
    title. ``recent_projects`` is the last 10 distinct projects this employee
    clocked into, newest first."""
    projects_raw = get_projects()
    coords = {}
    try:
        coords = sites.site_coordinates_bulk([p["name"] for p in projects_raw])
    except Exception:
        frappe.log_error(title="Time Kiosk: site_coordinates_bulk failed")
    projects = []
    for p in projects_raw:
        item = {"value": p["name"], "label": p.get("project_name") or p["name"]}
        site = coords.get(p["name"])
        if site:
            item["lat"] = site["lat"]
            item["lng"] = site["lng"]
        projects.append(item)
    activity_types = [
        {"value": a["name"], "label": a["name"]}
        for a in frappe.get_all("Activity Type", fields=["name"], order_by="name asc")
    ]

    recent = []
    employee = _session_employee()
    if employee:
        recent = [
            r.project
            for r in frappe.db.sql(
                """
                select project, max(start_time) as last_start
                from `tabJob Interval`
                where employee = %(employee)s and coalesce(project, '') != ''
                group by project
                order by last_start desc
                limit 10
                """,
                {"employee": employee},
                as_dict=True,
            )
        ]

    return {
        "projects": projects,
        "activity_types": activity_types,
        "recent_projects": recent,
        "radius_m": sites.geofence_radius_m(),
    }


def _require_project_read(project):
    """Refuse unless ``project`` is a name the session user may read as a Project."""
    if not isinstance(project, str) or not frappe.has_permission("Project", "read", doc=project):
        frappe.throw(_("You cannot open that project."), frappe.PermissionError)


@frappe.whitelist()
def get_tasks_for_project(project):
    """Open tasks under a project as [{value, label}] for the kiosk task picker.

    The session must resolve to an Employee who can read the Project (the same
    projects ``get_projects`` lists for the picker)."""
    _require_session_employee()
    if not project:
        return []
    _require_project_read(project)
    return [
        {"value": t["name"], "label": t.get("subject") or t["name"]}
        for t in frappe.get_all(
            "Task",
            filters={"project": project},
            fields=["name", "subject"],
            order_by="modified desc",
            limit_page_length=200,
        )
    ]


@frappe.whitelist()
def get_maintenance_context(project=None, since=None):
    """The kiosk's endpoint for :func:`maintenance_context`.

    The session must resolve to an Employee who can read the Project. Server code
    (``tasks.nudge_unsubmitted_maintenance_forms``) calls
    :func:`maintenance_context` directly.
    """
    _require_session_employee()
    if not project:
        return {"required": False}
    _require_project_read(project)
    return maintenance_context(project=project, since=since)


def maintenance_context(project=None, since=None):
    """Maintenance-form context for the kiosk's active job card.

    Called by the kiosk PWA when a technician is clocked into a project, and
    again before clock-out / project-switch. A project "has maintenance" when
    it carries an Active Sapphire Maintenance Contract or resolves to an
    Active maintenance form template (project- or customer-scoped).

    Args:
        project (str): Project name (docname).
        since (str, optional): Datetime (the interval's clock-in). When given,
            ``submitted_since`` reports whether the session user submitted a
            Sapphire Maintenance Record for the project after that moment —
            the basis for the "no form submitted" clock-out warning.

    Returns:
        dict: {"required": False} when the project has no maintenance; else {
            "required": True,
            "contract": Active contract name or None,
            "draft": the project's open *regular* (unlabelled) draft or None,
            "form_route": desk URL for the regular visit — the Visit Wizard
                when that draft exists, else a prefilled new-record desk route
                (project/customer/contract/technician as query params ->
                frappe.route_options; the wizard needs an existing record, so
                the create path stays on the desk form),
            "forms": [{label, route, draft}] — the regular visit first (the
                same route as ``form_route``), then one entry per open
                labelled draft (Winterization, Seasonal Startup, Extra Visit,
                Chemistry Follow-Up), newest first,
            "submitted_since": bool (False when ``since`` not given),
        }
    """
    if not project:
        return {"required": False}

    contract = frappe.db.get_value(
        "Sapphire Maintenance Contract",
        {"project": project, "status": "Active"},
        ["name", "visit_shape"],
        as_dict=True,
    )
    if not contract:
        from erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record import (
            resolve_template,
        )
        if not resolve_template(project=project):
            return {"required": False}

    # The regular visit comes first, then each labelled draft by name. Opening
    # the newest draft of any kind meant that once a Winterization draft
    # existed, the kiosk opened it every time and the day's regular visit
    # could not be started (Myers Mortuary, v1.574.1).
    drafts = frappe.get_all(
        "Sapphire Maintenance Record",
        filters={"project": project, "docstatus": 0},
        fields=["name", "visit_label"],
        order_by="modified desc",
    )
    draft = next((d.name for d in drafts if not d.visit_label), None)
    labelled = [d for d in drafts if d.visit_label]
    alone = not labelled

    if draft:
        form_route = "/desk/visit-wizard/" + draft
        regular_label = _("Open the draft form") if alone else _("Open the regular visit form")
    else:
        from urllib.parse import urlencode

        params = {"project": project, "technician": frappe.session.user}
        customer = frappe.db.get_value("Project", project, "customer")
        if customer:
            params["customer"] = customer
        if contract:
            params["maintenance_contract"] = contract.name
        form_route = "/app/sapphire-maintenance-record/new?" + urlencode(params)
        regular_label = _("New maintenance form") if alone else _("New regular visit form")

    forms = [{"label": regular_label, "route": form_route, "draft": draft}]
    forms.extend(
        {
            "label": _("Open the {0} form").format(d.visit_label),
            "route": "/desk/visit-wizard/" + d.name,
            "draft": d.name,
        }
        for d in labelled
    )

    submitted_since = False
    if since:
        user = frappe.session.user
        # A crew member's visit counts too (P1.8): any of them may fill it in and send it, so a
        # helper whose lead submitted the form has nothing left to submit.
        or_filters = [["technician", "=", user], ["owner", "=", user]]
        from erpnext_enhancements.sapphire_maintenance.visit_crew import crew_record_names

        crewed = crew_record_names(
            user, docstatus=1, project=project, modified_since=get_datetime(since), limit=20
        )
        if crewed:
            or_filters.append(["name", "in", crewed])
        submitted_since = bool(frappe.get_all(
            "Sapphire Maintenance Record",
            filters={
                "project": project,
                "docstatus": 1,
                "modified": [">=", get_datetime(since)],
            },
            or_filters=or_filters,
            limit=1,
        ))

    return {
        "required": True,
        "contract": contract.name if contract else None,
        "draft": draft,
        "form_route": form_route,
        "forms": forms,
        "submitted_since": submitted_since,
    }


@frappe.whitelist()
def get_my_visits_today():
    """Open maintenance visit drafts for the kiosk's "Today's Visits" list.

    Draft Sapphire Maintenance Records that are unassigned, assigned to the
    session user, or that have the session user on their crew (P1.8: a helper
    sees the visits they are booked on, and any crew member may fill one in).
    The predictive scheduler creates them as bare headers.
    Returns [{name, project, project_title, serial_no, visit_label, route}],
    oldest first, capped at 10.
    """
    from erpnext_enhancements.sapphire_maintenance.visit_crew import crew_record_names

    # Staff only. Empty rather than an error for anybody else: the Visit Wizard's
    # picker asks for this alongside other lists and must still draw.
    if not _session_employee():
        return []

    user = frappe.session.user
    or_filters = [["technician", "=", user], ["technician", "is", "not set"]]
    crewed = crew_record_names(user, docstatus=0, limit=50)
    if crewed:
        or_filters.append(["name", "in", crewed])
    drafts = frappe.get_all(
        "Sapphire Maintenance Record",
        filters={"docstatus": 0},
        or_filters=or_filters,
        fields=["name", "project", "serial_no", "visit_label"],
        order_by="creation asc",
        limit=10,
    )
    projects = {d.project for d in drafts if d.project}
    titles = {}
    if projects:
        titles = dict(frappe.get_all(
            "Project",
            filters={"name": ["in", list(projects)]},
            fields=["name", "project_name"],
            as_list=True,
        ))
    for d in drafts:
        d["project_title"] = titles.get(d.project) or d.project
        d["route"] = "/desk/visit-wizard/" + d.name
    return drafts


@frappe.whitelist()
def get_nearby_visit(lat=None, lng=None):
    """Geofenced clock-in suggestion for the idle kiosk.

    Compares the device position against Sapphire Maintenance Profile site
    coordinates; within the configured radius (ERPNext Enhancements Settings >
    Site Geofence Radius, 0 = disabled), returns the nearest site that has a
    visit waiting — an open draft record, or an Active contract feature due
    within 7 days. Returns None when there is nothing to suggest, and for a
    session that does not resolve to an Employee.
    """
    if not _session_employee():
        return None
    if not lat or not lng:
        return None
    radius = cint(frappe.db.get_single_value("ERPNext Enhancements Settings", "geofence_radius_m"))
    if not radius:
        return None

    lat, lng = flt(lat), flt(lng)
    sites_rows = frappe.get_all(
        "Sapphire Maintenance Profile",
        filters={"latitude": ["!=", 0], "longitude": ["!=", 0]},
        fields=["project", "latitude", "longitude"],
    )

    best = None
    for site in sites_rows:
        distance = _haversine_m(lat, lng, site.latitude, site.longitude)
        if distance <= radius and (best is None or distance < best[0]):
            best = (distance, site.project)
    if not best:
        return None

    distance, project = best
    has_visit = frappe.db.exists("Sapphire Maintenance Record", {"project": project, "docstatus": 0})
    if not has_visit:
        contract = frappe.db.get_value(
            "Sapphire Maintenance Contract", {"project": project, "status": "Active"}, "name"
        )
        if not contract:
            return None
        has_visit = frappe.db.exists(
            "Sapphire Contract Feature",
            {"parent": contract, "next_visit_date": ["<=", add_days(frappe.utils.nowdate(), 7)]},
        )
    if not has_visit:
        return None

    return {
        "project": project,
        "project_title": frappe.db.get_value("Project", project, "project_name") or project,
        "distance_m": round(distance),
    }


@frappe.whitelist(methods=["POST"])
def link_attachment(file_name, project=None, task=None):
    """
    After a file is uploaded to a Job Interval, duplicate the File record so
    the same attachment is also visible on the linked Project and Task.

    ``file_name`` is the File's docname, and the File must be attached to one of
    the caller's own intervals. The copies go to THAT interval's Project and
    Task (v1.753.1); ``project`` and ``task`` are ignored. They were trusted
    until then, and the copies are inserted with ``ignore_permissions``, so a
    caller could hang a file on any Project or Task. A page cached before that
    release still sends them.

    Every copy is private (v1.753.1). The kiosk uploaded these public until then:
    photographs of customers' property at an unauthenticated ``/files/`` URL. An
    original that still arrives public, from a page cached before that release,
    is made private first (``_make_kiosk_file_private``).
    """
    original = frappe.get_doc("File", file_name)
    employee = _session_employee()
    interval = None
    if original.attached_to_doctype == "Job Interval" and original.attached_to_name:
        interval = frappe.db.get_value(
            "Job Interval", original.attached_to_name, ["employee", "project", "task"], as_dict=True
        )
    if not employee or not interval or interval.employee != employee:
        frappe.throw(_("You can only add files to your own jobs."), frappe.PermissionError)

    # Outside the try on purpose: if this save fails after Frappe has moved the
    # file, the request must roll back, because that rollback is what moves it back.
    _make_kiosk_file_private(original)

    try:
        targets = [("Project", interval.project)]
        if interval.task:
            targets.append(("Task", interval.task))

        for doctype, docname in targets:
            if not docname:
                continue
            already_linked = frappe.db.exists("File", {
                "file_url": original.file_url,
                "attached_to_doctype": doctype,
                "attached_to_name": docname
            })
            if not already_linked:
                linked = frappe.get_doc({
                    "doctype": "File",
                    "file_url": original.file_url,
                    "file_name": original.file_name,
                    "attached_to_doctype": doctype,
                    "attached_to_name": docname,
                    "folder": original.folder,
                    "is_private": 1
                })
                linked.insert(ignore_permissions=True)

        return {
            "status": "success",
            "name": original.name,
            "file_name": original.file_name,
            "file_url": original.file_url
        }
    except Exception as e:
        frappe.log_error(
            title="Time Kiosk Attachment Error", message=f"Failed to link attachment {file_name}: {e!s}"
        )
        return {"status": "error", "message": str(e)}


# ---------------------------------------------------------------------------
# Job photos (WP-2 capture gate / WP-3 routing)
# ---------------------------------------------------------------------------

def _gate_photo_count(job_interval):
    """Photos on an interval that satisfy the capture gate, without loading it.

    Returns 0 rather than raising on a bench where the child table has not been
    created yet — a time clock nobody can read the status of is worse than a
    missing number.
    """
    if not job_interval:
        return 0
    try:
        if not frappe.db.table_exists("Job Interval Photo"):
            return 0
        return frappe.db.count("Job Interval Photo", {
            "parent": job_interval,
            "parenttype": "Job Interval",
            "upload_status": ["in", list(photo_gate.CAPTURED_STATES)],
        })
    except Exception:
        return 0


@frappe.whitelist(methods=["POST"])
def record_job_photo(job_interval=None, client_uid=None, file_name=None, caption=None,
                     captured_on=None, lat=None, lng=None, upload_failed=None):
    """Register or update one photo on a Job Interval.

    Called by the kiosk PWA twice for the same photo in the normal offline case:

    1. **At capture**, immediately, with only ``client_uid``. The row lands with
       ``upload_status = "Pending"`` and the capture gate is satisfied from that
       moment — before a single byte has moved. That is the whole point: crews
       work sites with no signal, and the requirement is that the job was
       photographed, not that an upload completed on schedule.
    2. **After the upload succeeds**, with ``file_name`` (the File docname
       frappe's upload endpoint returned). The same row flips to ``Uploaded``.

    ``client_uid`` is minted on the DEVICE at capture time and is what makes this
    idempotent: a queued upload that retries over a flaky link updates its row
    instead of piling up duplicates. It is required for exactly that reason.

    ``upload_failed`` marks a row Failed and bumps its attempt counter, mirroring
    the ``sync_status`` / ``sync_attempts`` pattern already on Job Interval.

    Permission model: the interval must belong to the session employee. A
    manager cannot post photos as somebody else through this endpoint — same rule
    as ``log_geolocation_batch``.
    """
    if not client_uid:
        frappe.throw(_("A client capture id is required."))
    client_uid = str(client_uid)[:140]

    employee = _session_employee()
    if not employee:
        frappe.throw(_("No Employee record found for this user."), frappe.PermissionError)

    doc = _resolve_own_interval(job_interval, employee)

    row = None
    for existing in (doc.get("photos") or []):
        if existing.client_uid == client_uid:
            row = existing
            break
    if row is None:
        row = doc.append("photos", {"client_uid": client_uid})
        row.captured_on = _parse_timestamp(captured_on)
        if _valid_coords(lat, lng):
            row.latitude = lat
            row.longitude = lng

    if caption:
        row.caption = str(caption)[:140]

    if cint(upload_failed):
        row.upload_status = "Failed"
        row.sync_attempts = cint(row.sync_attempts) + 1
    elif file_name:
        attached = _attach_photo_file(row, file_name, doc)
        row.upload_status = "Uploaded" if attached else "Pending"
    elif not row.upload_status:
        row.upload_status = "Pending"

    # Keep the roll-up flag honest on every write, not just at close: the Job
    # Photo Compliance report reads it, and a stale flag there is worse than none.
    if hasattr(doc, "photos_pending_upload"):
        doc.photos_pending_upload = 1 if photo_gate.has_unsettled_uploads(doc) else 0

    doc.save(ignore_permissions=True)

    if row.upload_status == "Uploaded" and row.file_doc:
        # WP-3: fan the File out to the Project and mirror it into the customer's
        # Drive folder. Enqueued, never inline — Drive is a third-party API and a
        # technician's clock-out must not wait on it.
        frappe.enqueue(
            "erpnext_enhancements.workforce.photo_routing.route_job_photo",
            queue="long",
            job_interval=doc.name,
            file_name=row.file_doc,
            enqueue_after_commit=True,
        )

    return {
        "status": "success",
        "job_interval": doc.name,
        "client_uid": client_uid,
        "upload_status": row.upload_status,
        "photos_captured": photo_gate.photos_captured(doc),
    }


@frappe.whitelist()
def get_pending_photo_uploads(job_interval=None):
    """Client capture ids the server is still waiting on, for this employee.

    Lets a reinstalled or reset PWA reconcile its local queue against reality
    instead of re-uploading everything (or, worse, dropping photos it thinks it
    already sent).
    """
    employee = _session_employee()
    if not employee:
        return {"pending": []}

    filters = {"employee": employee}
    if job_interval:
        filters["name"] = job_interval

    intervals = frappe.get_all("Job Interval", filters=filters, pluck="name", limit=200,
                               order_by="creation desc")
    if not intervals:
        return {"pending": []}

    rows = frappe.get_all(
        "Job Interval Photo",
        filters={"parent": ["in", intervals], "parenttype": "Job Interval",
                 "upload_status": ["in", list(photo_gate.UNSETTLED_STATES)]},
        fields=["parent as job_interval", "client_uid", "upload_status", "sync_attempts"],
        limit=500,
    )
    return {"pending": rows}


def _resolve_own_interval(job_interval, employee):
    """The interval a photo belongs to: the named one, or the employee's active one."""
    if job_interval:
        doc = frappe.get_doc("Job Interval", job_interval)
        if doc.employee != employee:
            frappe.throw(_("You can only add photos to your own jobs."), frappe.PermissionError)
        return doc

    active = frappe.db.get_value(
        "Job Interval", {"employee": employee, "status": ["in", ["Open", "Paused"]]}, "name"
    )
    if not active:
        frappe.throw(_("No active job to attach a photo to."))
    return frappe.get_doc("Job Interval", active)


def _attach_photo_file(row, file_name, interval):
    """Point ``row`` at an uploaded File, re-asserting privacy. Returns True on success.

    ``is_private`` is re-asserted rather than trusted: these are photographs of
    customers' property, and a public file URL is unauthenticated and effectively
    permanent. Same reasoning as ``fountain_move/photos.py``.
    """
    try:
        file_doc = frappe.get_doc("File", file_name)
    except frappe.DoesNotExistError:
        # The upload did not land. Leave the row Pending so the device retries
        # rather than recording a photo that does not exist.
        return False

    # Before anything is written: the privacy flip below moves the file on disk.
    _assert_kiosk_file(file_doc, interval.name)
    _make_kiosk_file_private(file_doc)

    row.file_doc = file_doc.name
    row.image = file_doc.file_url
    if not row.captured_on:
        row.captured_on = file_doc.creation

    # Anchor the File to the interval so it is reachable from the job record even
    # if the child row is later removed.
    if not file_doc.attached_to_doctype:
        frappe.db.set_value("File", file_doc.name, {
            "attached_to_doctype": "Job Interval",
            "attached_to_name": interval.name,
        }, update_modified=False)

    return True


def _assert_kiosk_file(file_doc, interval_name):
    """Refuse a File the caller did not upload to this job (v1.753.1).

    Allowed: a File attached to the interval itself, which is where both kiosk
    upload paths put it, or one the caller uploaded that is attached to nothing
    yet. The caller must already be known to own ``interval_name``.

    Until v1.753.1 any File docname was accepted. ``record_job_photo`` would make
    it private (moving the bytes, and repointing every File that shares its
    ``content_hash``), anchor it to the caller's interval if it was unattached,
    and fan it out to the Project, all for a file that was never theirs.

    Not enough on its own: a row of the caller's own can point at somebody
    else's public bytes (``upload_file`` takes a bare ``file_url``). The privacy
    flip checks that separately, in ``_make_kiosk_file_private``.
    """
    if interval_name and file_doc.attached_to_doctype == "Job Interval" \
            and file_doc.attached_to_name == interval_name:
        return
    if not file_doc.attached_to_doctype and file_doc.owner == frappe.session.user:
        return
    frappe.throw(_("You can only use files you uploaded to this job."), frappe.PermissionError)


def _make_kiosk_file_private(file_doc):
    """Make a kiosk File private, unless its bytes are in use elsewhere (v1.753.1).

    Frappe moves the bytes into ``private/files`` and repoints every File that
    shares the ``content_hash``. A public kiosk row can share a website asset's
    bytes and URL: frappe's upload reuses an existing URL for identical bytes,
    and ``upload_file`` takes a bare ``file_url`` (16.53.0 guards only private
    URLs). Moving it would take the asset off the public site. So the flip
    happens only when every other row with those bytes is one of the
    uploader's own kiosk rows (``kiosk_files.why_not_movable``); otherwise the
    call is refused and nothing moves.

    Public Files are not refused outright: a page cached before v1.753.1 still
    uploads public, and refusing would leave its upload public and uncopied.
    """
    if cint(file_doc.is_private):
        return
    # Imported here, not at the top: suites that load this module stub the
    # workforce package with only the modules imported above.
    from erpnext_enhancements.workforce import kiosk_files

    reason = kiosk_files.why_not_movable(
        file_doc.as_dict(),
        kiosk_files.rows_sharing_bytes(file_doc.name, file_doc.content_hash, file_doc.file_url),
    )
    if reason:
        frappe.throw(
            _("This file is also used elsewhere on the site, so the kiosk cannot take it. "
              "Upload it again from the kiosk."),
            frappe.PermissionError,
        )
    file_doc.is_private = 1
    file_doc.save(ignore_permissions=True)


# ---------------------------------------------------------------------------
# The technician's own views (My Day / Map / Clock Out review)
# ---------------------------------------------------------------------------

def _day_bounds(date=None):
    """``(day, "YYYY-MM-DD 00:00:00", "YYYY-MM-DD 23:59:59.999999")`` for a site date."""
    day = getdate(date) if date else getdate(nowdate())
    return day, f"{day} 00:00:00", f"{day} 23:59:59.999999"


def _worked_seconds(row, now=None):
    """Net seconds of an interval row (dict) — closed, paused, or live."""
    now = now or now_datetime()
    start = get_datetime(row.get("start_time"))
    if row.get("end_time"):
        end = get_datetime(row.get("end_time"))
    elif row.get("status") == "Paused" and row.get("last_pause_time"):
        end = get_datetime(row.get("last_pause_time"))
    else:
        end = now
    return max((end - start).total_seconds() - flt(row.get("total_paused_seconds")), 0.0)


def _titles(doctype, names, field):
    names = sorted({n for n in names if n})
    if not names:
        return {}
    return dict(frappe.get_all(doctype, filters={"name": ["in", names]}, fields=["name", field], as_list=True))


def _has_kremio_sign_out_flag():
    """Whether Job Interval has the Kremio sign-out flag yet (v1.920.0): not in the minutes between a
    deploy's code and its migrate. ``has_column`` RAISES on an unknown table, hence the try."""
    try:
        return bool(frappe.db.has_column("Job Interval", "kremio_signed_out"))
    except Exception:
        return False


def _require_session_employee():
    employee = _session_employee()
    if not employee:
        frappe.throw(_("No Employee record found for this user."), frappe.PermissionError)
    return employee


@frappe.whitelist()
def get_my_day(date=None):
    from erpnext_enhancements.workforce import timesheet_lock
    """The session employee's intervals for one site date (default today), with
    derived durations and the badges the My Day view shows.

    ``worked_seconds`` is live for an open interval and stops at the pause for a
    paused one; ``total_seconds`` sums them. ``sites`` is the distinct project
    titles in clock-in order. ``pending_corrections`` counts the employee's
    ``Requested`` Time Correction Requests (all dates — a pending request is a
    pending request whichever day it is about).
    """
    employee = _require_session_employee()
    day, start_of_day, end_of_day = _day_bounds(date)
    now = now_datetime()

    fields = ["name", "project", "task", "time_category", "start_time", "end_time", "status",
              "total_paused_seconds", "last_pause_time", "tracking_health", "tracking_coverage_pct",
              "offsite_start", "auto_closed", "corrected", "planned_break_minutes", "manual_start",
              "manual_start_reason", "time_edit_reason", "edit_approval", "edit_review_note"]
    if _has_kremio_sign_out_flag():
        fields.append("kremio_signed_out")
    rows = frappe.get_all(
        "Job Interval",
        filters={"employee": employee, "start_time": ["between", [start_of_day, end_of_day]]},
        fields=fields,
        order_by="start_time asc",
    )
    project_titles = _titles("Project", [r.project for r in rows], "project_name")
    task_titles = _titles("Task", [r.task for r in rows], "subject")

    intervals = []
    total = 0.0
    site_titles = []
    for r in rows:
        worked = _worked_seconds(r, now)
        total += worked
        title = project_titles.get(r.project) or r.project
        if title and title not in site_titles:
            site_titles.append(title)
        intervals.append({
            "name": r.name,
            "project": r.project,
            "project_title": title,
            "task": r.task,
            "task_title": task_titles.get(r.task) or r.task,
            "time_category": r.time_category,
            "start_time": r.start_time,
            "end_time": r.end_time,
            "status": r.status,
            "worked_seconds": round(worked),
            "paused_seconds": round(flt(r.total_paused_seconds)),
            "photo_count": _gate_photo_count(r.name),
            "tracking_health": r.tracking_health,
            "tracking_coverage_pct": r.tracking_coverage_pct,
            "offsite_start": cint(r.offsite_start),
            "auto_closed": cint(r.auto_closed),
            "manual_start": cint(r.manual_start),
            "manual_start_reason": r.manual_start_reason,
            "time_edit_reason": r.time_edit_reason,
            # A hand edit waiting for approval, or sent back: not counted toward payroll.
            "edit_approval": r.edit_approval or "",
            "edit_review_note": r.edit_review_note,
            "locked": bool(timesheet_lock.submitted_timesheet_for(r.name)),
            "editable": not bool(timesheet_lock.submitted_timesheet_for(r.name)) and r.status in ("Open", "Paused", "Completed"),
            "corrected": cint(r.corrected),
            "planned_break_minutes": r.planned_break_minutes,
            # Signed out of the Kremio app while still clocked in (v1.920.0): nothing was changed.
            "kremio_signed_out": cint(r.get("kremio_signed_out")),
        })

    pending = 0
    try:
        pending = frappe.db.count("Time Correction Request", {"employee": employee, "status": "Requested"})
    except Exception:
        pending = 0

    return {
        "date": str(day),
        "intervals": intervals,
        "total_seconds": round(total),
        "first_start": rows[0].start_time if rows else None,
        "last_end": rows[-1].end_time if rows else None,
        "sites": site_titles,
        "pending_corrections": pending,
    }


@frappe.whitelist()
def get_my_history(days=14):
    """One row per calendar day for the last ``days`` days (zero days included),
    newest first: net seconds of Completed intervals, interval count, distinct
    sites. Today additionally includes the live open interval, so the strip
    agrees with My Day."""
    employee = _require_session_employee()
    days = max(1, min(cint(days) or 14, 92))
    today = getdate(nowdate())
    first_day = add_days(today, -(days - 1))

    rows = frappe.db.sql(
        """
        select
            date(start_time) as day,
            sum(greatest(timestampdiff(second, start_time, end_time) - coalesce(total_paused_seconds, 0), 0)) as seconds,
            count(*) as interval_count,
            count(distinct project) as site_count
        from `tabJob Interval`
        where employee = %(employee)s
          and status = 'Completed'
          and end_time is not null
          and start_time >= %(from_dt)s
          and start_time < %(to_dt)s
        group by date(start_time)
        """,
        {"employee": employee, "from_dt": f"{first_day} 00:00:00", "to_dt": f"{add_days(today, 1)} 00:00:00"},
        as_dict=True,
    )
    by_day = {str(r.day): r for r in rows}

    live = frappe.db.get_value(
        "Job Interval",
        {"employee": employee, "status": ["in", ["Open", "Paused"]]},
        ["start_time", "end_time", "status", "total_paused_seconds", "last_pause_time"],
        as_dict=True,
    )

    result = []
    grand_total = 0.0
    for offset in range(days):
        day = add_days(today, -offset)
        key = str(day)
        r = by_day.get(key)
        seconds = flt(r.seconds) if r else 0.0
        count = cint(r.interval_count) if r else 0
        site_count = cint(r.site_count) if r else 0
        if live and getdate(live.start_time) == day:
            seconds += _worked_seconds(live)
            count += 1
            site_count = max(site_count, 1)
        grand_total += seconds
        result.append({
            "date": key,
            "total_seconds": round(seconds),
            "interval_count": count,
            "site_count": site_count,
        })

    return {"days": result, "total_seconds": round(grand_total)}


@frappe.whitelist()
def get_my_trail(date=None):
    """The session employee's own fixes and intervals for one site date, for the
    kiosk's Map tab. Includes ``Low Accuracy`` points (the map draws them hollow)."""
    employee = _require_session_employee()
    day, start_of_day, end_of_day = _day_bounds(date)

    points = frappe.get_all(
        "Time Kiosk Log",
        filters={
            "employee": employee,
            "log_status": ["in", list(TRACKED_STATUSES)],
            "timestamp": ["between", [start_of_day, end_of_day]],
        },
        fields=["timestamp", "latitude", "longitude", "accuracy", "job_interval", "fix_source", "log_status"],
        order_by="timestamp asc",
    )
    intervals = frappe.get_all(
        "Job Interval",
        filters={"employee": employee, "start_time": ["between", [start_of_day, end_of_day]]},
        fields=["name", "project", "start_time", "end_time", "site_latitude", "site_longitude", "site_radius_m"],
        order_by="start_time asc",
    )
    titles = _titles("Project", [i.project for i in intervals], "project_name")
    for i in intervals:
        i["project_title"] = titles.get(i.project) or i.project
        i.pop("project", None)

    return {"date": str(day), "points": points, "intervals": intervals, "radius_m": sites.geofence_radius_m()}


@frappe.whitelist()
def get_shift_summary():
    """What the Clock Out review sheet shows: today's net seconds, this interval's,
    the sites, photos and a LIVE tracking coverage for the open interval."""
    employee = _require_session_employee()
    now = now_datetime()
    _day, start_of_day, end_of_day = _day_bounds()

    rows = frappe.get_all(
        "Job Interval",
        filters={"employee": employee, "start_time": ["between", [start_of_day, end_of_day]]},
        fields=_with_pause_log(["name", "project", "start_time", "end_time", "status", "total_paused_seconds",
                                "last_pause_time", "fix_count", "last_fix_at"]),
        order_by="start_time asc",
    )
    titles = _titles("Project", [r.project for r in rows], "project_name")
    today_seconds = sum(_worked_seconds(r, now) for r in rows)
    site_titles = []
    for r in rows:
        title = titles.get(r.project) or r.project
        if title and title not in site_titles:
            site_titles.append(title)

    active = next((r for r in rows if r.status in ("Open", "Paused")), None)
    if not active:
        active_row = frappe.db.get_value(
            "Job Interval",
            {"employee": employee, "status": ["in", ["Open", "Paused"]]},
            _with_pause_log(["name", "project", "start_time", "end_time", "status", "total_paused_seconds",
                             "last_pause_time", "fix_count", "last_fix_at"]),
            as_dict=True,
        )
        active = active_row

    summary = {
        "today_seconds": round(today_seconds),
        "interval_seconds": 0,
        "sites": site_titles,
        "photo_count": 0,
        "fix_count": 0,
        "last_fix_at": None,
        "coverage_pct": None,
        "interval": None,
    }
    if active:
        fixes = _fix_times(active.name)
        health = tracking_health.compute_health(
            get_datetime(active.start_time), now, fixes, **_health_inputs(),
            pauses=_pause_windows(active.get("pause_log")),
        )
        summary.update({
            "interval": active.name,
            "interval_seconds": round(_worked_seconds(active, now)),
            "photo_count": _gate_photo_count(active.name),
            "fix_count": health["fix_count"],
            "last_fix_at": health["last_fix_at"],
            "coverage_pct": health["coverage_pct"],
        })
    return summary


# ---------------------------------------------------------------------------
# Time correction requests (the employee's half; review is workforce/corrections.py)
# ---------------------------------------------------------------------------

TCR_LIST_FIELDS = ["name", "request_type", "status", "job_interval", "reason", "requested_on",
                   "reviewed_on", "review_note", "proposed_start", "proposed_end", "proposed_project"]


@frappe.whitelist(methods=["POST"])
def submit_correction_request(request_type, reason, job_interval=None, proposed_start=None,
                              proposed_end=None, proposed_project=None, proposed_task=None,
                              proposed_activity=None):
    """File a Time Correction Request for the session employee. The controller
    validates the proposal shape and that ``job_interval`` is theirs; the
    supervisor is emailed on insert."""
    employee = _require_session_employee()
    doc = frappe.get_doc({
        "doctype": "Time Correction Request",
        "employee": employee,
        "job_interval": job_interval or None,
        "request_type": request_type,
        "proposed_start": get_datetime(proposed_start) if proposed_start else None,
        "proposed_end": get_datetime(proposed_end) if proposed_end else None,
        "proposed_project": proposed_project or None,
        "proposed_task": proposed_task or None,
        "proposed_activity": proposed_activity or None,
        "reason": (reason or "").strip(),
        "status": "Requested",
        "requested_on": now_datetime(),
    })
    doc.insert(ignore_permissions=True)
    return {"name": doc.name, "status": doc.status}


@frappe.whitelist()
def get_my_correction_requests(limit=20):
    """The session employee's requests, newest first."""
    employee = _require_session_employee()
    return frappe.get_all(
        "Time Correction Request",
        filters={"employee": employee},
        fields=TCR_LIST_FIELDS,
        order_by="requested_on desc, creation desc",
        limit=max(1, min(cint(limit) or 20, 100)),
    )


@frappe.whitelist(methods=["POST"])
def cancel_correction_request(name):
    """Withdraw one of the session employee's own requests while it is still
    ``Requested``. Anything already decided stays as decided."""
    employee = _require_session_employee()
    doc = frappe.get_doc("Time Correction Request", name)
    if doc.employee != employee:
        frappe.throw(_("You can only cancel your own requests."), frappe.PermissionError)
    if doc.status != "Requested":
        frappe.throw(_("This request has already been {0}.").format(doc.status.lower()))
    doc.flags.ee_review = True
    doc.status = "Canceled"
    doc.reviewed_on = now_datetime()
    doc.save(ignore_permissions=True)
    return {"status": doc.status}


# ---------------------------------------------------------------------------
# Geolocation telemetry
# ---------------------------------------------------------------------------

def _session_employee():
    """Employee linked to the current session user, or None."""
    return frappe.db.get_value("Employee", {"user_id": frappe.session.user}, "name")


def _resolve_employee(claimed_employee=None):
    """Decide which employee a location point belongs to.

    Security model: if the session user IS an employee, that always wins and a
    mismatched ``claimed_employee`` is rejected (so a worker can't post points as
    a colleague). When there is no session employee (e.g. Administrator / tests),
    fall back to the explicitly supplied employee for back-compat.
    """
    session_emp = _session_employee()
    if session_emp:
        if claimed_employee and claimed_employee != session_emp:
            frappe.throw(_("You can only log location for yourself."), frappe.PermissionError)
        return session_emp
    if not claimed_employee:
        frappe.throw(_("Employee ID is required for logging location."))
    return claimed_employee


def _parse_timestamp(ts):
    """Accept a Frappe datetime string, an ISO-8601 string with or without an
    offset, or epoch milliseconds (number or numeric string). Returns a NAIVE
    site-local datetime — see ``workforce/client_time.py`` for why an offset must
    be converted rather than stripped (v1.526.1)."""
    return client_time.parse_client_timestamp(ts)


def _valid_coords(lat, lng):
    if lat in (None, "") or lng in (None, ""):
        return False
    try:
        lat = flt(lat)
        lng = flt(lng)
    except Exception:
        return False
    return -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0


@frappe.whitelist(methods=["POST"])
def log_geolocation(employee=None, latitude=None, longitude=None, device_agent=None,
                    log_status=None, timestamp=None, job_interval=None, accuracy=None):
    """
    Logs a single geolocation entry to the Time Kiosk Log.

    Legacy single-point endpoint, kept for back-compat (the PWA uses the batched,
    session-trusted ``log_geolocation_batch`` instead). The employee is the
    session's own; a supplied ``employee`` that is somebody else's is ignored,
    unless the caller holds one of ``TIMELINE_MANAGER_ROLES``.
    """
    session_emp = _session_employee()
    on_behalf = bool(employee) and employee != session_emp and _is_manager()
    if not on_behalf:
        if not session_emp:
            frappe.throw(_("No Employee record found for this user."), frappe.PermissionError)
        employee = session_emp

    try:
        doc = frappe.get_doc({
            "doctype": "Time Kiosk Log",
            "employee": employee,
            "user": frappe.session.user,
            "job_interval": _validated_interval(job_interval, employee),
            "timestamp": _parse_timestamp(timestamp),
            "latitude": latitude,
            "longitude": longitude,
            "accuracy": accuracy,
            "device_agent": device_agent,
            "log_status": log_status or "Success"
        })
        doc.insert(ignore_permissions=True)
        return {"status": "success", "message": "Location logged."}
    except Exception as e:
        frappe.log_error(title="Time Kiosk Location Error", message=f"Failed to log location: {e!s}")
        return {"status": "error", "message": str(e)}


def _validated_interval(job_interval, employee, _cache=None):
    """Return job_interval only if it exists and belongs to ``employee``; else None.

    Pass a dict as ``_cache`` to memoize lookups across a batch.
    """
    if not job_interval:
        return None
    if _cache is not None and job_interval in _cache:
        return _cache[job_interval]
    ok = bool(frappe.db.exists("Job Interval", {"name": job_interval, "employee": employee}))
    result = job_interval if ok else None
    if _cache is not None:
        _cache[job_interval] = result
    return result


#: ``Background`` is a fix a native app took while it was not in front (WI-076, and Kremio's time clock).
#: The browser kiosk never sends it.
FIX_SOURCES = ("Watch", "Heartbeat", "Catch-up", "Anchor", "Background")
_FIX_SOURCE_BY_LOWER = {source.lower(): source for source in FIX_SOURCES}

#: What a client may use as a point id: 1-140 characters (the Data column's width) of letters, digits
#: and ``. _ : -``. A UUID, which is what the kiosk's geo.js and Kremio both send, always fits.
_CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,140}$")


def _storable_client_id(value):
    """The id to store in ``Time Kiosk Log.client_id`` for a point, or ``None`` when it has none.

    ``None`` and never ``""``: the column carries a unique index, and MariaDB lets any number of
    NULLs share one while a second empty string is a duplicate. (Frappe also turns a blank value of
    a unique field into NULL on insert, ``Document.get_valid_dict`` at v16.63.2, so this is a second
    lock on the same door, and the one a stub-based test can see.) A point from an old client has no
    id, an id that is not a string or does not fit the pattern is no id, and none of them is ever
    refused for that.

    The id must be unique across everybody: the index is on the column alone, so two people sending
    the same one would have the second's point skipped as a repeat of the first's. A UUID is.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _CLIENT_ID_PATTERN.match(value) else None


def _client_id_column_exists():
    """False in the minutes between a deploy's new code and its ``bench migrate`` adding the column,
    so the ingest keeps working the way it did (no id stored, nothing skipped) instead of failing."""
    try:
        return bool(frappe.db.has_column("Time Kiosk Log", "client_id"))
    except Exception:
        return False


def _known_client_ids(client_ids):
    """The ones among ``client_ids`` that Time Kiosk Log already holds, lowercased.

    Lowercased because the column's collation ignores case, and so does its unique index."""
    if not client_ids:
        return set()
    rows = frappe.get_all(
        "Time Kiosk Log", filters={"client_id": ["in", list(client_ids)]}, pluck="client_id"
    )
    return {str(row).lower() for row in rows if row}


def _canonical_fix_source(value):
    """The ``FIX_SOURCES`` spelling of ``value`` (case and surrounding space ignored), else ``None``."""
    if not isinstance(value, str):
        return None
    return _FIX_SOURCE_BY_LOWER.get(value.strip().lower())


def _touch_interval_fixes(job_interval, count, latest):
    """Keep ``fix_count`` / ``last_fix_at`` live on an OPEN interval as batches
    land, without bumping ``modified`` (a save would race the clock actions).
    One statement per touched interval; ``greatest`` handles a catch-up batch
    that arrives after a newer heartbeat."""
    if not job_interval or not count:
        return
    frappe.db.sql(
        """
        update `tabJob Interval`
        set fix_count = coalesce(fix_count, 0) + %(count)s,
            last_fix_at = case
                when last_fix_at is null or last_fix_at < %(latest)s then %(latest)s
                else last_fix_at
            end
        where name = %(name)s
        """,
        {"count": cint(count), "latest": latest, "name": job_interval},
    )


@frappe.whitelist(methods=["POST"])
def log_geolocation_batch(points, offline_key=None):
    """
    Bulk-ingest geolocation points captured by the kiosk PWA worker.

    ``points`` is a JSON array (or already-decoded list) of objects, each:
        {
          "client_id": <a unique id the client gives the point when it first buffers it>,
          "job_interval": <Job Interval name, optional>,
          "timestamp": <"YYYY-MM-DD HH:MM:SS" local, or epoch ms>,
          "latitude": <float>, "longitude": <float>,
          "accuracy": <m>, "speed": <m/s>, "heading": <deg>, "altitude": <m>,
          "log_status": "Success" | "Offline Sync" | ...,
          "fix_source": "Watch" | "Heartbeat" | "Catch-up" | "Anchor" | "Background",
          "device_agent": <ua string>
        }

    Employee is taken from the session (never trusted from the client); each
    job_interval is verified to belong to that employee. Returns the list of
    accepted client_ids so the worker can clear exactly those from IndexedDB.

    **A retry stores nothing twice.** ``client_id`` is stored on the row (``Time Kiosk Log.client_id``,
    unique), and a point whose id the table already holds is skipped without a word: it is listed in
    ``accepted`` (the sender must clear it from its queue, the site has it), counted in ``duplicates``,
    and not counted again toward its interval's ``fix_count``. A client that sends no id, or one that is
    not a string of 1-140 letters, digits and ``. _ : -``, is handled as before and its row stores NULL.
    The response is the same shape as ever plus three counts: ``inserted`` (rows written),
    ``duplicates`` (points already held) and ``relabeled`` (points whose ``fix_source`` was not one of
    ``FIX_SOURCES`` and were stored as ``Watch``; an absent source is ``Watch`` and not counted).

    ``Success`` and ``Offline Sync`` points are held to the same coordinate and accuracy checks, and
    both count toward coverage, the trail and the map (``TRACKED_STATUSES``).

    ``offline_key`` is the kiosk offline marker the points were queued under
    (workforce/kiosk_offline.py; kiosk-sw.js sends one batch per marker). A batch
    queued for somebody other than the session's user is refused whole, every
    point rejected ``other_person``, so a shared phone never files one person's
    unsent positions as another's. The worker uploads only the points of the person
    whose kiosk has the phone and keeps everybody else's, tagged, until their own
    person comes back (the operations manager, 2026-10-27), so this refusal is the backstop for a
    worker that is wrong about who that is. No key (a point queued before
    v1.753.2) is accepted as before.

    A fix worse than ``min_accuracy_m`` is stored as ``Low Accuracy`` (and
    reported as accepted) when ``keep_low_accuracy_fixes`` is on — it still
    proves the phone was reporting — and rejected with ``low_accuracy`` when it
    is off. Invalid coordinates are always rejected. Each touched interval's
    ``fix_count`` / ``last_fix_at`` are updated in place so an open interval
    reports live.
    """
    employee = _resolve_employee()
    settings = get_settings()

    if isinstance(points, str):
        points = json.loads(points)
    if not isinstance(points, list):
        frappe.throw(_("'points' must be a list."))

    # Imported here, not at the top: several bench-free suites import this module over a
    # stub of the workforce package that lists only the modules it used to need.
    from erpnext_enhancements.workforce import kiosk_offline

    if not kiosk_offline.belongs_to_session(offline_key):
        return {
            "status": "other_person",
            "accepted": [],
            "rejected": [
                {"client_id": p.get("client_id"), "reason": "other_person"}
                for p in points if isinstance(p, dict)
            ],
            "inserted": 0,
            "duplicates": 0,
            "relabeled": 0,
        }

    max_batch = cint(settings.get("max_batch_size")) or 50
    min_accuracy = cint(settings.get("min_accuracy_m"))
    keep_low_accuracy = bool(cint(settings.get("keep_low_accuracy_fixes")))
    points = points[:max_batch]

    # Until the migrate that adds the column has run, behave as before: store no id, skip nothing.
    dedupe = _client_id_column_exists()
    known_ids = _known_client_ids(
        [i for i in (_storable_client_id(p.get("client_id")) for p in points) if i]
    ) if dedupe else set()

    interval_cache = {}
    accepted, rejected = [], []
    inserted = duplicates = relabeled = 0
    touched = {}
    user = frappe.session.user
    now_iso = now_datetime()

    for p in points:
        cid = p.get("client_id")
        stored_id = _storable_client_id(cid) if dedupe else None
        if stored_id and stored_id.lower() in known_ids:
            # A retry: the site already holds this point. The sender clears it from its queue
            # like any other accepted one, and nothing is written or counted a second time.
            accepted.append(cid)
            duplicates += 1
            continue
        status = p.get("log_status") or "Success"
        try:
            lat, lng = p.get("latitude"), p.get("longitude")
            if status in POSITION_STATUSES:
                if not _valid_coords(lat, lng):
                    rejected.append({"client_id": cid, "reason": "invalid_coords"})
                    continue
                if min_accuracy and p.get("accuracy") and flt(p.get("accuracy")) > min_accuracy:
                    if not keep_low_accuracy:
                        rejected.append({"client_id": cid, "reason": "low_accuracy"})
                        continue
                    status = "Low Accuracy"

            raw_source = p.get("fix_source")
            source = _canonical_fix_source(raw_source)
            if source is None:
                source = "Watch"
                if raw_source not in (None, ""):
                    relabeled += 1
            interval = _validated_interval(p.get("job_interval"), employee, interval_cache)
            timestamp = _parse_timestamp(p.get("timestamp")) or now_iso

            values = {
                "doctype": "Time Kiosk Log",
                "employee": employee,
                "user": user,
                "job_interval": interval,
                "timestamp": timestamp,
                "latitude": lat,
                "longitude": lng,
                "accuracy": p.get("accuracy"),
                "speed": p.get("speed"),
                "heading": p.get("heading"),
                "altitude": p.get("altitude"),
                "device_agent": p.get("device_agent"),
                "log_status": status,
                "fix_source": source,
            }
            if stored_id:
                values["client_id"] = stored_id
            doc = frappe.get_doc(values)
            try:
                doc.insert(ignore_permissions=True)
            except frappe.UniqueValidationError:
                if not stored_id:
                    raise
                # A request carrying this very point stored it between our look-up and this insert
                # (a retry that raced its own first attempt). Document.insert has queued a
                # "must be unique" message for the user: nobody should be shown it.
                frappe.clear_last_message()
                accepted.append(cid)
                duplicates += 1
                known_ids.add(stored_id.lower())
                continue
            accepted.append(cid)
            inserted += 1
            if stored_id:
                known_ids.add(stored_id.lower())
            if interval and status in TRACKED_STATUSES:
                count, latest = touched.get(interval, (0, None))
                touched[interval] = (count + 1, timestamp if latest is None or timestamp > latest else latest)
        except Exception as e:
            frappe.log_error(title="Time Kiosk Location Error", message=f"Failed to ingest geo point: {e!s}")
            rejected.append({"client_id": cid, "reason": "server_error"})

    for interval, (count, latest) in touched.items():
        try:
            _touch_interval_fixes(interval, count, latest)
        except Exception as e:
            frappe.log_error(
                title="Time Kiosk Location Error", message=f"Failed to update fix count on {interval}: {e!s}"
            )

    return {
        "status": "success",
        "accepted": accepted,
        "rejected": rejected,
        "inserted": inserted,
        "duplicates": duplicates,
        "relabeled": relabeled,
    }


@frappe.whitelist()
def get_kiosk_bootstrap():
    """Everything the PWA needs on load: the employee, current interval, and the
    effective tracking settings. Used both by the page context and client refresh."""
    return {
        "employee": _session_employee(),
        "user": frappe.session.user,
        "status": get_current_status(),
        "settings": get_settings(),
        # The photo gate's configuration, as an unambiguous block rather than
        # leaving the client to pick four keys out of `settings`. A UX hint only:
        # api.time_kiosk.log_time re-reads the settings server-side on every call
        # and is what actually decides, so a device serving a stale cached bundle
        # cannot talk its way past the requirement.
        "photo_gate": photo_gate.bootstrap_payload(),
        "csrf_token": (frappe.session.data or {}).get("csrf_token"),
    }


# ---------------------------------------------------------------------------
# Manager views (Location Timeline page)
# ---------------------------------------------------------------------------

def _is_manager():
    return bool(TIMELINE_MANAGER_ROLES.intersection(frappe.get_roles()))


def _can_view_employee_logs(employee):
    """True if the session user may view ``employee``'s location history."""
    if _is_manager():
        return True
    return _session_employee() == employee


@frappe.whitelist()
def get_employees_for_timeline():
    """The employee picker: every active Employee for managers, only themselves
    for everyone else. ``[{value, label}]``."""
    if _is_manager():
        return [
            {"value": e.name, "label": e.employee_name or e.name}
            for e in frappe.get_all("Employee", filters={"status": "Active"},
                                    fields=["name", "employee_name"], order_by="employee_name asc")
        ]
    employee = _session_employee()
    if not employee:
        return []
    return [{"value": employee, "label": frappe.db.get_value("Employee", employee, "employee_name") or employee}]


@frappe.whitelist()
def get_live_positions():
    """Where everybody who is clocked in was last seen. Managers only.

    One row per Open/Paused interval with its latest real fix (``Success`` or
    ``Low Accuracy``); ``stale`` when that fix is older than the tracking-gap
    setting, which is also returned as ``stale_after_minutes`` so the page can
    say why.
    """
    if not _is_manager():
        frappe.throw(_("Not permitted to view live positions."), frappe.PermissionError)

    gap_minutes = _health_inputs()["gap_minutes"]
    now = now_datetime()

    intervals = frappe.db.sql(
        """
        select ji.name, ji.employee, e.employee_name, ji.project, p.project_name as project_title,
               t.subject as task_title, ji.status, ji.start_time, ji.total_paused_seconds,
               ji.last_pause_time, ji.last_fix_at, ji.tracking_health
        from `tabJob Interval` ji
        left join `tabEmployee` e on e.name = ji.employee
        left join `tabProject` p on p.name = ji.project
        left join `tabTask` t on t.name = ji.task
        where ji.status in ('Open', 'Paused')
        order by ji.start_time asc
        """,
        as_dict=True,
    )
    if not intervals:
        return {"employees": [], "stale_after_minutes": gap_minutes}

    names = tuple(i.name for i in intervals)
    latest = {}
    for row in frappe.db.sql(
        """
        select l.job_interval, l.timestamp, l.latitude, l.longitude, l.accuracy
        from `tabTime Kiosk Log` l
        inner join (
            select job_interval, max(timestamp) as ts
            from `tabTime Kiosk Log`
            where job_interval in %(names)s and log_status in %(statuses)s
            group by job_interval
        ) m on m.job_interval = l.job_interval and m.ts = l.timestamp
        where l.log_status in %(statuses)s
        order by l.timestamp desc
        """,
        {"names": names, "statuses": TRACKED_STATUSES},
        as_dict=True,
    ):
        latest.setdefault(row.job_interval, row)

    employees = []
    for i in intervals:
        fix = latest.get(i.name)
        last_fix_at = get_datetime(fix.timestamp) if fix else (get_datetime(i.last_fix_at) if i.last_fix_at else None)
        stale = last_fix_at is None or (now - last_fix_at) > timedelta(minutes=gap_minutes)
        employees.append({
            "employee": i.employee,
            "employee_name": i.employee_name or i.employee,
            "job_interval": i.name,
            "project": i.project,
            "project_title": i.project_title or i.project,
            "task_title": i.task_title,
            "status": i.status,
            "start_time": i.start_time,
            "elapsed_seconds": round(_worked_seconds(i, now)),
            "last_fix_at": last_fix_at,
            "latitude": fix.latitude if fix else None,
            "longitude": fix.longitude if fix else None,
            "accuracy": fix.accuracy if fix else None,
            "stale": bool(stale),
            "tracking_health": i.tracking_health,
        })
    return {"employees": employees, "stale_after_minutes": gap_minutes}


INTERVAL_META_FIELDS = [
    "name", "project", "task", "start_time", "end_time", "status", "total_paused_seconds",
    "last_pause_time", "latitude", "longitude", "start_accuracy", "end_latitude", "end_longitude",
    "end_accuracy", "site_latitude", "site_longitude", "site_radius_m", "site_source",
    "tracking_health", "tracking_coverage_pct", "gap_minutes", "fix_count",
    "auto_closed", "offsite_start", "offsite_end", "corrected",
]


def _history_window(from_datetime, to_datetime):
    if not to_datetime:
        to_datetime = now_datetime()
    if not from_datetime:
        from_datetime = add_days(get_datetime(to_datetime), -1)
    return get_datetime(from_datetime), get_datetime(to_datetime)


def _history_rows(employee, from_dt, to_dt):
    return frappe.get_all(
        "Time Kiosk Log",
        filters={
            "employee": employee,
            "log_status": ["in", list(TRACKED_STATUSES)],
            "timestamp": ["between", [from_dt, to_dt]],
        },
        fields=["name", "job_interval", "timestamp", "latitude", "longitude",
                "accuracy", "speed", "heading", "fix_source", "log_status"],
        order_by="timestamp asc",
    )


def _interval_meta(employee, names, from_dt, to_dt):
    """Job Interval rows for the grouped points PLUS every interval of the
    employee that started inside the window — an interval with no fixes at all
    (health ``None``) still has to appear on the timeline, or the day it
    describes reads as a day off."""
    filters = [["employee", "=", employee], ["start_time", "between", [from_dt, to_dt]]]
    fields = _with_pause_log(INTERVAL_META_FIELDS)
    rows = {iv.name: iv for iv in frappe.get_all("Job Interval", filters=filters, fields=fields)}
    missing = [n for n in names if n not in rows]
    if missing:
        for iv in frappe.get_all("Job Interval", filters={"name": ["in", missing]}, fields=fields):
            rows[iv.name] = iv
    return rows


def _anchor(lat, lng, accuracy):
    if not _valid_coords(lat, lng) or not (flt(lat) or flt(lng)):
        return None
    return {"lat": flt(lat), "lng": flt(lng), "accuracy": flt(accuracy) if accuracy not in (None, "") else None}


def _describe_group(meta, points, from_dt, to_dt, now, settings_inputs):
    """One interval's block for ``get_location_history``: site, anchors, stats,
    gaps, stops, badges. ``meta`` may be empty for the ``_unassigned`` group."""
    precise = [p for p in points if p.get("log_status") in PRECISE_STATUSES]
    fix_times = [get_datetime(p["timestamp"]) for p in points]

    site = None
    if meta and (flt(meta.get("site_latitude")) or flt(meta.get("site_longitude"))):
        site = {
            "lat": flt(meta.get("site_latitude")),
            "lng": flt(meta.get("site_longitude")),
            "radius_m": cint(meta.get("site_radius_m")),
            "source": meta.get("site_source") or "",
        }

    if meta:
        start = get_datetime(meta.get("start_time"))
        end = get_datetime(meta.get("end_time")) if meta.get("end_time") else now
    elif fix_times:
        start, end = fix_times[0], fix_times[-1]
    else:
        start, end = from_dt, to_dt
    window_start, window_end = max(start, from_dt), min(end, to_dt)
    # A break is not a gap (v1.930.1): the timeline draws no dashed segment across it.
    pauses = _pause_windows(meta.get("pause_log")) if meta else None

    stored = bool(meta) and meta.get("end_time") and meta.get("tracking_health") not in (None, "", "Pending")
    if stored:
        health = {
            "coverage_pct": flt(meta.get("tracking_coverage_pct")),
            "gap_minutes": flt(meta.get("gap_minutes")),
            "health": meta.get("tracking_health"),
        }
    else:
        health = tracking_health.compute_health(start, end, fix_times, **settings_inputs, pauses=pauses)

    gap_list = tracking_health.gaps(
        window_start, window_end, fix_times, settings_inputs["gap_minutes"], pauses
    ) if window_end > window_start else []
    stops = tracking_health.detect_stops(precise, STOP_RADIUS_M, STOP_MIN_MINUTES)
    for stop in stops:
        stop["at_site"] = bool(
            site and site["radius_m"] > 0
            and haversine_m(stop["lat"], stop["lng"], site["lat"], site["lng"]) <= site["radius_m"]
        )
    dwell = tracking_health.dwell_minutes(precise, site["lat"], site["lng"], site["radius_m"]) if site else 0.0
    travel = tracking_health.travel_minutes(
        precise, stops, site["lat"] if site else None, site["lng"] if site else None, site["radius_m"] if site else 0
    )

    return {
        "site": site,
        "anchors": {
            "start": _anchor(meta.get("latitude"), meta.get("longitude"), meta.get("start_accuracy")) if meta else None,
            "end": _anchor(meta.get("end_latitude"), meta.get("end_longitude"), meta.get("end_accuracy")) if meta else None,
        },
        "stats": {
            "fix_count": len(points),
            "distance_m": round(tracking_health.path_distance_m(precise)),
            "gap_minutes": flt(health["gap_minutes"]),
            "coverage_pct": flt(health["coverage_pct"]),
            "health": health["health"],
            "dwell_minutes": dwell,
            "travel_minutes": travel,
        },
        "gaps": gap_list,
        "stops": stops,
        "auto_closed": cint(meta.get("auto_closed")) if meta else 0,
        "offsite_start": cint(meta.get("offsite_start")) if meta else 0,
        "offsite_end": cint(meta.get("offsite_end")) if meta else 0,
        "corrected": cint(meta.get("corrected")) if meta else 0,
        "worked_seconds": round(_worked_seconds(meta, now)) if meta else 0,
    }


@frappe.whitelist()
def get_location_history(employee, from_datetime=None, to_datetime=None):
    """
    Return location points for ``employee`` between the two datetimes, grouped by
    Job Interval (the clock-in session), ordered oldest-first.

    Powers the manager "Location Timeline" page. Permission: manager roles can
    view anyone; everyone else only themselves.

    Points include ``Low Accuracy`` rows (with ``fix_source`` / ``log_status`` so
    the page can draw them hollow). Each interval group carries the resolved
    ``site``, the two ``anchors``, ``stats`` (fixes, distance, gaps, coverage,
    health, dwell, travel), the ``gaps`` and ``stops`` lists and the
    auto-closed / off-site / corrected badges; the top level adds ``day_totals``.
    Intervals with no fixes still appear, with health ``None``.
    """
    if not employee:
        frappe.throw(_("Employee is required."))
    if not _can_view_employee_logs(employee):
        frappe.throw(_("Not permitted to view this employee's location history."),
                     frappe.PermissionError)

    from_dt, to_dt = _history_window(from_datetime, to_datetime)
    now = now_datetime()
    settings_inputs = _health_inputs()

    rows = _history_rows(employee, from_dt, to_dt)

    # Group by interval, preserving chronological order of first appearance.
    groups = {}
    order = []
    for r in rows:
        key = r.job_interval or "_unassigned"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append({
            "timestamp": r.timestamp,
            "latitude": r.latitude,
            "longitude": r.longitude,
            "accuracy": r.accuracy,
            "speed": r.speed,
            "heading": r.heading,
            "fix_source": r.fix_source,
            "log_status": r.log_status,
        })

    interval_meta = _interval_meta(employee, [k for k in order if k != "_unassigned"], from_dt, to_dt)
    for name in interval_meta:
        if name not in groups:
            groups[name] = []
            order.append(name)

    def sort_key(key):
        meta = interval_meta.get(key)
        if meta:
            return (0, get_datetime(meta.start_time))
        first = groups[key][0]["timestamp"] if groups[key] else to_dt
        return (1, get_datetime(first))

    order.sort(key=sort_key)

    project_titles = _titles("Project", [m.get("project") for m in interval_meta.values()], "project_name")
    task_titles = _titles("Task", [m.get("task") for m in interval_meta.values()], "subject")

    result = []
    totals = {"worked_seconds": 0, "distance_m": 0, "dwell_minutes": 0.0, "travel_minutes": 0.0, "gap_minutes": 0.0}
    for key in order:
        meta = interval_meta.get(key, {})
        project = meta.get("project") if meta else None
        task = meta.get("task") if meta else None
        block = _describe_group(meta, groups[key], from_dt, to_dt, now, settings_inputs)
        worked = block.pop("worked_seconds")
        if meta:
            totals["worked_seconds"] += worked
            totals["distance_m"] += block["stats"]["distance_m"]
            totals["dwell_minutes"] += block["stats"]["dwell_minutes"]
            totals["travel_minutes"] += block["stats"]["travel_minutes"]
            totals["gap_minutes"] += block["stats"]["gap_minutes"]
        entry = {
            "job_interval": None if key == "_unassigned" else key,
            "project": project,
            "project_title": project_titles.get(project) if project else None,
            "task": task,
            "task_title": task_titles.get(task) if task else None,
            "start_time": meta.get("start_time") if meta else None,
            "end_time": meta.get("end_time") if meta else None,
            "status": meta.get("status") if meta else None,
            "worked_seconds": worked,
            "points": groups[key],
        }
        entry.update(block)
        result.append(entry)

    totals["dwell_minutes"] = round(totals["dwell_minutes"], 1)
    totals["travel_minutes"] = round(totals["travel_minutes"], 1)
    totals["gap_minutes"] = round(totals["gap_minutes"], 1)

    return {
        "employee": employee,
        "from_datetime": from_dt,
        "to_datetime": to_dt,
        "intervals": result,
        "point_count": len(rows),
        "day_totals": totals,
    }


def _utc_iso(value):
    """A site-local naive datetime as an ISO-8601 UTC string, for GPX."""
    dt = get_datetime(value)
    try:
        from datetime import timezone
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(frappe.utils.get_system_timezone())
        return dt.replace(tzinfo=zone).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return dt.strftime("%Y-%m-%dT%H:%M:%S")


def history_csv(rows, project_by_interval):
    """The CSV body: one line per fix, the columns the contract names."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["timestamp", "latitude", "longitude", "accuracy", "speed", "heading",
                     "fix_source", "log_status", "job_interval", "project"])
    for r in rows:
        writer.writerow([
            r.get("timestamp"), r.get("latitude"), r.get("longitude"), r.get("accuracy"),
            r.get("speed"), r.get("heading"), r.get("fix_source") or "", r.get("log_status") or "",
            r.get("job_interval") or "", project_by_interval.get(r.get("job_interval")) or "",
        ])
    return out.getvalue()


def history_gpx(rows, project_by_interval, employee):
    """A GPX 1.1 document: one ``<trk>`` per interval (unassigned fixes form their
    own track), precise fixes only — a 300 m fix in a GPX viewer is a lie."""
    tracks = {}
    order = []
    for r in rows:
        if r.get("log_status") not in PRECISE_STATUSES or not _valid_coords(r.get("latitude"), r.get("longitude")):
            continue
        key = r.get("job_interval") or "_unassigned"
        if key not in tracks:
            tracks[key] = []
            order.append(key)
        tracks[key].append(r)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="Sapphire Fountains ERPNext" xmlns="http://www.topografix.com/GPX/1/1">',
        f"  <metadata><name>{_xml_escape(str(employee))}</name></metadata>",
    ]
    for key in order:
        label = key if key != "_unassigned" else "Unassigned"
        project = project_by_interval.get(key)
        if project:
            label = f"{label} - {project}"
        lines.append("  <trk>")
        lines.append(f"    <name>{_xml_escape(label)}</name>")
        lines.append("    <trkseg>")
        for r in tracks[key]:
            lines.append(f'      <trkpt lat="{flt(r.get("latitude")):.6f}" lon="{flt(r.get("longitude")):.6f}">')
            lines.append(f"        <time>{_utc_iso(r.get('timestamp'))}</time>")
            lines.append("      </trkpt>")
        lines.append("    </trkseg>")
        lines.append("  </trk>")
    lines.append("</gpx>")
    return "\n".join(lines) + "\n"


@frappe.whitelist()
def export_location_history(employee, from_datetime=None, to_datetime=None, format="csv"):
    """Download an employee's fixes for a window as ``csv`` or ``gpx``. Same gate
    as ``get_location_history``. Sets ``frappe.response`` like
    ``download_payroll_workbook`` does, with the right MIME type."""
    if not employee:
        frappe.throw(_("Employee is required."))
    if not _can_view_employee_logs(employee):
        frappe.throw(_("Not permitted to export this employee's location history."),
                     frappe.PermissionError)
    fmt = (format or "csv").lower()
    if fmt not in ("csv", "gpx"):
        frappe.throw(_("Format must be csv or gpx."))

    from_dt, to_dt = _history_window(from_datetime, to_datetime)
    rows = _history_rows(employee, from_dt, to_dt)
    names = sorted({r.job_interval for r in rows if r.job_interval})
    project_by_interval = {}
    if names:
        for iv in frappe.get_all("Job Interval", filters={"name": ["in", names]}, fields=["name", "project"]):
            project_by_interval[iv.name] = iv.project
        titles = _titles("Project", project_by_interval.values(), "project_name")
        project_by_interval = {k: (titles.get(v) or v) for k, v in project_by_interval.items()}

    stamp = f"{getdate(from_dt)}_to_{getdate(to_dt)}"
    safe_employee = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(employee))
    if fmt == "csv":
        content, content_type = history_csv(rows, project_by_interval), "text/csv"
    else:
        content, content_type = history_gpx(rows, project_by_interval, employee), "application/gpx+xml"

    frappe.response["filename"] = f"location_{safe_employee}_{stamp}.{fmt}"
    frappe.response["filecontent"] = content
    frappe.response["content_type"] = content_type
    frappe.response["type"] = "download"


def purge_old_location_logs():
    """Scheduled daily: delete Time Kiosk Log rows older than the configured
    retention window. retention_days <= 0 disables purging (keep forever — the
    default since v1.480.0)."""
    days = cint(get_settings().get("retention_days"))
    if days <= 0:
        return
    cutoff = add_days(now_datetime(), -days)
    frappe.db.delete("Time Kiosk Log", {"timestamp": ["<", cutoff]})
    frappe.db.commit()


def _assert_may_edit_time_for(employee):
    """The caller may write time for ``employee``.

    Deliberately NOT ``TIMELINE_MANAGER_ROLES``: that set is pinned to the
    Location Timeline page's roles (``tests/test_location_timeline_page.py``), so
    widening it to let a supervisor fix a timesheet would also hand them everyone's
    GPS trail. Editing hours and watching people move are different powers and get
    different gates. ``APPROVER_ROLES`` is the right one — whoever may *submit* a
    day may correct it on the way there, and it is the set that actually names the
    supervisors (Operations Manager, Production Manager) rather than three roles
    that predate them.
    """
    from erpnext_enhancements.workforce.approval import APPROVER_ROLES

    user = frappe.session.user
    own = frappe.db.get_value("Employee", {"user_id": user}, "name")
    if employee == own or user == "Administrator":
        return own
    if set(APPROVER_ROLES).intersection(frappe.get_roles(user)):
        return own
    frappe.throw(_("Not permitted to edit time for this employee."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def add_manual_interval(project=None, start_time=None, end_time=None, reason=None,
                        task=None, time_category=None, description=None, employee=None):
    """Enter time by hand: a whole finished block, or an open session that started
    earlier than now.

    ``end_time`` is what separates the two, and the difference matters more than it
    looks. **An interval with no end is still running, so it overlaps everything
    after its start** (``workforce/overlap.py`` treats a NULL end as extending
    forever — which is correct, and is why it is checked that way). Backdating an
    *open* start to 08:00 on a day that already has a 12:49-14:47 job is therefore
    refused, and must be: those two facts cannot both be true. That refusal is what
    "I forgot to clock in" hit, and the answer is not to weaken the overlap rule —
    it is to enter the thing that actually happened, a block with both ends.

    So: no ``end_time`` means "I am on this job right now and started earlier",
    which is today-only and needs no other session open. With an ``end_time`` it is
    a completed block on any day that is not locked, and the employee's current
    session is irrelevant to it.

    Never anchored: a manual entry carries no coordinates, because there was nobody
    standing there with a phone when it happened. ``_new_interval`` resolves the
    site and geofence radius anyway, so the row still says *where the job is* — it
    just records no verdict about where the person was. Both are stamped
    ``manual_start`` with the reason, which is what an approver sees before they
    submit the day.

    Overlap and the submitted-day lock are enforced by ``JobInterval.validate`` on
    the insert below, not here — one implementation, on every path that writes.

    The entry waits for approval and stays out of payroll until an approver who is
    not the employee approves it, unless the caller may approve this employee's
    edits (their ``reports_to`` supervisor, HR Manager or System Manager) and is not
    that employee (``workforce/time_edits.py``). The approver is told after the
    insert (``JobInterval.on_update``).
    """
    from erpnext_enhancements.workforce import time_edits

    caller_employee = _assert_may_edit_time_for(employee) if employee else _require_session_employee()
    on_behalf = bool(employee) and employee != caller_employee
    employee = employee or caller_employee

    if not project:
        frappe.throw(_("Project is required."))
    if not start_time:
        frappe.throw(_("Start time is required."))
    if not reason or not str(reason).strip():
        frappe.throw(_("Reason is required."))

    start_dt = get_datetime(start_time)
    end_dt = get_datetime(end_time) if end_time else None
    now_dt = now_datetime()

    if start_dt > now_dt:
        frappe.throw(_("Start time cannot be in the future."))

    if end_dt is None:
        # ON-BEHALF IS CLOCK-OUT ONLY, and this is where that rule has to hold.
        # A *finished* block entered for someone else is a historical record: it
        # claims nothing about where anybody is, and a supervisor fixing last
        # Tuesday is the whole point of the feature. An interval left **Open** is
        # the opposite — it says this person is on the clock right now, which is
        # precisely what the geofence exists to prove and what a supervisor's
        # phone cannot. So the shape is refused, not the caller.
        if on_behalf:
            frappe.throw(_("You cannot start an open session for someone else. "
                           "Enter the time as a finished block with an end time, or ask them "
                           "to clock in from their own device."))
        # An open session: today only, and only when nothing else is running.
        if start_dt.date() != now_dt.date():
            frappe.throw(_("An open session can only be started for today. "
                           "To add time for another day, enter an end time as well."))
        if start_dt >= now_dt:
            frappe.throw(_("Start time must be strictly before now."))
        frappe.db.get_value("Employee", employee, "name", for_update=True)
        existing = frappe.db.get_value(
            "Job Interval",
            {"employee": employee, "status": ["in", ["Open", "Paused"]]},
            "name",
            for_update=True,
        )
        if existing:
            frappe.throw(_("There is already an active job interval ({0}). Stop or switch it first, "
                           "or add this time as a finished block with an end time.").format(existing))
    else:
        if end_dt <= start_dt:
            frappe.throw(_("End time must be after the start time."))
        if end_dt > now_dt:
            frappe.throw(_("End time cannot be in the future."))

    resolved_time_category = time_category or frappe.db.get_single_value(
        "Time Kiosk Settings", "default_time_category"
    )
    if not resolved_time_category:
        # "Pick one" is only useful advice when there is something to pick. With no
        # Activity Types on the site and no site default, the reader needs to be
        # told where to go instead of being sent back to a chip row that is empty.
        if not frappe.db.count("Activity Type"):
            frappe.throw(_("No Activity Types are set up yet. Ask an administrator to add one, "
                           "or set a default in Time Kiosk Settings."))
        frappe.throw(_("Activity type is required. Please pick one."))

    doc = _new_interval(employee, project, task, resolved_time_category, description, start_dt,
                        lat=None, lng=None, accuracy=None, offsite_acknowledged=0)
    doc.manual_start = 1
    doc.manual_start_reason = str(reason).strip()
    doc.opened_via = "Manual"

    if end_dt is not None:
        doc.end_time = end_dt
        doc.status = "Completed"
        doc.closed_via = "Manual"
        doc.unanchored_close = 1
        # A block entered after the fact has no photos, so resolve the gate now
        # rather than leaving a Completed row reading as if the technician walked
        # away from an open prompt. ``resolve`` never throws and never returns
        # Required, which is exactly what a closer with nobody to ask needs.
        photo_gate.stamp(doc, photo_gate.resolve(doc), skip_reason=_("Manual time entry"))
        # Tracking health is deliberately NOT stamped. It scores a GPS trail, and
        # a manual block has none — scoring the absence would file it next to the
        # intervals whose tracking actually failed, and the manual_start badge
        # already says there is no evidence here.

    # Time entered by hand for oneself, or by someone who may not approve this
    # employee's edits, waits for approval before it counts (workforce/time_edits.py).
    waiting = time_edits.record_edit(doc, added=True)

    doc.insert(ignore_permissions=True)
    resync_interval_timesheet(doc)

    message = _("Time added.") if end_dt is not None else _("Backdated work started.")
    if waiting:
        message += " " + _("It counts toward payroll once a manager approves it.")
    return {
        "status": "success",
        "message": message,
        "doc": doc.name,
        "edit_approval": time_edits.state(doc),
    }


@frappe.whitelist(methods=["POST"])
def start_backdated(project=None, start_time=None, reason=None, task=None, time_category=None, description=None):
    """"I forgot to clock in" — an open session that began earlier today.

    A thin call through to :func:`add_manual_interval` with no ``end_time``. Kept
    as its own endpoint because the kiosk dials it by name and its meaning is
    narrower: the caller's own session, today, still running. It takes no
    ``employee`` for the same reason ``workforce_clock_in`` does not — opening a
    job on someone else's behalf is exactly what the geofence exists to prove.
    """
    return add_manual_interval(
        project=project,
        start_time=start_time,
        end_time=None,
        reason=reason,
        task=task,
        time_category=time_category,
        description=description,
    )


@frappe.whitelist(methods=["POST"])
def update_interval_times(interval=None, start_time=None, end_time=None, reason=None, time_category=None):
    """Move an existing interval's start and/or end, and correct its activity.

    Writes exactly the three fields in ``ALLOWED_UPDATE_FIELDS`` plus the audit
    block, and nothing else. That list is short on purpose: this endpoint is
    reachable by anyone with a kiosk, 36 fields on Job Interval are ``read_only``,
    and ``read_only`` is a Desk hint rather than a server gate — a generic setter
    would let a technician clear their own ``offsite_start`` or ``auto_closed``.

    ``time_category`` is safe in a way those are not: the technician chose it in
    the first place and is asked for it on every clock-in, so correcting it claims
    nothing they could not have claimed at the time. A blank is ignored rather than
    written, so saving the sheet without touching the chips cannot empty it.

    The original times are kept the first time an interval is touched, through the
    same ``corrections._record_originals`` the reviewer-approved path uses, so a
    day that has been hand-edited can still be compared with what the kiosk
    actually recorded. ``manual_start`` is raised only when the *start* moved:
    the badge means "this start was typed in", and correcting a forgotten
    clock-out does not make the start any less real.

    Overlap and the submitted-day lock are enforced by ``JobInterval.validate`` on
    the save below. Neither is re-implemented here.

    A start or end that moves (to the minute, the resolution the kiosk sends) is a
    hand edit: on one's own interval, or by someone who may not approve this
    employee's edits (a Projects Manager included), it waits for approval and stays
    out of payroll until it is approved (``workforce/time_edits.py``); the approver
    is told after the save (``JobInterval.on_update``). A change of activity alone
    moves no hours and does not.
    """
    from erpnext_enhancements.workforce import time_edits
    from erpnext_enhancements.workforce.corrections import _record_originals

    if not interval:
        frappe.throw(_("Interval is required."))
    if not reason or not str(reason).strip():
        frappe.throw(_("Reason is required."))

    doc = frappe.get_doc("Job Interval", interval)
    _assert_may_edit_time_for(doc.employee)

    new_start = get_datetime(start_time) if start_time else None
    new_end = get_datetime(end_time) if end_time else None
    new_category = (time_category or "").strip() or None
    if new_start is None and new_end is None and new_category is None:
        frappe.throw(_("Give a new start time, an end time, an activity, or any combination."))

    now_dt = now_datetime()
    effective_start = new_start or doc.start_time
    effective_end = new_end if end_time else doc.end_time
    if effective_start and effective_start > now_dt:
        frappe.throw(_("Start time cannot be in the future."))
    if effective_end and effective_end > now_dt:
        frappe.throw(_("End time cannot be in the future."))

    start_moved = bool(new_start) and not time_edits.same_minute(new_start, doc.start_time)
    end_moved = bool(new_end) and not time_edits.same_minute(new_end, doc.end_time)

    waiting = False
    if start_moved or end_moved:
        # Before the new times are written: it keeps the times before the edit.
        waiting = time_edits.record_edit(doc)

    _record_originals(doc)
    doc.corrected = 1
    doc.time_edit_reason = str(reason).strip()
    if start_moved:
        doc.start_time = new_start
    if end_moved:
        doc.end_time = new_end
    if new_category:
        doc.time_category = new_category
    if start_moved:
        doc.manual_start = 1
        if not (doc.manual_start_reason or "").strip():
            doc.manual_start_reason = str(reason).strip()

    doc.save(ignore_permissions=True)
    resync_interval_timesheet(doc)

    message = _("Times updated.")
    if waiting:
        message += " " + _("They count toward payroll once a manager approves them.")
    return {"status": "success", "message": message, "doc": doc.name,
            "edit_approval": time_edits.state(doc)}

@frappe.whitelist(methods=["POST"])
def approve_day(employee=None, date=None):
    from erpnext_enhancements.workforce.approval import approve_day as _approve_day
    return _approve_day(employee, date)

@frappe.whitelist(methods=["POST"])
def reopen_day(employee=None, date=None, reason=None):
    from erpnext_enhancements.workforce.approval import reopen_day as _reopen_day
    return _reopen_day(employee, date, reason)
