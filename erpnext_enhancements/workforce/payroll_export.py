# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""WP-8: per-employee, per-period payroll figures, read from the records that hold them.

This module reads; it writes nothing. Two things consume it:

* the **Payroll Hours Period** doctype (``doctype/payroll_hours_period``), one per
  semi-monthly period, which prefills its lines from ``build_rows``, lets the person
  running payroll check and complete them, and writes the payroll company's employer
  timesheet CSV (``payroll_timesheet.py``);
* the **Payroll Hours Export** report, a read-only view of the same figures, and the
  internal workbook it downloads (Internal Costing and Waiting for Approval sheets).

Until v1.922.0 this module also wrote the firm's file itself, as an XLSX in the firm's
older workbook layout, with the firm's name and codes hard-coded here. The firm now
takes a CSV with different columns (no Qualified OT, a Per Diem column), and its
identifiers live in **Payroll Export Settings**, because this repository is public.

## What it reads, and from where

* **Hours worked:** Completed Job Intervals, per employee, net of paused time, each
  credited whole to the day it starts, rounded as ``Payroll Export Settings.hours_rounding``
  says. Split into Regular and Overtime by ``workforce/overtime.py``: over the weekly
  threshold in a fixed workweek (Time Kiosk Settings), no daily rule (Utah). The weeks
  that straddle the 15th and 16th are read whole, so hours before the period still push
  the threshold, and overtime lands in the period the hours were worked.
* **PTO:** approved Time Off Requests of the paid types, each weekday in the period that
  is not a paid holiday, at ``pto_hours_per_day`` (``payroll_timesheet.pto_hours``).
* **Holiday:** the paid holiday list, for those ``holiday_hours_for`` names, weekdays only,
  inside each person's employment (``payroll_timesheet.holiday_hours``).
* **Payroll number, S/H, healthcare stipend, middle initial:** the Employee record
  (``employee_number``, ``custom_payroll_classification``, ``custom_healthcare_stipend``,
  ``custom_payroll_middle_initial``).

**Overtime here is hours, not pay.** Nothing in this app multiplies an hour by a premium:
that arithmetic is the firm's, and getting it wrong is a pay error. ``hrms`` is not
installed; there is no Salary Structure.

Bonus, Commission, Additional Hourly hours, Services and Per Diem have no home in ERPNext
and are typed on the period. Reimbursements are paid through QuickBooks, so that column
stays empty.

## Who is on the file

Everyone employed at any point in the period (joined on or before its last day, not
relieved before its first), plus anyone with hours in it, less those marked **Leave Off
the Payroll File**. An employee with no payroll number or no S/H still appears, flagged:
somebody silently missing from a payroll file is the worst failure this module has.

## Salaried employees

Report a flat ``salaried_period_hours`` (86.67 = 2080 / 24) and no overtime: salaried means
exempt here. By default PTO and holidays leave that figure alone; ``salaried_time_off`` can
instead take them out of it so the row still adds up to the full period. Their Job
Intervals still feed job costing; they are not what payroll pays from.

## Edits waiting for approval

An interval an employee changed or entered by hand waits for a reviewer's approval
(``workforce/time_edits.py``). Until it is approved, or while it is sent back, it is in
no figure here, the overtime split included, and ``held_entries`` lists it.
"""

from datetime import timedelta
from io import BytesIO

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, get_last_day, getdate, nowdate

from erpnext_enhancements.workforce import costing, overtime, payroll_timesheet, time_edits
from erpnext_enhancements.workforce.doctype.payroll_export_settings.payroll_export_settings import (
	TAKE_OUT_OF_REG,
	get_payroll_settings,
	paid_pto_types,
)
from erpnext_enhancements.workforce.doctype.time_kiosk_settings.time_kiosk_settings import (
	get_settings,
)

#: The default flat hours of a salaried employee each period: 2080 / 24. The figure in
#: force is ``Payroll Export Settings.salaried_period_hours``.
SALARIED_PERIOD_HOURS = 86.67

#: The internal workbook's sheets. Neither is ever sent to the payroll company.
COSTING_SHEET_NAME = "Internal Costing"
COSTING_NOTICE = "INTERNAL COSTING - not part of the payroll submission. Do not send to the payroll provider."
COSTING_HEADER = (
	"Emp Num", "Employee", "Position", "Tier", "Pay Type", "Hourly Rate", "Regular Hours",
	"OT Hours", "Straight-time Gross", "Burden %", "Burdened Labor Cost",
)

#: Completed intervals whose hand edit is waiting for approval or was sent back
#: (``workforce/time_edits.py``). They are in no total.
WAITING_SHEET_NAME = "Waiting for Approval"
WAITING_NOTICE = (
	"WAITING FOR APPROVAL - not part of the payroll submission. These entries are left out of "
	"every total until a manager approves them."
)
WAITING_HEADER = (
	"Emp Num", "Employee", "Day", "Hours", "Status", "What changed", "Reason", "Edited by", "Entry",
)


# ------------------------------------------------------------------ periods


def current_period(today=None):
	"""The semi-monthly period containing ``today`` as ``(from_date, to_date)``.

	1st-15th and 16th-end-of-month. ``get_last_day`` rather than a 30/31 lookup so
	February and leap years are not a special case.
	"""
	today = getdate(today or nowdate())
	if today.day <= 15:
		return today.replace(day=1), today.replace(day=15)
	return today.replace(day=16), getdate(get_last_day(today))


def previous_period(today=None):
	"""The period before the current one — the one actually being submitted."""
	start, _end = current_period(today)
	last_day_of_previous = add_days(start, -1)
	return current_period(last_day_of_previous)


def period_label(from_date, to_date):
	"""``7/16/2026 to 7/31/2026`` — the payroll company's own date format."""
	return f"{payroll_timesheet.us_date(getdate(from_date))} to {payroll_timesheet.us_date(getdate(to_date))}"


def internal_workbook_name(from_date, to_date):
	"""``Payroll internal 7-16-2026 to 7-31-2026``: the internal workbook's file name."""
	def fmt(value):
		value = getdate(value)
		return f"{value.month}-{value.day}-{value.year}"

	return f"Payroll internal {fmt(from_date)} to {fmt(to_date)}"


# -------------------------------------------------------------------- hours


#: The approval columns ``completed_intervals`` reads (``workforce/time_edits.py``).
EDIT_COLUMNS = ("edit_approval", "edit_previous_start", "edit_previous_end", "edited_by",
                "time_edit_reason", "manual_start_reason")


def _job_interval_has(column):
	"""``has_column`` RAISES on an unknown table, hence the guard."""
	try:
		return frappe.db.has_column("Job Interval", column)
	except Exception:
		return False


def completed_intervals(from_dt, to_dt, employee=None):
	"""Completed Job Intervals starting in ``[from_dt, to_dt)``, one row each, with
	the approval columns ``time_edits`` judges them by. A column the site does not
	have yet reads as NULL, which is blank: counted, as before."""
	edit_columns = ", ".join(
		f"ji.{column}" if _job_interval_has(column) else f"NULL AS {column}" for column in EDIT_COLUMNS
	)
	conditions = ["ji.status = 'Completed'", "ji.end_time IS NOT NULL",
	              "ji.start_time >= %(from_dt)s", "ji.start_time < %(to_dt)s"]
	values = {"from_dt": from_dt, "to_dt": to_dt}
	if employee:
		conditions.append("ji.employee = %(employee)s")
		values["employee"] = employee

	return frappe.db.sql(
		f"""
		SELECT ji.name, ji.employee, ji.project, ji.start_time, ji.end_time, ji.total_paused_seconds,
			e.employee_name, e.employee_number, {edit_columns}
		FROM `tabJob Interval` ji
		LEFT JOIN `tabEmployee` e ON e.name = ji.employee
		WHERE {" AND ".join(conditions)}
		ORDER BY ji.employee, ji.start_time
		""",
		values,
		as_dict=True,
	)


def _period_bounds(from_date, to_date):
	"""``[from 00:00, day after to 00:00)``: every interval that starts on a day of the period."""
	return f"{getdate(from_date)} 00:00:00", f"{add_days(getdate(to_date), 1)} 00:00:00"


def net_hours(row):
	"""Worked hours of one interval row: the span less ``total_paused_seconds``, never
	below zero, whole seconds (as ``TIMESTAMPDIFF(SECOND, ...)`` counted them)."""
	span = int((get_datetime(row.end_time) - get_datetime(row.start_time)).total_seconds())
	return max(span - flt(row.total_paused_seconds), 0) / 3600.0


def payroll_settings():
	"""``Payroll Export Settings`` as a dict, defaults filling the gaps."""
	return get_payroll_settings()


def _rounding():
	return payroll_settings().get("hours_rounding") or "Exact"


def worked_hours(from_date, to_date, employee=None, rounding=None):
	"""Net worked hours per (employee, project) from Completed Job Intervals.

	Net of ``total_paused_seconds`` — a lunch break is not worked time, and the
	kiosk records it explicitly rather than leaving it inside the interval. Each
	interval is rounded as the settings say before it is added up.

	Bounded by ``start_time`` within the period. An interval that spans midnight
	into the next period is credited whole to the period it started in, which is
	how the manual sheet has always treated an overnight callout.

	An interval whose hand edit is waiting for approval, or was sent back, is left
	out (``time_edits.is_held``); ``held_entries`` lists it instead.
	"""
	rounding = rounding or _rounding()
	buckets = {}
	for row in completed_intervals(*_period_bounds(from_date, to_date), employee=employee):
		if time_edits.is_held(row):
			continue
		key = (row.employee, row.project)
		if key not in buckets:
			buckets[key] = frappe._dict({"employee": row.employee, "project": row.project, "hours": 0.0})
		buckets[key].hours += payroll_timesheet.round_hours(net_hours(row), rounding)
	return list(buckets.values())


def held_entries(from_date, to_date):
	"""The period's Completed intervals left out of every total because a hand edit
	is waiting for approval or was sent back: one dict each, for the person running
	payroll to see what is still waiting."""
	out = []
	for row in completed_intervals(*_period_bounds(from_date, to_date)):
		if not time_edits.is_held(row):
			continue
		out.append({
			"interval": row.name,
			"employee": row.employee,
			"emp_num": row.employee_number or "",
			"employee_name": row.employee_name or row.employee,
			"day": str(getdate(row.start_time)),
			"hours": round(net_hours(row), 2),
			"status": time_edits.state(row),
			"change": time_edits.describe_change(row),
			"reason": row.time_edit_reason or row.manual_start_reason or "",
			"edited_by": row.edited_by or "",
		})
	return out


def overtime_settings():
	"""``(week_start, weekly_hours)`` from Time Kiosk Settings."""
	settings = get_settings()
	week_start = settings.get("overtime_week_start") or "Sunday"
	if week_start not in overtime.WEEK_STARTS:
		week_start = "Sunday"
	return week_start, flt(settings.get("overtime_weekly_hours")) or 40.0


def overtime_split(from_date, to_date, rounding=None):
	"""``{employee: {"regular_hours", "overtime_hours"}}`` for the period.

	Reads the WHOLE overlapping workweeks — the period is semi-monthly, the
	workweek is not — and hands each employee's intervals to ``overtime.split_hours``,
	which counts only the ones that start inside the period. Same "credited to the
	day it starts" rule and the same rounding as ``worked_hours``, and the same exclusion
	of held edits: an interval nobody has approved pushes nobody past the threshold either.
	"""
	rounding = rounding or _rounding()
	week_start, weekly_hours = overtime_settings()
	first = overtime.workweek_start(getdate(from_date), week_start)
	last = overtime.workweek_start(getdate(to_date), week_start) + timedelta(days=6)

	rows = completed_intervals(*_period_bounds(first, last))
	by_employee = {}
	for row in rows:
		if time_edits.is_held(row):
			continue
		by_employee.setdefault(row.employee, []).append({
			"start": get_datetime(row.start_time),
			"end": get_datetime(row.end_time),
			"paused_seconds": flt(row.total_paused_seconds),
			"hours": payroll_timesheet.round_hours(net_hours(row), rounding),
		})
	return {
		employee: overtime.split_hours(intervals, from_date, to_date, week_start, weekly_hours)
		for employee, intervals in by_employee.items()
	}


# ---------------------------------------------------------- time off, holidays


def time_off_requests(from_date, to_date):
	"""Approved Time Off Requests that overlap the period, as dicts."""
	if not frappe.db.table_exists("Time Off Request"):
		return []
	return frappe.get_all(
		"Time Off Request",
		filters={"status": "Approved", "from_date": ["<=", getdate(to_date)], "to_date": [">=", getdate(from_date)]},
		fields=["name", "employee", "time_off_type", "from_date", "to_date", "half_day"],
		limit=1000,
	)


def paid_holidays(settings, from_date, to_date):
	"""The dates on the paid holiday list between ``from_date`` and ``to_date``."""
	holiday_list = settings.get("paid_holiday_list")
	if not holiday_list:
		return []
	rows = frappe.get_all(
		"Holiday",
		filters={
			"parent": holiday_list,
			"parenttype": "Holiday List",
			"holiday_date": ["between", [getdate(from_date), getdate(to_date)]],
		},
		fields=["holiday_date"],
		limit=400,
	)
	return sorted(getdate(row.get("holiday_date")) for row in rows if row.get("holiday_date"))


# ------------------------------------------------------------- who is on it


#: Employee columns ``build_rows`` reads that this app adds, guarded for a bench that has
#: not migrated yet.
OPTIONAL_EMPLOYEE_FIELDS = (
	"custom_payroll_classification", "custom_healthcare_stipend", "custom_position", "custom_position_tier",
	"custom_payroll_middle_initial", "custom_payroll_exclude",
)


def _optional_employee_fields():
	"""Custom fields that may not exist yet on a bench that has not migrated."""
	optional = []
	for fieldname in OPTIONAL_EMPLOYEE_FIELDS:
		try:
			if frappe.db.has_column("Employee", fieldname):
				optional.append(fieldname)
		except Exception:
			pass
	return optional


EMPLOYEE_FIELDS = ("name", "employee_name", "employee_number", "status", "employment_type",
                   "date_of_joining", "relieving_date", "last_name", "first_name", "middle_name")


def all_employees():
	return frappe.get_all("Employee", fields=list(EMPLOYEE_FIELDS) + _optional_employee_fields(), limit=1000)


def employees_named(names):
	"""The same columns as ``all_employees`` for the Employees ``names``."""
	if not names:
		return []
	return frappe.get_all(
		"Employee", filters={"name": ["in", list(names)]},
		fields=list(EMPLOYEE_FIELDS) + _optional_employee_fields(), limit=len(names),
	)


def employed_in(employee, from_date, to_date):
	"""Whether ``employee`` worked for the company on any day of the period."""
	start, end = getdate(from_date), getdate(to_date)
	joined = employee.get("date_of_joining")
	relieved = employee.get("relieving_date")
	if joined and getdate(joined) > end:
		return False
	if relieved:
		return getdate(relieved) >= start
	# No relieving date: only an Active employee is taken to be still employed.
	return (employee.get("status") or "Active") == "Active"


def on_the_file(employees, from_date, to_date, with_hours=()):
	"""``(on, left_off)``: who belongs in the period's file, and who was employed in it but
	is marked Leave Off the Payroll File."""
	with_hours = set(with_hours or ())
	on, left_off = [], []
	for employee in employees:
		if not (employee.name in with_hours or employed_in(employee, from_date, to_date)):
			continue
		if cint(employee.get("custom_payroll_exclude")):
			left_off.append(employee)
		else:
			on.append(employee)
	return on, left_off


def _provider_name(employee):
	"""``Doe  Jane A.`` — last name, TWO spaces, first name, middle initial. The firm's
	own format; the initial is the payroll-only field, else Middle Name's first letter."""
	initial = employee.get("custom_payroll_middle_initial") or (employee.get("middle_name") or "")[:1]
	return payroll_timesheet.provider_name(
		employee.get("last_name"), employee.get("first_name"), initial,
		fallback=employee.get("employee_name") or employee.get("name") or "",
	)


def _holiday_eligible(employee, salaried, settings):
	if salaried:
		return settings.get("salaried_time_off") == TAKE_OUT_OF_REG
	if settings.get("holiday_hours_for") == "All hourly":
		return True
	return (employee.get("employment_type") or "") == "Full-time"


def build_rows(from_date, to_date, include_projects=False):
	"""One dict per employee on the file (plus per-project rows when asked), in the
	payroll company's name order.

	Everyone employed in the period appears, worked hours or not — a zero row is
	information ("this person did not clock in"), while a missing row is a payroll
	error waiting to happen.
	"""
	settings = payroll_settings()
	if frappe.db.table_exists("Job Interval"):
		buckets = worked_hours(from_date, to_date, rounding=settings.get("hours_rounding"))
		split = overtime_split(from_date, to_date, rounding=settings.get("hours_rounding"))
	else:
		buckets = []
		split = {}

	by_employee = {}
	for row in buckets:
		by_employee.setdefault(row.employee, []).append(row)

	holidays = paid_holidays(settings, from_date, to_date)
	pto = payroll_timesheet.pto_hours(
		time_off_requests(from_date, to_date), getdate(from_date), getdate(to_date),
		paid_pto_types(settings), flt(settings.get("pto_hours_per_day")), holidays=holidays,
	)
	salaried_hours = flt(settings.get("salaried_period_hours")) or SALARIED_PERIOD_HOURS
	employees, _left_off = on_the_file(all_employees(), from_date, to_date, with_hours=by_employee)

	rows = []
	for employee in sorted(employees, key=lambda e: payroll_timesheet.provider_sort_key(_provider_name(e))):
		salaried = (employee.get("custom_payroll_classification") or "Hourly") == "Salaried"
		projects = by_employee.get(employee.name, [])
		clocked = sum(flt(p.hours) for p in projects)
		hours = split.get(employee.name) or {"regular_hours": round(clocked, 2), "overtime_hours": 0.0}
		holiday = 0.0
		if holidays and _holiday_eligible(employee, salaried, settings):
			holiday = payroll_timesheet.holiday_hours(
				holidays, getdate(from_date), getdate(to_date), flt(settings.get("holiday_hours_per_day")),
				joined=employee.get("date_of_joining"), relieved=employee.get("relieving_date"),
			)
		time_off = flt(pto.get(employee.name))

		if salaried:
			# Salaried people are paid the flat figure regardless of what the clock says.
			# Their clocked hours are still reported below, per project, for job costing.
			if settings.get("salaried_time_off") == TAKE_OUT_OF_REG:
				regular = max(round(salaried_hours - time_off - holiday, 2), 0.0)
			else:
				regular, time_off, holiday = salaried_hours, 0.0, 0.0
			overtime_hours = 0.0
		else:
			regular, overtime_hours = hours["regular_hours"], hours["overtime_hours"]

		rows.append({
			"employee": employee.name,
			"emp_num": employee.get("employee_number") or "",
			"employee_label": _provider_name(employee),
			"classification": "S" if salaried else "H",
			"regular_hours": regular,
			"overtime_hours": overtime_hours,
			"pto_hours": round(time_off, 2),
			"holiday_hours": round(holiday, 2),
			"clocked_hours": round(clocked, 2),
			"healthcare_stipend": flt(employee.get("custom_healthcare_stipend") or 0),
			"unmapped": not employee.get("employee_number"),
			"position": employee.get("custom_position") or "",
			"position_tier": cint(employee.get("custom_position_tier")) if employee.get("custom_position_tier") is not None else "",
			"employment_type": employee.get("employment_type") or "",
			"date_of_joining": employee.get("date_of_joining"),
			"relieving_date": employee.get("relieving_date"),
			"status": employee.get("status") or "",
			"project": "",
			"is_employee_row": True,
		})

		if include_projects:
			for project in sorted(projects, key=lambda p: flt(p.hours), reverse=True):
				rows.append({
					"employee": employee.name,
					"emp_num": "",
					"employee_label": "",
					"classification": "",
					"regular_hours": round(flt(project.hours), 2),
					"overtime_hours": 0.0,
					"pto_hours": 0.0,
					"holiday_hours": 0.0,
					"clocked_hours": round(flt(project.hours), 2),
					"healthcare_stipend": 0,
					"unmapped": False,
					"position": "",
					"position_tier": "",
					"project": project.project or _("(no project)"),
					"is_employee_row": False,
				})

	return rows


def left_off(from_date, to_date):
	"""Employees employed in the period who are marked Leave Off the Payroll File."""
	_on, off = on_the_file(all_employees(), from_date, to_date)
	return off


# ---------------------------------------------------------- internal workbook


def costing_line(row, rate):
	"""One Internal Costing line from a ``build_rows`` employee row and a
	``costing.rate_for`` result (or None). Pure, so the arithmetic is testable."""
	regular = flt(row.get("regular_hours"))
	ot = flt(row.get("overtime_hours"))
	if not rate:
		return [row["emp_num"], row["employee_label"], row.get("position") or "", row.get("position_tier", ""),
		        "", "", regular, ot, "", "", ""]
	pay_rate = flt(rate["pay_rate"])
	gross = round((regular + ot) * pay_rate, 2)
	burden = flt(rate["burden_pct"])
	return [
		row["emp_num"], row["employee_label"], row.get("position") or "", row.get("position_tier", ""),
		rate["pay_type"], pay_rate, regular, ot, gross, burden, round(gross * (1.0 + burden / 100.0), 2),
	]


def costing_rows(from_date, to_date, data=None):
	"""The Internal Costing sheet as rows: a notice, the period, a header, one line
	per employee, a totals line."""
	if data is None:
		data = build_rows(from_date, to_date, include_projects=False)
	rows = [
		[COSTING_NOTICE],
		["Pay Period:", period_label(from_date, to_date)],
		["Rates as of:", str(getdate(to_date))],
		[],
		list(COSTING_HEADER),
	]
	totals = {"regular": 0.0, "ot": 0.0, "gross": 0.0, "burdened": 0.0}
	for row in data:
		if not row["is_employee_row"]:
			continue
		rate = costing.rate_for(row["employee"], to_date)
		line = costing_line(row, rate)
		rows.append(line)
		totals["regular"] += flt(line[6])
		totals["ot"] += flt(line[7])
		totals["gross"] += flt(line[8])
		totals["burdened"] += flt(line[10])
	rows.append(["", "Totals", "", "", "", "", round(totals["regular"], 2), round(totals["ot"], 2),
	             round(totals["gross"], 2), "", round(totals["burdened"], 2)])
	return rows


def waiting_rows(from_date, to_date, held=None):
	"""The Waiting for Approval sheet: a notice, the period, a header, one line per
	entry ``held_entries`` found, and the hours they add up to. Never sent to the firm."""
	if held is None:
		held = held_entries(from_date, to_date)
	rows = [
		[WAITING_NOTICE],
		["Pay Period:", period_label(from_date, to_date)],
		[],
		list(WAITING_HEADER),
	]
	for entry in held:
		rows.append([
			entry["emp_num"], entry["employee_name"], entry["day"], entry["hours"], entry["status"],
			entry["change"], entry["reason"], entry["edited_by"], entry["interval"],
		])
	if held:
		rows.append(["", "Total left out", "", round(sum(flt(e["hours"]) for e in held), 2)])
	else:
		rows.append(["", "Nothing in this period is waiting for approval."])
	return rows


def write_workbook(sheets):
	"""``sheets`` is ``[(name, rows), ...]``. Returns a BytesIO of the .xlsx.

	Built with ``openpyxl``: on v16 ``frappe.utils.xlsxutils.make_xlsx`` writes ONE sheet
	through ``xlsxwriter``, and this workbook has two. openpyxl ships with frappe.
	"""
	from openpyxl import Workbook
	from openpyxl.styles import Font

	workbook = Workbook()
	workbook.remove(workbook.active)
	bold = Font(bold=True)
	for name, rows in sheets:
		sheet = workbook.create_sheet(title=name[:31])
		for row in rows:
			sheet.append([_cell(value) for value in row])
		if sheet.max_row:
			for cell in sheet[1]:
				cell.font = bold
	out = BytesIO()
	workbook.save(out)
	out.seek(0)
	return out


def _cell(value):
	if value is None:
		return ""
	if isinstance(value, (int, float, str)):
		return value
	return str(value)


@frappe.whitelist(methods=["GET"])
def download_payroll_workbook(from_date=None, to_date=None, pay_date=None, include_projects=0):
	"""Whitelisted, read-only: the period's **internal** workbook as .xlsx — Internal
	Costing (pay rates, straight-time gross, burdened cost) and Waiting for Approval.

	Never the payroll company's file: that is the CSV a Payroll Hours Period downloads.
	Role-gated rather than permission-gated on a doctype: the costing sheet holds every
	employee's pay rate, which a general Employee reader must not be able to pull.
	"""
	if not _may_export():
		frappe.throw(_("You are not permitted to export payroll hours."), frappe.PermissionError)

	if not (from_date and to_date):
		from_date, to_date = previous_period()

	data = build_rows(from_date, to_date, include_projects=0)
	name = internal_workbook_name(from_date, to_date)
	xlsx = write_workbook([
		(COSTING_SHEET_NAME, costing_rows(from_date, to_date, data=data)),
		(WAITING_SHEET_NAME, waiting_rows(from_date, to_date)),
	])
	frappe.response["filename"] = f"{name}.xlsx"
	frappe.response["filecontent"] = xlsx.getvalue()
	frappe.response["type"] = "binary"


def _may_export():
	return bool({"System Manager", "HR Manager", "Accounts Manager"}.intersection(frappe.get_roles()))
