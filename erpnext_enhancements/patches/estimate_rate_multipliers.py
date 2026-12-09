"""The labor burden and insurance become multipliers (the operations manager and the CEO, 2026-12-09).

Until v1.895.0 both were percents: ``labor_burden_pct`` 35 meant an hour costs 1.35 times its labor
rate, and ``insurance_pct`` 2 meant 2% of the cost of work. Now they are typed as multipliers in
``labor_burden_factor`` and ``insurance_factor`` (1.35, 1.02), and the percent fields are hidden, never
dropped. A line's or phase's ``insurance_override`` is a multiplier as well. This fills the new fields.

The conversion is ``multiplier = 1 + percent / 100``, the one that keeps every price the same, with one
exception on rate cards (below). The operations manager confirmed it on 2026-12-09, with the data this
docstring describes, together with the insurance band of 1.25 and converting the test site's demo estimate.

1. **Rate cards.** A percent field holding a value inside the multiplier's band, above 1 (burden up to 3,
   insurance up to 1.25: ``estimate_math.FACTOR_BANDS``), is taken as a multiplier somebody already typed
   there and copied as it is: the test site's Standard card held multipliers typed into both percent
   fields. Any other non-zero value is a percent and converts, so an insurance of 2 becomes 1.02, never
   2.0 (100%), and a 1 is 1%. A 0 is left as 0 on the new field (none): the rates are typed on the card
   by hand, never by a patch, since this repository is public. A card whose multiplier is already set
   is left alone. **The misread that remains**: a true percent from just above 1 to the band's top (an
   insurance of 1.2 meaning 1.2%) is taken as a multiplier (20%). Neither site held one on 2026-12-09.
2. **Estimates**: every non-zero percent converts by ``1 + percent / 100``, and the estimate is priced
   again. The figures are written only when every line's amount, every phase's amount and the total equal
   the stored ones to the cent, with ``db_update``, which keeps ``modified``, and an Info comment says what
   moved. Anything else is left exactly as it is and named in the Error Log. An estimate whose multipliers
   are already set is skipped.
3. **Insurance overrides** on an estimate's lines and phases convert the same way ("3" -> "1.03"), inside
   step 2, so they are priced with the rest. Only on the first run: once the estimates step has finished,
   it records :data:`MARKER` (a site default), and from then on every override is a multiplier typed by
   the new code, so no run converts one again, not even on an estimate made after the deploy whose
   insurance multiplier is blank. Until then, an estimate whose insurance multiplier is set, or that
   already carries this patch's comment (a run that died halfway), keeps its overrides as they are. An
   estimate that is left alone has its overrides named in the Error Log, since its next save would read a
   "2" as x2 or refuse a "0" or a "3".
4. **A converted value the controller would refuse** (insurance above 25% -> above 1.25, a burden above
   200% -> above 3) is never written: the card or estimate is left exactly as it is and named in the
   Error Log, since it could not be saved afterwards.

Before writing it, on 2026-12-09 (read-only SELECTs): production had no Estimate and one rate card,
Standard, every rate 0, so this changes nothing there. The test site had the Standard card with both
percent fields holding values inside the bands (kept as multipliers), and one demo estimate, EST-26-0001,
at burden 35% and insurance 2% with no insurance override (to 1.35 and 1.02; its total stays 72,739.48).

**EST-26-0001 is a protected demo record on the test site**, and the operations manager approved
converting it (2026-12-09): 35 -> 1.35, 2 -> 1.02, its stored figures re-stored unchanged under the
to-the-cent check, an Info comment added. :data:`LEAVE_ALONE` stays as the way to exempt an estimate.
Note what exempting one means: its stored figures stay as they are, but the engine reads only the
multipliers now, so its next save would price it with no burden and no insurance and its total would drop.

Post model sync: the new columns must exist. Each step through ``estimating.seed.run``, so it never
raises. A second run writes nothing that has already been written: a filled multiplier is skipped, and
overrides convert only before :data:`MARKER` is set.
"""

import frappe

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import seed

PATCH = "estimate_rate_multipliers"
PAIRS = (("labor_burden_pct", "labor_burden_factor"), ("insurance_pct", "insurance_factor"))
WORDS = {"labor_burden_pct": "labor burden", "insurance_pct": "insurance"}

#: Estimates this patch must not touch, by name. Empty: the operations manager approved converting the test
#: site's demo estimate, EST-26-0001, on 2026-12-09. Kept, with its Error Log path, for any estimate that must
#: be exempted later. See the module docstring.
LEAVE_ALONE = ()

#: Site default set once the estimates step has run: from then on, insurance overrides are multipliers.
MARKER = "estimate_rate_multipliers_overrides_done"


def card_factor(pct, field="labor_burden_factor"):
	"""A rate card's stored percent as the multiplier ``field``: 0 stays 0 (none); a value above 1 and
	inside the field's band is one already (burden 1.5, insurance 1.05); anything else is 1 + pct/100."""
	pct = float(pct or 0)
	if not pct:
		return 0.0
	low, high, _example = em.factor_band(field)
	if low < pct <= high:
		return pct
	return em.pct_factor(pct)


def estimate_factor(pct):
	"""An estimate's stored percent as the multiplier that prices the same: 0 stays 0, else 1 + pct/100."""
	pct = float(pct or 0)
	return em.pct_factor(pct) if pct else 0.0


def override_factor(raw):
	"""A stored insurance override ("3", "3%") as a multiplier string ("1.03"); blank stays blank."""
	value = em.parse_rate(raw)
	if value is None:
		return ""
	return em.shown(em.pct_factor(value))  # every digit: "2.0625" -> "1.020625", never :g's "1.02062"


def _out_of_band(values):
	"""The converted values the controller would refuse, in words, so nothing is written that cannot be saved."""
	return [
		f"{WORDS[old]} {em.shown(values[new])} ({em.factor_problem(new, values[new])})"
		for old, new in PAIRS
		if new in values and em.factor_problem(new, values[new])
	]


def _convert_cards():
	fields = ["name"] + [f for pair in PAIRS for f in pair]
	out, refused = [], []
	for row in frappe.get_all("Estimate Rate Card", fields=fields):
		values = {}
		for old, new in PAIRS:
			if row.get(new) or not row.get(old):
				continue
			values[new] = card_factor(row.get(old), new)
		bad = _out_of_band(values)
		if bad:
			frappe.log_error(
				title=f"Estimating: rate multipliers not set on rate card {row.name}",
				message=f"{PATCH}: rate card {row.name} would get {'; '.join(bad)}, which it could not be saved "
				"with, so nothing on it was changed. Type its Labor Burden Multiplier and Insurance Multiplier "
				"by hand.",
			)
			refused.append(row.name)
			continue
		if values:
			frappe.db.set_value("Estimate Rate Card", row.name, values, update_modified=False)
			out.append(f"{row.name} {values}")
	return f"converted {out or 'none'}" + (f"; left alone, outside the band: {refused}" if refused else "")


def _amounts(doc):
	"""Every amount a customer could see, to the cent: each line's and each phase's, then the total."""
	lines = [(row.name or row.idx, round(float(row.amount or 0), 2)) for row in doc.lines]
	phases = [(row.phase_number, round(float(row.amount or 0), 2)) for row in doc.phases]
	return lines, phases, round(float(doc.total_amount or 0), 2)


def _override_rows(doc):
	"""Each line and phase with an insurance override, as (``Line 2`` or ``Phase 300``, row, stored value)."""
	labelled = [(f"Line {row.idx}", row) for row in doc.lines]
	labelled += [(f"Phase {row.get('phase_number')}", row) for row in doc.phases]
	return [
		(label, row, str(row.get("insurance_override")).strip())
		for label, row in labelled
		if str(row.get("insurance_override") or "").strip()
	]


def _overrides(doc):
	"""Each insurance override on the estimate as stored, in words: ``Line 2 "3"``."""
	return [f'{label} "{raw}"' for label, _row, raw in _override_rows(doc)]


def _by_hand(doc):
	listed = _overrides(doc)
	return (
		f" Its insurance overrides, still percents, need retyping as multipliers (2 -> 1.02): {', '.join(listed)}."
		if listed
		else ""
	)


def _overrides_done():
	"""Whether the estimates step has finished once on this site (see :data:`MARKER`)."""
	return bool(frappe.db.get_global(MARKER))


def _already_ran(name):
	return bool(
		frappe.db.exists(
			"Comment",
			{
				"reference_doctype": "Estimate",
				"reference_name": name,
				"content": ("like", f"%{PATCH} patch%"),
			},
		)
	)


def _convert_estimate(name, said=None):
	"""Fill one estimate's multipliers and re-store its figures. Returns what happened, in words.

	``said["listed"]`` gets its overrides as stored, before any is converted, for the caller's Error Log
	should this raise."""
	doc = frappe.get_doc("Estimate", name)
	# Overrides convert in the same pass as the insurance multiplier, and only once (reviews of A4).
	overrides_done = _overrides_done() or bool(doc.get("insurance_factor")) or _already_ran(name)
	listed = "" if overrides_done else _by_hand(doc)  # as stored, before they are converted below
	if said is not None:
		said["listed"] = listed
	values = {new: estimate_factor(doc.get(old)) for old, new in PAIRS if not doc.get(new) and doc.get(old)}
	bad = _out_of_band(values)
	overrides = [] if overrides_done else _override_rows(doc)
	for label, _row, raw in overrides:
		problem = em.factor_problem("insurance_override", override_factor(raw))
		if problem:
			bad.append(f"{label} insurance override {raw} -> {override_factor(raw)} ({problem})")
	if bad:
		frappe.log_error(
			title=f"Estimating: rate multipliers not set on {name}",
			message=f"{PATCH}: {name} would get {'; '.join(bad)}, which it could not be saved with, so nothing "
			f"on it was changed. Set its multipliers by hand on the estimate (or a new revision).{listed}",
		)
		return "left alone: a multiplier would be outside its band"
	moved = []
	for old, new in PAIRS:
		if new in values:
			doc.set(new, values[new])
			moved.append(f"{WORDS[old]} {em.shown(doc.get(old))}% -> {em.shown(doc.get(new))}")
	for label, row, raw in overrides:
		row.insurance_override = override_factor(raw)
		moved.append(f"{label} insurance override {raw} -> {row.insurance_override}")
	if not moved:
		return "nothing to convert"
	before = _amounts(doc)
	doc.price()
	if _amounts(doc) != before:
		frappe.log_error(
			title=f"Estimating: rate multipliers not set on {name}",
			message=(
				f"{PATCH}: converting {name} ({'; '.join(moved)}) would change a line, a phase or the total "
				f"(total {before[2]} -> {doc.total_amount}), so nothing on it was changed. Set Labor Burden "
				"Multiplier and Insurance Multiplier by hand on the estimate (or a new revision), then save it."
				f"{listed}"
			),
		)
		return f"left alone: an amount would move (total {before[2]} -> {doc.total_amount})"
	doc.db_update()
	for row in list(doc.lines) + list(doc.phases):
		row.db_update()
	doc.add_comment(
		"Info",
		f"The labor burden and insurance are multipliers now: {'; '.join(moved)}, by the {PATCH} patch "
		f"(v1.895.0). The total, {doc.total_amount}, and every line's price are unchanged.",
	)
	return f"{'; '.join(moved)}; total {doc.total_amount} unchanged"


def _estimate_names():
	names = set()
	for old, _new in PAIRS:
		names.update(frappe.get_all("Estimate", filters={old: ("!=", 0)}, pluck="name"))
	if _overrides_done():
		return sorted(
			names
		)  # every override is a multiplier now: an estimate made since has nothing to convert
	for child in ("Estimate Line", "Estimate Phase"):
		names.update(
			frappe.get_all(
				child,
				filters={"parenttype": "Estimate", "insurance_override": ("is", "set")},
				pluck="parent",
			)
		)
	return sorted(names)


def _convert_estimates():
	out = []
	for name in _estimate_names():
		if name in LEAVE_ALONE:
			frappe.log_error(
				title=f"Estimating: rate multipliers not set on {name}",
				message=f"{PATCH}: {name} is in LEAVE_ALONE, so nothing on it was changed. Its next save prices "
				"it from Labor Burden Multiplier and Insurance Multiplier, which are blank."
				f"{_listed_by_name(name)}",
			)
			frappe.db.commit()
			out.append(f"{name}: left alone (LEAVE_ALONE)")
			continue
		said = {}
		try:
			out.append(f"{name}: {_convert_estimate(name, said)}")
		except Exception:
			frappe.db.rollback()
			if "listed" in said:
				listed = said["listed"]
			else:
				# It could not even be read, so nothing on it was looked at; once the marker is set no later
				# run converts its overrides, so it is named here for doing by hand (re-review of A4).
				listed = (
					f" {name} could not be read, so its labor burden, insurance and any insurance overrides "
					"were not converted. Set its multipliers by hand, and retype each insurance override as a "
					"multiplier (2 -> 1.02)."
				)
			frappe.log_error(
				title=f"Estimating: rate multipliers on {name}",
				message=f"{frappe.get_traceback()}{listed}",
			)
			# Committed at once, or the next estimate's rollback would take the Error Log with it.
			frappe.db.commit()
			out.append(f"{name}: failed, see the Error Log")
		else:
			frappe.db.commit()
	if not _overrides_done():
		frappe.db.set_global(MARKER, "v1.895.0")
		frappe.db.commit()
	return "; ".join(out) or "no estimate had a burden, an insurance rate or an insurance override"


def _listed_by_name(name):
	"""The overrides still to retype on a LEAVE_ALONE estimate; "" when none are left to convert or it cannot
	be read."""
	try:
		if _overrides_done() or _already_ran(name):
			return ""
		doc = frappe.get_doc("Estimate", name)
		return "" if doc.get("insurance_factor") else _by_hand(doc)
	except Exception:
		return ""


def execute():
	for doctype in ("Estimate Rate Card", "Estimate"):
		if not frappe.db.table_exists(doctype) or not frappe.db.has_column(doctype, "labor_burden_factor"):
			return
	seed.run(
		PATCH,
		"rate cards",
		_convert_cards,
		"type Labor Burden Multiplier and Insurance Multiplier on each rate card (1.50 = 50% added)",
	)
	seed.run(
		PATCH,
		"estimates",
		_convert_estimates,
		"open each estimate, set Labor Burden Multiplier and Insurance Multiplier, and save it",
	)
