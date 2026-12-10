"""Seed the planner's phase template on the activity codes, for new projects (v1.901.0, choice C11).

Estimates now use the activity codes of the Fountain Cost Codes list as their phases (050 General
Conditions to 950 Punch List & Closeout; ``docs/fountain-cost-codes.md``), so a new project's task tree
uses them too: **Fountain activity phases (050-950)**, a Phase template whose phases are named
``Phase 050`` ... ``Phase 950``, from ``project_enhancements/data/planner_activity_phases.json``. It
supersedes the decision of 2026-10-12 (Phase 100 to 700 groups) for new projects only: the projects
already on those numbers keep their trees until they close, and the DOC-0041 template stays offered for
them.

Two steps, neither able to raise (a patch that raises aborts ``bench migrate``, which is the deploy):

1. **The template**, through ``seed_planner_templates.seed``: insert-only by name, its template Tasks
   and the Project Template in one savepoint, the custom fields created first if missing. Seeded
   *Needs review* with blank hours, as DOC-0041's was.
2. **A note on Fountain build phases (DOC-0041)**: its Notes gain one line saying it is superseded for
   new projects and kept for the projects on Phase 100 to 700. Only the Notes field changes, and only
   once (a template whose notes already say so is left alone). Its kind is kept, so the planner still
   offers it.

Writes production data (a Project Template and its template Tasks, and one Notes field), so the
operations manager's OK is needed before the merge that deploys it. Safe twice.
"""

import frappe

from erpnext_enhancements.patches import seed_planner_templates
from erpnext_enhancements.project_enhancements import planner_templates as tpl

LOG_TITLE = "Seed planner activity phases"
NEW_TEMPLATE = "Fountain activity phases (050-950)"
OLD_TEMPLATE = "Fountain build phases (DOC-0041)"
SUPERSEDED = (
	f"Superseded for new projects (v1.901.0) by '{NEW_TEMPLATE}', on the Fountain Cost Codes activity "
	"codes. Kept for the projects still on Phase 100 to 700."
)


def execute():
	try:
		report = seed_planner_templates.seed(tpl.load_seed(tpl.ACTIVITY_SEED_PATH))
		print(
			"Planner activity phases: created {}, already there {}, failed {}".format(
				len(report["created"]), len(report["skipped"]), len(report["failed"])
			)
		)
	except Exception:
		frappe.log_error(
			title=LOG_TITLE,
			message=(
				f"{NEW_TEMPLATE} was not seeded. Re-run this patch with bench execute "
				"erpnext_enhancements.patches.seed_planner_activity_phases.execute.\n\n"
				+ frappe.get_traceback()
			),
		)
	try:
		print(f"Planner activity phases: {OLD_TEMPLATE}: {mark_superseded()}")
	except Exception:
		frappe.log_error(
			title=LOG_TITLE,
			message=f"{OLD_TEMPLATE} was not marked superseded; add the line to its Notes by hand:\n"
			f"{SUPERSEDED}\n\n" + frappe.get_traceback(),
		)


def mark_superseded():
	if not frappe.db.exists("Project Template", OLD_TEMPLATE):
		return "not there"
	if not frappe.db.has_column("Project Template", "custom_template_notes"):
		return "no notes field"
	notes = frappe.db.get_value("Project Template", OLD_TEMPLATE, "custom_template_notes") or ""
	if "Superseded for new projects" in notes:
		return "already marked"
	frappe.db.set_value(
		"Project Template", OLD_TEMPLATE, "custom_template_notes", f"{SUPERSEDED}\n\n{notes}".strip()
	)
	frappe.db.commit()
	return "marked superseded"
