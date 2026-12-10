"""Move the SRV- and EVT- counters past every number the old-job rename will use (v1.899.0).

``project_enhancements/job_number_rename.py`` renames the old Service and Events jobs from
``PRJ-#####`` to ``SRV-#####`` / ``EVT-#####`` with the same number, once somebody ticks its switch on
Projects Settings. Until then, new Service jobs keep counting from ``SRV-00102``, and ``PRJ-00102`` is
a Service job that will want that name. So the counters move here, at deploy, not on the rename's
first run: each prefix whose waiting renames include a number above its counter is raised to the
PRJ- rule's counter (787 on prod), and the next new jobs are ``SRV-00788`` and ``EVT-00788``.

It calls the module's own :func:`ensure_counters` over its own :func:`candidates`, so the patch and the
scheduled job cannot disagree. Only those two counters change, and only upward; no Project is
renamed. Cannot raise: a patch that raises aborts ``bench migrate``, which on this repo is the deploy
(CLAUDE.md). Safe twice: the second run finds every counter already above every waiting number.
"""

import frappe

LOG_TITLE = "move_job_rename_counters"


def execute():
	try:
		from erpnext_enhancements.project_enhancements import job_number_rename

		to_rename, _clashes = job_number_rename.candidates()
		moved = job_number_rename.ensure_counters(to_rename)
		frappe.db.commit()
		for prefix, (before, after) in sorted(moved.items()):
			print(f"{LOG_TITLE}: {prefix} counter {before} -> {after}")
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=LOG_TITLE, message=frappe.get_traceback())
