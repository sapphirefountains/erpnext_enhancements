# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Payroll Hours Export: the period's payroll figures on screen, read-only.

Same period logic and arithmetic as ``workforce/payroll_export.py``, which is where every
decision about the figures lives. This is the quick look: spot the employee whose hours
look wrong and fix the record before the period is paid.

The payroll company's file is not written here. It is the CSV a **Payroll Hours Period**
downloads, after the person running payroll has checked the lines and typed what ERPNext
does not hold (Bonus, Commission, Additional Hourly hours, Services, Per Diem). The
"Open Payroll Hours Period" button goes there. "Download Internal Workbook" gives the
Internal Costing and Waiting for Approval sheets, which are never sent to the firm.

Two columns exist only for review and are not in the firm's file:

* **Clocked:** what the time clock recorded. For an hourly employee it equals Regular
  plus Overtime; for a salaried one it will not, and that difference is the point (the
  flat period figure is reported, the clock says whatever it says).
* **Project:** indented sub-rows under each employee when switched on, for job costing.

**Regular / Overtime** carry the weekly split since v1.480.0 (``workforce/overtime.py``).
There is no Qualified OT column: the firm's CSV has none (v1.922.0).
"""

import frappe
from frappe import _
from frappe.utils import cint, escape_html

from erpnext_enhancements.workforce import payroll_export


def execute(filters=None):
	filters = frappe._dict(filters or {})

	from_date = filters.get("from_date")
	to_date = filters.get("to_date")
	if not (from_date and to_date):
		from_date, to_date = payroll_export.previous_period()

	rows = payroll_export.build_rows(from_date, to_date,
	                                 include_projects=cint(filters.get("include_projects")))
	data = [_shape(row) for row in rows]

	return get_columns(), data, _message(rows, from_date, to_date), None


def get_columns():
	return [
		{"label": _("Emp Num"), "fieldname": "emp_num", "fieldtype": "Data", "width": 90},
		{"label": _("Employee"), "fieldname": "employee_label", "fieldtype": "Data", "width": 220},
		{"label": _("S/H"), "fieldname": "classification", "fieldtype": "Data", "width": 60},
		{"label": _("Regular Hours"), "fieldname": "regular_hours", "fieldtype": "Float", "precision": 2, "width": 120},
		{"label": _("Overtime Hours"), "fieldname": "overtime", "fieldtype": "Float", "precision": 2, "width": 120},
		{"label": _("PTO Hours"), "fieldname": "pto", "fieldtype": "Float", "precision": 2, "width": 100},
		{"label": _("Holiday Hours"), "fieldname": "holiday", "fieldtype": "Float", "precision": 2, "width": 110},
		{"label": _("Healthcare Stipend"), "fieldname": "healthcare_stipend", "fieldtype": "Currency", "width": 150},
		# --- review only, not part of the firm's file ---
		{"label": _("Clocked"), "fieldname": "clocked_hours", "fieldtype": "Float", "precision": 2, "width": 100},
		{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 200},
		{"label": _("Employee Record"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 150},
	]


def _shape(row):
	return {
		"emp_num": row["emp_num"],
		"employee_label": row["employee_label"] if row["is_employee_row"] else "",
		"classification": row["classification"],
		"regular_hours": row["regular_hours"] or 0,
		"overtime": row.get("overtime_hours") or 0,
		"pto": row.get("pto_hours") or 0,
		"holiday": row.get("holiday_hours") or 0,
		"healthcare_stipend": row["healthcare_stipend"] or 0,
		"clocked_hours": row["clocked_hours"] or 0,
		"project": row["project"] or "",
		"employee": row["employee"] if row["is_employee_row"] else "",
	}


def _message(rows, from_date, to_date):
	"""Warn about the two things that make an export untrustworthy."""
	notes = [
		_("Period: {0}. Regular and Overtime hours are the weekly split (workweek starts {1}, overtime after {2} h). "
		  "PTO comes from approved Time Off Requests and Holiday from the paid holiday list in Payroll Export "
		  "Settings. Bonus, Commission, Additional Hourly hours, Services and Per Diem are typed on the Payroll "
		  "Hours Period, which writes the payroll company's file.").format(
			payroll_export.period_label(from_date, to_date), *payroll_export.overtime_settings()
		)
	]

	held = payroll_export.held_entries(from_date, to_date) if frappe.db.table_exists("Job Interval") else []
	if held:
		lines = "".join(
			"<li>"
			+ escape_html(
				_("{0}, {1}: {2} h, {3} ({4})").format(
					entry["employee_name"], entry["day"], entry["hours"], entry["status"], entry["change"]
				)
			)
			+ "</li>"
			for entry in held
		)
		notes.append(
			_("<b>{0} time entries are waiting for approval</b> and are left out of every total below "
			  "({1} h). They count once a manager approves them on the Job Interval form "
			  "(list filter Edit Approval = Waiting). The internal workbook lists them on its Waiting for Approval sheet.").format(
				len(held), round(sum(entry["hours"] for entry in held), 2)
			)
			+ f"<ul>{lines}</ul>"
		)

	unmapped = [r["employee"] for r in rows if r.get("is_employee_row") and r.get("unmapped")]
	if unmapped:
		notes.append(
			_("<b>{0} employee(s) have no payroll Emp Num</b>, and the payroll file cannot be written until each "
			  "has one: {1}. Set Employee Number on the Employee record.").format(
				len(unmapped), escape_html(", ".join(unmapped)))
		)

	left_off = payroll_export.left_off(from_date, to_date)
	if left_off:
		notes.append(
			_("Left off the payroll file on purpose (Leave Off the Payroll File on the Employee record): {0}.").format(
				escape_html(", ".join(payroll_export._provider_name(employee) for employee in left_off)))
		)

	if not frappe.db.count("Job Interval"):
		notes.append(
			_("<b>No Job Intervals exist on this site yet.</b> Every hour figure below is zero because the "
			  "time kiosk has not been used, not because nobody worked. Do not reconcile against a manual "
			  "sheet until a full pay period has been clocked.")
		)

	return "<br><br>".join(notes)
