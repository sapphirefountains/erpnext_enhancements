# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""WIP Schedule: percent-complete (cost-to-cost) figures for every contracted job, as of a date.

One row per Locked or Closed Schedule of Values: contract sum to date, EAC, cost to date, percent
complete, earned revenue, billed to date, over-billing, under-billing and projected margin. Above the
rows, the **coverage line** says how much of the cost picture is missing, in dollars and hours, so a
low cost to date is never read as "nothing spent".

The data is :func:`erpnext_enhancements.estimating.wip_schedule.build_rows` and the arithmetic is
:mod:`erpnext_enhancements.estimating.wip_math`. It shows earned revenue and projected margin, so it
admits only the revenue roles (``kpi_dashboards.money.REVENUE_ROLES``, the operations manager 2026-11-19 and 11-27):
**Accounts Manager and System Manager**. Both read the Schedule of Values and the Pay Application,
and both may report on the reference doctype, Estimated Cost at Completion. Finance Team, Executive
Team and Estimator keep the EAC itself but do not get this report. Anyone else who reaches it (a
role added to the report by hand in the Desk) gets **no rows at all**, not rows with the revenue
columns blanked: contract, EAC and percent complete together give earned revenue and margin away.

**Total row is the report's own**, from cents: frappe's would average the Percent columns.
"""

import frappe
from frappe import _
from frappe.utils import escape_html, getdate, nowdate

from erpnext_enhancements.estimating import wip_math, wip_schedule
from erpnext_enhancements.kpi_dashboards import money


def execute(filters=None):
	if not money.can_see_revenue():
		return columns(), [], f"<p>{escape_html(NO_ACCESS)}</p>"
	filters = frappe._dict(filters or {})
	as_of = getdate(filters.get("as_of") or nowdate())
	rows, summary = wip_schedule.build_rows(
		as_of=as_of, company=filters.get("company"), project=filters.get("project")
	)
	data = [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]
	if data:
		data.append(wip_math.total_row(rows))
	message = f"<p><b>{escape_html(_('Coverage'))}:</b> {escape_html(summary['text'])}</p>"
	return columns(), data, message


NO_ACCESS = (
	"The WIP Schedule shows earned revenue and projected margin, so only Accounts Manager and System"
	" Manager may run it."
)


def columns():
	def money(fieldname, label, width=125):
		return {"fieldname": fieldname, "label": _(label), "fieldtype": "Currency", "width": width}

	return [
		{
			"fieldname": "project",
			"label": _("Project"),
			"fieldtype": "Link",
			"options": "Project",
			"width": 130,
		},
		{
			"fieldname": "schedule_of_values",
			"label": _("Schedule of Values"),
			"fieldtype": "Link",
			"options": "Schedule of Values",
			"width": 140,
		},
		{
			"fieldname": "customer",
			"label": _("Account"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 150,
		},
		money("contract_sum", "Contract Sum to Date", 140),
		money("eac", "EAC"),
		{"fieldname": "eac_source", "label": _("EAC Basis"), "fieldtype": "Data", "width": 85},
		money("cost_to_date", "Cost to Date"),
		{"fieldname": "percent_complete", "label": _("% Complete"), "fieldtype": "Percent", "width": 95},
		money("earned_revenue", "Earned Revenue"),
		money("billed_to_date", "Billed to Date"),
		money("over_billing", "Over-billed"),
		money("under_billing", "Under-billed"),
		money("projected_margin", "Projected Margin"),
		{"fieldname": "projected_margin_pct", "label": _("Margin %"), "fieldtype": "Percent", "width": 85},
		{"fieldname": "coverage", "label": _("Cost Coverage"), "fieldtype": "Data", "width": 120},
		{"fieldname": "notes", "label": _("Notes"), "fieldtype": "Small Text", "width": 320},
	]
