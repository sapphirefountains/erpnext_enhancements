"""Kremio's time clock on Sapphire's tables (v1.912.0): ``workforce/time_clock.py`` and its adapter.

What must hold, and why each is worth a test:

1. **Decision D, applied here too.** An offline clock event more than 12 hours old is refused, one
   before the person's latest event (from any client) is refused, and one that arrived more than 10
   minutes late is recorded but held for approval. All on epoch ms, so a daylight-saving change
   neither adds nor removes an hour of lateness. A clock-out more than 12 hours old is the one
   exception: it is held, never refused (v1.912.0).
2. **No point after a clock-out made elsewhere.** The kiosk, a manager or the hourly auto-close can
   end an interval while the phone still believes it is open. ``open_spans`` must show the end at
   once, and ``points`` must refuse a later point itself (``outside_interval``) rather than trust
   Kremio Connect's filter. A point from a pause is refused the same way.
3. **Self only.** ``user`` must be the session user, and an interval that is not the caller's is
   answered as if it did not exist.
4. **Points stored once, with the right source,** each answered exactly once.
5. **A photo upload only onto the caller's own interval and a photo registered on it,** an image by
   name and by content.
6. **Consent to the current notice version only,** and ``tracking_spans`` judging each point by the
   switch and the notice in force at its own time, from the Tracking Setting Change rows the
   settings save writes.
7. **Kremio Connect is optional.** The adapter imports without it, nothing else in the app imports
   the adapter or Kremio Connect, and the hook entries point at what exists.
8. **The kiosk PWA's ``log_time`` is unchanged.** Same signature, same behavior, now through
   ``_log_time``, which only server code can give a time, a hold or a source.

Bench-free: the real ``workforce/time_clock.py`` runs over a stand-in ``frappe`` and small fake tables;
the kiosk helpers it calls are cut out of ``api/time_kiosk.py`` with ``ast`` where the test depends on
their real behavior (the pause log, the point-id handling, ``log_time``/``_log_time``) and faked
where it does not.

Run: python -m unittest erpnext_enhancements.tests.test_kremio_time_clock
"""

import ast
import importlib
import json
import re
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

APP = Path(__file__).resolve().parents[1]
TIME_KIOSK = APP / "api" / "time_kiosk.py"
CORE_MODULE = "erpnext_enhancements.workforce.time_clock"
SETTINGS_MODULE = "erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings"
ADAPTER_MODULE = "erpnext_enhancements.kremio_actions.time_clock"
HOOKS = APP / "hooks.py"
WORKFORCE = APP / "workforce"
SETTINGS_JSON = WORKFORCE / "doctype" / "time_kiosk_settings" / "time_kiosk_settings.json"
SETTINGS_PY = WORKFORCE / "doctype" / "time_kiosk_settings" / "time_kiosk_settings.py"
CONSENT_JSON = WORKFORCE / "doctype" / "time_clock_consent" / "time_clock_consent.json"
JOB_INTERVAL_JSON = WORKFORCE / "doctype" / "job_interval" / "job_interval.json"
PATCHES_TXT = APP / "patches.txt"
PATCH = APP / "patches" / "backfill_time_clock_notice_defaults.py"
PHOTO_GATE = WORKFORCE / "photo_gate.py"
TRACKING_CHANGE = WORKFORCE / "doctype" / "tracking_setting_change"

ZONE = "America/Denver"
USER = "tech@example.com"
OTHER_USER = "other@example.com"
EMPLOYEE = "HR-EMP-0001"
OTHER_EMPLOYEE = "HR-EMP-0002"
INTERVAL = "JI-0001"
OTHER_INTERVAL = "JI-0002"
UID = "6f1c2a8e-0d3b-4c55-9b1a-2e7f4d9c8a10"

SETTINGS = {
	"enable_tracking": 1,
	"distance_filter_m": 25,
	"heartbeat_seconds": 300,
	"min_accuracy_m": 100,
	"anchor_accuracy_m": 50,
	"max_batch_size": 50,
	"high_accuracy": 0,
	"auto_close_after_hours": 14,
	"keep_low_accuracy_fixes": 1,
	"require_job_photos": 1,
	"allow_photo_skip": 1,
	"require_skip_reason": 1,
	"tracking_policy_version": "2",
	"tracking_consent_text": "**Notice**",
	"default_time_category": "Labor",
}


def L(text, fold=0):
	"""A naive site-local datetime, as a Datetime column holds it."""
	return datetime.fromisoformat(text).replace(fold=fold)


def M(text, fold=0):
	"""Epoch ms of a site-local wall time."""
	return int(L(text, fold).replace(tzinfo=ZoneInfo(ZONE)).timestamp() * 1000)


# --------------------------------------------------------------------------- the stand-in frappe


class ValidationError(Exception):
	"""``frappe.ValidationError``."""


class FrappePermissionError(Exception):
	"""``frappe.PermissionError``."""


class UniqueValidationError(ValidationError):
	"""``frappe.UniqueValidationError``."""


STATE = {}


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key) from None


_COMPARE = {
	"<": lambda a, b: a < b,
	">": lambda a, b: a > b,
	"<=": lambda a, b: a <= b,
	">=": lambda a, b: a >= b,
}


def _matches(row, filters):
	for key, wanted in (filters or {}).items():
		value = row.get(key)
		if isinstance(wanted, list | tuple):
			op, arg = wanted
			if op == "in" and value not in arg:
				return False
			if op == "is" and arg == "set" and not value:
				return False
			if op in _COMPARE and (value is None or not _COMPARE[op](value, arg)):
				return False
		elif value != wanted:
			return False
	return True


def _pick(row, fieldname, as_dict):
	if isinstance(fieldname, list | tuple):
		values = _Dict({f: row.get(f) for f in fieldname})
		return values if as_dict else tuple(values.values())
	return _Dict({fieldname: row.get(fieldname)}) if as_dict else row.get(fieldname)


class _Db:
	def get_value(self, doctype, filters=None, fieldname="name", as_dict=False, for_update=False, **kwargs):
		if doctype == "Employee":
			if not isinstance(filters, dict):
				return filters  # the locking read of an Employee that exists
			found = STATE["employees"].get(filters.get("user_id"))
			if not found:
				return None
			return _pick({"name": found[0], "employee_name": found[1]}, fieldname, as_dict)
		if doctype == "Job Interval":
			if isinstance(filters, str):
				row = STATE["intervals"].get(filters)
			else:
				row = next((r for r in STATE["intervals"].values() if _matches(r, filters)), None)
			return _pick(row, fieldname, as_dict) if row else None
		if doctype == "Task":
			return STATE["tasks"].get(filters)
		if doctype == "File":
			found = next((f for f in STATE["files"] if f["name"] == filters), None)
			return found and found.get(fieldname)
		if doctype == "Timesheet Detail":
			# timesheet_lock's read: the Timesheet line of an interval, and whether it is submitted.
			assert filters["parenttype"] == "Timesheet", filters
			found = STATE["timesheet_lines"].get(filters["custom_job_interval"])
			return _pick(found, fieldname, as_dict) if found else None
		raise AssertionError(f"unexpected get_value({doctype!r}, {filters!r})")

	def sql(self, query, values=None, *args, **kwargs):
		STATE["sql"].append(" ".join(query.split()))
		if "select pause_log" in query:
			rows = [r for r in STATE["intervals"].values() if r["employee"] == values["employee"]]
			rows.sort(key=lambda r: r.get("start_time") or datetime.min, reverse=True)
			return [(rows[0].get("pause_log"),)] if rows else []
		if "max(start_time)" in query:
			rows = [r for r in STATE["intervals"].values() if r["employee"] == values["employee"]]

			def latest(field):
				found = [r[field] for r in rows if r.get(field)]
				return max(found) if found else None

			return [(latest("start_time"), latest("end_time"), latest("last_pause_time"))]
		raise AssertionError(query)

	def has_column(self, doctype, column):
		if (doctype, column) == ("Job Interval", "pause_log"):
			return STATE["has_pause_log"]
		if (doctype, column) == ("Time Kiosk Log", "client_id"):
			return STATE["has_client_id"]
		if (doctype, column) == ("Job Interval", "photo_status"):
			return True
		if (doctype, column) in (("Job Interval", "auto_close_end"), ("Job Interval", "late_clock_out")):
			return STATE["has_auto_close"]
		if (doctype, column) == ("Timesheet Detail", "custom_job_interval"):
			return True
		raise AssertionError((doctype, column))

	def table_exists(self, doctype):
		return doctype in STATE["tables"]

	def count(self, doctype, filters=None):
		assert doctype == "Job Interval Photo" and filters["parenttype"] == "Job Interval", (doctype, filters)
		rows = (STATE["intervals"].get(filters["parent"]) or {}).get("photos") or []
		return sum(1 for r in rows if getattr(r, "upload_status", None) == filters["upload_status"])


def _get_all(doctype, filters=None, fields=None, order_by=None, limit_page_length=None, pluck=None, **kwargs):
	if doctype == "Time Kiosk Log":
		assert list(filters) == ["client_id"] and filters["client_id"][0] == "in", filters
		wanted = {str(i).lower() for i in filters["client_id"][1]}
		return [
			r["client_id"] for r in STATE["logs"] if r.get("client_id") and r["client_id"].lower() in wanted
		]
	if doctype == "Job Interval":
		rows = [r for r in STATE["intervals"].values() if _matches(r, filters)]
		key = order_by.split()[0] if order_by else "name"
		rows.sort(key=lambda r: r.get(key) or datetime.min, reverse=True)
		limit = limit_page_length or kwargs.get("limit") or None
		return [_Dict({f: r.get(f) for f in fields}) for r in rows[:limit]]
	if doctype == "Time Clock Consent":
		rows = sorted((c for c in STATE["consents"] if _matches(c, filters)), key=lambda c: c["recorded_at"])
		if order_by.split(",")[0].split()[1] == "desc":
			rows.reverse()
		return [_Dict({f: c.get(f) for f in fields}) for c in rows][: limit_page_length or None]
	if doctype == "Tracking Setting Change":
		assert not filters and order_by == "changed_at asc, creation asc", (filters, order_by)
		rows = sorted(STATE["setting_changes"], key=lambda r: r["changed_at"])
		return [_Dict({f: r.get(f) for f in fields}) for r in rows][: limit_page_length or None]
	raise AssertionError(doctype)


class _IntervalDoc:
	"""A Job Interval document over its fake row."""

	def __init__(self, row):
		object.__setattr__(self, "row", row)

	def __getattr__(self, key):
		return self.row.get(key)

	def __setattr__(self, key, value):
		self.row[key] = value

	def get(self, key, default=None):
		return self.row.get(key, default)

	def set(self, key, value):
		self.row[key] = value

	def save(self, ignore_permissions=False):
		STATE["saved"].append(self.row.get("name"))
		STATE["saved_rows"].append(dict(self.row))
		STATE["order"].append("save")

	def insert(self, ignore_permissions=False):
		self.row.setdefault("name", f"JI-NEW-{len(STATE['intervals']) + 1}")
		STATE["intervals"][self.row["name"]] = self.row
		STATE["inserted"].append(self.row["name"])


class _NewDoc:
	def __init__(self, values):
		self.values = dict(values)
		self.name = None
		self.file_url = None

	def insert(self, ignore_permissions=False):
		doctype = self.values["doctype"]
		if doctype == "Time Kiosk Log":
			client_id = self.values.get("client_id")
			taken = client_id is not None and any(
				(r.get("client_id") or "").lower() == client_id.lower() for r in STATE["logs"]
			)
			if client_id is not None and (STATE["race"] or taken):
				STATE["messages"].append("Client ID must be unique")
				raise UniqueValidationError("Time Kiosk Log")
			STATE["logs"].append(self.values)
		elif doctype == "Time Clock Consent":
			STATE["consents"].append(self.values)
		elif doctype == "Tracking Setting Change":
			STATE["setting_changes"].append(self.values)
		elif doctype == "Error Log":
			STATE["error_logs"].append(dict(self.values))
		elif doctype == "File":
			self.name = f"FILE-{len(STATE['files']) + 1:04d}"
			self.file_url = f"/private/files/{self.values['file_name']}"
			STATE["files"].append({**self.values, "name": self.name, "file_url": self.file_url})
		else:
			raise AssertionError(doctype)
		return self

	def deferred_insert(self):
		assert self.values["doctype"] == "Error Log", self.values
		STATE["error_logs"].append({**self.values, "deferred": True})


def _get_doc(arg, name=None, for_update=False):
	if isinstance(arg, dict):
		return _NewDoc(arg)
	if arg == "Job Interval":
		if for_update:
			STATE["locked"].append(name)
		return _IntervalDoc(STATE["intervals"][name])
	raise AssertionError(arg)


def _throw(message, exc=None, *args, **kwargs):
	raise (exc or ValidationError)(message)


def _cint(value):
	try:
		return int(float(value or 0))
	except (TypeError, ValueError):
		return 0


def _flt(value):
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def _get_datetime(value):
	if value is None or isinstance(value, datetime):
		return value
	return datetime.fromisoformat(str(value))


def _make_frappe():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *args, **kwargs: text
	frappe.db = _Db()
	frappe.get_all = _get_all
	frappe.get_doc = _get_doc
	frappe.throw = _throw
	frappe.whitelist = lambda *args, **kwargs: lambda fn: fn
	frappe.log_error = lambda *args, **kwargs: STATE["errors"].append({"args": args, **kwargs})
	frappe.flags = types.SimpleNamespace(read_only=False)
	frappe.clear_last_message = lambda: STATE["messages"].pop()
	frappe.session = types.SimpleNamespace(user=USER)
	frappe.local = types.SimpleNamespace(request=None)
	frappe.ValidationError = ValidationError
	frappe.PermissionError = FrappePermissionError
	frappe.UniqueValidationError = UniqueValidationError
	utils = types.ModuleType("frappe.utils")
	utils.cint = _cint
	utils.flt = _flt
	utils.get_datetime = _get_datetime
	utils.get_system_timezone = lambda: ZONE
	utils.now_datetime = lambda: STATE["now"]
	frappe.utils = utils
	return frappe, utils


# --------------------------------------------------------------------------- kiosk code, cut and faked


def _defined(tree):
	out = {}
	for node in tree.body:
		if isinstance(node, ast.FunctionDef):
			out[node.name] = node
		elif isinstance(node, ast.Assign):
			for target in node.targets:
				if isinstance(target, ast.Name):
					out[target.id] = node
	return out


def _cut(path, wanted, namespace):
	"""Run the top-level ``wanted`` names of ``path`` in ``namespace``, in source order."""
	tree = ast.parse(path.read_text(encoding="utf-8"))
	defined = _defined(tree)
	missing = set(wanted) - set(defined)
	if missing:
		raise AssertionError(f"not in {path.name}: {sorted(missing)}")
	nodes = [n for n in tree.body if any(n is defined[name] for name in wanted)]
	exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
	return namespace


KIOSK_REAL = (
	"TRACKED_STATUSES",
	"_CLIENT_ID_PATTERN",
	"_storable_client_id",
	"_client_id_column_exists",
	"_known_client_ids",
	"_pause_log_entries",
	"_pause_log_opened",
	"_pause_log_closed",
)


#: The kiosk's end-anchor rules, run for real; only the distance itself is faked.
KIOSK_END_ANCHOR = ("_valid_coords", "_distance_to_site", "_is_offsite")


def _fake_kiosk(frappe):
	kiosk = types.ModuleType("fake_time_kiosk")
	namespace = _cut(TIME_KIOSK, KIOSK_REAL, {"frappe": frappe, "json": json, "re": re})
	for name in KIOSK_REAL:
		setattr(kiosk, name, namespace[name])
	anchor = _cut(
		TIME_KIOSK,
		KIOSK_END_ANCHOR,
		{"flt": _flt, "cint": _cint, "haversine_m": lambda *coords: STATE["distance"]},
	)
	for name in KIOSK_END_ANCHOR:
		setattr(kiosk, name, anchor[name])

	def stamp_tracking_health(doc, settings=None):
		STATE["health"].append((doc.get("name"), doc.get("end_time")))
		STATE["order"].append("health")
		doc.set("tracking_health", f"scored to {doc.get('end_time')}")

	def resync_interval_timesheet(doc):
		STATE["resynced"].append((doc.get("name"), doc.get("end_time"), doc.get("edit_approval")))
		STATE["order"].append("resync")
		return True

	def log_time(**kwargs):
		STATE["log_time_calls"].append(kwargs)
		return {"status": "success", "offsite": STATE["offsite"]}

	def require_project_read(name):
		if name in STATE["unreadable"]:
			raise FrappePermissionError(name)

	def record_job_photo(**kwargs):
		STATE["photo_calls"].append(kwargs)
		rows = STATE["intervals"][kwargs["job_interval"]]["photos"]
		row = next((r for r in rows if r.client_uid == kwargs["client_uid"]), None)
		if row is None:
			row = _photo(kwargs["client_uid"], "Pending")
			rows.append(row)
		if kwargs.get("file_name"):
			row.upload_status, row.file_doc = "Uploaded", kwargs["file_name"]
		elif kwargs.get("upload_failed"):
			row.upload_status = "Failed"
		# The kiosk's own count includes Pending; the provider must not pass it on.
		return {"upload_status": row.upload_status, "photos_captured": 99}

	kiosk._log_time = log_time
	kiosk._require_project_read = require_project_read
	kiosk._touch_interval_fixes = lambda name, count, latest: STATE["touched"].append((name, count, latest))
	kiosk._worked_seconds = lambda row: 3600
	kiosk.get_current_status = lambda: STATE["current"]
	kiosk.get_kiosk_options = lambda: STATE["options"]
	kiosk.get_tasks_for_project = lambda project: [{"value": "TASK-1", "label": "Pour the basin"}]
	kiosk.record_job_photo = record_job_photo
	kiosk.get_shift_summary = lambda: STATE["shift"]
	kiosk._stamp_tracking_health = stamp_tracking_health
	kiosk.resync_interval_timesheet = resync_interval_timesheet
	return kiosk


def _fake_photo_gate():
	gate = types.ModuleType("erpnext_enhancements.workforce.photo_gate")

	def photos_captured(doc):
		# photo_gate's own rule: Pending and Uploaded count, Failed doesn't.
		rows = getattr(doc, "photos", None) or []
		return sum(
			1 for r in rows if (getattr(r, "upload_status", None) or "Pending") in ("Pending", "Uploaded")
		)

	def check(doc, skip_reason=None, settings=None):
		STATE["gate_saw"].append(sorted(getattr(r, "upload_status", None) for r in doc.photos or []))
		# The real gate's verdicts: off, enough photos, short with a reason, or a refusal.
		if not STATE["gate_on"]:
			return "Not Required"
		if photos_captured(doc) >= 2:
			return "Captured"
		if skip_reason:
			return "Skipped"
		STATE["messages"].append("Take a photo first")
		raise ValidationError("Take a photo first")

	gate.check = check
	gate.STATUS_CAPTURED, gate.STATUS_SKIPPED, gate.STATUS_NOT_REQUIRED = (
		"Captured",
		"Skipped",
		"Not Required",
	)
	gate.minimum_photos = lambda settings=None: 2
	gate.photos_captured = photos_captured
	gate.gate_enabled = lambda settings: bool(_cint(settings.get("require_job_photos")))
	gate.bootstrap_payload = lambda settings: {
		"require_job_photos": _cint(settings.get("require_job_photos")),
		"min_photos_per_interval": 2,
		"allow_photo_skip": 1,
		"require_skip_reason": 1,
	}
	return gate


def _fake_time_edits():
	edits = types.ModuleType("erpnext_enhancements.workforce.time_edits")

	def record_edit(doc, added=False, waits=None):
		STATE["held"].append(
			{
				"added": added,
				"status": doc.get("status"),
				"end_time": doc.get("end_time"),
				"inserted": doc.get("name") in STATE["intervals"],
				**({"waits": waits} if waits is not None else {}),
			}
		)
		doc.set("edit_approval", "Waiting")

	edits.record_edit = record_edit
	edits.is_held = lambda doc: (doc.get("edit_approval") or "") in ("Waiting", "Sent Back")
	return edits


class _Refused(Exception):
	def __init__(self, reason, message, details):
		super().__init__(message)
		self.reason, self.message, self.details = reason, message, details


class _InvalidInput(Exception):
	def __init__(self, message, *, details=None):
		super().__init__(message)
		self.details = details


def _fake_kremio():
	kremio = types.ModuleType("kremio_connect")
	timeclock = types.ModuleType("kremio_connect.timeclock")
	models = types.ModuleType("kremio_connect.timeclock.models")
	actions = types.ModuleType("kremio_connect.actions")
	errors = types.ModuleType("kremio_connect.actions.errors")

	class TimeClockProvider:
		title = ""
		protocol = "1"
		features = frozenset()

	timeclock.TimeClockProvider = TimeClockProvider
	timeclock.refuse = lambda reason, message, **details: _Refused(reason, message, details)
	errors.InvalidInput = _InvalidInput
	return {
		"kremio_connect": kremio,
		"kremio_connect.timeclock": timeclock,
		"kremio_connect.timeclock.models": models,
		"kremio_connect.actions": actions,
		"kremio_connect.actions.errors": errors,
	}


# --------------------------------------------------------------------------- module setup

FRAPPE = None
TC = None
KIOSK = None
SETTINGS_CTL = None
_SAVED_MODULES = {}
_SWAPPED = (
	"frappe",
	"frappe.utils",
	CORE_MODULE,
	ADAPTER_MODULE,
	SETTINGS_MODULE,
	"erpnext_enhancements.workforce.photo_gate",
	"erpnext_enhancements.workforce.time_edits",
	"erpnext_enhancements.workforce.timesheet_lock",
	"erpnext_enhancements.workforce.kremio_sign_out",
	"kremio_connect",
	"kremio_connect.timeclock",
	"kremio_connect.timeclock.models",
	"kremio_connect.actions",
	"kremio_connect.actions.errors",
)
_PACKAGE_ATTRS = ("photo_gate", "time_edits", "time_clock", "timesheet_lock", "kremio_sign_out")
_SAVED_ATTRS = {}


def _settings_controller(frappe):
	"""The settings controller's history writer, cut from its real source (its ``Document`` class
	needs a bench), as the module ``time_clock`` imports ``tracking_state`` from."""
	module = types.ModuleType(SETTINGS_MODULE)
	namespace = _cut(
		SETTINGS_PY,
		("DEFAULTS", "tracking_state", "record_tracking_change"),
		{"frappe": frappe},
	)
	for name in ("DEFAULTS", "tracking_state", "record_tracking_change"):
		setattr(module, name, namespace[name])
	return module


def setUpModule():
	global FRAPPE, TC, KIOSK, SETTINGS_CTL
	for name in _SWAPPED:
		_SAVED_MODULES[name] = sys.modules.pop(name, None)
	import erpnext_enhancements.workforce as workforce_package

	for attr in _PACKAGE_ATTRS:
		_SAVED_ATTRS[attr] = workforce_package.__dict__.pop(attr, None)

	FRAPPE, utils = _make_frappe()
	sys.modules["frappe"] = FRAPPE
	sys.modules["frappe.utils"] = utils
	gate, edits = _fake_photo_gate(), _fake_time_edits()
	sys.modules["erpnext_enhancements.workforce.photo_gate"] = gate
	sys.modules["erpnext_enhancements.workforce.time_edits"] = edits
	workforce_package.photo_gate = gate
	workforce_package.time_edits = edits
	SETTINGS_CTL = _settings_controller(FRAPPE)
	sys.modules[SETTINGS_MODULE] = SETTINGS_CTL

	TC = importlib.import_module(CORE_MODULE)
	KIOSK = _fake_kiosk(FRAPPE)
	TC._time_kiosk = lambda: KIOSK
	TC._settings = lambda: dict(STATE["settings"])


def tearDownModule():
	import erpnext_enhancements.workforce as workforce_package

	for name in _SWAPPED:
		sys.modules.pop(name, None)
		if _SAVED_MODULES.get(name) is not None:
			sys.modules[name] = _SAVED_MODULES[name]
	for attr in _PACKAGE_ATTRS:
		workforce_package.__dict__.pop(attr, None)
		if _SAVED_ATTRS.get(attr) is not None:
			setattr(workforce_package, attr, _SAVED_ATTRS[attr])


def _reset(**overrides):
	STATE.clear()
	STATE.update(
		now=L("2026-12-11 12:00:00"),
		employees={USER: (EMPLOYEE, "Field Tech"), OTHER_USER: (OTHER_EMPLOYEE, "Other Tech")},
		intervals={},
		logs=[],
		consents=[],
		setting_changes=[],
		tables={"Time Clock Consent", "Tracking Setting Change"},
		files=[],
		tasks={"TASK-1": "PROJ-1", "TASK-9": "PROJ-9"},
		settings=dict(SETTINGS),
		has_pause_log=True,
		has_client_id=True,
		messages=[],
		errors=[],
		log_time_calls=[],
		touched=[],
		photo_calls=[],
		held=[],
		saved=[],
		saved_rows=[],
		order=[],
		locked=[],
		health=[],
		resynced=[],
		timesheet_lines={},
		has_auto_close=True,
		distance=40,
		inserted=[],
		race=False,
		gate_on=False,
		gate_saw=[],
		sql=[],
		error_logs=[],
		offsite={"flagged": False, "distance_m": 12, "radius_m": 150, "site": "Plaza fountain"},
		unreadable=set(),
		current={},
		options={},
		shift={},
	)
	STATE.update(overrides)
	FRAPPE.session.user = USER
	FRAPPE.local.request = None
	FRAPPE.flags.read_only = False


def _interval(name=INTERVAL, employee=EMPLOYEE, status="Open", start="2026-12-11 08:00:00", **fields):
	row = {
		"name": name,
		"employee": employee,
		"status": status,
		"start_time": L(start),
		"end_time": None,
		"last_pause_time": None,
		"pause_log": None,
		"photos": [],
	}
	for key, value in fields.items():
		row[key] = L(value) if key in ("end_time", "last_pause_time") and isinstance(value, str) else value
	STATE["intervals"][name] = row
	return row


def _photo(uid, status, file_doc=None):
	return types.SimpleNamespace(client_uid=uid, upload_status=status, file_doc=file_doc)


def _log(*pairs):
	return json.dumps([[p, r] for p, r in pairs])


def _fix(uid, when, source="background", accuracy=8.0, **fields):
	fix = {
		"uid": uid,
		"t_ms": M(when),
		"lat": 40.76,
		"lng": -111.89,
		"accuracy_m": accuracy,
		"source": source,
	}
	fix.update(fields)
	return fix


DEVICE = {
	"permission": "always",
	"precise": True,
	"os": "Android 15",
	"model": "Pixel 9",
	"app_version": "1.4.0",
}


# --------------------------------------------------------------------------- 1. decision D


class EventTimeRules(unittest.TestCase):
	def setUp(self):
		_reset()
		self.now = M("2026-12-11 12:00:00")

	def check(self, at_ms, received_ms, online=False, review=False, latest=None):
		return TC.check_event_time(at_ms, received_ms, online, review, latest, self.now)

	def test_no_bad_number_becomes_a_time(self):
		for bad in (float("nan"), float("inf"), "1765476000000", None, True, -1, 0):
			with self.subTest(bad=bad), self.assertRaises(TC.BadInput):
				TC.ms_to_site_naive(bad)
		self.assertEqual(TC.ms_to_site_naive(M("2026-12-11 11:59:30")), L("2026-12-11 11:59:30"))

	def test_online_event_is_recorded_at_its_time_without_a_hold(self):
		at = M("2026-12-11 11:59:30")
		self.assertEqual(self.check(at, self.now, online=True), (at, False))

	def test_offline_event_twelve_hours_old_is_kept_and_held(self):
		at = self.now - 12 * 3600 * 1000
		self.assertEqual(self.check(at, self.now), (at, True))

	def test_offline_event_older_than_twelve_hours_is_refused(self):
		with self.assertRaises(TC.Refusal) as caught:
			self.check(self.now - 12 * 3600 * 1000 - 1, self.now)
		self.assertEqual(caught.exception.reason, "event_too_old")
		self.assertEqual(caught.exception.details, {"max_age_minutes": 720})

	def test_a_clock_out_older_than_twelve_hours_is_held_not_refused(self):
		# The operations manager, 2026-12-14: refusing it left the person on the clock until the
		# auto-close guessed an end. Held, the time the phone recorded reaches a manager.
		at = self.now - 30 * 3600 * 1000
		self.assertEqual(
			TC.check_event_time(at, self.now, False, False, None, self.now, kind="out"), (at, True)
		)
		for kind in ("in", "pause", "resume", "switch", None):
			with self.subTest(kind=kind):
				with self.assertRaises(TC.Refusal) as caught:
					TC.check_event_time(at, self.now, False, False, None, self.now, kind=kind)
				self.assertEqual(caught.exception.reason, "event_too_old")

	def test_a_late_clock_out_before_the_latest_event_is_still_out_of_order(self):
		at = self.now - 13 * 3600 * 1000
		with self.assertRaises(TC.Refusal) as caught:
			TC.check_event_time(at, self.now, False, False, at + 1, self.now, kind="out")
		self.assertEqual(caught.exception.reason, "event_out_of_order")

	def test_ten_minutes_late_is_applied_and_one_ms_more_is_held(self):
		self.assertEqual(self.check(self.now - 600_000, self.now)[1], False)
		self.assertEqual(self.check(self.now - 600_001, self.now)[1], True)

	def test_an_event_kremio_connect_flagged_is_held_even_online(self):
		self.assertTrue(self.check(self.now - 1000, self.now, online=True, review=True)[1])

	def test_an_event_before_the_latest_one_is_refused_out_of_order(self):
		latest = M("2026-12-11 10:30:00")
		with self.assertRaises(TC.Refusal) as caught:
			self.check(M("2026-12-11 10:15:00"), self.now, latest=latest)
		self.assertEqual(caught.exception.reason, "event_out_of_order")
		self.assertEqual(caught.exception.details["last_event_at"], "2026-12-11T10:30:00-07:00")
		self.assertEqual(self.check(latest, self.now, latest=latest)[0], latest)

	# ---- a live tap (v1.914.2, the kremio-connect#44 review's R2-L2)

	def test_an_online_event_just_before_the_latest_one_is_moved_to_it(self):
		latest = self.now - 20_000
		self.assertEqual(self.check(self.now - 30_000, self.now, online=True, latest=latest), (latest, False))
		# For every kind, a clock-out included: with auto_close_end, Kremio Connect leaves a
		# clock-out's order to this check, so the move happens here or nowhere.
		for kind in ("in", "pause", "resume", "switch", "out", None):
			with self.subTest(kind=kind):
				self.assertEqual(
					TC.check_event_time(
						self.now - 30_000, self.now, True, False, latest, self.now, kind=kind
					),
					(latest, False),
				)
		# One Kremio Connect flagged keeps its hold.
		self.assertEqual(
			self.check(self.now - 30_000, self.now, online=True, review=True, latest=latest), (latest, True)
		)

	def test_the_move_is_at_most_two_minutes_and_never_past_the_sites_clock(self):
		latest = self.now - 1
		self.assertEqual(TC.ONLINE_TOLERANCE_MS, 120_000)
		self.assertEqual(self.check(self.now - 120_000, self.now, online=True, latest=latest)[0], latest)
		# Further back than an online event's phone time can be: not a live tap, whatever it says.
		with self.assertRaises(TC.Refusal) as caught:
			self.check(self.now - 120_001, self.now, online=True, latest=latest)
		self.assertEqual(caught.exception.reason, "event_out_of_order")
		# A latest event at the site's clock is moved to; one after it is refused, as Kremio Connect
		# refuses it.
		self.assertEqual(self.check(self.now - 10_000, self.now, online=True, latest=self.now)[0], self.now)
		with self.assertRaises(TC.Refusal) as caught:
			self.check(self.now - 10_000, self.now, online=True, latest=self.now + 1)
		self.assertEqual(caught.exception.reason, "event_out_of_order")

	def test_an_offline_event_before_the_latest_one_is_never_moved(self):
		with self.assertRaises(TC.Refusal) as caught:
			self.check(self.now - 30_000, self.now, latest=self.now - 20_000)
		self.assertEqual(caught.exception.reason, "event_out_of_order")

	def test_an_event_from_the_future_is_recorded_now(self):
		self.assertEqual(self.check(self.now + 60_000, self.now, online=True)[0], self.now)

	def test_spring_forward_does_not_add_an_hour_of_lateness(self):
		# 01:56 MST to 03:05 MDT reads 69 minutes on the wall clock and is 9 minutes in fact.
		at, received = M("2026-03-08 01:56:00"), M("2026-03-08 03:05:00")
		self.assertEqual(received - at, 9 * 60_000)
		self.assertEqual(self.check(at, received), (at, False))

	def test_fall_back_neither_hides_lateness_nor_reorders_events(self):
		# 01:30 MDT, received at 01:20 MST: earlier on the wall clock, 50 minutes late in fact.
		at, received = M("2026-11-01 01:30:00", fold=0), M("2026-11-01 01:20:00", fold=1)
		latest = M("2026-11-01 01:40:00", fold=0)
		self.assertEqual(received - at, 50 * 60_000)
		self.assertEqual(self.check(at, received), (at, True))
		self.assertEqual(self.check(received, received, latest=latest)[0], received)

	def test_times_that_are_not_finite_numbers_are_refused_cleanly(self):
		for bad in (float("nan"), float("inf"), "1765450800000", None, True, [1], 946_684_799_999):
			with self.subTest(value=bad), self.assertRaises(TC.BadInput):
				self.check(bad, self.now)
		with self.assertRaises(TC.BadInput):
			self.check(self.now, float("-inf"))

	def test_epoch_ms_accepts_ints_and_finite_floats(self):
		self.assertEqual(TC.epoch_ms(1_765_450_800_000), 1_765_450_800_000)
		self.assertEqual(TC.epoch_ms(1_765_450_800_000.7), 1_765_450_800_000)

	def test_offline_events_and_policy_come_from_one_place(self):
		self.assertEqual(
			TC.offline_events(), {"allowed": True, "max_age_minutes": 720, "review_after_minutes": 10}
		)
		policy = TC.policy()
		self.assertEqual(policy["accuracy"], "balanced")  # Time Kiosk Settings.high_accuracy is 0
		self.assertEqual(policy["max_shift_hours"], 14)
		STATE["settings"].update(high_accuracy=1, max_batch_size=9999)
		self.assertEqual(TC.policy()["accuracy"], "high")
		self.assertEqual(TC.policy()["max_batch"], 500)


# --------------------------------------------------------------------------- clock


class Clock(unittest.TestCase):
	def setUp(self):
		_reset()

	def event(self, at, online=True, received=None, review=False):
		return {
			"event_uid": UID,
			"event_ms": M(at),
			"at_ms": M(at),
			"received_ms": M(received) if received else M("2026-12-11 12:00:00"),
			"online": online,
			"review_required": review,
			"anchor": {
				"uid": UID,
				"t_ms": M(at),
				"lat": 40.76,
				"lng": -111.89,
				"accuracy_m": 9.0,
				"source": "anchor",
			},
		}

	def test_the_clock_event_location_is_kept_without_consent_or_tracking(self):
		# Decision M: one location at each clock-in, switch and clock-out, as the kiosk keeps,
		# whatever the trail's consent and switch say. Only the trail needs both.
		def consent(version, accepted):
			return {
				"employee": EMPLOYEE,
				"policy_version": version,
				"accepted": accepted,
				"recorded_at": L("2026-12-11 07:00:00"),
			}

		for name, tracking, consents in (
			("no answer, tracking off", 0, []),
			("declined", 1, [consent("2", 0)]),
			("accepted an older notice", 1, [consent("1", 1)]),
		):
			with self.subTest(name):
				_reset()
				STATE["settings"]["enable_tracking"] = tracking
				STATE["consents"] = consents
				self.assertIsNone(TC.status(USER)["tracking"]["consent"]["accepted_at"])
				TC.clock(USER, "in", self.event("2026-12-11 11:58:00"), target=("Project", "PROJ-1"))
				_interval()
				TC.clock(USER, "switch", self.event("2026-12-11 11:59:00"), target=("Project", "PROJ-1"))
				TC.clock(USER, "out", self.event("2026-12-11 11:59:30"))
				self.assertEqual(
					[(c["action"], c["lat"], c["lng"], c["accuracy"]) for c in STATE["log_time_calls"]],
					[(a, 40.76, -111.89, 9.0) for a in ("Start", "Switch", "Stop")],
				)

	def test_clock_in_goes_through_log_time_with_the_events_time_and_source(self):
		outcome = TC.clock(
			USER,
			"in",
			self.event("2026-12-11 11:58:00"),
			target=("Project", "PROJ-1"),
			task="TASK-1",
			activity="Labor",
		)
		self.assertEqual(
			outcome,
			{
				"held_for_review": False,
				"offsite": {
					"flagged": False,
					"distance_m": 12.0,
					"radius_m": 150.0,
					"site_title": "Plaza fountain",
				},
			},
		)
		call = STATE["log_time_calls"][-1]
		self.assertEqual(call["action"], "Start")
		self.assertEqual(call["project"], "PROJ-1")
		self.assertEqual(call["at"], L("2026-12-11 11:58:00"))
		self.assertEqual(call["via"], "Kremio")
		self.assertIsNone(call["hold_reason"])
		self.assertEqual((call["lat"], call["lng"], call["accuracy"]), (40.76, -111.89, 9.0))

	def test_a_late_offline_event_is_held_with_a_reason(self):
		outcome = TC.clock(
			USER, "in", self.event("2026-12-11 11:30:00", online=False), target=("Project", "PROJ-1")
		)
		self.assertTrue(outcome["held_for_review"])
		self.assertIn("30 minutes", STATE["log_time_calls"][-1]["hold_reason"])

	def test_an_offline_event_older_than_twelve_hours_never_reaches_log_time(self):
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(
				USER, "in", self.event("2026-12-10 23:59:00", online=False), target=("Project", "PROJ-1")
			)
		self.assertEqual(caught.exception.reason, "event_too_old")
		self.assertEqual(STATE["log_time_calls"], [])

	def test_a_clock_out_older_than_twelve_hours_is_recorded_and_held(self):
		_interval(start="2026-12-10 07:00:00")
		outcome = TC.clock(USER, "out", self.event("2026-12-10 16:30:00", online=False))
		self.assertTrue(outcome["held_for_review"])
		call = STATE["log_time_calls"][-1]
		self.assertEqual((call["action"], call["at"]), ("Stop", L("2026-12-10 16:30:00")))
		self.assertIn("clock-out at 2026-12-10 16:30", call["hold_reason"])
		self.assertIn("19 h 30 min later", call["hold_reason"])

	def test_a_late_clock_out_after_an_auto_close_before_v1_913_finds_nothing_to_end(self):
		# The hourly auto-close ends an interval left open past auto_close_after_hours. One closed
		# before v1.913.0 has no auto_close_end, so a clock-out that arrives after it is refused as
		# it always was, and the time is added as missed time: out of order when the auto-close put
		# the end after the phone's clock-out ...
		_interval(
			start="2026-12-10 07:00:00", status="Completed", end_time="2026-12-10 21:00:00", auto_closed=1
		)
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-10 16:30:00", online=False))
		self.assertEqual(caught.exception.reason, "event_out_of_order")
		# ... and not on the clock when it ended it earlier, at the latest point.
		_interval(
			start="2026-12-10 07:00:00", status="Completed", end_time="2026-12-10 15:00:00", auto_closed=1
		)
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-10 16:30:00", online=False))
		self.assertEqual(caught.exception.reason, "not_in")
		self.assertEqual(STATE["log_time_calls"], [])

	def test_an_offline_event_before_a_kiosk_resume_is_out_of_order(self):
		_interval(pause_log=_log(("2026-12-11 10:00:00", "2026-12-11 10:30:00")))
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "pause", self.event("2026-12-11 10:15:00", online=False))
		self.assertEqual(caught.exception.reason, "event_out_of_order")
		self.assertEqual(TC.last_event_ms(USER), M("2026-12-11 10:30:00"))

	def test_a_live_clock_out_just_after_a_kiosk_resume_is_recorded_at_the_resume(self):
		# The kremio-connect#44 review's R2-L2: the kiosk resumed at 11:59:40, and the phone, whose
		# clock runs 40 s slow, tapped clock-out a moment later. Offline, the tap is still refused,
		# and nothing changes ...
		_interval(pause_log=_log(("2026-12-11 11:30:00", "2026-12-11 11:59:40")))
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-11 11:59:20", online=False))
		self.assertEqual(caught.exception.reason, "event_out_of_order")
		self.assertEqual(STATE["log_time_calls"], [])
		# ... and online it is recorded at the resume's time, not held.
		outcome = TC.clock(USER, "out", self.event("2026-12-11 11:59:20"))
		self.assertFalse(outcome["held_for_review"])
		call = STATE["log_time_calls"][-1]
		self.assertEqual(
			(call["action"], call["at"], call["hold_reason"]), ("Stop", L("2026-12-11 11:59:40"), None)
		)

	def test_the_last_event_times_are_a_locking_read_inside_clock(self):
		# Kremio Connect has read before the provider runs, so under REPEATABLE READ only a locking
		# read sees a kiosk event committed after that snapshot.
		_interval(pause_log=_log(("2026-12-11 10:00:00", "2026-12-11 10:30:00")))
		TC.clock(USER, "pause", self.event("2026-12-11 11:59:00"))
		self.assertEqual(len(STATE["sql"]), 2)
		self.assertTrue(all(q.endswith("for update") for q in STATE["sql"]), STATE["sql"])
		STATE["sql"].clear()
		self.assertEqual(TC.last_event_ms(USER), M("2026-12-11 10:30:00"))  # Kremio Connect's own ask
		self.assertFalse(any("for update" in q for q in STATE["sql"]), STATE["sql"])

	def test_the_hold_note_names_the_event_its_time_and_what_it_changes(self):
		received = M("2026-12-11 11:40:00")
		note = TC._hold_reason("pause", M("2026-12-11 11:02:00"), received)
		self.assertIn("break start at 2026-12-11 11:02", note)
		self.assertIn("38 minutes later", note)
		self.assertIn("The start and end don't change; the break does.", note)
		self.assertIn(
			"break end at 2026-12-11 11:10", TC._hold_reason("resume", M("2026-12-11 11:10:00"), received)
		)
		out = TC._hold_reason("out", M("2026-12-11 11:20:00"), received)
		self.assertIn("clock-out at 2026-12-11 11:20", out)
		self.assertNotIn("break does", out)

	def test_the_hold_note_gives_hours_from_two_hours_late(self):
		received = M("2026-12-11 12:00:00")
		self.assertIn("119 minutes later", TC._hold_reason("in", received - 119 * 60_000, received))
		self.assertIn("2 h 0 min later", TC._hold_reason("in", received - 120 * 60_000, received))
		self.assertIn("26 h 5 min later", TC._hold_reason("out", received - (26 * 60 + 5) * 60_000, received))

	def test_state_refusals(self):
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-11 11:59:00"))
		self.assertEqual(caught.exception.reason, "not_in")
		_interval()
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "in", self.event("2026-12-11 11:59:00"), target=("Project", "PROJ-1"))
		self.assertEqual(caught.exception.reason, "already_in")
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "resume", self.event("2026-12-11 11:59:00"))
		self.assertEqual(caught.exception.reason, "not_paused")
		self.assertEqual(STATE["log_time_calls"], [])

	def test_only_a_readable_project_and_its_own_task_can_be_clocked_onto(self):
		with self.assertRaises(TC.BadInput):
			TC.clock(USER, "in", self.event("2026-12-11 11:59:00"), target=("Customer", "CUST-1"))
		with self.assertRaises(TC.BadInput):
			TC.clock(
				USER, "in", self.event("2026-12-11 11:59:00"), target=("Project", "PROJ-1"), task="TASK-9"
			)
		STATE["unreadable"].add("PROJ-1")
		with self.assertRaises(FrappePermissionError):
			TC.clock(USER, "in", self.event("2026-12-11 11:59:00"), target=("Project", "PROJ-1"))
		self.assertEqual(STATE["log_time_calls"], [])

	def test_the_photo_gate_refuses_with_the_numbers_and_clears_its_message(self):
		# One uploaded, one still on the phone, one given up: the kiosk would count two and let
		# this through; a clock-out from the app counts the one whose bytes are on the site.
		row = _interval(photos=[_photo("a", "Uploaded"), _photo("b", "Pending"), _photo("c", "Failed")])
		STATE["gate_on"] = True
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-11 11:59:00"))
		self.assertEqual(caught.exception.reason, "photos_required")
		self.assertEqual(
			caught.exception.details, {"min": 2, "have": 1, "allow_skip": True, "require_reason": True}
		)
		self.assertEqual(STATE["gate_saw"], [["Uploaded"]])
		self.assertEqual(STATE["messages"], [])
		self.assertEqual(STATE["log_time_calls"], [])
		TC.clock(USER, "out", self.event("2026-12-11 11:59:00"), skip_reason="Camera broken")
		call = STATE["log_time_calls"][-1]
		self.assertEqual((call["skip_reason"], call["photo_status"]), ("Camera broken", "Skipped"))
		row["photos"][1].upload_status = "Uploaded"
		TC.clock(USER, "out", self.event("2026-12-11 11:59:00"))
		call = STATE["log_time_calls"][-1]
		self.assertEqual((call["skip_reason"], call["photo_status"]), (None, "Captured"))
		TC.clock(USER, "pause", self.event("2026-12-11 11:59:00"))
		self.assertIsNone(STATE["log_time_calls"][-1]["photo_status"])

	def test_no_employee(self):
		STATE["employees"].pop(USER)
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "in", self.event("2026-12-11 11:59:00"), target=("Project", "PROJ-1"))
		self.assertEqual(caught.exception.reason, "no_employee")


# --------------------------------------------------------------------------- 2. open time and points


# --------------------------------------------------------------------------- a clock-out after the auto-close

AC_START = "2026-12-10 08:00:00"
AC_END = "2026-12-10 22:00:00"  # the auto-close's guess: start + 14 h
PHONE_OUT = "2026-12-10 17:00:00"  # the phone's clock-out, made offline
SYNCED = "2026-12-11 11:00:00"  # when it reached the site: 18 h later


def _auto_closed(name=INTERVAL, start=AC_START, end=AC_END, **fields):
	"""An interval the hourly auto-close ended at ``end`` (v1.913.0, so it has ``auto_close_end``)."""
	values = {
		"auto_closed": 1,
		"auto_close_reason": "End time = clock-in + 14 h.",
		"auto_close_end": L(end),
		"late_clock_out": None,
		"corrected": 0,
		"edit_approval": None,
		"time_edit_reason": None,
		"site_latitude": 40.7,
		"site_longitude": -111.9,
		"site_radius_m": 150,
		"end_latitude": None,
		"end_longitude": None,
		"end_accuracy": None,
		"end_distance_m": None,
		"offsite_end": None,
	}
	values["end_time"] = end
	values["status"] = "Completed"
	values.update(fields)  # an ``end_time`` here is an end somebody changed since
	return _interval(name, start=start, **values)


class LateClockOutAfterAutoClose(unittest.TestCase):
	"""A held clock-out that reached the site after the auto-close ended its interval replaces the
	auto-close's guessed end, held for approval; everything else keeps the answer it had."""

	def setUp(self):
		_reset()

	def event(self, at=PHONE_OUT, online=False, received=SYNCED, review=False, at_ms=None, **extra):
		at_ms = M(at) if at_ms is None else at_ms
		event = {
			"event_uid": UID,
			"event_ms": at_ms,
			"at_ms": at_ms,
			"received_ms": M(received),
			"online": online,
			"review_required": review,
			"anchor": {"uid": UID, "t_ms": at_ms, "lat": 40.76, "lng": -111.89, "accuracy_m": 9.0},
		}
		event.update(extra)
		return event

	def assertUntouched(self, row, end=AC_END):
		self.assertEqual(row["end_time"], L(end))
		self.assertIsNone(row["late_clock_out"])
		self.assertIn(row["edit_approval"], (None, "", "Approved", "Waiting", "Sent Back"))
		self.assertEqual(STATE["held"], [])
		self.assertEqual(STATE["saved"], [])
		self.assertEqual(STATE["resynced"], [])

	def refused(self, event, kind="out"):
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, kind, event)
		return caught.exception.reason

	# ---- what it does

	def test_a_held_clock_out_replaces_the_auto_close_end_held_for_approval(self):
		row = _auto_closed()
		outcome = TC.clock(USER, "out", self.event())
		self.assertEqual(outcome, {"held_for_review": True, "offsite": None})
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertEqual(row["late_clock_out"], L(PHONE_OUT))
		self.assertEqual(row["auto_close_end"], L(AC_END))  # the guess is kept for a send back
		self.assertEqual(row["status"], "Completed")
		self.assertEqual(row["edit_approval"], "Waiting")
		# record_edit ran before the change, so the approver sees it change from the guessed end,
		# and it waits whoever the person is.
		self.assertEqual(
			STATE["held"],
			[{"added": False, "status": "Completed", "end_time": L(AC_END), "inserted": True, "waits": True}],
		)
		self.assertEqual(STATE["locked"], [INTERVAL])  # judged on a locking read
		self.assertEqual(STATE["saved"], [INTERVAL])
		self.assertEqual(STATE["saved_rows"][0]["end_time"], L(PHONE_OUT))
		self.assertEqual(STATE["health"], [(INTERVAL, L(PHONE_OUT))])  # scored to the new end
		self.assertEqual(STATE["resynced"], [(INTERVAL, L(PHONE_OUT), "Waiting")])  # line off while held
		self.assertEqual(STATE["order"], ["health", "save", "resync"])
		self.assertEqual(STATE["log_time_calls"], [])  # never through the kiosk's clock-out
		# check_event_time is skipped: the person's latest event is never read.
		self.assertFalse(any("max(start_time)" in q for q in STATE["sql"]), STATE["sql"])

	def test_the_phone_end_anchor_and_the_kiosk_off_site_verdict_are_kept(self):
		row = _auto_closed()
		TC.clock(USER, "out", self.event())
		self.assertEqual(
			(row["end_latitude"], row["end_longitude"], row["end_accuracy"], row["end_distance_m"]),
			(40.76, -111.89, 9.0, 40),
		)
		self.assertEqual(row["offsite_end"], 0)
		_reset(distance=400)
		row = _auto_closed()
		TC.clock(USER, "out", self.event())
		self.assertEqual(row["offsite_end"], 1)
		# No anchor: the end anchor stays as the auto-close left it.
		_reset()
		row = _auto_closed()
		TC.clock(USER, "out", self.event(anchor=None))
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertEqual(
			[
				row[f]
				for f in ("end_latitude", "end_longitude", "end_accuracy", "end_distance_m", "offsite_end")
			],
			[None] * 5,
		)

	def test_the_hold_note_says_when_how_late_the_guess_and_what_approving_does(self):
		row = _auto_closed()
		TC.clock(USER, "out", self.event())
		note = row["time_edit_reason"]
		self.assertIn("clock-out at 2026-12-10 17:00", note)
		self.assertIn("18 h 0 min later", note)
		self.assertIn("ended this interval at 2026-12-10 22:00", note)
		self.assertIn("Approving sets the end to the app's clock-out, 2026-12-10 17:00", note)
		self.assertIn("sending it back keeps the auto-close's end, 2026-12-10 22:00", note)

	def test_a_clock_out_held_but_younger_than_twelve_hours_replaces_it_too(self):
		# An 8 h shift synced 7 h later: held for being late, not for being old.
		row = _auto_closed(start="2026-12-10 20:00:00", end="2026-12-11 10:00:00")
		outcome = TC.clock(USER, "out", self.event(at="2026-12-11 04:00:00", received="2026-12-11 11:00:00"))
		self.assertTrue(outcome["held_for_review"])
		self.assertEqual(row["end_time"], L("2026-12-11 04:00:00"))
		self.assertIn("7 h 0 min later", row["time_edit_reason"])

	def test_review_required_holds_an_online_clock_out_and_replaces_it(self):
		row = _auto_closed()
		received = "2026-12-10 17:00:00"
		TC.clock(USER, "out", self.event(online=True, review=True, received=received))
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertIn("0 minutes later", row["time_edit_reason"])

	# ---- the window

	def test_the_window_is_strictly_between_the_start_and_the_guessed_end(self):
		for at_ms, replaced in (
			(M(AC_START), False),
			(M(AC_START) + 1, True),
			(M(AC_END) - 1, True),
			(M(AC_END), False),
			(M(AC_START) - 60_000, False),
			(M(AC_END) + 60_000, False),
		):
			with self.subTest(at=at_ms - M(AC_START)):
				_reset()
				row = _auto_closed()
				if replaced:
					self.assertTrue(TC.clock(USER, "out", self.event(at_ms=at_ms))["held_for_review"])
					self.assertEqual(row["late_clock_out"], TC.ms_to_site_naive(at_ms))
				else:
					# The answer it always had: out of order before the guessed end, not on the
					# clock at or after it.
					reason = self.refused(self.event(at_ms=at_ms))
					self.assertEqual(reason, "event_out_of_order" if at_ms < M(AC_END) else "not_in")
					self.assertUntouched(row)

	# ---- whose end it may replace

	def test_an_interval_a_person_closed_is_left_alone(self):
		row = _auto_closed(auto_closed=0)
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row)

	def test_an_end_a_manager_changed_is_left_alone(self):
		row = _auto_closed(end_time="2026-12-10 18:00:00")
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row, end="2026-12-10 18:00:00")
		# A manager's end past the guess too: still not the auto-close's.
		_reset()
		row = _auto_closed(end_time="2026-12-10 23:00:00")
		self.refused(self.event())
		self.assertUntouched(row, end="2026-12-10 23:00:00")

	def test_an_interval_reopened_since_is_left_alone(self):
		row = _auto_closed(status="Open")
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row)
		self.assertEqual(row["status"], "Open")

	def test_a_corrected_interval_is_left_alone(self):
		row = _auto_closed(corrected=1)
		self.refused(self.event())
		self.assertUntouched(row)

	def test_an_interval_with_an_edit_waiting_or_sent_back_is_left_alone(self):
		for held in ("Waiting", "Sent Back"):
			with self.subTest(held=held):
				_reset()
				row = _auto_closed(edit_approval=held)
				self.refused(self.event())
				self.assertUntouched(row)

	def test_an_earlier_approved_edit_of_the_start_does_not_stop_it(self):
		row = _auto_closed(edit_approval="Approved", start="2026-12-10 09:00:00")
		TC.clock(USER, "out", self.event())
		self.assertEqual(row["end_time"], L(PHONE_OUT))

	def test_an_interval_closed_before_v1_913_has_no_guessed_end_and_is_left_alone(self):
		row = _auto_closed(auto_close_end=None)
		self.refused(self.event())
		self.assertUntouched(row)

	def test_another_persons_interval_is_never_found(self):
		row = _auto_closed(employee=OTHER_EMPLOYEE)
		self.assertEqual(self.refused(self.event()), "not_in")
		self.assertUntouched(row)
		# Nor counted against the person's own: theirs is still the only one.
		_reset()
		_auto_closed("JI-ELSEWHERE", employee=OTHER_EMPLOYEE)
		row = _auto_closed()
		TC.clock(USER, "out", self.event())
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertEqual(STATE["intervals"]["JI-ELSEWHERE"]["end_time"], L(AC_END))

	def test_an_on_time_clock_out_is_not_held_and_moves_nothing(self):
		for name, event in (
			("online", self.event(online=True, received="2026-12-10 17:01:00")),
			("offline, five minutes late", self.event(received="2026-12-10 17:05:00")),
		):
			with self.subTest(name):
				_reset()
				row = _auto_closed()
				self.assertEqual(self.refused(event), "event_out_of_order")
				self.assertUntouched(row)

	def test_only_a_clock_out_replaces_it(self):
		late = self.event(received="2026-12-11 02:00:00")  # held, not too old
		for kind in ("in", "pause", "resume", "switch"):
			with self.subTest(kind=kind):
				_reset()
				row = _auto_closed()
				with self.assertRaises((TC.Refusal, TC.BadInput)):
					TC.clock(USER, kind, late, target=("Project", "PROJ-1"))
				self.assertUntouched(row)
		_reset()
		row = _auto_closed()
		TC.clock(USER, "out", late)
		self.assertEqual(row["end_time"], L(PHONE_OUT))

	def test_before_migrate_nothing_changes(self):
		_reset(has_auto_close=False)
		row = _auto_closed()
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row)

	# ---- which interval

	def test_the_interval_id_names_the_interval_and_must_hold_the_time(self):
		row = _auto_closed()
		TC.clock(USER, "out", self.event(interval_id=INTERVAL))
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		# An id naming another of the person's auto-closed intervals, one not holding the time ...
		_reset()
		row = _auto_closed()
		_auto_closed(OTHER_INTERVAL, start="2026-12-09 08:00:00", end="2026-12-09 22:00:00")
		self.refused(self.event(interval_id=OTHER_INTERVAL))
		self.assertUntouched(row)
		# ... another person's interval, or no usable id, finds nothing.
		# A list would be read as a filter operator, so only a plain string is ever used.
		for interval_id in ("JI-ELSEWHERE", "", 42, ["!=", ""]):
			with self.subTest(interval_id=interval_id):
				_reset()
				row = _auto_closed()
				_auto_closed("JI-ELSEWHERE", employee=OTHER_EMPLOYEE)
				with self.assertRaises(TC.Refusal):
					TC.clock(USER, "out", self.event(interval_id=interval_id))
				self.assertUntouched(row)

	def test_two_intervals_holding_the_time_are_ambiguous(self):
		row = _auto_closed()
		_auto_closed(OTHER_INTERVAL, start="2026-12-10 09:00:00", end="2026-12-10 23:00:00")
		self.refused(self.event())
		self.assertUntouched(row)

	def test_outside_the_window_the_provider_answers_event_out_of_order_itself(self):
		# With the auto_close_end feature, Kremio Connect checks a clock-out only against its own
		# log, which holds neither the auto-close's end nor a kiosk clock-in. So every clock-out that
		# is not this case must still get event_out_of_order from here when anything came after it.
		row = _auto_closed()
		_interval(OTHER_INTERVAL, status="Open", start="2026-12-11 07:00:00")  # the kiosk, next morning
		for at in ("2026-12-10 22:30:00", "2026-12-11 06:00:00", "2026-12-10 07:00:00"):
			with self.subTest(at=at):
				self.assertEqual(self.refused(self.event(at=at)), "event_out_of_order")
				self.assertUntouched(row)
		# A clock-out inside the window of an interval that does not qualify: the same.
		row["corrected"] = 1
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row)

	def test_a_later_interval_does_not_stop_it_and_is_left_alone(self):
		row = _auto_closed()
		later = _interval(OTHER_INTERVAL, status="Open", start="2026-12-11 07:00:00")
		self.assertGreater(TC.last_event_ms(USER), M(PHONE_OUT))  # out of order, without this path
		TC.clock(USER, "out", self.event())
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertEqual((later["status"], later["end_time"]), ("Open", None))
		self.assertEqual(STATE["saved"], [INTERVAL])

	# ---- the day lock

	def test_a_day_on_a_submitted_timesheet_is_refused_event_out_of_order(self):
		# Refused like a manager's edit, but as the clock refusal the contract asks for, never as a
		# frappe.ValidationError, which Kremio Connect would answer as a generic validation_error.
		row = _auto_closed()
		STATE["timesheet_lines"][INTERVAL] = {"parent": "TS-0001", "docstatus": 1}
		self.assertEqual(self.refused(self.event()), "event_out_of_order")
		self.assertUntouched(row)
		self.assertIsNone(row["time_edit_reason"])
		self.assertEqual(row["edit_approval"], None)
		# The same with the interval named, and for a clock-out held only by review_required.
		for event in (
			self.event(interval_id=INTERVAL),
			self.event(online=True, received=PHONE_OUT, review=True),
		):
			with self.subTest(event=event):
				self.assertEqual(self.refused(event), "event_out_of_order")
				self.assertUntouched(row)
		# A Draft Timesheet is not a lock: the resync moves its line.
		_reset()
		row = _auto_closed()
		STATE["timesheet_lines"][INTERVAL] = {"parent": "TS-0001", "docstatus": 0}
		TC.clock(USER, "out", self.event())
		self.assertEqual(row["end_time"], L(PHONE_OUT))

	def test_a_repeated_delivery_after_the_day_is_submitted_still_gets_its_answer(self):
		# Approved, synced, and the day's Timesheet submitted: a repeated delivery changes nothing,
		# so the lock has nothing to refuse and the answer is the one the first delivery got.
		row = _auto_closed()
		first = TC.clock(USER, "out", self.event())
		row["edit_approval"] = "Approved"
		STATE["timesheet_lines"][INTERVAL] = {"parent": "TS-0001", "docstatus": 1}
		self.assertEqual(TC.clock(USER, "out", self.event(event_uid="another-delivery")), first)
		self.assertEqual(row["end_time"], L(PHONE_OUT))
		self.assertEqual(STATE["saved"], [INTERVAL])
		self.assertEqual(len(STATE["resynced"]), 1)

	def test_a_timesheet_submitted_between_the_two_reads_is_still_refused_before_any_change(self):
		# The verdict declines a submitted day; the replacement checks again, as a manager's edit is
		# checked, for a Timesheet submitted in the moment between the two reads.
		row = _auto_closed()
		doc = FRAPPE.get_doc("Job Interval", INTERVAL)
		STATE["timesheet_lines"][INTERVAL] = {"parent": "TS-0001", "docstatus": 1}
		with self.assertRaises(FRAPPE.ValidationError) as caught:
			TC._replace_auto_close_end(doc, M(PHONE_OUT), M(SYNCED), 40.76, -111.89, 9.0)
		self.assertIn("already on submitted Timesheet TS-0001", str(caught.exception))
		self.assertUntouched(row)
		self.assertIsNone(doc.get("late_clock_out"))
		self.assertEqual(doc.get("end_time"), L(AC_END))

	# ---- delivered again

	def test_a_repeated_delivery_changes_nothing_and_gets_the_same_answer(self):
		row = _auto_closed()
		first = TC.clock(USER, "out", self.event())
		again = TC.clock(USER, "out", self.event(event_uid="another-delivery"))
		self.assertEqual(again, first)
		self.assertEqual(len(STATE["held"]), 1)
		self.assertEqual(STATE["saved"], [INTERVAL])
		self.assertEqual(len(STATE["resynced"]), 1)
		# The same once a manager decided either way.
		for decided_end in (PHONE_OUT, AC_END):
			with self.subTest(decided_end=decided_end):
				row["edit_approval"], row["end_time"] = "Approved", L(decided_end)
				self.assertEqual(TC.clock(USER, "out", self.event()), first)
				self.assertEqual(row["end_time"], L(decided_end))
				self.assertEqual(STATE["saved"], [INTERVAL])

	def test_a_second_different_late_clock_out_is_left_alone(self):
		row = _auto_closed()
		TC.clock(USER, "out", self.event())
		with self.assertRaises(TC.Refusal):
			TC.clock(USER, "out", self.event(at="2026-12-10 16:00:00"))
		self.assertEqual(row["late_clock_out"], L(PHONE_OUT))
		self.assertEqual(STATE["saved"], [INTERVAL])

	# ---- the kiosk

	def test_the_kiosk_has_no_such_path(self):
		# The kiosk's clock-out is always now, never after an auto-close; nothing there reads the
		# new fields, so its answers are exactly as before.
		source = TIME_KIOSK.read_text(encoding="utf-8")
		for name in ("auto_close_end", "late_clock_out"):
			self.assertNotIn(name, source)

	def test_the_sweeper_stamps_the_guessed_end(self):
		source = (WORKFORCE / "sweeper.py").read_text(encoding="utf-8")
		self.assertIn("doc.auto_close_end = end_time", source)


class OpenTime(unittest.TestCase):
	def setUp(self):
		_reset()

	def spans(self, interval_id=INTERVAL):
		return TC.open_spans(USER, interval_id)

	def test_an_open_interval_is_one_open_span(self):
		_interval()
		self.assertEqual(self.spans(), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": None}])

	def test_pauses_split_the_open_time(self):
		_interval(pause_log=_log(("2026-12-11 10:00:00", "2026-12-11 10:30:00")))
		self.assertEqual(
			self.spans(),
			[
				{"start_ms": M("2026-12-11 08:00:00"), "end_ms": M("2026-12-11 10:00:00")},
				{"start_ms": M("2026-12-11 10:30:00"), "end_ms": None},
			],
		)

	def test_a_paused_interval_ends_at_its_pause(self):
		_interval(
			status="Paused",
			last_pause_time="2026-12-11 11:00:00",
			pause_log=_log(("2026-12-11 11:00:00", None)),
		)
		self.assertEqual(
			self.spans(), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": M("2026-12-11 11:00:00")}]
		)

	def test_a_clock_out_made_elsewhere_shows_at_once(self):
		row = _interval()
		self.assertIsNone(self.spans()[-1]["end_ms"])
		row.update(status="Completed", end_time=L("2026-12-11 11:00:00"), closed_via="Kiosk")
		self.assertEqual(
			self.spans(), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": M("2026-12-11 11:00:00")}]
		)

	def test_a_paused_interval_closed_by_a_manager_or_the_sweeper_ends_at_the_pause(self):
		_interval(
			status="Completed", end_time="2026-12-11 22:00:00", pause_log=_log(("2026-12-11 11:00:00", None))
		)
		self.assertEqual(
			self.spans(), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": M("2026-12-11 11:00:00")}]
		)

	def test_an_interval_from_before_the_pause_log_is_start_to_end(self):
		STATE["has_pause_log"] = False
		_interval(status="Completed", end_time="2026-12-11 11:00:00", total_paused_seconds=1800)
		self.assertEqual(
			self.spans(), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": M("2026-12-11 11:00:00")}]
		)

	def test_somebody_elses_interval_does_not_exist(self):
		_interval(name=OTHER_INTERVAL, employee=OTHER_EMPLOYEE)
		self.assertIsNone(self.spans(OTHER_INTERVAL))
		self.assertIsNone(self.spans("JI-MISSING"))

	def test_spans_measure_real_time_across_spring_forward(self):
		_interval(start="2026-03-08 01:30:00", status="Completed", end_time="2026-03-08 03:30:00")
		span = self.spans()[0]
		self.assertEqual(span["end_ms"] - span["start_ms"], 3600 * 1000)


class Points(unittest.TestCase):
	def setUp(self):
		_reset()

	def send(self, fixes, interval_id=INTERVAL):
		return TC.points(USER, interval_id, fixes, DEVICE, "batch-1")

	def answered(self, result):
		return sorted([*result["accepted"], *(r["uid"] for r in result["rejected"])])

	def reasons(self, result):
		return {r["uid"]: r["reason"] for r in result["rejected"]}

	def test_points_are_stored_once_each_with_the_source_mapped(self):
		_interval()
		fixes = [
			_fix(f"p-{s}", "2026-12-11 09:00:00", source=s)
			for s in ("background", "anchor", "heartbeat", "watch", "catch_up")
		]
		result = self.send(fixes)
		self.assertEqual(sorted(result["accepted"]), sorted(f["uid"] for f in fixes))
		self.assertEqual(
			[r["fix_source"] for r in STATE["logs"]],
			["Background", "Anchor", "Heartbeat", "Watch", "Catch-up"],
		)
		row = STATE["logs"][0]
		self.assertEqual(
			(row["employee"], row["job_interval"], row["client_id"]), (EMPLOYEE, INTERVAL, "p-background")
		)
		self.assertEqual(row["timestamp"], L("2026-12-11 09:00:00"))
		self.assertEqual(
			row["device_agent"], "Kremio 1.4.0; Android 15; Pixel 9; permission=always; precise=yes"
		)
		self.assertEqual(STATE["touched"], [(INTERVAL, 5, L("2026-12-11 09:00:00"))])
		self.assertEqual((result["state"], result["interval_id"]), ("in", INTERVAL))

	def test_a_point_after_a_clock_out_made_elsewhere_is_refused_here(self):
		_interval(status="Completed", end_time="2026-12-11 11:00:00", closed_via="Kiosk")
		result = self.send([_fix("before", "2026-12-11 10:59:00"), _fix("after", "2026-12-11 11:00:01")])
		self.assertEqual(result["accepted"], ["before"])
		self.assertEqual(self.reasons(result), {"after": "outside_interval"})
		self.assertEqual((result["state"], result["interval_id"]), ("out", None))

	def test_a_point_from_a_break_is_refused(self):
		_interval(pause_log=_log(("2026-12-11 10:00:00", "2026-12-11 10:30:00")))
		result = self.send([_fix("lunch", "2026-12-11 10:15:00"), _fix("back", "2026-12-11 10:31:00")])
		self.assertEqual(self.reasons(result), {"lunch": "outside_interval"})

	def test_a_point_before_the_start_is_refused(self):
		_interval()
		self.assertEqual(
			self.reasons(self.send([_fix("early", "2026-12-11 07:59:59")])), {"early": "outside_interval"}
		)

	def test_points_for_somebody_elses_interval_are_all_refused_and_nothing_is_stored(self):
		_interval(name=OTHER_INTERVAL, employee=OTHER_EMPLOYEE)
		result = self.send(
			[_fix("a", "2026-12-11 09:00:00"), _fix("b", "2026-12-11 09:01:00")], OTHER_INTERVAL
		)
		self.assertEqual(self.reasons(result), {"a": "outside_interval", "b": "outside_interval"})
		self.assertEqual(STATE["logs"], [])

	def test_duplicates_in_the_batch_in_the_table_and_in_a_race(self):
		_interval()
		STATE["logs"].append({"client_id": "STORED", "job_interval": INTERVAL})
		result = self.send(
			[
				_fix("new", "2026-12-11 09:00:00"),
				_fix("new", "2026-12-11 09:00:00"),
				_fix("stored", "2026-12-11 09:01:00"),
			]
		)
		self.assertEqual(result["accepted"], ["new"])
		self.assertEqual([r["reason"] for r in result["rejected"]], ["duplicate", "duplicate"])
		STATE["race"] = True
		raced = self.send([_fix("raced", "2026-12-11 09:02:00")])
		self.assertEqual(self.reasons(raced), {"raced": "duplicate"})
		self.assertEqual(STATE["messages"], [])  # the unique-index message is for nobody

	def test_low_accuracy_is_kept_or_refused_as_the_site_says(self):
		_interval()
		self.send([_fix("rough", "2026-12-11 09:00:00", accuracy=250.0)])
		self.assertEqual(STATE["logs"][-1]["log_status"], "Low Accuracy")
		STATE["settings"]["keep_low_accuracy_fixes"] = 0
		self.assertEqual(
			self.reasons(self.send([_fix("rougher", "2026-12-11 09:01:00", accuracy=250.0)])),
			{"rougher": "low_accuracy"},
		)

	def test_a_point_at_the_accuracy_limit_is_kept_and_one_above_it_is_not(self):
		# Inclusive, as the contract now says: a 100.0 m point was kept in the phone test.
		_interval()
		STATE["settings"]["keep_low_accuracy_fixes"] = 0
		result = self.send(
			[
				_fix("edge", "2026-12-11 09:00:00", accuracy=100.0),
				_fix("over", "2026-12-11 09:01:00", accuracy=100.01),
			]
		)
		self.assertEqual((result["accepted"], self.reasons(result)), (["edge"], {"over": "low_accuracy"}))
		self.assertNotEqual(STATE["logs"][-1]["log_status"], "Low Accuracy")
		STATE["settings"]["keep_low_accuracy_fixes"] = 1  # as on Sapphire: kept, and marked
		self.assertEqual(
			self.send([_fix("kept", "2026-12-11 09:02:00", accuracy=100.01)])["accepted"], ["kept"]
		)
		self.assertEqual(STATE["logs"][-1]["log_status"], "Low Accuracy")

	def test_an_impossible_point_is_invalid(self):
		_interval()
		result = self.send(
			[
				_fix("nan", "2026-12-11 09:00:00", lat=float("nan")),
				_fix("far", "2026-12-11 09:00:00", lat=91.0),
				_fix("src", "2026-12-11 09:00:00", source="teleport"),
				_fix("spd", "2026-12-11 09:00:00", speed_mps=float("inf")),
			]
		)
		self.assertEqual(set(self.reasons(result).values()), {"invalid"})
		self.assertEqual(STATE["logs"], [])

	def test_every_point_is_answered_exactly_once(self):
		_interval(pause_log=_log(("2026-12-11 10:00:00", "2026-12-11 10:30:00")))
		STATE["logs"].append({"client_id": "old"})
		fixes = [
			_fix("ok", "2026-12-11 09:00:00"),
			_fix("ok", "2026-12-11 09:00:00"),
			_fix("old", "2026-12-11 09:00:00"),
			_fix("pause", "2026-12-11 10:10:00"),
			_fix("bad", "2026-12-11 09:00:00", source="x"),
		]
		result = self.send(fixes)
		self.assertEqual(self.answered(result), sorted(f["uid"] for f in fixes))

	def test_before_migrate_points_still_go_in_without_ids(self):
		_interval()
		STATE.update(has_client_id=False, has_pause_log=False)
		self.assertEqual(self.send([_fix("a", "2026-12-11 09:00:00")])["accepted"], ["a"])
		self.assertNotIn("client_id", STATE["logs"][-1])


# --------------------------------------------------------------------------- status


# ProviderStatus's fields at kremio-connect#44 41881aa7. Its models refuse any other key.
STATUS_FIELDS = {"employee", "state", "interval", "tracking", "photos"}


class Status(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_out_after_a_clock_out_made_anywhere_and_nothing_beyond_the_contract(self):
		_interval(status="Completed", end_time="2026-12-11 11:00:00")
		status = TC.status(USER)
		self.assertEqual((status["state"], status["interval"]), ("out", None))
		self.assertEqual(set(status), STATUS_FIELDS)
		self.assertEqual(
			status["photos"], {"required": True, "min": 2, "allow_skip": True, "require_reason": True}
		)

	def test_an_open_interval(self):
		_interval(
			status="Paused",
			last_pause_time="2026-12-11 11:00:00",
			photos=[_photo("a", "Uploaded"), _photo("b", "Pending"), _photo("c", "Failed")],
		)
		STATE["current"] = {
			"name": INTERVAL,
			"status": "Paused",
			"project": "PROJ-1",
			"project_title": "Plaza fountain",
			"start_time": L("2026-12-11 08:00:00"),
			"last_pause_time": L("2026-12-11 11:00:00"),
			"photo_count": 2,  # the kiosk's count, which includes Pending
		}
		status = TC.status(USER)
		self.assertEqual(status["state"], "paused")
		self.assertEqual(set(status), STATUS_FIELDS)
		interval = status["interval"]
		self.assertEqual(
			interval["target"],
			{"doctype": "Project", "name": "PROJ-1", "title": "Plaza fountain", "subtitle": "PROJ-1"},
		)
		self.assertEqual(
			(interval["started_at"], interval["paused_at"]),
			("2026-12-11T08:00:00-07:00", "2026-12-11T11:00:00-07:00"),
		)
		self.assertEqual((interval["worked_seconds"], interval["photo_count"]), (3600, 1))

	def test_a_user_with_no_employee(self):
		STATE["employees"].pop(USER)
		status = TC.status(USER)
		self.assertEqual((status["employee"], status["state"], status["interval"]), (None, "out", None))
		self.assertEqual(status["tracking"]["consent"]["policy_version"], "2")


# --------------------------------------------------------------------------- targets and near

HERE = {"lat": 40.7608, "lng": -111.8910}  # where the person stands: must reach no row anywhere


def _site(n, lat, lng):
	return {"value": f"PROJ-{n}", "label": f"Fountain {n}", "lat": lat, "lng": lng}


class Targets(unittest.TestCase):
	def setUp(self):
		_reset()
		STATE["options"] = {
			"radius_m": 150,
			"projects": [_site(n, 40.7608 + n * 0.01, -111.8910) for n in range(1, 8)]
			+ [{"value": "PROJ-NOSITE", "label": "Warehouse"}],
			"recent_projects": ["PROJ-3", "PROJ-GONE"],
			"activity_types": [{"value": "Install"}],
		}

	def test_nearest_is_the_five_closest_sites_with_their_distance(self):
		result = TC.targets(USER, near=dict(HERE))
		self.assertEqual(
			[t["name"] for t in result["nearby"]], ["PROJ-1", "PROJ-2", "PROJ-3", "PROJ-4", "PROJ-5"]
		)
		self.assertEqual(result["nearby"][0]["distance_m"], 1112)
		self.assertEqual([t["name"] for t in result["recent"]], ["PROJ-3"])
		self.assertNotIn("distance_m", result["recent"][0])
		self.assertEqual(len(result["results"]), 8)
		self.assertEqual((STATE["error_logs"], STATE["errors"], STATE["logs"]), ([], [], []))

	def test_no_nearest_without_a_usable_point(self):
		for near in (
			None,
			{},
			{"lat": float("nan"), "lng": 1.0},
			{"lat": 95.0, "lng": 1.0},
			{"lat": "40", "lng": "-111"},
		):
			with self.subTest(near=near):
				self.assertEqual(TC.targets(USER, near=near)["nearby"], [])
		self.assertEqual(STATE["error_logs"], [])

	def test_a_failing_nearest_leaves_no_coordinates_in_any_error_log(self):
		def leaky(lat1, lng1, lat2, lng2):
			raise ValueError(f"cannot measure from {lat1},{lng1}")

		for read_only in (False, True):
			_reset(options=STATE["options"])
			FRAPPE.flags.read_only = read_only
			with (
				self.subTest(read_only=read_only),
				mock.patch("erpnext_enhancements.workforce.tracking_health.haversine_m", leaky),
			):
				result = TC.targets(USER, near=dict(HERE))
				self.assertEqual(result["nearby"], [])
				self.assertEqual(len(result["results"]), 8)  # the picker still answers
				expected = {"doctype": "Error Log", "method": TC.NEAREST_FAILED, "error": "ValueError"}
				if read_only:
					expected["deferred"] = True
				self.assertEqual(STATE["error_logs"], [expected])
				# frappe.log_error would store whatever the request's form_dict holds.
				self.assertEqual(STATE["errors"], [])
				written = repr((STATE["error_logs"], STATE["errors"], STATE["logs"], STATE["consents"]))
				for part in ("40.76", "-111.89", "7608", "891"):
					self.assertNotIn(part, written)

	def test_near_is_read_by_targets_and_nearest_alone(self):
		tree = ast.parse((WORKFORCE / "time_clock.py").read_text(encoding="utf-8"))
		readers = sorted(
			fn.name
			for fn in tree.body
			if isinstance(fn, ast.FunctionDef)
			and any(isinstance(n, ast.Name) and n.id == "near" for n in ast.walk(fn))
		)
		self.assertEqual(readers, ["_nearest", "targets"])


# --------------------------------------------------------------------------- 3. self only


class SelfOnly(unittest.TestCase):
	def setUp(self):
		_reset()
		_interval()
		_interval(name=OTHER_INTERVAL, employee=OTHER_EMPLOYEE)

	def test_every_entry_point_refuses_a_user_who_is_not_signed_in(self):
		calls = {
			"status": lambda: TC.status(OTHER_USER),
			"targets": lambda: TC.targets(OTHER_USER),
			"tasks": lambda: TC.tasks(OTHER_USER, "Project", "PROJ-1"),
			"clock": lambda: TC.clock(OTHER_USER, "out", {"at_ms": M("2026-12-11 11:59:00"), "online": True}),
			"open_spans": lambda: TC.open_spans(OTHER_USER, OTHER_INTERVAL),
			"points": lambda: TC.points(OTHER_USER, OTHER_INTERVAL, [], DEVICE, "b"),
			"consent": lambda: TC.record_consent(OTHER_USER, "2", True, DEVICE),
			"tracking_spans": lambda: TC.tracking_spans(
				OTHER_USER, M("2026-12-11 06:00:00"), M("2026-12-11 12:00:00")
			),
			"summary": lambda: TC.summary(OTHER_USER),
			"photo": lambda: TC.photo(OTHER_USER, OTHER_INTERVAL, UID, M("2026-12-11 09:00:00")),
			"photo_upload": lambda: TC.photo_upload(
				OTHER_USER, OTHER_INTERVAL, UID, "a.jpg", b"\xff\xd8\xff"
			),
		}
		for name, call in calls.items():
			with self.subTest(name), self.assertRaises(FrappePermissionError):
				call()
		self.assertEqual(
			(STATE["log_time_calls"], STATE["logs"], STATE["consents"], STATE["files"]), ([], [], [], [])
		)

	def test_no_entry_point_takes_an_employee(self):
		# consent_state is a helper status() calls with the session's own Employee.
		tree = ast.parse((WORKFORCE / "time_clock.py").read_text(encoding="utf-8"))
		for fn in tree.body:
			if isinstance(fn, ast.FunctionDef) and not fn.name.startswith("_") and fn.name != "consent_state":
				self.assertNotIn("employee", [a.arg for a in fn.args.args], fn.name)


# --------------------------------------------------------------------------- 5. photos


JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class Photos(unittest.TestCase):
	def setUp(self):
		_reset()
		self.row = _interval(
			photos=[types.SimpleNamespace(client_uid=UID, upload_status="Pending", file_doc=None)]
		)
		_interval(
			name=OTHER_INTERVAL,
			employee=OTHER_EMPLOYEE,
			photos=[types.SimpleNamespace(client_uid=UID, upload_status="Pending", file_doc=None)],
		)

	def test_a_registered_photo_is_stored_private_on_the_callers_interval(self):
		result = TC.photo_upload(USER, INTERVAL, UID, "IMG_0001.JPG", JPEG)
		stored = STATE["files"][-1]
		self.assertEqual(
			(stored["attached_to_doctype"], stored["attached_to_name"], stored["is_private"]),
			("Job Interval", INTERVAL, 1),
		)
		self.assertTrue(stored["file_name"].endswith(".jpg"))
		self.assertEqual(
			STATE["photo_calls"][-1],
			{"job_interval": INTERVAL, "client_uid": UID, "file_name": stored["name"]},
		)
		self.assertEqual(result, {"status": "uploaded", "photo_count": 1, "file_url": stored["file_url"]})

	def test_somebody_elses_interval_is_refused_and_nothing_is_stored(self):
		with self.assertRaises(FrappePermissionError):
			TC.photo_upload(USER, OTHER_INTERVAL, UID, "a.jpg", JPEG)
		self.assertEqual((STATE["files"], STATE["photo_calls"]), ([], []))

	def test_an_unregistered_photo_is_refused(self):
		with self.assertRaises(TC.BadInput):
			TC.photo_upload(USER, INTERVAL, "11111111-2222-3333-4444-555555555555", "a.jpg", JPEG)

	def test_only_images_by_name_and_content(self):
		for name, content in (
			("a.jpg", PNG),
			("a.exe", JPEG),
			("a.jpg", b"MZ\x90\x00" * 8),
			("../a.jpg", JPEG),
			("a.jpg", b""),
		):
			with self.subTest(name=name), self.assertRaises(TC.BadInput):
				TC.photo_upload(USER, INTERVAL, UID, name, content)
		with mock.patch.object(TC, "MAX_PHOTO_BYTES", 16), self.assertRaises(TC.BadInput):
			TC.photo_upload(USER, INTERVAL, UID, "a.jpg", JPEG)
		self.assertEqual(STATE["files"], [])

	def test_an_uploaded_photo_answers_again_and_stores_nothing_twice(self):
		STATE["files"].append({"name": "FILE-0009", "file_url": "/private/files/x.jpg"})
		self.row["photos"][0].upload_status, self.row["photos"][0].file_doc = "Uploaded", "FILE-0009"
		self.row["photos"].append(_photo("b", "Pending"))
		result = TC.photo_upload(USER, INTERVAL, UID, "a.jpg", JPEG)
		self.assertEqual(result, {"status": "uploaded", "photo_count": 1, "file_url": "/private/files/x.jpg"})
		self.assertEqual(len(STATE["files"]), 1)

	def test_registering_goes_through_record_job_photo(self):
		result = TC.photo(
			USER,
			INTERVAL,
			UID,
			M("2026-12-11 09:00:00"),
			fix={"t_ms": M("2026-12-11 09:00:00"), "lat": 40.7, "lng": -111.9, "accuracy_m": 5.0},
		)
		self.assertEqual(result, {"status": "pending", "photo_count": 0})
		self.assertEqual(STATE["photo_calls"][-1]["captured_on"], M("2026-12-11 09:00:00"))
		with self.assertRaises(TC.BadInput):
			TC.photo(USER, INTERVAL, UID, float("nan"))

	def test_photo_count_is_the_uploaded_photos_everywhere_the_app_reads_it(self):
		self.row["photos"] = [_photo("a", "Uploaded"), _photo("b", "Pending"), _photo("c", "Failed")]
		STATE["current"] = {"name": INTERVAL, "status": "Open", "project": "PROJ-1", "photo_count": 2}
		STATE["shift"] = {"interval": INTERVAL, "photo_count": 2}
		self.assertEqual(TC.status(USER)["interval"]["photo_count"], 1)
		self.assertEqual(TC.summary(USER)["photos"], {"min": 2, "have": 1})
		self.assertEqual(TC.summary(USER)["warnings"], ["photos_required"])
		self.assertEqual(TC.photo(USER, INTERVAL, "d", M("2026-12-11 09:00:00"))["photo_count"], 1)
		self.assertEqual(TC.photo_upload(USER, INTERVAL, "b", "b.jpg", JPEG)["photo_count"], 2)
		self.assertEqual(TC.summary(USER)["warnings"], [])


# --------------------------------------------------------------------------- 6. consent


class Consent(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_an_answer_to_an_old_notice_is_refused(self):
		with self.assertRaises(TC.Refusal) as caught:
			TC.record_consent(USER, "1", True, DEVICE)
		self.assertEqual(caught.exception.reason, "notice_changed")
		self.assertEqual(STATE["consents"], [])

	def test_an_answer_to_the_current_notice_is_recorded(self):
		TC.record_consent(USER, "2", True, DEVICE)
		row = STATE["consents"][-1]
		self.assertEqual(
			(row["employee"], row["user"], row["policy_version"], row["accepted"], row["source"]),
			(EMPLOYEE, USER, "2", 1, "Kremio"),
		)
		self.assertEqual(
			(row["app_version"], row["device_os"], row["location_permission"]),
			("1.4.0", "Android 15", "always"),
		)

	def test_accepted_at_is_only_for_the_current_version(self):
		STATE["consents"].append(
			{
				"employee": EMPLOYEE,
				"policy_version": "1",
				"accepted": 1,
				"recorded_at": L("2026-12-01 09:00:00"),
			}
		)
		self.assertIsNone(TC.consent_state(EMPLOYEE)["accepted_at"])
		STATE["consents"].append(
			{
				"employee": EMPLOYEE,
				"policy_version": "2",
				"accepted": 1,
				"recorded_at": L("2026-12-11 09:00:00"),
			}
		)
		self.assertEqual(TC.consent_state(EMPLOYEE)["accepted_at"], "2026-12-11T09:00:00-07:00")
		STATE["consents"].append(
			{
				"employee": EMPLOYEE,
				"policy_version": "2",
				"accepted": 0,
				"recorded_at": L("2026-12-11 10:00:00"),
			}
		)
		self.assertIsNone(TC.consent_state(EMPLOYEE)["accepted_at"])


# --------------------------------------------------------------------------- 6. tracking history


def _change(at, on, version="2", was_on=None, was_version=None):
	"""A Tracking Setting Change row; by default only the switch changed."""
	return {
		"changed_at": L(at),
		"changed_by": "manager@example.com",
		"enable_tracking": 1 if on else 0,
		"tracking_policy_version": version,
		"previous_enable_tracking": (0 if on else 1) if was_on is None else (1 if was_on else 0),
		"previous_policy_version": version if was_version is None else was_version,
	}


def _answer(version, accepted, at, employee=EMPLOYEE):
	return {"employee": employee, "policy_version": version, "accepted": accepted, "recorded_at": L(at)}


class Windows(unittest.TestCase):
	def test_ends_are_exclusive_and_the_range_clips_starts_only(self):
		windows = TC._windows
		changes = [(3, True), (6, False), (8, True)]
		self.assertEqual(windows(False, changes, 0, 10), [[3, 6], [8, None]])
		self.assertEqual(windows(False, changes, 4, 10), [[4, 6], [8, None]])
		self.assertEqual(windows(False, changes, 6, 10), [[8, None]])  # [3, 6) holds none of 6
		self.assertEqual(windows(False, changes, 0, 7), [[3, 6]])
		self.assertEqual(windows(False, changes, 0, 8), [[3, 6], [8, None]])  # to_ms is in the range
		self.assertEqual(windows(False, changes, 0, 2), [])
		self.assertEqual(windows(True, [(12, False)], 0, 10), [[0, 12]])  # the real end, past to_ms
		self.assertEqual(windows(True, [], 5, 10), [[5, None]])
		self.assertEqual(windows(False, [], 5, 10), [])

	def test_a_repeated_state_changes_nothing_and_an_empty_window_is_left_out(self):
		self.assertEqual(TC._windows(False, [(3, True), (4, True), (6, False)], 0, 10), [[3, 6]])
		self.assertEqual(TC._windows(False, [(3, True), (3, False), (7, True)], 0, 10), [[7, None]])


class TrackingSpans(unittest.TestCase):
	"""``tracking_spans``: when the caller's points may be kept, judged at each point's own time."""

	FROM, TO = "2026-12-11 06:00:00", "2026-12-11 12:00:00"  # TO is also "now"

	def setUp(self):
		_reset()

	def spans(self, start=None, end=None):
		return TC.tracking_spans(USER, M(start or self.FROM), M(end or self.TO))

	def at(self, *pairs):
		return [[M(start), M(end) if end else None] for start, end in pairs]

	def test_with_no_history_the_current_settings_hold_throughout(self):
		self.assertEqual(self.spans(), {"tracking": self.at((self.FROM, None)), "consent": []})
		STATE["consents"].append(_answer("2", 1, "2026-12-11 07:00:00"))
		self.assertEqual(self.spans()["consent"], self.at(("2026-12-11 07:00:00", None)))
		STATE["settings"]["enable_tracking"] = 0
		self.assertEqual(self.spans()["tracking"], [])

	def test_the_history_is_not_read_before_its_table_exists(self):
		STATE["setting_changes"].append(_change("2026-12-11 09:00:00", False))
		STATE["tables"].discard("Tracking Setting Change")
		self.assertEqual(self.spans()["tracking"], self.at((self.FROM, None)))

	def test_points_from_before_tracking_went_off_stay_in_a_window(self):
		STATE["settings"]["enable_tracking"] = 0
		STATE["setting_changes"].append(_change("2026-12-11 09:00:00", False))
		self.assertEqual(self.spans()["tracking"], self.at((self.FROM, "2026-12-11 09:00:00")))

	def test_before_the_first_row_its_previous_values_hold(self):
		# Off until 10:00, on until 11:00, off until 11:30, on since.
		STATE["setting_changes"] += [
			_change("2026-12-11 11:30:00", True),
			_change("2026-12-11 10:00:00", True),
			_change("2026-12-11 11:00:00", False),
		]
		self.assertEqual(
			self.spans()["tracking"],
			self.at(("2026-12-11 10:00:00", "2026-12-11 11:00:00"), ("2026-12-11 11:30:00", None)),
		)
		self.assertEqual(
			self.spans("2026-12-11 10:30:00", "2026-12-11 10:45:00")["tracking"],
			self.at(("2026-12-11 10:30:00", "2026-12-11 11:00:00")),
		)

	def test_a_change_made_around_the_form_counts_where_it_refuses_more(self):
		# set_single_value writes no row: off counts from the last row, on only from now.
		STATE["setting_changes"].append(_change("2026-12-11 09:00:00", True))
		STATE["settings"]["enable_tracking"] = 0
		self.assertEqual(self.spans()["tracking"], [])
		STATE["setting_changes"][:] = [_change("2026-12-11 09:00:00", False)]
		STATE["settings"]["enable_tracking"] = 1
		self.assertEqual(
			self.spans()["tracking"], self.at((self.FROM, "2026-12-11 09:00:00"), (self.TO, None))
		)

	def test_consent_follows_the_notice_version_in_force_at_each_moment(self):
		# Version 1 until 10:00, version 2 (the current one) since.
		STATE["setting_changes"].append(
			_change("2026-12-11 10:00:00", True, version="2", was_on=True, was_version="1")
		)
		STATE["consents"] += [_answer("1", 1, "2026-12-11 07:00:00"), _answer("2", 1, "2026-12-11 11:00:00")]
		self.assertEqual(
			self.spans(),
			{
				"tracking": self.at((self.FROM, None)),
				"consent": self.at(
					("2026-12-11 07:00:00", "2026-12-11 10:00:00"), ("2026-12-11 11:00:00", None)
				),
			},
		)

	def test_a_new_notice_set_around_the_form_needs_accepting_from_the_last_row(self):
		STATE["setting_changes"].append(_change("2026-12-11 09:00:00", True, version="1"))
		STATE["consents"].append(_answer("1", 1, "2026-12-11 07:00:00"))
		# The settings read version 2; no row says when it came in.
		self.assertEqual(
			self.spans(),
			{
				"tracking": self.at(("2026-12-11 09:00:00", None)),
				"consent": self.at(("2026-12-11 07:00:00", "2026-12-11 09:00:00")),
			},
		)

	def test_a_decline_ends_consent_and_a_new_acceptance_restarts_it(self):
		STATE["consents"] += [
			_answer("2", 1, "2026-12-11 07:00:00"),
			_answer("2", 0, "2026-12-11 08:00:00"),
			_answer("2", 1, "2026-12-11 09:00:00"),
		]
		self.assertEqual(
			self.spans()["consent"],
			self.at(("2026-12-11 07:00:00", "2026-12-11 08:00:00"), ("2026-12-11 09:00:00", None)),
		)

	def test_only_the_callers_own_answers_count(self):
		STATE["consents"].append(_answer("2", 1, "2026-12-11 07:00:00", employee=OTHER_EMPLOYEE))
		self.assertEqual(self.spans()["consent"], [])
		STATE["consents"].append(_answer("2", 1, "2026-12-11 07:00:00"))
		STATE["employees"].pop(USER)
		self.assertEqual(self.spans(), {"tracking": self.at((self.FROM, None)), "consent": []})

	def test_a_range_must_be_two_times_in_order(self):
		with self.assertRaises(TC.BadInput) as caught:
			self.spans(self.TO, self.FROM)
		self.assertEqual(caught.exception.details, {"field": "to_ms"})
		for bad in (float("nan"), "1765450800000", None, True):
			with self.subTest(bad=bad), self.assertRaises(TC.BadInput):
				TC.tracking_spans(USER, bad, M(self.TO))
		self.assertEqual(self.spans(self.TO, self.TO)["tracking"], self.at((self.TO, None)))


class TrackingSettingHistory(unittest.TestCase):
	"""The settings save's writer: one row for each change of the switch or the notice version."""

	def setUp(self):
		_reset()
		FRAPPE.session.user = "manager@example.com"

	def record(self, before, after):
		return SETTINGS_CTL.record_tracking_change(before, after)

	def test_a_change_of_either_value_writes_one_row_with_both_sides(self):
		self.record(
			{"enable_tracking": 1, "tracking_policy_version": "2"},
			{"enable_tracking": 0, "tracking_policy_version": "2"},
		)
		self.record(
			{"enable_tracking": 0, "tracking_policy_version": "2"},
			{"enable_tracking": 0, "tracking_policy_version": "3"},
		)
		self.assertEqual(
			[
				(
					r["enable_tracking"],
					r["tracking_policy_version"],
					r["previous_enable_tracking"],
					r["previous_policy_version"],
				)
				for r in STATE["setting_changes"]
			],
			[(0, "2", 1, "2"), (0, "3", 0, "2")],
		)
		row = STATE["setting_changes"][0]
		self.assertEqual((row["changed_at"], row["changed_by"]), (STATE["now"], "manager@example.com"))

	def test_no_change_writes_nothing_and_a_blank_reads_as_its_default(self):
		same = {"enable_tracking": 1, "tracking_policy_version": "2"}
		self.assertIsNone(self.record(same, dict(same, distance_filter_m=50)))
		self.assertIsNone(
			self.record(
				{"enable_tracking": None, "tracking_policy_version": ""},
				{"enable_tracking": 1, "tracking_policy_version": "1"},
			)
		)
		# Never saved before: the first save is compared with the defaults.
		self.assertIsNone(self.record(None, {"enable_tracking": 1, "tracking_policy_version": "1"}))
		self.assertEqual(STATE["setting_changes"], [])
		self.record(None, {"enable_tracking": 0, "tracking_policy_version": "1"})
		self.assertEqual(STATE["setting_changes"][-1]["previous_enable_tracking"], 1)

	def test_nothing_is_written_before_the_table_exists(self):
		STATE["tables"].discard("Tracking Setting Change")
		self.assertIsNone(self.record({"enable_tracking": 1}, {"enable_tracking": 0}))
		self.assertEqual(STATE["setting_changes"], [])

	def test_what_the_save_writes_is_what_tracking_spans_reads(self):
		STATE["now"] = L("2026-12-11 09:00:00")
		self.record(
			{"enable_tracking": 1, "tracking_policy_version": "2"},
			{"enable_tracking": 0, "tracking_policy_version": "2"},
		)
		STATE["now"] = L("2026-12-11 12:00:00")
		STATE["settings"]["enable_tracking"] = 0
		FRAPPE.session.user = USER
		self.assertEqual(
			TC.tracking_spans(USER, M("2026-12-11 06:00:00"), M("2026-12-11 12:00:00"))["tracking"],
			[[M("2026-12-11 06:00:00"), M("2026-12-11 09:00:00")]],
		)

	def test_every_settings_save_runs_it(self):
		tree = ast.parse(SETTINGS_PY.read_text(encoding="utf-8"))
		(cls,) = [n for n in tree.body if isinstance(n, ast.ClassDef)]
		self.assertEqual(cls.name, "TimeKioskSettings")
		(hook,) = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "on_update"]
		self.assertIn(
			"record_tracking_change(self.get_doc_before_save(), self)",
			[ast.unparse(n) for n in hook.body],
		)


# --------------------------------------------------------------------------- 7. Kremio Connect optional


def _import_adapter(fakes):
	saved = {name: sys.modules.get(name) for name in (ADAPTER_MODULE, *_fake_kremio())}
	sys.modules.pop(ADAPTER_MODULE, None)
	for name in _fake_kremio():
		sys.modules[name] = None  # import raises ImportError, as when the app is not installed
	sys.modules.update(fakes or {})
	try:
		return importlib.import_module(ADAPTER_MODULE)
	finally:
		for name, module in saved.items():
			sys.modules.pop(name, None)
			if module is not None:
				sys.modules[name] = module


class _Model:
	"""A pydantic model's one method the adapter uses."""

	def __init__(self, **values):
		self.values = values

	def model_dump(self, mode="python"):
		assert mode == "json"
		return dict(self.values)


class Adapter(unittest.TestCase):
	def setUp(self):
		_reset()
		self.fakes = _fake_kremio()
		self.adapter = _import_adapter(self.fakes)
		self.provider = self.adapter.SapphireTimeClock()

	def test_without_kremio_connect_the_module_imports_and_offers_nothing(self):
		bare = _import_adapter(None)
		self.assertFalse(bare.KREMIO_CONNECT)
		self.assertEqual(bare.SapphireTimeClock.__mro__[1:], (object,))

	def test_the_provider_declares_protocol_one_and_its_features(self):
		self.assertTrue(self.adapter.KREMIO_CONNECT)
		self.assertTrue(
			issubclass(
				self.adapter.SapphireTimeClock, self.fakes["kremio_connect.timeclock"].TimeClockProvider
			)
		)
		self.assertEqual(self.provider.protocol, "1")
		self.assertEqual(
			self.provider.features, frozenset({"pause", "switch", "summary", "photos", "auto_close_end"})
		)
		for method in (
			"status",
			"targets",
			"tasks",
			"clock",
			"open_spans",
			"points",
			"consent",
			"policy",
			"offline_events",
			"last_event_ms",
			"tracking_spans",
			"summary",
			"photo",
			"photo_upload",
			"sign_in_ended",
		):
			self.assertIn(method, self.adapter.SapphireTimeClock.__dict__, method)

	def _with_known_features(self, known):
		provider_module = types.ModuleType("kremio_connect.timeclock.provider")
		provider_module.FEATURE_METHODS = {name: () for name in known}
		with mock.patch.dict(sys.modules):  # _import_adapter puts back only the modules it knows
			return _import_adapter({**self.fakes, "kremio_connect.timeclock.provider": provider_module})

	def test_sign_in_ended_is_offered_only_to_a_kremio_connect_that_knows_it(self):
		# Kremio Connect 0.12.0 would log "unknown feature 'sign_in_ended'" once a day.
		self.assertNotIn("sign_in_ended", self.provider.features)
		older = self._with_known_features({"pause", "switch", "summary", "photos", "auto_close_end"})
		self.assertNotIn("sign_in_ended", older.SapphireTimeClock.features)
		newer = self._with_known_features({"pause", "auto_close_end", "sign_in_ended"})
		self.assertEqual(
			newer.SapphireTimeClock.features,
			frozenset({"pause", "switch", "summary", "photos", "auto_close_end", "sign_in_ended"}),
		)

	def test_sign_in_ended_reaches_the_flag_as_plain_values(self):
		calls = []
		with mock.patch.object(
			self.adapter.kremio_sign_out, "flag_open_intervals", lambda *args: calls.append(args)
		):
			result = self.provider.sign_in_ended(
				USER, _Model(reason="revoked", ended_ms=M("2026-12-11 11:59:00"), signed_in_elsewhere=True)
			)
			self.provider.sign_in_ended(OTHER_USER, {"reason": "signed_out", "ended_ms": 1})
		self.assertIsNone(result)
		self.assertEqual(
			calls,
			[
				(USER, "revoked", M("2026-12-11 11:59:00"), True),
				(OTHER_USER, "signed_out", 1, False),
			],
		)

	def test_a_refusal_becomes_kremios_refuse(self):
		with self.assertRaises(_Refused) as caught:
			self.provider.clock(
				USER, "out", _Model(event={"at_ms": M("2026-12-11 11:59:00"), "online": True})
			)
		self.assertEqual((caught.exception.reason, caught.exception.details), ("not_in", {}))

	def test_bad_input_becomes_invalid_input_with_details(self):
		_interval()
		with self.assertRaises(_InvalidInput) as caught:
			self.provider.clock(
				USER,
				"switch",
				_Model(
					event={"at_ms": M("2026-12-11 11:59:00"), "online": True},
					target={"doctype": "Customer", "name": "C"},
				),
			)
		self.assertEqual(caught.exception.details, {"field": "target"})

	def test_the_clock_request_reaches_the_core_as_plain_values(self):
		self.provider.clock(
			USER,
			"in",
			_Model(
				event={"at_ms": M("2026-12-11 11:59:00"), "online": True},
				target={"doctype": "Project", "name": "PROJ-1"},
				task=None,
				activity="Labor",
				note="Gate code 4",
				offsite_acknowledged=True,
			),
		)
		call = STATE["log_time_calls"][-1]
		self.assertEqual(
			(call["project"], call["time_category"], call["description"], call["offsite_acknowledged"]),
			("PROJ-1", "Labor", "Gate code 4", 1),
		)

	def test_points_and_spans_pass_through(self):
		_interval()
		fix = _Model(**_fix("a", "2026-12-11 09:00:00"))
		result = self.provider.points(
			USER, INTERVAL, [fix], _Model(**DEVICE), "11111111-2222-3333-4444-555555555555"
		)
		self.assertEqual(result["accepted"], ["a"])
		self.assertEqual(
			self.provider.open_spans(USER, INTERVAL), [{"start_ms": M("2026-12-11 08:00:00"), "end_ms": None}]
		)

	def test_tracking_spans_pass_through(self):
		start, end = M("2026-12-11 06:00:00"), M("2026-12-11 12:00:00")
		self.assertEqual(
			self.provider.tracking_spans(USER, start, end), {"tracking": [[start, None]], "consent": []}
		)
		with self.assertRaises(_InvalidInput) as caught:
			self.provider.tracking_spans(USER, end, start)
		self.assertEqual(caught.exception.details, {"field": "to_ms"})

	def test_status_is_the_contracts_fields_and_nothing_else(self):
		_interval(status="Completed", end_time="2026-12-11 11:00:00")
		self.assertEqual(set(self.provider.status(USER)), STATUS_FIELDS)
		STATE["employees"].pop(USER)
		self.assertLessEqual(set(self.provider.status(USER)), STATUS_FIELDS)


class OptionalDependency(unittest.TestCase):
	def _imports(self, path):
		tree = ast.parse(path.read_text(encoding="utf-8"))
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				yield from (alias.name for alias in node.names)
			elif isinstance(node, ast.ImportFrom) and node.module:
				yield node.module

	def test_nothing_outside_kremio_actions_imports_it_or_kremio_connect(self):
		offenders = []
		for path in APP.rglob("*.py"):
			rel = path.relative_to(APP).as_posix()
			if rel.startswith(("kremio_actions/", "tests/")):
				continue
			for name in self._imports(path):
				if name.startswith("kremio_connect") or "kremio_actions" in name:
					offenders.append(f"{rel}: {name}")
		self.assertEqual(offenders, [])

	def test_the_hooks_name_what_exists_and_require_nothing(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		values = {}
		for node in tree.body:
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
				try:
					values[node.targets[0].id] = ast.literal_eval(node.value)
				except ValueError:
					pass
		self.assertEqual(
			values["kremio_time_clock"], ["erpnext_enhancements.kremio_actions.time_clock.SapphireTimeClock"]
		)
		self.assertNotIn("kremio_connect", values.get("required_apps", []))
		# Frappe reads add_to_apps_screen for its own screens; Kremio reads kremio_web_apps alone.
		self.assertNotIn("add_to_apps_screen", values)
		(entry,) = values["kremio_web_apps"]
		self.assertEqual(entry["route"], "/kiosk")
		self.assertEqual(
			entry["has_permission"], "erpnext_enhancements.workforce.time_clock.kiosk_in_kremio_apps"
		)
		self.assertTrue(
			(APP / "public" / entry["logo"].removeprefix("/assets/erpnext_enhancements/")).is_file()
		)
		self.assertTrue(callable(TC.kiosk_in_kremio_apps))


class KioskInKremioApps(unittest.TestCase):
	def setUp(self):
		_reset()

	def allowed(self, path):
		FRAPPE.local.request = types.SimpleNamespace(path=path)
		return TC.kiosk_in_kremio_apps()

	def test_only_while_kremio_asks(self):
		self.assertTrue(self.allowed("/api/method/kremio_connect.api.run"))
		self.assertTrue(self.allowed("/api/v2/method/kremio_connect.api.run"))
		for path in ("/apps", "/desk", "/api/method/frappe.apps.get_apps", "/api/method/login", "/kiosk", ""):
			with self.subTest(path=path):
				self.assertFalse(self.allowed(path))
		FRAPPE.local.request = None
		self.assertFalse(TC.kiosk_in_kremio_apps())

	def test_only_for_someone_with_an_employee(self):
		STATE["employees"].pop(USER)
		self.assertFalse(self.allowed("/api/method/kremio_connect.api.run"))


# --------------------------------------------------------------------------- 8. log_time unchanged


LOG_TIME_ARGS = [
	"project",
	"action",
	"lat",
	"lng",
	"description",
	"task",
	"time_category",
	"skip_reason",
	"accuracy",
	"offsite_acknowledged",
	"break_minutes",
]


class LogTimeUnchanged(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		tree = ast.parse(TIME_KIOSK.read_text(encoding="utf-8"))
		cls.defs = _defined(tree)

	def setUp(self):
		_reset()
		self.closed = []
		self.ns = _cut(
			TIME_KIOSK,
			(
				"log_time",
				"_log_time",
				"_photo_verdict",
				"_pause_log_entries",
				"_pause_log_opened",
				"_pause_log_closed",
			),
			{
				"frappe": FRAPPE,
				"_": lambda text, *a, **k: text,
				"json": json,
				"cint": _cint,
				"flt": _flt,
				"get_datetime": _get_datetime,
				"now_datetime": lambda: STATE["now"],
				"datetime": datetime,
				"photo_gate": sys.modules["erpnext_enhancements.workforce.photo_gate"],
				"_new_interval": self.new_interval,
				"_close_interval": self.close_interval,
				"_offsite_payload": lambda doc, which: None,
			},
		)

	def new_interval(self, employee, project, task, category, description, now_dt, lat, lng, accuracy, ack):
		return _IntervalDoc(
			{"employee": employee, "project": project, "status": "Open", "start_time": now_dt, "photos": []}
		)

	def close_interval(self, doc, now_dt, lat, lng, accuracy, photo_status, skip_reason):
		self.closed.append(now_dt)
		doc.status, doc.end_time = "Completed", now_dt

	def test_an_event_time_that_is_not_a_datetime_is_refused_not_taken_as_now(self):
		for bad in (M("2026-12-11 11:00:00"), "2026-12-11 11:00:00", 0, float("nan")):
			with self.subTest(bad=bad), self.assertRaises(ValidationError):
				self.ns["_log_time"](action="Start", project="PROJ-1", at=bad, via="Kremio")
		self.assertEqual((self.closed, STATE["inserted"], STATE["saved"]), ([], [], []))

	def test_the_whitelisted_signature_is_the_pwas(self):
		fn = self.defs["log_time"]
		self.assertEqual([a.arg for a in fn.args.args], LOG_TIME_ARGS)
		self.assertTrue(all(isinstance(d, ast.Constant) and d.value is None for d in fn.args.defaults))
		self.assertEqual(len(fn.args.defaults), len(LOG_TIME_ARGS))
		self.assertEqual(ast.unparse(fn.decorator_list[0]), "frappe.whitelist(methods=['POST'])")
		self.assertEqual(self.defs["_log_time"].decorator_list, [])  # never reachable over HTTP

	def test_log_time_passes_every_argument_and_nothing_else(self):
		seen = {}
		self.ns["_log_time"] = lambda **kwargs: seen.update(kwargs) or "result"
		args = {name: f"v-{name}" for name in LOG_TIME_ARGS}
		self.assertEqual(self.ns["log_time"](**args), "result")
		self.assertEqual(seen, args)

	def test_a_kiosk_pause_and_resume_are_logged_at_now_with_no_hold_or_source(self):
		row = _interval()
		self.ns["log_time"](action="Pause", break_minutes=30)
		self.assertEqual(
			(row["status"], row["last_pause_time"], row["planned_break_minutes"]),
			("Paused", STATE["now"], 30),
		)
		self.assertEqual(json.loads(row["pause_log"]), [["2026-12-11 12:00:00", None]])
		STATE["now"] = L("2026-12-11 12:30:00")
		self.ns["log_time"](action="Resume")
		self.assertEqual(
			(row["status"], row["last_pause_time"], row["total_paused_seconds"]), ("Open", None, 1800.0)
		)
		self.assertEqual(json.loads(row["pause_log"]), [["2026-12-11 12:00:00", "2026-12-11 12:30:00"]])
		self.assertEqual(STATE["held"], [])
		self.assertNotIn("closed_via", row)

	def test_a_kiosk_stop_is_at_now(self):
		row = _interval()
		self.ns["log_time"](action="Stop")
		self.assertEqual(self.closed, [STATE["now"]])
		self.assertNotIn("closed_via", row)

	def test_kremio_gives_the_time_the_source_and_the_hold(self):
		row = _interval()
		at = L("2026-12-11 11:40:00")
		self.ns["_log_time"](action="Pause", at=at, hold_reason="late", via="Kremio")
		self.assertEqual(
			STATE["held"], [{"added": False, "status": "Open", "end_time": None, "inserted": True}]
		)
		self.assertEqual((row["last_pause_time"], row["time_edit_reason"]), (at, "late"))
		self.assertEqual(json.loads(row["pause_log"]), [["2026-12-11 11:40:00", None]])
		self.ns["_log_time"](action="Resume", at=L("2026-12-11 11:50:00"), via="Kremio")
		self.ns["_log_time"](action="Stop", at=L("2026-12-11 11:55:00"), hold_reason="late", via="Kremio")
		self.assertEqual(self.closed, [L("2026-12-11 11:55:00")])
		self.assertEqual(STATE["held"][-1]["status"], "Open")  # recorded before the close
		self.assertEqual(row["closed_via"], "Kremio")

	def test_a_second_held_event_adds_its_reason_below_the_first(self):
		row = _interval(time_edit_reason="Forgot to clock in; started at 7", edit_approval="Waiting")
		self.ns["_log_time"](
			action="Pause", at=L("2026-12-11 11:40:00"), hold_reason="break start", via="Kremio"
		)
		self.ns["_log_time"](
			action="Resume", at=L("2026-12-11 11:50:00"), hold_reason="break end", via="Kremio"
		)
		self.assertEqual(row["time_edit_reason"], "Forgot to clock in; started at 7\nbreak start\nbreak end")
		self.ns["_log_time"](
			action="Pause", at=L("2026-12-11 11:55:00"), hold_reason="break end", via="Kremio"
		)
		self.assertEqual(row["time_edit_reason"].count("break end"), 1)  # the same words, once
		decided = _interval(
			name=OTHER_INTERVAL, employee=OTHER_EMPLOYEE, time_edit_reason="old", edit_approval="Approved"
		)
		STATE["employees"][USER] = (OTHER_EMPLOYEE, "Field Tech")
		self.ns["_log_time"](action="Pause", at=L("2026-12-11 11:40:00"), hold_reason="new", via="Kremio")
		self.assertEqual(decided["time_edit_reason"], "new")  # a decided reason is not carried on

	def test_a_callers_photo_verdict_only_ever_turns_captured_into_skipped(self):
		verdict = self.ns["_photo_verdict"]
		self.assertEqual(verdict("Captured", "Skipped"), "Skipped")
		for kiosk, caller in (
			("Captured", None),
			("Captured", "Captured"),
			("Skipped", "Captured"),
			("Not Required", "Skipped"),
			("Not Required", "Captured"),
			("Skipped", None),
		):
			with self.subTest(kiosk=kiosk, caller=caller):
				self.assertEqual(verdict(kiosk, caller), kiosk)

	def test_a_held_clock_in_is_recorded_as_added_before_it_is_inserted(self):
		self.ns["_log_time"](
			action="Start",
			project="PROJ-1",
			time_category="Labor",
			at=L("2026-12-11 11:00:00"),
			hold_reason="late",
			via="Kremio",
		)
		self.assertEqual(
			STATE["held"], [{"added": True, "status": "Open", "end_time": None, "inserted": False}]
		)
		(name,) = STATE["inserted"]
		self.assertEqual(
			(STATE["intervals"][name]["opened_via"], STATE["intervals"][name]["start_time"]),
			("Kremio", L("2026-12-11 11:00:00")),
		)

	def test_a_resume_with_no_open_pause_leaves_the_log_alone(self):
		row = _interval(status="Paused", last_pause_time="2026-12-11 11:00:00")
		self.ns["log_time"](action="Resume")
		self.assertIsNone(row["pause_log"])
		self.assertEqual(KIOSK._pause_log_entries("not json"), [])


# --------------------------------------------------------------------------- the real photo gate


class RealPhotoGate(unittest.TestCase):
	"""A Kremio clock-out through the real ``photo_gate`` and the kiosk's real ``_log_time`` and
	``_close_interval``: minimum 1, one photo still on the phone, a skip reason."""

	def setUp(self):
		_reset()
		STATE["settings"].update(min_photos_per_interval=1, require_job_photos=1)
		ns = {"frappe": FRAPPE, "_": lambda text, *a, **k: text, "cint": _cint}
		ns["get_settings"] = lambda: dict(STATE["settings"])
		gate = types.ModuleType("erpnext_enhancements.workforce.photo_gate")
		gate.__dict__.update(
			_cut(
				PHOTO_GATE,
				(
					"CAPTURED_STATES",
					"UNSETTLED_STATES",
					"STATUS_NOT_REQUIRED",
					"STATUS_REQUIRED",
					"STATUS_CAPTURED",
					"STATUS_SKIPPED",
					"gate_enabled",
					"minimum_photos",
					"photos_captured",
					"has_unsettled_uploads",
					"check",
					"stamp",
					"_interval_has_photo_fields",
				),
				ns,
			)
		)
		kiosk = _cut(
			TIME_KIOSK,
			("_log_time", "_photo_verdict", "_close_interval", "_pause_log_entries"),
			{
				"frappe": FRAPPE,
				"_": lambda text, *a, **k: text,
				"json": json,
				"cint": _cint,
				"flt": _flt,
				"get_datetime": _get_datetime,
				"now_datetime": lambda: STATE["now"],
				"datetime": datetime,
				"photo_gate": gate,
				"_valid_coords": lambda lat, lng: lat is not None and lng is not None,
				"_distance_to_site": lambda doc, lat, lng: None,
				"_is_offsite": lambda doc, distance: None,
				"_stamp_tracking_health": lambda doc: None,
				"sync_interval_to_timesheet": lambda doc: None,
				"_offsite_payload": lambda doc, which: None,
			},
		)
		import erpnext_enhancements.workforce as workforce_package

		for patcher in (
			mock.patch.dict(sys.modules, {"erpnext_enhancements.workforce.photo_gate": gate}),
			mock.patch.object(workforce_package, "photo_gate", gate),
			mock.patch.object(KIOSK, "_log_time", kiosk["_log_time"]),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def event(self, at):
		return {"event_uid": UID, "event_ms": M(at), "at_ms": M(at), "received_ms": M(at), "online": True}

	def test_a_skip_with_only_a_pending_photo_is_stamped_skipped_with_its_reason(self):
		row = _interval(photos=[_photo("a", "Pending")])
		TC.clock(USER, "out", self.event("2026-12-11 11:59:00"), skip_reason="Customer declined photos")
		self.assertEqual(
			(row["status"], row["photo_status"], row["photo_skip_reason"], row["photos_pending_upload"]),
			("Completed", "Skipped", "Customer declined photos", 1),
		)

	def test_an_uploaded_photo_is_captured_and_a_skip_reason_is_not_stored(self):
		row = _interval(photos=[_photo("a", "Uploaded", "FILE-1")])
		TC.clock(USER, "out", self.event("2026-12-11 11:59:00"), skip_reason="not needed")
		self.assertEqual(
			(row["photo_status"], row["photo_skip_reason"], row["photos_pending_upload"]),
			("Captured", None, 0),
		)

	def test_no_photo_and_no_reason_is_refused_and_the_interval_stays_open(self):
		row = _interval(photos=[_photo("a", "Pending")])
		with self.assertRaises(TC.Refusal) as caught:
			TC.clock(USER, "out", self.event("2026-12-11 11:59:00"))
		self.assertEqual((caught.exception.reason, caught.exception.details["have"]), ("photos_required", 0))
		self.assertEqual((row["status"], row.get("photo_status")), ("Open", None))

	def test_the_kiosk_itself_still_counts_the_pending_photo(self):
		row = _interval(photos=[_photo("a", "Pending")])
		KIOSK._log_time(action="Stop", skip_reason="Customer declined photos")
		self.assertEqual((row["photo_status"], row["photo_skip_reason"]), ("Captured", None))


# --------------------------------------------------------------------------- the schema


def _fields(path):
	return {f["fieldname"]: f for f in json.loads(path.read_text(encoding="utf-8"))["fields"]}


class Schema(unittest.TestCase):
	def test_the_notice_defaults_are_the_controllers(self):
		# Every other field is held equal to DEFAULTS by test_time_correction_requests; the notice
		# is checked here too, as the one place its wording is reviewed.
		tree = ast.parse(SETTINGS_PY.read_text(encoding="utf-8"))
		(node,) = [
			n
			for n in tree.body
			if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "DEFAULTS"
		]
		defaults = ast.literal_eval(node.value)
		fields = _fields(SETTINGS_JSON)
		self.assertEqual(fields["tracking_consent_text"]["default"], defaults["tracking_consent_text"])
		self.assertEqual(
			(fields["tracking_policy_version"]["default"], defaults["tracking_policy_version"]), ("1", "1")
		)
		self.assertIn(
			"Turning location off never stops you from clocking in or out.", defaults["tracking_consent_text"]
		)
		# The ending the operations manager approved: the clock-event location is kept without consent.
		self.assertIn("That happens even if you don't accept this notice.", defaults["tracking_consent_text"])

	def test_the_backfill_patch_is_registered_and_applies_no_policy_flip(self):
		self.assertIn(
			"erpnext_enhancements.patches.backfill_time_clock_notice_defaults",
			PATCHES_TXT.read_text(encoding="utf-8").split(),
		)
		source = PATCH.read_text(encoding="utf-8")
		tree = ast.parse(source)
		self.assertIn("execute", _defined(tree))
		calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
		self.assertIn("backfill_time_kiosk_settings_defaults", calls)
		self.assertNotIn("apply_policy_flips", calls)

	def test_pause_log_has_no_default(self):
		# A default on a normal doctype's new column is written into every existing row by the ALTER.
		field = _fields(JOB_INTERVAL_JSON)["pause_log"]
		self.assertNotIn("default", field)
		self.assertEqual(
			(field["fieldtype"], field.get("read_only"), field.get("hidden")), ("Long Text", 1, 1)
		)

	def test_consent_rows_are_written_by_the_clock_only(self):
		meta = json.loads(CONSENT_JSON.read_text(encoding="utf-8"))
		self.assertEqual((meta["module"], meta.get("in_create")), ("Workforce", 1))
		for field in meta["fields"]:
			if field["fieldtype"] not in ("Section Break", "Column Break"):
				self.assertEqual(field.get("read_only"), 1, field["fieldname"])
		for perm in meta["permissions"]:
			self.assertFalse(perm.get("write") or perm.get("create"), perm["role"])
		(employee,) = [p for p in meta["permissions"] if p["role"] == "Employee"]
		self.assertEqual(employee.get("if_owner"), 1)

	def test_tracking_setting_changes_are_written_by_the_settings_save_only(self):
		meta = json.loads((TRACKING_CHANGE / "tracking_setting_change.json").read_text(encoding="utf-8"))
		self.assertEqual(
			(meta["name"], meta["module"], meta.get("in_create"), meta.get("issingle", 0)),
			("Tracking Setting Change", "Workforce", 1, 0),
		)
		fields = {f["fieldname"]: f for f in meta["fields"]}
		for name in (
			"changed_at",
			"changed_by",
			"enable_tracking",
			"tracking_policy_version",
			"previous_enable_tracking",
			"previous_policy_version",
		):
			self.assertEqual(fields[name].get("read_only"), 1, name)
			# A default would make a row carry a value nobody wrote.
			self.assertNotIn("default", fields[name], name)
		for perm in meta["permissions"]:
			self.assertFalse(perm.get("write") or perm.get("create") or perm.get("delete"), perm["role"])
		# Frappe derives the class name from the DocType's name; a different one is force-deleted.
		tree = ast.parse((TRACKING_CHANGE / "tracking_setting_change.py").read_text(encoding="utf-8"))
		self.assertIn("TrackingSettingChange", [n.name for n in tree.body if isinstance(n, ast.ClassDef)])
		# Nothing writes a row on migrate: the rows carry the values before, so no baseline is needed.
		for path in [PATCHES_TXT, *(APP / "patches").glob("*.py")]:
			text = path.read_text(encoding="utf-8")
			self.assertFalse(
				"Tracking Setting Change" in text or "tracking_setting_change" in text, path.name
			)

	def test_the_kremio_sign_out_fields_are_read_only_and_need_no_backfill(self):
		# v1.920.0. Only the Check carries a default ("0", which the ALTER writes into every existing
		# row: correct, no interval was flagged before). The time and the note have none, and no patch
		# writes any of them: schema only.
		meta = json.loads(JOB_INTERVAL_JSON.read_text(encoding="utf-8"))
		fields = _fields(JOB_INTERVAL_JSON)
		expected = {
			"kremio_signed_out": ("Check", "0"),
			"kremio_signed_out_at": ("Datetime", None),
			"kremio_sign_out_note": ("Small Text", None),
		}
		for name, (fieldtype, default) in expected.items():
			field = fields[name]
			self.assertEqual(
				(field["fieldtype"], field.get("default"), field.get("read_only"), field.get("no_copy")),
				(fieldtype, default, 1, 1),
				name,
			)
		order = meta["field_order"]
		start = order.index("kremio_sign_out_section")
		self.assertEqual(order[start + 1 : start + 4], list(expected))
		self.assertGreater(meta["modified"], "2026-12-14 18:00:00.000000")  # or migrate skips the sync
		for path in [PATCHES_TXT, *(APP / "patches").glob("*.py")]:
			text = path.read_text(encoding="utf-8")
			self.assertNotIn("kremio_signed_out", text, path.name)
			self.assertNotIn("kremio_sign_out_note", text, path.name)

	def test_the_auto_close_fields_have_no_default_and_no_backfill(self):
		# A default on a normal doctype's new column is written into every existing row by the
		# ALTER. With none, an interval auto-closed before v1.913.0 has no auto_close_end, so a late
		# clock-out never replaces its end: conservative, and no patch writes prod data.
		meta = json.loads(JOB_INTERVAL_JSON.read_text(encoding="utf-8"))
		fields = _fields(JOB_INTERVAL_JSON)
		for name in ("auto_close_end", "late_clock_out"):
			field = fields[name]
			self.assertNotIn("default", field, name)
			self.assertEqual(
				(field["fieldtype"], field.get("read_only"), field.get("no_copy")), ("Datetime", 1, 1), name
			)
		order = meta["field_order"]
		self.assertEqual(
			order[order.index("auto_close_reason") : order.index("auto_close_reason") + 3],
			["auto_close_reason", "auto_close_end", "late_clock_out"],
		)
		self.assertGreater(meta["modified"], "2026-12-11 12:00:00.000000")  # or migrate skips the sync
		for path in [PATCHES_TXT, *(APP / "patches").glob("*.py")]:
			text = path.read_text(encoding="utf-8")
			self.assertFalse("auto_close_end" in text or "late_clock_out" in text, path.name)


if __name__ == "__main__":
	unittest.main()
