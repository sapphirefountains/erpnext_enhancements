# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimate Budget by Activity: one estimate's lines by Fountain Cost Codes activity and cost type.

Section 0.2 of ``docs/fountain-cost-codes.md`` (choice C1-B). Each row is an activity and cost type, its
combined code (``600-E``, computed, never stored: D3), the phases its lines sit in, and its cost and
price. Lines with no activity come last as "Not coded" (counted, never refused: D4). This is the budget
side of job cost; the actual side waits until purchases and timesheets carry the code.

The rows are :func:`erpnext_enhancements.estimating.rules.activity_budget_rows` (no frappe), in whole
cents, with the report's own total row: frappe's would average the percent column.

**Cost is read only for a person who may read it.** ``cost_amount`` is at permlevel 1 on the Estimate
(the 2026-09-21 rule). A Script Report runs server-side, where field-level read checks do not reach, so
the report asks ``has_permlevel_access_to`` on the estimate itself and, without it, never reads the field
and shows no Cost column. Today the four roles that open an Estimate all read permlevel 1; the check is
for the day sales or project roles are given read, and for a person an estimate is shared with.
"""

import frappe
from frappe import _
from frappe.utils import escape_html

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import rules

#: Every one at permlevel 0 (``tests/test_estimating_rules.py`` holds it).
LINE_FIELDS = ("activity_code", "cost_type", "phase_number", "amount", "needs_cost", "by_others")
#: Permlevel 1: read only behind ``has_permlevel_access_to``.
COST_FIELDS = ("cost_amount",)
#: Any permlevel 1 field of the Estimate: the check asks about the level, not this field.
COST_PROBE = "total_cost"


def execute(filters=None):
	filters = filters or {}
	if not filters.get("estimate"):
		return columns(False), []
	doc = frappe.get_doc("Estimate", filters.get("estimate"))
	doc.check_permission("read")
	with_cost = bool(doc.has_permlevel_access_to(COST_PROBE))
	fields = LINE_FIELDS + (COST_FIELDS if with_cost else ())
	lines = [{f: row.get(f) for f in fields} for row in doc.get("lines") or []]
	labels = {
		em.phase_number(p.get("phase_number")): p.get("label")
		for p in doc.get("phases") or []
		if p.get("label")
	}
	rows, total = rules.activity_budget_rows(lines, labels)
	if not with_cost:
		for row in rows:
			row.pop("cost_amount", None)
	data = [*rows, {k: v for k, v in total.items() if with_cost or k != "cost_amount"}] if rows else []
	return columns(with_cost), data, message(rows, total, with_cost)


def message(rows, total, with_cost):
	notes = []
	uncoded = sum(r["line_count"] for r in rows if not r["activity"])
	if uncoded:
		notes.append(
			_(
				"{0} of {1} lines have no activity code yet. Pick one on each line in the estimate's editor."
			).format(uncoded, total["line_count"])
		)
	if not with_cost:
		notes.append(_("Cost is not shown: it needs cost access on the Estimate."))
	return "".join(f"<p>{escape_html(n)}</p>" for n in notes) or None


def columns(with_cost):
	cols = [
		{"fieldname": "activity_title", "label": _("Activity"), "fieldtype": "Data", "width": 280},
		{"fieldname": "code", "label": _("Code"), "fieldtype": "Data", "width": 80},
		{"fieldname": "cost_type_text", "label": _("Cost Type"), "fieldtype": "Data", "width": 130},
		{"fieldname": "phases", "label": _("Phases"), "fieldtype": "Data", "width": 280},
		{"fieldname": "line_count", "label": _("Lines"), "fieldtype": "Int", "width": 70},
		{"fieldname": "missing_cost", "label": _("Lines Missing Cost"), "fieldtype": "Int", "width": 100},
	]
	if with_cost:
		cols.append({"fieldname": "cost_amount", "label": _("Cost"), "fieldtype": "Currency", "width": 130})
	cols += [
		{"fieldname": "amount", "label": _("Price"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "share", "label": _("% of Price"), "fieldtype": "Percent", "width": 90},
	]
	return cols
