# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The payroll company's employer timesheet CSV, and the period arithmetic behind it.

**Frappe-free on purpose.** Everything here is plain Python, so
``tests/test_payroll_timesheet_csv.py`` pins the file byte for byte without a bench or a
stub. The Payroll Hours Period doctype (``doctype/payroll_hours_period``) gathers the
numbers; ``payroll_export.py`` reads them from Job Intervals, Time Off Requests, the paid
holiday list and the Employee record; this module turns them into the file.

## The layout is the contract

The firm imports this file each semi-monthly period, and its clerk compares it against
the template they send out, so the bytes matter, not just the values. Transcribed from the
firm's template (December 2026), which replaced the XLSX workbook the app produced from
v1.241.0. That workbook had a ``Qualified OT`` column the CSV dropped, and no Per Diem.

* Every line ends CRLF, the last one included. No byte-order mark.
* Rows 1-2: ``Firm:,,<firm>,,,Firm Code:,,"<code>"`` and
  ``Employer:,,<employer>,,,Client Code:,,"<code>"``. Only the two codes are quoted.
* Row 3 ``Pay Period:,,M/D/YYYY to M/D/YYYY``, row 4 ``Pay Schedule:,,<label>``,
  row 5 empty, row 6 ``Pay Date:,,M/D/YYYY``, row 7 empty. Dates have no zero padding.
* Rows 8-10, 14 fields each: the payroll codes, then the labels (the first three bare,
  the other eleven in double quotes), then the units.
* One row per employee, **16 fields**: number, ``Last  First M.`` (two spaces after
  the last name), ``S`` or ``H``, eleven values, and two empty fields more than the
  header has. Hours print with two decimals (``86.67``), amounts with four
  (``125.0000``). A zero is an empty field, never ``0``.
* ``,Totals,,=Sum(D11:D<n>),...,=Sum(N11:N<n>)``: spreadsheet formulas over the first and
  last employee rows, which move with the number of employees.

Python's ``csv`` module is not used: it would quote the codes and labels by its own rule,
not the firm's, and writes ``\\r\\n`` only by default. The rows are joined by hand.

## What a value may not contain

The firm's file never quotes a name, so a comma, a double quote or a line break in one
would shift every column after it: the file is refused instead. So is a text value that
starts with ``=``, ``+``, ``-`` or ``@``, which a spreadsheet would run as a formula (the
Totals row is the only formula the file is meant to hold).
"""

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

CRLF = "\r\n"

#: The eleven value columns, in the firm's order: (key, code, label, unit, kind).
#: The import maps by POSITION, so nothing here may be reordered, renamed or dropped.
COLUMNS = (
	("regular_hours", "Reg", "Regular", "Hours", "hours"),
	("overtime_hours", "OT", "Overtime", "Hours", "hours"),
	("pto_hours", "PTO", "PTO", "Hours", "hours"),
	("holiday_hours", "Hol", "Holiday", "Hours", "hours"),
	("bonus", "Bonus", "Bonus", "Amount", "amount"),
	("commission", "Comm", "Commission", "Amount", "amount"),
	("reimbursement", "Reimb", "Reimbursement", "Amount", "amount"),
	("additional_hourly_hours", "AddlH", "Hourly Pay", "Hours", "hours"),
	("healthcare_stipend", "HlthS", "Healthcare Stipend", "Amount", "amount"),
	("services", "Svcs", "Services", "Amount", "amount"),
	("per_diem", "PerDi", "Per Diem (Taxable)", "Amount", "amount"),
)

VALUE_KEYS = tuple(column[0] for column in COLUMNS)
HOUR_KEYS = tuple(column[0] for column in COLUMNS if column[4] == "hours")
AMOUNT_KEYS = tuple(column[0] for column in COLUMNS if column[4] == "amount")

#: Spreadsheet letters of the value columns: D (Reg) to N (PerDi).
COLUMN_LETTERS = tuple(chr(ord("D") + index) for index in range(len(COLUMNS)))

#: The header block is ten rows, so the first employee is always on row 11.
FIRST_EMPLOYEE_ROW = 11

#: Data rows carry this many empty fields past the last value column.
TRAILING_EMPTY_FIELDS = 2

HOURS_PLACES = Decimal("0.01")
AMOUNT_PLACES = Decimal("0.0001")

ROUNDING_MODES = ("Exact", "Nearest quarter hour", "Nearest 6 minutes")

#: Characters that would move a column (or break a line) in an unquoted field.
_UNSAFE_CHARACTERS = (",", '"', "\r", "\n")
#: A cell starting with one of these is a formula to a spreadsheet.
_FORMULA_STARTS = ("=", "+", "-", "@")


class PayrollFileError(ValueError):
	"""The file cannot be written as the firm's layout requires. ``problems`` lists why."""

	def __init__(self, problems):
		self.problems = list(problems)
		super().__init__("; ".join(self.problems))


# ------------------------------------------------------------------- periods


def _as_date(value):
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()


def _last_day_of_month(day):
	following = day.replace(day=28) + timedelta(days=4)
	return following - timedelta(days=following.day)


def period_for(day):
	"""The semi-monthly period containing ``day``: 1st-15th or 16th-end of month."""
	day = _as_date(day)
	if day.day <= 15:
		return day.replace(day=1), day.replace(day=15)
	return day.replace(day=16), _last_day_of_month(day)


def is_period_start(day):
	return _as_date(day).day in (1, 16)


def default_pay_date(period_to, offset_days=3, holidays=()):
	"""``period_to`` plus ``offset_days``, moved back to the business day before when it
	lands on a weekend or a holiday. A default only: the period's own field is editable."""
	holidays = {_as_date(day) for day in holidays or ()}
	pay = _as_date(period_to) + timedelta(days=int(offset_days or 0))
	while pay.weekday() >= 5 or pay in holidays:
		pay -= timedelta(days=1)
	return pay


def us_date(value):
	"""``12/1/2026``: month/day/year, no zero padding, as the firm writes dates."""
	value = _as_date(value)
	return f"{value.month}/{value.day}/{value.year}"


def file_name(period_from, period_to):
	"""``EmployerTimeSheet 12-1-2026 to 12-15-2026.csv``, the firm's own file name."""
	start, end = _as_date(period_from), _as_date(period_to)
	return (
		f"EmployerTimeSheet {start.month}-{start.day}-{start.year} "
		f"to {end.month}-{end.day}-{end.year}.csv"
	)


# ------------------------------------------------------------- the arithmetic


def round_hours(hours, mode="Exact"):
	"""One interval's worked hours under the rounding the settings choose.

	``Exact`` keeps the seconds; the period total is rounded to 0.01 h when it is
	written. The other two round each interval to the nearest quarter hour or tenth of
	an hour, half up, which is neutral over time as the FLSA expects of rounding."""
	value = Decimal(str(max(float(hours or 0), 0.0)))
	if mode == "Nearest quarter hour":
		return float((value * 4).quantize(Decimal("1"), rounding=ROUND_HALF_UP) / 4)
	if mode == "Nearest 6 minutes":
		return float((value * 10).quantize(Decimal("1"), rounding=ROUND_HALF_UP) / 10)
	return float(value)


def _weekdays(start, end, holidays):
	day = start
	while day <= end:
		if day.weekday() < 5 and day not in holidays:
			yield day
		day += timedelta(days=1)


def pto_hours(requests, period_from, period_to, paid_types, hours_per_day=8.0, holidays=()):
	"""Paid time-off hours per employee for the period.

	``requests`` are approved Time Off Requests as dicts (``employee``, ``time_off_type``,
	``from_date``, ``to_date``, ``half_day``). Only the types in ``paid_types`` count; each
	weekday of the request that falls in the period and is not a paid holiday counts
	``hours_per_day``, and a half-day request (one day, by the doctype's own rule) half of
	that. A request is in calendar days and the firm wants hours, which is why weekends and
	holidays come out here rather than on the request."""
	start, end = _as_date(period_from), _as_date(period_to)
	holidays = {_as_date(day) for day in holidays or ()}
	paid = set(paid_types or ())
	out = {}
	for request in requests or ():
		if request.get("time_off_type") not in paid:
			continue
		first = max(_as_date(request["from_date"]), start)
		last = min(_as_date(request["to_date"]), end)
		if first > last:
			continue
		days = sum(1 for _day in _weekdays(first, last, holidays))
		hours = days * float(hours_per_day or 0)
		if request.get("half_day"):
			hours /= 2
		if hours:
			out[request["employee"]] = out.get(request["employee"], 0.0) + hours
	return out


def holiday_hours(holidays, period_from, period_to, hours_per_day=8.0, joined=None, relieved=None):
	"""Holiday hours for one employee: each paid holiday on a weekday in the period, and in
	their employment (a holiday before they joined or after they left is not theirs).
	A holiday on a Saturday or Sunday counts nothing; a list that pays the observed Friday
	holds that day too."""
	start, end = _as_date(period_from), _as_date(period_to)
	if joined:
		start = max(start, _as_date(joined))
	if relieved:
		end = min(end, _as_date(relieved))
	count = sum(1 for day in {_as_date(d) for d in holidays or ()} if start <= day <= end and day.weekday() < 5)
	return count * float(hours_per_day or 0)


# ------------------------------------------------------------------ the file


def provider_name(last_name, first_name, middle_initial="", fallback=""):
	"""``Doe  Jane A.``: last name, TWO spaces, first name, then the middle initial with a
	period. The double space is the firm's own format, not a typo."""
	last = (last_name or "").strip()
	first = (first_name or "").strip()
	initial = (middle_initial or "").strip().rstrip(".")[:1].upper()
	if not last and not first:
		return (fallback or "").strip()
	name = f"{last}  {first}".strip()
	return f"{name} {initial}." if initial else name


def provider_sort_key(label):
	"""Alphabetical by last name, then first, as the firm's file is ordered. The label
	starts with the last name and two spaces, so a plain case-folded sort does it:
	``Lee  Ann`` comes before ``Leeds  Bob``."""
	return (label or "").casefold()


def format_hours(value):
	return _format(value, HOURS_PLACES)


def format_amount(value):
	return _format(value, AMOUNT_PLACES)


def _format(value, places):
	if value in (None, ""):
		return ""
	number = Decimal(str(value)).quantize(places, rounding=ROUND_HALF_UP)
	if not number:
		return ""
	return str(number)


def _check_text(label, value, problems, allow_blank=False):
	text = "" if value is None else str(value)
	if not text.strip():
		if not allow_blank:
			problems.append(f"{label} is blank")
		return text
	if any(character in text for character in _UNSAFE_CHARACTERS):
		problems.append(f"{label} contains a comma, a double quote or a line break: {text!r}")
	if text.lstrip().startswith(_FORMULA_STARTS):
		problems.append(f"{label} starts with a character a spreadsheet reads as a formula: {text!r}")
	return text


def text_problems(label, value, code=False):
	"""Why ``value`` cannot go into the file, for a settings form to refuse it early. A
	blank is allowed here (the export refuses a blank itself)."""
	problems = []
	text = _check_text(label, value, problems, allow_blank=True)
	if code and text.strip() and not text.strip().isalnum():
		problems.append(f"{label} must be letters and digits only: {text!r}")
	return problems


def header_rows(header):
	"""The ten rows above the employees, as lists of fields."""
	return [
		["Firm:", "", header["firm_name"], "", "", "Firm Code:", "", f'"{header["firm_code"]}"'],
		["Employer:", "", header["employer_name"], "", "", "Client Code:", "", f'"{header["client_code"]}"'],
		["Pay Period:", "", f"{us_date(header['period_from'])} to {us_date(header['period_to'])}"],
		["Pay Schedule:", "", header["pay_schedule"]],
		[],
		["Pay Date:", "", us_date(header["pay_date"])],
		[],
		["", "", "S/H"] + [column[1] for column in COLUMNS],
		["Emp", "Employee", "Salaried"] + [f'"{column[2]}"' for column in COLUMNS],
		["Num", "Name", "/ Hourly"] + [column[3] for column in COLUMNS],
	]


def employee_row(line):
	values = [
		format_hours(line.get(key)) if key in HOUR_KEYS else format_amount(line.get(key))
		for key in VALUE_KEYS
	]
	return [str(line.get("emp_num") or ""), line["label"], line["classification"]] + values + [""] * TRAILING_EMPTY_FIELDS


def totals_row(employee_count):
	last = FIRST_EMPLOYEE_ROW + employee_count - 1
	return ["", "Totals", ""] + [
		f"=Sum({letter}{FIRST_EMPLOYEE_ROW}:{letter}{last})" for letter in COLUMN_LETTERS
	]


def validate(header, lines):
	"""Every reason the file cannot be written, as plain sentences. Empty when it can."""
	problems = []
	for key, label in (("firm_name", "Firm name"), ("employer_name", "Employer name"),
	                   ("pay_schedule", "Pay schedule")):
		_check_text(label, header.get(key), problems)
	for key, label in (("firm_code", "Firm code"), ("client_code", "Client code")):
		text = _check_text(label, header.get(key), problems)
		if text.strip() and not text.strip().isalnum():
			problems.append(f"{label} must be letters and digits only: {text!r}")
	for key, label in (("period_from", "Period start"), ("period_to", "Period end"), ("pay_date", "Pay date")):
		if not header.get(key):
			problems.append(f"{label} is blank")
	if not lines:
		problems.append("There is no employee to put in the file")
	for line in lines or ():
		who = line.get("label") or line.get("employee") or "a line"
		_check_text(f"The name of {who}", line.get("label"), problems)
		number = str(line.get("emp_num") or "").strip()
		if not number:
			problems.append(f"{who} has no payroll employee number")
		elif not number.isalnum():
			problems.append(f"{who}'s payroll employee number must be letters and digits only: {number!r}")
		if line.get("classification") not in ("S", "H"):
			problems.append(f"{who} is neither S (salaried) nor H (hourly)")
		for key in HOUR_KEYS:
			if float(line.get(key) or 0) < 0:
				problems.append(f"{who} has negative hours in {key.replace('_', ' ')}")
	return problems


def build_csv(header, lines):
	"""The whole file as bytes, CRLF throughout, or ``PayrollFileError``.

	``header`` has ``firm_name``, ``firm_code``, ``employer_name``, ``client_code``,
	``pay_schedule``, ``period_from``, ``period_to`` and ``pay_date``. Each of ``lines`` has
	``emp_num``, ``label``, ``classification`` (``S``/``H``) and the ``VALUE_KEYS``. Lines
	are written in the firm's order (by last name) whatever order they arrive in."""
	problems = validate(header, lines)
	if problems:
		raise PayrollFileError(problems)
	header = {key: (str(value).strip() if isinstance(value, str) else value) for key, value in header.items()}
	ordered = sorted(lines, key=lambda line: provider_sort_key(line["label"]))
	rows = header_rows(header) + [employee_row(line) for line in ordered] + [totals_row(len(ordered))]
	text = "".join(",".join(row) + CRLF for row in rows)
	return text.encode("utf-8")
