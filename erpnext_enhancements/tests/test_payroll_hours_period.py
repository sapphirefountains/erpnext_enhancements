"""Payroll Hours Period and Payroll Export Settings, run over a stand-in ``frappe`` (v1.922.0).

Run: python -m pytest erpnext_enhancements/tests/test_payroll_hours_period.py -q

The byte layout of the payroll company's file is pinned by ``test_payroll_timesheet_csv.py``.
This suite pins what decides which figures reach it:

* **A refresh never undoes a correction.** Typed amounts are never touched; a line that keeps
  its typed hours keeps them; a hand-added line stays; a line for somebody no longer on the
  file goes only when nothing was typed on it.
* **Nobody silently missing.** Someone employed in the period with no line, a line with no
  payroll number, an entry still open, an edit still waiting: each blocks the file, and only
  the settings' "allow" lets a block through, which the period's comment then records.
* **The download is recorded.** It stamps who, when and how often, and a second download
  needs a reason.
* **The settings' defaults are the JSON's.** ``get_payroll_settings`` falls back to
  ``DEFAULTS`` for a Single nobody has saved, so the two must agree. It falls back whole
  only while the doctype or its table is missing; any other failure raises rather than
  quietly paying the period under the default rules.
* **Pay data stays put.** No role can share or email a period or the settings, and an
  Exported period can be deleted only by a System Manager.
* **A correction made outside the form is kept too.** Hours written through the API or an
  import tick Keep Typed Hours on save; a refresh, and a change to a typed amount, do not.

Own CI step: it installs its own ``frappe`` stub in ``sys.modules``. Every name, number and
code here is invented.
"""

import datetime as dt
import json
import pathlib
import re
import sys
import types

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = pathlib.Path(__file__).resolve().parents[1]
DOCTYPES = APP / "workforce" / "doctype"


# ---------------------------------------------------------------- frappe stub


class _Dict(dict):
	def __getattr__(self, key):
		if key.startswith("__"):
			raise AttributeError(key)
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


class Thrown(Exception):
	def __init__(self, message, exc=None, title=None):
		super().__init__(message)
		self.message = message
		self.exc = exc


class _Document:
	"""Enough of frappe's Document for the controller: fields as attributes (missing ones
	read None), child rows as ``_Dict``, and the writes recorded."""

	def __init__(self, **values):
		lines = values.pop("lines", [])
		self.__dict__.update(values)
		self.__dict__["lines"] = []
		self.__dict__["db_writes"] = []
		self.__dict__["comments"] = []
		self.__dict__["onload"] = {}
		self.__dict__["flags"] = _Dict()
		for line in lines:
			self.append("lines", line)

	def __getattr__(self, key):
		if key.startswith("__"):
			raise AttributeError(key)
		return None

	def get(self, key, default=None):
		return self.__dict__.get(key, default)

	def set(self, key, value):
		if key == "lines":
			self.__dict__["lines"] = []
			for line in value:
				self.append("lines", line)
		else:
			self.__dict__[key] = value

	def append(self, key, value):
		row = value if isinstance(value, _Dict) else _Dict(value)
		self.__dict__.setdefault(key, []).append(row)
		return row

	def db_set(self, values, value=None, update_modified=True):
		if not isinstance(values, dict):
			values = {values: value}
		self.__dict__.update(values)
		self.db_writes.append(dict(values))

	def add_comment(self, comment_type, text):
		self.comments.append((comment_type, text))

	def set_onload(self, key, value):
		self.onload[key] = value

	def check_permission(self, ptype):
		return True

	def is_new(self):
		return not self.__dict__.get("_saved")

	def get_doc_before_save(self):
		return self.__dict__.get("_before_save")


def _install_frappe_stub():
	if getattr(sys.modules.get("frappe"), "_ee_payroll_period_stub", False):
		return sys.modules["frappe"]

	frappe = types.ModuleType("frappe")
	frappe._ee_payroll_period_stub = True
	frappe._dict = _Dict

	def _throw(message, exc=None, title=None):
		raise Thrown(message, exc, title)

	frappe.throw = _throw
	frappe.log_error = lambda *a, **k: None
	frappe.roles = []
	frappe.get_roles = lambda *a, **k: list(frappe.roles)
	frappe.session = types.SimpleNamespace(user="payroll@example.test")
	frappe.response = {}
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
	frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe._ = lambda value, *a, **k: value

	def _get_cached_doc(*args, **kwargs):
		# What get_meta raises for a doctype migrate has not created yet.
		raise frappe.DoesNotExistError("DocType Payroll Export Settings not found")

	frappe.get_cached_doc = _get_cached_doc
	frappe.get_all = lambda *a, **k: []
	frappe.db = types.SimpleNamespace(
		has_column=lambda *a, **k: True,
		table_exists=lambda *a, **k: True,
		exists=lambda *a, **k: False,
		count=lambda *a, **k: 0,
		get_value=lambda *a, **k: None,
		sql=lambda *a, **k: [],
	)

	utils = types.ModuleType("frappe.utils")

	def _cint(value):
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return 0

	def _flt(value, precision=None):
		try:
			out = float(value or 0)
		except (TypeError, ValueError):
			return 0.0
		return round(out, precision) if precision is not None else out

	def _getdate(value=None):
		if value is None:
			return dt.date.today()
		if isinstance(value, dt.datetime):
			return value.date()
		if isinstance(value, dt.date):
			return value
		return dt.datetime.strptime(str(value)[:10], "%Y-%m-%d").date()

	def _get_datetime(value=None):
		if value is None:
			return dt.datetime.now()
		if isinstance(value, dt.datetime):
			return value
		if isinstance(value, dt.date):
			return dt.datetime(value.year, value.month, value.day)
		return dt.datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")

	def _get_last_day(value):
		day = _getdate(value)
		following = day.replace(day=28) + dt.timedelta(days=4)
		return following - dt.timedelta(days=following.day)

	for name, fn in (
		("cint", _cint), ("flt", _flt), ("getdate", _getdate), ("get_datetime", _get_datetime),
		("nowdate", lambda: dt.date.today().isoformat()),
		("add_days", lambda value, days: _getdate(value) + dt.timedelta(days=days)),
		("get_last_day", _get_last_day),
		("now_datetime", lambda: dt.datetime(2026, 12, 16, 9, 0, 0)),
		("formatdate", lambda value, *a, **k: str(_getdate(value))),
		("format_datetime", lambda value, *a, **k: str(value)),
		("escape_html", lambda value: str(value).replace("<", "&lt;").replace(">", "&gt;")),
		("get_link_to_form", lambda doctype, name, *a, **k: name),
	):
		setattr(utils, name, fn)
	frappe.utils = utils

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = _Document
	model.document = document
	frappe.model = model

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	return frappe


frappe = _install_frappe_stub()

from erpnext_enhancements.workforce import payroll_export, payroll_timesheet
from erpnext_enhancements.workforce.doctype.payroll_export_settings import payroll_export_settings
from erpnext_enhancements.workforce.doctype.payroll_hours_period import payroll_hours_period as php

PayrollHoursPeriod = php.PayrollHoursPeriod

# ---------------------------------------------------------------- invented data

SETTINGS = dict(
	payroll_export_settings.DEFAULTS,
	firm_name="Example Payroll Services",
	firm_code="EXMPL0001",
	employer_name="Example Fountains LLC",
	client_code="0042",
)


def employee(name, last, first, number, **extra):
	values = {"name": name, "employee_name": f"{first} {last}", "employee_number": number, "last_name": last,
	          "first_name": first, "middle_name": "", "status": "Active", "employment_type": "Full-time",
	          "date_of_joining": dt.date(2025, 1, 6), "relieving_date": None}
	values.update(extra)
	return _Dict(values)


def row(employee_id, label, number="10", regular=80.0, overtime=0.0, pto=0.0, holiday=0.0, stipend=0.0,
        classification="H", clocked=None):
	return {
		"employee": employee_id, "emp_num": number, "employee_label": label, "classification": classification,
		"regular_hours": regular, "overtime_hours": overtime, "pto_hours": pto, "holiday_hours": holiday,
		"healthcare_stipend": stipend, "clocked_hours": regular + overtime if clocked is None else clocked,
		"is_employee_row": True,
	}


EMPLOYEES = [
	employee("EMP-1", "Doe", "Jane", "10"),
	employee("EMP-2", "Able", "Sam", "11"),
]
ROWS = [row("EMP-1", "Doe  Jane", "10", 80.0, 2.5), row("EMP-2", "Able  Sam", "11", 72.0, pto=8.0)]


@pytest.fixture
def records(monkeypatch):
	"""The records, patched where ``payroll_export`` reads them."""
	state = types.SimpleNamespace(settings=dict(SETTINGS), employees=list(EMPLOYEES), rows=list(ROWS),
	                              held=[], flags=[], holidays=[])
	monkeypatch.setattr(payroll_export, "payroll_settings", lambda: state.settings)
	monkeypatch.setattr(payroll_export, "all_employees", lambda: state.employees)
	monkeypatch.setattr(payroll_export, "employees_named",
	                    lambda names: [e for e in state.employees if e.name in names])
	monkeypatch.setattr(payroll_export, "build_rows", lambda *a, **k: [dict(r) for r in state.rows])
	monkeypatch.setattr(payroll_export, "held_entries", lambda *a, **k: state.held)
	monkeypatch.setattr(payroll_export, "paid_holidays", lambda settings, start, end: [
		d for d in state.holidays if start <= d <= end])
	monkeypatch.setattr(php, "clock_flags", lambda *a, **k: state.flags)
	monkeypatch.setattr(frappe, "roles", ["HR Manager"])
	return state


def made_period(from_date="2026-12-01", **values):
	doc = PayrollHoursPeriod(doctype="Payroll Hours Period", name=f"PAY-{from_date}", from_date=from_date, **values)
	doc.before_insert()
	doc.validate()
	return doc


# ---------------------------------------------------------------- the schema


def _json(*parts):
	with open(DOCTYPES.joinpath(*parts), encoding="utf-8") as fh:
		return json.load(fh)


def test_the_settings_defaults_are_the_jsons():
	"""``get_payroll_settings`` falls back to ``DEFAULTS`` while the Single has never been
	saved, so a default that differs from the JSON's is a setting nobody chose."""
	doc = _json("payroll_export_settings", "payroll_export_settings.json")
	declared = {}
	for field in doc["fields"]:
		if field["fieldtype"] in ("Section Break", "Column Break"):
			continue
		default = field.get("default")
		if field["fieldtype"] in ("Check", "Int"):
			default = int(default or 0)
		elif field["fieldtype"] == "Float":
			default = float(default or 0)
		else:
			default = default or ""
		declared[field["fieldname"]] = default
	assert declared == payroll_export_settings.DEFAULTS


def test_the_settings_ship_with_no_firm_identifier():
	assert all(not payroll_export_settings.DEFAULTS[key]
	           for key in ("firm_name", "firm_code", "employer_name", "client_code"))


def test_every_value_column_is_either_computed_or_typed_and_is_a_field_of_the_line():
	assert set(php.COMPUTED_FIELDS) | set(php.TYPED_FIELDS) == set(payroll_timesheet.VALUE_KEYS)
	assert not set(php.COMPUTED_FIELDS) & set(php.TYPED_FIELDS)
	fields = {field["fieldname"] for field in _json("payroll_hours_line", "payroll_hours_line.json")["fields"]}
	missing = set(php.LINE_FIELDS) - fields
	assert not missing, f"the line has no field for {sorted(missing)}"


def test_the_form_script_marks_the_same_columns_as_typed():
	"""The script ticks Keep Typed Hours when one of these is changed; a column it misses
	is a correction the next refresh silently undoes."""
	source = (DOCTYPES / "payroll_hours_period" / "payroll_hours_period.js").read_text(encoding="utf-8")
	listed = re.search(r"EE_PAYROLL_COMPUTED = \[([^\]]*)\]", source).group(1)
	assert re.findall(r'"([a-z_]+)"', listed) == list(php.COMPUTED_FIELDS)


def test_only_the_payroll_roles_can_read_a_period():
	for name in ("payroll_hours_period", "payroll_export_settings"):
		roles = {perm["role"] for perm in _json(name, f"{name}.json")["permissions"]}
		assert roles == {"System Manager", "HR Manager", "Accounts Manager"}, name


def test_every_period_field_the_controller_writes_exists():
	fields = {field["fieldname"] for field in _json("payroll_hours_period", "payroll_hours_period.json")["fields"]}
	for name in ("from_date", "to_date", "pay_date", "status", "lines", "review_html", "employee_count",
	             "total_regular_hours", "total_overtime_hours", "exported_on", "exported_by", "export_count",
	             "exported_hash"):
		assert name in fields, name


def test_no_role_can_share_or_email_pay_data():
	"""Share hands the record to any user; email sends it out of ERPNext. Pay data does
	neither: the file goes to the payroll company by a person uploading it."""
	for name in ("payroll_hours_period", "payroll_export_settings"):
		for perm in _json(name, f"{name}.json")["permissions"]:
			assert not perm.get("share"), f"{name}: {perm['role']} can share"
			assert not perm.get("email"), f"{name}: {perm['role']} can email"


# ---------------------------------------------------------------- the settings


class _TableMissing(Exception):
	pass


def test_the_settings_fall_back_to_the_defaults_before_the_doctype_exists():
	assert payroll_export_settings.get_payroll_settings() == payroll_export_settings.DEFAULTS


def test_the_settings_fall_back_to_the_defaults_when_the_table_is_missing(monkeypatch):
	def _missing(*a, **k):
		raise _TableMissing(1146, "Table 'tabSingles' doesn't exist")

	monkeypatch.setattr(frappe, "get_cached_doc", _missing)
	monkeypatch.setattr(frappe.db, "is_table_missing", lambda error: isinstance(error, _TableMissing),
	                    raising=False)
	assert payroll_export_settings.get_payroll_settings() == payroll_export_settings.DEFAULTS


@pytest.mark.parametrize("has_check", [True, False])
def test_any_other_settings_failure_raises_rather_than_using_the_defaults(monkeypatch, has_check):
	"""A lock wait or a dropped connection must not pay the period under default rounding
	and default paid time off."""
	def _timeout(*a, **k):
		raise RuntimeError("Lock wait timeout exceeded")

	monkeypatch.setattr(frappe, "get_cached_doc", _timeout)
	if has_check:
		monkeypatch.setattr(frappe.db, "is_table_missing", lambda error: False, raising=False)
	else:
		monkeypatch.delattr(frappe.db, "is_table_missing", raising=False)
	with pytest.raises(RuntimeError):
		payroll_export_settings.get_payroll_settings()


def test_stored_settings_win_and_a_blank_falls_back(monkeypatch):
	stored = _Dict(hours_rounding="Nearest quarter hour", pto_sick=0, salaried_period_hours=None, firm_code="")
	monkeypatch.setattr(frappe, "get_cached_doc", lambda *a, **k: stored)
	settings = payroll_export_settings.get_payroll_settings()
	assert settings["hours_rounding"] == "Nearest quarter hour"
	assert settings["pto_sick"] == 0, "an unticked box is a choice, not a blank"
	assert settings["salaried_period_hours"] == payroll_export_settings.DEFAULTS["salaried_period_hours"]
	assert settings["firm_code"] == ""


# ---------------------------------------------------------------- merge_lines


def test_a_new_period_gets_a_line_per_person_in_the_firms_order():
	lines, summary = php.merge_lines([], ROWS)
	assert [line["employee_label"] for line in lines] == ["Able  Sam", "Doe  Jane"]
	assert summary == {"added": 2, "updated": 0, "kept": 0, "removed": 0}
	able = lines[0]
	assert able["pto_hours"] == 8.0 and able["keep_typed_values"] == 0
	assert all(able[key] == 0.0 for key in php.TYPED_FIELDS)
	assert "approved time off" in able["source_note"]


def test_a_refresh_rewrites_computed_figures_and_never_the_typed_amounts():
	existing = [dict(php.new_line(ROWS[0]), name="row-1", regular_hours=1.0, bonus=250.0, per_diem=40.0)]
	updated = [row("EMP-1", "Doe  Jane A.", "10", 76.0, 1.0)]
	lines, summary = php.merge_lines(existing, updated)
	(line,) = lines
	assert line["name"] == "row-1", "the row is updated, not replaced"
	assert (line["regular_hours"], line["overtime_hours"]) == (76.0, 1.0)
	assert (line["bonus"], line["per_diem"]) == (250.0, 40.0)
	assert line["employee_label"] == "Doe  Jane A."
	assert summary["updated"] == 1


def test_a_line_that_keeps_its_typed_hours_keeps_them():
	existing = [dict(php.new_line(ROWS[0]), regular_hours=60.0, holiday_hours=8.0, keep_typed_values=1)]
	lines, summary = php.merge_lines(existing, [row("EMP-1", "Doe  Jane", "10", 80.0, 2.5, clocked=82.5)])
	(line,) = lines
	assert (line["regular_hours"], line["holiday_hours"]) == (60.0, 8.0)
	assert line["clocked_hours"] == 82.5, "what the clock says is still shown beside the typed figure"
	assert summary["kept"] == 1


def test_hand_added_and_typed_lines_stay_and_an_untyped_stale_line_goes():
	existing = [
		{"employee": "", "emp_num": "77", "employee_label": "Roe  Kim", "classification": "H", "regular_hours": 10.0},
		{"employee": "EMP-GONE", "emp_num": "12", "employee_label": "Gone  Pat", "classification": "H",
		 "regular_hours": 40.0},
		{"employee": "EMP-PAID", "emp_num": "13", "employee_label": "Paid  Lee", "classification": "H",
		 "commission": 100.0},
	]
	lines, summary = php.merge_lines(existing, [])
	assert [line["employee_label"] for line in lines] == ["Paid  Lee", "Roe  Kim"]
	assert summary == {"added": 0, "updated": 0, "kept": 2, "removed": 1}


def test_an_empty_duplicate_goes_and_a_typed_one_stays_to_be_flagged():
	first = php.new_line(ROWS[0])
	lines, _ = php.merge_lines([first, dict(first)], ROWS[:1])
	assert len(lines) == 1
	lines, _ = php.merge_lines([first, dict(first, bonus=5.0)], ROWS[:1])
	assert php.duplicate_employees(lines) == ["EMP-1"]


def test_a_number_typed_on_the_line_survives_an_employee_with_none():
	existing = [dict(php.new_line(row("EMP-1", "Doe  Jane", "")), emp_num="99")]
	lines, _ = php.merge_lines(existing, [row("EMP-1", "Doe  Jane", "")])
	assert lines[0]["emp_num"] == "99"


# ---------------------------------------------------------------- the period


def test_a_period_starts_on_the_1st_or_16th_and_ends_itself(records):
	doc = made_period("2026-12-16")
	assert doc.to_date == dt.date(2026, 12, 31)
	with pytest.raises(Thrown):
		made_period("2026-12-05")


def test_the_pay_date_steps_back_off_a_weekend_and_a_paid_holiday(records):
	# 2026-12-31 + 3 = Sunday 2027-01-03, back to Friday 2027-01-01, a holiday, back to Thursday.
	records.holidays = [dt.date(2027, 1, 1)]
	assert made_period("2026-12-16").pay_date == dt.date(2026, 12, 31)
	records.holidays = []
	assert made_period("2026-12-16").pay_date == dt.date(2027, 1, 1)
	assert made_period("2026-12-16", pay_date=dt.date(2027, 1, 4)).pay_date == dt.date(2027, 1, 4), "a typed date stays"


def test_a_second_period_for_the_same_dates_is_refused(records, monkeypatch):
	monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: "PAY-2026-12-01")
	with pytest.raises(Thrown) as error:
		made_period("2026-12-01")
	assert error.value.exc is frappe.DuplicateEntryError


def test_a_new_period_fills_its_lines_and_totals(records):
	doc = made_period()
	assert [line.employee_label for line in doc.lines] == ["Able  Sam", "Doe  Jane"]
	assert [line.idx for line in doc.lines] == [1, 2]
	assert (doc.employee_count, doc.total_regular_hours, doc.total_overtime_hours) == (2, 152.0, 2.5)


def test_a_hand_added_line_takes_its_identity_from_the_employee(records):
	records.employees.append(employee("EMP-3", "Baker", "Kim", "12", custom_payroll_classification="Salaried",
	                                  middle_name="Lou"))
	doc = made_period()
	doc.append("lines", {"employee": "EMP-3"})
	doc.validate()
	baker = next(line for line in doc.lines if line.employee == "EMP-3")
	assert (baker.emp_num, baker.employee_label, baker.classification) == ("12", "Baker  Kim L.", "S")


def test_nothing_to_fix_when_the_records_are_complete(records):
	review = made_period().review()
	assert review["blockers"] == [] and review["can_export"]


def test_what_blocks_the_file(records):
	records.settings["firm_code"] = ""
	records.employees[0] = employee("EMP-1", "Doe", "Jane", "")
	records.rows[0] = row("EMP-1", "Doe  Jane", "", 80.0)
	records.flags = [{"employee": "EMP-1", "employee_name": "Jane Doe", "status": "Open",
	                  "start_time": dt.datetime(2026, 12, 15, 7, 0)}]
	records.held = [{"status": "Waiting", "hours": 3.0}, {"status": "Sent Back", "hours": 1.5}]
	doc = made_period()
	records.employees.append(employee("EMP-4", "New", "Ari", "14"))
	review = doc.review()
	text = " | ".join(review["blockers"])
	assert "Firm code is blank" in text
	assert "Doe  Jane has no payroll employee number" in text
	assert "still open" in text
	assert "1 edited time clock entries (3 h) are waiting" in text
	assert "New  Ari was employed in this period and has no line" in text
	assert not review["can_export"]
	assert any("sent back" in note for note in review["notes"])


def test_someone_left_off_on_purpose_is_a_note_not_a_block(records):
	records.employees.append(employee("EMP-5", "Away", "Bo", "15", custom_payroll_exclude=1))
	review = made_period().review()
	assert review["blockers"] == []
	assert any("Away  Bo" in note for note in review["notes"])


def test_a_salaried_join_mid_period_and_a_missing_employment_type_are_notes(records):
	records.employees[0] = employee("EMP-1", "Doe", "Jane", "10", date_of_joining=dt.date(2026, 12, 21))
	records.rows[0] = row("EMP-1", "Doe  Jane", "10", 86.67, classification="S")
	records.employees[1] = employee("EMP-2", "Able", "Sam", "11", employment_type="")
	records.holidays = [dt.date(2026, 12, 25)]
	review = made_period("2026-12-16").review()
	notes = " | ".join(review["notes"])
	assert "Doe  Jane is salaried and joined" in notes
	assert "Able  Sam has no Employment Type" in notes


# ---------------------------------------------------------------- the download


def test_the_download_writes_the_file_and_records_it(records):
	doc = made_period()
	result = doc.export()
	assert result["filename"] == "EmployerTimeSheet 12-1-2026 to 12-15-2026.csv"
	assert result["content"].encode("utf-8") == doc.file_bytes(records.settings)
	assert result["content"].startswith("Firm:,,Example Payroll Services,,,Firm Code:,,\"EXMPL0001\"\r\n")
	assert "11,Able  Sam,H,72.00,,8.00," in result["content"]
	assert doc.status == "Exported" and doc.export_count == 1
	assert doc.exported_by == "payroll@example.test"
	assert doc.db_writes[-1]["exported_hash"] == doc.exported_hash
	assert "Downloaded the payroll file (2 employees, Reg 152 h, OT 2.5 h)." in doc.comments[-1][1]


def test_a_second_download_needs_a_reason_and_records_it(records):
	doc = made_period()
	doc.export()
	with pytest.raises(Thrown):
		doc.export()
	doc.export(reason="the firm asked for a corrected file")
	assert doc.export_count == 2
	assert "Reason: the firm asked for a corrected file" in doc.comments[-1][1]


def test_a_block_stops_the_download_unless_the_settings_allow_it(records):
	records.held = [{"status": "Waiting", "hours": 3.0}]
	doc = made_period()
	with pytest.raises(Thrown):
		doc.export()
	assert doc.export_count is None and not doc.db_writes
	records.settings["allow_export_with_problems"] = 1
	doc.export()
	assert "Downloaded with 1 unresolved problems" in doc.comments[-1][1]


def test_the_settings_never_let_through_a_file_that_cannot_be_written(records):
	records.settings["allow_export_with_problems"] = 1
	records.settings["firm_name"] = ""
	with pytest.raises(Thrown):
		made_period().export()


def test_the_review_says_when_the_file_would_now_differ(records):
	doc = made_period()
	doc.export()
	assert not any("would now differ" in note for note in doc.review()["notes"])
	doc.lines[0].bonus = 100.0
	assert any("would now differ" in note for note in doc.review()["notes"])


def test_the_download_endpoint_is_role_gated(records, monkeypatch):
	monkeypatch.setattr(frappe, "roles", ["Projects Manager"])
	with pytest.raises(Thrown) as error:
		php.export_csv("PAY-2026-12-01")
	assert error.value.exc is frappe.PermissionError


# ---------------------------------------------------------------- deleting


@pytest.mark.parametrize("roles, status, refused", [
	(["HR Manager"], "Exported", True),
	(["Accounts Manager", "HR Manager"], "Exported", True),
	(["System Manager"], "Exported", False),
	(["HR Manager"], "Draft", False),
])
def test_only_a_system_manager_deletes_an_exported_period(records, monkeypatch, roles, status, refused):
	doc = made_period()
	doc.status = status
	monkeypatch.setattr(frappe, "roles", roles)
	if refused:
		with pytest.raises(Thrown) as error:
			doc.on_trash()
		assert error.value.exc is frappe.PermissionError
	else:
		doc.on_trash()


# ---------------------------------------------------------------- Keep Typed Hours on save


def saved(doc):
	"""``doc`` as frappe holds it after a save: named rows, and a copy to compare with."""
	for number, line in enumerate(doc.lines, 1):
		if not line.get("name"):
			line.name = f"row-{number}"
	doc._saved = True
	doc._before_save = _Document(lines=[dict(line) for line in doc.lines])
	return doc


def kept(doc):
	return {line.employee: bool(line.keep_typed_values) for line in doc.lines}


def test_a_period_filled_from_the_records_keeps_no_line(records):
	assert kept(made_period()) == {"EMP-1": False, "EMP-2": False}


def test_hours_written_through_the_api_are_kept(records):
	doc = saved(made_period())
	next(line for line in doc.lines if line.employee == "EMP-1").regular_hours = 76.0
	doc.validate()
	assert kept(doc) == {"EMP-1": True, "EMP-2": False}


def test_an_imported_period_keeps_the_hours_it_was_given(records):
	doc = PayrollHoursPeriod(doctype="Payroll Hours Period", name="PAY-2026-12-01", from_date="2026-12-01",
	                         lines=[row("EMP-1", "Doe  Jane", "10", 70.0), row("EMP-2", "Able  Sam", "11", 0.0)])
	doc.before_insert()
	doc.validate()
	assert kept(doc) == {"EMP-1": True, "EMP-2": False}


def test_a_refresh_and_a_typed_amount_keep_nothing(records):
	doc = saved(made_period())
	records.rows = [row("EMP-1", "Doe  Jane", "10", 78.0, 2.5), row("EMP-2", "Able  Sam", "11", 72.0, pto=8.0)]
	doc.fill_from_records()
	doc.validate()
	assert kept(doc) == {"EMP-1": False, "EMP-2": False}
	assert next(line for line in doc.lines if line.employee == "EMP-1").regular_hours == 78.0

	doc = saved(doc)
	next(line for line in doc.lines if line.employee == "EMP-2").bonus = 250.0
	doc.validate()
	assert kept(doc) == {"EMP-1": False, "EMP-2": False}


def test_a_refresh_excuses_only_its_own_save(records):
	doc = saved(made_period())
	doc.fill_from_records()
	doc.validate()
	doc = saved(doc)
	next(line for line in doc.lines if line.employee == "EMP-2").pto_hours = 16.0
	doc.validate()
	assert kept(doc) == {"EMP-1": False, "EMP-2": True}
