"""Move the seeded Estimate Templates to the activity codes (v1.901.0, choice C12).

The phases of an estimate are now the activity codes of the Fountain Cost Codes list (050 General
Conditions to 950 Punch List & Closeout; ``docs/fountain-cost-codes.md``), and
``estimating/data/estimate_templates.json`` says so. The seed patches are insert-only, so a site seeded
before this change keeps the old phases (100 Design and planning to 700 Features and finishes) until
something rewrites them. This patch is that rewrite, and it is careful about it:

* **Only a template still exactly as it was seeded is rewritten.** Each one is compared with its copy in
  ``estimating/data/estimate_templates_before_activity_codes.json``, a frozen copy of the seed before this
  change: description, every phase (number, label, scope) and every line (phase, description, cost type,
  code, unit, a quantity of 1, no unit cost, no basis), in order. One difference, and the template has
  been edited in the Desk: it is left alone, named in the migrate output, and given a comment saying its
  phases are still on the old numbers and how to move them.
* **A template already on the new phases is left alone too**, which is what a site installed from this
  version on has (the seed inserted the new templates). A second run moves nothing more; it only notes
  an edited template again.
* **Only the phases, lines and description change.** The name, job kind, value stream and Disabled tick
  stay as they are. A rewritten template gets an Info comment.
* Templates the change does not touch (Event and Rental, which have no phases) are not opened.

On 2026-12-10 all six templates on both sites had ``modified`` equal to ``creation`` and no unit cost on
any line, so the four that change (Design-Build, Build, Custom Panel, Design) would be rewritten. No
estimate is touched: an estimate stores its own phases and labels and keeps working on the old numbers.

It writes production data, so the operations manager's OK is needed before the merge that deploys it.
Each template is its own step in ``estimating.seed.run``, so one that fails is an Error Log row and the
others still move; the patch never raises.
"""

import json
import os

import frappe
from frappe.utils import flt

from erpnext_enhancements.estimating import rules, seed
from erpnext_enhancements.patches import seed_estimate_templates

PATCH = "estimate_templates_activity_codes"
FROZEN = "estimate_templates_before_activity_codes.json"


def load_frozen():
	path = os.path.join(frappe.get_app_path("erpnext_enhancements"), "estimating", "data", FROZEN)
	with open(path, encoding="utf-8") as fh:
		return json.load(fh)["templates"]


def _text(value):
	return str(value or "")


def spec_rows(spec):
	"""A seed entry as ``(description, phases, lines)``, in the shape :func:`doc_rows` reads a template."""
	phases = [(int(number), _text(label), _text(scope)) for number, label, scope in spec["phases"]]
	lines = [
		(
			int(number),
			int(include),
			_text(desc),
			_text(cost_type),
			rules.normalize_code(code),
			1.0,
			_text(uom),
			0.0,
			"",
		)
		for number, include, desc, cost_type, code, uom in spec["lines"]
	]
	return _text(spec.get("description")), phases, lines


def doc_rows(doc):
	"""A stored template as ``(description, phases, lines)``. The seed set a quantity of 1 and no unit cost or
	basis on every line, so a line with any of those changed counts as edited."""
	phases = [
		(int(row.get("phase_number") or 0), _text(row.get("label")), _text(row.get("scope_text")))
		for row in doc.get("phases") or []
	]
	lines = [
		(
			int(row.get("phase_number") or 0),
			int(row.get("include") or 0),
			_text(row.get("description")),
			_text(row.get("cost_type")),
			rules.normalize_code(row.get("cost_code")),
			flt(row.get("qty")),
			_text(row.get("uom")),
			flt(row.get("unit_cost")),
			_text(row.get("basis")),
		)
		for row in doc.get("lines") or []
	]
	return _text(doc.get("description")), phases, lines


def _move(name, old, new):
	if not frappe.db.exists("Estimate Template", name):
		return "no such template"
	doc = frappe.get_doc("Estimate Template", name)
	current = doc_rows(doc)
	if current == spec_rows(new):
		return "already on the activity codes"
	if current != spec_rows(old):
		doc.add_comment(
			"Info",
			"v1.901.0 moved the seeded estimate templates to the activity codes (050 General Conditions to "
			"950 Punch List & Closeout), but left this one alone because it was edited after it was seeded. "
			"Its phases are still on the old numbers. To move them, compare it with "
			"estimating/data/estimate_templates.json and edit it here.",
		)
		return "left alone: edited since it was seeded, so its phases stay on the old numbers"
	doc.description = new.get("description")
	doc.set("phases", [])
	doc.set("lines", [])
	for number, label, scope in new["phases"]:
		doc.append("phases", {"phase_number": number, "label": label, "scope_text": scope})
	for number, include, description, cost_type, code, uom in new["lines"]:
		doc.append(
			"lines",
			{
				"phase_number": number,
				"include": include,
				"description": description,
				"cost_type": cost_type,
				"cost_code": code,
				"qty": 1,
				"uom": uom,
			},
		)
	doc.save(ignore_permissions=True)
	doc.add_comment(
		"Info",
		"v1.901.0 moved this template to the activity codes of the Fountain Cost Codes list "
		"(docs/fountain-cost-codes.md, section 7). It had not been edited since it was seeded.",
	)
	return "moved to the activity codes"


def execute():
	if not frappe.db.table_exists("Estimate Template"):
		return
	try:
		new_specs = {spec["template_name"]: spec for spec in seed_estimate_templates.load()}
		old_specs = {spec["template_name"]: spec for spec in load_frozen()}
	except Exception:
		frappe.log_error(title="Estimating seed: activity-code templates", message=frappe.get_traceback())
		return
	for name, new in new_specs.items():
		# Reading a seed row runs outside seed.run, so a malformed one is caught here: logged, that template
		# skipped, the rest moved. A raising patch aborts bench migrate, which on this repo is the deploy.
		try:
			old = old_specs.get(name)
			unchanged = not old or spec_rows(old) == spec_rows(new)
		except Exception:
			frappe.log_error(
				title=f"Estimating seed: activity codes on template {name}", message=frappe.get_traceback()
			)
			continue
		if unchanged:
			continue
		seed.run(
			PATCH,
			f"activity codes on template {name}",
			lambda name=name, old=old, new=new: _move(name, old, new),
			f"edit the {name} Estimate Template to match estimating/data/estimate_templates.json.",
		)
