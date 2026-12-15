# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The payroll company's employer timesheet CSV, byte for byte. Bench-free, no stub.

``workforce/payroll_timesheet.py`` is frappe-free, so this imports it directly. The
expected file below is written out by hand from the firm's template, on synthetic
people and placeholder codes. The real template holds real names, payroll numbers and
codes and never enters this repository. What it pins is everything a clerk or an import
would notice:

* CRLF after every line, the last one included, and no byte-order mark;
* only the two codes and the eleven column labels quoted;
* sixteen fields on an employee row against fourteen in the header;
* two spaces after the last name, and rows in last-name order;
* hours to two places, amounts to four, an empty field for zero;
* ``=Sum()`` totals whose ranges follow the first and last employee rows.

Run: python -m pytest erpnext_enhancements/tests/test_payroll_timesheet_csv.py -q
"""

import datetime as dt

import pytest

from erpnext_enhancements.workforce import payroll_timesheet as pt

HEADER = {
	"firm_name": "Example Payroll Services",
	"firm_code": "EXMPL0001",
	"employer_name": "Example Fountains LLC",
	"client_code": "0042",
	"pay_schedule": "Twice a Month (Semi-Monthly)",
	"period_from": "2026-12-01",
	"period_to": "2026-12-15",
	"pay_date": "2026-12-18",
}


def _line(emp_num, label, classification, **values):
	line = {"emp_num": emp_num, "label": label, "classification": classification}
	line.update({key: values.get(key, 0) for key in pt.VALUE_KEYS})
	return line


#: Deliberately out of order: the file sorts by last name.
LINES = [
	_line("12", "Doe  Jane A.", "H", regular_hours=72.5, overtime_hours=3.25, pto_hours=8),
	_line("40", "Van Der Berg  Lou B.", "H", regular_hours=40, holiday_hours=8, healthcare_stipend=125,
	      per_diem=150),
	_line("3", "Able  Sam", "S", regular_hours=86.67, healthcare_stipend=125),
	_line("7", "Baker  Kim", "H"),
]

EXPECTED = (
	b'Firm:,,Example Payroll Services,,,Firm Code:,,"EXMPL0001"\r\n'
	b'Employer:,,Example Fountains LLC,,,Client Code:,,"0042"\r\n'
	b"Pay Period:,,12/1/2026 to 12/15/2026\r\n"
	b"Pay Schedule:,,Twice a Month (Semi-Monthly)\r\n"
	b"\r\n"
	b"Pay Date:,,12/18/2026\r\n"
	b"\r\n"
	b",,S/H,Reg,OT,PTO,Hol,Bonus,Comm,Reimb,AddlH,HlthS,Svcs,PerDi\r\n"
	b'Emp,Employee,Salaried,"Regular","Overtime","PTO","Holiday","Bonus","Commission","Reimbursement",'
	b'"Hourly Pay","Healthcare Stipend","Services","Per Diem (Taxable)"\r\n'
	b"Num,Name,/ Hourly,Hours,Hours,Hours,Hours,Amount,Amount,Amount,Hours,Amount,Amount,Amount\r\n"
	b"3,Able  Sam,S,86.67,,,,,,,,125.0000,,,,\r\n"
	b"7,Baker  Kim,H,,,,,,,,,,,,,\r\n"
	b"12,Doe  Jane A.,H,72.50,3.25,8.00,,,,,,,,,,\r\n"
	b"40,Van Der Berg  Lou B.,H,40.00,,,8.00,,,,,125.0000,,150.0000,,\r\n"
	b",Totals,,=Sum(D11:D14),=Sum(E11:E14),=Sum(F11:F14),=Sum(G11:G14),=Sum(H11:H14),=Sum(I11:I14),"
	b"=Sum(J11:J14),=Sum(K11:K14),=Sum(L11:L14),=Sum(M11:M14),=Sum(N11:N14)\r\n"
)


def test_the_file_matches_the_firms_layout_byte_for_byte():
	assert pt.build_csv(HEADER, LINES) == EXPECTED


def test_every_line_ends_crlf_and_there_is_no_bom():
	data = pt.build_csv(HEADER, LINES)
	assert not data.startswith(b"\xef\xbb\xbf")
	assert data.endswith(b"\r\n")
	assert data.count(b"\n") == data.count(b"\r\n") == data.count(b"\r")


def test_field_counts_header_14_employees_16_totals_14():
	rows = pt.build_csv(HEADER, LINES).decode().split("\r\n")[:-1]
	counts = [len(row.split(",")) if row else 0 for row in rows]
	assert counts[:7] == [8, 8, 3, 3, 0, 3, 0]
	assert counts[7:10] == [14, 14, 14]
	assert counts[10:-1] == [16] * len(LINES)
	assert counts[-1] == 14


def test_the_totals_ranges_follow_the_number_of_employees():
	one = pt.build_csv(HEADER, LINES[:1]).decode().split("\r\n")[-2]
	assert one.startswith(",Totals,,=Sum(D11:D11),")
	assert one.endswith("=Sum(N11:N11)")
	many = [_line(str(n), f"Person{n:02d}  Pat", "H", regular_hours=1) for n in range(1, 18)]
	last = pt.build_csv(HEADER, many).decode().split("\r\n")[-2]
	assert last.startswith(",Totals,,=Sum(D11:D27),")
	assert last.endswith("=Sum(N11:N27)")


def test_the_columns_are_in_the_firms_order():
	"""The import maps by position: a reordered column lands hours in the Bonus field."""
	assert [column[1] for column in pt.COLUMNS] == [
		"Reg", "OT", "PTO", "Hol", "Bonus", "Comm", "Reimb", "AddlH", "HlthS", "Svcs", "PerDi",
	]
	assert pt.COLUMN_LETTERS == tuple("DEFGHIJKLMN")
	assert "Qualified" not in [column[1] for column in pt.COLUMNS], "the CSV dropped Qualified OT"


def test_numbers_hours_two_places_amounts_four_zero_is_empty():
	assert pt.format_hours(86.67) == "86.67"
	assert pt.format_hours(80) == "80.00"
	assert pt.format_hours(0.005) == "0.01", "half up, not to even"
	assert pt.format_hours(0) == ""
	assert pt.format_hours(None) == ""
	assert pt.format_amount(125) == "125.0000"
	assert pt.format_amount(0) == ""
	assert pt.format_amount(-12.5) == "-12.5000"


def test_names_use_two_spaces_and_a_dotted_middle_initial():
	assert pt.provider_name("Doe", "Jane", "A") == "Doe  Jane A."
	assert pt.provider_name("Doe", "Jane", "alice") == "Doe  Jane A."
	assert pt.provider_name("Doe", "Jane", "A.") == "Doe  Jane A."
	assert pt.provider_name("Doe", "Jane") == "Doe  Jane"
	assert pt.provider_name(" Van Der Berg ", "Lou", "") == "Van Der Berg  Lou"
	assert pt.provider_name("", "", "", fallback="Jane Doe") == "Jane Doe"


def test_rows_sort_by_last_name_not_by_number():
	labels = ["Leeds  Bob", "Lee  Ann", "able  Zed"]
	assert sorted(labels, key=pt.provider_sort_key) == ["able  Zed", "Lee  Ann", "Leeds  Bob"]


@pytest.mark.parametrize("bad, expected", [
	({"label": "Doe, Jane"}, "comma"),
	({"label": '"Doe"  Jane'}, "double quote"),
	({"label": "=HYPERLINK(1)  Jane"}, "formula"),
	({"label": "@SUM  Jane"}, "formula"),
	({"emp_num": ""}, "no payroll employee number"),
	({"emp_num": "1,2"}, "letters and digits"),
	({"classification": ""}, "neither S"),
	({"regular_hours": -1}, "negative hours"),
])
def test_a_line_that_would_break_the_file_is_refused(bad, expected):
	line = _line("5", "Doe  Jane", "H", regular_hours=1)
	line.update(bad)
	with pytest.raises(pt.PayrollFileError) as error:
		pt.build_csv(HEADER, [line])
	assert any(expected in problem for problem in error.value.problems), error.value.problems


@pytest.mark.parametrize("key", ["firm_name", "firm_code", "employer_name", "client_code", "pay_schedule"])
def test_a_blank_setting_is_refused(key):
	header = dict(HEADER, **{key: ""})
	with pytest.raises(pt.PayrollFileError):
		pt.build_csv(header, LINES)


def test_a_code_with_a_quote_is_refused():
	with pytest.raises(pt.PayrollFileError):
		pt.build_csv(dict(HEADER, firm_code='AB"C'), LINES)


def test_an_empty_file_is_refused():
	with pytest.raises(pt.PayrollFileError):
		pt.build_csv(HEADER, [])


def test_file_name_is_the_firms():
	assert pt.file_name("2026-12-01", "2026-12-15") == "EmployerTimeSheet 12-1-2026 to 12-15-2026.csv"
	assert pt.us_date("2026-01-05") == "1/5/2026"


def test_periods_are_the_1st_to_15th_and_16th_to_month_end():
	assert pt.period_for("2026-12-15") == (dt.date(2026, 12, 1), dt.date(2026, 12, 15))
	assert pt.period_for("2026-12-16") == (dt.date(2026, 12, 16), dt.date(2026, 12, 31))
	assert pt.period_for("2027-02-20")[1] == dt.date(2027, 2, 28)
	assert pt.period_for("2028-02-20")[1] == dt.date(2028, 2, 29)
	assert pt.is_period_start("2026-12-16") and not pt.is_period_start("2026-12-17")


def test_the_pay_date_default_steps_back_off_weekends_and_holidays():
	assert pt.default_pay_date("2026-12-15", 3) == dt.date(2026, 12, 18)  # a Friday
	assert pt.default_pay_date("2027-01-15", 3) == dt.date(2027, 1, 18)  # Monday stays
	assert pt.default_pay_date("2027-01-15", 1) == dt.date(2027, 1, 15)  # Saturday -> Friday
	assert pt.default_pay_date("2027-01-15", 3, holidays=["2027-01-18"]) == dt.date(2027, 1, 15)


def test_rounding_modes():
	assert pt.round_hours(7.9833, "Exact") == pytest.approx(7.9833)
	assert pt.round_hours(7.87, "Nearest quarter hour") == 7.75
	assert pt.round_hours(7.875, "Nearest quarter hour") == 8.0, "half up"
	assert pt.round_hours(7.95, "Nearest 6 minutes") == 8.0
	assert pt.round_hours(-1, "Exact") == 0.0


def test_pto_counts_paid_weekdays_in_the_period_less_holidays():
	requests = [
		# Thursday 12/10 to Tuesday 12/22: in the 1st-15th period that is Thu, Fri, Mon, Tue.
		{"employee": "E1", "time_off_type": "Vacation", "from_date": "2026-12-10", "to_date": "2026-12-22",
		 "half_day": 0},
		{"employee": "E1", "time_off_type": "Unpaid", "from_date": "2026-12-03", "to_date": "2026-12-03",
		 "half_day": 0},
		{"employee": "E2", "time_off_type": "Sick", "from_date": "2026-12-02", "to_date": "2026-12-02",
		 "half_day": 1},
	]
	hours = pt.pto_hours(requests, "2026-12-01", "2026-12-15", {"Vacation", "Sick"}, 8,
	                     holidays=["2026-12-14"])
	assert hours == {"E1": 24.0, "E2": 4.0}


def test_holiday_hours_skip_weekends_and_days_outside_employment():
	holidays = ["2026-07-03", "2026-07-04", "2026-07-24"]  # Fri (observed), Sat, Fri
	assert pt.holiday_hours(holidays, "2026-07-01", "2026-07-15", 8) == 8.0
	assert pt.holiday_hours(holidays, "2026-07-16", "2026-07-31", 8) == 8.0
	assert pt.holiday_hours(holidays, "2026-07-16", "2026-07-31", 8, joined="2026-07-27") == 0.0
	assert pt.holiday_hours(holidays, "2026-07-01", "2026-07-15", 8, relieved="2026-07-02") == 0.0
