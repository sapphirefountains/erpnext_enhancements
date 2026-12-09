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
   They are written only when every line's amount, every phase's amount and the total equal the stored
   ones to the cent, with ``db_update``, which keeps ``modified``: the record of what was quoted keeps
   its date, and no hook or Quotation runs. Each estimate moved gets an Info comment saying what moved,
   since ``db_update`` writes no Version. Anything else is left exactly as it is and named in the Error
   Log, for a person to decide.
3. **A labor line with its own markup override** is looked for on every estimate, whatever its labor
   markup: that percent was in its price, labor takes no markup now, and the next save would drop it
   and store a lower price with nothing said. Such an estimate is left alone and named in the Error Log.

Before writing it, on 2026-12-08: production had 0 Estimates and one rate card, every rate 0, so the
patch changes nothing there. The test site had one rate card, every rate 0, and one demo estimate at a
35% labor markup with no labor override; its total stays the same and its cost and margin move.

Since v1.895.0 the engine prices the burden from ``labor_burden_factor`` (a multiplier), so a moved
estimate gets that field as well (35% -> 1.35); ``estimate_rate_multipliers`` then finds it set and
skips it. On production and the test site this patch had already run by then.

Post model sync: the new columns must exist. Each step through ``estimating.seed.run``, so it never
raises; safe twice (a moved value leaves ``markup_labor`` at 0, which the next run skips).
"""

import frappe

from erpnext_enhancements.estimating import estimate_math as em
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


def _labor_overrides(doc):
	return [
		row for row in doc.lines if row.cost_type == "Labor" and str(row.get("markup_override") or "").strip()
	]


def _amounts(doc):
	"""Every amount a customer could see, to the cent: each line's and each phase's, then the total."""
	lines = [(row.name or row.idx, round(float(row.amount or 0), 2)) for row in doc.lines]
	phases = [(row.phase_number, round(float(row.amount or 0), 2)) for row in doc.phases]
	return lines, phases, round(float(doc.total_amount or 0), 2)


def _move_estimate(name):
	"""Move one estimate's labor markup and re-store its figures. Returns what happened, in words."""
	doc = frappe.get_doc("Estimate", name)
	overrides = _labor_overrides(doc)
	if overrides:
		listed = ", ".join(f"line {row.idx} ({row.markup_override}%)" for row in overrides)
		frappe.log_error(
			title=f"Estimating: labor markup override on {name}",
			message=(
				f"{PATCH}: {name} has labor lines with their own markup: {listed}. Labor takes no markup now, so "
				"the next save of this estimate drops that markup and stores a lower price. Nothing on it was "
				"changed. Decide the labor burden (and whether the price should drop) on the estimate or a new "
				"revision, then save it."
			),
		)
		return f"left alone: labor markup override on {listed}"
	if not doc.markup_labor:
		return "no labor markup to move"
	if doc.labor_burden_pct:
		return "already had a burden, left alone"
	before = _amounts(doc)
	old_total, old_cost, old_margin = doc.total_amount, doc.total_cost, doc.margin_amount
	moved = doc.markup_labor
	doc.labor_burden_pct = moved
	doc.labor_burden_factor = em.pct_factor(moved)  # what the engine reads since v1.895.0
	doc.markup_labor = 0
	doc.price()
	if _amounts(doc) != before:
		frappe.log_error(
			title=f"Estimating: labor burden not moved on {name}",
			message=(
				f"{PATCH}: moving the {moved}% labor markup of {name} to the labor burden would change a line, a "
				f"phase or the total (total {old_total} -> {doc.total_amount}), so nothing on it was changed. "
				"Decide the burden by hand on the estimate (or a new revision), then save it."
			),
		)
		return f"left alone: an amount would move (total {old_total} -> {doc.total_amount})"
	doc.db_update()
	for row in list(doc.lines) + list(doc.phases):
		row.db_update()
	doc.add_comment(
		"Info",
		f"Labor markup {moved}% moved to Labor Burden {moved}% by the {PATCH} patch (v1.891.0): labor burden "
		f"now counts as cost and labor takes no markup. The total, {doc.total_amount}, and every line's price "
		f"are unchanged; total cost {old_cost} -> {doc.total_cost}, margin {old_margin} -> {doc.margin_amount}.",
	)
	return (
		f"burden {moved}%; total {doc.total_amount} unchanged; cost {old_cost} -> {doc.total_cost}; "
		f"margin {old_margin} -> {doc.margin_amount}"
	)


def _move_estimates():
	names = set(frappe.get_all("Estimate", filters={"markup_labor": ("!=", 0)}, pluck="name"))
	names.update(
		frappe.get_all(
			"Estimate Line",
			filters={"parenttype": "Estimate", "cost_type": "Labor", "markup_override": ("is", "set")},
			pluck="parent",
		)
	)
	out = []
	for name in sorted(names):
		try:
			out.append(f"{name}: {_move_estimate(name)}")
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Estimating: labor burden on {name}", message=frappe.get_traceback())
			# Committed at once, or the next estimate's rollback would take the Error Log with it.
			frappe.db.commit()
			out.append(f"{name}: failed, see the Error Log")
		else:
			frappe.db.commit()
	return "; ".join(out) or "no estimate had a labor markup or a labor markup override"


def execute():
	for doctype in ("Estimate Rate Card", "Estimate"):
		if not frappe.db.table_exists(doctype) or not frappe.db.has_column(doctype, "labor_burden_pct"):
			return
	seed.run(
		PATCH, "rate cards", _move_rate_cards, "copy Markup: Labor % into Labor Burden % on each rate card"
	)
	seed.run(PATCH, "estimates", _move_estimates, "open each estimate, set Labor Burden %, and save it")
