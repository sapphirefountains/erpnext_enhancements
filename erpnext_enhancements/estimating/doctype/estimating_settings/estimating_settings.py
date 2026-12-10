# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimating Settings: the custom-line review switches (the 2026-12-10 meeting).

A new Single with every field new and every default "off", so no site has a stored row to backfill:
an unsaved Single reads both switches as 0, which is exactly the shipped state. Nothing writes one
field of it from code (the inverse Singles trap); only this form does, and the Estimate reads it with
``get_single_value`` (:func:`review_switches`).
"""

import frappe
from frappe.model.document import Document

SETTINGS = "Estimating Settings"


class EstimatingSettings(Document):
	def validate(self):
		# The notice belongs to the review: with the review off there is nothing to tell anyone about.
		if not self.custom_line_review:
			self.custom_line_notice = 0


def review_switches():
	"""``(review_on, notice_on)``. Both off when the settings cannot be read: a fresh install mid-migrate,
	before this doctype is synced, still saves estimates."""
	try:
		review = bool(frappe.db.get_single_value(SETTINGS, "custom_line_review"))
		notice = review and bool(frappe.db.get_single_value(SETTINGS, "custom_line_notice"))
	except Exception:
		return False, False
	return review, notice
