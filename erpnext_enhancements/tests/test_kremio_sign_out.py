"""A Kremio sign-in that ends while its owner is clocked in (v1.920.0): ``workforce/kremio_sign_out.py``.

Kremio Connect 0.13.0 tells the time clock provider when a person's Kremio sign-in on the site ends
(signed out in the app, revoked or deleted in the desk). The provider flags the person's open
interval for review and emails them and their supervisor. What must hold, and why each is worth a
test:

1. **It only flags.** The write is the three flag fields and nothing else: never ``end_time``,
   never ``status``, never a ``save()`` that would run the clock-out's rules. And it leaves
   ``modified`` alone, so a clock-out that loaded the interval a moment earlier still saves.
2. **Open and Paused intervals of that person only,** judged again under a row lock.
3. **Once per interval.** One already flagged is left alone: no second write, no second email.
4. **Another live sign-in: no flag and no email.** Kremio Connect's ``signed_in_elsewhere`` means
   another phone the person can still clock out from. Only a log line, never ``log_error``.
5. **Nothing before the migrate.** Without the columns it does nothing, and never raises.
6. **The email goes to the person and their supervisor,** referencing the interval; a failure to
   send is logged and does not undo the flag.
7. **A stale copy can't save the flag away.** ``JobInterval.before_validate`` puts the stored flag
   back; ``before_validate`` because v16 runs it even under ``flags.ignore_validate``.
8. **The supervisor digest lists flagged intervals by when the sign-in ended,** so a flag set after
   a day's digest ran reaches the next one, and asks for the columns only once they exist.
9. **My Day shows it**, with the same column guard.

Bench-free: the real modules over a stand-in ``frappe``, ``time_clock``, ``sweeper`` and
``email_style``; each test reads what was written from small fake tables.

Run: python -m unittest erpnext_enhancements.tests.test_kremio_sign_out
"""

import ast
import importlib
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
MODULE = "erpnext_enhancements.workforce.kremio_sign_out"
DIGEST = "erpnext_enhancements.workforce.digest"
CONTROLLER = "erpnext_enhancements.workforce.doctype.job_interval.job_interval"
SETTINGS_MODULE = "erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings"
TIME_KIOSK = APP / "api" / "time_kiosk.py"
MYDAY_JS = APP / "public" / "js" / "kiosk" / "myday.js"
FORM_JS = APP / "workforce" / "doctype" / "job_interval" / "job_interval.js"

USER = "tech@example.com"
EMPLOYEE = "HR-EMP-0001"
NOW = datetime(2026, 12, 14, 15, 0, 0)
ENDED_MS = 1_765_746_000_000
ENDED_AT = datetime(2026, 12, 14, 14, 0, 0)
FLAG_FIELDS = {"kremio_signed_out", "kremio_signed_out_at", "kremio_sign_out_note"}

STATE = {}


class _Dict(dict):
	def __getattr__(self, key):
		return self.get(key)


class BadInput(Exception):
	pass


class _Db:
	def has_column(self, doctype, column):
		if doctype != "Job Interval":
			raise AssertionError((doctype, column))
		if STATE["columns_raise"]:
			raise RuntimeError("TableMissingError")
		return STATE["columns"]

	def get_value(self, doctype, name, fields=None, as_dict=False, for_update=False, **kwargs):
		if doctype == "Job Interval":
			STATE["locked"].append((name, for_update))
			row = STATE["intervals"].get(name)
			return _Dict({f: row.get(f) for f in fields}) if row else None
		if doctype == "Project":
			return {"PROJ-1": "Plaza fountain"}.get(name)
		raise AssertionError((doctype, name))

	def set_value(self, doctype, name, values, update_modified=True, **kwargs):
		assert doctype == "Job Interval", doctype
		STATE["set_values"].append((name, dict(values), update_modified))
		STATE["intervals"][name].update(values)


def _between(value, bounds):
	low, high = (datetime.fromisoformat(b) for b in bounds)
	return value is not None and low <= value <= high


def _get_all(doctype, filters=None, fields=None, order_by=None, **kwargs):
	if doctype == "Job Interval":
		filters = filters or {}
		STATE["get_all"].append({"filters": filters, "fields": list(fields), "order_by": order_by})
		rows = []
		for row in STATE["intervals"].values():
			if "employee" in filters and row["employee"] != filters["employee"]:
				continue
			if "status" in filters and row["status"] not in filters["status"][1]:
				continue
			if "kremio_signed_out" in filters and row["kremio_signed_out"] != filters["kremio_signed_out"]:
				continue
			if any(
				field in filters and not _between(row.get(field), filters[field][1])
				for field in ("start_time", "kremio_signed_out_at")
			):
				continue
			rows.append(row)
		rows.sort(key=lambda r: r["start_time"])
		return [_Dict({f: r.get(f) for f in fields}) for r in rows]
	if doctype == "Project":
		return [("PROJ-1", "Plaza fountain")]
	raise AssertionError(doctype)


def _sendmail(**kwargs):
	if STATE["sendmail_raises"]:
		raise RuntimeError("SMTP is down")
	STATE["mail"].append(kwargs)


def _make_frappe():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *args, **kwargs: text
	frappe.db = _Db()
	frappe.get_all = _get_all
	frappe.sendmail = _sendmail
	frappe.log_error = lambda *args, **kwargs: STATE["errors"].append(kwargs)
	frappe.logger = lambda name=None, **kwargs: types.SimpleNamespace(
		info=lambda message: STATE["logged"].append((name, message))
	)
	frappe.throw = lambda message, *args, **kwargs: (_ for _ in ()).throw(Exception(message))
	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda value: int(float(value or 0))
	utils.flt = lambda value, *args: float(value or 0)
	utils.now_datetime = lambda: NOW
	utils.format_datetime = lambda value, *args: f"dt({value})"
	utils.format_date = lambda value, *args: f"d({value})"
	utils.get_url_to_form = lambda doctype, name: f"/app/{doctype}/{name}"
	utils.get_url = lambda path="": path
	utils.getdate = lambda value=None: value
	utils.add_days = lambda value, days: value
	utils.nowdate = lambda: "2026-12-14"
	frappe.utils = utils
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")

	class Document:
		pass

	document.Document = Document
	model.document = document
	frappe.model = model
	return {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.model": model,
		"frappe.model.document": document,
	}


def _fake_time_clock():
	module = types.ModuleType("erpnext_enhancements.workforce.time_clock")
	module.BadInput = BadInput

	def employee_for(user):
		return STATE["employees"].get(user)

	def ms_to_site_naive(ms):
		if not isinstance(ms, int):
			raise BadInput("not a number")
		return ENDED_AT

	module.employee_for = employee_for
	module.ms_to_site_naive = ms_to_site_naive
	return module


def _fake_sweeper():
	module = types.ModuleType("erpnext_enhancements.workforce.sweeper")

	def notify_recipients(employee):
		STATE["recipients_for"].append(employee)
		return list(STATE["recipients"])

	module.notify_recipients = notify_recipients
	return module


def _fake_email_style():
	module = types.ModuleType("erpnext_enhancements.email_style")

	def tag(name):
		return lambda *args, **kwargs: f"<{name}>{args!r}</{name}>"

	for name in ("callout", "kv", "p", "button", "h", "table", "kpis", "links"):
		setattr(module, name, tag(name))
	module.wrap = lambda body, **kwargs: f"<wrap {kwargs!r}>{body}</wrap>"
	return module


def _fake_settings():
	module = types.ModuleType(SETTINGS_MODULE)
	module.get_settings = lambda: {"send_supervisor_digest": 1}
	return module


SWAPPED = (
	"frappe",
	"frappe.utils",
	"frappe.model",
	"frappe.model.document",
	"erpnext_enhancements.email_style",
	"erpnext_enhancements.workforce.time_clock",
	"erpnext_enhancements.workforce.sweeper",
	SETTINGS_MODULE,
	MODULE,
	DIGEST,
	CONTROLLER,
)
PACKAGE_ATTRS = ("time_clock", "sweeper", "kremio_sign_out", "digest")
_SAVED_MODULES = {}
_SAVED_ATTRS = {}
SIGN_OUT = DIGEST_MOD = CONTROLLER_MOD = None


def setUpModule():
	global SIGN_OUT, DIGEST_MOD, CONTROLLER_MOD
	import erpnext_enhancements
	import erpnext_enhancements.workforce as workforce_package

	for name in SWAPPED:
		_SAVED_MODULES[name] = sys.modules.pop(name, None)
	for attr in PACKAGE_ATTRS:
		_SAVED_ATTRS[attr] = workforce_package.__dict__.pop(attr, None)
	_SAVED_ATTRS["email_style"] = erpnext_enhancements.__dict__.pop("email_style", None)

	fakes = {
		**_make_frappe(),
		"erpnext_enhancements.email_style": _fake_email_style(),
		"erpnext_enhancements.workforce.time_clock": _fake_time_clock(),
		"erpnext_enhancements.workforce.sweeper": _fake_sweeper(),
		SETTINGS_MODULE: _fake_settings(),
	}
	sys.modules.update(fakes)
	workforce_package.time_clock = fakes["erpnext_enhancements.workforce.time_clock"]
	workforce_package.sweeper = fakes["erpnext_enhancements.workforce.sweeper"]
	erpnext_enhancements.email_style = fakes["erpnext_enhancements.email_style"]

	SIGN_OUT = importlib.import_module(MODULE)
	DIGEST_MOD = importlib.import_module(DIGEST)
	CONTROLLER_MOD = importlib.import_module(CONTROLLER)


def tearDownModule():
	import erpnext_enhancements
	import erpnext_enhancements.workforce as workforce_package

	for name in SWAPPED:
		sys.modules.pop(name, None)
		if _SAVED_MODULES.get(name) is not None:
			sys.modules[name] = _SAVED_MODULES[name]
	for attr in PACKAGE_ATTRS:
		workforce_package.__dict__.pop(attr, None)
		if _SAVED_ATTRS.get(attr) is not None:
			setattr(workforce_package, attr, _SAVED_ATTRS[attr])
	erpnext_enhancements.__dict__.pop("email_style", None)
	if _SAVED_ATTRS.get("email_style") is not None:
		erpnext_enhancements.email_style = _SAVED_ATTRS["email_style"]


def _interval(name, employee=EMPLOYEE, status="Open", start="2026-12-14 07:00:00", **fields):
	row = {
		"name": name,
		"employee": employee,
		"project": "PROJ-1",
		"start_time": datetime.fromisoformat(start),
		"end_time": None,
		"status": status,
		"kremio_signed_out": 0,
		"kremio_signed_out_at": None,
		"kremio_sign_out_note": None,
		**fields,
	}
	STATE["intervals"][name] = row
	return row


def _reset(**overrides):
	STATE.clear()
	STATE.update(
		employees={USER: (EMPLOYEE, "Field Tech"), "other@example.com": ("HR-EMP-0002", "Other Tech")},
		intervals={},
		columns=True,
		columns_raise=False,
		locked=[],
		set_values=[],
		get_all=[],
		mail=[],
		errors=[],
		logged=[],
		recipients=["tech@example.com", "supervisor@example.com"],
		recipients_for=[],
		sendmail_raises=False,
	)
	STATE.update(overrides)


def _flag(user=USER, reason="signed_out", ended_ms=ENDED_MS, elsewhere=False):
	return SIGN_OUT.flag_open_intervals(user, reason, ended_ms, elsewhere)


class FlagOnly(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_an_open_interval_is_flagged_and_nothing_else_is_written(self):
		before = dict(_interval("JI-1"))
		self.assertEqual(_flag(), ["JI-1"])
		((name, values, _update_modified),) = STATE["set_values"]
		self.assertEqual(name, "JI-1")
		self.assertEqual(set(values), FLAG_FIELDS)
		self.assertEqual((values["kremio_signed_out"], values["kremio_signed_out_at"]), (1, ENDED_AT))
		# The clock-out's fields are exactly as they were.
		row = STATE["intervals"]["JI-1"]
		for field in ("end_time", "status", "start_time", "project", "employee"):
			self.assertEqual(row[field], before[field], field)

	def test_modified_is_left_alone(self):
		# A clock-out that loaded the interval a moment earlier must still save.
		_interval("JI-1")
		_flag()
		self.assertIs(STATE["set_values"][0][2], False)

	def test_a_paused_interval_is_flagged_too(self):
		_interval("JI-1", status="Paused")
		self.assertEqual(_flag(), ["JI-1"])
		self.assertEqual(STATE["intervals"]["JI-1"]["status"], "Paused")

	def test_completed_and_other_peoples_intervals_are_not_touched(self):
		_interval("JI-1", status="Completed", end_time=datetime(2026, 12, 14, 11, 0))
		_interval("JI-2", employee="HR-EMP-0002")
		self.assertEqual(_flag(), [])
		self.assertEqual((STATE["set_values"], STATE["mail"]), ([], []))
		(query,) = STATE["get_all"]
		self.assertEqual(query["filters"], {"employee": EMPLOYEE, "status": ["in", ["Open", "Paused"]]})

	def test_the_status_is_judged_again_under_a_row_lock(self):
		# Listed while open, clocked out before the lock was granted: left alone.
		_interval("JI-1")
		real_get_value = SIGN_OUT.frappe.db.get_value

		def clocked_out_meanwhile(doctype, name, *args, **kwargs):
			if doctype == "Job Interval":
				STATE["intervals"][name]["status"] = "Completed"
			return real_get_value(doctype, name, *args, **kwargs)

		SIGN_OUT.frappe.db.get_value = clocked_out_meanwhile
		try:
			self.assertEqual(_flag(), [])
		finally:
			SIGN_OUT.frappe.db.get_value = real_get_value
		self.assertEqual(STATE["locked"], [("JI-1", True)])
		self.assertEqual(STATE["set_values"], [])

	def test_every_open_interval_of_the_person_is_flagged(self):
		# One Open and one Paused can both exist (a switch); each gets its own flag and email.
		_interval("JI-1", status="Paused", start="2026-12-14 07:00:00")
		_interval("JI-2", start="2026-12-14 10:00:00")
		self.assertEqual(_flag(), ["JI-1", "JI-2"])
		self.assertEqual([m["reference_name"] for m in STATE["mail"]], ["JI-1", "JI-2"])


class OncePerInterval(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_an_interval_already_flagged_is_left_alone(self):
		_interval("JI-1")
		_flag()
		first = dict(STATE["intervals"]["JI-1"])
		self.assertEqual(_flag(reason="revoked"), [])
		self.assertEqual(len(STATE["set_values"]), 1)
		self.assertEqual(len(STATE["mail"]), 1)
		self.assertEqual(STATE["intervals"]["JI-1"], first)


class SignedInElsewhere(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_another_live_sign_in_flags_nothing_and_emails_nobody(self):
		# The person can still clock out from the other phone.
		_interval("JI-1")
		_interval("JI-2", status="Paused", start="2026-12-14 06:00:00")
		self.assertEqual(_flag(elsewhere=True), [])
		self.assertEqual((STATE["set_values"], STATE["mail"], STATE["locked"]), ([], [], []))
		for name in ("JI-1", "JI-2"):
			self.assertEqual(STATE["intervals"][name]["kremio_signed_out"], 0)
		# A log line, never an Error Log row: those are emailed as alerts.
		self.assertEqual(STATE["errors"], [])
		((logger, message),) = STATE["logged"]
		self.assertEqual(logger, "kremio_sign_out")
		self.assertEqual((message["user"], message["reason"]), (USER, "signed_out"))

	def test_without_one_the_interval_is_flagged_and_the_note_says_so(self):
		_interval("JI-1")
		self.assertEqual(_flag(reason="revoked"), ["JI-1"])
		note = STATE["intervals"]["JI-1"]["kremio_sign_out_note"]
		self.assertIn("with no other Kremio sign-in left", note)
		self.assertIn("revoked in the desk", note)
		self.assertIn("Nothing was changed", note)
		self.assertEqual(STATE["logged"], [])
		self.assertNotIn("Another Kremio sign-in", STATE["mail"][0]["message"])


class Guards(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_before_the_migrate_nothing_happens(self):
		_interval("JI-1")
		for overrides in ({"columns": False}, {"columns_raise": True}):
			STATE.update(overrides)
			self.assertEqual(_flag(), [], overrides)
		self.assertEqual((STATE["set_values"], STATE["mail"], STATE["get_all"]), ([], [], []))

	def test_no_employee_and_no_user_flag_nothing(self):
		_interval("JI-1")
		self.assertEqual(_flag(user="stranger@example.com"), [])
		self.assertEqual(_flag(user=None), [])
		self.assertEqual(STATE["set_values"], [])

	def test_an_unreadable_end_time_falls_back_to_now(self):
		_interval("JI-1")
		_flag(ended_ms="soon")
		self.assertEqual(STATE["intervals"]["JI-1"]["kremio_signed_out_at"], NOW)


class Email(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_person_and_their_supervisor_are_told_about_the_interval(self):
		_interval("JI-1")
		_flag()
		self.assertEqual(STATE["recipients_for"], [EMPLOYEE])
		(mail,) = STATE["mail"]
		self.assertEqual(mail["recipients"], ["tech@example.com", "supervisor@example.com"])
		self.assertEqual((mail["reference_doctype"], mail["reference_name"]), ("Job Interval", "JI-1"))
		self.assertIn("Field Tech", mail["subject"])
		self.assertIn("Plaza fountain", mail["subject"])
		self.assertIn("nothing has been changed", mail["message"])
		self.assertIn("/app/Job Interval/JI-1", mail["message"])

	def test_no_recipients_no_email(self):
		_interval("JI-1")
		STATE["recipients"] = []
		self.assertEqual(_flag(), ["JI-1"])
		self.assertEqual(STATE["mail"], [])

	def test_a_failed_email_is_logged_and_the_flag_stays(self):
		_interval("JI-1")
		STATE["sendmail_raises"] = True
		self.assertEqual(_flag(), ["JI-1"])
		self.assertEqual(STATE["intervals"]["JI-1"]["kremio_signed_out"], 1)
		self.assertEqual([e.get("title") for e in STATE["errors"]], ["Kremio sign-out email: JI-1"])


class _Copy:
	"""A Job Interval as ``before_validate`` sees it, over the controller's own method."""

	def __init__(self, values, stored, new=False):
		self.values, self.stored, self.new = dict(values), stored, new

	def is_new(self):
		return self.new

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, value):
		self.values[key] = value

	def get_doc_before_save(self):
		return None if self.stored is None else _Dict(self.stored)


class StaleCopy(unittest.TestCase):
	def _save(self, values, stored, new=False):
		copy = _Copy(values, stored, new)
		CONTROLLER_MOD.JobInterval.before_validate(copy)
		return copy.values

	def test_a_copy_loaded_before_the_flag_keeps_the_stored_flag(self):
		stored = {
			"kremio_signed_out": 1,
			"kremio_signed_out_at": ENDED_AT,
			"kremio_sign_out_note": "Signed out",
		}
		values = self._save({"kremio_signed_out": 0, "end_time": NOW, "status": "Completed"}, stored)
		self.assertEqual({k: values[k] for k in FLAG_FIELDS}, stored)
		# The save's own changes stand.
		self.assertEqual((values["end_time"], values["status"]), (NOW, "Completed"))

	def test_an_unflagged_interval_saves_as_it_is(self):
		values = self._save({"kremio_signed_out": 0}, {"kremio_signed_out": 0})
		self.assertEqual(values, {"kremio_signed_out": 0})
		self.assertEqual(self._save({"kremio_signed_out": 0}, None, new=True), {"kremio_signed_out": 0})


class Digest(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_flagged_intervals_are_chosen_by_sign_out_time_once_the_columns_exist(self):
		DIGEST_MOD._signed_out_during("2026-12-13")
		(query,) = STATE["get_all"]
		self.assertEqual(
			query["filters"],
			{
				"kremio_signed_out": 1,
				"kremio_signed_out_at": ["between", ["2026-12-13 00:00:00", "2026-12-13 23:59:59.999999"]],
			},
		)
		for overrides in ({"columns": False}, {"columns_raise": True}):
			STATE.update(overrides)
			self.assertEqual(DIGEST_MOD._signed_out_during("2026-12-13"), [], overrides)
		self.assertEqual(len(STATE["get_all"]), 1)
		# The day's intervals no longer ask for the flag at all.
		DIGEST_MOD._intervals_for("2026-12-13")
		self.assertNotIn("kremio_signed_out", STATE["get_all"][-1]["fields"])

	def _digest(self, day):
		"""``send_supervisor_digests`` for ``day``, one supervisor over the one employee."""
		STATE["mail"].clear()
		saved = {
			name: getattr(DIGEST_MOD, name)
			for name in ("_active_employees", "_recipients", "_pending_requests")
		}
		DIGEST_MOD._active_employees = lambda: {
			EMPLOYEE: _Dict(name=EMPLOYEE, employee_name="Field Tech", user_id=USER, reports_to="HR-EMP-0009")
		}
		DIGEST_MOD._recipients = lambda employees: {"supervisor@example.com": {EMPLOYEE}}
		DIGEST_MOD._pending_requests = lambda: []
		DIGEST_MOD.frappe.db.get_value = lambda *args, **kwargs: _Dict(
			email="supervisor@example.com", enabled=1
		)
		try:
			sent = DIGEST_MOD.send_supervisor_digests(day)
		finally:
			del DIGEST_MOD.frappe.db.get_value
			for name, value in saved.items():
				setattr(DIGEST_MOD, name, value)
		self.assertEqual(STATE["errors"], [])
		return sent, [mail["message"] for mail in STATE["mail"]]

	def test_a_flag_set_after_the_days_digest_ran_reaches_the_next_one(self):
		# Clocked in at 22:00 on the 13th; signed out at 07:30 on the 14th, after the 06:45 digest
		# that covered the 13th had gone. The digest that covers the 14th is the one that lists it,
		# though nothing started that day.
		_interval(
			"JI-1",
			start="2026-12-13 22:00:00",
			kremio_signed_out=1,
			kremio_signed_out_at=datetime(2026, 12, 14, 7, 30),
		)
		sent, (message,) = self._digest("2026-12-14")
		self.assertEqual(sent, 1)
		self.assertIn("Signed out of Kremio while clocked in", message)
		self.assertIn("dt(2026-12-14 07:30:00)", message)
		self.assertIn("dt(2026-12-13 22:00:00)", message)

		# And only that one: the digest for the day it started doesn't list it again.
		sent, (message,) = self._digest("2026-12-13")
		self.assertNotIn("Signed out of Kremio", message)

	def test_a_sign_out_alone_is_worth_a_digest(self):
		_interval(
			"JI-1",
			start="2026-12-12 22:00:00",
			kremio_signed_out=1,
			kremio_signed_out_at=datetime(2026, 12, 13, 1, 0),
		)
		self.assertEqual(self._digest("2026-12-13")[0], 1)
		self.assertEqual(self._digest("2026-12-11")[0], 0)

	def _send(self, intervals, signed_out=()):
		row = _Dict(email="supervisor@example.com", enabled=1)
		DIGEST_MOD.frappe.db.get_value = lambda *args, **kwargs: row
		try:
			DIGEST_MOD._send_one("supervisor@example.com", "2026-12-13", intervals, [], {}, signed_out)
		finally:
			del DIGEST_MOD.frappe.db.get_value
		(mail,) = STATE["mail"]
		return mail["message"]

	def _row(self, name, **fields):
		return _Dict(
			name=name,
			employee=EMPLOYEE,
			project="PROJ-1",
			start_time=datetime(2026, 12, 13, 7, 0),
			end_time=None,
			status="Open",
			total_paused_seconds=0,
			auto_closed=0,
			**fields,
		)

	def test_a_flagged_interval_gets_its_own_section(self):
		flagged = self._row("JI-1", kremio_signed_out=1, kremio_signed_out_at=ENDED_AT)
		message = self._send([], [flagged])
		self.assertIn("Signed out of Kremio while clocked in", message)
		self.assertIn(f"dt({ENDED_AT})", message)
		self.assertIn("Still open", message)

	def test_no_flag_no_section(self):
		message = self._send([self._row("JI-1")])
		self.assertNotIn("Signed out of Kremio", message)


def _function_source(path, name):
	source = path.read_text(encoding="utf-8")
	(node,) = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == name]
	return ast.get_source_segment(source, node)


class MyDayAndForm(unittest.TestCase):
	def test_my_day_asks_for_the_flag_behind_the_column_guard(self):
		body = _function_source(TIME_KIOSK, "get_my_day")
		self.assertIn('if _has_kremio_sign_out_flag():\n        fields.append("kremio_signed_out")', body)
		self.assertIn('"kremio_signed_out": cint(r.get("kremio_signed_out"))', body)
		guard = _function_source(TIME_KIOSK, "_has_kremio_sign_out_flag")
		self.assertIn('frappe.db.has_column("Job Interval", "kremio_signed_out")', guard)
		self.assertIn("except Exception", guard)

	def test_my_day_and_the_form_show_it(self):
		myday = MYDAY_JS.read_text(encoding="utf-8")
		self.assertIn("if (iv.kremio_signed_out) out.push(", myday)
		self.assertIn("if (iv.kremio_signed_out) add('Kremio'", myday)
		form = FORM_JS.read_text(encoding="utf-8")
		self.assertIn("if (frm.doc.kremio_signed_out) {", form)
		self.assertIn("frappe.utils.escape_html(frm.doc.kremio_sign_out_note", form)


if __name__ == "__main__":
	unittest.main()
