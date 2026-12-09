# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimate Rate Card: the company's estimating rates (D15 level one: rate card -> estimate -> phase -> line).

An Estimate copies these when it is made and never reads them again, so editing a card changes
future estimates only. Finance owns the numbers in the Desk (the operations manager, 2026-09-21). Since
the 2026-12-09 meeting there is one card, "Standard", defaulted on every estimate and hidden from the
Estimate form; ``patches/seed_estimate_rate_card_drafts.py`` fills its empty rates with DRAFT values,
pending the final markups. The labor burden and insurance are multipliers (1.40 = 40% added).
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.estimating import estimate_math as em

PERCENT_FIELDS = (
	"tax_pct",
	"markup_material",
	"markup_equipment",
	"markup_subcontract",
	"markup_expense",
	"contingency_pct",
	"fee_pct",
	"commission_pct",
)


class EstimateRateCard(Document):
	def validate(self):
		for field in PERCENT_FIELDS:
			value = self.get(field) or 0
			if value < 0 or value > 1000:
				frappe.throw(_("{0}: {1}% is not a usable rate.").format(self.meta.get_label(field), value))
		for field in em.FACTOR_FIELDS:
			if not em.factor_ok(self.get(field)):
				frappe.throw(
					_(
						"{0}: {1} is not a usable multiplier. Type 1.40 for 40% added; 1 or blank means none."
					).format(self.meta.get_label(field), self.get(field))
				)
		if (self.labor_rate or 0) < 0:
			frappe.throw(_("The labor cost per hour cannot be negative."))
		if self.is_default and self.disabled:
			frappe.throw(_("A disabled rate card cannot be the default."))

	def on_update(self):
		# One default: the newest one ticked wins, and the others are unticked quietly.
		if self.is_default:
			for other in frappe.get_all(
				"Estimate Rate Card", filters={"is_default": 1, "name": ["!=", self.name]}, pluck="name"
			):
				frappe.db.set_value("Estimate Rate Card", other, "is_default", 0)
