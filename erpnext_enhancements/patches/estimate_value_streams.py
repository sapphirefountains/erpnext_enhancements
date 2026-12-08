"""Value streams on the Estimate (the owner's review, 2026-12-08).

An Estimate now ticks value streams (Design, Build, Custom Panel, Event, Rental, Product) instead of
picking one job kind and a template, and each ticked stream adds the phases of the enabled Estimate
Template carrying that ``value_stream``. Three steps, each through ``estimating.seed.run`` so none can
abort the migrate:

1. **The Design and Rental templates**, from ``estimating/data/estimate_templates.json``, insert-only by
   name (``seed_estimate_templates._template``): a template edited in the Desk is never overwritten.
2. **A value stream on the seeded templates that lack one**: Build, Event, Custom Panel, Design and
   Rental, by name, as the JSON says. Only where the template's ``value_stream`` is blank and no other
   enabled template already carries that stream (one per stream, the template's own validate). The
   Design-Build template gets none: ticking Design and Build gives its phases. A blank Select column
   on a normal doctype really is blank on every existing row (no default was declared), so "blank" is
   the right predicate here.
3. **The streams of an estimate made before them**, from its job kind (``rules.JOB_KIND_STREAMS``):
   only an estimate with no stream ticked at all, written with ``update_modified=False`` so its
   timestamp and the record of what was quoted stay as they were. Production had no Estimate on
   2026-12-08; the test site had one.

Post model sync: the ``value_stream`` and ``stream_*`` columns must exist. Safe twice.
"""

import frappe

from erpnext_enhancements.estimating import rules, seed
from erpnext_enhancements.patches import seed_estimate_templates

PATCH = "estimate_value_streams"


def _set_stream(name, stream):
	if not frappe.db.exists("Estimate Template", name):
		return "no such template"
	if frappe.db.get_value("Estimate Template", name, "value_stream"):
		return "already set"
	taken = frappe.db.get_value(
		"Estimate Template", {"value_stream": stream, "disabled": 0, "name": ("!=", name)}, "name"
	)
	if taken:
		return f"left blank: {taken} is the {stream} template"
	frappe.db.set_value("Estimate Template", name, "value_stream", stream, update_modified=False)
	return f"set to {stream}"


def _backfill_estimates():
	fields = [field for field, _name in rules.STREAMS]
	by_name = {name: field for field, name in rules.STREAMS}
	rows = frappe.get_all("Estimate", fields=["name", "job_kind", *fields])
	done = 0
	for row in rows:
		if any(row.get(f) for f in fields):
			continue
		streams = rules.JOB_KIND_STREAMS.get(row.job_kind or "")
		if not streams:
			continue
		frappe.db.set_value(
			"Estimate", row.name, {by_name[s]: 1 for s in streams}, update_modified=False
		)
		done += 1
	return f"{done} of {len(rows)} estimates given their streams"


def execute():
	if not frappe.db.table_exists("Estimate Template") or not frappe.db.has_column(
		"Estimate Template", "value_stream"
	):
		return
	try:
		specs = seed_estimate_templates.load()
	except Exception:
		frappe.log_error(title="Estimating seed: value streams", message=frappe.get_traceback())
		return
	for spec in specs:
		if spec["template_name"] in ("Design", "Rental"):
			seed.run(
				PATCH,
				f"template {spec['template_name']}",
				lambda spec=spec: seed_estimate_templates._template(spec),
				"make the template in the Desk from estimating/data/estimate_templates.json.",
			)
	for spec in specs:
		if spec.get("value_stream"):
			seed.run(
				PATCH,
				f"value stream of {spec['template_name']}",
				lambda spec=spec: _set_stream(spec["template_name"], spec["value_stream"]),
				f"set Value Stream to {spec['value_stream']} on the {spec['template_name']} Estimate Template.",
			)
	if frappe.db.table_exists("Estimate") and frappe.db.has_column("Estimate", "stream_build"):
		seed.run(
			PATCH,
			"estimate streams",
			_backfill_estimates,
			"tick each older estimate's value streams by hand, from its job kind.",
		)
