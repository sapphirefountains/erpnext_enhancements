# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Payroll Hours Period (v1.922.0): one semi-monthly payroll period, checked here and
downloaded as the payroll company's employer timesheet CSV.

The lifecycle:

1. **Made.** ``from_date`` is the 1st or the 16th; the period's end and a default pay date
   follow from it. ``before_insert`` fills one line per employee on the file from the
   records (``payroll_export.build_rows``): clocked Regular and Overtime, PTO, holiday hours,
   S/H and the healthcare stipend.
2. **Checked and completed.** The person running payroll types what ERPNext does not hold
   (Bonus, Commission, Additional Hourly hours, Services, Per Diem) and corrects anything
   that is wrong. Typing over an hours figure ticks the line's **Keep Typed Hours** (the
   form script does it, and ``mark_typed_lines`` does the same for a change made through the API
   or an import), so a later **Refresh from Records** does not undo the correction.
   The form shows what to fix before the file can be written (``review``).
3. **Downloaded.** ``export_csv`` refuses while anything in ``review`` blocks, unless
   Payroll Export Settings allows it; writes the file with ``payroll_timesheet.build_csv``;
   stamps the period Exported with who and when; and asks why on every later download.
   An Exported period can then be deleted only by a System Manager (``on_trash``).

Nothing here sends the file anywhere. The person downloads it and uploads it to the firm.
"""

import hashlib

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate, now_datetime

from erpnext_enhancements.workforce import payroll_export, payroll_timesheet, time_edits

#: Columns a Refresh from Records rewrites, unless the line keeps its typed hours.
COMPUTED_FIELDS = ("regular_hours", "overtime_hours", "pto_hours", "holiday_hours", "healthcare_stipend")

#: Columns ERPNext holds nothing for: only ever typed, never touched by a refresh.
TYPED_FIELDS = ("bonus", "commission", "reimbursement", "additional_hourly_hours", "services", "per_diem")

#: Who the line is, from the Employee record. A refresh rewrites each one the Employee
#: has a value for, and keeps a value typed on the line where the Employee has none.
IDENTITY_FIELDS = ("emp_num", "employee_label", "classification")

LINE_FIELDS = (
	"employee", *IDENTITY_FIELDS, "keep_typed_values", "clocked_hours", "source_note",
	*payroll_timesheet.VALUE_KEYS,
)


# ------------------------------------------------------------------ pure parts


def source_note(row):
	"""One sentence on where a computed line's figures came from."""
	parts = []
	if row.get("classification") == "S":
		parts.append(_("Salaried: Reg is the flat period figure"))
	else:
		parts.append(_("Time clock: {0} h").format(flt(row.get("clocked_hours"))))
	if flt(row.get("pto_hours")):
		parts.append(_("approved time off: {0} h").format(flt(row.get("pto_hours"))))
	if flt(row.get("holiday_hours")):
		parts.append(_("paid holidays: {0} h").format(flt(row.get("holiday_hours"))))
	if flt(row.get("healthcare_stipend")):
		parts.append(_("stipend from the Employee record"))
	return "; ".join(parts)


def new_line(row):
	line = {"employee": row["employee"], "keep_typed_values": 0, "clocked_hours": flt(row.get("clocked_hours"))}
	for key in IDENTITY_FIELDS:
		line[key] = row.get(key) or ""
	for key in COMPUTED_FIELDS:
		line[key] = flt(row.get(key))
	for key in TYPED_FIELDS:
		line[key] = 0.0
	line["source_note"] = source_note(row)
	return line


def merge_lines(existing, rows):
	"""Lay the records' figures (``rows``, ``build_rows`` employee rows) over the period's
	lines (``existing``, dicts). Returns ``(lines, summary)``.

	* A line whose employee is in ``rows`` takes the Employee's identity and the clocked
	  hours, and the computed columns too unless it keeps its typed hours.
	* A line nobody is in ``rows`` for stays when it was typed by hand (no employee), keeps
	  its typed hours, or holds a typed amount; otherwise it goes, because the person is no
	  longer on the file (relieved, or marked Leave Off the Payroll File).
	* Anyone in ``rows`` with no line gets one.
	* A second line for the same employee is treated as a line with nobody behind it, so an
	  empty duplicate goes and a typed one stays for ``review`` to flag.

	The typed columns (Bonus, Commission, ...) are never touched. Sorted in the firm's order.
	"""
	by_employee = {row["employee"]: row for row in rows}
	merged, seen = [], set()
	summary = {"added": 0, "updated": 0, "kept": 0, "removed": 0}
	for line in existing:
		employee = line.get("employee")
		row = by_employee.get(employee) if employee and employee not in seen else None
		if row:
			seen.add(employee)
			out = dict(line)
			for key in IDENTITY_FIELDS:
				if row.get(key):
					out[key] = row[key]
			out["clocked_hours"] = flt(row.get("clocked_hours"))
			if cint(line.get("keep_typed_values")):
				summary["kept"] += 1
			else:
				for key in COMPUTED_FIELDS:
					out[key] = flt(row.get(key))
				out["source_note"] = source_note(row)
				summary["updated"] += 1
			merged.append(out)
		elif not employee or cint(line.get("keep_typed_values")) or any(flt(line.get(key)) for key in TYPED_FIELDS):
			merged.append(dict(line))
			summary["kept"] += 1
		else:
			summary["removed"] += 1
	for row in rows:
		if row["employee"] in seen:
			continue
		seen.add(row["employee"])
		merged.append(new_line(row))
		summary["added"] += 1
	merged.sort(key=lambda line: payroll_timesheet.provider_sort_key(line.get("employee_label") or ""))
	return merged, summary


def duplicate_employees(lines):
	counts = {}
	for line in lines:
		if line.get("employee"):
			counts[line["employee"]] = counts.get(line["employee"], 0) + 1
	return sorted(employee for employee, count in counts.items() if count > 1)


def _hours(value):
	return f"{flt(value):g}"


# ------------------------------------------------------------------ the document


class PayrollHoursPeriod(Document):
	def autoname(self):
		self.name = f"PAY-{getdate(self.from_date)}"

	def before_insert(self):
		self.set_period()
		existing = frappe.db.get_value("Payroll Hours Period", {"from_date": getdate(self.from_date)}, "name")
		if existing:
			frappe.throw(
				_("The period starting {0} already exists: {1}").format(
					frappe.utils.formatdate(self.from_date), frappe.utils.get_link_to_form(self.doctype, existing)
				),
				frappe.DuplicateEntryError,
			)
		if not self.get("lines"):
			self.fill_from_records()

	def validate(self):
		self.set_period()
		self.mark_typed_lines()
		self.fill_identities()
		self.sort_lines()
		self.set_totals()

	def on_trash(self):
		"""A downloaded period is the record of what the payroll company was sent, so once it
		is Exported only a System Manager may delete it."""
		if self.status == "Exported" and "System Manager" not in frappe.get_roles():
			frappe.throw(
				_("This period's payroll file has been downloaded, so the period is the record of what was sent. Only a System Manager can delete it."),
				frappe.PermissionError,
			)

	def onload(self):
		try:
			self.set_onload("payroll_review", self.review())
		except Exception:
			# The review is advice; a failure in it must never stop the form opening.
			frappe.log_error(title="Payroll Hours Period review failed", reference_doctype=self.doctype,
			                 reference_name=self.name)

	# -------------------------------------------------------------- period

	def set_period(self):
		if not self.from_date:
			frappe.throw(_("Set the first day of the payroll period."))
		start = getdate(self.from_date)
		if not payroll_timesheet.is_period_start(start):
			frappe.throw(_("A payroll period starts on the 1st or the 16th of the month."))
		self.to_date = payroll_timesheet.period_for(start)[1]
		if not self.pay_date:
			self.pay_date = self.default_pay_date()

	def default_pay_date(self, settings=None):
		settings = settings or payroll_export.payroll_settings()
		offset = max(cint(settings.get("pay_date_offset_days")), 0)
		end = payroll_timesheet.period_for(getdate(self.from_date))[1]
		holidays = payroll_export.paid_holidays(settings, end, add_days(end, offset))
		return payroll_timesheet.default_pay_date(end, offset, holidays)

	# -------------------------------------------------------------- lines

	def line_dicts(self):
		out = []
		for line in self.get("lines") or []:
			values = {key: line.get(key) for key in LINE_FIELDS}
			if line.get("name"):
				values["name"] = line.get("name")
			out.append(values)
		return out

	def fill_from_records(self):
		"""Lay the records' current figures over the lines (``merge_lines``)."""
		rows = [row for row in payroll_export.build_rows(self.from_date, self.to_date) if row.get("is_employee_row")]
		merged, summary = merge_lines(self.line_dicts(), rows)
		# These figures come from the records, not from a person: mark_typed_lines leaves them.
		self.flags.lines_from_records = True
		self.set("lines", [])
		for line in merged:
			self.append("lines", line)
		return summary

	def mark_typed_lines(self):
		"""Tick Keep Typed Hours on a line whose hours or stipend were written by anything but
		a refresh. The form ticks it as the person types; this catches the same change made
		through the API, a data import or a script, so the next refresh does not undo it.

		A line already saved is typed when a computed figure differs from its saved value. A
		new line is typed when it carries any computed figure at all."""
		if self.flags.pop("lines_from_records", None):
			return
		before = None if self.is_new() else self.get_doc_before_save()
		previous = {line.get("name"): line for line in ((before.get("lines") if before else None) or [])
		            if line.get("name")}
		for line in self.get("lines") or []:
			if cint(line.get("keep_typed_values")):
				continue
			old = previous.get(line.get("name")) if line.get("name") else None
			if old is None:
				typed = any(flt(line.get(key)) for key in COMPUTED_FIELDS)
			else:
				typed = any(abs(flt(line.get(key)) - flt(old.get(key))) > 0.005 for key in COMPUTED_FIELDS)
			if typed:
				line.keep_typed_values = 1

	def fill_identities(self):
		"""A line picked by hand fills its number, name and S/H from the Employee."""
		wanted = [line.employee for line in self.get("lines") or [] if line.employee
		          and not (line.emp_num and line.employee_label and line.classification)]
		if not wanted:
			return
		employees = {e.name: e for e in payroll_export.employees_named(wanted)}
		for line in self.get("lines") or []:
			employee = employees.get(line.employee)
			if not employee:
				continue
			if not line.emp_num:
				line.emp_num = employee.get("employee_number") or ""
			if not line.employee_label:
				line.employee_label = payroll_export._provider_name(employee)
			if not line.classification:
				salaried = (employee.get("custom_payroll_classification") or "Hourly") == "Salaried"
				line.classification = "S" if salaried else "H"

	def sort_lines(self):
		lines = self.get("lines") or []
		lines.sort(key=lambda line: payroll_timesheet.provider_sort_key(line.employee_label or ""))
		for index, line in enumerate(lines, start=1):
			line.idx = index

	def set_totals(self):
		lines = self.get("lines") or []
		self.employee_count = len(lines)
		self.total_regular_hours = round(sum(flt(line.regular_hours) for line in lines), 2)
		self.total_overtime_hours = round(sum(flt(line.overtime_hours) for line in lines), 2)

	# -------------------------------------------------------------- the file

	def file_header(self, settings=None):
		settings = settings or payroll_export.payroll_settings()
		header = {key: settings.get(key) or "" for key in
		          ("firm_name", "firm_code", "employer_name", "client_code", "pay_schedule")}
		header["period_from"] = getdate(self.from_date) if self.from_date else None
		header["period_to"] = getdate(self.to_date) if self.to_date else None
		header["pay_date"] = getdate(self.pay_date) if self.pay_date else None
		return header

	def file_lines(self):
		out = []
		for line in self.get("lines") or []:
			values = {key: flt(line.get(key)) for key in payroll_timesheet.VALUE_KEYS}
			values.update({
				"employee": line.get("employee") or "",
				"emp_num": (line.get("emp_num") or "").strip(),
				"label": (line.get("employee_label") or "").strip(),
				"classification": line.get("classification") or "",
			})
			out.append(values)
		return out

	def file_bytes(self, settings=None):
		return payroll_timesheet.build_csv(self.file_header(settings), self.file_lines())

	# -------------------------------------------------------------- review

	def review(self, settings=None):
		"""``{"blockers", "notes", "can_export"}``: what to fix before the file can be
		written, and what to look at. Plain sentences for the form."""
		settings = settings or payroll_export.payroll_settings()
		blockers, notes = [], []
		if not (self.from_date and self.to_date):
			return {"blockers": [_("Set the period first.")], "notes": [], "can_export": False}
		start, end = getdate(self.from_date), getdate(self.to_date)
		lines = self.line_dicts()

		blockers.extend(payroll_timesheet.validate(self.file_header(settings), self.file_lines()))
		for employee in duplicate_employees(lines):
			blockers.append(_("{0} is on more than one line.").format(employee))

		self._review_clock(start, end, blockers, notes)
		self._review_people(start, end, lines, settings, blockers, notes)

		if not settings.get("paid_holiday_list"):
			notes.append(_("No paid holiday list is set in Payroll Export Settings, so nobody has holiday hours."))
		if lines and not any(flt(line.get("clocked_hours")) for line in lines):
			notes.append(_("The time clock recorded no hours in this period. Type each hourly person's hours on their line."))
		if self.pay_date and getdate(self.pay_date) < end:
			notes.append(_("The pay date is before the period ends."))
		if self.exported_hash and not blockers:
			try:
				current = hashlib.sha256(self.file_bytes(settings)).hexdigest()
			except payroll_timesheet.PayrollFileError:
				current = None
			if current and current != self.exported_hash:
				notes.append(_("The file would now differ from the one downloaded on {0}.").format(
					frappe.utils.format_datetime(self.exported_on)))

		allowed = cint(settings.get("allow_export_with_problems"))
		return {"blockers": blockers, "notes": notes, "can_export": not blockers or bool(allowed),
		        "allowed_with_problems": bool(allowed and blockers)}

	def _review_clock(self, start, end, blockers, notes):
		for row in clock_flags(start, end):
			who = row.get("employee_name") or row.get("employee")
			day = frappe.utils.formatdate(getdate(row.get("start_time")))
			if row.get("status") in ("Open", "Paused"):
				blockers.append(_("{0} has a time clock entry from {1} that is still {2}: close it so its hours count.").format(
					who, day, _(row.get("status")).lower()))
			elif cint(row.get("auto_closed")):
				notes.append(_("{0}'s entry from {1} was closed automatically: check its end time.").format(who, day))
			elif cint(row.get("kremio_signed_out")):
				notes.append(_("{0}'s entry from {1} was flagged when its owner signed out of Kremio: check its end time.").format(who, day))

		held = payroll_export.held_entries(start, end)
		waiting = [entry for entry in held if entry["status"] == time_edits.WAITING]
		sent_back = [entry for entry in held if entry["status"] == time_edits.SENT_BACK]
		if waiting:
			blockers.append(_("{0} edited time clock entries ({1} h) are waiting for approval and are in no figure until a manager approves them.").format(
				len(waiting), _hours(sum(flt(entry["hours"]) for entry in waiting))))
		if sent_back:
			notes.append(_("{0} edited time clock entries ({1} h) were sent back and are left out.").format(
				len(sent_back), _hours(sum(flt(entry["hours"]) for entry in sent_back))))

	def _review_people(self, start, end, lines, settings, blockers, notes):
		employees = payroll_export.all_employees()
		on, left_off = payroll_export.on_the_file(employees, start, end)
		on_lines = {line.get("employee") for line in lines if line.get("employee")}
		for employee in on:
			if employee.name not in on_lines:
				blockers.append(_("{0} was employed in this period and has no line. Refresh from Records adds them; to leave them off on purpose, tick Leave Off the Payroll File on their Employee record.").format(
					payroll_export._provider_name(employee)))
		if left_off:
			notes.append(_("Left off the file on purpose (Leave Off the Payroll File): {0}.").format(
				", ".join(payroll_export._provider_name(employee) for employee in left_off)))

		by_name = {employee.name: employee for employee in employees}
		has_holiday = bool(payroll_export.paid_holidays(settings, start, end))
		for line in lines:
			employee = by_name.get(line.get("employee"))
			if not employee:
				continue
			label = line.get("employee_label") or employee.name
			joined, relieved = employee.get("date_of_joining"), employee.get("relieving_date")
			if line.get("classification") == "S":
				if joined and start < getdate(joined) <= end:
					notes.append(_("{0} is salaried and joined on {1}: check the Reg figure.").format(label, frappe.utils.formatdate(joined)))
				if relieved and start <= getdate(relieved) < end:
					notes.append(_("{0} is salaried and left on {1}: check the Reg figure.").format(label, frappe.utils.formatdate(relieved)))
			elif (has_holiday and settings.get("holiday_hours_for") != "All hourly"
			      and not employee.get("employment_type") and not cint(line.get("keep_typed_values"))):
				notes.append(_("{0} has no Employment Type on their Employee record, so has no holiday hours.").format(label))

	# -------------------------------------------------------------- export

	def export(self, reason=None):
		settings = payroll_export.payroll_settings()
		review = self.review(settings)
		if not review["can_export"]:
			frappe.throw(
				_("Fix these before downloading the file:") + _bullets(review["blockers"]),
				title=_("The payroll file is not ready"),
			)
		reason = (reason or "").strip()
		if cint(self.export_count) and not reason:
			frappe.throw(_("This period's file was downloaded before. Say why you are downloading it again."))
		try:
			content = self.file_bytes(settings)
		except payroll_timesheet.PayrollFileError as error:
			frappe.throw(_("The file cannot be written:") + _bullets(error.problems), title=_("The payroll file is not ready"))

		count = cint(self.export_count) + 1
		self.db_set({
			"status": "Exported",
			"exported_on": now_datetime(),
			"exported_by": frappe.session.user,
			"export_count": count,
			"exported_hash": hashlib.sha256(content).hexdigest(),
		}, update_modified=False)
		lines = self.get("lines") or []
		note = _("Downloaded the payroll file ({0} employees, Reg {1} h, OT {2} h).").format(
			len(lines), _hours(sum(flt(line.regular_hours) for line in lines)),
			_hours(sum(flt(line.overtime_hours) for line in lines)))
		if count > 1:
			note += " " + _("Download {0}. Reason: {1}").format(count, reason)
		if review["blockers"]:
			note += " " + _("Downloaded with {0} unresolved problems, as Payroll Export Settings allows.").format(len(review["blockers"]))
		self.add_comment("Info", frappe.utils.escape_html(note))
		return {"filename": payroll_timesheet.file_name(self.from_date, self.to_date), "content": content.decode("utf-8")}


def _bullets(items):
	return "<ul>" + "".join(f"<li>{frappe.utils.escape_html(item)}</li>" for item in items) + "</ul>"


def clock_flags(start, end):
	"""Job Intervals starting in the period that are still open or paused, or that were
	closed by the auto-close sweep or flagged at a Kremio sign-out."""
	if not frappe.db.table_exists("Job Interval"):
		return []
	flags = [column for column in ("auto_closed", "kremio_signed_out") if payroll_export._job_interval_has(column)]
	selected = ", ".join(f"ji.{column}" for column in flags)
	either = " OR ".join([f"ji.{column} = 1" for column in flags] + ["ji.status IN ('Open', 'Paused')"])
	from_dt, to_dt = payroll_export._period_bounds(start, end)
	return frappe.db.sql(
		f"""
		SELECT ji.name, ji.employee, ji.status, ji.start_time, e.employee_name{", " + selected if selected else ""}
		FROM `tabJob Interval` ji
		LEFT JOIN `tabEmployee` e ON e.name = ji.employee
		WHERE ji.start_time >= %(from_dt)s AND ji.start_time < %(to_dt)s AND ({either})
		ORDER BY ji.start_time
		""",
		{"from_dt": from_dt, "to_dt": to_dt},
		as_dict=True,
	)


# ------------------------------------------------------------------ endpoints


@frappe.whitelist(methods=["POST"])
def refresh_from_records(name):
	"""Lay the records' current figures over the period's lines and save."""
	doc = frappe.get_doc("Payroll Hours Period", name)
	doc.check_permission("write")
	summary = doc.fill_from_records()
	doc.save()
	return summary


@frappe.whitelist(methods=["POST"])
def export_csv(name, reason=None):
	"""Write the period's file and stamp the period Exported. POST: it records who
	downloaded the file and when. Returns ``{"filename", "content"}``; the form saves it."""
	if not payroll_export._may_export():
		frappe.throw(_("You are not permitted to export payroll hours."), frappe.PermissionError)
	doc = frappe.get_doc("Payroll Hours Period", name, for_update=True)
	doc.check_permission("read")
	return doc.export(reason)
