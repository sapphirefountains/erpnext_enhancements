# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The portal-ready spreadsheet of a pay application (estimating B6). No frappe.

Some general contractors take pay applications only through a payment portal (Textura, GCPay,
Procore Pay and the like), where somebody keys the same figures the paper carries. The operations manager decided on
2026-11-04 (concept card 04) that every pay application gets a spreadsheet beside its PDFs so those
figures are copied or uploaded, never retyped from a screen:

* one row per schedule line in the portal's column order: item, description, scheduled value,
  from previous applications, this period, materials presently stored, total completed and stored,
  percent, balance to finish, retainage;
* the change-order rows in their own section;
* the application's totals row, then the G702 summary lines.

:func:`rows` builds the sheet as a list of rows; ``api/estimating.pay_application_export`` wraps it
in an ``.xlsx`` download. Every figure is the one the application stored, in dollars as numbers
(not text), so a portal's import or a pasted column keeps them as amounts.
"""

from erpnext_enhancements.estimating import pay_app_math as pm

HEADER = [
	"Item",
	"Description of work",
	"Scheduled value",
	"From previous applications",
	"This period",
	"Materials presently stored",
	"Total completed and stored",
	"% complete",
	"Balance to finish",
	"Retainage",
]

#: G702 summary lines, in order: (line, label, field on the application).
SUMMARY = (
	("1", "Original contract sum", "original_contract_sum"),
	("2", "Net change by change orders", "net_change_orders"),
	("3", "Contract sum to date", "contract_sum_to_date"),
	("4", "Total completed and stored to date", "total_completed_stored"),
	("5a", "Retainage on completed work", "retainage_work"),
	("5b", "Retainage on stored materials", "retainage_stored"),
	("5", "Total retainage", "total_retainage"),
	("6", "Total earned less retainage", "total_earned_less_retainage"),
	("7", "Less previous certificates for payment", "less_previous_certificates"),
	("8", "Current payment due", "current_payment_due"),
	("9", "Balance to finish, including retainage", "balance_to_finish"),
)


def _amount(value):
	return pm.dollars(pm.cents(value))


def _line(row):
	if row.get("by_others"):
		return [row.get("item_no") or "", f"{row.get('description') or ''} (by others, not billed)"] + [
			None
		] * 8
	pct = row.get("percent_complete")
	return [
		row.get("item_no") or "",
		row.get("description") or "",
		_amount(row.get("scheduled_value")),
		_amount(row.get("from_previous")),
		_amount(row.get("this_period")),
		_amount(row.get("stored")),
		_amount(row.get("total_completed")),
		None if pct is None or not pm.cents(row.get("scheduled_value")) else round(float(pct), 2),
		_amount(row.get("balance")),
		_amount(row.get("retainage")),
	]


def rows(application, lines):
	"""The sheet as rows. ``application`` carries the stored totals and the G702 fields (and
	``name``, ``project``, ``application_no``, ``period_to``); ``lines`` are its lines in order."""
	ordered = sorted(lines or [], key=lambda r: int(r.get("idx") or 0))
	base = [r for r in ordered if not r.get("is_change_order")]
	changes = [r for r in ordered if r.get("is_change_order")]
	out = [
		["Pay application", application.get("name") or ""],
		["Project", application.get("project") or ""],
		["Application no.", application.get("application_no") or ""],
		["Period to", str(application.get("period_to") or "")],
		[],
		list(HEADER),
	]
	out += [_line(r) for r in base]
	if changes:
		out.append(["", "Change orders"])
		out += [_line(r) for r in changes]
	pct = application.get("percent_complete")
	out.append(
		[
			"",
			"Totals",
			_amount(application.get("scheduled_total")),
			_amount(application.get("from_previous_total")),
			_amount(application.get("this_period_total")),
			_amount(application.get("stored_total")),
			_amount(application.get("total_completed_stored")),
			None if pct is None else round(float(pct), 2),
			_amount(application.get("balance_total")),
			_amount(application.get("total_retainage")),
		]
	)
	out += [[], ["Line", "Application for payment", "Amount"]]
	out += [[line, label, _amount(application.get(field))] for line, label, field in SUMMARY]
	if pm.cents(application.get("retainage_released")):
		out.append(
			["", "Retainage released on this application", _amount(application.get("retainage_released"))]
		)
	return out


def filename(application):
	"""``PAY-26-0003 application 3.xlsx``: the document and its number, safe in a download header."""
	name = "".join(c for c in str(application.get("name") or "pay-application") if c.isalnum() or c in "-_")
	return f"{name} application {application.get('application_no') or ''}".strip()
