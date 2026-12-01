# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimated Cost at Completion: a job's EAC for percent-complete accounting, one per project.

Frappe derives this controller's class name by stripping spaces, without title-casing, so it is
``EstimatedCostatCompletion`` with a lower-case "at" (CLAUDE.md: a controller Frappe cannot import is
force-deleted by ``bench migrate``).

On every save: the budget figure is worked out again from the project's budget lines
(:func:`wip_math.budget_eac`), the EAC in force is the revised figure or that budget figure, and a
change between the two, or of the revised figure, is a **revision**: it needs a note, and it appends a
row with the old figure, the new one, who and when. The rows are the server's: whatever the browser
sends for the table is replaced by the stored rows plus the new one, so history cannot be edited or
dropped from the form.

Why a doctype of its own rather than a field on the Project or the Schedule of Values: the Schedule of
Values goes to the customer and carries no cost field by design, and a Project's payload reaches
every desk user (its permlevel 1 is Desk User's, 2 the labor forecast's with HR Manager, 3 the money
totals' with Accounts Manager): none of those levels is the cost wall. A doctype only the four cost
roles keep, and Accounts Manager reads for the WIP Schedule, keeps the EAC out of every Project and every
schedule payload.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, now_datetime

from erpnext_enhancements.estimating import pay_app_math as pm
from erpnext_enhancements.estimating import wip_math


class EstimatedCostatCompletion(Document):
	def validate(self):
		self.schedule_of_values = frappe.db.get_value("Schedule of Values", {"project": self.project}, "name")
		lines = frappe.get_all(
			"Project Budget Line",
			filters={"parenttype": "Project", "parentfield": "custom_budget_lines", "parent": self.project},
			fields=["budgeted_amount", "committed_amount", "actual_amount"],
			limit_page_length=0,
		)
		budget = wip_math.budget_eac(lines)
		self.budget_eac = pm.dollars(budget)

		before = None if self.is_new() else self.get_doc_before_save()
		stored_rows = list(before.get("revisions") or []) if before else []
		row, refusal = wip_math.revision_for(
			{"use_revised": before.get("use_revised"), "revised_eac": before.get("revised_eac")}
			if before
			else None,
			{"use_revised": self.use_revised, "revised_eac": self.revised_eac},
			self.revision_note,
			budget,
		)
		if refusal:
			frappe.throw(_(refusal))
		self.set("revisions", stored_rows)
		if row:
			now = now_datetime()
			# The day the revision counts from: a revision made on December 3 for November names November's
			# last day, or it would never reach the November close (wip_math.eac_in_force).
			effective = getdate(self.effective_on) if self.effective_on else now.date()
			self.append(
				"revisions",
				{**row, "effective_on": effective, "changed_on": now, "changed_by": frappe.session.user},
			)
			self.revised_by = frappe.session.user
			self.revised_on = now
			self.revision_note = None
		self.effective_on = None
		if not self.use_revised:
			self.revised_eac = 0
		self.eac_source, cents = wip_math.eac_state(self.use_revised, self.revised_eac, budget)
		self.eac = pm.dollars(cents)
