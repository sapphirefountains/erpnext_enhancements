"""A visit by the name it has now or the one it had before v1.610.0.

``patches/rename_hash_named_visits.py`` renamed the visits created before v1.597.0 from random
names (``4lvpg04h6h``) to visit numbers (``PRJ-00179-2026-V001``) and kept each old name in
``legacy_name``. The old names are still in review emails, the kiosk's links and the work kept
on technicians' phones, so the Visit Wizard's endpoints (``api.maintenance_visit``) and the
Visit Review page (``api.maintenance_review``) look a visit up through here.

v1.899.0 renamed the old Service and Events jobs from PRJ- to SRV-/EVT- and their visits with
them (``PRJ-00179-2026-V001`` to ``SRV-00179-2026-V001``,
``project_enhancements/job_number_rename.py``). The job keeps its old number in
``custom_former_name``, so a visit asked for by its old number is found through it.

Nothing but ``frappe`` is imported, so the bench-free suites that stub the record's controller
can still load both callers.
"""

import re

import frappe

DOCTYPE = "Sapphire Maintenance Record"

#: A visit number made under its job's old PRJ- number: the job's number, then the rest.
OLD_JOB_NUMBER = re.compile(r"^(PRJ-\d{5})(-.+)$")


def current_visit_name(name):
	"""The visit's name now, for its current name, its ``legacy_name`` or the number it had under
	its job's old PRJ- number; None for none of them.

	No permission check: callers load the visit and check it (``resolve_visit`` is the
	whitelisted form that does).
	"""
	name = str(name or "").strip()
	if not name:
		return None
	if frappe.db.exists(DOCTYPE, name):
		return name
	return _by_legacy_name(name) or _by_former_job_number(name)


def _has_column(doctype, column):
	# A site migrating to a new version runs code before the column exists (CLAUDE.md: defensive
	# hooks are load-bearing).
	try:
		return bool(frappe.db.has_column(doctype, column))
	except Exception:
		return False


def _by_legacy_name(name):
	if not _has_column(DOCTYPE, "legacy_name"):
		return None
	# order_by=None: get_value's default orders by creation, and returns the newest match.
	return frappe.db.get_value(DOCTYPE, {"legacy_name": name}, "name", order_by=None) or None


def _by_former_job_number(name):
	"""``SRV-00179-2026-V001`` for ``PRJ-00179-2026-V001`` when job PRJ-00179 is now SRV-00179."""
	match = OLD_JOB_NUMBER.match(name)
	if not match or not _has_column("Project", "custom_former_name"):
		return None
	project = frappe.db.get_value("Project", {"custom_former_name": match.group(1)}, "name", order_by=None)
	if not project:
		return None
	candidate = project + match.group(2)
	return candidate if frappe.db.exists(DOCTYPE, candidate) else None


def attach_to_current_name(doc, method=None):
	"""``File`` ``before_insert``: a photo uploaded to a visit by its old name lands on the visit.

	A Visit Wizard page left open across the v1.610.0 deploy still holds the old name and
	uploads with ``docname=<old name>``. v16's ``upload_file`` lets that through (its write check
	falls back to a new doc's when the name does not exist), so the File would be attached to a
	name no visit has: the customer's report inlines only a File attached to the visit
	(``visit_report.image_data_uri``), and ``File.has_permission`` refuses reviewers a File whose
	visit cannot be loaded. ``save_visit`` resolves the old name, so the photo's URL would be on
	the visit while its File pointed nowhere.

	So the name is rewritten here, only for this doctype, only when no visit has it and one has
	it as its ``legacy_name``. Runs before ``File.validate``. Runs on every File, so it returns
	at once for anything else, and it never raises: an upload must not fail over this.
	"""
	try:
		if (getattr(doc, "attached_to_doctype", None) or "") != DOCTYPE:
			return
		name = getattr(doc, "attached_to_name", None) or ""
		if not name:
			return
		current = current_visit_name(name)
		if current and current != name:
			doc.attached_to_name = current
	except Exception:
		frappe.log_error(title="Visit photo attached by an old name", message=frappe.get_traceback())
