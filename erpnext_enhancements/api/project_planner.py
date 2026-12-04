"""Backend for the Project Planner desk page (``/desk/project-planner``).

The planner books people onto project Tasks by the hour. It answers two questions on one
screen: *when is each task happening and who is on it*, and *how many hours does each person
have left that day*. The second comes from ``project_enhancements.crew_availability``, the
engine the Maintenance Planner uses too, so the two planners can never disagree about who is
free (the operations manager, 2026-10-08).

* :func:`get_planner` returns the engine's per-person, per-day capacity for a range, a card for
  every dated task in it, the undated tasks of Active projects (the Unscheduled tray), the tasks
  short of crew, and the bookings the planner shows but does not own (``foreign``: maintenance
  visits, rental crew tasks, travel).
* :func:`save_task` is the one write: a drag, the card dialog and Undo all call it. A move that
  only gives ``start`` keeps the task's length. :func:`add_crew` (a person dropped on a card)
  and :func:`swap_crew` (a chip dropped on another person's row) build a crew and hand it to the
  same path.
* **Routes (Phase 2).** :func:`get_route` is one person's day as a drive: shop → stops in the
  order ``project_enhancements.routing`` picks → shop, with arrival times, drive minutes, a
  Google Maps link and what could not be located. :func:`suggest_dates` ranks the next days (and
  people) for a task by how much driving it would add to each person-day's route, so a task goes
  to whoever is already nearby. :func:`check_routes` asks Google whether the Routes API answers
  for this site's server key, for confirming a Cloud console change without reading a key.
* **Planning helpers (Phase 3A).** A task can be **tentative** (a pencil: soft hours, never a
  conflict, nobody assigned; ``save_task(tentative=...)``). Cards carry the task's
  **dependencies** (``depends_on``, and ``blocked_by`` for predecessors that end after it starts)
  and its **qualification gaps** (required credentials nobody on the crew currently holds:
  warnings only, never a block). Moving a task to start before a predecessor ends is a conflict
  line in the needs_reason flow; moving it later reports its ``successors`` so the page can offer
  :func:`shift_successors`. :func:`get_heatmap` is eight weeks of capacity per person per week,
  priced with Google switched off. :func:`get_overdue` and :func:`bulk_update` are the Overdue
  tray; :func:`copy_week` copies a week's tasks into another week as new Tasks.

Things this module is careful about, some of which look like bugs:

* **The schedule shows phase and crew work only (D6, P2 of the planner UX redesign).** A customer job
  carries about 40 template admin tasks, all dated its first day. :func:`get_planner` leaves out an
  open task that is neither under a ``Phase 100``-style group nor has a crew or a Planner Resource
  assignee (:func:`_hidden_by_display_rule`), and ``all_tasks=1`` brings them back. It is display only:
  the engine's capacity and bookings are the whole set, the Project filter still lists every project
  with open work, and the project drawer, search and the Task form are not filtered.

* **Overbooking never blocks.** When a change would leave someone over their hours, double-booked
  or booked on a day off, the save is *not* made and the caller gets ``needs_reason`` with the
  conflicts. Sent again with a ``reason``, it saves and the reason goes on the Task's timeline.
  A refusal would only move the work off the planner, where nobody sees the clash at all.
* **Only conflicts the change creates need a reason.** The check compares the task's day-by-day
  conflicts before and after; a task that was already over and only had its qualifications
  edited saves without a dialog, and nothing is checked when the dates, hours and crew are
  untouched.
* **Every save goes through ``doc.save()`` as the caller**, after ``check_permission("write")``,
  so ERPNext's own date checks speak (a task may not leave its project's expected window) and the
  crew-to-assignment sync runs. Their messages come back as ``warnings`` instead of a dialog per
  drag, as on the Maintenance Planner.
* **Optimistic locking on ``modified``**: a card that changed since the planner loaded is refused.
* **Rental crew tasks are not moved here.** Their dates follow the Rental Booking
  (``rental_logistics.sync_tasks`` rewrites them on every booking save), so they are reported as
  ``foreign`` and a date change on one is refused with a pointer to the booking.
* **Reads are raw SQL after a role gate**, like the Maintenance Planner's: the planner shows every
  project's tasks and every technician's visits to the people who schedule them.
* **ERPNext reschedules dependents on its own.** ``Task.on_update`` →
  ``reschedule_dependent_tasks`` pushes every *Open* task of the same project that depends on the
  saved one to the day after its new end (calendar days, time of day dropped). So a move the
  planner saves may already have pushed some successors; :func:`save_task` reports those as
  ``successors.auto_moved`` and leaves them out of ``successors.names``, the set the page should
  pass to :func:`shift_successors` so nobody is moved twice. :func:`shift_successors` saves the
  furthest successor first, so ERPNext finds nothing left to push.
* **Batch writes are all-or-nothing about conflicts.** :func:`shift_successors`, the reschedule
  action of :func:`bulk_update` and :func:`copy_week` check every change together (one engine
  pass, ``crew_availability.preview_batch``) and ask for one reason for the lot. Only
  :func:`bulk_update` reports per-task failures and carries on; it saves each task inside its own
  savepoint so a failure leaves nothing half-written.

The pure helpers (spans, cards, conflict deltas) take plain values so
``tests/test_project_planner.py`` runs them without a bench.
"""

import contextlib
import datetime
import json

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate, nowdate

from erpnext_enhancements.api import planner_history, planner_open
from erpnext_enhancements.project_enhancements import crew_availability as engine
from erpnext_enhancements.project_enhancements import (
	fountain_move_jobs,
	planner_tracking,
	project_window,
	routing,
)

# The people who schedule work: projects staff, and maintenance staff who must see project
# bookings on their technicians. The task reads below are raw SQL, so this set is the gate.
PLANNER_ROLES = {
	"System Manager",
	"Projects Manager",
	"Projects User",
	"Maintenance Supervisor",
	"Maintenance User",
}

# A month view shows six weeks; anything much longer is a mistake or a scrape.
MAX_RANGE_DAYS = 100
UNSCHEDULED_LIMIT = 300
ACTIVE_PROJECT = "Active"

# Who may ask Google whether Routes works (a billable call, and a question about the site's setup).
ROUTE_CHECK_ROLES = {"System Manager", "Projects Manager"}
# Route-aware date suggestions: how far ahead they look, and how many come back.
SUGGEST_MAX_DAYS = 30
SUGGEST_DEFAULT_DAYS = 10
SUGGEST_LIMIT = 8
NO_LOCATION_NOTE = (
	"This task has no location, so drive time is not considered. "
	"Set its address to get route-aware suggestions."
)

# Phase 3A.
HEATMAP_DEFAULT_WEEKS = 8
HEATMAP_MAX_WEEKS = 12
#: Heatmap load bands (firm hours / capacity): green up to 75%, amber up to 100%, red beyond.
HEATMAP_GREEN = 0.75
OVERDUE_DEFAULT_LIMIT = 200
OVERDUE_MAX_LIMIT = 500
#: Most tasks one bulk action or one week copy may touch.
BATCH_MAX = 100
BULK_ACTIONS = ("reschedule", "complete", "cancel")
COMPLETED = "Completed"
#: This site's spelling (a Property Setter on Task.status); ERPNext's own code writes "Cancelled".
CANCELED = "Canceled"
#: How far successors() walks: tasks, and levels of dependency.
SUCCESSOR_LIMIT = 200
SUCCESSOR_DEPTH = 25
#: The needs_reason key that dependency lines are filed under (the others are people).
DEPENDENCY_KEY = "Dependencies"
#: The conflict heading for what ERPNext's own Task.validate will refuse at Publish (v1.742.0).
ERPNEXT_KEY = "ERPNext"
#: An Employee Credential in one of these counts as held (Expired and Revoked do not).
CURRENT_CREDENTIAL_STATUSES = ("Valid", "Expiring")
DATE_FIELDS = ("exp_start_date", "exp_end_date", "custom_start_datetime", "custom_end_datetime")
#: P4: ``draft="auto"`` drafts a write when the task's project schedule is Draft (§4.8).
DRAFT_AUTO = "auto"


# ---------------------------------------------------------------------- pure helpers


def given(value):
	"""None for an argument the caller did not set. A form-encoded request turns a JavaScript
	``null`` or ``undefined`` into text, and an empty field into ``""``; none of them is a value to
	write, so a cleared field never wipes an estimate by accident (send 0 to clear one)."""
	if value is None or (isinstance(value, str) and value.strip() in ("", "null", "undefined")):
		return None
	return value


def parse_list(value):
	"""A list argument as sent by ``frappe.call``: a JSON string, a list, or None (unchanged)."""
	if value is None:
		return None
	if isinstance(value, str):
		value = value.strip()
		if not value:
			return []
		value = json.loads(value)
	if not isinstance(value, list | tuple):
		frappe.throw(_("Expected a list."))
	return list(value)


def plan_span(old_span, start=None, end=None):
	"""The task's new ``(first_day, last_day)``.

	Only ``start``: the task moves and keeps its length (an undated task becomes one day here;
	``_move`` first works out an end from its estimate, see ``engine.span_for_estimate``). Only
	``end``: the start stays. Both: as given. Neither: unchanged.
	"""
	first, last = engine._as_date(start), engine._as_date(end)
	if first and last:
		return first, last
	if first:
		if old_span:
			return first, first + (old_span[1] - old_span[0])
		return first, first
	if last:
		return (old_span[0] if old_span else last), last
	return old_span


def shift_datetime(value, days):
	"""A stored Date/Datetime value moved by ``days``, keeping its time of day."""
	moved = engine._as_datetime(value)
	if not moved:
		return None
	return (moved + datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def on_date(value, day):
	"""``day`` with the time of day ``value`` carried (midnight when it has none)."""
	old = engine._as_datetime(value)
	if old and old.time() != datetime.time():
		return f"{day} {old.strftime('%H:%M:%S')}"
	return str(day)


def conflict_delta(before, after):
	"""The conflicts in ``after`` that ``before`` did not already have, per person."""
	out = {}
	for label, messages in (after or {}).items():
		known = set((before or {}).get(label) or [])
		new = [message for message in messages if message not in known]
		if new:
			out[label] = new
	return out


def conflict_summary(conflicts):
	return "; ".join(f"{label}: {', '.join(messages)}" for label, messages in (conflicts or {}).items())


def schedule_state(task, crew):
	"""What the availability engine reads from a task: changing any of it can move hours."""
	return (
		str(engine.task_span(task)),
		str(engine.task_slot(task)),
		flt(task.get("expected_time")),
		tuple((m.get("resource"), flt(m.get("hours"))) for m in crew or []),
		engine.is_tentative(task),
		# Phase 4: a vehicle or asset added or taken off can create (or clear) a conflict too.
		tuple(sorted((e["type"], e["name"]) for e in engine.task_equipment(task.get("equipment")))),
	)


def as_bool(value):
	"""A Check argument as sent by ``frappe.call``: ``true``/``"true"``/``"1"``/``1`` → True.

	``cint("true")`` is 0 in Frappe, so a JavaScript boolean that arrives as text would read as
	"off" through ``cint`` alone.
	"""
	if isinstance(value, str):
		text = value.strip().lower()
		if text in ("true", "yes", "on"):
			return True
		if text in ("false", "no", "off", ""):
			return False
	return bool(cint(value))


def add_working_days(day, count, holidays=()):
	"""``day`` moved ``count`` working days (Monday to Friday, and not one of ``holidays``, a set of
	dates); negative goes back.

	Each step lands on the next working day, so a Saturday plus one is the Monday.
	"""
	day = engine._as_date(day)
	step = 1 if count >= 0 else -1
	for _i in range(abs(int(count))):
		day += datetime.timedelta(days=step)
		while day.weekday() >= 5 or day in holidays:
			day += datetime.timedelta(days=step)
	return day


def working_days_between(first, second, holidays=()):
	"""Signed count of working days (weekdays not in ``holidays``) after ``first`` up to and
	including ``second``."""
	first, second = engine._as_date(first), engine._as_date(second)
	if not first or not second or first == second:
		return 0
	low, high, sign = (first, second, 1) if second > first else (second, first, -1)
	return sign * sum(
		1
		for day in engine.daterange(low + datetime.timedelta(days=1), high)
		if day.weekday() < 5 and day not in holidays
	)


def dependent_days(old_span, new_span, holidays=()):
	"""How many working days the tasks that follow move with a task (P4, D10 and D15), signed.

	The tasks that follow wait on this one's **end**, so it is the end's move that carries them: a
	drag moves both ends alike, a resize of the right edge moves only the end, and a resize of the
	left edge moves nothing after it (0). An end moved from one weekend day to another still counts
	one day in its direction, as the old offer did. 0 when either span is missing. ``holidays``: the
	company's (:func:`_shift_holidays`), which are no working days either.
	"""
	if not old_span or not new_span:
		return 0
	old_last, new_last = engine._as_date(old_span[1]), engine._as_date(new_span[1])
	if not old_last or not new_last or old_last == new_last:
		return 0
	days = working_days_between(old_last, new_last, holidays)
	if not days:
		days = 1 if new_last > old_last else -1
	return days


def draft_choice(draft):
	"""The ``draft`` argument of a planner write: ``True`` (draft it), ``False`` (save it) or
	:data:`DRAFT_AUTO` (P4: draft it when its project's schedule is Draft, see :func:`_drafting`)."""
	value = given(draft)
	if isinstance(value, str) and value.strip().lower() == DRAFT_AUTO:
		return DRAFT_AUTO
	return bool(cint(value)) if value is not None else False


def unset_auto(draft):
	"""A planner write's ``draft`` with an unset one read as :data:`DRAFT_AUTO` (v1.742.0).

	Until v1.742.0 an unset flag meant "save it" on ``save_task``, ``add_crew``, ``swap_crew`` and
	``move_many``, and on the three writes that create a task, so a client that sent none (the AI
	connector, a script, a page that did not know the project) wrote live into a schedule nobody had
	published. The audit for this release found no caller that relies on that: the planner pages are
	the only callers, and every write but the creating ones already says ``draft="auto"``. An
	explicit ``0`` still saves, as before; nothing sends one."""
	return DRAFT_AUTO if given(draft) is None else draft


def drafts_new_task(draft, project):
	"""Whether a write that creates a task of ``project`` (quick add, duplicate, build out) keeps it
	as a drafted new task: ``draft=1`` always, ``0`` never, and unset or ``auto`` when the project's
	schedule is Draft (v1.742.0; :func:`unset_auto`). Before, those took ``draft=1`` only, and the
	page could not send it for a project not on the board yet, the usual case for a quick add or a
	build out on a new job."""
	choice = draft_choice(unset_auto(draft))
	return _project_drafts(project) if choice == DRAFT_AUTO else choice


def shift_working(value, count, holidays=()):
	"""A stored Date/Datetime value moved ``count`` working days, keeping its time of day."""
	day = engine._as_date(value)
	if not day:
		return None
	return on_date(value, add_working_days(day, count, holidays))


#: System Settings ``first_day_of_the_week`` → Python's weekday number (Monday 0 … Sunday 6).
WEEKDAY_NUMBERS = {name.capitalize(): index for index, name in enumerate(engine.WEEKDAYS)}
#: Frappe's own default when System Settings leaves it blank, and production's setting.
DEFAULT_FIRST_WEEKDAY = "Sunday"


def first_weekday(value):
	"""The weekday number of a ``first_day_of_the_week`` value; blank or unknown is Sunday."""
	name = str(value or "").strip().capitalize()
	return WEEKDAY_NUMBERS.get(name, WEEKDAY_NUMBERS[DEFAULT_FIRST_WEEKDAY])


def week_start(day, first=WEEKDAY_NUMBERS[DEFAULT_FIRST_WEEKDAY]):
	"""The first day of the week holding ``day``, for a week that starts on ``first``.

	``first`` is a weekday number (Monday 0 … Sunday 6) or a System Settings name ("Sunday"); an
	unknown name is Sunday. One helper for both: Phases 3A and 3B were built in parallel and each
	defined its own ``week_start``, one taking numbers and one names, and in the merged module the
	later silently replaced the earlier, moving every heatmap and Copy week to the wrong week.
	"""
	if not isinstance(first, int):
		first = first_weekday(first)
	day = engine._as_date(day)
	return day - datetime.timedelta(days=(day.weekday() - first) % 7)


def _site_first_weekday():
	"""System Settings ``first_day_of_the_week`` as a weekday number (Sunday when blank).

	The page builds its weeks from ``frappe.boot.sysdefaults.first_day_of_the_week``, the same
	field, so the heatmap's buckets and copy_week's "source week" line up with the week it shows.
	A plain field on a Single, so ``get_single_value`` is right here.
	"""
	try:
		value = frappe.db.get_single_value("System Settings", "first_day_of_the_week")
	except Exception:
		value = None
	return first_weekday(value)


def _moment(value):
	"""A datetime when ``value`` carries a time of day, else None (a bare date says no time)."""
	moment = engine._as_datetime(value)
	return moment if moment and moment.time() != datetime.time() else None


def _start_moment(task):
	slot = engine.task_slot(task)
	return slot[0] if slot else _moment(task.get("exp_start_date"))


def _end_moment(task):
	slot = engine.task_slot(task)
	return slot[1] if slot else _moment(task.get("exp_end_date"))


def blocked_by(task, predecessors):
	"""``[{"task", "subject", "end"}]``: the predecessors still running when ``task`` starts.

	A predecessor blocks when its last day is after the task's first day, or on that same day
	when both carry a time and it ends after the task starts. A same-day handoff with no times
	(a morning install, an afternoon test) is not flagged. Finished predecessors never block, nor
	does an undated one or an undated task.
	"""
	span = engine.task_span(task)
	if not span:
		return []
	out = []
	for pred in predecessors or []:
		if pred.get("status") in engine.FINISHED_STATUSES:
			continue
		pred_span = engine.task_span(pred)
		if not pred_span:
			continue
		late = pred_span[1] > span[0]
		if not late and pred_span[1] == span[0]:
			ends, starts = _end_moment(pred), _start_moment(task)
			late = bool(ends and starts and ends > starts)
		if late:
			out.append(
				{
					"task": pred.get("name"),
					"subject": pred.get("subject") or pred.get("name"),
					"end": str(pred_span[1]),
				}
			)
	return out


def dependency_conflicts(task, predecessors):
	"""The needs_reason lines for :func:`blocked_by`: ``"Starts before TASK-1 (Dig) ends on DATE"``."""
	return [
		_("Starts before {0} ({1}) ends on {2}").format(entry["task"], entry["subject"], entry["end"])
		for entry in blocked_by(task, predecessors)
	]


def _credential_is_current(row, credential_type, last_day):
	if row.get("credential_type") != credential_type:
		return False
	if row.get("status") not in CURRENT_CREDENTIAL_STATUSES:
		return False
	expires = engine._as_date(row.get("expires_on"))
	return not expires or not last_day or expires >= last_day


def qualification_gaps(required, crew, held, last_day):
	"""The required credential types that **nobody on the crew** currently holds.

	``held`` is ``{resource: [{"credential_type", "status", "expires_on"}]}``. Current means
	status Valid or Expiring and ``expires_on`` blank (never expires) or on/after ``last_day``,
	the task's last day: a ticket that lapses mid-job does not cover it. A task with no crew has
	no gaps to report (the Needs crew tray already says so). Warnings only, never a block.
	"""
	crew = [m for m in crew or [] if m.get("resource")]
	if not required or not crew:
		return []
	last_day = engine._as_date(last_day)
	out = []
	for credential_type in dict.fromkeys(c for c in required if c):
		if not any(
			_credential_is_current(row, credential_type, last_day)
			for member in crew
			for row in (held or {}).get(member["resource"]) or []
		):
			out.append(credential_type)
	return out


def qualification_warning(gaps):
	"""``"No one on the crew holds: Confined Space Entry, Forklift"``, or None."""
	return _("No one on the crew holds: {0}").format(", ".join(gaps)) if gaps else None


def heatmap_cell(cells):
	"""One person's week from the engine's day cells: totals, plus the days over and off.

	``free`` sums each day's free hours (a day over does not eat into another day's spare time);
	``over_days`` counts days whose firm hours exceed capacity; ``off_days`` counts holidays and
	time off (full or half), not the days a work pattern simply does not cover. ``load`` is firm
	hours over capacity (None with no capacity) and ``level`` the band the page colors by.
	"""
	capacity = booked = soft = free = 0.0
	over = off = 0
	for cell in cells:
		capacity += flt(cell.get("capacity"))
		booked += flt(cell.get("booked"))
		soft += flt(cell.get("soft_booked"))
		free += flt(cell.get("free"))
		if flt(cell.get("booked")) - flt(cell.get("capacity")) > engine.TOLERANCE:
			over += 1
		if cell.get("off") and cell.get("off") != "Not a work day":
			off += 1
	load = round(booked / capacity, 3) if capacity > 0 else None
	if load is None:
		level = "red" if booked > engine.TOLERANCE else None
	elif load <= HEATMAP_GREEN:
		level = "green"
	elif booked - capacity <= engine.TOLERANCE:
		level = "amber"
	else:
		level = "red"
	return {
		"capacity": round(capacity, 2),
		"booked": round(booked, 2),
		"soft_booked": round(soft, 2),
		"free": round(free, 2),
		"over_days": over,
		"off_days": off,
		"load": load,
		"level": level,
	}


def build_card(
	task,
	crew,
	booked,
	credentials,
	today,
	can_edit,
	depends_on=None,
	predecessors=None,
	held=None,
	equipment=None,
	equipment_conflicts=None,
	actuals=None,
):
	"""One task card, from a Task row (or doc) and its resolved crew.

	``crew`` is ``[{"resource", "label", "hours", "is_lead"}]``; ``booked`` maps a resource to
	the hours the engine allocated it over the task's whole span. ``depends_on`` names the task's
	predecessors and ``predecessors`` are their rows (for ``blocked_by``); ``held`` is the crew's
	current credentials (:func:`qualification_gaps`), None when they could not be read.

	Phase 4: ``equipment`` is ``[{"type", "name", "label"}]`` and ``equipment_conflicts`` its
	sentences (the card's ``conflicts``, a list, empty when there are none); ``actuals`` is
	``{person key: clocked hours}`` (``planner_tracking.task_actuals``), giving ``actual_hours``,
	each crew entry's ``actual`` and ``over_plan``.
	"""
	span = engine.task_span(task)
	slot = engine.task_slot(task)
	crew = crew or []
	crew_size = max(cint(task.get("custom_crew_size")), 0)
	today = getdate(today)
	gaps = qualification_gaps(credentials, crew, held, span[1] if span else today) if held is not None else []
	actuals = actuals or {}
	actual_hours = round(sum(flt(h) for h in actuals.values()), 2)
	planned = planner_tracking.planned_total(task, booked)
	return {
		"name": task.get("name"),
		"subject": task.get("subject") or task.get("name"),
		"project": task.get("project"),
		"project_title": task.get("project_title") or task.get("project"),
		"project_type": task.get("project_type") or None,  # Phase 6C: Color by job type
		"status": task.get("status"),
		"start": str(span[0]) if span else None,
		"end": str(span[1]) if span else None,
		"slot": engine._slot_text(slot),
		"expected_time": flt(task.get("expected_time")),
		"crew": [
			{
				"resource": member.get("resource"),
				"label": member.get("label") or member.get("resource"),
				"hours": member.get("hours"),
				"is_lead": bool(member.get("is_lead")),
				"booked": round(flt((booked or {}).get(member.get("resource"))), 2),
				"actual": round(flt(actuals.get(member.get("resource"))), 2),
			}
			for member in crew
		],
		"crew_size": crew_size,
		"credentials": list(credentials or []),
		"short": max(crew_size - len(crew), 0),
		"modified": str(task.get("modified")),
		"movable": bool(can_edit and not task.get("custom_rental_booking")),
		"overdue": bool(
			task.get("status") == "Overdue"
			or (span and span[1] < today and task.get("status") not in engine.FINISHED_STATUSES)
		),
		"rental_kind": task.get("custom_rental_task_kind") or None,
		"color": task.get("color") or None,
		"tentative": engine.is_tentative(task),
		"depends_on": list(depends_on or []),
		"blocked_by": blocked_by(task, predecessors),
		"qualification_gaps": gaps,
		"qualification_warning": qualification_warning(gaps),
		"equipment": list(equipment or []),
		# The card's own problems: today only its vehicle/asset clashes, as sentences. (The
		# needs_reason ``conflicts`` of a save is a different thing: a dict keyed by person.)
		"conflicts": list(equipment_conflicts or []),
		"planned_hours": planned,
		"actual_hours": actual_hours,
		"over_plan": planner_tracking.is_over_plan(planned, actual_hours, task.get("status")),
	}


def needs_crew(card, assignees):
	"""Short of crew: nobody on it at all (no crew, no open assignee), or fewer than it needs."""
	if not card["crew"] and not assignees:
		return True
	return bool(card["crew_size"] and len(card["crew"]) < card["crew_size"])


# ---------------------------------------------------------------------- reads


def _require_planner():
	if frappe.session.user == "Administrator":
		return
	if not PLANNER_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Only projects and maintenance staff can use the planner."), frappe.PermissionError)


@frappe.whitelist()
def get_planner(start, end, draft=0, all_tasks=0, google=1, done=0):
	"""Everything the planner draws for ``start``..``end`` (inclusive). See the module docstring.

	``draft=1`` (Phase 3B draft mode) overlays the caller's unpublished Draft rows first; see
	:func:`_draft_overlay`. ``all_tasks=1`` brings back the tasks the schedule leaves out by default
	(D6, P2 of the planner UX redesign: :func:`_hidden_by_display_rule`) and is today's answer.
	``google=0`` prices each person-day's drive padding from the engine's own estimate and the drive
	time cache, never asking Google: the Lookahead (P5, ``planner_lookahead.get_lookahead``) reads
	three to six weeks at once, and spec §6 runs it with Google off. Unset, as before.
	``done=1`` (v1.796.0, Display ▸ Show done work) adds the range's done tasks as ``finished`` cards,
	which a manager may move onto old dates (``planner_history.add_done_work``); the engine's capacity,
	bookings and conflicts are computed exactly as without it.
	"""
	_require_planner()
	start, end = getdate(start), getdate(end)
	if end < start:
		frappe.throw(_("The end date is before the start date."))
	if date_diff(end, start) > MAX_RANGE_DAYS:
		frappe.throw(_("Pick a range of {0} days or less.").format(MAX_RANGE_DAYS))
	today = getdate(nowdate())
	can_edit = bool(frappe.has_permission("Task", "write"))
	overlay = _draft_overlay() if cint(given(draft)) else None
	google = True if given(google) is None else as_bool(google)

	if overlay:
		data = engine._compute(
			start, end, exclude=overlay["exclude"], extra=overlay["extra"], equipment=True, google=google
		)
	else:
		data = engine._compute(start, end, equipment=True, google=google)
	# v1.753.0: what a tap may open for this person: a name's Employee, a visit, a trip (planner_open).
	planner_open.mark_people(data["resources"])
	planner_open.mark_bookings(planner_open.day_bookings(data["days"]))
	labels = {r["name"]: r["label"] for r in data["resources"]}
	unscheduled_rows = _unscheduled()
	crew_rows, todo_users = engine.read_crews([row.get("name") for row in unscheduled_rows])
	# The projects listed are the ones with open work, hidden or not: the display rule thins the cards,
	# not the Project filter (a remembered project must not reset because its tasks are all admin).
	project_names = {
		row.get("project")
		for row in list(data["tasks"]) + list(unscheduled_rows)
		if row.get("project") and not row.get("custom_rental_booking")
	}
	all_tasks = bool(cint(given(all_tasks)))
	hidden = (
		set()
		if all_tasks
		else _hidden_by_display_rule(
			data, unscheduled_rows, crew_rows, todo_users, overlay["drafted"] if overlay else ()
		)
	)
	unscheduled_rows = [row for row in unscheduled_rows if row.get("name") not in hidden]
	card_names = [t.get("name") for t in data["tasks"]] + [r.get("name") for r in unscheduled_rows]
	credentials = _credentials(card_names)
	depends_on = _dependencies(card_names)
	predecessors = _task_rows({p for preds in depends_on.values() for p in preds})
	held = _held_credentials(
		{r["name"]: r for r in data["resources"]},
		{c for types in credentials.values() for c in types},
	)
	# Phase 4: vehicles/equipment (the dated tasks' from the engine pass, the tray's read here) and
	# the kiosk's clocked hours for every card, in one read each.
	equipment = dict(data.get("equipment") or {})
	equipment.update(_equipment_labelled(engine.read_equipment([r.get("name") for r in unscheduled_rows])))
	equipment_conflicts = data.get("equipment_conflicts") or {}
	actuals, _actual_labels = planner_tracking.task_actuals(card_names)

	def labelled(crew):
		return [dict(m, label=m.get("label") or labels.get(m["resource"]) or m["resource"]) for m in crew]

	def extras(name):
		preds = depends_on.get(name) or []
		return {
			"depends_on": preds,
			"predecessors": [predecessors[p] for p in preds if p in predecessors],
			"held": held,
			"equipment": equipment.get(name),
			"equipment_conflicts": equipment_conflicts.get(name),
			"actuals": actuals.get(name),
		}

	tasks, needs, foreign = [], [], []
	for task in data["tasks"]:
		name = task.get("name")
		if task.get("custom_rental_booking"):
			if not data["crews"].get(name):
				foreign.extend(_crewless_rental(task, start, end))
			continue
		if name in hidden:
			continue
		card = build_card(
			task,
			labelled(data["crews"].get(name) or []),
			data["task_hours"].get(name),
			credentials.get(name),
			today,
			can_edit,
			**extras(name),
		)
		tasks.append(card)
		if needs_crew(card, data["todo_users"].get(name)):
			needs.append(name)

	for resource, per_day in data["days"].items():
		for day, cell in per_day.items():
			for booking in cell["bookings"]:
				if booking["kind"] in ("visit", "rental", "travel"):
					foreign.append(
						{
							"kind": booking["kind"],
							"key": f"{booking['kind']}|{booking.get('key') or booking['ref']}|{resource}|{day}",
							"ref": booking["ref"],
							"label": booking["label"],
							"date": day,
							"resource": resource,
							"hours": booking["hours"],
							# v1.788.0: the project (an ID; the page knows the title) and the time slot, for the
							# Calendar's order by project and the hover card's Time row.
							"project": booking.get("project"),
							"slot": booking.get("slot"),
							# v1.601.0: a pencilled maintenance visit is drawn as a pencil here too.
							"tentative": bool(booking.get("tentative")),
							# A projected visit has no record yet: a tap opens the contract, and only
							# what this person may open opens at all (v1.753.0, planner_open).
							"projected": bool(booking.get("projected")),
							"open": booking.get("open", True),
						}
					)

	unscheduled = [
		build_card(
			row,
			labelled(
				engine.resolve_crew(
					crew_rows.get(row.get("name")), todo_users.get(row.get("name")), data["user_to_resource"]
				)
			),
			{},
			credentials.get(row.get("name")),
			today,
			can_edit,
			**extras(row.get("name")),
		)
		for row in unscheduled_rows
	]
	_phase5_cards(tasks + unscheduled, today)  # Phase 5: outdoor / customer-facing flags, weather
	fountain_move_jobs.mark_read_only(tasks + unscheduled)  # moved on the Maintenance Planner

	result = {
		"start": str(start),
		"end": str(end),
		"today": str(today),
		"resources": data["resources"],
		"days": data["days"],
		"tasks": tasks,
		"unscheduled": unscheduled,
		"needs_crew": needs,
		"foreign": foreign,
		"projects": _projects(project_names),
		"settings": {
			"default_day_hours": data["settings"]["default_day_hours"],
			"maintenance_visit_hours": data["settings"]["maintenance_visit_hours"],
		},
		"can_edit": can_edit,
		# P2: whether this answer is the whole set, and how many open tasks the display rule left out of it.
		"all_tasks": all_tasks,
		"hidden_tasks": len(hidden),
	}
	result.update(_phase6d().payload_extras(start, end, data["days"]))  # day_notes, block_notes, can_schedule
	result = _with_drafts(result, overlay, start, end) if overlay is not None else result
	if cint(given(done)):
		# Last, so the drafts, the notes and the display rule above never see a done task.
		planner_history.add_done_work(result, start, end, data, all_tasks=all_tasks)
	return result


def _hidden_by_display_rule(data, unscheduled_rows, crew_rows, todo_users, drafted=()):
	"""Names of the open tasks the schedule leaves out unless ``all_tasks`` (D6, P2 of the planner UX
	redesign): "phases + crew work only".

	A task shows when it sits under a phase group (:func:`engine.tasks_under_a_phase`) or has someone
	on it: a crew row, or an open assignee who is a Planner Resource. Everything else is the template
	admin and billing checklist (about 40 tasks a job, all dated the project's first day), which stays
	on the project, on the Task and in search, and comes back with "Show all tasks".

	**Display only.** ``data`` is the engine's whole answer; the capacity, the bookings and the
	conflicts it computed are untouched, and a task with a crew booking is by this rule never hidden.
	A rental crew task is not subject to it (it is not a template task), and neither is a task the
	caller has drafted, which would otherwise vanish the moment it was created.
	"""
	drafted = set(drafted or ())
	crewed, candidates = {}, []
	for task in data["tasks"]:
		name = task.get("name")
		if task.get("custom_rental_booking") or name in drafted:
			continue
		candidates.append(name)
		crewed[name] = bool(data["crews"].get(name))
	for row in unscheduled_rows:
		name = row.get("name")
		if name in drafted:
			continue
		candidates.append(name)
		crewed[name] = bool(
			engine.resolve_crew(crew_rows.get(name), todo_users.get(name), data["user_to_resource"])
		)
	under = engine.tasks_under_a_phase([name for name in candidates if not crewed[name]])
	return {name for name in candidates if not crewed[name] and name not in under}


def _crewless_rental(task, start, end):
	"""A rental crew task nobody is on still belongs on the calendar, against nobody."""
	span = engine.task_span(task)
	if not span:
		return []
	return [
		{
			"kind": "rental",
			"key": f"rental|{task.get('name')}||{day}",
			"ref": task.get("name"),
			"label": task.get("subject") or task.get("name"),
			"date": str(day),
			"resource": None,
			"hours": None,
			# v1.788.0: the same keys as every other foreign item (the Calendar's order, the hover card).
			"project": task.get("project"),
			"slot": None,
		}
		for day in engine.daterange(max(span[0], start), min(span[1], end))
	]


def _unscheduled():
	"""Undated open tasks on Active customer-job projects (``engine.PLANNER_PROJECT_TYPES``),
	newest project first. Python re-checks "undated" and "customer job"."""
	cols = engine._task_columns()
	selected = ", ".join(f"{expr} AS `{column}`" for column, expr in cols.items())
	type_expr, stream = engine.planner_job_sql("p")
	rows = frappe.db.sql(
		f"""
		SELECT
			t.name, t.subject, t.project, t.status, t.exp_start_date, t.exp_end_date,
			t.expected_time, t.color, t.modified, {selected},
			p.project_name AS project_title,
			{type_expr} AS project_type, {stream} AS planner_stream
		FROM `tabTask` t
		INNER JOIN `tabProject` p ON p.name = t.project
		WHERE IFNULL(t.is_group, 0) = 0
			AND IFNULL(t.is_template, 0) = 0
			AND IFNULL(t.status, '') NOT IN %(finished)s
			AND p.status = %(active)s
			AND {engine.planner_job_condition("p")}
			AND t.exp_start_date IS NULL
			AND t.exp_end_date IS NULL
		ORDER BY p.creation DESC, t.creation
		LIMIT %(limit)s
		""",
		{
			"finished": engine.FINISHED_STATUSES,
			"active": ACTIVE_PROJECT,
			"limit": UNSCHEDULED_LIMIT,
			**engine.PLANNER_SQL_VALUES,
		},
		as_dict=True,
	)
	return [
		row
		for row in rows
		if not engine.task_span(row) and not row.get("custom_rental_booking") and engine.is_planner_job(row)
	]


def _credentials(task_names):
	out = {}
	names = [n for n in dict.fromkeys(task_names or []) if n]
	if not names:
		return out
	for row in frappe.get_all(
		"Task Required Credential",
		filters={"parenttype": "Task", "parent": ["in", names]},
		fields=["parent", "credential_type"],
		order_by="idx asc",
		limit_page_length=0,
	):
		if row.get("credential_type"):
			out.setdefault(row.get("parent"), []).append(row.get("credential_type"))
	return out


def _dependencies(task_names):
	"""``{task: [predecessor, ...]}`` from ERPNext's ``depends_on`` table (Task Depends On)."""
	out = {}
	names = [n for n in dict.fromkeys(task_names or []) if n]
	if not names:
		return out
	for row in frappe.get_all(
		"Task Depends On",
		filters={"parenttype": "Task", "parent": ["in", names]},
		fields=["parent", "task"],
		order_by="idx asc",
		limit_page_length=0,
	):
		task = row.get("task")
		if task and task not in out.setdefault(row.get("parent"), []):
			out[row.get("parent")].append(task)
	return out


def _task_rows(names):
	"""``{name: row}`` with what spans, dependencies and successors need, for any Tasks."""
	names = sorted({n for n in names or () if n})
	if not names:
		return {}
	optional = [
		column
		for column, expr in engine._task_columns().items()
		if expr != "NULL"
		and column
		in ("custom_start_datetime", "custom_end_datetime", "custom_rental_booking", "custom_tentative")
	]
	return {
		row.get("name"): row
		for row in frappe.get_all(
			"Task",
			filters={"name": ["in", names]},
			fields=[
				"name",
				"subject",
				"project",
				"status",
				"exp_start_date",
				"exp_end_date",
				"modified",
				*optional,
			],
			limit_page_length=0,
		)
	}


def _resource_people(names):
	"""``{resource: {"name", "employee", "user"}}`` for Planner Resources, active or not."""
	names = [n for n in dict.fromkeys(names or []) if n]
	if not names:
		return {}
	return {
		row.get("name"): row
		for row in frappe.get_all(
			"Planner Resource",
			filters={"name": ["in", names]},
			fields=["name", "employee", "user"],
			limit_page_length=0,
		)
	}


def _held_credentials(people, credential_types):
	"""``{resource: [{"credential_type", "status", "expires_on"}]}``: current Employee Credentials.

	``people`` maps a resource to a row with ``employee`` and ``user``; a credential counts for a
	resource through either. One query for every card on the screen, filtered to the credential
	types some card asks for and to Valid/Expiring; ``expires_on`` is judged per task in Python
	(a blank one never expires, and a ``<`` filter would match NULLs). None when the doctype is
	not installed, so a missing HR module reads as "unknown", never as a gap.
	"""
	types = sorted({t for t in credential_types or () if t})
	if not types or not people:
		return {}
	try:
		if not frappe.db.exists("DocType", "Employee Credential"):
			return None
	except Exception:
		return None
	by_employee, by_user = {}, {}
	for resource, row in people.items():
		if row.get("employee"):
			by_employee.setdefault(row["employee"], []).append(resource)
		if row.get("user"):
			by_user.setdefault(row["user"], []).append(resource)
	if not by_employee and not by_user:
		return {}
	out = {}
	for row in frappe.get_all(
		"Employee Credential",
		filters={"credential_type": ["in", types], "status": ["in", list(CURRENT_CREDENTIAL_STATUSES)]},
		or_filters={
			"employee": ["in", sorted(by_employee) or ["__none__"]],
			"user": ["in", sorted(by_user) or ["__none__"]],
		},
		fields=["employee", "user", "credential_type", "status", "expires_on"],
		limit_page_length=0,
	):
		owners = set(by_employee.get(row.get("employee")) or []) | set(by_user.get(row.get("user")) or [])
		for resource in owners:
			out.setdefault(resource, []).append(row)
	return out


def _projects(names):
	"""Active customer-job projects plus any project on a card, for the project and PM filters.

	Internal projects are not offered (the operations manager, 2026-10-09, ``engine.PLANNER_PROJECT_TYPES``). A card's
	project that is not a customer job can only be a rental crew task's, which counts anyway.

	P3: each also carries its ``schedule`` (:func:`project_schedule`), once the columns exist.
	"""
	try:
		owner = "e.employee_name" if frappe.db.has_column("Project", "custom_project_owner") else "NULL"
	except Exception:
		owner = "NULL"
	join = "LEFT JOIN `tabEmployee` e ON e.name = p.custom_project_owner" if owner != "NULL" else ""
	states = _has_schedule_columns()
	state_columns = (
		", p.custom_schedule_status, p.custom_schedule_published_on, p.custom_baseline_set_on"
		if states
		else ""
	)
	rows = frappe.db.sql(
		f"""
		SELECT p.name, p.project_name AS title, {owner} AS pm{state_columns}
		FROM `tabProject` p
		{join}
		WHERE (p.status = %(active)s AND {engine.planner_job_condition("p")}) OR p.name IN %(names)s
		ORDER BY p.project_name
		""",
		{
			"active": ACTIVE_PROJECT,
			"names": tuple(sorted(names)) or ("__none__",),
			**engine.PLANNER_SQL_VALUES,
		},
		as_dict=True,
	)
	return [
		dict(
			{"name": r.get("name"), "title": r.get("title") or r.get("name"), "pm": r.get("pm")},
			**({"schedule": project_schedule(r)} if states else {}),
		)
		for r in rows
	]


# ---------------------------------------------------------------------- writes


def _load(task, modified, allow_move_job=False):
	"""The task to edit, permission- and staleness-checked. A Fountain Move task is refused unless
	``allow_move_job``: those are scheduled on the Maintenance Planner (``fountain_move_jobs``)."""
	_require_planner()
	doc = frappe.get_doc("Task", task)
	doc.check_permission("write")
	if not allow_move_job:
		fountain_move_jobs.refuse_on_project_planner(doc)
	if str(doc.modified) != str(modified):
		frappe.throw(
			_("This task was changed by someone else since the planner loaded. Refresh and try again."),
			title=_("Task Out of Date"),
		)
	return doc


def _state(doc):
	"""The task as the engine reads it, from a doc that may have unsaved edits."""
	keys = (
		"name",
		"subject",
		"project",
		"status",
		"modified",
		"color",
		"exp_start_date",
		"exp_end_date",
		"expected_time",
		"custom_start_datetime",
		"custom_end_datetime",
		"custom_rental_booking",
		"custom_rental_task_kind",
		"custom_crew_size",
		"custom_tentative",
	)
	state = {key: doc.get(key) for key in keys}
	# Phase 4: the task's vehicles and assets, as the engine judges them (``equipment`` on a
	# hypothetical task replaces its stored rows in ``engine._compute``).
	state["equipment"] = engine.task_equipment(doc.get("custom_equipment"))
	return state


def _resources(names):
	names = [n for n in dict.fromkeys(names or []) if n]
	if not names:
		return {}
	rows = frappe.get_all(
		"Planner Resource",
		filters={"name": ["in", names]},
		fields=["name", "resource_name", "user", "is_active"],
		limit_page_length=0,
	)
	return {row.get("name"): row for row in rows}


def _current_crew(doc):
	"""The task's crew as the engine sees it: crew rows, else open assignees who are resources."""
	rows = [
		{
			"resource": row.get("resource"),
			"resource_name": row.get("resource_name"),
			"hours": row.get("hours"),
			"is_lead": row.get("is_lead"),
		}
		for row in (doc.get("custom_crew") or [])
	]
	user_to_resource = {}
	todo_users = []
	# A drafted new task has no assignments to read: nothing exists to be assigned yet.
	if not rows and not is_draft_ref(doc.get("name")):
		todo_users = frappe.get_all(
			"ToDo",
			filters={"reference_type": "Task", "reference_name": doc.name, "status": "Open"},
			pluck="allocated_to",
		)
		if todo_users:
			for row in frappe.get_all(
				"Planner Resource",
				filters={"user": ["in", todo_users], "is_active": 1},
				fields=["name", "user"],
				limit_page_length=0,
			):
				user_to_resource[row.get("user")] = row.get("name")
	crew = engine.resolve_crew(rows, todo_users, user_to_resource)
	missing = [m["resource"] for m in crew if not m.get("label")]
	if missing:
		found = _resources(missing)
		for member in crew:
			if not member.get("label"):
				member["label"] = (found.get(member["resource"]) or {}).get("resource_name") or member[
					"resource"
				]
	return crew


def _set_crew(doc, crew, previous):
	"""Replace the crew rows. A resource must exist, and be active unless it was already on."""
	wanted = []
	for entry in crew:
		entry = {"resource": entry} if isinstance(entry, str) else dict(entry or {})
		if entry.get("resource") and entry["resource"] not in [w["resource"] for w in wanted]:
			wanted.append(entry)
	found = _resources([w["resource"] for w in wanted])
	already = {m.get("resource") for m in previous}
	doc.set("custom_crew", [])
	for entry in wanted:
		row = found.get(entry["resource"])
		if not row:
			frappe.throw(_("{0} is not a Planner Resource.").format(entry["resource"]))
		if not cint(row.get("is_active")) and entry["resource"] not in already:
			frappe.throw(
				_("{0} is not active on the planner.").format(row.get("resource_name") or row.get("name"))
			)
		hours = flt(entry.get("hours"))
		if hours < 0:
			frappe.throw(_("Hours cannot be negative."))
		doc.append(
			"custom_crew",
			{
				"resource": entry["resource"],
				"resource_name": row.get("resource_name"),
				"user": row.get("user"),
				"hours": hours,
				"is_lead": cint(entry.get("is_lead")),
			},
		)


def _move(doc, start, end):
	"""Set the task's dates. Only ``start``: every date field shifts by the same days."""
	state = _state(doc)
	old = engine.task_span(state)
	if not old and engine._as_date(start) and not engine._as_date(end):
		# Scheduled from the Unscheduled tray: long enough for its estimate, not always one day.
		people = max(len(_current_crew(doc)), cint(doc.get("custom_crew_size")), 1)
		end = engine.span_for_estimate(
			start, doc.get("expected_time"), people, engine.get_settings()["default_day_hours"]
		)[1]
	new = plan_span(old, start, end)
	if not new or new == old:
		return
	if new[1] < new[0]:
		frappe.throw(_("The end date is before the start date."))
	# v1.787.0: a task with subtasks takes its dates from them (task_enhancements/parent_dates.py);
	# the Task hooks would re-derive them on save and the move would silently not stick. The planner
	# lists leaf tasks (is_group = 0) and skips group rows on copy, so this is a backstop for a task
	# that gained subtasks since the grid was drawn.
	refusal = _subtask_refusal(doc)
	if refusal:
		frappe.throw(refusal)
	if doc.get("custom_rental_booking"):
		frappe.throw(
			_("This task's dates follow Rental Booking {0}. Change them on the booking.").format(
				doc.custom_rental_booking
			)
		)
	shift = (new[0] - old[0]).days if old else None
	if old and engine._as_date(start) and not engine._as_date(end):
		for field in ("exp_start_date", "exp_end_date"):
			if doc.get(field):
				doc.set(field, shift_datetime(doc.get(field), shift))
		if not doc.get("exp_start_date"):
			doc.exp_start_date = str(new[0])
		if not doc.get("exp_end_date"):
			doc.exp_end_date = on_date(doc.get("exp_start_date"), new[1])
	else:
		doc.exp_start_date = on_date(doc.get("exp_start_date"), new[0])
		doc.exp_end_date = on_date(doc.get("exp_end_date"), new[1])
	# A same-day slot decides the task's day (task_span), so it travels with the start.
	if shift:
		for field in ("custom_start_datetime", "custom_end_datetime"):
			if doc.get(field):
				doc.set(field, shift_datetime(doc.get(field), shift))


def _subtask_refusal(doc):
	"""Why ``doc``'s dates cannot be moved here, or None: a task with subtasks follows them
	(``parent_dates.refusal``). A draft-to-be has no subtasks; a lookup that fails refuses nothing."""
	name = doc.get("name")
	if not name or is_draft_ref(name):
		return None
	try:
		from erpnext_enhancements.task_enhancements import parent_dates

		return parent_dates.refusal(name)
	except Exception:
		return None


def _take_messages(log, mark):
	"""The messages queued since ``mark``, as text, taken off the log so no dialog pops up."""
	if log is None:
		return []
	from erpnext_enhancements.api.maintenance_planner import _message_text

	out = [w for w in (_message_text(message) for message in log[mark:]) if w]
	del log[mark:]
	return out


def _message_log():
	log = getattr(frappe.local, "message_log", None)
	return log if isinstance(log, list) else None


def _save(doc):
	"""``doc.save()`` as the caller; what it said through msgprint comes back as warnings.

	v1.742.0: the project's expected window is widened first where the task now needs it
	(``project_window.widen_for_task``): on this site it is derived from the tasks, and ERPNext would
	otherwise refuse moving the last task later or the first one earlier. Every live planner save and
	Publish come through here or :func:`_insert_doc`."""
	log = _message_log()
	mark = len(log) if log is not None else 0
	project_window.widen_for_task(doc)
	doc.save()
	return _take_messages(log, mark)


def _predecessor_rows(doc):
	"""The rows of the task's ``depends_on`` predecessors (from the doc, so unsaved rows count)."""
	names = [row.get("task") for row in (doc.get("depends_on") or []) if row.get("task")]
	rows = _task_rows(names) if names else {}
	return [rows[name] for name in dict.fromkeys(names) if name in rows]


def _new_dependency_conflicts(doc, before_state, after_state):
	"""Dependency lines the change creates (a tentative task never has any: it needs no reason)."""
	if engine.is_tentative(after_state):
		return []
	predecessors = _predecessor_rows(doc)
	if not predecessors:
		return []
	known = (
		set() if engine.is_tentative(before_state) else set(dependency_conflicts(before_state, predecessors))
	)
	return [line for line in dependency_conflicts(after_state, predecessors) if line not in known]


def _open_successor(row):
	return bool(
		row
		and row.get("status") not in engine.FINISHED_STATUSES
		and not row.get("custom_rental_booking")
		and engine.task_span(row)
	)


def _successor_snapshot(name):
	"""``{successor: (start, end)}`` as stored, before a save that may move them."""
	names = successors(name)
	rows = _task_rows(names)
	return {
		n: (str(rows[n].get("exp_start_date")), str(rows[n].get("exp_end_date"))) for n in names if n in rows
	}


def _successor_report(snapshot, days):
	"""``{"count", "names", "days", "auto_moved"}`` after a move later, or None with nothing to offer.

	``auto_moved`` are the successors ERPNext's own ``reschedule_dependent_tasks`` already pushed
	during the save; ``names`` (and ``count``) are the open ones still where they were, which is
	what :func:`shift_successors` should be given.
	"""
	if not snapshot:
		return None
	rows = _task_rows(list(snapshot))
	auto_moved, names = [], []
	for name, before in snapshot.items():
		row = rows.get(name)
		if not _open_successor(row):
			continue
		if (str(row.get("exp_start_date")), str(row.get("exp_end_date"))) != before:
			auto_moved.append(name)
		else:
			names.append(name)
	if not names and not auto_moved:
		return None
	return {"count": len(names), "names": names, "days": days, "auto_moved": auto_moved}


def _apply(
	doc,
	start=None,
	end=None,
	expected_time=None,
	crew_size=None,
	crew=None,
	credentials=None,
	reason=None,
	tentative=None,
	equipment=None,
	dependents=False,
	auto=False,
	pairs=None,
):
	"""The shared write: edit, check for new conflicts, save or ask for a reason.

	``dependents`` (P4): the tasks that follow move with it (:func:`_follower_docs`), checked and
	saved together; ``auto`` skips a follower whose project would draft it (``draft="auto"``).
	``pairs``, when a list, gets each follower's ``{"name", "before", "after"}`` for the notice."""
	before_state = _state(doc)
	before_crew = _current_crew(doc)

	_move(doc, start, end)
	if expected_time is not None:
		hours = flt(expected_time)
		if hours < 0:
			frappe.throw(_("Expected hours cannot be negative."))
		doc.expected_time = hours
	if crew_size is not None:
		doc.custom_crew_size = max(cint(crew_size), 0)
	if crew is not None:
		_set_crew(doc, crew, before_crew)
	if credentials is not None:
		doc.set(
			"custom_required_credentials",
			[
				{"credential_type": c if isinstance(c, str) else (c or {}).get("credential_type")}
				for c in credentials
				if (c if isinstance(c, str) else (c or {}).get("credential_type"))
			],
		)
	if tentative is not None:
		doc.custom_tentative = 1 if tentative else 0
	if equipment is not None:
		_set_equipment(doc, equipment)

	after_state = _state(doc)
	after_crew = _current_crew(doc)
	old_span, new_span = engine.task_span(before_state), engine.task_span(after_state)
	days = dependent_days(old_span, new_span, _shift_holidays()) if dependents else 0
	followers, skipped = _follower_docs(doc.name, days, auto=auto) if days else ([], [])
	follow_before, follow_after, moves = _shift_docs(followers, days)
	conflicts = {}
	if schedule_state(before_state, before_crew) != schedule_state(after_state, after_crew):
		if followers:
			# The task and the ones that follow it, checked together: only what the lot creates counts.
			conflicts = conflict_delta(
				engine.preview_batch([(before_state, before_crew), *follow_before]),
				engine.preview_batch([(after_state, after_crew), *follow_after]),
			)
		else:
			before = (
				engine.preview_conflicts(before_state, before_crew) if engine.task_span(before_state) else {}
			)
			conflicts = conflict_delta(before, engine.preview_conflicts(after_state, after_crew))
		dependency = _new_dependency_conflicts(doc, before_state, after_state)
		if followers:
			# Each follower against every task it waits on, where those go (P4).
			moved = {doc.name: after_state}
			moved.update((f.name, a[0]) for f, a in zip(followers, follow_after, strict=True))
			for line in _follower_dependency_lines(
				[(f, b[0], a[0]) for f, b, a in zip(followers, follow_before, follow_after, strict=True)],
				moved,
			):
				if line not in dependency:
					dependency.append(line)
		if dependency:
			conflicts[DEPENDENCY_KEY] = dependency
		reason = (reason or "").strip()
		if conflicts and not reason:
			answer = {"needs_reason": True, "conflicts": conflicts}
			if moves:
				answer["moves"] = moves
			return answer

	later = bool(old_span and new_span and new_span[0] > old_span[0])
	# The old "shift the tasks that follow?" offer, for a caller that did not ask them to follow.
	snapshot = _successor_snapshot(doc.name) if later and not dependents else None
	shifted = []
	if followers:
		warnings, shifted = _save_with_followers(doc, followers, moves, days, conflicts, reason)
	else:
		warnings = _save(doc)
	if pairs is not None:
		pairs.extend(
			{"name": follower.name, "before": was, "after": now}
			for follower, was, now in zip(followers, follow_before, follow_after, strict=True)
		)

	if conflicts and reason:
		doc.add_comment(
			"Comment",
			_("Scheduled over a conflict on the Project Planner: {0}. Reason: {1}").format(
				frappe.utils.escape_html(conflict_summary(conflicts)), frappe.utils.escape_html(reason)
			),
		)
	result = {
		"name": doc.name,
		"modified": str(doc.modified),
		"warnings": warnings,
		"conflicts": conflicts,
		"card": _card(doc),
	}
	if days and dependents:
		result.update(shifted=shifted, shift_skipped=skipped, shift_days=days)
	if snapshot is not None:
		# A move onto a weekend is still a move later: offer at least one working day.
		report = _successor_report(snapshot, max(working_days_between(old_span[0], new_span[0]), 1))
		if report:
			result["successors"] = report
	return result


def _card(doc):
	state = _state(doc)
	if doc.get("project"):
		state["project_title"] = frappe.db.get_value("Project", doc.project, "project_name")
	crew = _current_crew(doc)
	conflicts, booked = engine._preview(state, crew) if engine.task_span(state) else ({}, {})
	credentials = [row.get("credential_type") for row in (doc.get("custom_required_credentials") or [])]
	predecessors = _predecessor_rows(doc)
	held = (
		_held_credentials(_resource_people([m["resource"] for m in crew]), credentials)
		if credentials and crew
		else {}
	)
	return build_card(
		state,
		crew,
		booked,
		credentials,
		nowdate(),
		True,
		depends_on=[row.get("task") for row in (doc.get("depends_on") or []) if row.get("task")],
		predecessors=predecessors,
		held=held,
		equipment=_equipment_labelled({doc.name: state["equipment"]}).get(doc.name),
		equipment_conflicts=(conflicts or {}).get(engine.EQUIPMENT_KEY),
		actuals=planner_tracking.task_actuals([doc.name])[0].get(doc.name),
	)


@frappe.whitelist(methods=["POST"])
def save_task(
	task,
	modified,
	start=None,
	end=None,
	expected_time=None,
	crew_size=None,
	crew=None,
	credentials=None,
	reason=None,
	tentative=None,
	equipment=None,
	dependents=None,
	notify=None,
	draft=None,
):
	"""Change a task's dates, hours, crew size, crew, qualifications, pencil flag or equipment.
	Unset arguments stay as they are; ``crew``, ``credentials`` and ``equipment`` are JSON lists;
	``tentative`` is a Check (``1``/``0``/``true``/``false``). ``equipment`` (Phase 4) is
	``[{"equipment_type": "Vehicle"|"Asset", "vehicle"|"asset": name}]`` and replaces the task's
	equipment rows (``[]`` clears them); a vehicle or asset clash is filed under ``"Equipment"``.

	Returns ``{"needs_reason": True, "conflicts": {person: [..]}}`` without saving when the change
	creates a conflict and no ``reason`` came with it (starting before a predecessor ends is filed
	under ``"Dependencies"``); otherwise ``{"name", "modified", "warnings", "conflicts", "card"}``,
	plus ``successors: {"count", "names", "days", "auto_moved"}`` when the task moved later and
	has tasks that follow it (see :func:`shift_successors`).

	``draft=1`` (Phase 3B): nothing is written to the Task; the change merges into the caller's
	Draft row instead (:func:`_store_draft`), and conflicts come back as information.

	``notify`` (P3, the "Notify crew?" answer): ``1`` tells the people whose bookings the save moved,
	``0`` tells nobody, ``auto`` applies the 14-day default; see :func:`_apply_notified`. Unset, the
	save behaves exactly as before. Ignored with ``draft=1``: a draft tells nobody until it is
	published.

	``draft="auto"`` (P4): drafted when the task's project schedule is Draft, saved otherwise
	(:func:`_drafting`); the page sends it for every write unless "Hold all my changes" is on.

	``dependents=1`` (P4, D10 and D15): the tasks that follow move with this one, by the working
	days its end moved, later or earlier, in the same request: one conflict check for them all
	(``needs_reason`` then also carries ``moves``), one reason, one "Notify crew?" answer, and saved
	furthest first when later so ERPNext's own calendar-day push finds nothing to move. The answer
	then carries ``shifted`` (the moves, as :func:`shift_successors` reports them), ``shift_skipped``
	and ``shift_days``, and no ``successors`` offer. In a draft, they are drafted with it.
	"""
	tentative = given(tentative)
	follow = as_bool(dependents) if given(dependents) is not None else False
	draft = unset_auto(draft)  # v1.742.0: no flag drafts on a Draft schedule
	if _drafting(draft, task):
		return _store_draft_followed(
			_draft_context(task, modified),
			follow,
			draft,
			start=given(start),
			end=given(end),
			expected_time=given(expected_time),
			crew_size=given(crew_size),
			crew=parse_list(given(crew)),
			credentials=parse_list(given(credentials)),
			tentative=None if tentative is None else as_bool(tentative),
			equipment=parse_list(given(equipment)),
		)
	doc = _load(task, modified)
	return _apply_notified(
		doc,
		notify,
		dependents=follow,
		auto=draft_choice(draft) == DRAFT_AUTO,
		start=given(start),
		end=given(end),
		expected_time=given(expected_time),
		crew_size=given(crew_size),
		crew=parse_list(given(crew)),
		credentials=parse_list(given(credentials)),
		reason=reason,
		tentative=None if tentative is None else as_bool(tentative),
		equipment=parse_list(given(equipment)),
	)


@frappe.whitelist(methods=["POST"])
def add_crew(task, resource, modified, reason=None, notify=None, draft=None):
	"""A person dropped on a task card: add them to the crew (nothing happens if they are on it).

	A task crewed only by assignments gets crew rows for those people first, so adding one person
	does not silently drop the others from the planner. ``draft=1``: into the caller's draft.
	``notify`` and ``draft`` (``auto`` included): as :func:`save_task` takes them.
	"""
	draft = unset_auto(draft)  # v1.742.0
	drafting = _draft_context(task, modified) if _drafting(draft, task) else None
	doc = drafting["doc"] if drafting else _load(task, modified)
	crew = _current_crew(doc)
	if resource in [m["resource"] for m in crew]:
		return {
			"name": doc.name,
			"modified": str(doc.modified),
			"warnings": [],
			"conflicts": {},
			"card": _card(doc),
		}
	crew.append({"resource": resource, "hours": None, "is_lead": False})
	if drafting:
		return _store_draft(drafting, crew=crew)
	return _apply_notified(doc, notify, crew=crew, reason=reason)


@frappe.whitelist(methods=["POST"])
def swap_crew(
	task,
	from_resource,
	to_resource,
	modified,
	date=None,
	reason=None,
	dependents=None,
	notify=None,
	draft=None,
):
	"""A crew chip dropped on another person's row: hand that person's place on the task over,
	keeping its hours and lead flag. With ``date``, the task also moves there, keeping its length.
	``draft=1``: into the caller's draft. ``notify``, ``draft="auto"`` and ``dependents``: as
	:func:`save_task` takes them.
	"""
	follow = as_bool(dependents) if given(dependents) is not None else False
	draft = unset_auto(draft)  # v1.742.0
	drafting = _draft_context(task, modified) if _drafting(draft, task) else None
	doc = drafting["doc"] if drafting else _load(task, modified)
	crew = _current_crew(doc)
	place = next((i for i, m in enumerate(crew) if m["resource"] == from_resource), None)
	if place is None:
		frappe.throw(_("{0} is not on this task's crew. Refresh and try again.").format(from_resource))
	if from_resource != to_resource:
		if to_resource in [m["resource"] for m in crew]:
			crew.pop(place)
		else:
			crew[place] = dict(crew[place], resource=to_resource, label=None)
	if drafting:
		return _store_draft_followed(drafting, follow, draft, start=given(date), crew=crew)
	return _apply_notified(
		doc,
		notify,
		dependents=follow,
		auto=draft_choice(draft) == DRAFT_AUTO,
		start=given(date),
		crew=crew,
		reason=reason,
	)


# ---------------------------------------------------------------------- Phase 3A: dependencies


def successors(task, limit=SUCCESSOR_LIMIT, depth=SUCCESSOR_DEPTH):
	"""Every task that depends on ``task``, directly or through others, nearest first.

	Walks ERPNext's ``depends_on`` table one level per query, at most ``depth`` levels and
	``limit`` tasks, and never visits a task twice, so a dependency cycle (ERPNext refuses those
	on save, but a data import need not) ends rather than loops. Finished and rental tasks are
	included: the callers decide what to do with them.
	"""
	seen, order, frontier = {task}, [], [task]
	for _level in range(max(int(depth), 0)):
		if not frontier or len(order) >= limit:
			break
		found = []
		for row in frappe.get_all(
			"Task Depends On",
			filters={"parenttype": "Task", "task": ["in", frontier]},
			fields=["parent"],
			limit_page_length=0,
		):
			parent = row.get("parent")
			if parent and parent not in seen:
				seen.add(parent)
				order.append(parent)
				found.append(parent)
		frontier = found
	return order[:limit]


def _shift_doc(doc, days):
	"""Move every date on the task by ``days`` working days, keeping each one's time of day. Since
	P4 the company's holidays are no working days either (:func:`_shift_holidays`)."""
	holidays = _shift_holidays()
	for field in DATE_FIELDS:
		if doc.get(field):
			doc.set(field, shift_working(doc.get(field), days, holidays))


def _span_text(task):
	span = engine.task_span(task)
	return (str(span[0]), str(span[1])) if span else (None, None)


# ---------------------------------------------------------------------- P4: the tasks that follow
#
# Moving a task moves the tasks that wait on it (D10, D15): by the working days its end moved, later
# or earlier, in the same request as the task itself, so there is one conflict check, one reason,
# one "Notify crew?" answer and one Undo for the gesture. The page asks for it with ``dependents=1``
# on save_task, swap_crew and planner_actions.move_many, and leaves it off while Ctrl/Cmd is held.
#
# * **Only through tasks that move.** The walk (:func:`_walk_followers`) goes on from a follower
#   only when that follower moves: a finished, rental, undated, Fountain Move or unwritable task
#   stays, and so do the tasks that wait on the root only through it. A task the request moves
#   another way (another selected task) is never moved twice nor walked through, so its own
#   followers take its shift, not an earlier one's.
# * **Working days skip the company's holidays** (its default Holiday List, :func:`_shift_holidays`)
#   as well as weekends, so a shift across Thanksgiving lands where the crew can work.
# * **Every follower is checked**: the batch's new overbooking (one ``preview_batch`` for the lot)
#   and a follower now starting before any task it waits on ends, its other predecessors included
#   (:func:`_follower_dependency_lines`). Live, they ask for the one reason; drafted, they are warnings.
# * **The order of the saves matters.** ERPNext's own Task.on_update pushes an Open dependent the
#   saved task now overlaps to the day after its end, by the calendar. Saving the furthest follower
#   first (when moving later) leaves nothing for it to push, so every follower moves by working days
#   as D10 says; :func:`_save_planned` and :func:`_settle` undo the push where it still happens.


def _project_drafts(project):
	"""Whether a write to a task of ``project`` is drafted under ``draft="auto"``: its schedule is
	Draft (blank included, as :func:`schedule_status` reads it). A task with no project saves as
	before, and so does every task until the P3 columns exist."""
	if not project or not _has_schedule_columns():
		return False
	return (
		schedule_status(frappe.db.get_value("Project", project, "custom_schedule_status")) == SCHEDULE_DRAFT
	)


def _drafting(draft, task):
	"""Whether a write to ``task`` is drafted: ``draft=1`` always, ``0`` never, and ``auto`` when its
	project's schedule is Draft (a drafted new task, ``draft-new:…``, is always a draft)."""
	choice = draft_choice(draft)
	if choice != DRAFT_AUTO:
		return choice
	if is_draft_ref(task):
		return True
	return _project_drafts(frappe.db.get_value("Task", task, "project"))


def _held(draft, project, cache=None):
	"""Whether Split, Copy week or the Overdue tray's Reschedule drafts a write to ``project``'s task
	(v1.740.0): ``draft=1`` (Hold all my changes) always, and otherwise when the project's schedule is
	Draft, whatever ``draft`` says. Unlike :func:`_drafting`, ``draft=0`` does not write live into a
	Draft schedule: those endpoints took no draft flag before, so a client that sends none (the AI
	connector, an old page) must not reach a schedule nobody has published. ``cache`` holds the answer
	per project for a request that asks about many tasks."""
	if draft_choice(draft) is True:
		return True
	if cache is None:
		return _project_drafts(project)
	if project not in cache:
		cache[project] = _project_drafts(project)
	return cache[project]


def _shift_holidays():
	"""The company's holidays, as dates, that a shift by working days steps over: its default Holiday
	List (``crew_availability._default_holiday_list``), weekly-off rows left out as the engine leaves
	them. Read once per request; empty when there is none or it cannot be read, so a shift never
	fails over a calendar."""
	cached = getattr(frappe.local, "planner_shift_holidays", None)
	if cached is not None:
		return cached
	days = set()
	try:
		name = engine._default_holiday_list()
		if name:
			for row in frappe.get_all(
				"Holiday",
				filters={"parenttype": "Holiday List", "parent": name},
				fields=["holiday_date", "weekly_off"],
				limit_page_length=0,
			):
				day = engine._as_date(row.get("holiday_date"))
				if day and not cint(row.get("weekly_off")):
					days.add(day)
	except Exception:
		days = set()
	days = frozenset(days)
	try:
		frappe.local.planner_shift_holidays = days
	except Exception:
		pass
	return days


def _is_move_job(project, cache):
	"""Whether ``project`` is a Fountain Move (its tasks are moved on the Maintenance Planner,
	``fountain_move_jobs``), asked once per project per walk."""
	if not project:
		return False
	if project not in cache:
		cache[project] = project in fountain_move_jobs.move_projects([project])
	return cache[project]


def _follower_problem(doc, auto=False, drafting=False, move_job=False, writable=True):
	"""Why a task that follows cannot move with the one in hand, or None. ``move_job``: it is a
	Fountain Move's. ``auto``: a follower in a project whose schedule says otherwise (drafted when
	this write is live, or the reverse) is left where it is; moving it belongs to its own project's
	schedule. A task the caller cannot change (``writable`` False, asked once by the caller) is left
	where it is too, rather than failing the move."""
	if move_job:
		return _("It is a Fountain Move: move it on the Maintenance Planner.")
	if doc.get("status") in engine.FINISHED_STATUSES:
		return _("It is {0}.").format(doc.get("status"))
	if doc.get("custom_rental_booking"):
		return _("Its dates follow Rental Booking {0}.").format(doc.get("custom_rental_booking"))
	if not writable:
		return _("You cannot change it.")
	if not engine.task_span(_state(doc)):
		return _("It has no dates.")
	if auto and _project_drafts(doc.get("project")) != bool(drafting):
		if drafting:
			return _("Its project's schedule is published: move it on that project.")
		return _("Its project's schedule is Draft: move it on that project.")
	return None


def _skip(doc, problem):
	return {"task": doc.get("name"), "subject": doc.get("subject") or doc.get("name"), "reason": problem}


def _waiting_on(names):
	"""The tasks whose ``depends_on`` names any of ``names``, each once."""
	rows = frappe.get_all(
		"Task Depends On",
		filters={"parenttype": "Task", "task": ["in", list(names)]},
		fields=["parent"],
		limit_page_length=0,
	)
	return list(dict.fromkeys(row.get("parent") for row in rows if row.get("parent")))


def _walk_followers(root, accept, exclude=(), wanted=None):
	"""Visit the tasks that follow ``root``, nearest first, **only through tasks that move**.

	``accept(name)`` decides each: True, it moves and the tasks waiting on it are visited in turn;
	False, it stays, and so does every task that waits on ``root`` only through it. ``exclude`` are
	tasks the request moves another way: never moved again and never walked through. ``wanted``
	(``shift_successors``' ``tasks``): only those move, the others are walked through as before P4.
	A dependency cycle ends, since nothing is visited twice. Returns the tasks past
	:data:`SUCCESSOR_LIMIT` or :data:`SUCCESSOR_DEPTH`, which are named, never silently dropped."""
	seen = {root, *exclude}
	frontier, depth, count, cut = [root], 0, 0, []
	while frontier:
		waiting = [name for name in _waiting_on(frontier) if name not in seen]
		if depth >= SUCCESSOR_DEPTH:
			cut.extend(waiting)
			break
		depth += 1
		found = []
		for name in waiting:
			if name in seen:
				continue
			seen.add(name)
			if wanted is not None and name not in wanted:
				found.append(name)
				continue
			if count >= SUCCESSOR_LIMIT:
				cut.append(name)
				continue
			count += 1
			if accept(name):
				found.append(name)
		frontier = found
	return cut


def _cut_skips(cut):
	"""``shift_skipped`` entries for the tasks past the walk's limits."""
	if not cut:
		return []
	subjects = {
		row.get("name"): row.get("subject")
		for row in frappe.get_all(
			"Task", filters={"name": ["in", cut]}, fields=["name", "subject"], limit_page_length=0
		)
	}
	reason = _("Too many tasks follow it to move them all at once: move this one on its own.")
	return [{"task": name, "subject": subjects.get(name) or name, "reason": reason} for name in cut]


def _follower_docs(root, days, wanted=None, exclude=(), auto=False):
	"""``(docs, skipped)``: the tasks that follow ``root`` that a live shift of ``days`` moves, loaded
	(:func:`_walk_followers`). ``wanted`` limits them to those names; ``exclude`` leaves out tasks the
	request moves another way. The ones that stay are ``skipped``, each with why."""
	if not days:
		return [], []
	docs, skipped, jobs = [], [], {}

	def accept(name):
		doc = frappe.get_doc("Task", name)
		problem = _follower_problem(
			doc,
			auto=auto,
			move_job=_is_move_job(doc.get("project"), jobs),
			writable=frappe.has_permission("Task", "write", doc=name),
		)
		if problem:
			skipped.append(_skip(doc, problem))
			return False
		docs.append(doc)
		return True

	cut = _walk_followers(root, accept, exclude, None if wanted is None else set(wanted))
	return docs, skipped + _cut_skips(cut)


def _shift_docs(docs, days):
	"""Move ``docs`` by ``days`` working days in memory: ``(before, after, moves)``, the first two as
	``[(state, crew)]`` for ``engine.preview_batch`` and ``moves`` as ``[{task, subject, from, to,
	from_end, to_end}]``. Each keeps its crew."""
	before, after, moves = [], [], []
	for doc in docs:
		state, crew = _state(doc), _current_crew(doc)
		_shift_doc(doc, days)
		new_state = _state(doc)
		old, new = _span_text(state), _span_text(new_state)
		before.append((state, crew))
		after.append((new_state, crew))
		moves.append(
			{
				"task": doc.name,
				"subject": doc.get("subject") or doc.name,
				"from": old[0],
				"to": new[0],
				"from_end": old[1],
				"to_end": new[1],
			}
		)
	return before, after, moves


def _follower_dependency_lines(entries, moved):
	"""The "Starts before …" lines a move creates for the tasks in ``entries`` (``[(doc, state
	before, state after)]``), each against **every** task it waits on: where those go when the
	request moves them too (``moved``, ``{name: state after}``), where they are otherwise. So a
	follower moved earlier past another predecessor that stays is caught, and one moved with its
	predecessor is not. A predecessor that already overlapped it before the move is not news (it is
	matched by task, since the line names the day it ends). A tentative task never has any, as for
	:func:`_new_dependency_conflicts`."""
	names = {
		row.get("task") for doc, _b, _a in entries for row in (doc.get("depends_on") or []) if row.get("task")
	}
	rows = _task_rows(names) if names else {}
	lines = []
	for doc, before_state, after_state in entries:
		if engine.is_tentative(after_state):
			continue
		waits = list(
			dict.fromkeys(row.get("task") for row in (doc.get("depends_on") or []) if row.get("task"))
		)
		stored = [rows[name] for name in waits if name in rows]
		now = [moved.get(name) or rows[name] for name in waits if name in moved or name in rows]
		known = (
			set()
			if engine.is_tentative(before_state)
			else {entry["task"] for entry in blocked_by(before_state, stored)}
		)
		for entry in blocked_by(after_state, now):
			line = _("Starts before {0} ({1}) ends on {2}").format(
				entry["task"], entry["subject"], entry["end"]
			)
			if entry["task"] not in known and line not in lines:
				lines.append(line)
	return lines


def _downstream_first(names):
	"""``names`` (tasks one request moves) with each task before any task it follows: so when two of
	them reach the same follower, the nearer one, downstream, claims it and its shift is the one that
	carries it."""
	names = list(dict.fromkeys(names))
	if len(names) < 2:
		return names
	pool = set(names)
	upstream = dict.fromkeys(names, 0)
	for name in names:
		for other in set(successors(name)) & pool:
			upstream[other] += 1
	return sorted(names, key=lambda name: -upstream[name])


def _planned(doc):
	"""The dates and pencil flag ``doc`` is about to be saved with, kept to put back
	(:func:`_save_planned`)."""
	return {field: doc.get(field) for field in (*DATE_FIELDS, "custom_tentative")}


def _pushed_since(doc):
	"""Whether the Task was saved by someone else since ``doc`` was loaded or last saved here: in a
	planner move, that is ERPNext's own ``reschedule_dependent_tasks`` from another task's save."""
	stored = frappe.db.get_value("Task", doc.name, "modified")
	return stored is not None and not same_moment(stored, doc.modified)


def _save_planned(doc, planned):
	"""Save ``doc`` with its ``planned`` dates.

	ERPNext's ``Task.on_update`` pushes an Open dependent that the saved task now overlaps to the day
	after its end, by the calendar, and saves it. The save order of a move (:func:`_save_shifted`)
	leaves it nothing to push, **except** a dependent that already overlapped the task before it
	(a "Starts before" line): shifted by the same days, it still overlaps. Then the copy in hand is
	stale, and saving it would raise "changed since you opened it" and fail the whole move. So it is
	reloaded and given its planned dates again: the push is undone, the move goes through."""
	if _pushed_since(doc):
		doc.reload()
		doc.update(planned)
	return _save(doc)


def _settle(docs, planned, moved):
	"""After every save of a move: put back on its planned dates any task ERPNext's own reschedule
	pushed after it was saved here (see :func:`_save_planned`), nearest first, so that a re-save that
	pushes the next one is put right in turn and nothing moves twice. ``moved`` (the reports) get the
	new ``modified``. Returns the saves' warnings."""
	reports = {move["task"]: move for move in moved}
	warnings = []
	for doc in sorted(docs, key=lambda d: (reports.get(d.name) or {}).get("to") or ""):
		if not _pushed_since(doc):
			continue
		doc.reload()
		doc.update(planned[doc.name])
		warnings.extend(_save(doc))
		if doc.name in reports:
			reports[doc.name]["modified"] = str(doc.modified)
	return warnings


def _save_shifted(docs, moves, days, conflicts, reason, settle=True):
	"""Save shifted tasks furthest first when later (nearest first when earlier): each save then
	finds the tasks after it already out of its way, so ERPNext's reschedule_dependent_tasks moves
	nothing (and where it still does, :func:`_save_planned` and :func:`_settle` undo it). ``(warnings,
	moved)``, ``moved`` being ``moves`` with each task's new ``modified``."""
	by_name = {move["task"]: move for move in moves}
	planned = {doc.name: _planned(doc) for doc in docs}
	order = sorted(docs, key=lambda d: by_name[d.name]["from"] or "", reverse=days > 0)
	warnings, moved = [], []
	for doc in order:
		warnings.extend(_save_planned(doc, planned[doc.name]))
		if conflicts:
			doc.add_comment(
				"Comment",
				_(
					"Shifted with the tasks before it on the Project Planner, over a conflict: {0}. Reason: {1}"
				).format(
					frappe.utils.escape_html(conflict_summary(conflicts)),
					frappe.utils.escape_html(reason),
				),
			)
		moved.append(dict(by_name[doc.name], modified=str(doc.modified)))
	if settle:
		warnings.extend(_settle(docs, planned, moved))
	return warnings, moved


def _save_with_followers(doc, followers, moves, days, conflicts, reason):
	"""Save a task and the ones that follow it (:func:`_apply`): the followers first when it moved
	later, after it when it moved earlier, then any follower its save pushed put back
	(:func:`_settle`). ``(warnings, shifted)``."""
	planned = {follower.name: _planned(follower) for follower in followers}
	if days > 0:
		warnings, shifted = _save_shifted(followers, moves, days, conflicts, reason, settle=False)
		warnings += _save(doc)
	else:
		warnings = _save(doc)
		more, shifted = _save_shifted(followers, moves, days, conflicts, reason, settle=False)
		warnings += more
	return warnings + _settle(followers, planned, shifted), shifted


def _draft_followers(root, days, auto=False, exclude=(), clear_of=None):
	"""Draft the tasks that follow ``root`` ``days`` working days on, each from its own drafted days
	(:func:`_draft_context`), as a draft of ``root`` moves them, through :func:`_walk_followers`.
	``(shifted, skipped, entries)``: ``shifted`` and ``skipped`` as :func:`_follower_docs` and
	:func:`shift_successors` report them, ``entries`` for :func:`_draft_checks`. ``auto``: a follower
	whose project is published is left alone (a draft never moves a published schedule).

	``clear_of`` (v1.740.0, the Overdue tray's drafted Reschedule; the operations manager, 2026-10-23): ``root``'s new
	last day, and ``days`` is ignored. A follower moves only when it starts (as drafted, else as
	stored) on or before the new last day of a task it waits on that this walk moved, and then to the
	next working day after the latest of them, keeping its length in working days. One already clear
	stays, unreported, and so does everything that follows only through it. An overdue task is weeks
	late, so carrying its followers by how far it moved, as a drag does (D10), would push work that
	was never in its way. The walk is :func:`_walk_clearing`, not :func:`_walk_followers`: a follower
	that stays is checked again when another task it waits on moves, and one that moved is pushed on
	when a later one requires it, so the answer does not depend on the order the walk meets them in.
	Each follower comes back once, from where it was to where it ends up."""
	skipped, jobs = [], {}
	if not days and clear_of is None:
		return [], skipped, []
	ends = {root: engine._as_date(clear_of)} if clear_of is not None else {}
	# Read once: each follower's own row is all its context looks at, and no other follower's draft
	# touches it. A follower the clear walk moves twice is read again the second time (moved).
	drafts = _draft_rows()
	moved, named = {}, set()
	# v1.742.0: tasks in a dependency loop are left where they are (named), before anything moves.
	loops = _follower_loops(root, exclude) if clear_of is not None else {}

	def skip(doc, problem):
		if doc.get("name") not in named:
			named.add(doc.get("name"))
			skipped.append(_skip(doc, problem))

	def accept(name):
		row = frappe.db.get_value(
			"Task", name, ["name", "modified", "project", "subject", "status"], as_dict=True
		)
		if not row:
			return False
		if name in loops:
			# Named only when it is in the way: one already clear would not have moved anyway.
			stored = frappe.get_doc("Task", name)
			if _clearing_step(stored, _span_text(_state(stored)), ends, _shift_holidays()):
				skip(row, _loop_text(loops[name]))
			return False
		# _load refuses a Fountain Move task and a task the caller cannot change, so both are named
		# here, before a draft context is built for them.
		move_job = _is_move_job(row.get("project"), jobs)
		writable = frappe.has_permission("Task", "write", doc=name)
		if move_job or not writable:
			# v1.742.0: one already clear of what it waits on would not have moved: nothing to name.
			if clear_of is not None:
				stored = frappe.get_doc("Task", name)
				if not _clearing_step(stored, _span_text(_state(stored)), ends, _shift_holidays()):
					return False
			skip(row, _follower_problem(row, move_job=move_job, writable=writable))
			return False
		context = _draft_context(name, row.get("modified"), _draft_rows() if name in moved else drafts)
		doc = context["doc"]
		before_state = _state(doc)
		old = _span_text(before_state)
		holidays = _shift_holidays()
		step = days
		# An undated follower goes on to _follower_problem, which names it ("It has no dates").
		if clear_of is not None and engine.task_span(before_state):
			step = _clearing_step(doc, old, ends, holidays)
			if not step:
				return False  # already clear of what it waits on: it stays, and so does what follows it
		problem = _follower_problem(doc, auto=auto, drafting=True)
		if problem:
			skip(doc, problem)
			return False
		result = _store_draft(
			context,
			start=str(shift_working(old[0], step, holidays)),
			end=str(shift_working(old[1], step, holidays)),
			check=False,
		)
		after = (_state(doc), _current_crew(doc))
		new = _span_text(after[0])
		if clear_of is not None:
			ends[doc.name] = engine._as_date(new[1])
		# Moved again (the clear walk): it keeps where it was first, and its place in the answer.
		first = moved.get(doc.name)
		moved[doc.name] = {
			"entry": {
				"doc": doc,
				"stored": context["stored"],
				"before": first["entry"]["before"] if first else before_state,
				"after": after,
			},
			"move": {
				"task": doc.name,
				"subject": doc.get("subject") or doc.name,
				"from": first["move"]["from"] if first else old[0],
				"to": new[0],
				"from_end": first["move"]["from_end"] if first else old[1],
				"to_end": new[1],
				"modified": result.get("modified"),
			},
		}
		return True

	walk = _walk_followers if clear_of is None else _walk_clearing
	cut = walk(root, accept, exclude)
	shifted = [item["move"] for item in moved.values()]
	entries = [item["entry"] for item in moved.values()]
	return shifted, skipped + _cut_skips(cut), entries


def _follower_loops(root, exclude=()):
	"""``{task: [the tasks of its loop]}`` for the tasks following ``root`` that wait on each other in
	a loop (v1.742.0, the clear walk). ERPNext refuses a dependency loop on save
	(``Task.check_recursion``), but imported data can carry one, and the clear walk would push its
	tasks past each other until its limits stopped it: B to January, C the day after, and so on. So
	the loops are found first, from the same ``Task Depends On`` rows, and their tasks are left where
	they are and named; everything else carries on. A task waiting on itself is a loop of one.
	``root`` and ``exclude`` (moved by the request itself) are never in one."""
	out = {root, *(exclude or ())}
	waits = {}  # task -> the tasks waiting on it
	frontier, reached = [root], {root}
	while frontier and len(reached) <= SUCCESSOR_LIMIT:
		found = []
		for row in frappe.get_all(
			"Task Depends On",
			filters={"parenttype": "Task", "task": ["in", frontier]},
			fields=["parent", "task"],
			limit_page_length=0,
		):
			parent, task = row.get("parent"), row.get("task")
			if not parent or parent in out:
				continue
			waits.setdefault(task, set()).add(parent)
			if parent not in reached:
				reached.add(parent)
				found.append(parent)
		frontier = found

	def onward(start):
		seen, stack = set(), list(waits.get(start, ()))
		while stack:
			name = stack.pop()
			if name not in seen:
				seen.add(name)
				stack.extend(waits.get(name, ()))
		return seen

	ahead = {name: onward(name) for name in reached - out}
	loops = {}
	for name, after in ahead.items():
		if name in after:
			loops[name] = sorted(other for other in after if name in ahead.get(other, ()))
	return loops


def _loop_text(names):
	"""What a follower in a dependency loop says (:func:`_follower_loops`)."""
	if len(names) == 1:
		return _("{0} waits on itself, so its dates were left as they are.").format(names[0])
	listed = _("{0} and {1}").format(", ".join(names[:-1]), names[-1])
	return _("{0} wait on each other, so their dates were left as they are.").format(listed)


def _walk_clearing(root, accept, exclude=()):
	""":func:`_draft_followers`' walk for ``clear_of`` (v1.740.0): every task waiting on ``root``, and on
	each task ``accept`` moves, is offered to ``accept``, and offered again whenever another task it
	waits on moves. So a follower that waits on two moved tasks ends up clear of both, whichever the
	walk reaches first, and one that stayed is still checked against a task that moves after it.
	It ends: a task is offered again only when something it waits on moved, and every move is later.
	At most :data:`SUCCESSOR_LIMIT` tasks are offered, as the other walk reaches at most that many,
	and a dependency cycle (which ERPNext refuses on save, but an import need not) stops at
	:data:`SUCCESSOR_DEPTH` offers per task; the rest are returned, to be named. Tasks are queued by
	name, so the order of the answer does not follow the database's row order either.
	``exclude``: tasks the request moves itself, never offered."""
	out = {root, *(exclude or ())}
	queue = [name for name in sorted(_waiting_on([root])) if name not in out]
	waiting, offered, cut = set(queue), {}, []
	while queue:
		name = queue.pop(0)
		waiting.discard(name)
		new = name not in offered
		if (new and len(offered) >= SUCCESSOR_LIMIT) or offered.get(name, 0) >= SUCCESSOR_DEPTH:
			cut.append(name)
			continue
		offered[name] = offered.get(name, 0) + 1
		if accept(name):
			for later in sorted(_waiting_on([name])):
				if later not in out and later not in waiting:
					waiting.add(later)
					queue.append(later)
	return list(dict.fromkeys(cut))


def _clearing_step(doc, old, ends, holidays):
	""":func:`_draft_followers`' ``clear_of`` rule for one follower: the working days it moves so it
	starts the working day after the latest new end of the tasks it waits on that the walk moved
	(``ends``, their latest new ends), or 0 when it already starts after them. A task it waits on that
	moves later in the walk offers it again (:func:`_walk_clearing`), so it ends up clear of all of
	them."""
	start = engine._as_date(old[0])
	waits = [ends[row.get("task")] for row in (doc.get("depends_on") or []) if row.get("task") in ends]
	bound = max((day for day in waits if day), default=None)
	if not start or not bound or start > bound:
		return 0
	return working_days_between(start, add_working_days(bound, 1, holidays), holidays)


def erpnext_date_problems(doc, new=False, drafts=None):
	"""What ERPNext's own Task date checks will refuse when this draft is published, as sentences
	(v1.743.0, the operations manager: "run ERPNext's own Task validators on a copy (whatever version prod runs) and turn
	InvalidDates into warnings"). A draft is never saved, so without this a drafted move, copy or
	follower that breaks one only fails at Publish, which then leaves the project's schedule Draft.

	**The installed controller judges, not a copy of its rules.** v1.742.0 copied ERPNext 16.50.0's
	rules by hand; the next ``bench update --pull`` moved prod to 16.52.1, whose checks differ (the
	parent's end and the project's window judged only when a named field changed, the window on the
	expected dates only, a warning instead of a refusal for a reschedule), and the copy over-warned the
	same day. So the task is rebuilt **in memory** (:func:`_date_check_copy`: the stored task with the
	drafted dates, or for ``new`` a task-to-be) and the controller's own ``validate_dates`` runs on it:

	* the copy's ``_doc_before_save`` is the task as stored, so ``has_value_changed`` (which reads
	  ``get_doc_before_save``) sees exactly what the real save at Publish will; a new task has none and
	  is ``__islocal``, as ``insert`` makes it;
	* ERPNext reads the project's window and the parent's end through ``frappe.db.get_value``, and
	  :func:`_as_published` answers those two reads as Publish will meet them: the window widened by the
	  Task ``before_validate`` hooks (``project_window.widened_window``) and the parent's end widened by
	  the same hooks to take in the copy's own end (v1.787.0, ``parent_dates``), so it never warns about
	  what those hooks fix;
	* the copy is never saved, and what the check says through ``msgprint`` (a reschedule's warning
	  included) is taken off the response and kept as a warning too.

	``InvalidDates`` (and the plain ``ValidationError`` an older ``validate_from_to_dates`` raises)
	becomes the sentence; anything else is logged and gives no warning, so the check never blocks a
	draft. A controller without ``validate_dates`` checks nothing.

	``drafts`` (v1.743.0 round 2): a dict a batch shares between its checks. Since v1.787.0 nothing
	reads it (the parent's end is answered as the Task hook will widen it, whatever the parent's own
	draft says); the parameter stays for the callers that pass it."""
	try:
		copy = _date_check_copy(doc, new)
		check = getattr(copy, "validate_dates", None) if copy is not None else None
	except Exception:
		_log_check_failure("Project Planner: draft date check could not start")
		return []
	if not callable(check):
		return []
	refused = tuple(
		kind
		for kind in (
			getattr(getattr(frappe, "exceptions", None), "InvalidDates", None),
			getattr(frappe, "ValidationError", None),
		)
		if isinstance(kind, type) and issubclass(kind, BaseException)
	)
	problems = []
	log = _message_log()
	mark = len(log) if log is not None else 0
	try:
		with _as_published(copy, drafts if drafts is not None else {}):
			check()
	except Exception as exc:
		# DoesNotExistError is a ValidationError too, but not a date refusal (a parent deleted since).
		missing = getattr(frappe, "DoesNotExistError", None)
		if (
			refused
			and isinstance(exc, refused)
			and not (isinstance(missing, type) and isinstance(exc, missing))
		):
			problems.append(_problem_text(exc))
		else:
			_log_check_failure("Project Planner: draft date check failed")
	finally:
		said = [_problem_text(text) for text in _take_messages(log, mark)]
	return problems + [text for text in said if text and text not in problems]


def _log_check_failure(title):
	"""One Error Log row per request for a draft check that failed for a reason that is not a date
	(this site alerts on Error Logs, and a batch of a hundred drafts would file a hundred). Later
	failures in the same request are only counted, on ``frappe.local.planner_date_check_failures``."""
	count = getattr(frappe.local, "planner_date_check_failures", 0) or 0
	try:
		frappe.local.planner_date_check_failures = count + 1
	except Exception:
		pass
	if count:
		return
	frappe.log_error(
		title=title,
		message=frappe.get_traceback()
		+ "\nLater failures of this check in the same request are counted, not logged again.",
	)


def _problem_text(value):
	"""A refusal or a message as one plain sentence, without its links or a final full stop."""
	text = frappe.utils.strip_html_tags(str(value or "")).strip()
	return " ".join(text.split()).rstrip(".")


def _date_check_copy(doc, new=False):
	"""The unsaved Task :func:`erpnext_date_problems` judges: for a task that exists, the stored task
	with ``doc``'s drafted dates (and phase) on it, its ``_doc_before_save`` the stored task; for
	``new`` (or a ``draft-new:`` name), a task-to-be with ``doc``'s values, marked ``__islocal`` with
	nothing before it. Built fresh, so nothing the check does can touch the draft's own document: the
	stored task is loaded once and the copy made from it (``as_dict`` into a new Document, which keeps
	its name and is not ``__islocal``; the meta is frappe's cached one). None when the installed
	controller has no ``validate_dates``, before anything is copied."""
	values = {field: doc.get(field) for field in (*_CHECKED_DATES, "parent_task", "project")}
	name = doc.get("name")
	if new or not name or is_draft_ref(name):
		copy = frappe.get_doc(dict(values, doctype="Task", subject=doc.get("subject"), name=name))
		copy.update({"__islocal": 1})
		copy._doc_before_save = None
		return copy
	stored = frappe.get_doc("Task", name)
	if not callable(getattr(stored, "validate_dates", None)):
		return None
	copy = frappe.get_doc(stored.as_dict())
	copy.update(values)
	copy._doc_before_save = stored
	return copy


#: The Task dates a draft can carry that ERPNext's date checks read.
_CHECKED_DATES = ("exp_start_date", "exp_end_date", "act_start_date", "act_end_date")


@contextlib.contextmanager
def _as_published(copy, drafts):
	"""For the length of one check, answer the two reads ERPNext's date checks make as Publish will
	meet them: the copy's project window as the Task ``before_validate`` hook will have widened it, and
	its parent task's end as it will be when the copy is saved (:func:`_parent_end_widened`: never
	earlier than the copy's own end, since v1.787.0's Task hook widens it first). Every other read
	goes through.

	Done by shadowing ``get_value`` on the request's own database object, ``frappe.local.db`` (not
	``frappe.db``, which is a ``LocalProxy`` in front of it), and putting it back in ``finally``: the
	controller reads both values through that one call, nothing else in the request runs in between,
	and no other request shares the object. Each answer is read only when ERPNext asks for it, through
	the real call. Patching the controller instead would mean copying its code again, which is what
	this replaced."""
	db = getattr(frappe.local, "db", None) or frappe.db
	own = "get_value" in getattr(db, "__dict__", {})
	real = db.get_value
	project, parent = copy.get("project"), copy.get("parent_task")
	answers = {}

	def window():
		if "window" not in answers:
			answers["window"] = project_window.widened_window(copy, real)
		return answers["window"]

	def get_value(doctype, filters=None, fieldname="name", *args, **kwargs):
		fields = tuple(fieldname) if isinstance(fieldname, list | tuple) else (fieldname,)
		if doctype == "Project" and project and filters == project and fields == _WINDOW_FIELDS:
			if kwargs.get("as_dict"):
				return frappe._dict(zip(_WINDOW_FIELDS, window(), strict=True))
			return window()
		if doctype == "Task" and parent and filters == parent and fields == ("exp_end_date",):
			stored = real(doctype, filters, fieldname, *args, **kwargs)
			return _parent_end_widened(copy, stored)
		return real(doctype, filters, fieldname, *args, **kwargs)

	db.get_value = get_value
	try:
		yield
	finally:
		if own:
			db.get_value = real
		else:
			del db.get_value


_WINDOW_FIELDS = project_window.WINDOW_FIELDS


def _parent_end_widened(copy, stored_end):
	"""The end ``copy``'s parent will have when ``copy`` is saved at Publish: its stored end, or the
	copy's own end where that is later. Since v1.787.0 a parent's dates follow its subtasks
	(``task_enhancements/parent_dates.py``): the Task ``before_validate`` hook widens the parent and
	every ancestor to take in the dates the save carries, before ERPNext's
	``validate_parent_expected_end_date`` reads the parent, so that check cannot refuse a Publish. The
	draft check is shown the same, so it never warns about what the hook fixes. (v1.743.0 modelled the
	parent's own Draft row and Publish's save order here; a widened parent makes both moot.)"""
	end = engine._as_date(copy.get("exp_end_date"))
	stored = engine._as_date(stored_end)
	if not end or (stored and stored >= end):
		return stored_end
	return copy.get("exp_end_date")


def erpnext_date_lines(doc, new=False, drafts=None):
	""":func:`erpnext_date_problems` as the lines a draft's conflicts carry under :data:`ERPNEXT_KEY`."""
	label = doc.get("subject") or doc.get("name")
	return [
		_("Publish will be refused for {0}: {1}.").format(label, problem)
		for problem in erpnext_date_problems(doc, new=new, drafts=drafts)
	]


def _draft_checks(roots, followers):
	"""What a drafted move creates, as information: one batch check of the tasks drafted together
	(``roots`` and ``followers``, each ``{"doc", "stored": (state, crew), "before": state, "after":
	(state, crew)}``) against them as stored, and the followers' "Starts before …" lines
	(:func:`_follower_dependency_lines`). ``{label: [lines]}``."""
	everyone = [*roots, *followers]
	if not followers:
		return {}
	stored = [entry["stored"] for entry in everyone if engine.task_span(entry["stored"][0])]
	conflicts = conflict_delta(
		engine.preview_batch(stored) if stored else {},
		engine.preview_batch([entry["after"] for entry in everyone]),
	)
	moved = {entry["doc"].name: entry["after"][0] for entry in everyone}
	moved.update(_drafted_predecessors(followers, moved))
	lines = _follower_dependency_lines(
		[(entry["doc"], entry["before"], entry["after"][0]) for entry in followers], moved
	)
	if lines:
		conflicts[DEPENDENCY_KEY] = lines
	# v1.742.0: what ERPNext will refuse at Publish about a drafted follower's dates (the task each
	# follows says so through its own _store_draft).
	shared = {}  # the Draft rows, read at most once for the whole batch
	refused = [line for entry in followers for line in erpnext_date_lines(entry["doc"], drafts=shared)]
	if refused:
		conflicts[ERPNEXT_KEY] = refused
	return conflicts


def _drafted_predecessors(followers, moved):
	"""``{name: drafted state}`` for the tasks the drafted ``followers`` wait on that this request does
	not move but a draft on the planner does (the caller's, or another scheduler's on a Draft
	schedule): a draft is checked against the drafted schedule, not only the stored one."""
	waits = {
		row.get("task")
		for entry in followers
		for row in (entry["doc"].get("depends_on") or [])
		if row.get("task") and row.get("task") not in moved
	}
	if not waits:
		return {}
	out = {}
	rows, _duplicates = _draft_rows()
	for row in rows:
		if row.get("task") in waits and not is_new_row(row):
			doc, problem = _drafted_doc(row)
			if not problem:
				out[row.get("task")] = _state(doc)
	return out


def _merge_info(result, conflicts):
	"""Add a drafted move's ``conflicts`` to ``result``'s, and say each new line as a warning: a draft
	never asks for a reason, but overbooking always warns."""
	if not conflicts:
		return result
	merged = result.setdefault("conflicts", {})
	for label, lines in conflicts.items():
		known = merged.setdefault(label, [])
		new = [line for line in lines if line not in known]
		known.extend(new)
		if new:
			result.setdefault("warnings", []).append(
				_("Not published yet. {0}: {1}").format(label, ", ".join(new))
			)
	return result


def _store_draft_followed(context, dependents, draft, **edit):
	""":func:`_store_draft`, then with ``dependents`` the tasks that follow drafted along by the
	working days the task's end moved (``shifted``, ``shift_skipped``, ``shift_days``), and what the
	lot creates together added to the warnings (:func:`_draft_checks`)."""
	doc = context["doc"]
	before_state = _state(doc)
	result = _store_draft(context, **edit)
	if not dependents or context.get("new"):
		return result
	after = (_state(doc), _current_crew(doc))
	days = dependent_days(engine.task_span(before_state), engine.task_span(after[0]), _shift_holidays())
	if days:
		shifted, skipped, entries = _draft_followers(doc.name, days, auto=draft_choice(draft) == DRAFT_AUTO)
		root = {"doc": doc, "stored": context["stored"], "before": before_state, "after": after}
		_merge_info(result, _draft_checks([root], entries))
		result.update(shifted=shifted, shift_skipped=skipped, shift_days=days)
	return result


@frappe.whitelist(methods=["POST"])
def shift_successors(task, days, modified, reason=None, tasks=None, notify=None):
	"""Move every task that follows ``task`` by ``days`` working days (Monday to Friday, the company's
	holidays skipped since P4).

	Each successor keeps its length in working days and its times of day. ``modified`` is
	``task``'s, as for :func:`save_task`. ``tasks`` (optional JSON list) limits the shift to those
	successors: pass ``save_task``'s ``successors.names`` so the ones ERPNext already pushed are
	not moved twice. Finished and rental successors are skipped (``skipped``).

	All-or-nothing: every move is checked together first. When any creates a conflict and no
	``reason`` came, nothing is saved and the answer is ``{"needs_reason": True, "conflicts",
	"moves": [{task, subject, from, to, from_end, to_end}]}``; otherwise every successor is saved
	through ``doc.save()`` (permission-checked) and the answer is ``{"moved": [...], "skipped",
	"warnings", "conflicts"}``. A failed save fails the whole request, which Frappe rolls back.

	``notify`` (P3): as :func:`save_task` takes it, for every successor moved, one notice per person
	(``"notified"`` in the answer). ``auto`` notifies when any of the moves touches the next 14 days.

	P4: the planner page no longer calls this; ``dependents=1`` on the write itself moves the tasks
	that follow in the same request. It stays for other callers, and shares that path's helpers.
	"""
	root = _load(task, modified)
	days = cint(given(days) or 0)
	if not days:
		frappe.throw(_("Say how many working days to shift by."))
	docs, skipped = _follower_docs(root.name, days, wanted=parse_list(given(tasks)))
	if not docs:
		return _with_notice({"moved": [], "skipped": skipped, "warnings": [], "conflicts": {}}, notify, [])

	before, after, moves = _shift_docs(docs, days)
	conflicts = conflict_delta(engine.preview_batch(before), engine.preview_batch(after))
	lines = _follower_dependency_lines(
		[(doc, was[0], now[0]) for doc, was, now in zip(docs, before, after, strict=True)],
		{doc.name: now[0] for doc, now in zip(docs, after, strict=True)},
	)
	if lines:
		conflicts[DEPENDENCY_KEY] = lines
	reason = (reason or "").strip()
	if conflicts and not reason:
		return {"needs_reason": True, "conflicts": conflicts, "moves": moves}

	pairs = [
		{"name": doc.name, "before": was, "after": now}
		for doc, was, now in zip(docs, before, after, strict=True)
	]
	with _quiet_alerts(notify):
		warnings, moved = _save_shifted(docs, moves, days, conflicts, reason)
	result = {"moved": moved, "skipped": skipped, "warnings": warnings, "conflicts": conflicts}
	return _with_notice(result, notify, pairs)


# ---------------------------------------------------------------------- Phase 3A: heatmap


@frappe.whitelist()
def get_heatmap(start, weeks=HEATMAP_DEFAULT_WEEKS):
	"""Capacity per person per week, for ``weeks`` weeks (1 to 12) from the week holding ``start``.

	``{"start", "end", "week_start", "today", "weeks": [{"start", "end", "label"}], "resources":
	[...], "cells": {resource: {week start: {capacity, booked, soft_booked, free, over_days,
	off_days, load, level}}}}``. Weeks begin on the site's first weekday (System Settings
	``first_day_of_the_week``, Sunday when blank, as on production), keyed by that first day;
	``week_start`` is the first bucket's first day and ``label`` the ISO week of the bucket's
	Monday. From the same engine as the planner, over the whole span in one pass, **with Google
	switched off**: drive times come from the cache or the straight-line estimate and the shop from
	its cached point, so an eight-week view never fans out into billable requests. ``booked`` is
	firm work; pencilled work is ``soft_booked``.
	"""
	_require_planner()
	count = min(max(cint(given(weeks) or HEATMAP_DEFAULT_WEEKS), 1), HEATMAP_MAX_WEEKS)
	first_day = _site_first_weekday()
	first = week_start(getdate(start), first_day)
	last = first + datetime.timedelta(days=7 * count - 1)
	data = engine._compute(first, last, google=False)
	planner_open.mark_people(data["resources"])  # v1.753.0: what a tap on a name opens
	week_list = []
	for index in range(count):
		begins = first + datetime.timedelta(days=7 * index)
		iso = (begins + datetime.timedelta(days=(0 - first_day) % 7)).isocalendar()
		week_list.append(
			{
				"start": str(begins),
				"end": str(begins + datetime.timedelta(days=6)),
				"label": f"{iso[0]}-W{iso[1]:02d}",
			}
		)
	cells = {}
	for resource in data["resources"]:
		per_day = data["days"].get(resource["name"]) or {}
		cells[resource["name"]] = {
			week["start"]: heatmap_cell(
				per_day[str(day)]
				for day in engine.daterange(week["start"], week["end"])
				if str(day) in per_day
			)
			for week in week_list
		}
	return {
		"start": str(first),
		"end": str(last),
		"week_start": str(first),
		"today": str(getdate(nowdate())),
		"weeks": week_list,
		"resources": data["resources"],
		"cells": cells,
	}


# ---------------------------------------------------------------------- Phase 3A: overdue


def _crew_labels(task_names):
	"""``{task: [label, ...]}``: crew rows' names, else open assignees who are Planner Resources."""
	crew_rows, todo_users = engine.read_crews(task_names)
	people = frappe.get_all(
		"Planner Resource",
		filters={"is_active": 1},
		fields=["name", "resource_name", "user"],
		limit_page_length=0,
	)
	user_to_resource = {p.get("user"): p.get("name") for p in people if p.get("user")}
	labels = {p.get("name"): p.get("resource_name") or p.get("name") for p in people}
	return {
		name: [
			m.get("label") or labels.get(m["resource"]) or m["resource"]
			for m in engine.resolve_crew(crew_rows.get(name), todo_users.get(name), user_to_resource)
		]
		for name in task_names
	}


def group_overdue(rows, crew_labels):
	"""Overdue task rows grouped by project, in the order given: ``[{project, title, count, tasks}]``."""
	groups = {}
	for row in rows:
		start, end = _span_text(row)
		group = groups.setdefault(
			row.get("project"),
			{
				"project": row.get("project"),
				"title": row.get("project_title") or row.get("project"),
				"count": 0,
				"tasks": [],
			},
		)
		group["count"] += 1
		group["tasks"].append(
			{
				"name": row.get("name"),
				"subject": row.get("subject") or row.get("name"),
				"status": row.get("status"),
				"start": start,
				"end": end,
				"crew": list((crew_labels or {}).get(row.get("name")) or []),
				"tentative": engine.is_tentative(row),
				"modified": str(row.get("modified")),
			}
		)
	return list(groups.values())


@frappe.whitelist()
def get_overdue(project=None, limit=OVERDUE_DEFAULT_LIMIT):
	"""Open, dated, non-group tasks on Active projects whose last day is before today.

	``{"today", "total", "projects": [{"project", "title", "count", "tasks": [{"name", "subject",
	"status", "start", "end", "crew": [labels], "tentative", "modified"}]}]}``, oldest end first
	within each project. Rental crew tasks are left out: their dates belong to the booking.
	``project`` narrows to one project; ``limit`` (default 200, at most 500) caps the rows.

	v1.740.0: a task with a draft the caller can see (theirs, or anyone's on a Draft schedule) says
	where it is drafted to, ``"drafted_start"``: a drafted reschedule leaves the Task overdue until its
	schedule is published, so the tray shows the row with the day it moves to rather than as untouched.
	"""
	_require_planner()
	today = getdate(nowdate())
	count = min(max(cint(given(limit) or OVERDUE_DEFAULT_LIMIT), 1), OVERDUE_MAX_LIMIT)
	cols = engine._task_columns()
	selected = ", ".join(f"{expr} AS `{column}`" for column, expr in cols.items())
	slot_start, slot_end = cols["custom_start_datetime"], cols["custom_end_datetime"]
	rental = cols["custom_rental_booking"]
	project = given(project)
	project_filter = "AND t.project = %(project)s" if project else ""
	type_expr, stream = engine.planner_job_sql("p")
	rows = frappe.db.sql(
		f"""
		SELECT
			t.name, t.subject, t.project, t.status, t.exp_start_date, t.exp_end_date,
			t.expected_time, t.modified, {selected},
			p.project_name AS project_title,
			{type_expr} AS project_type, {stream} AS planner_stream
		FROM `tabTask` t
		INNER JOIN `tabProject` p ON p.name = t.project
		WHERE IFNULL(t.is_group, 0) = 0
			AND IFNULL(t.is_template, 0) = 0
			AND IFNULL(t.status, '') NOT IN %(finished)s
			AND p.status = %(active)s
			AND {engine.planner_job_condition("p")}
			AND IFNULL({rental}, '') = ''
			AND COALESCE(DATE(t.exp_end_date), DATE(t.exp_start_date), DATE({slot_end}), DATE({slot_start})) < %(today)s
			{project_filter}
		ORDER BY p.project_name, COALESCE(DATE(t.exp_end_date), DATE(t.exp_start_date)), t.name
		LIMIT %(limit)s
		""",
		{
			"finished": engine.FINISHED_STATUSES,
			"active": ACTIVE_PROJECT,
			"today": today,
			"project": project,
			"limit": count,
			**engine.PLANNER_SQL_VALUES,
		},
		as_dict=True,
	)
	rows = [
		row
		for row in rows
		if not row.get("custom_rental_booking")
		and engine.is_planner_job(row)
		and engine.task_span(row)
		and engine.task_span(row)[1] < today
	]
	labels = _crew_labels([row.get("name") for row in rows]) if rows else {}
	groups = group_overdue(rows, labels)
	drafted = _overdue_drafts({row.get("name"): row.get("modified") for row in rows}) if rows else {}
	for group in groups:
		for task in group["tasks"]:
			if drafted.get(task["name"]):
				task["drafted_start"] = drafted[task["name"]]
	return {"today": str(today), "total": len(rows), "projects": groups}


def _overdue_drafts(modified):
	"""``{task: start}`` for the drafts the caller can see that move one of the tasks in ``modified``
	(``{task: its modified}``, :func:`_draft_rows`). A draft of a task changed since it was drafted is
	left out: Publish skips it as out of date, so the tray must not say the task is taken care of.
	Never fails the tray: a draft that cannot be read is simply not shown on it."""
	try:
		rows, _duplicates = _draft_rows()
	except Exception:
		return {}
	out = {}
	for row in rows:
		task = row.get("task")
		if task not in modified or not same_moment(row.get("base_modified"), modified[task]):
			continue
		start = load_payload(row.get("payload")).get("start")
		if start:
			out[task] = str(start)[:10]
	return out


def _savepoint(name):
	savepoint = getattr(frappe.db, "savepoint", None)
	if callable(savepoint):
		savepoint(name)
		return True
	return False


def _rollback_to(name):
	try:
		frappe.db.rollback(save_point=name)
	except Exception:
		frappe.log_error(title="Project Planner: bulk update rollback failed", message=frappe.get_traceback())


def _failure_text(exc, messages):
	from frappe.utils import strip_html_tags

	text = messages[-1] if messages else strip_html_tags(str(exc or "")).strip()
	return text or type(exc).__name__


@frappe.whitelist(methods=["POST"])
def bulk_update(tasks, action, date=None, reason=None, draft=None):
	"""One action on up to 100 tasks (the Overdue tray): ``reschedule``, ``complete`` or ``cancel``.

	* ``reschedule`` needs ``date``: every task starts that day and keeps its length (a slot keeps
	  its times). The moves are checked together; a conflict without a ``reason`` saves nothing and
	  answers ``{"needs_reason": True, "conflicts", "moves", "failed"}``.
	* ``complete`` sets status Completed and ``cancel`` sets **Canceled**, this site's spelling.

	Each task is loaded, permission-checked and saved through ``doc.save()`` on its own, inside a
	savepoint: one that fails (no permission, ERPNext refusing to complete a task whose
	dependencies are open, a date outside the project) is reported in ``failed`` with the reason
	and the rest carry on. Returns ``{"action", "updated": [{task, status, start, end,
	modified}], "failed": [{task, error}], "warnings", "conflicts"}``.

	**A Draft schedule (v1.740.0).** A ``reschedule`` of a task whose project schedule is Draft, or of
	any task with ``draft=1`` (Hold all my changes), is drafted rather than saved (:func:`_held`:
	``draft=0`` or no flag does not write live into a Draft schedule). It goes through
	``planner_actions._draft_many(clear=True)``, the path ``move_many`` drafts by, and its conflicts
	are warnings, never a reason. A task that follows it is drafted along only when it would otherwise
	start on or before its new last day, to the working day after (the operations manager, 2026-10-23; see
	:func:`_draft_followers`' ``clear_of``), and a follower in a published project is left alone under
	the per-project rule. Its ``updated`` entry says ``"drafted": True``; the followers come back in
	``shifted`` and the ones in the way that could not move in ``shift_skipped``. The saved moves go
	first, all as before (no followers move with them, as before); a drafted task that fails is
	reported in ``failed`` and the rest carry on. Room for the drafts is checked before anything is
	saved (:func:`require_change_room`).

	``complete`` and ``cancel`` stay live on a Draft schedule and under the hold (the operations manager, 2026-10-23):
	they record what happened to a task, not when it is planned, and a draft row holds no status. The
	tray warns first about a selected task with a drafted reschedule.
	"""
	_require_planner()
	action = (given(action) or "").strip().lower()
	if action not in BULK_ACTIONS:
		frappe.throw(_("Unknown action {0}.").format(frappe.utils.escape_html(action)))
	names = [n for n in dict.fromkeys(parse_list(given(tasks)) or []) if n]
	if not names:
		frappe.throw(_("Pick at least one task."))
	if len(names) > BATCH_MAX:
		frappe.throw(_("Pick {0} tasks or fewer.").format(BATCH_MAX))
	day = getdate(date) if given(date) else None
	if action == "reschedule" and not day:
		frappe.throw(_("Pick the day to reschedule to."))

	log = _message_log()
	docs, failed, moves, held, schedules = [], [], [], [], {}
	for name in names:
		mark = len(log) if log is not None else 0
		try:
			doc = frappe.get_doc("Task", name)
			doc.check_permission("write")
			if action == "reschedule":
				fountain_move_jobs.refuse_on_project_planner(doc)
				if _held(draft, doc.get("project"), schedules):
					held.append(doc)
					continue
				old = _span_text(_state(doc))
				_move(doc, str(day), None)
				new = _span_text(_state(doc))
				moves.append(
					{
						"task": name,
						"subject": doc.get("subject") or name,
						"from": old[0],
						"to": new[0],
						"from_end": old[1],
						"to_end": new[1],
					}
				)
		except Exception as exc:
			failed.append({"task": name, "error": _failure_text(exc, _take_messages(log, mark))})
			continue
		docs.append(doc)

	if held:
		# Before anything is saved: past DRAFT_LIMIT rows a draft drops out of the planner and Publish.
		require_change_room([doc.name for doc in held])
	conflicts = {}
	reason = (reason or "").strip()
	if action == "reschedule" and docs:
		conflicts = engine.preview_batch([(_state(doc), _current_crew(doc)) for doc in docs])
		if conflicts and not reason:
			return {"needs_reason": True, "conflicts": conflicts, "moves": moves, "failed": failed}

	updated, warnings = [], []
	for index, doc in enumerate(docs):
		if action == "complete":
			doc.status = COMPLETED
		elif action == "cancel":
			doc.status = CANCELED
		point = f"planner_bulk_{index}"
		saved_point = _savepoint(point)
		mark = len(log) if log is not None else 0
		try:
			project_window.widen_for_task(doc)  # v1.742.0, as _save does
			doc.save()
		except Exception as exc:
			if saved_point:
				_rollback_to(point)
			failed.append({"task": doc.name, "error": _failure_text(exc, _take_messages(log, mark))})
			continue
		warnings.extend(_take_messages(log, mark))
		if conflicts:
			doc.add_comment(
				"Comment",
				_("Rescheduled from the Overdue tray over a conflict: {0}. Reason: {1}").format(
					frappe.utils.escape_html(conflict_summary(conflicts)), frappe.utils.escape_html(reason)
				),
			)
		start, end = _span_text(_state(doc))
		updated.append(
			{
				"task": doc.name,
				"status": doc.get("status"),
				"start": start,
				"end": end,
				"modified": str(doc.modified),
			}
		)
	result = {
		"action": action,
		"updated": updated,
		"failed": failed,
		"warnings": warnings,
		"conflicts": conflicts,
	}
	if held:
		_draft_reschedules(held, day, draft_choice(draft) is not True, set(names), result, log)
	return result


def _draft_reschedules(docs, day, auto, taken, result, log):
	""":func:`bulk_update`'s drafted half: each task in ``docs`` drafted to start on ``day`` with the
	tasks that follow it, through ``planner_actions._draft_many`` (``move_many``'s draft path), one
	task per savepoint so a refused one is reported in ``failed`` and the rest carry on. Its
	followers move only where they would otherwise start by its new last day (``clear=True``; the operations manager,
	2026-10-23), and one whose followers take the caller past :data:`DRAFT_LIMIT` rows is undone. A
	follower one task moved is still offered to the next (only the selected tasks are kept out), so
	one that follows two of them ends up clear of both; it comes back once in ``shifted``.
	``auto``: a Draft schedule's task, so a follower in a published project stays (the per-project rule); under
	the hold every follower is drafted. ``taken``: the tasks the request moves itself, never moved
	again as a follower. Downstream first, as ``move_many`` orders them, so when two of them reach the
	same follower the nearer one carries it."""
	# planner_actions imports this module, so it is imported here, when it is first needed.
	from erpnext_enhancements.api import planner_actions

	by_name = {doc.name: doc for doc in docs}
	result.setdefault("shifted", [])
	result.setdefault("shift_skipped", [])
	for index, name in enumerate(_downstream_first(list(by_name))):
		doc = by_name[name]
		entry = {
			"task": name,
			# As stored now: a live save earlier in this request may have had ERPNext push it.
			"modified": frappe.db.get_value("Task", name, "modified") or doc.get("modified"),
			"start": str(day),
			"end": None,
			"tentative": None,
		}
		point = f"planner_bulk_draft_{index}"
		saved_point = _savepoint(point)
		mark = len(log) if log is not None else 0
		try:
			drafted = planner_actions._draft_many([entry], follow=True, auto=auto, exclude=taken, clear=True)
			# Its followers can take the caller past what the planner reads: then this one is undone.
			require_change_room()
		except Exception as exc:
			if saved_point:
				_rollback_to(point)
			result["failed"].append({"task": name, "error": _failure_text(exc, _take_messages(log, mark))})
			continue
		own = next((move for move in drafted["moved"] if move["task"] == name), {})
		for move in (move for move in drafted["moved"] if move.get("dependent")):
			known = next((item for item in result["shifted"] if item["task"] == move["task"]), None)
			if known:
				known.update(to=move["to"], to_end=move["to_end"], modified=move.get("modified"))
			else:
				result["shifted"].append(move)
		result["updated"].append(
			{
				"task": name,
				"status": doc.get("status"),
				"start": own.get("to"),
				"end": own.get("to_end"),
				"modified": own.get("modified"),
				"drafted": True,
			}
		)
		known = {item["task"] for item in result["shift_skipped"]}
		result["shift_skipped"].extend(
			item for item in drafted.get("shift_skipped") or [] if item["task"] not in known
		)
		# v1.742.0: a follower two selected tasks both move says each of its lines once.
		for line in [*(drafted.get("warnings") or []), *_take_messages(log, mark)]:
			if line not in result["warnings"]:
				result["warnings"].append(line)


# ---------------------------------------------------------------------- Phase 3A: copy week


def _copy_values(source, state, days):
	"""The new Task's fields: a copy of ``source`` moved ``days`` calendar days (whole weeks)."""
	from frappe.utils import escape_html

	note = _("Copied from {0} on the Project Planner").format(escape_html(source.name))
	description = source.get("description") or ""
	values = {
		"doctype": "Task",
		"subject": source.get("subject"),
		"project": source.get("project"),
		"parent_task": source.get("parent_task"),
		"status": "Open",
		"expected_time": flt(source.get("expected_time")),
		"custom_crew_size": cint(source.get("custom_crew_size")),
		"custom_tentative": 1 if engine.is_tentative(source) else 0,
		"custom_outdoor": cint(source.get("custom_outdoor")),  # Phase 5
		"custom_customer_visit": cint(source.get("custom_customer_visit")),  # Phase 5
		"color": source.get("color"),
		"description": f"{description}<p>{note}</p>",
	}
	if source.get("custom_locationaddress_of_task"):
		values["custom_locationaddress_of_task"] = source.get("custom_locationaddress_of_task")
	for field in DATE_FIELDS:
		values[field] = shift_datetime(state.get(field), days) if state.get(field) else None
	return values


def copy_spec(op, source, values, crew):
	"""The spec of a copy of ``source`` (``op``: ``duplicate``, ``copy_week``), for
	:func:`task_from_spec`: ``values`` from :func:`_copy_values`, its crew (kept even where someone is
	inactive now), qualifications and equipment. Duplicate builds its live copy and its drafted one
	from it; Copy week its drafted ones (v1.740.0)."""
	return {
		"op": op,
		"source": source.name,
		"values": {key: value for key, value in values.items() if key != "doctype"},
		"crew": crew_payload(crew),
		"keep_crew": [member.get("resource") for member in crew if member.get("resource")],
		"credentials": [
			row.get("credential_type")
			for row in (source.get("custom_required_credentials") or [])
			if row.get("credential_type")
		],
		"equipment": equipment_payload(source.get("custom_equipment"))
		if source.get("custom_equipment")
		else None,
		"depends_on": [],
	}


@frappe.whitelist(methods=["POST"])
def copy_week(source_start, target_start, tasks, dry_run=1, reason=None, draft=None):
	"""Copy tasks from one week into another as **new** Tasks.

	``tasks`` (JSON list, up to 100) are tasks in the week holding ``source_start``; each copy
	lands the same number of whole weeks later (or earlier) in the week holding ``target_start``,
	with the same subject, project, parent task, crew rows, hours, crew size, qualifications,
	pencil flag and location, status Open, and "Copied from TASK-X on the Project Planner" in its
	description. Weeks begin on the site's first weekday (System Settings
	``first_day_of_the_week``, Sunday when blank), the week the page shows; a task is in the source
	week when any of its days fall in it. Tasks not in the source week, rental crew tasks and group
	tasks are ``skipped``. Every answer carries ``week_start`` (the source week's first day) and
	``target_week_start``.

	``dry_run=1`` (the default) writes nothing and answers ``{"copies": [{task, subject,
	to_start, to_end, tentative}], "conflicts", "skipped", "dry_run": True}``. A real run checks the
	copies together: a conflict without a ``reason`` creates nothing and answers ``{"needs_reason":
	True, "conflicts", "copies", "skipped"}``; otherwise every copy is inserted as the caller
	(create permission) and the answer is ``{"created": [{task, source, subject, start, end}],
	"conflicts", "skipped"}``. A copy that fails to insert fails the whole request.

	**A Draft schedule (v1.740.0).** A copy into a project whose schedule is Draft, or any copy with
	``draft=1`` (Hold all my changes), is not inserted: it is kept as a ``New task`` Draft row, as a
	drafted duplicate is (:func:`copy_spec`, :func:`store_new_draft`), and Publish creates the Task.
	``draft=0`` or no flag does not write live into a Draft schedule (:func:`_held`). Such a copy is
	``"drafted": True`` in ``copies`` (the dry run says so before anything is written) and in
	``created``, where its ``task`` is its ``draft-new:`` name. Only the live copies are checked for a
	reason; what the drafted ones would overbook is ``drafted_conflicts`` in the dry run and
	``warnings`` once they are drafted, since drafting never asks for a reason. With no drafted copy
	every answer is what it was.
	"""
	_require_planner()
	first_day = _site_first_weekday()
	source = week_start(getdate(source_start), first_day)
	target = week_start(getdate(target_start), first_day)
	weeks = {"week_start": str(source), "target_week_start": str(target)}
	days = (target - source).days
	if not days:
		frappe.throw(_("Pick a different week to copy to."))
	names = [n for n in dict.fromkeys(parse_list(given(tasks)) or []) if n]
	if not names:
		frappe.throw(_("Pick at least one task to copy."))
	if len(names) > BATCH_MAX:
		frappe.throw(_("Pick {0} tasks or fewer.").format(BATCH_MAX))
	dry = True if given(dry_run) is None else as_bool(dry_run)
	if not dry and not frappe.has_permission("Task", "create"):
		frappe.throw(_("You cannot create Tasks."), frappe.PermissionError)

	source_end = source + datetime.timedelta(days=6)
	plans, copies, skipped, docs, schedules = [], [], [], [], {}
	for name in names:
		doc = frappe.get_doc("Task", name)
		doc.check_permission("read")
		docs.append(doc)
	# Customer jobs only (the operations manager, 2026-10-09): a task on an internal project is not the planner's.
	jobs = engine.planner_projects({doc.get("project") for doc in docs if doc.get("project")})
	for doc in docs:
		name = doc.name
		state = _state(doc)
		span = engine.task_span(state)
		if not span or not engine._range_overlaps(span[0], span[1], source, source_end):
			skipped.append({"task": name, "reason": _("It is not in the week of {0}.").format(source)})
			continue
		if not doc.get("custom_rental_booking") and doc.get("project") not in jobs:
			skipped.append({"task": name, "reason": _("Its project is not a customer job.")})
			continue
		if doc.get("custom_rental_booking"):
			skipped.append(
				{
					"task": name,
					"reason": _("Its dates follow Rental Booking {0}.").format(doc.custom_rental_booking),
				}
			)
			continue
		if cint(doc.get("is_group")):
			skipped.append({"task": name, "reason": _("It is a group task.")})
			continue
		crew = _current_crew(doc)
		values = _copy_values(doc, state, days)
		preview_state = dict(
			state, name=f"{name} (copy)", status="Open", **{f: values[f] for f in DATE_FIELDS}
		)
		to_start, to_end = _span_text(preview_state)
		drafted = _held(draft, doc.get("project"), schedules)
		plans.append((doc, values, crew, preview_state, drafted))
		item = {
			"task": name,
			"subject": doc.get("subject") or name,
			"to_start": to_start,
			"to_end": to_end,
			"tentative": engine.is_tentative(state),
		}
		if drafted:
			item["drafted"] = True
		copies.append(item)

	held = [plan for plan in plans if plan[4]]
	plans = [plan for plan in plans if not plan[4]]
	# The live copies are checked together as before. The drafted ones are checked with the live ones
	# (a live copy and a drafted one can double-book someone), and what that adds is information only.
	conflicts = (
		engine.preview_batch([(preview_state, crew) for _d, _v, crew, preview_state, _h in plans])
		if plans or not held
		else {}
	)
	drafted_conflicts = (
		conflict_delta(
			conflicts,
			engine.preview_batch(
				[(preview_state, crew) for _d, _v, crew, preview_state, _h in [*plans, *held]]
			),
		)
		if held
		else {}
	)
	extra = {"drafted_conflicts": drafted_conflicts} if held else {}
	if dry:
		return {
			"copies": copies,
			"conflicts": conflicts,
			"skipped": skipped,
			"dry_run": True,
			**extra,
			**weeks,
		}
	reason = (reason or "").strip()
	if conflicts and not reason:
		return {
			"needs_reason": True,
			"conflicts": conflicts,
			"copies": copies,
			"skipped": skipped,
			**extra,
			**weeks,
		}
	if held:
		require_draft_room(len(held))

	created = []
	for doc, values, crew, _preview_state, _held_copy in plans:
		new = frappe.get_doc(values)
		_set_crew(new, crew, crew)
		new.set(
			"custom_required_credentials",
			[
				{"credential_type": row.get("credential_type")}
				for row in (doc.get("custom_required_credentials") or [])
				if row.get("credential_type")
			],
		)
		if doc.get("custom_equipment"):
			_set_equipment(new, equipment_payload(doc.get("custom_equipment")))
		project_window.widen_for_task(new)  # v1.742.0, as _insert_doc does
		new.insert()
		if conflicts:
			new.add_comment(
				"Comment",
				_("Copied on the Project Planner over a conflict: {0}. Reason: {1}").format(
					frappe.utils.escape_html(conflict_summary(conflicts)), frappe.utils.escape_html(reason)
				),
			)
		start, end = _span_text(_state(new))
		created.append(
			{"task": new.name, "source": doc.name, "subject": new.get("subject"), "start": start, "end": end}
		)
	if not held:
		return {"created": created, "conflicts": conflicts, "skipped": skipped, **weeks}
	# The drafted copies: duplicate's draft path, one New task row each and no Task.
	warnings = []
	for doc, values, crew, _preview_state, _held_copy in held:
		spec = copy_spec("copy_week", doc, values, crew)
		new = task_from_spec(spec)
		new.check_permission("create")
		stored = store_new_draft(spec, new)
		warnings.extend(stored.get("warnings") or [])  # v1.742.0: what Publish will refuse
		start, end = _span_text(_state(new))
		created.append(
			{
				"task": stored["name"],
				"source": doc.name,
				"subject": new.get("subject"),
				"start": start,
				"end": end,
				"drafted": True,
			}
		)
	return {
		"created": created,
		"conflicts": conflicts,
		"skipped": skipped,
		"warnings": conflict_warnings(drafted_conflicts) + warnings,
		"drafted_conflicts": drafted_conflicts,
		**weeks,
	}


# ---------------------------------------------------------------------- routes: pure helpers


#: Distances are measured in km everywhere underneath (routing, the drive-time cache) and shown
#: in miles (the operations manager, 2026-10-09: "show drive routes in miles not km").
KM_PER_MILE = 1.609344


def to_miles(km):
	"""Kilometres to miles."""
	return flt(km) / KM_PER_MILE


def fmt_miles(km):
	"""A distance in km shown in miles at a driver's precision: ``6.44`` km → ``"4"``,
	``5.57`` km → ``"3.5"``, ``20.4`` km → ``"13"``."""
	miles = to_miles(km)
	if miles >= 10:
		return str(int(round(miles)))
	return engine.fmt_hours(round(miles, 1))


def fmt_minutes(minutes):
	return str(int(round(flt(minutes))))


def first_name(label):
	label = (label or "").strip()
	return label.split()[0] if label else label


def place_label(stop, titles):
	"""What a driver calls a stop's place: a visit's site name, else the project's title, else the
	booking's own label."""
	title = (titles or {}).get(stop.get("project")) if stop.get("project") else None
	if stop.get("kind") == "visit":
		from erpnext_enhancements.api.maintenance_planner import short_site_name

		return short_site_name(title) if title else (stop.get("label") or "")
	return title or stop.get("label") or stop.get("ref") or ""


def stop_label(stop, titles):
	"""A route stop's label: a visit is its site name (Phase 2 spec); a task its subject."""
	if stop.get("kind") == "visit":
		return place_label(stop, titles)
	return stop.get("label") or stop.get("ref") or ""


def hours_per_day(task, crew_count, settings, first_day):
	"""Hours one person needs on one day of the task, or None for "a full day" (no estimate).

	A time slot is its length. Otherwise the estimate is shared by the people on it (its crew, or
	``custom_crew_size`` when that is larger) over its weekdays: the task's own span when it is
	dated, else the span its estimate would get (``engine.span_for_estimate``).
	"""
	slot = engine.task_slot(task)
	if slot:
		return round((slot[1] - slot[0]).total_seconds() / 3600, 2)
	expected = flt(task.get("expected_time"))
	if expected <= 0:
		return None
	people = max(cint(crew_count), cint(task.get("custom_crew_size")), 1)
	span = engine.task_span(task) or engine.span_for_estimate(
		first_day, expected, people, settings.get("default_day_hours") or 8.0
	)
	days = engine.daterange(*span)
	working = [day for day in days if day.weekday() < 5] or days
	return round(expected / people / max(len(working), 1), 2)


def merge_unlocated(ordered, unlocated, arrivals):
	"""Put the stops with no location where they most likely happen in the day.

	``ordered`` are the routed stops and ``arrivals`` their arrival minutes. A slotted unlocated
	stop goes before the first routed stop that arrives after its slot starts; the rest go at the
	end of the day, by ref. They are never driven to (``routing.route_times`` skips them).
	"""
	out = list(ordered)
	times = list(arrivals)
	for stop in sorted(
		(s for s in unlocated if s.get("slot")), key=lambda s: (str(s["slot"][0]), str(s.get("ref") or ""))
	):
		start = routing.parse_minutes(stop["slot"][0])
		position = next((i for i, t in enumerate(times) if t > start), len(out))
		out.insert(position, stop)
		times.insert(position, start)
	out.extend(sorted((s for s in unlocated if not s.get("slot")), key=lambda s: str(s.get("ref") or "")))
	return out


def _long_limit(settings):
	value = (settings or {}).get("long_drive_minutes")
	return flt(value if value is not None else engine.DEFAULT_SETTINGS["long_drive_minutes"])


def route_payload(person, day, cell, route, settings, details, titles, maps, shop_address):
	"""The :func:`get_route` answer from the engine's cell and route for one person-day."""
	bookings = cell.get("bookings") or []
	travel = next((b.get("label") for b in bookings if b.get("kind") == "travel"), None)
	shop = route["shop"] if route else None
	legs = {(entry["from"], entry["to"]): entry for entry in (route or {}).get("legs") or []}

	def leg_of(a, b):
		return legs.get((a, b)) or routing.leg({}, a, b)

	def between(a, b):
		found = leg_of(a, b)
		return found["minutes"] if found else 0.0

	def hours_of(stop):
		return stop.get("hours")

	day_start = settings.get("day_start_time") or routing.DEFAULT_DAY_START
	if route:
		located = list(route["stops"])
		first_pass = routing.route_times(day_start, located, between, hours_of, start=shop, end=shop)
		arrivals = [routing.parse_minutes(t["arrive"]) for t in first_pass["stops"]]
		ordered = merge_unlocated(located, route["unlocated"], arrivals)
		times = routing.route_times(day_start, ordered, between, hours_of, start=shop, end=shop)
	else:
		# A travel day (or a day with nothing to drive to): the stops are listed, not routed.
		ordered = sorted(
			(
				{
					"ref": b.get("ref"),
					"kind": b.get("kind"),
					"label": b.get("label"),
					"project": b.get("project"),
					"slot": b.get("slot"),
					"hours": flt(b.get("hours")),
					"point": None,
					"booking": b,
				}
				for b in bookings
				if b.get("kind") in routing.STOP_KINDS
			),
			key=lambda s: (str((s.get("slot") or ["99:99"])[0]), str(s.get("ref") or "")),
		)
		times = None

	stops = []
	for index, stop in enumerate(ordered):
		booking = stop.get("booking") or {}
		detail = (details or {}).get(stop.get("ref")) or {}
		point = stop.get("point") if route else None
		timing = times["stops"][index] if times else {}
		origin = timing.get("from_point")
		driven = leg_of(origin, point) if (origin is not None and point is not None) else None
		stops.append(
			{
				"order": index + 1,
				"kind": stop.get("kind"),
				"ref": stop.get("ref"),
				"label": stop_label(stop, titles),
				"project": stop.get("project"),
				"project_title": (titles or {}).get(stop.get("project")) if stop.get("project") else None,
				"address": detail.get("address"),
				"lat": point[0] if point else None,
				"lng": point[1] if point else None,
				"slot": stop.get("slot"),
				"hours": flt(stop.get("hours")),
				"arrive": timing.get("arrive"),
				"depart": timing.get("depart"),
				"drive_minutes": timing.get("drive_minutes"),
				"wait_minutes": timing.get("wait_minutes"),
				"km": round(flt(driven["km"]), 1) if driven else None,
				"miles": round(to_miles(driven["km"]), 1) if driven else None,
				"located": point is not None,
				# v1.753.0: a projected visit's ref is its contract, and what this person may open.
				"projected": bool(booking.get("projected")),
				"open": booking.get("open", True),
			}
		)

	def shop_end(extra=None):
		if shop is None:
			return None
		return {"label": _("Shop"), "address": shop_address, "lat": shop[0], "lng": shop[1], **(extra or {})}

	back = None
	if route and route["points"] and shop is not None:
		back = leg_of(route["points"][-2], shop) if len(route["points"]) > 1 else None
	located_points = [s["point"] for s in (route or {}).get("stops") or []]
	drive = flt((route or {}).get("drive_minutes"))
	return {
		"resource": person.get("name"),
		"label": person.get("label"),
		# What a tap on the title opens (v1.753.0, planner_open.mark_people).
		"employee": person.get("employee"),
		"open_as": person.get("open_as"),
		"date": str(day),
		"day_start": routing.fmt_clock(routing.parse_minutes(day_start)),
		"start": shop_end(),
		"end": shop_end(
			{
				"arrive": times["finish"] if times and located_points else None,
				"drive_minutes": times["back_minutes"] if times and located_points else None,
				"km": round(flt(back["km"]), 1) if back else None,
				"miles": round(to_miles(back["km"]), 1) if back else None,
			}
		),
		"stops": stops,
		"drive_minutes": drive,
		"km": flt((route or {}).get("km")),
		"miles": round(to_miles((route or {}).get("km")), 1),
		"source": (route or {}).get("source") if drive > 0 else None,
		"long_drive": bool(route and drive > _long_limit(settings)),
		"unlocated": [
			{"kind": s.get("kind"), "ref": s.get("ref"), "label": stop_label(s, titles)}
			for s in (route or {}).get("unlocated") or []
		],
		"maps_url": routing.maps_url(shop, shop, located_points) if located_points else None,
		"maps_key": (maps or {}).get("maps_key") or "",
		"map_ids": (maps or {}).get("map_ids") or {"map_id_light": "", "map_id_dark": ""},
		"use_routes_api": 1 if (maps or {}).get("use_routes_api") else 0,
		"travel": travel,
		"off": cell.get("off"),
	}


def suggestion(person, day, cell, route, site, shop, matrix, needed, settings, titles):
	"""One candidate day for a task, scored by the driving it adds, or None when it does not fit.

	A day fits when the person has capacity, is not travelling, and has at least ``needed`` free
	hours (their whole capacity when the task has no estimate). Score = minutes the task adds to
	the day's route at its cheapest insertion (an empty day: shop → site → shop) + 0.5 × hours
	over capacity once that driving is counted (0 when it fits). Lower is better.
	"""
	capacity, free = flt(cell.get("capacity")), flt(cell.get("free"))
	if capacity <= 0 or any(b.get("kind") == "travel" for b in cell.get("bookings") or []):
		return None
	need = needed if needed is not None else capacity
	if free + engine.TOLERANCE < need:
		return None
	name = first_name(person.get("label")) or person.get("name")
	base = {
		"date": str(day),
		"resource": person.get("name"),
		"label": person.get("label"),
		"free_hours": round(free, 2),
	}
	if site is None:
		return dict(
			base,
			added_minutes=None,
			source=None,
			nearby=[],
			long_drive=bool(cell.get("long_drive")),
			score=0.0,
			reason=_("{0} has {1}h free.").format(name, engine.fmt_hours(free)),
		)

	def between(a, b):
		found = routing.leg(matrix, a, b)
		return found["minutes"] if found else 0.0

	stops = (route or {}).get("stops") or []
	points = list((route or {}).get("points") or [])
	if not points:
		points = [shop, shop] if shop is not None else [s["point"] for s in stops]
	added, position = routing.best_insertion(points, site, between)
	used = []
	clean = [p for p in points if p is not None]
	if len(clean) == 1:
		used = [routing.leg(matrix, clean[0], site), routing.leg(matrix, site, clean[0])]
	elif len(clean) > 1:
		used = [routing.leg(matrix, clean[position - 1], site), routing.leg(matrix, site, clean[position])]
	source = routing.combine_sources((entry or {}).get("source") for entry in used)

	pad = settings.get("pad_drive_time")
	pad = pad is None or bool(flt(pad))
	over = max(need + (added / 60 if pad else 0.0) - free, 0.0)
	score = round(added + 0.5 * over, 2)

	near, seen = [], set()
	for stop in sorted(stops, key=lambda s: (routing.haversine_km(site, s["point"]), str(s.get("ref")))):
		km = routing.haversine_km(site, stop["point"])
		if km > routing.NEARBY_KM or stop.get("ref") in seen:
			continue
		seen.add(stop.get("ref"))
		near.append({"ref": stop.get("ref"), "label": place_label(stop, titles), "km": round(km, 1)})
	near = near[:3]

	drive_total = flt((route or {}).get("drive_minutes")) + added
	if near:
		reason = _("{0} is already at {1} that day ({2} mi away): +{3} min driving.").format(
			name, near[0]["label"], fmt_miles(near[0]["km"]), fmt_minutes(added)
		)
	elif stops:
		nearest = min(routing.haversine_km(site, s["point"]) for s in stops)
		reason = _("{0} has other stops that day, the nearest {1} mi away: +{2} min driving.").format(
			name, fmt_miles(nearest), fmt_minutes(added)
		)
	elif any(b.get("kind") in routing.STOP_KINDS for b in cell.get("bookings") or []):
		reason = _("Nothing else on {0}'s day has a location: +{1} min driving.").format(
			name, fmt_minutes(added)
		)
	else:
		reason = _("Nobody is near; {0}'s day is empty: +{1} min driving.").format(name, fmt_minutes(added))
	if over > engine.TOLERANCE:
		reason += " " + _("Over by {0}h with the driving.").format(engine.fmt_hours(over))
	return dict(
		base,
		added_minutes=round(added, 1),
		source=source,
		nearby=near,
		long_drive=bool(drive_total > _long_limit(settings)),
		score=score,
		reason=reason,
	)


def rank_suggestions(entries, with_site, limit=SUGGEST_LIMIT):
	"""Best first: by score then date with a site; by free hours then date without one."""
	if with_site:
		key = lambda s: (s["score"], s["date"], s.get("label") or "")  # noqa: E731
	else:
		key = lambda s: (-s["free_hours"], s["date"], s.get("label") or "")  # noqa: E731
	return sorted((e for e in entries if e), key=key)[:limit]


# ---------------------------------------------------------------------- routes: reads


def _project_titles(names):
	names = sorted({n for n in names or () if n})
	if not names:
		return {}
	return {
		row.get("name"): row.get("project_name") or row.get("name")
		for row in frappe.get_all(
			"Project", filters={"name": ["in", names]}, fields=["name", "project_name"], limit_page_length=0
		)
	}


def _maps_config():
	"""The browser Maps key and Map IDs (Travel Settings), as ``api.travel.get_maps_config``
	hands any logged-in user: the key is referrer-restricted by design.

	``use_routes_api`` is the same Travel Settings switch the pick-up map reads
	(``api.pickup_routing._use_routes_api``): it says whether the browser key may call the Routes
	library, which is what draws the road between the stops instead of a straight line."""
	out = {"maps_key": "", "map_ids": {"map_id_light": "", "map_id_dark": ""}, "use_routes_api": 0}
	try:
		out["maps_key"] = frappe.db.get_single_value("Travel Settings", "google_maps_api_key") or ""
		out["map_ids"] = {
			"map_id_light": frappe.db.get_single_value("Travel Settings", "google_maps_map_id_light") or "",
			"map_id_dark": frappe.db.get_single_value("Travel Settings", "google_maps_map_id_dark") or "",
		}
		out["use_routes_api"] = 1 if frappe.db.get_single_value("Travel Settings", "use_routes_api") else 0
	except Exception:
		pass
	return out


@frappe.whitelist()
def get_route(resource, date):
	"""One person's day as a drive. See :func:`route_payload` for the shape.

	``resource`` is a Planner Resource name. The day comes from the same engine call the planner
	makes (so its order, drive minutes and padding are exactly what the week view counted).
	"""
	_require_planner()
	from erpnext_enhancements.api.pickup_routing import _depot_address

	day = getdate(date)
	data = engine._compute(day, day, [resource])
	person = next((r for r in data["resources"] if r["name"] == resource), None)
	if not person:
		frappe.throw(_("{0} is not an active Planner Resource.").format(resource))
	cell = (data["days"].get(resource) or {}).get(str(day)) or {}
	planner_open.mark_people([person])  # v1.753.0: the title and the stops open what this person may
	planner_open.mark_bookings(cell.get("bookings"))
	route = (data.get("routes") or {}).get((resource, day))
	stop_bookings = [b for b in cell.get("bookings") or [] if b.get("kind") in routing.STOP_KINDS]
	details = routing.locate(stop_bookings, detail=True) if stop_bookings else {}
	titles = _project_titles(b.get("project") for b in stop_bookings)
	return _route_weather(  # Phase 5: a weather chip on outdoor stops
		route_payload(
			person, day, cell, route, data["settings"], details, titles, _maps_config(), _depot_address()
		)
	)


def _suggest_candidates(crew, resource=None):
	"""The task's crew; with no crew, every active Field resource; ``resource`` narrows to one."""
	if resource:
		return [resource]
	if crew:
		return [m["resource"] for m in crew]
	return frappe.get_all(
		"Planner Resource",
		filters={"is_active": 1, "resource_group": "Field"},
		pluck="name",
		order_by="resource_name asc",
		limit_page_length=0,
	)


@frappe.whitelist()
def suggest_dates(task, start=None, days=None, resource=None):
	"""The best days, and people, for a task by drive time. Read-only: it books nothing.

	Looks at the next ``days`` days (default 10, at most 30) from ``start`` (default today, never
	before today) for the task's crew, or every active Field resource when it has none, or just
	``resource``. A day qualifies when the person has the hours (see :func:`suggestion`); the
	best eight come back with a one-sentence ``reason``. The task's own current booking is left
	out of the free hours, so moving it does not count against itself. A task with no location
	is ranked by free hours alone, with a ``note`` saying so.
	"""
	_require_planner()
	doc = frappe.get_doc("Task", task)
	state = _state(doc)
	project_title = (
		frappe.db.get_value("Project", doc.project, "project_name") if doc.get("project") else None
	)
	crew = _current_crew(doc)
	today = getdate(nowdate())
	first = max(getdate(start) if given(start) else today, today)
	count = min(max(cint(given(days) or SUGGEST_DEFAULT_DAYS), 1), SUGGEST_MAX_DAYS)
	last = first + datetime.timedelta(days=count - 1)
	settings = engine.get_settings()
	needed = hours_per_day(state, len(crew), settings, first)

	kind = "rental" if state.get("custom_rental_booking") else "task"
	point = routing.locate([{"kind": kind, "ref": doc.name, "project": doc.get("project")}]).get(doc.name)
	site = {"lat": point[0], "lng": point[1], "label": project_title or doc.get("subject")} if point else None
	result = {
		"task": doc.name,
		"subject": doc.get("subject") or doc.name,
		"site": site,
		"hours_needed": needed,
		"suggestions": [],
		"note": None if point else _(NO_LOCATION_NOTE),
	}

	candidates = _suggest_candidates(crew, given(resource))
	if not candidates:
		result["note"] = " ".join(
			n
			for n in (
				result["note"],
				_("Nobody to suggest: the task has no crew and no Field resource is active."),
			)
			if n
		)
		return result

	data = engine._compute(first, last, candidates, exclude={doc.name})
	routes = data.get("routes") or {}
	people = {r["name"]: r for r in data["resources"]}
	shop = routing.start_point() if point else None

	matrix = {}
	if point:
		pairs = set()
		for (resource_name, _day), route in routes.items():
			if resource_name in people:
				for p in route.get("points") or [s["point"] for s in route.get("stops") or []]:
					pairs.update({(p, point), (point, p)})
		if shop is not None:
			pairs.update({(shop, point), (point, shop)})
		matrix = routing.drive_matrix(pairs, settings)

	titles = _project_titles(s.get("project") for route in routes.values() for s in route.get("stops") or [])
	entries = []
	for name, person in people.items():
		for day_text, cell in sorted((data["days"].get(name) or {}).items()):
			day = getdate(day_text)
			entries.append(
				suggestion(
					person, day, cell, routes.get((name, day)), point, shop, matrix, needed, settings, titles
				)
			)
	entries = _weather_entries(entries, doc, point)  # Phase 5: outdoor tasks avoid flagged days
	result["suggestions"] = rank_suggestions(entries, with_site=bool(point))
	if not result["suggestions"]:
		hours = engine.fmt_hours(needed) + "h" if needed is not None else _("a full day")
		result["note"] = " ".join(
			n
			for n in (
				result["note"],
				_("Nobody has {0} free in the {1} days from {2}.").format(hours, count, first),
			)
			if n
		)
	return result


@frappe.whitelist()
def check_routes():
	"""``{"google": bool, "detail": str}``: whether Google Routes answers for the server key now.

	One tiny billable call, so System Manager / Projects Manager only. Success also clears the
	hour-long "Google is down" flag, so the planner uses Google again at once.
	"""
	if frappe.session.user != "Administrator" and not ROUTE_CHECK_ROLES & set(frappe.get_roles()):
		frappe.throw(
			_("Only a System Manager or Projects Manager can check Google Routes."), frappe.PermissionError
		)
	return routing.routes_status()


# ====================================================================== Phase 3B: telling people
#
# Draft and publish (P3.7), the digest preview (P3.8), the printable crew sheet (P3.9) and My week
# (P3.10). One block at the end of the module on purpose: Phase 3A changes the functions above in
# parallel, and the only Phase 3B edits up there are the ``draft`` arguments of get_planner,
# save_task, add_crew and swap_crew, each of which leaves its function exactly as it was when
# ``draft`` is off.
#
# Things this block is careful about, some of which look like bugs:
#
# * **A draft never touches the Task.** Drafting loads the task as a save would (planner gate,
#   ``check_permission("write")``, the ``modified`` lock), applies the planner's earlier draft and
#   the new change *in memory*, and stores the result on a ``Planner Draft Change`` row. No
#   ``doc.save()``, so no crew-to-assignment sync, no alert, nothing anyone else can see.
# * **Publishing replays ``save_task``**: each Draft row's arguments go through ``_apply``, the same
#   function a drag uses, so ERPNext's date rules, the crew sync and the timeline note all happen
#   exactly as for a live save. A task somebody else changed since it was drafted is skipped and
#   reported, never published over.
# * **Conflicts are judged on the whole batch.** Two drafts that are each fine can overbook a person
#   together, and two that each clash can cancel out (a swap). So the engine computes the week with
#   every draft in place, compares it with the week as stored, and asks for one reason for the lot:
#   all or nothing. Saving one at a time cannot see that, so a task the sequence alone trips over is
#   retried once the others are saved.
# * **One notice per person per publish**, summarizing every task that moved for them, sent after
#   the saves (see ``planner_notices``); the planner who published is not told about their own work.

DRAFT_DOCTYPE = "Planner Draft Change"
DRAFT, PUBLISHED, DISCARDED = "Draft", "Published", "Discarded"
#: ``Planner Draft Change.kind`` of a task that does not exist yet (v1.603.0), and the prefix of the
#: name such a task goes by until it is published: ``draft-new:<its Draft row's name>``.
NEW_TASK = "New task"
DRAFT_REF = "draft-new:"
#: The ``save_task`` arguments a Draft row may carry. Nothing else in a stored payload is applied.
DRAFT_KEYS = ("start", "end", "expected_time", "crew_size", "crew", "credentials", "tentative", "equipment")
DRAFT_LIMIT = 300
#: The timeline reason for the rare task that only conflicts while its batch is half saved.
PUBLISH_FALLBACK_REASON = "Published from the Project Planner with other drafted changes"
#: Who may email themselves a preview of the combined 6 AM digest.
DIGEST_PREVIEW_ROLES = {"System Manager", "Projects Manager"}
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NOTE_CHARS = 280
MAPS_SEARCH = "https://www.google.com/maps/search/?api=1&query="


# ---------------------------------------------------------------------- Phase 3B: pure helpers


def merge_payload(existing, changes, span=None):
	"""A Draft row's payload after one more drafted change.

	Keys the change sets replace the stored ones; keys it leaves unset keep theirs, so the payload
	is everything the planner has changed on the task so far. When the dates moved, ``start`` and
	``end`` are both stored from the task's resulting ``span`` (a move that only gave a start keeps
	the task's length, and the payload must say what that length came to).
	"""
	out = {key: value for key, value in (existing or {}).items() if key in DRAFT_KEYS}
	changes = {
		key: value for key, value in (changes or {}).items() if key in DRAFT_KEYS and value is not None
	}
	out.update(changes)
	if span and ("start" in changes or "end" in changes):
		out["start"], out["end"] = str(span[0]), str(span[1])
	return out


def load_payload(text):
	"""A stored payload as a dict of known keys; anything unreadable is an empty draft."""
	try:
		value = json.loads(text) if isinstance(text, str) else (text or {})
	except ValueError:
		return {}
	if not isinstance(value, dict):
		return {}
	return {key: value[key] for key in DRAFT_KEYS if key in value}


def payload_kwargs(payload, with_tentative=True):
	"""``_apply`` / ``_draft_edit`` keyword arguments for a payload. ``tentative`` (Phase 3A) is
	passed only to a function that takes it."""
	out = {key: payload[key] for key in DRAFT_KEYS if (payload or {}).get(key) is not None}
	if not with_tentative:
		out.pop("tentative", None)
	return out


def crew_payload(crew):
	"""A crew as ``save_task`` takes it: a blank or 0 hours is None (an even share)."""
	return [
		{
			"resource": member.get("resource"),
			"hours": round(flt(member.get("hours")), 2) if flt(member.get("hours")) > 0 else None,
			"is_lead": 1 if member.get("is_lead") else 0,
		}
		for member in crew or []
		if member.get("resource")
	]


def same_moment(a, b):
	"""Two ``modified`` values naming the same instant, whatever their type or text."""
	try:
		return engine._as_datetime(a) == engine._as_datetime(b)
	except (TypeError, ValueError):
		return str(a) == str(b)


def batch_conflicts(before_days, after_days, names, labels, kinds=("task", "rental")):
	"""The conflicts the drafted tasks create together, ``{person: ["2026-10-12: Over by 2h"]}``.

	``before_days``/``after_days`` are the engine's ``days`` for the same people and range, as
	stored and with every draft in place. Only days a drafted task is booked on count, a conflict
	already there before does not, and a double booking between two other tasks is not the drafts'
	doing (the same rules as ``engine._preview``, for many tasks at once). ``kinds`` are the booking
	kinds the drafts are (v1.601.0: the Maintenance Planner passes ``("visit",)``).
	"""
	names = set(names or ())
	kinds = tuple(kinds or ())
	out = {}
	for resource, per_day in (after_days or {}).items():
		for day, cell in sorted((per_day or {}).items()):
			bookings = cell.get("bookings") or []
			if not any(b.get("ref") in names and b.get("kind") in kinds for b in bookings):
				continue
			known = set((((before_days or {}).get(resource) or {}).get(day) or {}).get("conflicts") or [])
			for conflict in cell.get("conflicts") or []:
				if conflict in known:
					continue
				if conflict.startswith("Double-booked") and not any(
					f"({name}," in conflict or f", {name})" in conflict for name in names
				):
					continue
				out.setdefault((labels or {}).get(resource, resource), []).append(f"{day}: {conflict}")
	return out


def maps_link(address=None, lat=None, lng=None):
	"""A Google Maps search link for an address (else the point), or None. Tapping it on a phone
	opens the Maps app at the site."""
	from urllib.parse import quote_plus

	if address and str(address).strip():
		query = " ".join(str(address).split())
	elif lat not in (None, "") and lng not in (None, ""):
		query = f"{lat},{lng}"
	else:
		return None
	return MAPS_SEARCH + quote_plus(query)


def crewmates(days, labels, crews=None, visit_people=None):
	"""``{(kind, ref): [names]}``: who is on each booking, from everything computed.

	From the day cells (everyone computed who is booked on it), the tasks' resolved crews (the
	people not computed, too) and the visits' technician and crew (``visit_people``). The caller
	leaves the person themselves out.
	"""
	out = {}

	def add(key, name):
		if name and name not in out.setdefault(key, []):
			out[key].append(name)

	for resource, per_day in (days or {}).items():
		for cell in (per_day or {}).values():
			for booking in cell.get("bookings") or []:
				if booking.get("kind") in routing.STOP_KINDS and booking.get("ref"):
					add((booking["kind"], booking["ref"]), (labels or {}).get(resource) or resource)
	for task, crew in (crews or {}).items():
		for member in crew or []:
			name = member.get("label") or (labels or {}).get(member.get("resource")) or member.get("resource")
			add(("task", task), name)
			add(("rental", task), name)
	for ref, names in (visit_people or {}).items():
		for name in names or []:
			add(("visit", ref), name)
	return out


def day_entry(person, day, cell, route, settings, details, titles, mates, notes):
	"""One person's day for My week, the crew sheet and the 6 AM digest.

	The stops come from :func:`route_payload`, so they are in the order the route drives them, with
	the arrival times the route view shows; a slotted stop shows its slot instead. Each carries the
	site, its address and a Maps link, the crewmates and the hours.
	"""
	cell = cell or {}
	payload = route_payload(person, day, cell, route, settings, details, titles, {}, None)
	me = person.get("label")
	items = []
	for stop in payload["stops"]:
		slot = stop.get("slot")
		key = (stop.get("kind"), stop.get("ref"))
		items.append(
			{
				"kind": stop.get("kind"),
				"ref": stop.get("ref"),
				"label": stop.get("label"),
				"project": stop.get("project"),
				"project_title": stop.get("project_title"),
				"time": (slot[0] if slot else stop.get("arrive")) or None,
				"slot": slot,
				"arrive": stop.get("arrive"),
				"address": stop.get("address"),
				"maps_url": maps_link(stop.get("address"), stop.get("lat"), stop.get("lng")),
				"crew": [name for name in (mates or {}).get(key) or [] if name != me],
				"hours": stop.get("hours"),
				"notes": (notes or {}).get(stop.get("ref"))
				if stop.get("kind") in ("task", "rental")
				else None,
			}
		)
	return {
		"date": str(day),
		"off": cell.get("off"),
		"capacity": cell.get("capacity"),
		"booked": cell.get("booked"),
		"free": cell.get("free"),
		"travel": payload.get("travel"),
		"conflicts": list(cell.get("conflicts") or []),
		"drive_minutes": payload.get("drive_minutes"),
		"items": items,
	}


# ---------------------------------------------------------------------- Phase 3B: drafts


def _draft_rows(user=None):
	"""``(rows, duplicates)``: the caller's Draft rows, one per task (the newest wins), oldest
	first, and any older duplicate a racing double-save left behind.

	Task rows (``task`` set) and, since v1.603.0, the caller's **New task** rows (``kind`` =
	``New task``, no ``task``: a task that does not exist yet, see :func:`load_spec`), which come
	after the task rows in the order they were drafted. Since v1.601.0 the same doctype also holds
	the Maintenance Planner's visit drafts (``visit`` set, ``api/maintenance_drafts.py``), which
	this planner neither shows, publishes nor discards (that planner's own reader asks for rows
	with a ``visit``, so it never sees a New task row either). Only a New task row has a ``kind``
	and a ``project`` in what comes back.

	P3: the other schedulers' rows on a project whose schedule is still **Draft** come back too,
	marked ``"shared": True`` (:func:`_shared_draft_rows`), so a draft schedule is the project's and
	not its author's. Two people's rows for one task are one task here, the newest winning, as two of
	one person's always were; the next edit discards the older (:func:`_write_draft`)."""
	owner = user or frappe.session.user
	rows = frappe.get_all(
		DRAFT_DOCTYPE,
		filters={"owner": owner, "status": DRAFT, "task": ["is", "set"]},
		fields=["name", "task", "subject", "payload", "base_modified", "modified", "creation"],
		order_by="creation asc",
		limit_page_length=DRAFT_LIMIT,
	)
	shared_tasks, shared_new = _shared_draft_rows(owner)
	if shared_tasks:
		rows = sorted(list(rows) + shared_tasks, key=lambda row: str(row.get("creation") or ""))
	latest = {}
	for row in rows:
		known = latest.get(row.get("task"))
		if known is None or str(row.get("modified")) >= str(known.get("modified")):
			latest[row.get("task")] = row
	keep = [latest[task] for task in dict.fromkeys(row.get("task") for row in rows)]
	kept = {row.get("name") for row in keep}
	duplicates = [row for row in rows if row.get("name") not in kept]
	if _has_kind_column():
		news = frappe.get_all(
			DRAFT_DOCTYPE,
			filters={"owner": owner, "status": DRAFT, "kind": NEW_TASK},
			fields=["name", "kind", "project", "subject", "payload", "base_modified", "modified", "creation"],
			order_by="creation asc",
			limit_page_length=DRAFT_LIMIT,
		)
		if shared_new:
			news = sorted(list(news) + shared_new, key=lambda row: str(row.get("creation") or ""))
		keep = keep + news
	return keep, duplicates


def _has_kind_column():
	"""Whether Planner Draft Change has its ``kind`` column yet (v1.603.0): a request served between
	the new code and ``bench migrate`` must not ask for a column that is not there."""
	try:
		return bool(frappe.db.has_column(DRAFT_DOCTYPE, "kind"))
	except Exception:
		return False


def _draft_edit(
	doc,
	start=None,
	end=None,
	expected_time=None,
	crew_size=None,
	crew=None,
	credentials=None,
	tentative=None,
	equipment=None,
):
	"""The edit half of :func:`_apply`, with no conflict check and no save. Keep the two in step:
	``tests/test_planner_phase3b.py`` runs both on the same change and compares the result."""
	before_crew = _current_crew(doc)
	_move(doc, start, end)
	if expected_time is not None:
		hours = flt(expected_time)
		if hours < 0:
			frappe.throw(_("Expected hours cannot be negative."))
		doc.expected_time = hours
	if crew_size is not None:
		doc.custom_crew_size = max(cint(crew_size), 0)
	if crew is not None:
		_set_crew(doc, crew, before_crew)
	if credentials is not None:
		doc.set(
			"custom_required_credentials",
			[
				{"credential_type": c if isinstance(c, str) else (c or {}).get("credential_type")}
				for c in credentials
				if (c if isinstance(c, str) else (c or {}).get("credential_type"))
			],
		)
	if tentative is not None:
		# Phase 3A's pencil flag. On a site without the field this only sets an attribute on a doc
		# that is never saved here.
		doc.set("custom_tentative", 1 if cint(tentative) else 0)
	if equipment is not None:
		_set_equipment(doc, equipment)


def _quiet_message_log():
	"""``(log, mark)`` so a caught ``frappe.throw`` does not also pop up in the browser."""
	log = frappe.local.message_log if isinstance(getattr(frappe.local, "message_log", None), list) else None
	return log, (len(log) if log is not None else 0)


def _drafted_doc(row):
	"""``(doc, problem)``: the Task with ``row``'s draft applied in memory, or why it cannot be.

	Nothing is saved. ``problem`` is None for a draft that applies; otherwise a sentence for the
	planner (the task is gone, somebody else changed it since, or the change no longer fits).
	"""
	try:
		doc = frappe.get_doc("Task", row.get("task"))
	except Exception:
		return None, _("The task no longer exists.")
	if not same_moment(row.get("base_modified"), doc.modified):
		return doc, _("Changed by someone else since you drafted it.")
	log, mark = _quiet_message_log()
	try:
		_draft_edit(doc, **payload_kwargs(load_payload(row.get("payload"))))
	except Exception as exc:
		if log is not None:
			del log[mark:]
		return doc, _("Cannot be applied any more: {0}").format(frappe.utils.strip_html_tags(str(exc))[:300])
	return doc, None


def _draft_context(task, modified, drafts=None):
	"""Load a task for drafting: as a save would, then with the caller's draft so far applied.

	A Draft row whose task changed since it was drafted is not built on: the new draft starts from
	the task as it is now, and the planner is told (``reset``). A drafted new task
	(``draft-new:<row>``) is loaded from its Draft row instead (:func:`_new_context`). ``drafts``
	(P4) is :func:`_draft_rows` read once already, for a request that drafts many tasks.
	"""
	if is_draft_ref(task):
		return _new_context(task, modified)
	doc = _load(task, modified)
	rows, duplicates = drafts or _draft_rows()
	row = next((r for r in rows if r.get("task") == doc.name), None)
	stored = (_state(doc), _current_crew(doc))
	stored_rest = _draft_rest(doc)
	payload, reset = {}, False
	if row:
		if same_moment(row.get("base_modified"), doc.modified):
			payload = load_payload(row.get("payload"))
			_draft_edit(doc, **payload_kwargs(payload))
		else:
			reset = True
	return {
		"doc": doc,
		"row": row,
		"payload": payload,
		"stored": stored,
		"stored_rest": stored_rest,
		"reset": reset,
		"duplicates": [r for r in duplicates if r.get("task") == doc.name],
	}


def _draft_rest(doc):
	"""What a draft can change that ``schedule_state`` does not see: crew size, qualifications,
	the lead flag and the pencil flag."""
	return (
		cint(doc.get("custom_crew_size")),
		sorted(row.get("credential_type") or "" for row in (doc.get("custom_required_credentials") or [])),
		tuple(m.get("resource") for m in _current_crew(doc) if m.get("is_lead")),
		cint(doc.get("custom_tentative")),
	)


def _store_draft(
	context,
	start=None,
	end=None,
	expected_time=None,
	crew_size=None,
	crew=None,
	credentials=None,
	tentative=None,
	equipment=None,
	check=True,
):
	"""Apply one change to a drafted task in memory and keep it on the caller's Draft row.

	Returns the shape a live save does, plus ``"drafted": True``. ``conflicts`` are the ones the
	draft would create against the task as stored, as information: drafting never needs a reason.
	They also come back as ``warnings`` so the page shows them without asking anything.

	``check=False`` (P4, a follower drafted with the task it follows): no check of its own and no
	card; the caller checks the lot together (:func:`_draft_checks`).
	"""
	doc = context["doc"]
	stored_state, stored_crew = context["stored"]
	_draft_edit(doc, start, end, expected_time, crew_size, crew, credentials, tentative, equipment)
	if context.get("new"):
		return _store_new_edit(context, doc)
	after_state, after_crew = _state(doc), _current_crew(doc)

	recorded = {"start": start, "end": end}
	if expected_time is not None:
		recorded["expected_time"] = flt(expected_time)
	if crew_size is not None:
		recorded["crew_size"] = max(cint(crew_size), 0)
	if crew is not None:
		recorded["crew"] = crew_payload(after_crew)
	if credentials is not None:
		recorded["credentials"] = [
			row.get("credential_type") for row in (doc.get("custom_required_credentials") or [])
		]
	if tentative is not None:
		recorded["tentative"] = 1 if cint(tentative) else 0
	if equipment is not None:
		recorded["equipment"] = equipment_payload(doc.get("custom_equipment"))
	payload = merge_payload(context["payload"], recorded, engine.task_span(after_state))

	conflicts = {}
	moved = schedule_state(stored_state, stored_crew) != schedule_state(after_state, after_crew)
	if moved and check:
		before = engine.preview_conflicts(stored_state, stored_crew) if engine.task_span(stored_state) else {}
		conflicts = conflict_delta(before, engine.preview_conflicts(after_state, after_crew))
	# Drafted back to exactly what is stored (an Undo, a drag there and back): no draft is left.
	unchanged = not moved and context.get("stored_rest") == _draft_rest(doc)

	_write_draft(context, doc, payload, discard=unchanged)
	warnings = []
	if context.get("reset"):
		warnings.append(
			_(
				"Your earlier draft of this task was replaced: someone else changed the task since you drafted it."
			)
		)
	# v1.742.0: what ERPNext's own validation will refuse at Publish, said now (a draft is not saved).
	# ERPNext 16.50.0 judges every date on every save, so a crew-only draft is judged too.
	refused = erpnext_date_lines(doc) if check and not unchanged else []
	if refused:
		conflicts = dict(conflicts, **{ERPNEXT_KEY: refused})
	for label, messages in conflicts.items():
		warnings.append(_("Not published yet. {0}: {1}").format(label, ", ".join(messages)))
	if not check:
		return {"drafted": True, "name": doc.name, "modified": str(doc.modified), "warnings": warnings}
	card = _card(doc)
	card["drafted"] = not unchanged
	return {
		"drafted": True,
		"name": doc.name,
		"modified": str(doc.modified),
		"warnings": warnings,
		"conflicts": conflicts,
		"card": card,
	}


def _write_draft(context, doc, payload, discard=False):
	"""Insert or update the caller's one Draft row for the task (permission-checked). With
	``discard`` the row, if any, is marked Discarded instead and nothing is inserted."""
	text = json.dumps(payload, sort_keys=True, default=str)
	row = context.get("row")
	if discard:
		if row:
			draft = frappe.get_doc(DRAFT_DOCTYPE, row.get("name"))
			draft.status = DISCARDED
			_save_draft_row(draft)
	elif row:
		draft = frappe.get_doc(DRAFT_DOCTYPE, row.get("name"))
		draft.payload = text
		draft.base_modified = doc.modified
		_save_draft_row(draft)
	else:
		frappe.get_doc(
			{
				"doctype": DRAFT_DOCTYPE,
				"task": doc.name,
				"status": DRAFT,
				"payload": text,
				"base_modified": doc.modified,
			}
		).insert()
	for duplicate in context.get("duplicates") or []:
		frappe.db.set_value(DRAFT_DOCTYPE, duplicate.get("name"), "status", DISCARDED)


def _draft_overlay():
	"""The caller's drafts as the engine takes them: ``exclude`` (drafted task names), ``extra``
	(``(state, crew)`` as drafted), ``drafted`` (per task, what the card must show) and ``stale``
	(drafts that cannot be shown: the task changed since, or is gone).

	v1.603.0: a drafted **new task** is in ``extra`` and ``drafted`` under its ``draft-new:`` name and
	never in ``exclude`` (there is no stored task to hide), so the week's free hours and conflicts
	count it; a drafted new **phase** has no days and no card, and is listed in ``phases`` so the
	count of unpublished changes is the count of Draft rows."""
	rows, _duplicates = _draft_rows()
	overlay = {"exclude": set(), "extra": [], "drafted": {}, "stale": [], "phases": [], "projects": {}}
	docs, by, stale = [], {}, []
	for row in rows:
		if is_new_row(row):
			continue
		doc, problem = _drafted_doc(row)
		if problem:
			overlay["stale"].append(
				{"task": row.get("task"), "subject": row.get("subject") or row.get("task"), "reason": problem}
			)
			stale.append(row)
			continue
		docs.append(doc)
		by[doc.name] = row
	# An out-of-date draft still counts on its project, so the project's line stays on the strip with
	# its Discard (one read, and only when there is one).
	if stale:
		owners = _row_projects(stale)
		_count_projects(overlay, [(owners.get(row.get("task")), row) for row in stale])
	news = _overlay_new_tasks(overlay, [row for row in rows if is_new_row(row)])
	_count_projects(overlay, [(doc.get("project"), by[doc.name]) for doc in docs])
	_count_projects(overlay, [(row.get("project"), row) for row in rows if is_new_row(row)])
	by.update({draft_ref(row.get("name")): row for row in rows if is_new_row(row)})
	titles = _project_titles(doc.get("project") for doc in docs + [doc for doc, _spec in news])
	for doc in docs:
		state = _state(doc)
		state["project_title"] = titles.get(doc.get("project")) if doc.get("project") else None
		overlay["exclude"].add(doc.name)
		overlay["extra"].append((state, _current_crew(doc)))
		overlay["drafted"][doc.name] = {
			"credentials": [
				row.get("credential_type") for row in (doc.get("custom_required_credentials") or [])
			],
			"by": _shared_by(by[doc.name]),
		}
	for doc, spec in news:
		state = _state(doc)
		state["project_title"] = titles.get(doc.get("project")) if doc.get("project") else None
		overlay["extra"].append((state, _current_crew(doc)))
		overlay["drafted"][doc.name] = {
			"credentials": [
				row.get("credential_type") for row in (doc.get("custom_required_credentials") or [])
			],
			"new": True,
			"depends_on": spec_waits(spec),
			"by": _shared_by(by.get(doc.name) or {}),
			# P5: the group it is filed under, which the Lookahead reads its phase from (no Task row yet).
			"parent_task": doc.get("parent_task") or None,
		}
	return overlay


def _shared_by(row):
	"""Who drafted a shared row (another scheduler's, on a Draft project), or None for the caller's own."""
	return row.get("owner") if row.get("shared") else None


def _count_projects(overlay, entries):
	"""P4: ``overlay["projects"]`` = ``{project: {"count", "shared"}}``, the Draft rows per project
	(``shared``: how many are other schedulers'), so the page can offer each project's Publish."""
	for project, row in entries:
		if not project:
			continue
		entry = overlay["projects"].setdefault(project, {"count": 0, "shared": 0})
		entry["count"] += 1
		if row.get("shared"):
			entry["shared"] += 1


def _with_drafts(result, overlay, start, end):
	"""``get_planner``'s answer with the drafts marked. A drafted card carries ``"drafted": True``
	and its drafted qualifications; a draft moved out of the range leaves it; an undated draft stays
	in the Unscheduled tray (as drafted) and a dated one leaves the tray. ``drafts`` counts them."""
	drafted = overlay["drafted"]
	tasks, tray = [], []
	for card in result["tasks"]:
		if card["name"] in drafted:
			card["drafted"] = True
			card["credentials"] = list(drafted[card["name"]]["credentials"])
			if drafted[card["name"]].get("by"):
				# P3/P4: another scheduler's draft of a Draft project's task, shown to everyone.
				card["drafted_by"] = drafted[card["name"]]["by"]
			if drafted[card["name"]].get("new"):
				# v1.603.0: a task that does not exist yet. Its predecessors, not read from the database.
				card["new_task"] = True
				card["depends_on"] = list(drafted[card["name"]].get("depends_on") or [])
				card["parent_task"] = drafted[card["name"]].get("parent_task")
			if not card.get("start"):
				tray.append(card)
				continue
			if (card.get("end") or card["start"]) < str(start) or card["start"] > str(end):
				continue
		tasks.append(card)
	visible = {card["name"] for card in tasks}
	result["tasks"] = tasks
	result["unscheduled"] = [card for card in result["unscheduled"] if card["name"] not in drafted] + tray
	result["needs_crew"] = [name for name in result["needs_crew"] if name in visible or name not in drafted]
	result["drafts"] = drafts_block(overlay)
	return result


def drafts_block(overlay):
	"""The ``drafts`` an answer carries for the page's strip and Publish…: how many unpublished changes,
	which tasks, the drafted phases, the stale drafts and the count per project. ``get_planner`` and the
	Gantt tab's ``planner_gantt.get_project_gantt`` both answer with it."""
	drafted = overlay["drafted"]
	return {
		"count": len(drafted) + len(overlay.get("phases") or []) + len(overlay["stale"]),
		"tasks": sorted(drafted),
		"phases": list(overlay.get("phases") or []),
		"stale": overlay["stale"],
		"projects": overlay.get("projects") or {},
	}


def _publish_plan(row):
	"""``(plan, problem)`` for one Draft row: the task before and after, and its save arguments."""
	doc, problem = _drafted_doc(row)
	if problem:
		return None, problem
	if not frappe.has_permission("Task", "write", doc=doc):
		return None, _("You cannot edit this task.")
	stored = frappe.get_doc("Task", doc.name)
	return {
		"row": row,
		"name": doc.name,
		"subject": doc.get("subject") or doc.name,
		"kwargs": payload_kwargs(load_payload(row.get("payload"))),
		"before": (_state(stored), _current_crew(stored)),
		"after": (_state(doc), _current_crew(doc)),
		"parent": stored.get("parent_task") or None,  # v1.742.0, for _publish_order
	}, None


def _batch_check(plans):
	""":func:`batch_conflicts` for a publish: the week as stored against the week with every
	draft in place, for everyone on any of the drafted tasks before or after."""
	names = [plan["name"] for plan in plans]
	pairs = [(plan["before"], plan["after"]) for plan in plans]
	resources, first, last = set(), None, None
	for plan in plans:
		# A drafted new task has no "before": it is not stored anywhere yet.
		for state, crew in [side for side in (plan["before"], plan["after"]) if side]:
			span = engine.task_span(state)
			if span:
				first = span[0] if first is None else min(first, span[0])
				last = span[1] if last is None else max(last, span[1])
			resources.update(m.get("resource") for m in crew or [] if m.get("resource"))
	# A crewless draft can still clash over a vehicle (Phase 4), so no people is no reason to stop.
	if first is None or not (resources or any(after[0].get("equipment") for _b, after in pairs)):
		return {}
	people = sorted(resources)
	before = engine._compute(first, last, people, equipment=True)
	after = engine._compute(
		first, last, people, exclude=set(names), extra=[plan["after"] for plan in plans], equipment=True
	)
	labels = {r["name"]: r["label"] for r in after["resources"]}
	out = batch_conflicts(before["days"], after["days"], names, labels)
	# Phase 4: the drafted tasks' vehicle and asset clashes that were not there as stored.
	known = {line for lines in (before.get("equipment_conflicts") or {}).values() for line in lines}
	for name in sorted(names):
		for line in (after.get("equipment_conflicts") or {}).get(name) or []:
			if line not in known and line not in out.setdefault(engine.EQUIPMENT_KEY, []):
				out[engine.EQUIPMENT_KEY].append(line)
	if not out.get(engine.EQUIPMENT_KEY):
		out.pop(engine.EQUIPMENT_KEY, None)
	return out


def _publish_one(plan, reason, since=None):
	"""Save one draft through ``_apply``. ``("saved", result)``, ``("wait", None)`` when it asks
	for a reason, or ``("failed", sentence)``, with its own savepoint so a refusal undoes only it.

	``since`` (P4): when this publish began. A task saved after that was saved by this publish,
	by ERPNext's own ``reschedule_dependent_tasks`` from a task published before it (a drafted
	follower that still overlaps it), not by someone else: the push is undone (the task back on the
	days it had when drafted, ``plan["before"]``) and its draft applied, so its own checks compare
	the draft with what was drafted from, not with the push."""
	log, mark = _quiet_message_log()
	frappe.db.savepoint("planner_publish")
	try:
		doc = frappe.get_doc("Task", plan["name"])
		if not same_moment(plan["row"].get("base_modified"), doc.modified):
			if not _saved_since(doc.modified, since):
				return "failed", _("Changed by someone else since you drafted it.")
			doc.update({field: plan["before"][0].get(field) for field in DATE_FIELDS})
		result = _apply(doc, reason=reason, **plan["kwargs"])
	except Exception as exc:
		frappe.db.rollback(save_point="planner_publish")
		if log is not None:
			del log[mark:]
		return "failed", _("Not saved: {0}").format(frappe.utils.strip_html_tags(str(exc))[:300])
	if result.get("needs_reason"):
		return "wait", None
	return "saved", result


def _saved_since(modified, since):
	"""Whether ``modified`` is at or after ``since`` (both site-local, as Frappe stamps them)."""
	if since is None:
		return False
	try:
		return engine._as_datetime(modified) >= engine._as_datetime(since)
	except (TypeError, ValueError):
		return False


def _publish_order(plans):
	"""The plans furthest first, by the last day each is drafted to: a drafted follower is then saved
	before the task it follows, so ERPNext's own push finds it already out of the way (P4), for later
	moves and earlier ones alike. A task that waits on one not saved yet retries (``_apply_plans``).

	v1.742.0: on the same last day a parent task goes before the tasks filed under it. ERPNext checks
	a child's end against its parent's end as stored, so a child drafted to end with its parent, both
	later than the parent ends now, was saved first and refused."""
	parents = {plan["name"]: plan.get("parent") for plan in plans}

	def depth(name):
		seen, count = {name}, 0
		while parents.get(name) in parents and parents[name] not in seen:
			name = parents[name]
			seen.add(name)
			count += 1
		return count

	def key(plan):
		span = engine.task_span(plan["after"][0]) if plan.get("after") else None
		return (str(span[1]) if span else "", -depth(plan["name"]))

	return sorted(plans, key=key, reverse=True)


def _settle_plans(saved):
	"""After a publish, put back on its drafted dates any published task ERPNext's own reschedule
	pushed after it was saved (one that already overlapped the task it follows), nearest first."""

	def first_day(plan):
		span = engine.task_span(plan["after"][0])
		return str(span[0]) if span else ""

	for plan in sorted(saved, key=first_day):
		result = plan.get("result") or {}
		stored = frappe.db.get_value("Task", plan["name"], "modified")
		if stored is None or same_moment(stored, result.get("modified")):
			continue
		frappe.db.savepoint("planner_settle")
		try:
			doc = frappe.get_doc("Task", plan["name"])
			doc.update({field: plan["after"][0].get(field) for field in DATE_FIELDS})
			_save(doc)
		except Exception:
			# It stays where ERPNext's push put it; everything else published.
			frappe.db.rollback(save_point="planner_settle")
			frappe.log_error(
				title="Project Planner: a published task could not be put back on its drafted days",
				message=frappe.get_traceback(),
			)
			continue
		result["modified"] = str(doc.modified)


def _apply_plans(plans, reason):
	"""Save every plan. A task that asks for a reason only because the batch is half saved is
	retried after the rest; one still asking on the third pass is saved with the fallback reason
	(the batch check already passed, or the planner gave a reason for all of it).

	P4: furthest first (:func:`_publish_order`); a push by ERPNext's own reschedule during this
	publish is not "changed by someone else" (``since``); and a push after a task was saved is put
	back (:func:`_settle_plans`). A drafted chain publishes on its drafted days."""
	saved, failed, pending = [], [], _publish_order(plans)
	since = frappe.utils.now_datetime()
	passes = (reason or None, reason or None, reason or _(PUBLISH_FALLBACK_REASON))
	frappe.flags.planner_publishing = True
	try:
		for pass_reason in passes:
			waiting = []
			for plan in pending:
				status, value = _publish_one(plan, pass_reason, since)
				if status == "saved":
					plan["result"] = value
					saved.append(plan)
				elif status == "wait":
					waiting.append(plan)
				else:
					failed.append({"task": plan["name"], "subject": plan["subject"], "reason": value})
			pending = waiting
			if not pending:
				break
		_settle_plans(saved)
	finally:
		frappe.flags.planner_publishing = False
	for plan in pending:
		failed.append({"task": plan["name"], "subject": plan["subject"], "reason": _("Not saved.")})
	return saved, failed


def _notify_publish(saved):
	"""One notice per person whose bookings moved (``planner_notices.send_publish_notices``)."""
	from erpnext_enhancements.project_enhancements import planner_notices as notices

	# A new task with no days (and a new phase, which has none) has nobody to tell yet.
	saved = [
		plan
		for plan in saved
		if plan.get("before") or (plan.get("after") and engine.task_span(plan["after"][0]))
	]
	resources = {
		member.get("resource")
		for plan in saved
		for _state_, crew in [side for side in (plan["before"], plan["after"]) if side]
		for member in crew or []
	}
	users = {name: row.get("user") for name, row in _resources(resources).items()}

	def snap(state, crew):
		people = [(users.get(m.get("resource")), m.get("hours")) for m in crew or []]
		return notices.snapshot(state, [u for u, _h in people], {u: h for u, h in people if u})

	window = notices.alert_window() if notices.setting("change_alerts") else None
	out = {}
	for plan in saved:
		# A drafted new task is new to everyone on it ("You're on X: Thu Oct 15").
		before = snap(*plan["before"]) if plan.get("before") else None
		after = snap(*plan["after"])
		urgent = notices.change_lines(before, after, window, long=True) if window else {}
		for user, entries in notices.change_lines(before, after).items():
			notice = out.setdefault(user, {"lines": [], "urgent": [], "task": plan["name"], "day": None})
			notice["lines"].extend(entries)
			notice["urgent"].extend(urgent.get(user) or [])
			days = [e["day"] for e in notice["lines"] if e.get("day")]
			notice["day"] = min(days) if days else None
	out.pop(frappe.session.user, None)
	return notices.send_publish_notices(out, frappe.session.user) if out else 0


@frappe.whitelist(methods=["POST"])
def publish_drafts(reason=None, project=None):
	"""Publish every one of the caller's drafts, all or nothing on conflicts.

	``project`` (P3): only the drafts of that project's tasks and drafted new tasks, the caller's
	and, while the project's schedule is Draft, everyone else's too (:func:`_shared_draft_rows`).
	Without it, the caller's own drafts only, exactly as before: the board-wide draft mode never
	publishes somebody else's work.

	* A draft whose task changed since it was drafted (or is gone, or no longer applies) is
	  **skipped** and listed in ``skipped``; its row stays a Draft for the planner to redo or discard.
	* When the drafts together create conflicts and no ``reason`` came, nothing is saved:
	  ``{"needs_reason": True, "conflicts": {person: [..]}, "skipped": [..], "count": n}``.
	* Otherwise every draft is saved through ``_apply`` (the same path as ``save_task``), its row
	  marked Published, and each person whose days moved gets one notice.

	**New tasks (v1.603.0).** The caller's New task rows are published in the same request: their
	days and crews join the Change rows in the one conflict check (so a new task that overbooks
	someone, alone or together with the moves, asks for the one reason), then each is created through
	the code path the live quick add, duplicate and build out use (:func:`task_from_spec` and
	:func:`_insert_doc`): the new phases first, then the tasks, each after what it waits on, with
	``draft-new:`` names mapped to the Tasks they became. Each is created in its own savepoint, so one
	that ERPNext refuses is reported in ``failed`` and stays a Draft, never half created, and never
	stops the others (a task that waits on it is reported too, since it cannot be created without it).
	Published rows record ``created_task``. Changes to existing tasks behave exactly as before.

	Returns ``{"published": [{task, subject}], "skipped": [..], "failed": [..], "notified": n,
	"conflicts": {..}}``; ``failed`` lists a task ERPNext refused (its own validation), which never
	stops the others. A published new task has ``"new": True`` and the name of the Task created.
	"""
	_require_planner()
	reason = (given(reason) or "").strip()
	rows, duplicates = _draft_rows()
	project = given(project)
	plans, news, skipped = [], [], _superseded(rows, duplicates) if not project else []
	rows = _rows_in_scope(rows, project)
	valid = _valid_projects([row for row in rows if is_new_row(row)])
	live = {draft_ref(row.get("name")) for row in rows if is_new_row(row)}
	for row in rows:
		if is_new_row(row):
			plan, problem = _publish_new_plan(row, valid, live)
			key = draft_ref(row.get("name"))
		else:
			plan, problem = _publish_plan(row)
			key = row.get("task")
		if problem:
			skipped.append({"task": key, "subject": row.get("subject") or key, "reason": problem})
		elif is_new_row(row):
			news.append(plan)
		else:
			plans.append(plan)
	if not plans and not news:
		return {"published": [], "skipped": skipped, "failed": [], "notified": 0, "conflicts": {}}

	checked = plans + [plan for plan in news if plan.get("after")]
	conflicts = _name_new_tasks(_batch_check(checked), news) if checked else {}
	if conflicts and not reason:
		return {
			"needs_reason": True,
			"conflicts": conflicts,
			"skipped": skipped,
			"count": len(plans) + len(news),
		}

	saved, failed = _apply_plans(plans, reason) if plans else ([], [])
	created, failed_new = _create_new_tasks(news, reason, conflicts) if news else ([], [])
	failed = failed + failed_new
	now = frappe.utils.now_datetime()
	for plan in saved + created:
		draft = frappe.get_doc(DRAFT_DOCTYPE, plan["row"].get("name"))
		draft.status = PUBLISHED
		draft.published_on = now
		draft.reason = reason or None
		if plan.get("new"):
			draft.created_task = plan["name"]
		_save_draft_row(draft)
	notified = _notify_publish(saved + created) if (saved or created) else 0
	return {
		"published": [
			dict(
				{"task": plan["name"], "subject": plan["subject"]},
				**({"new": True} if plan.get("new") else {}),
			)
			for plan in saved + created
		],
		"skipped": skipped,
		"failed": failed,
		"notified": notified,
		"conflicts": conflicts,
	}


@frappe.whitelist(methods=["POST"])
def discard_drafts(tasks=None, project=None):
	"""Discard the caller's drafts: all of them, or only those for ``tasks`` (a JSON list; a drafted
	new task is named ``draft-new:<row>``, as its card is). The rows are marked Discarded, not
	deleted. Returns ``{"discarded": n}``.

	``project`` (P3): only that project's drafts, the shared ones of a Draft project included, as
	:func:`publish_drafts` takes them. ``tasks`` may name a shared draft too (the card says whose
	it is not); without ``tasks`` or ``project``, only the caller's own rows, as before."""
	_require_planner()
	wanted = parse_list(given(tasks))
	project = given(project)
	rows, duplicates = _draft_rows()
	rows = rows + duplicates
	if project or wanted is None:
		rows = _rows_in_scope(rows, project)
	count = 0
	for row in rows:
		key = draft_ref(row.get("name")) if is_new_row(row) else row.get("task")
		if wanted is not None and key not in wanted:
			continue
		draft = frappe.get_doc(DRAFT_DOCTYPE, row.get("name"))
		draft.status = DISCARDED
		_save_draft_row(draft)
		count += 1
	return {"discarded": count}


# ====================================================================== T2: new tasks in drafts
#
# v1.603.0. The operations manager, 2026-10-12: "build out a whole new schedule as a draft and publish it once".
# Publishing is also the moment work reaches Google Calendar (the sync reads saved Tasks only), so a
# drafted new task must NEVER be a Task before Publish. What this block keeps to:
#
# * **A drafted new task is one Planner Draft Change row** (``kind`` = ``New task``, no ``task``,
#   no ``visit``, its ``project``) whose ``payload`` is a *spec*: the Task it will become, as plain
#   data (:func:`load_spec`). The planner calls this ``draft-new:<row name>`` (:func:`draft_ref`)
#   everywhere a task name goes, and never a real Task name, so nothing that reads Tasks can ever
#   find one, and a ``draft-new:`` name sent to a live call is simply "not a task".
# * **One code path creates a Task**: :func:`task_from_spec` builds the unsaved document and
#   :func:`_insert_doc` inserts it. The live quick add, duplicate and build out (api/planner_actions)
#   build their documents from the same spec, and Publish builds them from the stored one, so a task
#   published from a draft is exactly the task the live call would have made.
# * **References between new tasks are draft-side names** in the spec (``parent_task``, a
#   ``depends_on`` row), mapped to the real names as Publish creates them: phases first, then the
#   tasks, each after what it waits on (:func:`new_task_order`).
# * **Editing a drafted new task** (a drag, a resize, a crew change) goes through the same
#   ``save_task``/``add_crew``/``swap_crew`` draft path as any task, and rewrites its spec
#   (:func:`_store_new_edit`); it is never a Task save.

#: The Task fields a drafted new task may carry. Nothing else in a stored spec is applied, and its
#: ``status`` is always Open and its ``doctype`` always Task (:func:`task_from_spec`).
SPEC_VALUE_KEYS = (
	"subject",
	"project",
	"is_group",
	"parent_task",
	"expected_time",
	"exp_start_date",
	"exp_end_date",
	"custom_start_datetime",
	"custom_end_datetime",
	"custom_tentative",
	"custom_crew_size",
	"custom_outdoor",
	"custom_customer_visit",
	"custom_locationaddress_of_task",
	"description",
	"color",
)
#: What a planner edit (dates, hours, crew size, pencil) can change in a spec's ``values``.
SPEC_EDIT_KEYS = (
	"exp_start_date",
	"exp_end_date",
	"custom_start_datetime",
	"custom_end_datetime",
	"expected_time",
	"custom_crew_size",
	"custom_tentative",
)


def is_draft_ref(value):
	"""Whether ``value`` is the name of a drafted new task (``draft-new:<Draft row>``)."""
	return isinstance(value, str) and value.startswith(DRAFT_REF) and len(value) > len(DRAFT_REF)


def draft_ref(row_name):
	"""The name a drafted new task goes by: ``draft-new:`` and its Draft row's name."""
	return f"{DRAFT_REF}{row_name}"


def is_new_row(row):
	"""Whether a Planner Draft Change row is a drafted new task (and not a change of one)."""
	return (row or {}).get("kind") == NEW_TASK


def load_spec(text):
	"""A New task row's payload as a spec: ``{"op", "values", "crew", "keep_crew", "credentials",
	"equipment", "depends_on", "source", "row"}``, known keys only; anything unreadable is a blank
	spec (which :func:`task_from_spec` then cannot turn into a task: no subject).

	* ``values``: the Task fields, :data:`SPEC_VALUE_KEYS` only.
	* ``crew``: ``[{"resource", "hours", "is_lead"}]``, or None for "leave the crew alone".
	* ``keep_crew``: resources that may stay on even if they are inactive now (a duplicate's source crew).
	* ``credentials`` and ``equipment``: what ``save_task`` takes, or None for "leave alone".
	* ``depends_on``: ``[{"task", "subject"}]``; ``task`` is a real task or another ``draft-new:`` name.
	* ``op``, ``source``, ``row``: where it came from (``quick_add``, ``duplicate`` of ``source``, or
	  ``build_out`` row ``row``), for people reading the row; nothing is decided from them.
	"""
	try:
		value = json.loads(text) if isinstance(text, str) else (text or {})
	except ValueError:
		value = {}
	if not isinstance(value, dict):
		value = {}
	raw = value.get("values") if isinstance(value.get("values"), dict) else {}
	crew = value.get("crew")
	credentials = value.get("credentials")
	equipment = value.get("equipment")
	return {
		"op": str(value.get("op") or ""),
		"values": {key: raw[key] for key in SPEC_VALUE_KEYS if key in raw},
		"crew": crew_payload(crew) if isinstance(crew, list) else None,
		"keep_crew": [str(name) for name in value.get("keep_crew") or [] if name],
		"credentials": [str(c) for c in credentials if c] if isinstance(credentials, list) else None,
		"equipment": [e for e in equipment if isinstance(e, dict)] if isinstance(equipment, list) else None,
		"depends_on": [
			{"task": str(row.get("task")), "subject": row.get("subject")}
			for row in value.get("depends_on") or []
			if isinstance(row, dict) and row.get("task")
		],
		"source": value.get("source") or None,
		"row": value.get("row") if isinstance(value.get("row"), int) else None,
	}


def dump_spec(spec):
	"""A spec as the text a Draft row's payload holds."""
	return json.dumps(load_spec(spec), sort_keys=True, default=str)


def spec_refs(spec):
	"""The ``draft-new:`` names a spec points at: its phase and the tasks it waits on."""
	refs = {row["task"] for row in spec.get("depends_on") or [] if is_draft_ref(row.get("task"))}
	parent = (spec.get("values") or {}).get("parent_task")
	if is_draft_ref(parent):
		refs.add(parent)
	return refs


def spec_waits(spec):
	"""What a drafted card says it waits on: real tasks by name, drafted ones by their subject."""
	return [
		(row.get("subject") or row["task"]) if is_draft_ref(row["task"]) else row["task"]
		for row in spec.get("depends_on") or []
	]


def task_from_spec(spec, resolve=None, name=None):
	"""The unsaved Task a spec describes. THE one place a Task is built from a spec: the live quick
	add, duplicate and build out build theirs here, and Publish builds a drafted one here.

	``resolve`` maps a ``draft-new:`` name to the real Task (Publish, as it creates them; left alone
	the name stays, which is how a draft is read back for display). ``name`` is set on the document
	(a draft's own name, so a lookup by it finds no assignments, comments or timesheets). A crew that
	names an unknown person, or an inactive one who was not already on it, raises, as on a live add.
	"""
	resolve = resolve or (lambda ref: ref)
	values = dict(spec.get("values") or {})
	values["doctype"] = "Task"
	values["status"] = "Open"
	if values.get("parent_task"):
		values["parent_task"] = resolve(values["parent_task"])
	doc = frappe.get_doc(values)
	for row in spec.get("depends_on") or []:
		doc.append("depends_on", {"task": resolve(row.get("task")), "subject": row.get("subject")})
	if spec.get("crew") is not None:
		_set_crew(doc, spec["crew"], [{"resource": r} for r in spec.get("keep_crew") or []])
	if spec.get("credentials") is not None:
		doc.set("custom_required_credentials", [{"credential_type": c} for c in spec["credentials"]])
	if spec.get("equipment"):
		_set_equipment(doc, spec["equipment"])
	if name:
		doc.name = name
	return doc


def spec_from_doc(doc, spec):
	"""``spec`` with what a planner's edit changed on its in-memory document (dates, hours, crew
	size, pencil, crew, qualifications, equipment). What it waits on and where it came from stay."""
	values = dict(spec.get("values") or {})
	for key in SPEC_EDIT_KEYS:
		value = doc.get(key)
		values[key] = str(value) if isinstance(value, datetime.date) else value
	out = dict(spec, values=values)
	out["crew"] = crew_payload(_current_crew(doc))
	out["credentials"] = [
		row.get("credential_type")
		for row in (doc.get("custom_required_credentials") or [])
		if row.get("credential_type")
	]
	out["equipment"] = equipment_payload(doc.get("custom_equipment"))
	return out


def _insert_doc(doc):
	"""``doc.insert()`` as the caller; what it said through msgprint comes back as warnings. The one
	insert behind every new Task the planners make, drafted or live. The project's window is widened
	first, as for :func:`_save` (v1.742.0)."""
	log = _message_log()
	mark = len(log) if log is not None else 0
	project_window.widen_for_task(doc)
	doc.insert()
	return _take_messages(log, mark)


# ---------------------------------------------------------------------- T2: drafting a new task


def require_draft_room(count):
	"""Refuse a draft that would leave the caller with more Draft rows than the planner reads."""
	rows, _duplicates = _draft_rows()
	if sum(1 for row in rows if is_new_row(row)) + count > DRAFT_LIMIT:
		frappe.throw(
			_(
				"You already have too many unpublished new tasks ({0} at most). Publish or discard some first."
			).format(DRAFT_LIMIT),
			title=_("Too many drafts"),
		)


def require_change_room(tasks=()):
	"""Refuse drafting changes to ``tasks`` when the caller would hold more Draft rows of tasks than
	:func:`_draft_rows` reads (:data:`DRAFT_LIMIT`, oldest first): past it a row drops out of the
	overlay and of Publish without a word (v1.740.0, the Overdue tray's drafted Reschedule, which can
	draft 100 tasks and their followers at once). A task that already has one of the caller's rows
	adds none (a new draft merges into it). No ``tasks``: whether the caller is past it already."""
	mine = {"owner": frappe.session.user, "status": DRAFT}
	held = frappe.db.count(DRAFT_DOCTYPE, {**mine, "task": ["is", "set"]})
	tasks = list(dict.fromkeys(tasks or ()))
	if tasks:
		drafted = set(
			frappe.get_all(
				DRAFT_DOCTYPE, filters={**mine, "task": ["in", tasks]}, pluck="task", limit_page_length=0
			)
		)
		tasks = [name for name in tasks if name not in drafted]
	if held + len(tasks) > DRAFT_LIMIT:
		frappe.throw(
			_(
				"You already have too many unpublished changes ({0} at most). Publish or discard some first."
			).format(DRAFT_LIMIT),
			title=_("Too many drafts"),
		)


def insert_new_draft(spec):
	"""Keep a task that does not exist yet on the caller's Draft rows. Returns the inserted row.

	Nothing here makes a Task: it is one ``Planner Draft Change`` (permission-checked, as the caller).
	"""
	values = spec.get("values") or {}
	return frappe.get_doc(
		{
			"doctype": DRAFT_DOCTYPE,
			"kind": NEW_TASK,
			"project": values.get("project"),
			"subject": values.get("subject"),
			"status": DRAFT,
			"payload": dump_spec(spec),
		}
	).insert()


def _new_card(doc, spec):
	"""The card of a drafted new task, from its in-memory document (named ``draft-new:<row>``)."""
	card = _card(doc)
	card["drafted"] = True
	card["new_task"] = True
	card["depends_on"] = spec_waits(spec)
	card["modified"] = str(doc.get("modified"))
	# The phase it is filed under, for the Lookahead (P5): a draft has no Task row to read it from.
	card["parent_task"] = doc.get("parent_task") or None
	return card


def conflict_warnings(conflicts):
	"""Drafting never asks for a reason: the conflicts a draft would create come back as warnings."""
	return [
		_("Not published yet. {0}: {1}").format(label, ", ".join(messages))
		for label, messages in (conflicts or {}).items()
	]


def store_new_draft(spec, doc, conflicts=None):
	"""Draft a task that does not exist yet and answer as a live create does.

	``doc`` is the unsaved document :func:`task_from_spec` made (so every check a live call makes has
	been made on it already). Returns ``{"drafted": True, "name": "draft-new:<row>", "modified",
	"card", "warnings", "conflicts"}``: no Task, no assignment, nothing anyone else can see.
	"""
	require_draft_room(1)
	# v1.742.0: what ERPNext will refuse when Publish creates it, said now.
	refused = erpnext_date_lines(doc, new=True)
	conflicts = dict(conflicts or {}, **({ERPNEXT_KEY: refused} if refused else {}))
	row = insert_new_draft(spec)
	doc.name = draft_ref(row.get("name"))
	doc.modified = row.get("modified")
	return {
		"drafted": True,
		"name": doc.name,
		"modified": str(row.get("modified")),
		"warnings": conflict_warnings(conflicts),
		"conflicts": conflicts,
		"card": _new_card(doc, spec),
	}


def _new_drafted_doc(row):
	"""``(doc, problem, spec)``: the Task a New task row would make, in memory, or why it cannot."""
	ref = draft_ref(row.get("name"))
	spec = load_spec(row.get("payload"))
	if not (spec["values"].get("subject") and spec["values"].get("project")):
		return None, _("The drafted task is unreadable."), spec
	log, mark = _quiet_message_log()
	try:
		doc = task_from_spec(spec, name=ref)
	except Exception as exc:
		if log is not None:
			del log[mark:]
		return (
			None,
			_("Cannot be applied any more: {0}").format(frappe.utils.strip_html_tags(str(exc))[:300]),
			spec,
		)
	doc.modified = row.get("modified")
	return doc, None, spec


def _new_context(ref, modified):
	"""What :func:`_draft_context` returns for a drafted new task: its document built from its Draft
	row, with the lock on the row's ``modified`` (the page holds the one it was last told)."""
	_require_planner()
	rows, _duplicates = _draft_rows()
	row = next((r for r in rows if is_new_row(r) and draft_ref(r.get("name")) == ref), None)
	if row is None:
		frappe.throw(
			_("This drafted task is not in your drafts any more. Refresh and try again."),
			title=_("Task Out of Date"),
		)
	if not same_moment(row.get("modified"), modified):
		frappe.throw(
			_("This drafted task was changed since the planner loaded. Refresh and try again."),
			title=_("Task Out of Date"),
		)
	if not frappe.has_permission("Task", "create"):
		frappe.throw(_("You cannot create Tasks."), frappe.PermissionError)
	doc, problem, spec = _new_drafted_doc(row)
	if problem:
		frappe.throw(problem)
	return {
		"doc": doc,
		"row": row,
		"payload": {},
		"stored": (_state(doc), _current_crew(doc)),
		"stored_rest": _draft_rest(doc),
		"reset": False,
		"duplicates": [],
		"new": True,
		"spec": spec,
	}


def _store_new_edit(context, doc):
	"""The end of :func:`_store_draft` for a drafted new task: its spec rewritten from the edited
	document and kept on its Draft row. Same answer as a draft of any task."""
	stored_state, stored_crew = context["stored"]
	after_state, after_crew = _state(doc), _current_crew(doc)
	spec = spec_from_doc(doc, context["spec"])
	conflicts = {}
	if schedule_state(stored_state, stored_crew) != schedule_state(after_state, after_crew):
		before = engine.preview_conflicts(stored_state, stored_crew) if engine.task_span(stored_state) else {}
		conflicts = conflict_delta(before, engine.preview_conflicts(after_state, after_crew))
	refused = erpnext_date_lines(doc, new=True)
	if refused:
		conflicts[ERPNEXT_KEY] = refused
	draft = frappe.get_doc(DRAFT_DOCTYPE, context["row"].get("name"))
	draft.payload = dump_spec(spec)
	_save_draft_row(draft)
	doc.modified = draft.modified
	return {
		"drafted": True,
		"name": doc.name,
		"modified": str(draft.modified),
		"warnings": conflict_warnings(conflicts),
		"conflicts": conflicts,
		"card": _new_card(doc, spec),
	}


def _valid_projects(rows):
	"""Of the projects the New task ``rows`` name, the ones that are still customer jobs."""
	names = {row.get("project") for row in rows if row.get("project")}
	return engine.planner_projects(names) if names else set()


def _overlay_new_tasks(overlay, rows):
	"""``[(doc, spec)]`` for the New task rows the planner can draw as cards. A row that cannot be
	(its project is no longer a customer job, a person on it is gone, the phase or task it waits on
	was discarded) goes to ``overlay["stale"]``; a drafted phase has no card and goes to
	``overlay["phases"]``."""
	if not rows:
		return []
	live = {draft_ref(row.get("name")) for row in rows}
	valid = _valid_projects(rows)
	out = []
	for row in rows:
		ref = draft_ref(row.get("name"))
		label = row.get("subject") or ref
		doc, problem, spec = _new_drafted_doc(row)
		if not problem and row.get("project") not in valid:
			problem = _("The project is not a customer job any more.")
		if not problem and spec_refs(spec) - live:
			problem = _("The phase or task it waits on was discarded.")
		if problem:
			overlay["stale"].append({"task": ref, "subject": label, "reason": problem})
		elif cint(spec["values"].get("is_group")):
			overlay["phases"].append({"task": ref, "subject": label})
		else:
			out.append((doc, spec))
	return out


# ---------------------------------------------------------------------- T2: publishing new tasks


def _publish_new_plan(row, valid, live):
	"""``(plan, problem)`` for one New task row. ``valid`` is :func:`_valid_projects` and ``live`` the
	names of the caller's drafted new tasks. A task that has days or people is checked with the batch
	(``after``); a phase has neither (``after`` None)."""
	doc, problem, spec = _new_drafted_doc(row)
	if problem:
		return None, problem
	if row.get("project") not in valid:
		return None, _("The project is not a customer job any more.")
	if spec_refs(spec) - live:
		return None, _("The phase or task it waits on was discarded.")
	if not frappe.has_permission("Task", "create"):
		return None, _("You cannot create Tasks.")
	phase = bool(cint(spec["values"].get("is_group")))
	ref = draft_ref(row.get("name"))
	return {
		"row": row,
		"ref": ref,
		"name": ref,
		"new": True,
		"phase": phase,
		"spec": spec,
		"subject": spec["values"].get("subject") or ref,
		"before": None,
		"after": None if phase else (_state(doc), _current_crew(doc)),
	}, None


def _name_new_tasks(conflicts, news):
	"""``conflicts`` with each drafted task's ``draft-new:`` name replaced by "subject (new)"."""
	if not conflicts or not news:
		return conflicts
	names = sorted(
		((plan["ref"], _("{0} (new)").format(plan["subject"])) for plan in news),
		key=lambda pair: -len(pair[0]),
	)

	def fix(line):
		for ref, label in names:
			line = line.replace(ref, label)
		return line

	return {key: [fix(line) for line in lines] for key, lines in conflicts.items()}


def new_task_order(plans):
	"""``(order, stuck)``: the new-task plans so that a phase comes before the tasks under it and a
	task after what it waits on (among these plans), the drafted order otherwise. ``stuck`` are the
	plans left over by a loop. A phase that is ready goes before a task that is."""
	waits = {
		plan["ref"]: {
			r for r in spec_refs(plan["spec"]) if r != plan["ref"] and r in {p["ref"] for p in plans}
		}
		for plan in plans
	}
	done, order, remaining = set(), [], list(plans)
	while remaining:
		ready = [plan for plan in remaining if waits[plan["ref"]] <= done]
		if not ready:
			break
		pick = next((plan for plan in ready if plan.get("phase")), ready[0])
		order.append(pick)
		done.add(pick["ref"])
		remaining.remove(pick)
	return order, remaining


def _publish_new_one(plan, names, reason, conflicts):
	"""Create one drafted task. ``("created", doc)`` or ``("failed", sentence)``, in its own
	savepoint so a refusal undoes only it."""
	log, mark = _quiet_message_log()
	frappe.db.savepoint("planner_publish_new")
	try:
		doc = task_from_spec(plan["spec"], resolve=lambda ref: names.get(ref, ref))
		doc.check_permission("create")
		_insert_doc(doc)
		if conflicts and reason:
			doc.add_comment(
				"Comment",
				_("Published from the Project Planner over a conflict: {0}. Reason: {1}").format(
					frappe.utils.escape_html(conflict_summary(conflicts)), frappe.utils.escape_html(reason)
				),
			)
	except Exception as exc:
		frappe.db.rollback(save_point="planner_publish_new")
		if log is not None:
			del log[mark:]
		return "failed", _("Not created: {0}").format(frappe.utils.strip_html_tags(str(exc))[:300])
	return "created", doc


def _create_new_tasks(plans, reason, conflicts):
	"""Create every drafted new task, phases first and each after what it waits on.
	``(created, failed)``; a created plan carries the Task's name as ``name``."""
	created, failed, names = [], [], {}
	order, stuck = new_task_order(plans)
	for plan in stuck:
		failed.append(
			{
				"task": plan["ref"],
				"subject": plan["subject"],
				"reason": _("It waits on tasks that wait on it, round and round."),
			}
		)
	frappe.flags.planner_publishing = True
	try:
		for plan in order:
			missing = sorted(spec_refs(plan["spec"]) - set(names))
			if missing:
				failed.append(
					{
						"task": plan["ref"],
						"subject": plan["subject"],
						"reason": _(
							"Its phase, or a task it waits on, was discarded or could not be created."
						),
					}
				)
				continue
			status, value = _publish_new_one(plan, names, reason, conflicts)
			if status == "failed":
				failed.append({"task": plan["ref"], "subject": plan["subject"], "reason": value})
				continue
			names[plan["ref"]] = value.name
			plan["name"] = value.name
			if plan.get("after"):
				plan["after"][0]["name"] = value.name
			created.append(plan)
	finally:
		frappe.flags.planner_publishing = False
	return created, failed


# ---------------------------------------------------------------------- Phase 3B: people's days


def _first_weekday():
	try:
		return frappe.get_system_settings("first_day_of_the_week") or "Sunday"
	except Exception:
		return "Sunday"


def _visit_people(refs):
	"""``{visit record: [names]}``: each stored visit's technician and crew, by full name."""
	refs = sorted({ref for ref in refs or () if ref})
	if not refs:
		return {}
	try:
		people = {}
		for row in frappe.db.sql(
			"SELECT name, technician FROM `tabSapphire Maintenance Record` WHERE name IN %(names)s",
			{"names": tuple(refs)},
			as_dict=True,
		):
			if row.get("technician"):
				people.setdefault(row.get("name"), []).append(row.get("technician"))
		for row in frappe.db.sql(
			"""
			SELECT parent, user FROM `tabSapphire Visit Crew Member`
			WHERE parenttype = %(record)s AND parentfield = 'crew' AND parent IN %(names)s
			ORDER BY parent, idx
			""",
			{"record": "Sapphire Maintenance Record", "names": tuple(refs)},
			as_dict=True,
		):
			if row.get("user") and row.get("user") not in people.get(row.get("parent"), []):
				people.setdefault(row.get("parent"), []).append(row.get("user"))
		users = sorted({user for names in people.values() for user in names})
		full = (
			{
				row.get("name"): row.get("full_name") or row.get("name")
				for row in frappe.get_all(
					"User", filters={"name": ["in", users]}, fields=["name", "full_name"], limit_page_length=0
				)
			}
			if users
			else {}
		)
		return {ref: [full.get(user, user) for user in names] for ref, names in people.items()}
	except Exception:
		frappe.log_error(title="Project Planner: visit crew lookup failed", message=frappe.get_traceback())
		return {}


def _task_notes(refs):
	"""``{task: plain text}``: the start of each task's description, for the crew to read."""
	refs = sorted({ref for ref in refs or () if ref})
	if not refs:
		return {}
	out = {}
	for row in frappe.get_all(
		"Task", filters={"name": ["in", refs]}, fields=["name", "description"], limit_page_length=0
	):
		text = " ".join(frappe.utils.strip_html_tags(str(row.get("description") or "")).split())
		if text:
			out[row.get("name")] = text if len(text) <= NOTE_CHARS else text[: NOTE_CHARS - 1].rstrip() + "…"
	return out


def _people_days(start, end, resources=None, google=True):
	"""``(data, {resource: [day_entry, ...]})`` for ``start``..``end``: one engine call for everyone,
	one bulk locate for every stop, the same route order and arrival times the route view shows.
	``google=False`` (Phase 6A's quick looks, ``api/planner_views.py``) prices the drives from the
	cache and the straight-line estimate only, never a Routes call."""
	data = engine._compute(start, end, resources, google=google)
	labels = {r["name"]: r["label"] for r in data["resources"]}
	stops = [
		booking
		for per_day in data["days"].values()
		for cell in per_day.values()
		for booking in cell.get("bookings") or []
		if booking.get("kind") in routing.STOP_KINDS
	]
	details = routing.locate(stops, detail=True) if stops else {}
	titles = _project_titles(b.get("project") for b in stops)
	missing = {m.get("resource") for crew in (data.get("crews") or {}).values() for m in crew or []} - set(
		labels
	)
	names = dict(labels)
	for name, row in _resources(missing).items():
		names[name] = row.get("resource_name") or name
	mates = crewmates(
		data["days"],
		names,
		data.get("crews"),
		_visit_people(b.get("ref") for b in stops if b.get("kind") == "visit"),
	)
	notes = _task_notes(b.get("ref") for b in stops if b.get("kind") in ("task", "rental"))
	routes = data.get("routes") or {}
	out = {}
	for person in data["resources"]:
		per_day = data["days"].get(person["name"]) or {}
		out[person["name"]] = [
			day_entry(
				person,
				day,
				per_day.get(str(day)),
				routes.get((person["name"], day)),
				data["settings"],
				details,
				titles,
				mates,
				notes,
			)
			for day in engine.daterange(start, end)
		]
	return data, out


@frappe.whitelist()
def get_my_week(date=None):
	"""The signed-in person's own week, for the phone (P3.10): ``/desk/project-planner/my-week``.

	Found through Planner Resource ``user``. ``{"resource", "label", "start", "end", "today",
	"days": [day_entry]}``; with no active Planner Resource, ``resource`` is None and ``message``
	says so. Open to every planner role (technicians have Maintenance User).
	"""
	_require_planner()
	from erpnext_enhancements.project_enhancements import planner_notices

	day = getdate(given(date) or nowdate())
	first = week_start(day, _first_weekday())
	last = first + datetime.timedelta(days=6)
	answer = {
		"start": str(first),
		"end": str(last),
		"today": nowdate(),
		"resource": None,
		"label": None,
		"days": [],
	}
	resource = planner_notices.resource_of(frappe.session.user)
	if not resource:
		answer["message"] = _(
			"You are not on the planner's list of people yet, so there is no week to show. "
			"Ask a project manager to add you under Planner Resources."
		)
		return answer
	data, days = _people_days(first, last, [resource])
	person = next((r for r in data["resources"] if r["name"] == resource), None)
	if not person:
		answer["message"] = _("Your planner entry is not active, so there is no week to show.")
		return answer
	answer.update(resource=resource, label=person["label"], days=days.get(resource) or [])
	answer.update(_phase6d().my_week_extras(resource, first, last))  # Phase 6D: own blocks, day notes
	return answer


def leave_by_clock(arrive, drive_minutes):
	"""``"HH:MM"``: when to leave for a stop reached at ``arrive`` after ``drive_minutes`` of driving.

	The route view's own arithmetic (``route_slots``: leave-by is the arrival less the drive to it).
	None when the stop is not driven to, when there is no drive, or when the arrival is unknown.
	"""
	if not arrive or drive_minutes in (None, "") or flt(drive_minutes) <= 0:
		return None
	return routing.fmt_clock(routing.parse_minutes(arrive) - flt(drive_minutes))


def task_day_of(task, day):
	"""``(n, of)`` for a task on the n-th of its ``of`` working days, or None for a one-day or undated task."""
	span = engine.task_span(task or {})
	if not span or span[0] >= span[1] or not span[0] <= day <= span[1]:
		return None
	return working_days_between(span[0], day) + 1, working_days_between(span[0], span[1]) + 1


def today_items(entry, payload, tasks, equipment, moves, day):
	"""The stops of one day of Today: :func:`day_entry`'s ``items`` with what the phone view adds.

	``payload`` is the same day's :func:`route_payload`; its stops and the entry's items are in the
	same order. Added to each: ``order``, ``leave_by`` ("HH:MM", the first drive's departure), ``miles`` (the drive
	to it, imperial), ``weather`` (flag sentences), ``equipment`` (labels), ``day_of`` (``[n, of]``)
	and ``fountain_move`` (a move task is shown, never moved, here). Nothing here is writable.
	"""
	out = []
	for item, stop in zip(entry.get("items") or [], payload.get("stops") or [], strict=False):
		ref = stop.get("ref")
		is_task = stop.get("kind") in ("task", "rental")
		day_of = task_day_of((tasks or {}).get(ref), day) if is_task else None
		out.append(
			dict(
				item,
				order=stop.get("order"),
				located=bool(stop.get("located")),
				leave_by=leave_by_clock(stop.get("arrive"), stop.get("drive_minutes")),
				drive_minutes=stop.get("drive_minutes"),
				miles=stop.get("miles"),
				weather=list(stop.get("weather") or []),
				equipment=[e.get("label") or e.get("name") for e in (equipment or {}).get(ref) or []]
				if is_task
				else [],
				day_of=list(day_of) if day_of else None,
				fountain_move=bool(is_task and stop.get("project") in (moves or ())),
			)
		)
	return out


@frappe.whitelist()
def get_today(date=None):
	"""The signed-in person's own day and the day after, for the phone: ``/desk/project-planner/today``.

	P8 of the Planner UX redesign (``docs/planner-ux-redesign.md`` §4.4). Found through Planner
	Resource ``user``, as :func:`get_my_week` is, and open to every planner role. Read-only.

	``{"resource", "label", "date", "tomorrow", "today", "can_schedule", "days": [entry, entry],
	"route", "blocks", "day_notes"}``. Each entry is a :func:`day_entry` whose items carry the leave-by
	time, the drive in miles, the weather, the equipment and which day of a multi-day task it is
	(:func:`today_items`); each entry also has the day's ``drive_minutes``, ``miles`` and ``long_drive``. ``route`` is the
	whole :func:`get_route` answer for ``date`` (the stops with their points, the shop, and the
	Google Maps key the inline map needs), so the page draws it without a second request. With no
	active Planner Resource, ``resource`` is None and ``message`` says so.
	"""
	_require_planner()
	from erpnext_enhancements.api.pickup_routing import _depot_address
	from erpnext_enhancements.project_enhancements import planner_notices

	day = getdate(given(date) or nowdate())
	following = day + datetime.timedelta(days=1)
	answer = {
		"today": nowdate(),
		"date": str(day),
		"tomorrow": str(following),
		"resource": None,
		"label": None,
		"can_schedule": bool(_phase6d().can_schedule()),
		"days": [],
		"route": None,
		"blocks": [],
		"day_notes": {},
	}
	resource = planner_notices.resource_of(frappe.session.user)
	if not resource:
		answer["message"] = _(
			"You are not on the planner's list of people yet, so there is no day to show. "
			"Ask a project manager to add you under Planner Resources."
		)
		return answer
	data, days = _people_days(day, following, [resource])
	person = next((r for r in data["resources"] if r["name"] == resource), None)
	if not person:
		answer["message"] = _("Your planner entry is not active, so there is no day to show.")
		return answer

	cells = data["days"].get(resource) or {}
	stop_bookings = [
		b
		for d in (day, following)
		for b in (cells.get(str(d)) or {}).get("bookings") or []
		if b.get("kind") in routing.STOP_KINDS
	]
	details = routing.locate(stop_bookings, detail=True) if stop_bookings else {}
	titles = _project_titles(b.get("project") for b in stop_bookings)
	moves = fountain_move_jobs.move_projects(b.get("project") for b in stop_bookings if b.get("project"))
	# Labels read fresh (an Asset's asset_name), as get_planner does, not the one frozen on the row.
	equipment = _equipment_labelled(
		engine.read_equipment(
			[b.get("ref") for b in stop_bookings if b.get("kind") in ("task", "rental") and b.get("ref")]
		)
	)
	tasks = {t.get("name"): t for t in data.get("tasks") or []}
	routes = data.get("routes") or {}
	maps = _maps_config()
	entries = []
	for entry, d in zip(days.get(resource) or [], (day, following), strict=False):
		payload = _route_weather(
			route_payload(
				person,
				d,
				cells.get(str(d)) or {},
				routes.get((resource, d)),
				data["settings"],
				details,
				titles,
				maps if d == day else {},
				_depot_address() if d == day else None,
			)
		)
		if d == day:
			answer["route"] = payload
		entries.append(
			dict(
				entry,
				items=today_items(entry, payload, tasks, equipment, moves, d),
				miles=payload.get("miles"),
				long_drive=bool(payload.get("long_drive")),
			)
		)
	answer.update(resource=resource, label=person["label"], days=entries)
	answer.update(_phase6d().my_week_extras(resource, day, following))  # own blocks, day notes
	return answer


def _sheet_cell(entry):
	"""One person-day of the crew sheet as print-safe HTML; every value escaped."""
	from erpnext_enhancements import print_style as ps

	esc = ps.escape_html
	parts = []
	if entry.get("travel"):
		parts.append(f'<div class="cs-note">{esc(entry["travel"])}</div>')
	elif entry.get("off") and not entry.get("items"):
		parts.append(f'<div class="cs-off">{esc(_(entry["off"]))}</div>')
	for item in entry.get("items") or []:
		when = "–".join(item["slot"]) if item.get("slot") else (item.get("arrive") or "")
		place = item.get("project_title") or item.get("label") or item.get("ref") or ""
		head = f"<b>{esc(place)}</b>"
		facts = [esc(when)] if when else []
		if flt(item.get("hours")) > 0:
			facts.append(esc(engine.fmt_hours(item["hours"])) + "h")
		lines = [head + (f' <span class="cs-when">{" · ".join(facts)}</span>' if facts else "")]
		if item.get("label") and item.get("label") != place:
			lines.append(esc(item["label"]))
		if item.get("address"):
			lines.append(f'<span class="cs-sub">{esc(item["address"])}</span>')
		if item.get("crew"):
			lines.append(f'<span class="cs-sub">{esc(_("with {0}").format(", ".join(item["crew"])))}</span>')
		parts.append('<div class="cs-item">' + "<br>".join(lines) + "</div>")
	return "".join(parts) or '<span class="cs-free">—</span>'


CREW_SHEET_CSS = """
@page { size: letter landscape; margin: 9mm; }
html, body { margin: 0; background: #ffffff; }
body { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.cs-grid { width: 100%; border-collapse: collapse; table-layout: fixed; font-size: 9px; line-height: 1.3; }
.cs-grid th { text-align: left; vertical-align: bottom; }
.cs-grid td { vertical-align: top; word-wrap: break-word; overflow-wrap: anywhere; }
.cs-grid tr { page-break-inside: avoid; break-inside: avoid; }
.cs-person { width: 11%; font-weight: 700; }
.cs-item { margin: 0 0 4px; }
.cs-when, .cs-sub { color: #363636; }
.cs-off, .cs-note, .cs-free { color: #363636; font-style: italic; }
.cs-foot { margin-top: 6px; font-size: 9px; color: #363636; }
"""


def crew_sheet_document(first, rows, title=None, group=None, printed_on=None):
	"""The printable weekly crew sheet: one row per person, one column per day (P3.9).

	``rows`` are ``[{"label", "days": [day_entry x 7]}]``. On the print design system's chrome
	(``print_style``: the stripe, the letterhead, ruled tables), landscape, sized so ten people fit
	one Letter page. People with nothing booked all week are listed under the table rather than
	given an empty row each. Every value is escaped; the page prints it in a browser window, never
	through the server PDF (broken on production, see the project_enhancements README).
	"""
	from erpnext_enhancements import print_style as ps

	esc = ps.escape_html
	first = getdate(first)
	days = [first + datetime.timedelta(days=i) for i in range(7)]
	last = days[-1]
	span = (
		f"{first:%b} {first.day} – {last.day}, {last.year}"
		if first.month == last.month
		else f"{first:%b} {first.day} – {last:%b} {last.day}, {last.year}"
	)
	title = title or _("Crew sheet")
	meta = esc(_("Week of {0}").format(span))
	if group:
		meta += "<br>" + esc(_("Group: {0}").format(_(group)))
	if printed_on:
		meta += "<br>" + esc(_("Printed {0}").format(printed_on))

	busy = [row for row in rows if any(d.get("items") or d.get("travel") for d in row.get("days") or [])]
	free = [row.get("label") or "" for row in rows if row not in busy]

	head = f'<th class="cs-person" style="{ps.th()}">{esc(_("Person"))}</th>' + "".join(
		f'<th style="{ps.th()}">{esc(f"{day:%a} {day:%b} {day.day}")}</th>' for day in days
	)
	body = []
	for row in busy:
		cells = "".join(
			f'<td style="{ps.TD}">{_sheet_cell(entry)}</td>' for entry in (row.get("days") or [])[:7]
		)
		body.append(
			f'<tr><td class="cs-person" style="{ps.TD}">{esc(row.get("label") or "")}</td>{cells}</tr>'
		)
	if not body:
		body.append(
			f'<tr><td colspan="8" style="{ps.TD}">{esc(_("Nothing is booked on anyone this week."))}</td></tr>'
		)
	foot = (
		f'<div class="cs-foot">{esc(_("Nothing booked all week: {0}").format(", ".join(free)))}</div>'
		if free and busy
		else ""
	)
	return (
		"<!doctype html><html><head><meta charset='utf-8'>"
		f"<title>{esc(title)} · {esc(span)}</title>"
		f"<style>{CREW_SHEET_CSS}</style></head><body>"
		+ ps.page_open(None)
		+ ps.letterhead(None, esc(_("Crew sheet")), esc(title), meta)
		+ f'<table class="cs-grid"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'
		+ foot
		+ ps.page_close(None)
		+ "</body></html>"
	)


@frappe.whitelist()
def crew_sheet_html(start, group=None):
	"""The printable weekly crew sheet for the week holding ``start`` (P3.9), as an HTML document.

	``group`` narrows it to one Planner Resource group, as the page's filter does. The page opens it
	in a new window and prints it there; nothing here makes a PDF.
	"""
	_require_planner()
	first = week_start(getdate(start), _first_weekday())
	last = first + datetime.timedelta(days=6)
	group = given(group)
	names = None
	if group:
		names = frappe.get_all(
			"Planner Resource",
			filters={"is_active": 1, "resource_group": group},
			pluck="name",
			limit_page_length=0,
		)
	data, days = _people_days(first, last, names)
	rows = [
		{"label": person["label"], "days": days.get(person["name"]) or []} for person in data["resources"]
	]
	return crew_sheet_document(
		first,
		rows,
		group=group,
		printed_on=frappe.utils.format_datetime(frappe.utils.now_datetime(), "MMM d, yyyy h:mm a"),
	)


@frappe.whitelist(methods=["POST"])
def send_digest_preview(date=None):
	"""Email the caller what their own combined 6 AM digest would say (P3.8 "Send me a preview").

	System Manager or Projects Manager. Works with the digest switched off, never texts, and never
	records the day as sent. ``{"sent": bool, "message": str}``.
	"""
	if frappe.session.user != "Administrator" and not DIGEST_PREVIEW_ROLES & set(frappe.get_roles()):
		frappe.throw(
			_("Only a System Manager or Projects Manager can preview the digest."), frappe.PermissionError
		)
	from erpnext_enhancements.project_enhancements import planner_digest

	return planner_digest.send_preview(frappe.session.user, getdate(given(date) or nowdate()))


# ====================================================================== Phase 4: tracking
#
# Planned against actual hours from the kiosk (P4.1), the labor cost forecast (P4.2) and vehicle and
# equipment booking (P4.4). The arithmetic and the readers live in
# ``project_enhancements/planner_tracking.py`` and the engine; this block is the endpoints and the
# small write helpers ``save_task(equipment=...)`` uses. Edits above this block for Phase 4 are the
# ``equipment``/``actuals`` arguments of ``build_card``, ``_state``/``schedule_state`` carrying the
# equipment, ``save_task``/``_apply``/the drafts taking ``equipment``, and the customer-job filter
# (``engine.PLANNER_PROJECT_TYPES``) in ``_unscheduled``, ``get_overdue``, ``_projects`` and
# ``copy_week``.
#
# * **Money goes only to the cost roles** (``planner_tracking.COST_ROLES``). Everybody else who can
#   open the planner gets hours: :func:`get_labor_forecast` answers them with no rate, no cost and
#   no total, because a per-person cost, or a total with one person's labor in it, is a wage.
# * **No paid Google fan-out.** The forecast and the actuals run the engine with ``google=False``.

#: Most tasks one get_actuals call answers for.
ACTUALS_MAX_TASKS = 300
#: The planner roles plus the cost roles may ask for a project's labor forecast.
FORECAST_ROLES = PLANNER_ROLES | planner_tracking.COST_ROLES


def equipment_payload(rows):
	"""Task Equipment rows as ``save_task`` takes them: ``[{"equipment_type", "vehicle"|"asset"}]``."""
	out = []
	for entry in engine.task_equipment(rows):
		key = "vehicle" if entry["type"] == "Vehicle" else "asset"
		out.append({"equipment_type": entry["type"], key: entry["name"]})
	return out


def _equipment_labelled(equipment):
	"""``{task: [{type, name, label}]}`` with each label read fresh (an Asset's ``asset_name``)."""
	equipment = {task: rows for task, rows in (equipment or {}).items() if rows}
	refs = {(e["type"], e["name"]) for rows in equipment.values() for e in rows}
	if not refs:
		return equipment
	labels, _statuses = engine.read_equipment_details(refs)
	return {
		task: [dict(e, label=labels.get((e["type"], e["name"])) or e.get("label") or e["name"]) for e in rows]
		for task, rows in equipment.items()
	}


def _set_equipment(doc, equipment):
	"""Replace ``Task.custom_equipment``. Each entry names a Fleet Vehicle or an Asset that exists;
	the same one twice keeps the first. A vehicle In Shop or Retired may still be put on (it is a
	conflict, which asks for a reason, never a refusal)."""
	wanted = []
	for entry in equipment or []:
		ref = engine.equipment_ref(entry if isinstance(entry, dict) else {})
		if not ref:
			frappe.throw(_("Each equipment row needs a vehicle or an asset."))
		if ref not in wanted:
			wanted.append(ref)
	labels, _statuses = engine.read_equipment_details(wanted) if wanted else ({}, {})
	doc.set("custom_equipment", [])
	for kind, name in wanted:
		doctype = "Fleet Vehicle" if kind == "Vehicle" else "Asset"
		if (kind, name) not in labels and not frappe.db.exists(doctype, name):
			frappe.throw(_("{0} {1} does not exist.").format(_(doctype), name))
		doc.append(
			"custom_equipment",
			{
				"equipment_type": kind,
				"vehicle": name if kind == "Vehicle" else None,
				"asset": name if kind == "Asset" else None,
				"label": labels.get((kind, name)) or name,
			},
		)


def _actuals_rows(names):
	"""The Task rows :func:`get_actuals` needs, customer jobs only, in the order asked."""
	optional = [
		column
		for column, expr in engine._task_columns().items()
		if expr != "NULL"
		and column
		in ("custom_start_datetime", "custom_end_datetime", "custom_rental_booking", "custom_tentative")
	]
	rows = {
		row.get("name"): row
		for row in frappe.get_all(
			"Task",
			filters={"name": ["in", names]},
			fields=[
				"name",
				"subject",
				"project",
				"status",
				"expected_time",
				"exp_start_date",
				"exp_end_date",
				"modified",
				*optional,
			],
			limit_page_length=0,
		)
	}
	jobs = engine.planner_projects({row.get("project") for row in rows.values() if row.get("project")})
	return [
		rows[name]
		for name in names
		if name in rows and (rows[name].get("custom_rental_booking") or rows[name].get("project") in jobs)
	]


@frappe.whitelist()
def get_actuals(project=None, tasks=None):
	"""Planned against clocked hours, per task (P4.1). Read-only.

	``tasks`` (JSON list, up to 300) or ``project`` (its non-group, non-template tasks) names the
	tasks; tasks not on a customer job are left out. Returns ``{task: {"planned", "actual",
	"by_person": [{"resource", "label", "planned", "actual"}], "over_plan"}}``: ``planned`` is the
	task's estimate, else the engine's allocation to its crew (``google=False``); ``actual`` is the
	kiosk's Job Interval hours net of pauses (an open one counts to now); ``over_plan`` is actual >
	planned × 1.10 on a task that is not finished. Somebody who clocked time on a task without being
	on its crew is listed with ``resource`` None when they are not a Planner Resource.
	"""
	_require_planner()
	names = parse_list(given(tasks))
	if names is None:
		if not given(project):
			frappe.throw(_("Name a project or the tasks."))
		names = frappe.get_all(
			"Task",
			filters={"project": project, "is_group": 0, "is_template": 0},
			pluck="name",
			order_by="exp_start_date asc",
			limit_page_length=ACTUALS_MAX_TASKS,
		)
	names = [n for n in dict.fromkeys(names) if n]
	if len(names) > ACTUALS_MAX_TASKS:
		frappe.throw(_("Ask for {0} tasks or fewer.").format(ACTUALS_MAX_TASKS))
	rows = _actuals_rows(names) if names else []
	if not rows:
		return {}

	people = frappe.get_all("Planner Resource", fields=["name", "resource_name", "user"], limit_page_length=0)
	user_to_resource = {p.get("user"): p.get("name") for p in people if p.get("user")}
	resource_labels = {p.get("name"): p.get("resource_name") or p.get("name") for p in people}
	crew_rows, todo_users = engine.read_crews([row.get("name") for row in rows])
	crews = {
		row.get("name"): [
			dict(m, label=m.get("label") or resource_labels.get(m["resource"]) or m["resource"])
			for m in engine.resolve_crew(
				crew_rows.get(row.get("name")), todo_users.get(row.get("name")), user_to_resource
			)
		]
		for row in rows
	}
	planned = engine._preview_many(
		[(row, crews[row.get("name")]) for row in rows if engine.task_span(row)], google=False
	)[1]
	actuals, labels = planner_tracking.task_actuals([row.get("name") for row in rows])
	labels = {**resource_labels, **labels}
	return {
		row.get("name"): planner_tracking.actuals_summary(
			row,
			planned.get(row.get("name")) or {},
			actuals.get(row.get("name")) or {},
			labels,
			crews.get(row.get("name")),
		)
		for row in rows
	}


@frappe.whitelist()
def get_labor_forecast(project):
	"""A project's labor forecast (P4.2): booked hours from today on plus clocked hours.

	``{"project", "through", "booked_hours", "actual_hours", "burdened", "by_person": [{"label",
	"booked", "actual"}], "can_see_cost"}`` for everyone who can open the planner. A caller with a
	cost role (``planner_tracking.COST_ROLES``) also gets ``booked_cost``, ``actual_cost``,
	``forecast_cost``, ``rate_label`` ("burdened rate" or "base rate"), ``no_rate`` (labels), and
	``rate``, ``cost``, ``burdened`` and ``no_rate`` per person. Nobody else is given any money,
	not even a total: a total with one person's labor in it is that person's wage. ``burdened`` is
	None for them, since no pay rate is read at all.

	Booked hours run to the project's last open task (at most 180 days out), from the engine with
	Google switched off; today's booking counts only beyond what is already clocked today.
	"""
	if frappe.session.user != "Administrator" and not FORECAST_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Only planners and cost roles can see a labor forecast."), frappe.PermissionError)
	project = given(project)
	if not project or not frappe.db.exists("Project", project):
		frappe.throw(_("Project {0} does not exist.").format(frappe.utils.escape_html(str(project or ""))))
	return planner_tracking.labor_forecast(project, with_cost=planner_tracking.can_see_cost())


def equipment_day_state(entry, status):
	"""``"in_use"``, ``"double_booked"`` (two firm tasks, or a firm task and another project's asset
	booking) or ``"unavailable"`` (a vehicle In Shop or Retired that is still booked)."""
	firm = [t for t in entry.get("tasks") or [] if not t.get("tentative")]
	projects = {t.get("project") for t in firm}
	foreign = [
		b for b in entry.get("bookings") or [] if not b.get("project") or b.get("project") not in projects
	]
	if status in engine.UNAVAILABLE_VEHICLE_STATUSES and entry.get("tasks"):
		return "unavailable"
	if len(firm) > 1 or (firm and foreign):
		return "double_booked"
	return "in_use"


@frappe.whitelist()
def get_equipment(start, end):
	"""Each vehicle and asset per day (P4.4): which tasks use it, its asset bookings, its status.

	``{"start", "end", "equipment": [{"type", "name", "label", "status", "days": {date: {"tasks":
	[{task, subject, project, tentative}], "bookings": [{name, booking_type, project}], "state"}}}],
	"conflicts": {task: [sentence]}}``. Every Fleet Vehicle that is not Retired is listed (an empty
	``days`` is a free range), plus any vehicle or asset a task in the range uses. ``state`` is
	``in_use``, ``double_booked`` or ``unavailable`` (see :func:`equipment_day_state`); a day with
	nothing on it is absent. ``status`` is a vehicle's Fleet status (Active, In Shop, Retired), None
	for an asset. Only customer-job and rental tasks count, as everywhere on the planner.
	"""
	_require_planner()
	start, end = getdate(start), getdate(end)
	if end < start:
		frappe.throw(_("The end date is before the start date."))
	if date_diff(end, start) > MAX_RANGE_DAYS:
		frappe.throw(_("Pick a range of {0} days or less.").format(MAX_RANGE_DAYS))
	tasks = engine.read_tasks(start, end)
	stored = engine.read_equipment([t.get("name") for t in tasks])
	refs = {(e["type"], e["name"]) for rows in stored.values() for e in rows}
	fleet = frappe.get_all(
		"Fleet Vehicle", filters={"status": ["!=", "Retired"]}, fields=["name"], limit_page_length=0
	)
	refs |= {("Vehicle", row.get("name")) for row in fleet if row.get("name")}
	labels, statuses = engine.read_equipment_details(refs)
	equipment = {
		task: [dict(e, label=labels.get((e["type"], e["name"])) or e["label"]) for e in rows]
		for task, rows in stored.items()
	}
	bookings = engine.read_asset_bookings([name for kind, name in refs if kind == "Asset"], start, end)
	board = engine.equipment_board(tasks, equipment, start, end, statuses, bookings)
	out = []
	for kind, name in sorted(
		refs, key=lambda r: (r[0] != "Vehicle", str(labels.get(r) or r[1]).lower(), r[1])
	):
		status = statuses.get(name) if kind == "Vehicle" else None
		days = {
			str(day): dict(entry, state=equipment_day_state(entry, status))
			for day, entry in sorted((board.get((kind, name)) or {}).items())
		}
		out.append(
			{
				"type": kind,
				"name": name,
				"label": labels.get((kind, name)) or name,
				"status": status,
				"days": days,
			}
		)
	return {
		"start": str(start),
		"end": str(end),
		"equipment": out,
		"conflicts": engine.equipment_conflicts(tasks, equipment, start, end, statuses, bookings),
	}


# ====================================================================== Phase 5: extras
#
# Weather on outdoor work (P5.2), "who is free" for the planner and the AI tool (P5.3), and the
# customer date confirmation's flag and preview (P5.4). One block at the end of the module on
# purpose: Phase 4 changes the functions above in parallel, and the only Phase 5 edits up there are
# one line each in get_planner (``_phase5_cards``), get_route (``_route_weather``) and suggest_dates
# (``_weather_entries``), plus the two flags copy_week carries in ``_copy_values``.
#
# Things this block is careful about, some of which look like bugs:
#
# * **Weather never fails a read.** ``planner_weather`` answers from a three-hour cache, asks
#   Open-Meteo once for every uncached site, and on any failure answers nothing; a card then has
#   ``weather: None``, which the page draws as no chip. ``[]`` means "looked, and it is clear".
# * **A flagged day is a worse suggestion, never an impossible one.** Each flag adds
#   WEATHER_PENALTY_MINUTES to the day's score, as if it were that much more driving, and the
#   reason says why; a crew lead deciding to pour in the rain is their call.
# * **who_is_free prices driving from the cache and the straight-line estimate** (engine
#   ``google=False``): a question someone asks a chat assistant must not spend Routes calls.
# * **The two flags are written without touching ``modified``** (set_task_flags). They change no
#   booking, so a planner with the card open, or a draft built on it, must not be refused as
#   "changed by someone else" because somebody ticked *Outdoor work*. The change still goes on the
#   timeline. They are never drafted: draft mode holds back bookings, and these are not bookings.
# * **The preview never sends**, works while customer confirmations are switched off, and is for
#   System Managers and Projects Managers only: it shows a customer's email address.

WHO_FREE_MAX_DAYS = 31
WHO_FREE_DEFAULT_HOURS = 1.0
#: A forecast flag on a suggested day counts as this many minutes of extra driving.
WEATHER_PENALTY_MINUTES = 30
#: ``set_task_flags`` argument → Task Check field.
FLAG_FIELDS = {"outdoor": "custom_outdoor", "customer_visit": "custom_customer_visit"}
PREVIEW_DOCTYPES = ("Task", "Sapphire Maintenance Record")


def free_entry(person, cell, need):
	"""``(is_free, entry)`` for one person on one day: free means ``need`` hours or more spare.

	``entry`` is ``{"resource", "label", "group", "user", "free_hours", "capacity", "booked"}`` plus,
	for someone not free, ``reason``: the day-off label ("Time off", "Holiday: ...", "Not a work day",
	"Unavailable" for an all-day block), "Travelling", "Unavailable 2–4 pm; only 3h free" (a timed
	personal block, Phase 6D), or "Only 2h free (6h booked of 8h)".
	"""
	cell = cell or {}
	capacity, free, booked = flt(cell.get("capacity")), flt(cell.get("free")), flt(cell.get("booked"))
	entry = {
		"resource": person.get("name"),
		"label": person.get("label"),
		"group": person.get("group"),
		"user": person.get("user"),  # Phase 6D: the Conflict center's visit handover picks a user
		"free_hours": round(free, 2),
		"capacity": round(capacity, 2),
		"booked": round(booked, 2),
	}
	if capacity > 0 and free + engine.TOLERANCE >= need:
		return True, entry
	if capacity <= 0:
		entry["reason"] = _(cell.get("off") or "Not a work day")
	elif any(b.get("kind") == "travel" for b in cell.get("bookings") or []):
		entry["reason"] = _("Travelling")
	elif engine.block_reason(cell):  # Phase 6D: "Unavailable 2–4 pm; only 3h free"
		entry["reason"] = _("{0}; only {1}h free").format(engine.block_reason(cell), engine.fmt_hours(free))
	else:
		entry["reason"] = _("Only {0}h free ({1}h booked of {2}h)").format(
			engine.fmt_hours(free), engine.fmt_hours(booked), engine.fmt_hours(capacity)
		)
	return False, entry


def free_days(resources, days, first, last, need):
	"""``[{"date", "free": [...], "not_free": [...]}]``: most free hours first, then by name."""
	out = []
	for day in engine.daterange(first, last):
		free, busy = [], []
		for person in resources or []:
			ok, entry = free_entry(person, (days.get(person["name"]) or {}).get(str(day)), need)
			(free if ok else busy).append(entry)
		free.sort(key=lambda e: (-e["free_hours"], e.get("label") or ""))
		busy.sort(key=lambda e: e.get("label") or "")
		out.append({"date": str(day), "free": free, "not_free": busy})
	return out


def weather_adjust(entry, flags):
	"""A suggestion with its day's forecast flags: ``weather``, a score penalty and the reason."""
	if not entry:
		return entry
	flags = list(flags or [])
	out = dict(entry, weather=flags)
	if flags:
		out["score"] = round(flt(entry.get("score")) + WEATHER_PENALTY_MINUTES * len(flags), 2)
		out["reason"] = " ".join(
			part for part in (entry.get("reason"), _("Forecast: {0}.").format(", ".join(flags))) if part
		)
	return out


def _task_has_column(column):
	try:
		return bool(frappe.db.has_column("Task", column))
	except Exception:
		return False


def _flag_rows(names):
	"""``{task: {"outdoor": bool, "customer_visit": bool}}`` for the two Phase 5 Checks."""
	names = sorted({n for n in names or () if n})
	columns = [c for c in FLAG_FIELDS.values() if _task_has_column(c)]
	if not names or not columns:
		return {}
	out = {}
	for row in frappe.get_all(
		"Task", filters={"name": ["in", names]}, fields=["name", *columns], limit_page_length=0
	):
		out[row.get("name")] = {key: bool(cint(row.get(field))) for key, field in FLAG_FIELDS.items()}
	return out


def _phase5_cards(cards, today):
	"""Give each card ``outdoor``, ``customer_visit`` and ``weather`` (in place). Never raises."""
	try:
		from erpnext_enhancements.project_enhancements import planner_weather

		flags = _flag_rows(card.get("name") for card in cards)
		first, last = planner_weather.window(getdate(today))
		outdoor = []
		for card in cards:
			mine = flags.get(card.get("name")) or {}
			card["outdoor"] = bool(mine.get("outdoor"))
			card["customer_visit"] = bool(mine.get("customer_visit"))
			card["weather"] = None
			if card["outdoor"] and card.get("start"):
				span = (getdate(card["start"]), getdate(card.get("end") or card["start"]))
				if span[0] <= last and span[1] >= first:
					outdoor.append((card, span))
		if not outdoor:
			return
		known = planner_weather.forecast_for_tasks(
			[{"name": card["name"], "project": card.get("project")} for card, _span in outdoor]
		)
		for card, span in outdoor:
			card["weather"] = planner_weather.span_weather(span, known.get(card["name"]), getdate(today))
	except Exception:
		frappe.log_error(title="Project Planner: Phase 5 card details", message=frappe.get_traceback())


def _route_weather(payload):
	"""``get_route``'s answer with ``weather`` (flags, or None) on each outdoor task stop."""
	try:
		from erpnext_enhancements.project_enhancements import planner_weather

		stops = [
			s for s in payload.get("stops") or [] if s.get("kind") in ("task", "rental") and s.get("ref")
		]
		flags = _flag_rows(s["ref"] for s in stops)
		outdoor = [s for s in stops if (flags.get(s["ref"]) or {}).get("outdoor")]
		day = getdate(payload.get("date"))
		first, last = planner_weather.window(getdate(nowdate()))
		if not outdoor or not first <= day <= last:
			return payload
		known = planner_weather.forecast_for_tasks(
			[{"name": s["ref"], "project": s.get("project")} for s in outdoor]
		)
		for stop in outdoor:
			forecast = known.get(stop["ref"])
			stop["weather"] = planner_weather.flags_on(forecast, day) if forecast is not None else None
	except Exception:
		frappe.log_error(title="Project Planner: route weather", message=frappe.get_traceback())
	return payload


def _weather_entries(entries, doc, point):
	"""``suggest_dates`` entries with the forecast weighed in, for an outdoor task with a location."""
	if not point or not cint(doc.get("custom_outdoor")):
		return entries
	try:
		from erpnext_enhancements.project_enhancements import planner_weather

		forecast = planner_weather.forecasts([point]).get(planner_weather.point_key(point))
		if forecast is None:
			return entries
		return [weather_adjust(e, planner_weather.flags_on(forecast, e["date"])) if e else e for e in entries]
	except Exception:
		frappe.log_error(title="Project Planner: suggestion weather", message=frappe.get_traceback())
		return entries


@frappe.whitelist()
def who_is_free(start, end=None, hours=None, group=None):
	"""Who has ``hours`` free on each day from ``start`` to ``end`` (P5.3). Read-only.

	``end`` defaults to ``start`` (at most 31 days); ``hours`` to 1; ``group`` narrows to one Planner
	Resource group (Field, PM, Design, Subcontractor). Driving is priced without Google. Returns
	``{"start", "end", "hours", "group", "days": [{"date", "free": [{resource, label, group,
	free_hours, capacity, booked}], "not_free": [{..., reason}]}], "note"}``.
	"""
	_require_planner()
	first = getdate(start)
	last = getdate(given(end) or start)
	if last < first:
		frappe.throw(_("The end date is before the start date."))
	if date_diff(last, first) + 1 > WHO_FREE_MAX_DAYS:
		frappe.throw(_("Ask about {0} days or fewer.").format(WHO_FREE_MAX_DAYS))
	need = flt(given(hours)) if given(hours) is not None else WHO_FREE_DEFAULT_HOURS
	if need <= 0 or need > 24:
		frappe.throw(_("Hours must be more than 0 and at most 24."))
	group = given(group)
	names = None
	if group:
		names = frappe.get_all(
			"Planner Resource",
			filters={"is_active": 1, "resource_group": group},
			pluck="name",
			limit_page_length=0,
		)
	answer = {"start": str(first), "end": str(last), "hours": need, "group": group, "days": [], "note": None}
	if names is not None and not names:
		answer["note"] = _("Nobody active is in the {0} group.").format(group)
		return answer
	data = engine.availability(first, last, names, google=False)
	answer["days"] = free_days(data["resources"], data["days"], first, last, need)
	return answer


@frappe.whitelist(methods=["POST"])
def set_task_flags(task, outdoor=None, customer_visit=None):
	"""Tick or untick *Outdoor work* and *Customer-facing visit* on a Task (P5.2, P5.4).

	Planner gate and ``write`` permission. Written straight to the row without moving ``modified``
	(see the block comment), with a timeline note. Turning *Customer-facing visit* on for a firm,
	dated task counts as setting its customer date, so with confirmations switched on the customer
	is told (once). Returns ``{"name", "outdoor", "customer_visit", "queued"}``.
	"""
	_require_planner()
	doc = frappe.get_doc("Task", task)
	doc.check_permission("write")
	from erpnext_enhancements.project_enhancements import customer_confirmations as confirmations

	wanted = {"outdoor": given(outdoor), "customer_visit": given(customer_visit)}
	changes = {}
	for key, value in wanted.items():
		field = FLAG_FIELDS[key]
		if value is None or not _task_has_column(field):
			continue
		flag = 1 if as_bool(value) else 0
		if flag != cint(doc.get(field)):
			changes[field] = flag
	queued = False
	if changes:
		before_day = confirmations.task_customer_date(doc)
		frappe.db.set_value("Task", doc.name, changes, update_modified=False)
		for field, flag in changes.items():
			doc.set(field, flag)
		labels = {"custom_outdoor": _("Outdoor work"), "custom_customer_visit": _("Customer-facing visit")}
		doc.add_comment(
			"Info",
			_("On the Project Planner: {0}.").format(
				", ".join(
					(_("{0} on") if flag else _("{0} off")).format(labels[field])
					for field, flag in changes.items()
				)
			),
		)
		if "custom_customer_visit" in changes and confirmations.enabled():
			after_day = confirmations.task_customer_date(doc)
			if after_day:
				queued = bool(confirmations.consider(confirmations.TASK, doc, before_day, after_day))
	return {
		"name": doc.name,
		"outdoor": bool(cint(doc.get("custom_outdoor"))),
		"customer_visit": bool(cint(doc.get("custom_customer_visit"))),
		"queued": queued,
	}


@frappe.whitelist(methods=["POST"])
def preview_customer_confirmation(doctype, name):
	"""The customer date confirmation for a Task or a maintenance visit, rendered and NOT sent (P5.4).

	System Manager or Projects Manager. Works while confirmations are switched off. See
	``customer_confirmations.preview`` for the answer: subject, HTML, the recipient it would use,
	whether it would send, and why not.
	"""
	if frappe.session.user != "Administrator" and not DIGEST_PREVIEW_ROLES & set(frappe.get_roles()):
		frappe.throw(
			_("Only a System Manager or Projects Manager can preview customer emails."),
			frappe.PermissionError,
		)
	if doctype not in PREVIEW_DOCTYPES:
		frappe.throw(_("Only Tasks and maintenance visits have a customer date confirmation."))
	from erpnext_enhancements.project_enhancements import customer_confirmations

	return customer_confirmations.preview(doctype, name)


# ====================================================================== Phase 6D: blocks, day notes
#
# Personal blocks, day notes and the Conflict center live in ``api/planner_blocks.py`` and
# ``api/planner_conflicts.py``; this module only hooks them into ``get_planner`` and ``get_my_week``
# (one line each) and gives ``free_entry`` a block's reason. Blocks themselves reach every read here
# through the shared engine, as bookings of kind ``"block"`` that never carry the note.


def _phase6d():
	"""``api/planner_blocks``, imported late because it imports this module."""
	from erpnext_enhancements.api import planner_blocks

	return planner_blocks


# ====================================================================== P3: schedule state and baseline
#
# The Planner UX redesign (``docs/planner-ux-redesign.md`` §4.8; the operations manager's D5, D8 and D11 of
# 2026-10-21). Each project publishes its own schedule. What this block keeps to:
#
# * **A project's schedule is Draft or Published** (``Project.custom_schedule_status``). A Draft
#   project's schedule is private: the page (P4) drafts every write to its tasks, and its Draft rows
#   are **shared** by every scheduler (:func:`_shared_draft_rows`), so a schedule the operations manager drafts is one
#   the project manager can see, edit and publish. A Published project's rows stay their author's, as the
#   board-wide draft mode always kept them. A blank status reads Draft: the field is ``no_copy``, so
#   a copied project starts over.
# * :func:`publish_project_schedule` publishes the project's drafts through :func:`publish_drafts`
#   (one conflict check, one reason, one notice per person), then marks the project Published and
#   **sets its baseline**: each dated task's first and last day, copied **once**. A task that has a
#   baseline keeps it; :func:`reset_baseline` re-copies them all for a re-plan, and is also the
#   first "Set baseline" of a project the P3 patch published without one.
# * **Baseline and state writes are ``db.set_value(update_modified=False)``**, never ``save()``.
#   Copying a date is not an edit: no assignment sync, no change alert, no calendar sync, no ERPNext
#   reschedule of dependants, and no "changed by someone else" for a planner with the task open.
#   The project's timeline gets a comment instead, so who published and reset stays on record.
# * **"Notify crew?" (D11).** ``save_task``, ``add_crew``, ``swap_crew``, ``shift_successors`` and
#   ``planner_actions.move_many`` take ``notify``. Unset, nothing changes. ``1`` sends the publish
#   notice to the people whose bookings moved, never the person editing; ``0`` sends nothing;
#   ``auto`` applies the default, Notify when the change touches the next 14 days
#   (:func:`notify_by_default`). Any answer also holds back that save's 48-hour change alert
#   (``frappe.flags.planner_publishing``, as a publish does): the person editing has decided.

SCHEDULE_DRAFT, SCHEDULE_PUBLISHED = "Draft", "Published"
#: Notify is the default for a change that touches one of the next 14 days, today included (D11).
NOTIFY_WINDOW_DAYS = 14
NOTIFY_AUTO = "auto"
#: The other answers a request may spell (a typo must not quietly mean "Don't notify").
NOTIFY_ANSWERS = ("1", "0", "true", "false", "yes", "no", "on", "off")
#: A task in one of these gets no baseline: it is not work anyone will do on this schedule.
NO_BASELINE_STATUSES = ("Canceled", "Cancelled", "Template")
BASELINE_START, BASELINE_END = "custom_baseline_start", "custom_baseline_end"


def schedule_status(value):
	"""A project's schedule state from the stored value: Published, else Draft (blank included)."""
	return SCHEDULE_PUBLISHED if value == SCHEDULE_PUBLISHED else SCHEDULE_DRAFT


def project_schedule(row):
	"""``{"status", "published_on", "baseline_set_on"}`` from a Project row, for the page."""
	published, baseline = row.get("custom_schedule_published_on"), row.get("custom_baseline_set_on")
	return {
		"status": schedule_status(row.get("custom_schedule_status")),
		"published_on": str(published) if published else None,
		"baseline_set_on": str(baseline) if baseline else None,
	}


def notify_window(today):
	"""``(first_day, last_day)`` of the "next 14 days" the Notify default looks at."""
	today = engine._as_date(today)
	return today, today + datetime.timedelta(days=NOTIFY_WINDOW_DAYS - 1)


def notify_by_default(spans, today):
	"""Whether "Notify crew?" defaults to Notify: one of ``spans`` (a task's days before and after
	the change, ``(first, last)`` or None) touches a day from today through the 14th day. A task moved
	from next week to March is news to its crew, so the old days count as much as the new."""
	first, last = notify_window(today)
	for span in spans:
		if span and engine._as_date(span[0]) <= last and engine._as_date(span[1]) >= first:
			return True
	return False


def notify_choice(notify, spans, today):
	"""The "Notify crew?" answer as True or False, or None when no answer came (the save then
	behaves exactly as it did before P3). ``auto`` is :func:`notify_by_default`."""
	value = given(notify)
	if value is None:
		return None
	if isinstance(value, str):
		text = value.strip().lower()
		if text == NOTIFY_AUTO:
			return notify_by_default(spans, today)
		if text not in NOTIFY_ANSWERS:
			frappe.throw(_("Notify must be 1, 0 or auto."))
	return as_bool(value)


def baseline_values(task):
	"""A task's baseline as copied now: its first and last day (``engine.task_span``, the days the
	planner draws), or both None for an undated task."""
	span = engine.task_span(task)
	return {BASELINE_START: span[0] if span else None, BASELINE_END: span[1] if span else None}


def baseline_changes(tasks, overwrite=False):
	"""``[(task name, values)]`` a baseline copy writes, from Task rows.

	Without ``overwrite`` (a publish) only a dated task with no baseline yet: each task's baseline
	is copied once. With ``overwrite`` (Reset baseline) every task whose baseline is not its days
	now, an undated task losing the baseline it had. Canceled and template tasks are never touched.
	"""
	out = []
	for task in tasks or []:
		if task.get("status") in NO_BASELINE_STATUSES:
			continue
		values = baseline_values(task)
		stored = {key: engine._as_date(task.get(key)) for key in (BASELINE_START, BASELINE_END)}
		if not overwrite and (any(stored.values()) or not values[BASELINE_START]):
			continue
		if overwrite and stored == values:
			continue
		out.append((task.get("name"), values))
	return out


def _has_schedule_columns():
	"""Whether the P3 columns exist yet: a request served between the new code and ``bench migrate``
	must not ask for them."""
	try:
		return bool(
			frappe.db.has_column("Project", "custom_schedule_status")
			and frappe.db.has_column("Task", BASELINE_START)
		)
	except Exception:
		return False


def _shared_draft_rows(owner):
	"""``(task rows, new-task rows)``: the Draft rows of people other than ``owner`` on projects
	whose schedule is Draft, marked ``"shared": True``. Empty before the columns exist.

	Raw SQL after the planner's role gate, as every planner read: the rows are another person's, so
	``if_owner`` would hide them from a list query, and sharing them is the point."""
	if not _has_schedule_columns():
		return [], []
	values = {"owner": owner, "draft": DRAFT, "published": SCHEDULE_PUBLISHED, "limit": DRAFT_LIMIT}
	tasks = frappe.db.sql(
		"""
		SELECT d.name, d.task, d.subject, d.payload, d.base_modified, d.modified, d.creation, d.owner
		FROM `tabPlanner Draft Change` d
		INNER JOIN `tabTask` t ON t.name = d.task
		INNER JOIN `tabProject` p ON p.name = t.project
		WHERE d.status = %(draft)s AND d.owner <> %(owner)s AND IFNULL(d.task, '') <> ''
			AND IFNULL(p.custom_schedule_status, '') <> %(published)s
		ORDER BY d.creation ASC
		LIMIT %(limit)s
		""",
		values,
		as_dict=True,
	)
	news = []
	if _has_kind_column():
		news = frappe.db.sql(
			"""
			SELECT d.name, d.kind, d.project, d.subject, d.payload, d.base_modified, d.modified,
				d.creation, d.owner
			FROM `tabPlanner Draft Change` d
			INNER JOIN `tabProject` p ON p.name = d.project
			WHERE d.status = %(draft)s AND d.owner <> %(owner)s AND d.kind = %(new_task)s
				AND IFNULL(p.custom_schedule_status, '') <> %(published)s
			ORDER BY d.creation ASC
			LIMIT %(limit)s
			""",
			dict(values, new_task=NEW_TASK),
			as_dict=True,
		)
	return [dict(row, shared=True) for row in tasks], [dict(row, shared=True) for row in news]


def _save_draft_row(draft):
	"""Save a Planner Draft Change row. Another person's row reaches here only shared, by a Draft
	project (:func:`_shared_draft_rows`), and ``if_owner`` would refuse it to anyone but its author
	and a System Manager; the planner's own gate and the task's write check have already run."""
	if draft.get("owner") and draft.get("owner") != frappe.session.user:
		return draft.save(ignore_permissions=True)
	return draft.save()


def _row_projects(rows):
	"""``{task: project}`` for the task rows among ``rows`` (a new-task row names its own)."""
	names = sorted({row.get("task") for row in rows if row.get("task")})
	if not names:
		return {}
	return {
		row.get("name"): row.get("project")
		for row in frappe.get_all(
			"Task", filters={"name": ["in", names]}, fields=["name", "project"], limit_page_length=0
		)
	}


def _superseded(rows, duplicates):
	"""The caller's own drafts a board-wide publish leaves alone because another scheduler's newer
	draft of the same task, on a Draft project, replaced them: as ``skipped`` entries, so the
	publish says so rather than dropping them silently."""
	shared = {row.get("task") for row in rows if row.get("shared")}
	return [
		{
			"task": row.get("task"),
			"subject": row.get("subject") or row.get("task"),
			"reason": _(
				"Someone else's newer draft of this task replaced yours. Publish it with its project."
			),
		}
		for row in duplicates
		if not row.get("shared") and row.get("task") in shared
	]


def _drafts_left(project):
	"""How many Draft rows, anyone's, are still on ``project`` (its tasks' and its new tasks'). A
	project is not Published while any are, whatever one publish could see."""
	rows = frappe.db.sql(
		"""
		SELECT COUNT(*) FROM `tabPlanner Draft Change` d
		LEFT JOIN `tabTask` t ON t.name = d.task
		WHERE d.status = %(draft)s AND (t.project = %(project)s OR d.project = %(project)s)
		""",
		{"draft": DRAFT, "project": project},
	)
	return cint(rows[0][0]) if rows else 0


def _rows_in_scope(rows, project=None):
	"""The Draft rows a publish or discard acts on: with ``project``, that project's rows (shared
	ones included); without, the caller's own rows only, as before P3."""
	if not project:
		return [row for row in rows if not row.get("shared")]
	projects = _row_projects(rows)
	return [
		row
		for row in rows
		if (row.get("project") if is_new_row(row) else projects.get(row.get("task"))) == project
	]


@contextlib.contextmanager
def _quiet_alerts(notify):
	"""While a save with a "Notify crew?" answer runs, hold back its 48-hour change alert
	(``planner_notices.queue_task_change`` skips while ``planner_publishing`` is set): the answer is
	the decision about telling people. Without an answer, nothing changes."""
	if given(notify) is None:
		yield
		return
	prior = getattr(frappe.flags, "planner_publishing", False)
	frappe.flags.planner_publishing = True
	try:
		yield
	finally:
		frappe.flags.planner_publishing = prior


def _with_notice(result, notify, pairs):
	"""``result`` with ``"notified"`` once the save is made: the people whose bookings moved told
	(``_notify_publish``, never the person editing) when the answer is Notify, nobody otherwise.
	``pairs`` are ``[{"name", "before": (state, crew), "after": (state, crew)}]``."""
	if result.get("needs_reason"):
		return result
	spans = [engine.task_span(side[0]) for pair in pairs for side in (pair["before"], pair["after"]) if side]
	choice = notify_choice(notify, spans, getdate(nowdate()))
	if choice is None:
		return result
	result["notified"] = _notify_publish(pairs) if choice and pairs else 0
	return result


def _apply_notified(doc, notify, **kwargs):
	""":func:`_apply` with a "Notify crew?" answer (see :func:`save_task`). The tasks that follow
	(``dependents``) are in the same notice: one per person, whatever moved."""
	if given(notify) is None:
		return _apply(doc, **kwargs)
	before = (_state(doc), _current_crew(doc))
	followers = []
	with _quiet_alerts(notify):
		result = _apply(doc, pairs=followers, **kwargs)
	pair = {"name": doc.name, "before": before, "after": (_state(doc), _current_crew(doc))}
	return _with_notice(result, notify, [pair, *followers])


def _schedule_project(project):
	"""The project a schedule call names, after the planner's checks: the role gate, Task write
	(what publishing and every planner save need), the project existing, and write permission on
	that Project (publishing and resetting a baseline both write to it)."""
	_require_planner()
	project = given(project)
	if not project or not frappe.db.exists("Project", project):
		frappe.throw(_("Pick a project."))
	if not frappe.has_permission("Task", "write"):
		frappe.throw(_("You cannot change Tasks."), frappe.PermissionError)
	if not frappe.has_permission("Project", "write", doc=project):
		frappe.throw(_("You cannot change this project."), frappe.PermissionError)
	if not _has_schedule_columns():
		frappe.throw(_("The schedule fields are not installed yet. Run bench migrate."))
	return project


def _project_tasks(project):
	"""The project's Task rows with what a baseline copy reads."""
	return frappe.get_all(
		"Task",
		filters={"project": project},
		fields=[
			"name",
			"status",
			"exp_start_date",
			"exp_end_date",
			"custom_start_datetime",
			"custom_end_datetime",
			BASELINE_START,
			BASELINE_END,
		],
		limit_page_length=0,
	)


def _write_baseline(changes):
	for name, values in changes:
		frappe.db.set_value("Task", name, values, update_modified=False)


def _project_state(project):
	row = frappe.db.get_value(
		"Project",
		project,
		["custom_schedule_status", "custom_schedule_published_on", "custom_baseline_set_on"],
		as_dict=True,
	)
	return project_schedule(row or {})


def _project_comment(project, text):
	"""A line on the project's timeline. Never stops the call that wrote it."""
	try:
		frappe.get_doc("Project", project).add_comment("Info", text)
	except Exception:
		frappe.log_error(title="Project Planner: schedule comment not added", message=frappe.get_traceback())


@frappe.whitelist(methods=["POST"])
def publish_project_schedule(project, reason=None):
	"""Publish one project's schedule: **Publish…** on the project row (D8).

	First the project's drafts are published (:func:`publish_drafts` with ``project``: the caller's
	and, on a Draft project, everyone's; one conflict check and one ``reason`` for the batch; one
	notice per person whose bookings moved). When that asks for a reason, its answer comes back
	unchanged and nothing else happens. When any draft was skipped or failed, or a Draft project
	still has Draft rows this publish did not reach (``drafts_left``), the published ones stay
	published but nothing else changes: the project stays Draft, with ``schedule.status`` saying
	so, so the page can show what is left; publishing again picks up the rest.

	Otherwise the project becomes Published (``custom_schedule_published_on`` now) and its baseline
	is set: every dated task without one gets its first and last day copied
	(``custom_baseline_start``/``_end``), and the project's ``custom_baseline_set_on`` is stamped
	the first time a task gets one. From then on edits are live, and the page asks "Notify crew?".

	Returns :func:`publish_drafts`' answer plus ``"schedule": {"status", "published_on",
	"baseline_set_on"}`` and ``"baselined"``, the number of tasks given a baseline.
	"""
	project = _schedule_project(project)
	result = publish_drafts(reason=reason, project=project)
	if result.get("needs_reason"):
		return result
	state = _project_state(project)
	# Another scheduler's draft that this publish could not see (beyond the read limit, say) still
	# belongs to the schedule: a Draft project is not Published while any is left.
	left = _drafts_left(project) if state["status"] == SCHEDULE_DRAFT else 0
	if result.get("skipped") or result.get("failed") or left:
		result.update(schedule=state, baselined=0, drafts_left=left)
		return result
	now = frappe.utils.now_datetime()
	changes = baseline_changes(_project_tasks(project))
	_write_baseline(changes)
	values = {"custom_schedule_status": SCHEDULE_PUBLISHED, "custom_schedule_published_on": now}
	if changes and not state["baseline_set_on"]:
		values["custom_baseline_set_on"] = now
	frappe.db.set_value("Project", project, values, update_modified=False)
	_project_comment(
		project,
		_(
			"Schedule published on the Project Planner by {0}: {1} task(s) published, {2} given a baseline."
		).format(
			frappe.utils.escape_html(frappe.utils.get_fullname(frappe.session.user)),
			len(result.get("published") or []),
			len(changes),
		),
	)
	result.update(schedule=_project_state(project), baselined=len(changes))
	return result


@frappe.whitelist(methods=["POST"])
def reset_baseline(project, dry_run=0):
	"""**Reset baseline** (Gantt and the project menu), and the first **Set baseline** of a project
	that has none: copy every task's days now into its baseline (D5).

	``dry_run=1`` writes nothing and answers how many tasks would change, for the confirmation that
	names it. Otherwise each task whose baseline is not its days now is rewritten (an undated task
	loses its baseline), and the project's ``custom_baseline_set_on`` is stamped. The schedule state
	is not touched: a re-plan is not a publish. Returns ``{"changed": n, "tasks": [names],
	"schedule": {...}}``.
	"""
	project = _schedule_project(project)
	changes = baseline_changes(_project_tasks(project), overwrite=True)
	names = [name for name, _values in changes]
	if cint(given(dry_run)):
		return {"changed": len(changes), "tasks": names, "schedule": _project_state(project)}
	_write_baseline(changes)
	frappe.db.set_value(
		"Project", project, "custom_baseline_set_on", frappe.utils.now_datetime(), update_modified=False
	)
	_project_comment(
		project,
		_("Baseline reset on the Project Planner by {0}: {1} task(s) changed.").format(
			frappe.utils.escape_html(frappe.utils.get_fullname(frappe.session.user)), len(changes)
		),
	)
	return {"changed": len(changes), "tasks": names, "schedule": _project_state(project)}
