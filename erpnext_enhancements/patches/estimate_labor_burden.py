"""The labor markup becomes the labor burden, which counts as cost (the operations manager, 2026-12-08).

Until v1.891.0 ``markup_labor`` was a markup on labor: added to the labor cost and counted in the
margin. Now labor takes no markup, and ``labor_burden_pct`` is a cost: an hour costs its labor rate
times (1 + burden %), so the margin shown is after it. This moves each stored labor markup to the burden.

1. **Rate cards.** Where ``markup_labor`` is not 0 and ``labor_burden_pct`` is 0, the value moves and
   ``markup_labor`` becomes 0. ``labor_burden_pct`` is a new Percent column on a normal doctype, so
   MariaDB wrote 0 into every existing row when it was added; 0 is the state of every row this patch
   finds, not a sign that someone chose 0.
2. **Estimates**, the same move, and then the estimate is priced again with the new engine. At the
   same percent the price of every labor line is unchanged to the cent (the burden is the old markup's
   amount, on the same untaxed base), so only the stored cost, burden, markup and margin figures move.
   They are written only when the new total equals the stored total to the cent, with ``db_update``,
   which keeps ``modified``: the record of what was quoted keeps its date, and no hook or Quotation
   runs. An estimate whose total would change (a labor line with its own markup override, which labor
   no longer takes) is left exactly as it is, named in the Error Log, for a person to decide.

Before writing it, on 2026-12-08: production had 0 Estimates and one rate card, every rate 0, so the
patch changes nothing there. The test site had one rate card, every rate 0, and one demo estimate at a
35% labor markup with no labor override; its total stays the same and its cost and margin move.

Post model sync: the new columns must exist. Each step through ``estimating.seed.run``, so it never
raises; safe twice (a moved value leaves ``markup_labor`` at 0, which the next run skips).
"""

import frappe

from erpnext_enhancements.estimating import seed

PATCH = "estimate_labor_burden"


def _move_rate_cards():
	rows = frappe.get_all(
		"Estimate Rate Card",
		fields=["name", "markup_labor", "labor_burden_pct"],
		filters={"markup_labor": ("!=", 0)},
	)
	moved, kept = [], []
	for row in rows:
		if row.labor_burden_pct:
			kept.append(row.name)
			continue
		frappe.db.set_value(
			"Estimate Rate Card",
			row.name,
			{"labor_burden_pct": row.markup_labor, "markup_labor": 0},
			update_modified=False,
		)
		moved.append(f"{row.name} {row.markup_labor}%")
	return f"moved {moved or 'none'}; already had a burden, left alone: {kept or 'none'}"


def _move_estimate(name):
	"""Move one estimate's labor markup and re-store its figures. Returns what happened, in words."""
	doc = frappe.get_doc("Estimate", name)
	if doc.labor_burden_pct:
		return "already had a burden, left alone"
	old_total, old_cost, old_margin = doc.total_amount, doc.total_cost, doc.margin_amount
	doc.labor_burden_pct = doc.markup_labor
	doc.markup_labor = 0
	doc.price()
	if round(float(doc.total_amount or 0), 2) != round(float(old_total or 0), 2):
		frappe.log_error(
			title=f"Estimating: labor burden not moved on {name}",
			message=(
				f"{PATCH}: moving the {doc.labor_burden_pct}% labor markup of {name} to the labor burden would "
				f"change its total from {old_total} to {doc.total_amount}, so nothing on it was changed. A labor "
				"line with its own markup override is the likely cause: labor takes no markup now. Decide the "
				"burden by hand on the estimate (or a new revision), then save it."
			),
		)
		return f"left alone: the total would move from {old_total} to {doc.total_amount}"
	doc.db_update()
	for row in list(doc.lines) + list(doc.phases):
		row.db_update()
	return (
		f"burden {doc.labor_burden_pct}%; total {doc.total_amount} unchanged; cost {old_cost} -> {doc.total_cost}; "
		f"margin {old_margin} -> {doc.margin_amount}"
	)


def _move_estimates():
	names = frappe.get_all("Estimate", filters={"markup_labor": ("!=", 0)}, pluck="name")
	out = []
	for name in names:
		try:
			out.append(f"{name}: {_move_estimate(name)}")
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Estimating: labor burden on {name}", message=frappe.get_traceback())
			out.append(f"{name}: failed, see the Error Log")
		else:
			frappe.db.commit()
	return "; ".join(out) or "no estimate had a labor markup"


def execute():
	for doctype in ("Estimate Rate Card", "Estimate"):
		if not frappe.db.table_exists(doctype) or not frappe.db.has_column(doctype, "labor_burden_pct"):
			return
	seed.run(
		PATCH, "rate cards", _move_rate_cards, "copy Markup: Labor % into Labor Burden % on each rate card"
	)
	seed.run(PATCH, "estimates", _move_estimates, "open each estimate, set Labor Burden %, and save it")
