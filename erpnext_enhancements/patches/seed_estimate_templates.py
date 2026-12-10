"""Seed the Estimate Templates by job kind (v1.832.0, estimating milestone 1).

Four templates from ``estimating/data/estimate_templates.json``: Design-Build (phase 100 holds the
design stages 110 to 140), Build, Event (no phases) and Custom Panel (no rough-in). The test the operations manager set
for 2026-11-23 needs the first, third and fourth; Build is the design-build template without design.

Insert-only, keyed on the template name: a template somebody has edited in the Desk is never
overwritten, and a deleted one is not brought back by a later migrate of this patch (patches run
once). No prices are seeded; the file's lines are a checklist with placeholder quantities.

Each template is its own step in ``estimating.seed.run``, so one that fails is an Error Log row and
the others still land; the patch never raises.
"""

import json
import os

import frappe

from erpnext_enhancements.estimating import seed


def load():
	path = os.path.join(
		frappe.get_app_path("erpnext_enhancements"), "estimating", "data", "estimate_templates.json"
	)
	with open(path) as fh:
		return json.load(fh)["templates"]


def _template(spec):
	if frappe.db.exists("Estimate Template", spec["template_name"]):
		return "already there"
	doc = frappe.new_doc("Estimate Template")
	doc.template_name = spec["template_name"]
	doc.job_kind = spec["job_kind"]
	if spec.get("value_stream") and doc.meta.has_field("value_stream"):
		doc.value_stream = spec["value_stream"]
	doc.description = spec.get("description")
	for number, label, scope in spec["phases"]:
		doc.append("phases", {"phase_number": number, "label": label, "scope_text": scope})
	for number, include, description, cost_type, code, uom, *rest in spec["lines"]:
		doc.append(
			"lines",
			{
				"phase_number": number,
				"include": include,
				"description": description,
				"cost_type": cost_type,
				"cost_code": code,
				# The Fountain Cost Codes activity, the seed's seventh value (v1.901.0, choice C1-B).
				"activity_code": rest[0] if rest else "",
				"qty": 1,
				"uom": uom,
			},
		)
	doc.insert(ignore_permissions=True)
	return "created"


def execute():
	if not frappe.db.table_exists("Estimate Template"):
		return
	try:
		specs = load()
	except Exception:
		frappe.log_error(title="Estimating seed: templates", message=frappe.get_traceback())
		return
	for spec in specs:
		seed.run(
			"seed_estimate_templates",
			f"template {spec['template_name']}",
			lambda spec=spec: _template(spec),
			"make the template in the Desk from estimating/data/estimate_templates.json.",
		)
