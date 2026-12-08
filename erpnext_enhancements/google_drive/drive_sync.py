"""Two-way attachment sync between ERPNext and the Google Drive folders.

Once a Project / Customer / Opportunity is linked to a Drive folder
(``custom_drive_folder_id``, set by the provisioning in ``drive_utils`` or the
backfill below), this module keeps attachments and Drive files in step:

* **ERPNext → Drive** — a ``File`` ``after_insert`` hook uploads every new
  attachment on a linked document into its Drive folder (background job).
  The Drive file id is stamped on ``File.custom_drive_file_id``.
* **Drive → ERPNext** — an hourly job lists the Shared Drive **once**
  (:func:`_build_drive_index`) and walks every linked folder's whole tree —
  files **and** subfolders, nested — through that in-memory index (time-boxed,
  resuming across runs — see :func:`run_shadow_sync`), creating **link-only
  shadow attachments** for Drive items ERPNext doesn't know yet: a ``File`` row whose
  ``file_url`` is the Drive ``webViewLink`` (no bytes copied — Drive stays the
  source of truth). Subfolders are mirrored as link-only ``File`` rows too, so
  the folder structure is visible on the document; nested file names are
  path-prefixed with ``SHADOW_PATH_SEPARATOR`` (not "/", which Frappe strips —
  see :func:`_shadow_display_name`), and names follow Drive: a shadow whose
  stored name no longer matches its Drive path is renamed on the next walk.
  Shadows are recognised by their stamped
  ``custom_drive_file_id``, which also prevents echo loops with the upload hook.
* **Deletions never propagate** in either direction: a shadow whose Drive
  file disappeared is flagged ``Stale`` in the Drive Sync Log, nothing is
  deleted automatically.
* **Link reconciliation** — a daily job (:func:`reconcile_drive_links`) probes
  every record's ``custom_drive_folder_id`` and stamps
  ``custom_drive_folder_missing`` on the ones whose folder is gone, so the
  "Open Drive Folder" button can stop sending people to a Google 404. Runs
  whether or not attachment sync is on, and clears itself when a folder comes
  back.

Every action writes a ``Drive Sync Log`` row; Failed rows carry a retry
payload that :func:`retry_failed_syncs` (daily) re-enqueues up to 3 attempts.
The whole feature is opt-in via ``Project Folder Google Drive Settings →
Enable Attachment Sync``.

Also here: :func:`test_connection` (settings-form button validating the
service account, Drive API, and access to each configured ID) and
:func:`backfill_drive_links` (links pre-existing customers/projects to their
already-existing folders by name — never creates folders).
"""

import io
import json
import mimetypes
import time

import frappe
from frappe.utils import cint
from googleapiclient.errors import HttpError

from erpnext_enhancements.google_drive.drive_utils import (
	find_folder,
	get_drive_service,
	get_folder_meta,
)
from erpnext_enhancements.utils.error_throttle import log_error_throttled

# Doctypes with a linked-folder field, in sync scope.
SYNCED_DOCTYPES = {
	"Project": "custom_drive_folder_id",
	"Customer": "custom_drive_folder_id",
	"Opportunity": "custom_drive_folder_id",
}

MAX_RETRY_ATTEMPTS = 3

# Passed as `num_retries` to every read call in the hourly shadow walk.
#
# The Drive API answers a plain metadata GET with `HttpError 500 "Unknown
# Error." Details: "[{}]"` often enough that Google documents it as expected and
# tells clients to retry with exponential backoff. We were not retrying, so each
# blip aborted one customer's shadow sync and wrote an Error Log row — 61 of
# them in a month, every one for a folder that was perfectly healthy on the next
# attempt. googleapiclient's own retry handles 429/500/502/503/504 with
# randomised backoff, which is exactly the policy Google asks for; there is no
# reason to hand-roll it.
GOOGLE_API_RETRIES = 4

# Driver error codes meaning "this connection is dead", as opposed to "that query
# was bad": 2006 server has gone away, 2013 lost connection during query, 2055
# lost connection to server. The shadow sync meets these because it is the one
# job here that holds a DB connection across minutes of uninterrupted Google API
# traffic — see :func:`_recover_after_document_failure`.
LOST_CONNECTION_ERRORS = (2006, 2013, 2055)


def log_sync(action, status, reference_doctype=None, reference_name=None,
			file_name=None, drive_file_id=None, drive_link=None, error=None,
			payload=None, attempts=1):
	"""Write one Drive Sync Log row. Never raises — logging must not break
	the action being logged."""
	try:
		frappe.get_doc({
			"doctype": "Drive Sync Log",
			"action": action,
			"status": status,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"file_name": file_name,
			"drive_file_id": drive_file_id,
			"drive_link": drive_link,
			"error": (error or "")[:1000] or None,
			"payload": json.dumps(payload) if payload else None,
			"attempts": attempts,
		}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Drive Sync Log write failed")


def _settings():
	return frappe.get_cached_doc("Project Folder Google Drive Settings")


def _sync_enabled(settings=None):
	settings = settings or _settings()
	return bool(
		cint(settings.get("attachment_sync_enabled"))
		and settings.get("service_account_json")
	)


def _drive_id_of(service, folder_id):
	"""The Shared Drive id containing ``folder_id`` (None for My Drive)."""
	meta = (
		service.files()
		.get(fileId=folder_id, fields="driveId", supportsAllDrives=True)
		.execute(num_retries=GOOGLE_API_RETRIES)
	)
	return (meta or {}).get("driveId")


# ------------------------------------------------------------------ ERPNext → Drive


def on_file_attached(doc, method=None):
	"""``File`` ``after_insert`` doc_event: queue the Drive upload for
	attachments on linked documents. Cheap bail-outs first — this hook runs
	for every File on the site."""
	try:
		folder_field = SYNCED_DOCTYPES.get(doc.get("attached_to_doctype"))
		if not folder_field or not doc.get("attached_to_name"):
			return
		# Shadows (and anything already mirrored) carry the Drive id — never
		# re-upload them, that's the echo loop.
		if doc.get("custom_drive_file_id"):
			return
		# A file the Project form's Add Project Files button kept here because Drive did not take
		# it. project_files.move_pending_project_files moves it into the folder it was meant for and
		# drops the local copy; mirroring it too would put a second copy in the project folder.
		if doc.get("custom_drive_pending_folder"):
			return
		file_url = doc.get("file_url") or ""
		if file_url.startswith("http"):
			return  # remote/link files (incl. Drive shadows) have no bytes to upload
		settings = _settings()
		if not _sync_enabled(settings):
			return
		folder_id = frappe.db.get_value(
			doc.attached_to_doctype, doc.attached_to_name, folder_field
		)
		if not folder_id:
			return
		frappe.enqueue(
			"erpnext_enhancements.google_drive.drive_sync.upload_attachment_to_drive",
			queue="long",
			file_docname=doc.name,
			enqueue_after_commit=True,
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Drive attachment sync enqueue")


def upload_attachment_to_drive(file_docname, attempts=1):
	"""Background job: mirror one ERPNext attachment into its document's
	Drive folder and stamp the Drive id back on the File."""
	reference_doctype = reference_name = file_name = None
	try:
		if not frappe.db.exists("File", file_docname):
			return
		file_doc = frappe.get_doc("File", file_docname)
		reference_doctype = file_doc.attached_to_doctype
		reference_name = file_doc.attached_to_name
		file_name = file_doc.file_name or file_docname
		if file_doc.get("custom_drive_file_id"):
			return  # already mirrored (job retry / duplicate event)

		folder_field = SYNCED_DOCTYPES.get(reference_doctype)
		folder_id = folder_field and frappe.db.get_value(
			reference_doctype, reference_name, folder_field
		)
		if not folder_id:
			return

		content = file_doc.get_content()
		if isinstance(content, str):
			content = content.encode("utf-8")
		if not content:
			return

		from googleapiclient.http import MediaIoBaseUpload

		service, _drive = get_drive_service()
		mime_type = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
		media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=True)
		created = service.files().create(
			body={"name": file_name, "parents": [folder_id]},
			media_body=media,
			supportsAllDrives=True,
			fields="id, webViewLink",
		).execute()

		file_doc.db_set("custom_drive_file_id", created.get("id"), update_modified=False)
		log_sync(
			"Upload to Drive", "Success",
			reference_doctype=reference_doctype, reference_name=reference_name,
			file_name=file_name, drive_file_id=created.get("id"),
			drive_link=created.get("webViewLink"), attempts=attempts,
		)
	except Exception:
		frappe.log_error(
			f"Drive upload failed for File {file_docname}\n{frappe.get_traceback()}",
			"Drive Attachment Sync",
		)
		log_sync(
			"Upload to Drive", "Failed",
			reference_doctype=reference_doctype, reference_name=reference_name,
			file_name=file_name, error=frappe.get_traceback(),
			payload={
				"method": "erpnext_enhancements.google_drive.drive_sync.upload_attachment_to_drive",
				"kwargs": {"file_docname": file_docname, "attempts": attempts + 1},
			},
			attempts=attempts,
		)


# ------------------------------------------------------------------ Drive → ERPNext


def sync_shadow_attachments():
	"""Hourly scheduler entry: hand the Drive→ERPNext shadow walk to a long
	worker. Listing the Shared Drive (tens of pages) and inserting shadows for
	every linked document must not run on a short 300s worker — back when the
	walk was a network round-trip per folder, a large first-time sync blew that
	budget mid-insert (PRJ-00275)."""
	if not _sync_enabled():
		return
	frappe.enqueue(
		"erpnext_enhancements.google_drive.drive_sync.run_shadow_sync",
		queue="long",
		timeout=3600,
	)


def _is_lost_connection(exc):
	"""True when ``exc`` is the DB connection dying rather than a rejected query.

	Read off the driver's error code rather than the message: Frappe surfaces
	MySQLdb's ``OperationalError`` unwrapped, and the code is stable across the
	wordings ("Server has gone away" / "Lost connection to server during query")
	that the same underlying event produces."""
	args = getattr(exc, "args", None) or ()
	return bool(args) and args[0] in LOST_CONNECTION_ERRORS


def _reconnect_db():
	"""Re-open the site DB connection after it was lost mid-run. True if usable.

	Frappe *asks* for auto-reconnect (``conn.auto_reconnect = True`` in the
	MariaDB driver's ``get_connection``), but mysqlclient dropped that feature —
	the assignment is an inert attribute set on a Python object, so a dead
	connection stays dead for the rest of the job unless we rebuild it here.
	``close()`` is best-effort: closing an already-dead socket can itself raise,
	and it leaves ``_conn`` populated when it does, which ``connect()`` then
	overwrites anyway."""
	try:
		frappe.db.close()
	except Exception:
		pass
	try:
		frappe.db.connect()
		return True
	except Exception:
		return False


def _recover_after_document_failure(exc):
	"""Put the DB back in a usable state after one document's sync failed, so the
	run can carry on with the next document. False means the run must give up.

	The lost-connection case is why this exists. ``frappe.db.rollback()`` issues
	SQL, so calling it on a dead connection raises *the same error again* — out
	of the ``except`` block that was meant to contain it. That is how a single
	document's failure aborted the entire hourly run, and it took
	``frappe.log_error`` down with it (which also needs the connection), so the
	only evidence was an RQ traceback: nothing in the Error Log, nothing in the
	Drive Sync Log."""
	if _is_lost_connection(exc):
		return _reconnect_db()
	try:
		frappe.db.rollback()
	except Exception:
		# Rollback failing for any other reason still leaves the session
		# unusable; a fresh connection is the only way to continue.
		return _reconnect_db()
	return True


# The hourly walk outgrew its own worker: at ~2,200 linked documents (1,228
# Customers + 761 Opportunities + 240 Projects as of 2026-08-28, one Drive
# round-trip per folder each) a full pass takes over an hour in the morning
# traffic window, and RQ killed the worker mid-walk — five JobTimeoutException
# rows back to back, every morning, 2026-08-25..27. The run now stops itself at
# this soft budget, records the last document it finished, and the next hourly
# run resumes from there — every document is still visited, just not
# necessarily all in the same hour. 600s of headroom under the 3600s hard
# timeout in sync_shadow_attachments absorbs one slow tree walk straddling the
# budget line. The cursor is best-effort by design: a prod deploy FLUSHDBs
# Redis, and a lost cursor merely restarts the rotation from the top.
#
# Since v1.475.0 the walk reads one whole-drive listing instead of paying a
# Drive call per folder (see _build_drive_index), so a full pass takes minutes
# and this budget is not expected to trigger. It stays as the safety net for
# the per-folder fallback in _sync_folder_shadows and for a slow Drive during
# the listing itself — which is why the deadline now starts *before* it.
SHADOW_SYNC_TIME_BUDGET = 3000
SHADOW_SYNC_CURSOR_KEY = "drive_shadow_sync_cursor"


def _get_cursor():
	"""Where the previous time-boxed run stopped, or None. Never raises — a cache
	blip must not take down the sync it exists to pace."""
	try:
		return frappe.cache().get_value(SHADOW_SYNC_CURSOR_KEY)
	except Exception:
		return None


def _set_cursor(value):
	try:
		# The TTL is hygiene, not logic: if the scheduler stops for a day the
		# stale cursor evaporates instead of steering a much later run.
		frappe.cache().set_value(SHADOW_SYNC_CURSOR_KEY, value, expires_in_sec=86400)
	except Exception:
		pass


def _clear_cursor():
	try:
		frappe.cache().delete_value(SHADOW_SYNC_CURSOR_KEY)
	except Exception:
		pass


def run_shadow_sync():
	"""Background worker: for every linked document, walk its Drive folder
	tree and create link-only shadow attachments for the files *and subfolders*
	ERPNext doesn't have yet, and flag shadows whose Drive item vanished as Stale
	(never deleting anything). One document's failure (e.g. its linked folder was
	deleted, or the DB connection dropped during its Drive walk) is logged and
	skipped — it never aborts the whole run, and a commit-per-document keeps
	finished work durable if a later one fails.

	One Google listing per run, not one per folder: the whole Shared Drive is
	read into memory first (:func:`_build_drive_index`) and every document's tree
	is walked through it. Only a linked root that is *not* in the listing pays a
	live round-trip (see :func:`_sync_folder_shadows`).

	Time-boxed against the worker's hard timeout: stops cleanly at
	``SHADOW_SYNC_TIME_BUDGET`` and resumes after the last finished document on
	the next hourly run (see the cursor notes above)."""
	settings = _settings()
	if not _sync_enabled(settings):
		return
	try:
		service, shared_drive_id = get_drive_service()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Drive Shadow Sync (service)")
		return

	# The budget covers the listing too: a slow Drive during those pages must
	# eat into the walk, not push the worker into its hard timeout.
	deadline = time.monotonic() + SHADOW_SYNC_TIME_BUDGET

	index = None
	if shared_drive_id:
		try:
			index = _build_drive_index(service, shared_drive_id)
		except Exception:
			# Degrade rather than skip the hour: with no index every document
			# takes the per-folder walk it took before the index existed.
			log_error_throttled(
				f"Drive listing failed; falling back to the per-folder walk\n{frappe.get_traceback()}",
				"Drive Shadow Sync",
				key="drive-index",
			)

	worklist = []
	for doctype, folder_field in SYNCED_DOCTYPES.items():
		if not frappe.db.has_column(doctype, folder_field):
			continue
		for row in frappe.get_all(
			doctype,
			filters={folder_field: ["is", "set"]},
			fields=["name", folder_field],
			# Deterministic order, so the cursor names the same position in the
			# next run's list that it did in this one's.
			order_by="name asc",
		):
			worklist.append((doctype, row.name, row.get(folder_field)))

	# Resume after where the previous run stopped, wrapping around so one full
	# circle still visits every document. A cursor naming a since-deleted record
	# (or none at all) starts from the top.
	cursor = _get_cursor()
	positions = [f"{doctype}/{name}" for doctype, name, _folder in worklist]
	if cursor in positions:
		start = positions.index(cursor) + 1
		worklist = worklist[start:] + worklist[:start]

	last_done = None
	drive_id_cache = {}
	for doctype, docname, folder_id in worklist:
		if time.monotonic() > deadline:
			if last_done:
				_set_cursor(last_done)
			return
		try:
			_sync_folder_shadows(service, doctype, docname, folder_id, drive_id_cache, index)
			frappe.db.commit()
		except Exception as exc:
			traceback = frappe.get_traceback()
			# Recover *before* logging: frappe.log_error writes to the DB too,
			# so on a dropped connection it would raise on its way out.
			if not _recover_after_document_failure(exc):
				# The DB is gone but Redis isn't: remember the position so the
				# next run doesn't redo the finished prefix.
				if last_done:
					_set_cursor(last_done)
				return
			# Throttled per doctype: this is the inner loop over every record
			# with a linked folder, so anything systemic (revoked service
			# account, Drive outage) writes a row per record per hourly run.
			# Keying on the doctype keeps a Customer-wide failure from
			# masking an unrelated Project one.
			log_error_throttled(
				f"Shadow sync failed for {doctype} {docname}\n{traceback}",
				"Drive Shadow Sync",
				key=doctype,
			)
		# A failed document still advances the cursor — it was logged and is by
		# contract skipped, not retried until its next turn of the rotation.
		last_done = f"{doctype}/{docname}"
	_clear_cursor()


# Google Drive's folder mime type, and a hard cap on how deep the shadow walk
# recurses — a guard against Drive-shortcut cycles and pathological nesting.
FOLDER_MIME = "application/vnd.google-apps.folder"
MAX_SHADOW_DEPTH = 10
# File.file_name is Data(140). A deep tree's path-prefixed shadow name can exceed that;
# inserting it raises CharacterLengthExceededError and fails the whole sync, so the
# shadow name is capped to this length (keeping the meaningful tail).
MAX_FILE_NAME_LENGTH = 140
# The path prefix on a nested shadow's name, and the marker on a folder's. Not "/":
# Frappe's File.set_file_name runs re.sub(r"/", "", file_name) on every insert and
# save (v16; the reason is real — file_name feeds disk paths for local files), so
# the "Design/Renderings/front.png" and "Design/" names this module built from the
# start were stored as "DesignRenderingsfront.png" and "Design" — 0 of 32,654
# production shadows had a slash on 2026-09-17, and nothing noticed because the row
# still saved. The walk recomputes every name and repairs the stored ones (see
# _sync_folder_shadows), so changing either constant renames every existing shadow
# on the next pass.
SHADOW_PATH_SEPARATOR = " › "
SHADOW_FOLDER_SUFFIX = " (folder)"
# ...and what a slash *inside a Drive item's own name* becomes. Choosing a separator
# Frappe keeps is only half the problem: "Fountain Repair / Fill Valve" and
# "Myers Mortuary - General Repairs 9/18/2025" are real Drive folder names here, so
# the assembled shadow name carries slashes this module never put there. Frappe eats
# those on insert, the repair pass below then writes the slashed name straight back
# through frappe.db.set_value — which runs no controller — and the row ends up
# holding a file_name Frappe itself would never store. 151 production rows did, and
# every one of them is a landmine: File.get_full_path() throws
# "File name cannot have /" on any row whose file_name has a path separator, and
# Frappe reaches it from validate_duplicate_entry on *other* documents' inserts (see
# _sync_folder_shadows). U+2215 DIVISION SLASH reads as a slash, is not one, and so
# comes back from set_file_name unchanged.
SHADOW_SLASH_REPLACEMENT = "∕"


def _list_folder_children(service, folder_id, drive_id):
	"""All non-trashed children — files **and** subfolders — directly inside
	``folder_id`` (following ``nextPageToken`` across pages)."""
	children, page_token = [], None
	kwargs = {
		"q": f"'{folder_id}' in parents and trashed=false",
		"fields": "nextPageToken, files(id, name, webViewLink, mimeType)",
		"pageSize": 200,
	}
	if drive_id:
		kwargs.update(
			supportsAllDrives=True,
			includeItemsFromAllDrives=True,
			corpora="drive",
			driveId=drive_id,
		)
	while True:
		if page_token:
			kwargs["pageToken"] = page_token
		result = service.files().list(**kwargs).execute(num_retries=GOOGLE_API_RETRIES)
		children.extend(result.get("files", []))
		page_token = result.get("nextPageToken")
		if not page_token:
			return children


def _walk_drive_folder(service, folder_id, drive_id, rel_path, depth, visited, items):
	"""Depth-first walk of ``folder_id``'s tree. Every descendant — files and
	subfolders alike — is appended to ``items`` as a ``(drive_file, rel_path)``
	pair, where ``rel_path`` is the names of the parent folders below the linked
	root, each followed by ``SHADOW_PATH_SEPARATOR`` ("" at the top level).
	Guards against Drive-shortcut cycles
	(``visited``) and runaway nesting (``MAX_SHADOW_DEPTH``); a subfolder that
	404s mid-walk (moved/deleted) is skipped, not fatal."""
	if depth > MAX_SHADOW_DEPTH or folder_id in visited:
		return
	visited.add(folder_id)
	try:
		children = _list_folder_children(service, folder_id, drive_id)
	except HttpError as exc:
		if exc.resp.status == 404:
			return
		raise
	for child in children:
		items.append((child, rel_path))
		if child.get("mimeType") == FOLDER_MIME:
			_walk_drive_folder(
				service, child["id"], drive_id,
				f"{rel_path}{child.get('name')}{SHADOW_PATH_SEPARATOR}", depth + 1, visited, items,
			)


def _build_drive_index(service, drive_id):
	"""Every non-trashed item in the Shared Drive — files **and** folders — from
	one flat, paginated listing, indexed by parent so the per-document walk is a
	dictionary lookup instead of a Google round-trip per folder.

	Returns ``{"children": {parent_id: [item, ...]}, "ids": {every item id}}``.

	Why this rather than the Drive Changes API: at ~2,700 linked documents the
	hourly walk was on the order of 12,000 calls and ~50 minutes to find, on
	average, less than one new file (measured 2026-09-17). The listing is a few
	dozen pages and about a minute, keeps every existing semantic (full-tree
	compare, Stale detection) and needs no persisted token — which would have to
	survive the deploy's Redis flush. Changes would save that last minute at the
	cost of a second code path. Same request shape as
	``drive_link_manager._list_all_folders``; this one keeps files too, plus the
	``webViewLink``/``mimeType`` the shadow insert needs."""
	children, ids, page_token = {}, set(), None
	kwargs = {
		"q": "trashed=false",
		"fields": "nextPageToken, files(id, name, mimeType, webViewLink, parents)",
		"pageSize": 1000,
		"supportsAllDrives": True,
		"includeItemsFromAllDrives": True,
		"corpora": "drive",
		"driveId": drive_id,
	}
	while True:
		if page_token:
			kwargs["pageToken"] = page_token
		result = service.files().list(**kwargs).execute(num_retries=GOOGLE_API_RETRIES)
		for item in result.get("files", []):
			ids.add(item["id"])
			for parent in item.get("parents") or ():
				children.setdefault(parent, []).append(item)
		page_token = result.get("nextPageToken")
		if not page_token:
			return {"children": children, "ids": ids}


def _walk_drive_index(index, folder_id, rel_path, depth, visited, items):
	"""The same depth-first walk as :func:`_walk_drive_folder` — same ``items``
	shape, same ``rel_path`` prefixing, same cycle and depth guards — read off
	the in-memory index instead of one ``files.list`` per folder."""
	if depth > MAX_SHADOW_DEPTH or folder_id in visited:
		return
	visited.add(folder_id)
	for child in index["children"].get(folder_id, ()):
		items.append((child, rel_path))
		if child.get("mimeType") == FOLDER_MIME:
			_walk_drive_index(
				index, child["id"], f"{rel_path}{child.get('name')}{SHADOW_PATH_SEPARATOR}",
				depth + 1, visited, items,
			)


def _flag_missing_drive_item(doctype, docname, drive_file_id, file_name, message,
			action="Shadow Attachment"):
	"""Record a single ``Stale`` Drive Sync Log row for a Drive item that can no
	longer be reached (a linked root folder, or a shadow's target). Idempotent —
	keyed on the Drive id, so the hourly job doesn't spam duplicate rows."""
	if frappe.db.exists("Drive Sync Log", {
		"action": action,
		"status": "Stale",
		"drive_file_id": drive_file_id,
	}):
		return
	log_sync(
		action, "Stale",
		reference_doctype=doctype, reference_name=docname,
		file_name=file_name, drive_file_id=drive_file_id, error=message,
	)


def _flag_missing_root_folder(doctype, docname, folder_id):
	"""The linked root folder itself is unreachable: log it once *and* stamp the
	record, so the "Open Drive Folder" button stops offering a link into a Google
	404. The hourly walk gets here first for documents it syncs; the daily
	:func:`run_drive_link_reconcile` covers the rest."""
	_flag_missing_drive_item(doctype, docname, folder_id, None, FOLDER_GONE_MSG)
	set_folder_missing(doctype, docname, 1)


def _shadow_display_name(drive_file, rel_path):
	"""The ``File.file_name`` a Drive item gets: its path below the linked root,
	joined with ``SHADOW_PATH_SEPARATOR`` so the flat attachment list stays
	legible, ``SHADOW_FOLDER_SUFFIX`` on folders, capped to the Data(140) limit
	keeping the tail (the real file name is more useful than the leading path).
	Must come back from Frappe's own ``set_file_name`` unchanged: the walk
	compares the stored name against this, and a name Frappe rewrites would be
	"repaired" again on every pass — which here means written back at db level,
	past the very validation that rewrote it. Hence ``SHADOW_SLASH_REPLACEMENT``:
	the separator is ours to choose, but the Drive item's own name is not."""
	name = f"{rel_path}{drive_file.get('name')}"
	if drive_file.get("mimeType") == FOLDER_MIME:
		name += SHADOW_FOLDER_SUFFIX
	name = name.replace("/", SHADOW_SLASH_REPLACEMENT)
	if len(name) > MAX_FILE_NAME_LENGTH:
		name = "..." + name[-(MAX_FILE_NAME_LENGTH - 3):]
	return name


def _sync_folder_shadows(service, doctype, docname, folder_id, drive_id_cache, index=None):
	items = []
	if index is not None and folder_id in index["ids"]:
		# The linked root is in the Shared Drive listing, so its whole tree —
		# files and subfolders, nested — is already in memory: this document
		# costs no Google round-trip at all.
		_walk_drive_index(index, folder_id, "", 0, set(), items)
	else:
		# Absent from the listing (or no listing) means gone, trashed, or outside
		# the configured Shared Drive — and only Google can say which. So this
		# document takes the per-folder walk the sync always used, unchanged: a
		# 404 on the root flags it missing (the deleted-folder case that crashed
		# PRJ-00694 every hour), anything else is walked live. On production
		# every linked folder is in the Shared Drive, so this runs for the
		# handful of dead links only.
		if folder_id not in drive_id_cache:
			try:
				drive_id_cache[folder_id] = _drive_id_of(service, folder_id)
			except HttpError as exc:
				if exc.resp.status == 404:
					_flag_missing_root_folder(doctype, docname, folder_id)
					return
				raise
		try:
			_walk_drive_folder(service, folder_id, drive_id_cache[folder_id], "", 0, set(), items)
		except HttpError as exc:
			if exc.resp.status == 404:
				_flag_missing_root_folder(doctype, docname, folder_id)
				return
			raise

	drive_ids = [f["id"] for f, _rel in items]

	# Everything ERPNext already knows about (uploads we mirrored + shadows),
	# keyed on the stamped Drive id — covers both files and folders.
	known_ids = set(
		frappe.get_all(
			"File",
			filters={"custom_drive_file_id": ["in", drive_ids]},
			pluck="custom_drive_file_id",
		)
		if drive_ids
		else []
	)

	# One name per item, computed from the walk: used for the new shadows below
	# and to repair the existing ones after them.
	wanted = {
		drive_file["id"]: _shadow_display_name(drive_file, rel_path) for drive_file, rel_path in items
	}

	for drive_file, _rel_path in items:
		if drive_file["id"] in known_ids:
			continue
		# An item can be reached twice in one walk (a shortcut loop); the first
		# insert is the only one.
		known_ids.add(drive_file["id"])
		# Link-only, files and folders alike — no bytes are copied.
		display_name = wanted[drive_file["id"]]
		# Insert unattached, then link via db_set. Inserting with attached_to_*
		# set fires File.after_insert -> create_attachment_record, which adds an
		# "Attachment" comment to the reference doc and publishes realtime per
		# file — that per-shadow overhead is what timed the job out mid-insert
		# (PRJ-00275), and on a first-time sync it spams the document timeline
		# with one "Added <file>" comment per shadow. db_set runs no hooks.
		shadow = frappe.get_doc({
			"doctype": "File",
			"file_name": display_name,
			"file_url": drive_file.get("webViewLink"),
			"is_private": 1,
			"custom_drive_file_id": drive_file["id"],
		})
		shadow.flags.ignore_permissions = True
		# A shadow copies no bytes, so File.generate_content_hash() returns early
		# for it (is_remote_file) and content_hash stays NULL — on which
		# validate_duplicate_entry happily builds the filter
		# {"content_hash": None, "is_private": 1}. That is not a duplicate check,
		# it is "any private file with no hash": 34,437 rows in production, of
		# which frappe.db.get_value returns whichever is *newest* (its default
		# order_by is "creation", and Frappe's query engine reads a direction-less
		# order_by as DESC). Frappe then loads that unrelated row and calls
		# exists_on_disk() on it — and if its file_name holds a path separator,
		# get_full_path() throws and the insert dies for a reason that has nothing
		# to do with the file being inserted. That is exactly what happened on
		# 2026-09-18: an 11:02 shadow was written with a slashed name, became the
		# newest hashless private File, and from 12:02 every shadow insert threw
		# — self-sealing, because the poisoned row could only stop being the
		# newest if an insert succeeded. Duplicate detection means nothing for a
		# link-only row, so don't run it: the walk's own custom_drive_file_id
		# check above is what keeps shadows unique.
		shadow.flags.ignore_duplicate_entry_error = True
		shadow.insert(ignore_permissions=True)
		shadow.db_set("attached_to_doctype", doctype, update_modified=False)
		shadow.db_set("attached_to_name", docname, update_modified=False)
		log_sync(
			"Shadow Attachment", "Success",
			reference_doctype=doctype, reference_name=docname,
			file_name=display_name, drive_file_id=drive_file["id"],
			drive_link=drive_file.get("webViewLink"),
		)

	# Stale detection and name repair, in one pass over this document's shadows.
	# A shadow whose Drive item is no longer anywhere in the tree is flagged once
	# (deletions never propagate). One that is still there but whose stored name
	# differs from what the walk would name it today is renamed in place: that is
	# how a file renamed or moved within the tree keeps its shadow current, and
	# how the flat names Frappe's slash-stripping left behind get repaired.
	shadows = frappe.get_all(
		"File",
		filters={
			"attached_to_doctype": doctype,
			"attached_to_name": docname,
			"custom_drive_file_id": ["is", "set"],
			"file_url": ["like", "%drive.google.com%"],
		},
		fields=["name", "file_name", "custom_drive_file_id"],
	)
	for shadow_row in shadows:
		wanted_name = wanted.get(shadow_row.custom_drive_file_id)
		if wanted_name is None:
			_flag_missing_drive_item(
				doctype, docname, shadow_row.custom_drive_file_id, shadow_row.file_name,
				"The Drive file behind this shadow attachment was moved or deleted.",
			)
		elif shadow_row.file_name != wanted_name:
			# A db-level write: no hooks, no timeline comment, no modified bump —
			# the same reasons the insert above links via db_set.
			frappe.db.set_value(
				"File", shadow_row.name, "file_name", wanted_name, update_modified=False
			)


# ------------------------------------------------------------------ link reconciliation

# Check field stamped on the record when its linked folder can no longer be
# reached. Deliberately separate from ``custom_drive_folder_id``: the id is kept
# so a restored folder can be recognised, and so the Drive Link Manager can still
# show what the record used to point at.
MISSING_FLAG_FIELD = "custom_drive_folder_missing"

FOLDER_GONE_MSG = (
	"The linked Drive folder no longer exists or is not shared with the "
	"service account."
)
FOLDER_TRASHED_MSG = "The linked Drive folder is in the Drive trash."


def _drive_configured(settings=None):
	"""Whether Drive is set up at all. Deliberately *not* ``_sync_enabled``: the
	"Open Drive Folder" button works whether or not attachment sync is on, so its
	links need reconciling either way. Truthiness on the raw Password field is
	safe — the placeholder is non-empty exactly when a key is stored."""
	settings = settings or _settings()
	return bool(settings.get("service_account_json"))


def reconcile_drive_links():
	"""Daily scheduler entry: hand the linked-folder probe to a long worker.

	782 linked records at a Drive round-trip each will not fit a 300s worker, and
	this is the same shape of walk as the shadow sync — so it gets the same
	treatment."""
	if not _drive_configured():
		return
	frappe.enqueue(
		"erpnext_enhancements.google_drive.drive_sync.run_drive_link_reconcile",
		queue="long",
		timeout=3600,
	)


def _probe_folder(service, folder_id, shared_drive_id):
	"""``(gone, reason)`` for one linked folder id.

	Trashed counts as gone. A folder in the Shared Drive trash still resolves for
	the API, but it is not a place a user can be sent — and "can I send someone
	here" is the only question the button needs answered."""
	meta = get_folder_meta(service, folder_id, shared_drive_id)
	if meta is None:
		return True, FOLDER_GONE_MSG
	if meta.get("trashed"):
		return True, FOLDER_TRASHED_MSG
	return False, None


def set_folder_missing(doctype, docname, missing):
	"""Set the record's missing-folder flag; True when it actually changed.

	Column-guarded: scheduler jobs run during ERPNext's own test bootstrap, before
	this app's custom fields exist."""
	if not frappe.db.has_column(doctype, MISSING_FLAG_FIELD):
		return False
	current = cint(frappe.db.get_value(doctype, docname, MISSING_FLAG_FIELD))
	if current == cint(missing):
		return False
	frappe.db.set_value(
		doctype, docname, MISSING_FLAG_FIELD, cint(missing), update_modified=False
	)
	return True


def _clear_stale_log_rows(drive_file_id):
	"""Mark a Drive id's ``Stale`` rows consumed once the folder is reachable
	again, so a later disappearance logs a fresh one — ``_flag_missing_drive_item``
	dedupes on the id and would otherwise stay silent forever. ``Skipped`` is the
	same "this row has been dealt with" status :func:`retry_failed_syncs` uses."""
	for name in frappe.get_all(
		"Drive Sync Log",
		filters={"status": "Stale", "drive_file_id": drive_file_id},
		pluck="name",
	):
		frappe.db.set_value("Drive Sync Log", name, "status", "Skipped", update_modified=False)


def run_drive_link_reconcile():
	"""Background worker: probe every record's linked Drive folder and record on
	the record itself whether it is still there.

	The shadow sync already noticed dead folders, but only for documents it
	happened to walk, and only ever wrote the fact to the Drive Sync Log — nothing
	put it back on the record. So the "Open Drive Folder" button kept offering a
	link to a folder Google answers 404 for, with no way for the form to know
	(PRJ-00706, PRJ-00695, CRM-OPP-2026-00113). This closes that loop: the flag
	lives on the record, so the button reads it for free instead of paying a Drive
	round-trip per click.

	Both directions are applied. A folder restored from the Shared Drive trash, or
	re-shared with the service account, clears its own flag on the next run.

	Failure containment follows the shadow sync's contract: one record's failure is
	logged and skipped, never fatal to the run, and the DB is put back into a
	usable state *before* anything is written — see
	:func:`_recover_after_document_failure`.
	"""
	settings = _settings()
	if not _drive_configured(settings):
		return
	try:
		service, shared_drive_id = get_drive_service()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Drive Link Reconcile (service)")
		return

	checked = newly_missing = restored = 0
	for doctype, folder_field in SYNCED_DOCTYPES.items():
		if not frappe.db.has_column(doctype, folder_field):
			continue
		for row in frappe.get_all(
			doctype, filters={folder_field: ["is", "set"]}, fields=["name", folder_field]
		):
			folder_id = row.get(folder_field)
			try:
				gone, reason = _probe_folder(service, folder_id, shared_drive_id)
				if gone:
					if set_folder_missing(doctype, row.name, 1):
						newly_missing += 1
					_flag_missing_drive_item(
						doctype, row.name, folder_id, None, reason, action="Reconcile Link"
					)
					frappe.db.commit()
				elif set_folder_missing(doctype, row.name, 0):
					_clear_stale_log_rows(folder_id)
					restored += 1
					frappe.db.commit()
				checked += 1
			except Exception as exc:
				traceback = frappe.get_traceback()
				# Recover *before* logging: frappe.log_error writes to the DB too,
				# so on a dropped connection it would raise on its way out.
				if not _recover_after_document_failure(exc):
					return
				frappe.log_error(
					f"Drive link reconcile failed for {doctype} {row.name}\n{traceback}",
					"Drive Link Reconcile",
				)

	log_sync(
		"Reconcile Link", "Success",
		file_name=f"Checked {checked} — {newly_missing} newly missing, {restored} restored",
	)


@frappe.whitelist(methods=["POST"])
def check_drive_links():
	"""Settings-form button: run the linked-folder reconciliation now instead of
	waiting for the daily pass — the point of finding a dead link is usually that
	someone is looking at it right now."""
	frappe.only_for("System Manager")
	frappe.enqueue(
		"erpnext_enhancements.google_drive.drive_sync.run_drive_link_reconcile",
		queue="long",
		timeout=3600,
	)
	return {"status": "queued"}


# ------------------------------------------------------------------ retries


def retry_failed_syncs():
	"""Daily scheduler job: re-enqueue Failed Drive Sync Log rows that carry a
	retry payload, up to MAX_RETRY_ATTEMPTS. The shadow sync needs no retry —
	it is naturally idempotent and runs hourly."""
	rows = frappe.get_all(
		"Drive Sync Log",
		filters={
			"status": "Failed",
			"attempts": ["<", MAX_RETRY_ATTEMPTS],
			"payload": ["is", "set"],
		},
		fields=["name", "payload"],
		limit_page_length=200,
	)
	for row in rows:
		try:
			payload = json.loads(row.payload)
			if not payload.get("method", "").startswith("erpnext_enhancements."):
				continue
			frappe.enqueue(payload["method"], queue="long", **(payload.get("kwargs") or {}))
			# Mark the old row consumed so it isn't re-enqueued tomorrow; the
			# retried job writes a fresh row with the bumped attempt count.
			frappe.db.set_value("Drive Sync Log", row.name, "status", "Skipped", update_modified=False)
		except Exception:
			frappe.log_error(
				f"Drive sync retry failed for log {row.name}\n{frappe.get_traceback()}",
				"Drive Sync Retry",
			)


# ------------------------------------------------------------------ tools


@frappe.whitelist()
def test_connection():
	"""Settings-form button: validate the service-account JSON, the Drive API,
	and access to every configured Drive/folder. Returns per-check results."""
	frappe.only_for("System Manager")
	settings = frappe.get_single("Project Folder Google Drive Settings")
	checks = []
	client_email = None

	# Not settings.get(...): the field is a Password and returns a placeholder.
	from erpnext_enhancements.google_drive.drive_utils import get_service_account_info

	try:
		client_email = (get_service_account_info() or {}).get("client_email")
		checks.append({"check": "Service Account JSON parses", "ok": bool(client_email),
					"detail": client_email or "no client_email key"})
	except Exception as e:
		checks.append({"check": "Service Account JSON parses", "ok": False, "detail": str(e)})
		return {"service_account": None, "checks": checks}

	try:
		service, _drive = get_drive_service()
		service.about().get(fields="user").execute()
		checks.append({"check": "Drive API reachable", "ok": True, "detail": "authenticated"})
	except Exception as e:
		checks.append({"check": "Drive API reachable", "ok": False, "detail": str(e)[:300]})
		return {"service_account": client_email, "checks": checks}

	def check_id(label, file_id):
		if not file_id:
			checks.append({"check": label, "ok": None, "detail": "not configured"})
			return
		try:
			meta = service.files().get(
				fileId=file_id, fields="id, name, driveId", supportsAllDrives=True
			).execute()
			checks.append({"check": label, "ok": True, "detail": meta.get("name") or file_id})
		except Exception as e:
			checks.append({
				"check": label, "ok": False,
				"detail": f"Not accessible — add {client_email} to the Shared Drive. ({str(e)[:160]})",
			})

	check_id("Shared Drive accessible", (settings.get("shared_drive_id") or "").strip())
	check_id("Call Recordings folder accessible", (settings.get("call_recordings_folder_id") or "").strip())
	return {"service_account": client_email, "checks": checks}


@frappe.whitelist(methods=["POST"])
def backfill_drive_links():
	"""Settings-form button: queue the backfill that links existing Customers
	and Projects to their already-existing Drive folders by name (never
	creates folders)."""
	frappe.only_for("System Manager")
	frappe.enqueue(
		"erpnext_enhancements.google_drive.drive_sync.run_backfill_drive_links",
		queue="long",
	)
	return {"status": "queued"}


def run_backfill_drive_links():
	"""Find-by-name backfill: Customer folders at the Shared Drive root,
	Project folders inside their customer's folder (matched by the
	"<name> <project_name>" convention, then by project_name alone)."""
	try:
		service, shared_drive_id = get_drive_service()
		if not shared_drive_id:
			return
		linked = {"Customer": 0, "Project": 0}

		customers = frappe.get_all(
			"Customer",
			filters={"custom_drive_folder_id": ["is", "not set"]},
			fields=["name", "customer_name"],
		)
		customer_folder_ids = {}
		for customer in customers:
			label = customer.customer_name or customer.name
			folder_id = find_folder(service, label, shared_drive_id, shared_drive_id)
			if folder_id:
				frappe.db.set_value(
					"Customer", customer.name, "custom_drive_folder_id", folder_id,
					update_modified=False,
				)
				customer_folder_ids[customer.name] = folder_id
				linked["Customer"] += 1

		projects = frappe.get_all(
			"Project",
			filters={"custom_drive_folder_id": ["is", "not set"], "customer": ["is", "set"]},
			fields=["name", "project_name", "customer"],
		)
		for project in projects:
			parent = customer_folder_ids.get(project.customer) or frappe.db.get_value(
				"Customer", project.customer, "custom_drive_folder_id"
			)
			if not parent:
				continue
			folder_id = None
			for candidate in (f"{project.name} {project.project_name}", project.project_name, project.name):
				if candidate:
					folder_id = find_folder(service, candidate, parent, shared_drive_id)
					if folder_id:
						break
			if folder_id:
				frappe.db.set_value(
					"Project", project.name, "custom_drive_folder_id", folder_id,
					update_modified=False,
				)
				linked["Project"] += 1

		frappe.db.commit()
		log_sync(
			"Backfill", "Success",
			file_name=f"Linked {linked['Customer']} customers, {linked['Project']} projects",
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Drive Backfill")
		log_sync("Backfill", "Failed", error=frappe.get_traceback())
