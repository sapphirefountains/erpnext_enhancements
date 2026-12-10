"""Fill the Fountain Cost Codes activity code on the seeded Estimate Templates' lines (v1.901.0, C1-B).

Each Estimate Template Line now carries an ``activity_code`` beside its phase (``docs/fountain-cost-codes.md``,
section 0), and ``estimating/data/estimate_templates.json`` gives every seeded line one as its seventh value.
The seed patches are insert-only, so a site seeded before this change has the field blank on every line.
This patch copies the seed's code onto those lines, and it is careful about it:

* **Only a line that still matches its seed row is coded.** A site line matches when its phase,
  description, cost type and cost code are the seed row's (in the same template). A line edited in the Desk
  since it was seeded, or added there, matches nothing and is left blank. The template then gets one Info
  comment listing those lines, so someone can code them by hand.
* **Only a blank activity is filled.** A line someone already coded keeps its code, and is not listed.
* **Only ``activity_code`` is written**, with ``frappe.db.set_value`` and ``update_modified=False``. No phase,
  description, quantity, cost, code, label or tick changes; the template is not saved, so nothing else on it
  is validated or rewritten. No estimate is touched.
* A seed row whose activity is blank (an event's rental, attendant, water and power) fills nothing.
* A description the seed lists twice in one phase with the same type and code is ambiguous, so neither copy
  is coded from the seed.

On 2026-12-10 the six templates on production had ``modified`` equal to ``creation``, so every seeded line
should match and be coded: 75 lines in Design-Build, Build, Design and Custom Panel, and 6 of the 13 in Event
and Rental. It writes production data, so the operations manager's OK is needed before the merge that deploys
it (given 2026-12-10). Each template is its own step in ``estimating.seed.run``, so one that fails is an
Error Log row and the others are still coded; the patch never raises. A second run codes nothing more, and
does not repeat its comment.
"""

import frappe
from frappe.utils import escape_html

from erpnext_enhancements.estimating import rules, seed
from erpnext_enhancements.patches import seed_estimate_templates

PATCH = "estimate_template_activity_codes"
LINE_FIELDS = ["name", "idx", "phase_number", "description", "cost_type", "cost_code", "activity_code"]


def line_key(phase_number, description, cost_type, cost_code):
	"""A line as the seed and a site template can both state it: phase, description, cost type, code."""
	return (
		int(phase_number or 0),
		str(description or "").strip(),
		str(cost_type or ""),
		rules.normalize_code(cost_code),
	)


def seed_codes(spec):
	"""``{line_key: activity_code}`` for one seed template. A key the seed lists twice is left out."""
	codes, twice = {}, set()
	for row in spec["lines"]:
		number, _include, description, cost_type, code, _uom, *rest = row
		key = line_key(number, description, cost_type, code)
		if key in codes:
			twice.add(key)
		codes[key] = rules.normalize_activity(rest[0] if rest else "")
	for key in twice:
		codes.pop(key, None)
	return codes


def plan(spec, lines):
	"""Which of a site template's lines get which code. Pure, so it is tested without a bench.

	``lines`` are the template's rows (``name``, ``idx``, ``phase_number``, ``description``, ``cost_type``,
	``cost_code``, ``activity_code``). Returns ``(fills, skipped)``: ``fills`` are ``(line name, code)`` for
	blank lines that match a seed row with a code; ``skipped`` are ``(idx, description)`` for blank lines that
	match no seed row (edited or added since seeding). A coded line is in neither."""
	codes = seed_codes(spec)
	fills, skipped = [], []
	for line in lines:
		if rules.normalize_activity(line.get("activity_code")):
			continue
		key = line_key(
			line.get("phase_number"), line.get("description"), line.get("cost_type"), line.get("cost_code")
		)
		if key not in codes:
			skipped.append((int(line.get("idx") or 0), str(line.get("description") or "").strip()))
		elif codes[key] and not rules.activity_problem(codes[key]):
			fills.append((line.get("name"), codes[key]))
	return fills, skipped


def skipped_comment(skipped):
	"""The Info comment for lines left blank. Template line text only: no job, price or customer."""
	rows = "".join(f"<li>Row {idx}: {escape_html(desc) or '(no description)'}</li>" for idx, desc in skipped)
	return (
		"v1.901.0 filled the Fountain Cost Codes activity code on this template's seeded lines "
		"(docs/fountain-cost-codes.md, section 0.4), but left these blank because they no longer match the "
		f"seed: they were edited or added after it was seeded.<ul>{rows}</ul>Set their Activity Code here if "
		"they need one."
	)


def _fill(name, spec):
	if not frappe.db.exists("Estimate Template", name):
		return "no such template"
	lines = frappe.get_all(
		"Estimate Template Line",
		filters={"parent": name, "parenttype": "Estimate Template", "parentfield": "lines"},
		fields=LINE_FIELDS,
		order_by="idx asc",
	)
	fills, skipped = plan(spec, lines)
	for line_name, code in fills:
		frappe.db.set_value("Estimate Template Line", line_name, "activity_code", code, update_modified=False)
	if skipped:
		text = skipped_comment(skipped)
		if not frappe.db.exists(
			"Comment", {"reference_doctype": "Estimate Template", "reference_name": name, "content": text}
		):
			frappe.get_doc("Estimate Template", name).add_comment("Info", text)
	return f"{len(fills)} line(s) coded, {len(skipped)} left blank (edited or added since seeding)"


def execute():
	if not frappe.db.table_exists("Estimate Template Line"):
		return
	if not frappe.db.has_column("Estimate Template Line", "activity_code"):
		return
	try:
		specs = seed_estimate_templates.load()
	except Exception:
		frappe.log_error(title="Estimating seed: template activity codes", message=frappe.get_traceback())
		return
	for spec in specs:
		name = spec.get("template_name") if isinstance(spec, dict) else None
		if not name:
			continue
		# Reading the seed rows happens inside the step, so a malformed one is that template's Error Log
		# row and the rest are still coded. A raising patch aborts bench migrate, which here is the deploy.
		seed.run(
			PATCH,
			f"activity codes on template {name}",
			lambda name=name, spec=spec: _fill(name, spec),
			f"set the Activity Code on the {name} Estimate Template's lines from "
			"estimating/data/estimate_templates.json.",
		)
