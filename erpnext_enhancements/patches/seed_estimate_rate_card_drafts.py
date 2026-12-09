"""DRAFT rates on the one "Standard" Estimate Rate Card (the operations manager and the CEO, 2026-12-09).

The meeting agreed on one rate card, Standard, defaulted on every estimate and hidden from the Estimate
form, with each estimate's rates still editable. It set these as **draft values, not final**: deciding the
final markups is an open action item for the operations manager and the CEO. To change them later, edit
the Standard card in the Desk (Estimate Rate Card > Standard); every new estimate copies it. Editing
:data:`DRAFT_RATES` changes nothing on a site where this patch already ran.

Insert-only, field by field:

* No rate card named Standard: it is made, with these values.
* Standard exists: a value is written only where the field is 0 or blank, so a rate somebody typed is
  never replaced. Production's Standard card was all zeros on 2026-12-09, so all four are written there.
  The test site's card already held these four values, so nothing is written there.
* Standard becomes the default only when no enabled card is the default.

Runs after ``estimate_rate_multipliers``, so a burden typed as a percent is a multiplier by then and is
not overwritten. Cannot raise (``estimating.seed.run``); safe twice.

This repository is public until about 2026-12-17, so these are the only rates in it; the seed of
v1.832.0 kept the card empty for that reason. They are the meeting's working numbers, written down at the
operations manager's request so a fresh estimate prices at something plausible.
"""

import frappe

from erpnext_enhancements.estimating import seed

PATCH = "seed_estimate_rate_card_drafts"
CARD = "Standard"

#: DRAFT values from the 2026-12-09 meeting, not final. The burden is a multiplier: 1.4 = 40% added.
DRAFT_RATES = {
	"labor_rate": 85,
	"labor_burden_factor": 1.4,
	"markup_material": 30,
	"markup_subcontract": 20,
}

NOTE = (
	"Labor cost per hour, labor burden, material and subcontractor markups seeded with DRAFT values from the "
	"2026-12-09 meeting, not final: change them here once the final markups are decided."
)


def _seed():
	if not frappe.db.table_exists("Estimate Rate Card") or not frappe.db.has_column(
		"Estimate Rate Card", "labor_burden_factor"
	):
		return "skipped: no Estimate Rate Card table or no labor_burden_factor column"
	if not frappe.db.exists("Estimate Rate Card", CARD):
		card = frappe.new_doc("Estimate Rate Card")
		card.rate_card_name = CARD
		card.is_default = 0 if _has_default() else 1
		card.update(DRAFT_RATES)
		card.notes = NOTE
		card.insert(ignore_permissions=True)
		return f"created {CARD} with {DRAFT_RATES}"

	stored = frappe.db.get_value("Estimate Rate Card", CARD, ["notes", *DRAFT_RATES], as_dict=True)
	values = {field: value for field, value in DRAFT_RATES.items() if not stored.get(field)}
	if values:
		values["notes"] = "\n\n".join(n for n in (stored.get("notes"), NOTE) if n)
	if not _has_default():
		values["is_default"] = 1
	if not values:
		return "nothing to fill: every draft rate is already set"
	frappe.db.set_value("Estimate Rate Card", CARD, values)
	return f"filled {values}"


def _has_default():
	return bool(frappe.db.exists("Estimate Rate Card", {"is_default": 1, "disabled": 0}))


def execute():
	seed.run(
		PATCH,
		"Standard rate card draft rates",
		_seed,
		f"on the Estimate Rate Card {CARD}, type the labor cost per hour, labor burden multiplier and the "
		"material and subcontractor markups, and tick Default",
	)
