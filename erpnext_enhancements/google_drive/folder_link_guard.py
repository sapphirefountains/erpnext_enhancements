"""Who may set the Drive folder link (``custom_drive_folder_id``) on Customer, Project and
Opportunity.

The link names the Google Drive folder the integration reads and writes for a record. It is
set by the integration's own code, and all of it writes with ``frappe.db.set_value`` or
``db_set``, which run no controller and so never reach this hook:

- ``drive_utils.provision_customer_folder`` / ``provision_opportunity_folder`` (the
  ``after_insert`` jobs and the daily ``resweep_missing_drive_folders``);
- ``drive_sync.run_backfill_drive_links`` (System Manager only), which reads the field and then
  writes it with a plain ``set_value``;
- ``drive_link_manager.apply_links`` (System Manager only), through ``_provision_for`` (makes a
  folder and links it) and ``_set_record_folder`` (links the folder chosen), both plain
  ``set_value``;
- ``crm_enhancements.api._provision_project_drive`` (the Opportunity hand-off job) and
  ``project_files.ensure_project_folder`` (the Project form's Add Project Files button), both
  through :func:`claim_folder_link`, which links a folder only while the record has none.

So only the two automatic writers go through :func:`claim_folder_link`. The two System Manager
tools write the field directly: a System Manager runs them on purpose, to link or repair folders.

The field is read-only in the form, and Frappe does not enforce ``read_only`` on the server,
so this ``validate`` hook does. On an ordinary save or insert the value may change only when
the user is a System Manager (Administrator included), when server code has set
``doc.flags.drive_folder_update`` (``DRIVE_FOLDER_FLAG``) before saving, or during a migrate,
install or patch. Otherwise:

- a save that carries a **different** folder is refused;
- a save that carries the field **empty** while the record holds a folder keeps the stored
  folder. A form opened before the integration linked the folder carries an empty value, and
  the provisioners write with ``update_modified=False``, so the stale form passes Frappe's
  "modified since" check; that save now goes through and the link is kept;
- a **new** record keeps no folder value. Desk's Duplicate copies the field on Project, and the
  copy starts unlinked rather than pointing at the original record's folder.

Every read is ``doc.get``/``flags.get`` and the column is checked with ``has_column`` before
anything is written, because ``doc_events`` fire during ERPNext's own test bootstrap, before
this app's custom fields exist.
"""

import frappe
from frappe import _

DRIVE_FOLDER_FIELD = "custom_drive_folder_id"
# Set on ``doc.flags`` by server code that saves one of these documents with a new folder.
# ``doc.flags`` cannot be set from a request: v16's ``Document.update`` drops the reserved
# ``flags`` key from an incoming dict.
DRIVE_FOLDER_FLAG = "drive_folder_update"
MANAGER_ROLE = "System Manager"


def guard_drive_folder_link(doc, method=None):
	"""``validate`` for Customer, Project and Opportunity. See the module docstring."""
	if doc.flags.get(DRIVE_FOLDER_FLAG):
		return
	if frappe.flags.get("in_migrate") or frappe.flags.get("in_install") or frappe.flags.get("in_patch"):
		return

	incoming = doc.get(DRIVE_FOLDER_FIELD) or ""
	if doc.is_new():
		if incoming and not _may_set() and _has_field(doc):
			doc.set(DRIVE_FOLDER_FIELD, None)
		return

	before = doc.get_doc_before_save()
	stored = (before.get(DRIVE_FOLDER_FIELD) if before else None) or ""
	if incoming == stored:
		return
	if _may_set() or not _has_field(doc):
		return
	if not incoming:
		doc.set(DRIVE_FOLDER_FIELD, stored)
		return
	frappe.throw(
		_(
			"The Drive folder link on this record is set by the Google Drive integration. "
			"Reload the page and save again, or ask a System Manager to change the link."
		),
		frappe.PermissionError,
		title=_("Drive folder link"),
	)


def claim_folder_link(doctype, docname, folder_id):
	"""Link ``folder_id`` to the record only if it has no folder yet, and return the folder it has
	afterwards: ``folder_id``, or the one another writer linked first (v1.888.0).

	Two automatic writers make a Project's folder: the Opportunity hand-off and the Add Project
	Files button, and both go through here. Each looks for a folder before it spends a dozen Drive
	calls making one, and either can finish first; an unconditional write would swap the project to
	the later folder and strand whatever was already put in the earlier one. The System Manager
	tools listed in the module docstring (the Drive Link Manager and the backfill) do not call this:
	they write the field directly, on purpose.

	A plain UPDATE, which runs no controller and so never reaches the hook above. It commits first,
	so the UPDATE opens a transaction that has read nothing: after seconds of Drive calls, MariaDB's
	snapshot isolation (11.6 and later) refuses an UPDATE of a row someone saved after the
	transaction's first read."""
	if doctype not in ("Customer", "Project", "Opportunity"):
		raise ValueError(f"{doctype} has no Drive folder link")
	frappe.db.commit()
	frappe.db.sql(
		f"update `tab{doctype}` set `{DRIVE_FOLDER_FIELD}` = %s"
		f" where name = %s and coalesce(`{DRIVE_FOLDER_FIELD}`, '') = ''",
		(folder_id, docname),
	)
	return frappe.db.get_value(doctype, docname, DRIVE_FOLDER_FIELD)


def _may_set():
	user = frappe.session.user
	return user == "Administrator" or MANAGER_ROLE in (frappe.get_roles(user) or [])


def _has_field(doc):
	# A doctype, not a table name: has_column prefixes "tab" itself.
	return frappe.db.has_column(doc.doctype, DRIVE_FOLDER_FIELD)
