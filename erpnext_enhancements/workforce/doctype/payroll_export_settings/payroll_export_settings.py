# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Payroll Export Settings (Single, v1.922.0): what the payroll company's employer
timesheet CSV needs that ERPNext does not otherwise hold.

**The firm's identifiers live here and never in the repository.** The firm name, firm code,
employer name and client code were hard-coded in ``workforce/payroll_export.py`` from
v1.241.0. This repository is public, so they moved here; they ship blank, and
``payroll_timesheet.build_csv`` refuses a file while any is blank.

``get_payroll_settings()`` is the one reader. It falls back to ``DEFAULTS`` for any field
with no stored value, so it is right before the Single has ever been saved, and it never
writes a field: writing one field of a never-saved Single makes every other field read
blank from then on (CLAUDE.md, the Singles trap).
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.workforce import payroll_timesheet

#: Kept equal to the JSON's defaults (``tests/test_payroll_hours_period.py`` checks it).
DEFAULTS = {
	"firm_name": "",
	"firm_code": "",
	"employer_name": "",
	"client_code": "",
	"pay_schedule": "Twice a Month (Semi-Monthly)",
	"hours_rounding": "Exact",
	"salaried_period_hours": 86.67,
	"salaried_time_off": "Leave Reg at the full period",
	"pay_date_offset_days": 3,
	"pto_hours_per_day": 8.0,
	"pto_vacation": 1,
	"pto_sick": 1,
	"pto_bereavement": 1,
	"pto_jury_duty": 1,
	"pto_other": 1,
	"paid_holiday_list": "",
	"holiday_hours_per_day": 8.0,
	"holiday_hours_for": "Full-time hourly",
	"allow_export_with_problems": 0,
}

#: Time Off Request types and the Check that makes each one paid. Unpaid is never paid.
PTO_TYPE_FIELDS = {
	"Vacation": "pto_vacation",
	"Sick": "pto_sick",
	"Bereavement": "pto_bereavement",
	"Jury Duty": "pto_jury_duty",
	"Other": "pto_other",
}

TAKE_OUT_OF_REG = "Take PTO and holiday hours out of Reg"


class PayrollExportSettings(Document):
	def validate(self):
		problems = []
		for fieldname, label, code in (
			("firm_name", _("Firm Name"), False),
			("firm_code", _("Firm Code"), True),
			("employer_name", _("Employer Name"), False),
			("client_code", _("Client Code"), True),
			("pay_schedule", _("Pay Schedule"), False),
		):
			problems.extend(payroll_timesheet.text_problems(label, self.get(fieldname), code=code))
		for fieldname, label in (
			("salaried_period_hours", _("Salaried Hours per Period")),
			("pto_hours_per_day", _("PTO Hours per Day")),
			("holiday_hours_per_day", _("Holiday Hours per Day")),
			("pay_date_offset_days", _("Pay Date: Days After Period End")),
		):
			if (self.get(fieldname) or 0) < 0:
				problems.append(_("{0} cannot be negative.").format(label))
		if problems:
			frappe.throw("<br>".join(frappe.utils.escape_html(p) for p in problems), title=_("Payroll Export Settings"))


def get_payroll_settings():
	"""The settings as a dict, ``DEFAULTS`` filling any field with no stored value.

	Falls back to ``DEFAULTS`` whole only while the doctype does not exist yet (before the
	migrate that creates it), so the report still opens. Any other failure raises: a
	transient database error must not quietly swap the rounding and paid-PTO rules for the
	defaults in the middle of a payroll period."""
	try:
		doc = frappe.get_cached_doc("Payroll Export Settings")
	except frappe.DoesNotExistError:
		return dict(DEFAULTS)
	except Exception as error:
		if _is_table_missing(error):
			return dict(DEFAULTS)
		raise
	resolved = {}
	for key, default in DEFAULTS.items():
		value = doc.get(key)
		resolved[key] = default if value in (None, "") else value
	return resolved


def _is_table_missing(error):
	check = getattr(getattr(frappe, "db", None), "is_table_missing", None)
	try:
		return bool(check and check(error))
	except Exception:
		return False


def paid_pto_types(settings):
	return {kind for kind, fieldname in PTO_TYPE_FIELDS.items() if int(settings.get(fieldname) or 0)}
