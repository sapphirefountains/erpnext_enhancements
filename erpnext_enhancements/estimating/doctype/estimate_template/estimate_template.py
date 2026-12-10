# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Estimate Template: a value stream's phases, and the line descriptions suggested in each phase.

Ticking a value stream on an Estimate adds the phases of the enabled template carrying that
``value_stream``, each phase once however many streams list it. The template's lines are no longer
added: they are suggestions the description field offers in their phase, beside the descriptions
already used there (the owner's review, 2026-12-08, replacing the "tick what this job needs" checklist
of concept card 10). The phases are added in the form (``editor.apply_streams``); nothing here is
priced. The templates are seeded insert-only by ``patches/seed_estimate_templates.py`` and
``patches/estimate_value_streams.py``, and are edited in the Desk from then on.

Each line also carries its Fountain Cost Codes activity (``activity_code``, choice C1-B of
``docs/fountain-cost-codes.md``), which a picked suggestion copies onto the estimate line with the cost type,
code and unit. ``patches/estimate_template_activity_codes.py`` coded the seeded lines nobody had edited.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html

from erpnext_enhancements.estimating import estimate_math as em
from erpnext_enhancements.estimating import rules


class EstimateTemplate(Document):
	def validate(self):
		self.refuse_second_stream_template()
		numbers = set()
		for phase in self.phases:
			phase.phase_number = em.phase_number(phase.phase_number)
			if not phase.phase_number:
				frappe.throw(_("Phase row {0} needs a phase number, such as 300.").format(phase.idx))
			if phase.phase_number in numbers:
				frappe.throw(_("Phase {0} is listed twice.").format(phase.phase_number))
			numbers.add(phase.phase_number)
		for line in self.lines:
			line.phase_number = em.phase_number(line.phase_number)
			line.cost_code = rules.normalize_code(line.cost_code)
			activity = rules.normalize_activity(line.get("activity_code"))
			if activity != (line.get("activity_code") or ""):
				line.activity_code = activity
			# 970 Rework is job cost only (choice C10): a template must not suggest it onto an estimate.
			problem = rules.code_problem(line.cost_code) or rules.activity_problem(activity)
			if problem:
				frappe.throw(
					_("Line {0} ({1}): {2}").format(line.idx, escape_html(line.description), problem)
				)
			if numbers and line.phase_number and line.phase_number not in numbers:
				frappe.throw(
					_("Line {0} ({1}) is in phase {2}, which this template does not list.").format(
						line.idx, escape_html(line.description), line.phase_number
					)
				)
			if not numbers and line.phase_number:
				frappe.throw(
					_(
						"Line {0} ({1}) has a phase, but this template has no phases. Use 0 or add the phase."
					).format(line.idx, escape_html(line.description))
				)

	def refuse_second_stream_template(self):
		# One enabled template per value stream: ticking a stream must mean one set of phases.
		if not self.get("value_stream") or self.get("disabled"):
			return
		other = frappe.db.get_value(
			"Estimate Template",
			{"value_stream": self.value_stream, "disabled": 0, "name": ("!=", self.name or "")},
			"name",
		)
		if other:
			frappe.throw(
				_("{0} is already the {1} template. Disable it, or clear its value stream, first.").format(
					escape_html(other), escape_html(self.value_stream)
				)
			)
