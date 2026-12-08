"""Add Project Files: uploads from the Project form that go to Google Drive first (v1.888.0).

The operations manager, 2026-12-08: a button on the Project form's Details tab "to make uploading
project files and photos easier", where "the original upload should go to Google Drive then be
linked to in ERPNext", so a file exists once, in the project's Drive folder, and the Project shows it
once.

## How an upload travels

The button's dialog (``public/js/project_enhancements/project_files_upload.js``) posts each file to
Frappe's own ``/api/method/upload_file`` with ``method`` set to :func:`receive_project_file`. That is
deliberate: ``upload_file`` checks write permission on the Project, reassembles a file sent in
chunks (frappe 16.61 ``handler.upload_file``, 25 MB per chunk by default), and then hands the bytes
to us in ``frappe.local.uploaded_file`` **without writing a File row or keeping them on disk**. The
dialog never sends ``optimize``, so a photo reaches Drive at full size (Frappe's own uploader ticks
Optimize for every image over 200 KB and shrinks it to 1024x768).

:func:`receive_project_file` then:

1. asks Frappe's own refusals first (:func:`_precheck`: the extension list in System Settings and
   the attachment limit), so a file Frappe would refuse never reaches Drive;
2. finds the project's Drive folder, and creates it when the project has none yet
   (:func:`ensure_project_folder`, ``<customer folder>/<project id> - <project name>`` plus the
   standard subfolders, the same layout the Opportunity hand-off and the Drive Link Manager make);
3. picks the subfolder (:func:`resolve_target`): what the person chose, or by default photos and
   videos to ``Project Management/Pictures`` and everything else to the project folder itself;
4. uploads the bytes there with the service account, tagged with the upload's key;
5. inserts a link-only ``File`` on the Project: ``file_url`` is the Drive ``webViewLink``,
   ``custom_drive_file_id`` the Drive id, no bytes in ERPNext. This is the same shape the hourly
   shadow sync gives a file it finds in Drive (``drive_sync._sync_folder_shadows``), named the same
   way (:func:`drive_sync._shadow_display_name`), and the shadow walk skips every Drive id a File
   already carries. So the Project shows the file once, now and after every later walk.

## Locks: short, and never across the upload

Nothing holds the Project's row lock while bytes go to Google; a Project save would wait behind it
for the whole upload. Two short critical sections instead, each a MariaDB named lock
(:func:`_named_lock`, ``GET_LOCK``: held by the connection, gone with it if the worker dies, and
invisible to everything that does not ask for it):

* **folder**, only when the project has no folder yet, around making one, so two uploads at once
  make one folder. The link is written only if the field is still blank
  (``folder_link_guard.claim_folder_link``, which the Opportunity hand-off uses too), so neither
  writer replaces a folder the other linked.
* **names**, after the upload, around choosing the file's final name and inserting its File. The
  name is guessed before the upload and settled here; when another upload took it meanwhile, the
  Drive file is renamed (``image (2).jpg``).

Each section commits before it reads. Frappe opens a REPEATABLE READ transaction, so without that a
read after waiting would still show the table as it was before the wait, and on MariaDB 11.6 and
later (``innodb_snapshot_isolation``) a write to a row someone changed since fails outright.

## Retrying is safe

A failure the person sees may have succeeded: a gateway timeout, or an answer lost on a phone's
connection, while the worker carried on. The dialog sends one ``upload_key`` per file and keeps it
when the person presses Retry, and the server makes a repeated key a no-op:

* the key is stored on the File (``custom_drive_upload_key``), and a request whose key is already
  on one of the project's files returns that file;
* a named lock on the key makes a retry that arrives while the first try is still running wait for
  it, or say it is still being saved, instead of sending the file twice;
* the key also travels with the file into Drive (``appProperties``), and a try whose earlier
  attempt reached Drive but never wrote its File links that Drive file instead of uploading again.
  The key alone is not trusted: the Drive copy must also have the same size and MD5 as the bytes in
  hand (:func:`_same_bytes`), or the bytes are sent as a new file;
* if the hourly shadow walk got to that Drive file first, its shadow File *is* the file: the retry
  (or the sweep) attaches that row to the Project if the walk was killed before it could, gives it
  the key and returns it, rather than adding a second row for the same Drive file, which the walk
  would then rename to match a Drive name it had just changed (:func:`_file_with_drive_id`,
  :func:`_adopt`). The sweep then deletes the held row through ``frappe.delete_doc``, so the
  Project's timeline says it was removed and its bytes go after the commit;
* a held file is committed before the key's lock is let go, so the retry that gets the lock next
  finds it.

## When Drive does not answer

The file is never lost and never refused for Drive's sake. :func:`_hold_in_erpnext` saves it as an
ordinary **private** File on the Project with ``custom_drive_pending_folder`` set to the folder it
was meant for (and the upload's key), and the person is told it will move.
:func:`move_pending_project_files` runs every 10 minutes and moves each held file into Drive,
turning the same File row into a Drive link and deleting the local copy (:func:`move_held_file`).
The state lives in the database, not in a queued job, so a deploy's Redis ``FLUSHDB`` (which
destroys every queued job) cannot lose one. The move reads the bytes off disk as they are, and
carries the upload's key into Drive, so a move a crash interrupted after the upload links that
upload next time instead of making a second copy.

A file that cannot move waits longer each time (``custom_drive_pending_retry_at``, from 10 minutes
up to a day), so one stuck file never fills the sweep's batch. A project whose linked folder is
flagged missing is left out of the sweep altogether: nothing moves until a System Manager relinks
it in the Drive Link Manager, and then everything held for it moves on the next run. The rule is
the upload's own (:func:`_project_folder_row`): a flag on a project with **no** folder linked blocks
nothing, because its first move makes the folder and clears the flag.

``drive_sync.on_file_attached`` (the old mirror, which copies an ordinary attachment to Drive and
keeps the bytes in ERPNext too) skips a held file, so a held file goes to Drive once, into the
folder that was chosen, and does not also keep a copy here.

## Upstream limit

Frappe writes every upload, chunked or not, through one temporary file per file name (frappe
16.61 ``handler.upload_file``: ``.temp-<file name>`` in the private files folder, written, read
back and deleted), shared by every upload on the site. Two people sending files of the same name at
the same moment can mix their bytes or fail one upload. The dialog makes that unlikely by naming a
camera's generic ``image.jpg`` after the time it was taken, and a failed row's Retry is safe; the
collision itself cannot be closed from this app.

## What this does not change

The form's own attach and drag-and-drop are untouched: those files are still stored in ERPNext and
mirrored to the project folder by ``drive_sync``. Files already on a Project stay where they are.
"""

import hashlib
import io
import mimetypes
import re
import time
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime

from erpnext_enhancements.google_drive.drive_sync import (
	GOOGLE_API_RETRIES,
	MISSING_FLAG_FIELD,
	SHADOW_PATH_SEPARATOR,
	SYNCED_DOCTYPES,
	_shadow_display_name,
	_sync_enabled,
	log_sync,
	set_folder_missing,
)
from erpnext_enhancements.google_drive.drive_utils import (
	create_folder,
	create_project_subfolders,
	find_folder,
	get_drive_service,
	project_folder_paths,
)
from erpnext_enhancements.google_drive.folder_link_guard import claim_folder_link
from erpnext_enhancements.utils.error_throttle import log_error_throttled

#: The File field that marks a file the button kept in ERPNext because Drive did not take it. It
#: holds the folder the file is waiting for (``ROOT_TARGET`` for the project folder itself);
#: empty means nothing is waiting.
PENDING_FIELD = "custom_drive_pending_folder"

#: The File field holding the key the dialog sent with the upload (see "Retrying is safe").
KEY_FIELD = "custom_drive_upload_key"

#: How many times the sweep has failed to move a held file, and when it may try again.
ATTEMPTS_FIELD = "custom_drive_pending_attempts"
RETRY_AT_FIELD = "custom_drive_pending_retry_at"

#: Minutes a held file waits after each failed move: the last value repeats.
RETRY_MINUTES = (10, 30, 60, 180, 360, 720, 1440)

#: The Drive ``appProperties`` key the upload's key travels under.
DRIVE_KEY_PROPERTY = "ee_upload_key"

#: What a key from the dialog must look like. Anything else is ignored rather than refused (an old
#: tab sends none), and the pattern keeps the key safe inside a Drive search query.
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

FOLDER_FIELD = SYNCED_DOCTYPES["Project"]

#: Seconds each named lock is waited for. A retry waits for its first try only briefly: the person
#: is told it is still being saved. Making a folder takes a dozen Drive calls.
UPLOAD_LOCK_WAIT = 10
NAMES_LOCK_WAIT = 30
FOLDER_LOCK_WAIT = 45

#: ``target`` values the dialog sends: ``AUTO_TARGET`` lets :func:`resolve_target` choose,
#: ``ROOT_TARGET`` is the project folder itself, anything else must be one of
#: :func:`drive_utils.project_folder_paths`. Not "" for Automatic: a Select option with an empty
#: value reads as "nothing chosen" in Frappe's controls.
AUTO_TARGET = "auto"
ROOT_TARGET = "/"

#: Where a photo or a video goes when the person leaves the folder on Automatic.
PICTURES_PATH = "Project Management/Pictures"

#: The parent folder of a project that has no customer. The same name ``drive_link_manager``'s
#: "Create New" uses, so the two never make two such folders.
UNKNOWN_CUSTOMER = "Unknown Customer"

#: The largest file the button takes. The whole file is in the web worker's memory while it goes
#: to Google (``upload_file`` reads the reassembled chunks back as bytes before it calls us), and a
#: worker is killed after 120 s (``infra/configs/gunicorn.conf.py``). Production allows 1,000 MB
#: uploads in System Settings; a video that size belongs straight in the Drive folder, where the
#: hourly shadow sync links it to the Project. Frappe's own limit applies when it is lower.
MAX_UPLOAD_BYTES = 300 * 1024 * 1024

#: Bytes per request to Google. A multiple of 256 KB, as Drive's resumable protocol requires; a
#: failed chunk is retried on its own instead of the whole file.
DRIVE_CHUNK_BYTES = 10 * 1024 * 1024

#: How long one run of the held-file sweep may take before it stops, so it finishes well inside
#: the long queue's timeout; whatever is left waits for the next run.
SWEEP_TIME_BUDGET = 1200
SWEEP_BATCH = 50
SWEEP_JOB_ID = "erpnext_enhancements:move_pending_project_files"

MEDIA_TYPES = ("image/", "video/")


class DriveNotReady(Exception):
	"""Drive cannot take the file right now: not set up, or the project's folder is missing.

	``folder_missing`` means Google answered 404 for the project folder itself. The caller sets the
	record's missing flag *after* its rollback (:func:`flag_missing_folder`): set inside the failed
	attempt, the flag would be rolled back with it and never reach the form."""

	def __init__(self, message, project=None, folder_missing=False):
		super().__init__(message)
		self.project = project
		self.folder_missing = folder_missing


class LockBusy(Exception):
	"""Another request held a named lock this one needed for longer than it would wait."""


def flag_missing_folder(exc):
	"""After a rollback: stamp the project whose folder Google could not find. The daily
	``drive_sync.reconcile_drive_links`` clears the flag again if the folder turns out to exist."""
	if isinstance(exc, DriveNotReady) and exc.folder_missing and exc.project:
		set_folder_missing("Project", exc.project, 1)


# ------------------------------------------------------------------ named locks


def _lock_name(kind, key):
	"""MariaDB named locks are server-wide and at most 64 characters, and a bench can hold several
	sites on one server: the site, the kind and the key are hashed into one short, fixed-length
	name (as ``inventory_enhancements.reorder_board.lock_name`` does)."""
	site = getattr(getattr(frappe, "local", None), "site", None) or ""
	digest = hashlib.sha1(f"{site}\n{kind}\n{key}".encode()).hexdigest()[:40]
	return f"ee_pf:{digest}"


def _acquire(kind, key, wait):
	"""The lock's name when this connection now holds it, else None."""
	name = _lock_name(kind, key)
	got = frappe.db.sql("select get_lock(%s, %s)", (name, wait))
	return name if got and got[0] and cint(got[0][0]) == 1 else None


def _release(name):
	if not name:
		return
	try:
		frappe.db.sql("select release_lock(%s)", (name,))
	except Exception:
		# The lock is the connection's: it goes with it at the end of the request anyway.
		pass


@contextmanager
def _named_lock(kind, key, wait):
	name = _acquire(kind, key, wait)
	if not name:
		raise LockBusy(f"The {kind} lock was busy")
	try:
		yield
	finally:
		_release(name)


# ------------------------------------------------------------------ choosing the folder


def _segments(path):
	return [part.strip() for part in (path or "").split("/") if part.strip()]


def _media_type(filename):
	return (mimetypes.guess_type(filename or "")[0] or "").lower()


def is_media(filename):
	"""A photo or a video, judged by its name (all a browser upload reliably carries)."""
	media_type = _media_type(filename)
	if media_type.startswith(MEDIA_TYPES):
		return True
	# mimetypes knows neither on every Python build; phones send both.
	name = (filename or "").lower()
	return "." in name and name.rsplit(".", 1)[-1] in ("heic", "heif", "mov", "m4v", "3gp")


def upload_targets(project_type=None):
	"""The folder choices the dialog offers, in the order it shows them."""
	paths = project_folder_paths(project_type)
	choices = [
		{"value": AUTO_TARGET, "label": _("Automatic")},
		{"value": ROOT_TARGET, "label": _("Project folder")},
	]
	for path in paths:
		choices.append({"value": path, "label": SHADOW_PATH_SEPARATOR.join(_segments(path))})
	return choices


def resolve_target(target, filename, project_type=None):
	"""The folder, below the project folder, a file goes to: ``""`` for the project folder itself,
	else a ``/``-separated path from the template. A value the template does not hold (an old tab,
	a hand-made request) is treated as Automatic rather than trusted as a path."""
	target = (target or "").strip()
	paths = project_folder_paths(project_type)
	if target == ROOT_TARGET:
		return ""
	if target and target in paths:
		return "/".join(_segments(target))
	if is_media(filename) and PICTURES_PATH in paths:
		return PICTURES_PATH
	return ""


# ------------------------------------------------------------------ names


def _split_name(filename):
	if "." in filename[1:]:
		stem, ext = filename.rsplit(".", 1)
		return stem, "." + ext
	return filename, ""


def clean_filename(filename):
	"""The file's own name, without any folder part a browser sent and never blank."""
	name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
	return name or "file"


def _display_name(filename, target_path):
	rel_path = "".join(segment + SHADOW_PATH_SEPARATOR for segment in _segments(target_path))
	return _shadow_display_name({"name": filename, "mimeType": ""}, rel_path)


def unique_names(project, filename, target_path, exclude=None):
	"""``(drive_name, file_name)``: the name the file gets in Drive and the ``File.file_name`` it
	gets on the Project, which is the Drive name behind its path (as the shadow sync names it).

	Unique among the Project's files, because Frappe's form sidebar draws one row per
	``file_name`` and its delete removes every file of that name (frappe 16.61 attachments.js
	``render_attachments`` and ``add_attachment``). A phone names every camera shot ``image.jpg``,
	so a second one would otherwise vanish behind the first: it becomes ``image (2).jpg``."""
	filename = clean_filename(filename)
	stem, ext = _split_name(filename)
	for attempt in range(1, 1000):
		drive_name = filename if attempt == 1 else f"{stem} ({attempt}){ext}"
		display = _display_name(drive_name, target_path)
		filters = {"attached_to_doctype": "Project", "attached_to_name": project, "file_name": display}
		if exclude:
			filters["name"] = ["!=", exclude]
		if not frappe.db.exists("File", filters):
			return drive_name, display
	# A thousand files of one name: give up on counting, the clock is unique enough.
	drive_name = f"{stem} ({int(time.time())}){ext}"
	return drive_name, _display_name(drive_name, target_path)


# ------------------------------------------------------------------ folders


def _drive_configured():
	settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
	return bool(settings.get("service_account_json") and settings.get("shared_drive_id"))


def _shadow_sync_on():
	"""Whether the hourly shadow sync runs ("Enable Attachment Sync"), and so whether a file put
	straight into the Drive folder shows on the project by itself."""
	try:
		return _sync_enabled()
	except Exception:
		return False


def _customer_folder(service, shared_drive_id, customer):
	"""The folder a new project folder goes in: the customer's linked folder when it has a live
	one, else the customer's folder found or made by name (``provision_customer_folder`` names it by
	``customer_name``), else ``UNKNOWN_CUSTOMER``."""
	label = UNKNOWN_CUSTOMER
	if customer:
		if frappe.db.has_column("Customer", FOLDER_FIELD):
			fields = [FOLDER_FIELD, "customer_name"]
			if frappe.db.has_column("Customer", MISSING_FLAG_FIELD):
				fields.append(MISSING_FLAG_FIELD)
			row = frappe.db.get_value("Customer", customer, fields, as_dict=True) or {}
			if row.get(FOLDER_FIELD) and not cint(row.get(MISSING_FLAG_FIELD)):
				return row.get(FOLDER_FIELD)
			label = row.get("customer_name") or customer
		else:
			label = frappe.db.get_value("Customer", customer, "customer_name") or customer
	folder_id = find_folder(service, label, shared_drive_id, shared_drive_id)
	if not folder_id:
		folder_id, _link = create_folder(service, label, shared_drive_id, shared_drive_id)
	return folder_id


def _project_folder_row(project):
	fields = ["name", FOLDER_FIELD, "project_name", "customer", "project_type"]
	if frappe.db.has_column("Project", MISSING_FLAG_FIELD):
		fields.append(MISSING_FLAG_FIELD)
	row = frappe.db.get_value("Project", project, fields, as_dict=True)
	if not row:
		raise DriveNotReady(f"Project {project} does not exist")
	if row.get(FOLDER_FIELD) and cint(row.get(MISSING_FLAG_FIELD)):
		raise DriveNotReady("The project's Drive folder is missing")
	return row


def ensure_project_folder(project, service, shared_drive_id):
	"""The project's Drive folder id, made now if the project has none.

	Reads without a lock: a project with a folder, which is nearly every upload, takes none. Only
	making a folder is locked (the *folder* named lock), so two uploads at once make one folder, and
	an existing folder of the same name under the customer is linked rather than duplicated. A
	project whose linked folder is flagged missing gets no new one: that link is fixed in the Drive
	Link Manager, and until then its uploads are held (:class:`DriveNotReady`)."""
	row = _project_folder_row(project)
	if row.get(FOLDER_FIELD):
		return row.get(FOLDER_FIELD)

	with _named_lock("folder", project, FOLDER_LOCK_WAIT):
		# Another upload may have made it while this one waited. Commit first, or the read would
		# still show the row as it was before the wait.
		frappe.db.commit()
		row = _project_folder_row(project)
		if row.get(FOLDER_FIELD):
			return row.get(FOLDER_FIELD)

		parent = _customer_folder(service, shared_drive_id, row.get("customer"))
		folder_name = f"{row.name} - {row.get('project_name') or ''}".strip(" -")
		folder_id = find_folder(service, folder_name, parent, shared_drive_id)
		if not folder_id:
			folder_id, _link = create_folder(service, folder_name, parent, shared_drive_id)
		create_project_subfolders(service, folder_id, shared_drive_id, project_type=row.get("project_type"))

		linked = claim_folder_link("Project", project, folder_id)
		if linked != folder_id:
			# The Opportunity hand-off linked one first: that folder stands, and this upload goes there.
			log_sync(
				"Provision Folder",
				"Skipped",
				reference_doctype="Project",
				reference_name=project,
				file_name=folder_name,
				drive_file_id=folder_id,
				error="The project was linked to another folder while this one was being made; that link was kept.",
			)
			frappe.db.commit()
			return linked
		set_folder_missing("Project", project, 0)
		log_sync(
			"Provision Folder",
			"Success",
			reference_doctype="Project",
			reference_name=project,
			file_name=folder_name,
			drive_file_id=folder_id,
		)
		frappe.db.commit()
		return folder_id


def ensure_subfolder(service, folder_id, target_path, shared_drive_id):
	"""The id of ``target_path`` below the project folder, each part found or made."""
	parent = folder_id
	for segment in _segments(target_path):
		child = find_folder(service, segment, parent, shared_drive_id)
		if not child:
			child, _link = create_folder(service, segment, parent, shared_drive_id)
		parent = child
	return parent


# ------------------------------------------------------------------ the upload


def _q(value):
	"""A value quoted for a Drive search query."""
	return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


# What this module asks Google for about a file: enough to link it, and enough to tell whether it
# holds the bytes in hand (``md5Checksum`` is set for every file with binary content in Drive).
DRIVE_FILE_FIELDS = "id, name, webViewLink, size, md5Checksum"


def _same_bytes(drive_file, content):
	"""Whether the Drive file holds exactly ``content``: the same size and the same MD5. Either one
	missing from Google's answer counts as different, so nothing is reused or removed on a guess."""
	size = drive_file.get("size")
	md5 = drive_file.get("md5Checksum")
	if size is None or not md5:
		return False
	return str(size) == str(len(content)) and md5 == hashlib.md5(content, usedforsecurity=False).hexdigest()


def _find_by_key(service, shared_drive_id, key, parent_id, content):
	"""The Drive file an earlier try with this key already put in ``parent_id``, or None.

	That try reached Drive but never wrote its File: the worker was killed, or the database refused
	the insert after the upload. Only a live file in the same folder counts: one in the trash, or
	left in a folder the project has since stopped using, is not this upload's place. And only one
	holding exactly these bytes (:func:`_same_bytes`): the key alone is not trusted, because the
	sweep removes the held copy once its Drive copy is linked."""
	if not key:
		return None
	query = (
		f"appProperties has {{ key={_q(DRIVE_KEY_PROPERTY)} and value={_q(key)} }}"
		f" and {_q(parent_id)} in parents and trashed = false"
	)
	scope = {"corpora": "drive", "driveId": shared_drive_id} if shared_drive_id else {}
	listing = (
		service.files()
		.list(
			q=query,
			includeItemsFromAllDrives=True,
			supportsAllDrives=True,
			fields=f"files({DRIVE_FILE_FIELDS})",
			pageSize=10,
			**scope,
		)
		.execute(num_retries=GOOGLE_API_RETRIES)
	)
	found = (listing or {}).get("files") or []
	return next((item for item in found if _same_bytes(item, content)), None)


def _upload_bytes(service, content, drive_name, parent_id, key=None):
	from googleapiclient.http import MediaIoBaseUpload

	media = MediaIoBaseUpload(
		io.BytesIO(content),
		mimetype=_media_type(drive_name) or "application/octet-stream",
		chunksize=DRIVE_CHUNK_BYTES,
		resumable=True,
	)
	body = {"name": drive_name, "parents": [parent_id]}
	if key:
		body["appProperties"] = {DRIVE_KEY_PROPERTY: key}
	return (
		service.files()
		.create(
			body=body,
			media_body=media,
			supportsAllDrives=True,
			fields=DRIVE_FILE_FIELDS,
		)
		.execute(num_retries=GOOGLE_API_RETRIES)
	)


def _rename(service, created, drive_name):
	renamed = (
		service.files()
		.update(
			fileId=created["id"],
			body={"name": drive_name},
			supportsAllDrives=True,
			fields="id, name, webViewLink",
		)
		.execute(num_retries=GOOGLE_API_RETRIES)
	)
	return {**created, **(renamed or {}), "name": drive_name}


def _trash_quietly(service, file_id, why):
	"""Move a Drive file this module just made, and nothing will link, to the Shared Drive's trash
	(the service account may trash there, not delete). Never raises."""
	try:
		service.files().update(fileId=file_id, body={"trashed": True}, supportsAllDrives=True).execute(
			num_retries=GOOGLE_API_RETRIES
		)
		return True
	except Exception:
		log_error_throttled(
			f"Add Project Files: could not trash Drive file {file_id} ({why})\n{frappe.get_traceback()}",
			"Add Project Files (trash)",
			key="trash",
		)
		return False


def _is_not_found(exc):
	resp = getattr(exc, "resp", None)
	return getattr(resp, "status", None) == 404


def send_to_drive(project, content, filename, target_path, key=None, exclude=None):
	"""Put ``content`` in the project's Drive folder, or find the copy an earlier try with the same
	``key`` left there, holding the same bytes. Returns ``(service, created, reused)``: the Drive
	client, Google's answer (``id``, ``name``, ``webViewLink``, ``size``, ``md5Checksum``), and
	whether the file was already there.

	Takes no lock across the upload. The name it uploads under is a first guess, settled after the
	upload by :func:`_settle_name` under the *names* lock. Raises :class:`DriveNotReady` when Drive
	is not set up or the project's folder is gone, and whatever Google raised for anything else."""
	if not _drive_configured():
		raise DriveNotReady("Google Drive is not set up")
	service, shared_drive_id = get_drive_service()
	folder_id = ensure_project_folder(project, service, shared_drive_id)
	parent_id = ensure_subfolder(service, folder_id, target_path, shared_drive_id)
	found = _find_by_key(service, shared_drive_id, key, parent_id, content)
	if found:
		return service, found, True
	drive_name, _display = unique_names(project, filename, target_path, exclude=exclude)
	try:
		created = _upload_bytes(service, content, drive_name, parent_id, key)
	except Exception as exc:
		if _is_not_found(exc) and not _segments(target_path):
			# The project folder itself is gone: the record is told (flag_missing_folder, after the
			# caller's rollback), so the form and the Open Drive Folder button say so, and this file
			# is held until the folder is relinked.
			raise DriveNotReady(
				"The project's Drive folder is missing", project=project, folder_missing=True
			) from exc
		raise
	return service, created, False


def _settle_name(service, created, project, filename, target_path, exclude=None):
	"""Inside the *names* lock, after a commit: the name the file keeps, ``(created, file_name)``.
	When another upload took the guessed name while this one was sending, the Drive file is renamed,
	so Drive and the Project carry the same name (the shadow sync renames a File to match Drive)."""
	drive_name, display = unique_names(project, filename, target_path, exclude=exclude)
	if drive_name != created.get("name"):
		created = _rename(service, created, drive_name)
	return created, display


def _insert_link_file(project, created, display, size, key=None):
	payload = {
		"doctype": "File",
		"file_name": display,
		"file_url": created.get("webViewLink"),
		"is_private": 1,
		"file_size": size,
		"custom_drive_file_id": created.get("id"),
		"attached_to_doctype": "Project",
		"attached_to_name": project,
	}
	if key and frappe.db.has_column("File", KEY_FIELD):
		payload[KEY_FIELD] = key
	file_doc = frappe.get_doc(payload)
	# A link-only row: Frappe's duplicate probe means nothing for it (see the long note in
	# drive_sync._sync_folder_shadows on what that probe once did to every insert).
	file_doc.flags.ignore_duplicate_entry_error = True
	file_doc.insert(ignore_permissions=True)
	return file_doc


def _hold_in_erpnext(project, content, filename, target_path, key=None):
	"""Keep the file as a private ERPNext attachment that :func:`move_pending_project_files` will
	move to Drive. Raises only what saving any upload would (disk full, over Frappe's limit)."""
	payload = {
		"doctype": "File",
		"file_name": clean_filename(filename),
		"attached_to_doctype": "Project",
		"attached_to_name": project,
		"folder": "Home/Attachments",
		"is_private": 1,
		"content": content,
		PENDING_FIELD: "/".join(_segments(target_path)) or ROOT_TARGET,
	}
	if key and frappe.db.has_column("File", KEY_FIELD):
		payload[KEY_FIELD] = key
	file_doc = frappe.get_doc(payload)
	file_doc.save(ignore_permissions=True)
	return file_doc


def _result(file_doc, stored, message):
	return {
		"name": file_doc.name,
		"file_name": file_doc.file_name,
		"file_url": file_doc.file_url,
		"is_private": 1,
		"stored": stored,
		"message": message,
	}


def _max_upload_bytes():
	try:
		from frappe.core.api.file import get_max_file_size

		frappe_limit = cint(get_max_file_size())
	except Exception:
		frappe_limit = 0
	return min(frappe_limit, MAX_UPLOAD_BYTES) if frappe_limit else MAX_UPLOAD_BYTES


def _clean_key(value):
	value = value.strip() if isinstance(value, str) else ""
	return value if KEY_PATTERN.match(value) else ""


def _file_with_key(project, key):
	"""The File an earlier try with this key left on the project, or None."""
	if not key or not frappe.db.has_column("File", KEY_FIELD):
		return None
	name = frappe.db.get_value(
		"File", {"attached_to_doctype": "Project", "attached_to_name": project, KEY_FIELD: key}, "name"
	)
	return frappe.get_doc("File", name) if name else None


def _file_with_drive_id(project, drive_id, exclude=None):
	"""The name of the File already linking this Drive file on the project, or None.

	A try that reached Drive but never wrote its File (its worker killed, or the *names* lock busy
	after the upload) leaves a Drive file in the project's folder, and the hourly shadow walk links
	every file it finds there. So by the time a retry or the sweep finds that Drive file by its key,
	it may already be on the Project as a key-less shadow. A second row for it would show the file
	twice: :func:`_settle_name` would see the shadow's name as taken and rename the Drive file
	``x (2)``, and the walk would rename the shadow to match. A row the walk is still attaching
	(it inserts unattached, then sets the parent) counts too."""
	if not drive_id:
		return None
	rows = frappe.get_all(
		"File",
		filters={"custom_drive_file_id": drive_id},
		fields=["name", "attached_to_doctype", "attached_to_name"],
		order_by="creation asc",
	)
	for row in rows:
		if row.name == exclude:
			continue
		parent = (row.get("attached_to_doctype"), row.get("attached_to_name"))
		if not row.get("attached_to_name") or parent == ("Project", project):
			return row.name
	return None


def _adopt(file_name, project, key):
	"""Take the File that already links the Drive copy as this upload's own, and return it. It is
	attached to the Project if it is not yet: a walk killed between its unattached insert and its
	parent write leaves an orphan, and nothing may stand in for the upload until it shows on the
	Project. It gets the key, so the next retry with that key finds it; a key it already carries is
	left alone. Done before the sweep removes anything."""
	fields = ["attached_to_doctype", "attached_to_name"]
	if frappe.db.has_column("File", KEY_FIELD):
		fields.append(KEY_FIELD)
	row = frappe.db.get_value("File", file_name, fields, as_dict=True) or {}
	changes = {}
	if not row.get("attached_to_name"):
		changes.update(attached_to_doctype="Project", attached_to_name=project)
	if key and KEY_FIELD in fields and not row.get(KEY_FIELD):
		changes[KEY_FIELD] = key
	if changes:
		frappe.db.set_value("File", file_name, changes, update_modified=False)
	return frappe.get_doc("File", file_name)


def _precheck(project, filename, size):
	"""Frappe's own refusals for an attachment, asked before anything goes to Drive: the extensions
	System Settings allows and the doctype's attachment limit (frappe 16.61 ``File.before_insert``).
	Refused only at the insert, the file would already be in Drive with nothing linking it."""
	probe = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"attached_to_doctype": "Project",
			"attached_to_name": project,
			"is_private": 1,
			"file_size": size,
		}
	)
	probe.validate_file_extension()
	probe.validate_attachment_limit()


def _too_large_message(filename, limit):
	size = limit // (1024 * 1024)
	if _shadow_sync_on():
		return _(
			"{0} is larger than {1} MB. Put it in the project's Drive folder instead "
			"(View > Open Drive Folder); it shows on the project within the hour."
		).format(filename, size)
	return _(
		"{0} is larger than {1} MB. Put it in the project's Drive folder instead "
		"(View > Open Drive Folder). It will not show on the project by itself: Attachment Sync is off."
	).format(filename, size)


@frappe.whitelist(methods=["POST"])
def receive_project_file():
	"""Called by ``frappe.handler.upload_file`` (``method`` in the form data) once the file has
	arrived, never on its own: ``upload_file`` is what checks write permission on the Project and
	puts the bytes in ``frappe.local.uploaded_file``. A request straight to this method has no
	bytes and is refused."""
	content = getattr(frappe.local, "uploaded_file", None)
	filename = clean_filename(getattr(frappe.local, "uploaded_filename", None))
	project = frappe.form_dict.get("docname")
	if frappe.form_dict.get("doctype") != "Project" or not project:
		frappe.throw(_("Add Project Files works on a saved Project only."))
	if content is None:
		frappe.throw(_("Choose a file from this device to add."))
	if isinstance(content, str):
		content = content.encode("utf-8")
	# upload_file checked this already; checked again because it is the whole of the security.
	frappe.get_doc("Project", project).check_permission("write")
	if not content:
		# A phone that lost the file hands over nothing: a blank file in Drive helps nobody.
		frappe.throw(_("{0} is empty. Choose it again.").format(filename))

	limit = _max_upload_bytes()
	if len(content) > limit:
		frappe.throw(_too_large_message(filename, limit))

	project_type = frappe.db.get_value("Project", project, "project_type")
	target_path = resolve_target(frappe.form_dict.get("target"), filename, project_type)
	key = _clean_key(frappe.form_dict.get("upload_key"))
	if not frappe.db.has_column("File", KEY_FIELD):
		key = ""

	lock = None
	if key:
		lock = _acquire("upload", key, UPLOAD_LOCK_WAIT)
		if not lock:
			frappe.throw(
				_(
					"{0} is still being saved from an earlier try. It shows under Attachments when "
					"that finishes; there is no need to send it again."
				).format(filename)
			)
	try:
		return _receive_once(project, content, filename, target_path, key)
	finally:
		_release(lock)


def _receive_once(project, content, filename, target_path, key):
	if key:
		# An earlier try with this key may have finished while this one waited for the lock, or
		# before this one was sent (its answer lost on the way back). Commit first: a read in this
		# transaction would otherwise keep showing the table as it was before the wait.
		frappe.db.commit()
		existing = _file_with_key(project, key)
		if existing:
			stored = "drive" if existing.get("custom_drive_file_id") else "erpnext"
			return _result(existing, stored, _("Already saved: the earlier try went through."))
	# After the look-up, so a retry of a file that was saved is answered rather than counted
	# against the attachment limit its own first try filled.
	_precheck(project, filename, len(content))

	linked = None
	try:
		service, created, _reused = send_to_drive(project, content, filename, target_path, key=key)
		with _named_lock("names", project, NAMES_LOCK_WAIT):
			# See the names (and shadows) others committed while this one was sending.
			frappe.db.commit()
			twin = _file_with_drive_id(project, created.get("id"))
			if twin:
				# The hourly walk linked this Drive file before this try could: that row is the file.
				file_doc = _adopt(twin, project, key)
				display = file_doc.file_name
			else:
				created, display = _settle_name(service, created, project, filename, target_path)
				file_doc = _insert_link_file(project, created, display, len(content), key)
			frappe.db.commit()
			linked = file_doc
	except Exception as exc:
		if linked is not None:
			# Committed before whatever raised (releasing the lock never does): it is saved.
			return _result(linked, "drive", _("Saved to Google Drive."))
		if isinstance(exc, DriveNotReady):
			reason = str(exc)
		elif isinstance(exc, LockBusy):
			reason = _("Another upload to this project took too long")
		else:
			reason = _("Google Drive did not answer")
		traceback = frappe.get_traceback()
		# Undo whatever was half-done. A folder made in Drive before the upload failed is linked
		# already (ensure_project_folder commits it); a file that reached Drive keeps the upload's
		# key, and the held copy carries the same key, so the sweep links that Drive file rather
		# than sending the bytes again.
		frappe.db.rollback()
		flag_missing_folder(exc)
		# Throttled: during a Drive outage one person's twenty photos would be twenty rows.
		log_error_throttled(
			f"Add Project Files: holding {filename} on {project} in ERPNext\n{traceback}",
			"Add Project Files",
			key="hold",
		)
		file_doc = _hold_in_erpnext(project, content, filename, target_path, key)
		# Committed here, while receive_project_file still holds the key's lock: committed only when
		# the request ends, the row would be invisible to a retry that takes the lock in between,
		# and that retry would send the file again.
		frappe.db.commit()
		return _result(
			file_doc,
			"erpnext",
			_("{0}. Saved in ERPNext for now; it moves to the Drive folder by itself.").format(reason),
		)

	log_sync(
		"Upload to Drive",
		"Success",
		reference_doctype="Project",
		reference_name=project,
		file_name=display,
		drive_file_id=created.get("id"),
		drive_link=created.get("webViewLink"),
	)
	return _result(file_doc, "drive", _("Saved to Google Drive."))


@frappe.whitelist(methods=["GET"])
def get_upload_context(project):
	"""What the dialog needs before anything is sent: may this person add files, is Drive set up,
	the folder choices, the size limit, whether a file put straight into Drive shows here by
	itself, and how many of this project's files are still waiting."""
	doc = frappe.get_doc("Project", project)
	doc.check_permission("read")
	pending = 0
	if frappe.db.has_column("File", PENDING_FIELD):
		pending = frappe.db.count(
			"File",
			{"attached_to_doctype": "Project", "attached_to_name": project, PENDING_FIELD: ["is", "set"]},
		)
	return {
		"can_upload": bool(doc.has_permission("write")),
		"drive_configured": _drive_configured(),
		"folder_linked": bool(doc.get(FOLDER_FIELD)),
		"folder_missing": bool(cint(doc.get(MISSING_FLAG_FIELD))),
		"targets": upload_targets(doc.get("project_type")),
		"pictures_path": PICTURES_PATH,
		"max_file_size": _max_upload_bytes(),
		"shadow_sync": _shadow_sync_on(),
		"pending": pending,
	}


# ------------------------------------------------------------------ the held-file sweep


def _blocked_projects():
	"""Projects whose linked Drive folder is flagged missing. Nothing can move into them until a
	System Manager relinks the folder, so their files are left out of the sweep rather than taking
	its batch on every run.

	The upload's own rule (:func:`_project_folder_row`): only a project that has a folder linked
	*and* flagged. A flag left on a project with no folder blocks nothing; the first move makes the
	folder and clears it. Skipping those too would strand their files for good."""
	if not frappe.db.has_column("Project", MISSING_FLAG_FIELD):
		return []
	return frappe.get_all(
		"Project",
		filters=[[MISSING_FLAG_FIELD, "=", 1], [FOLDER_FIELD, "is", "set"]],
		pluck="name",
	)


def _pending_files(limit):
	"""Held files the sweep may try now, oldest first: not waiting out a retry, and not on a project
	whose folder is flagged missing."""
	if not frappe.db.has_column("File", PENDING_FIELD):
		return []
	filters = [["attached_to_doctype", "=", "Project"], [PENDING_FIELD, "is", "set"]]
	blocked = _blocked_projects()
	if blocked:
		filters.append(["attached_to_name", "not in", blocked])
	or_filters = None
	if frappe.db.has_column("File", RETRY_AT_FIELD):
		or_filters = [[RETRY_AT_FIELD, "is", "not set"], [RETRY_AT_FIELD, "<=", now_datetime()]]
	return frappe.get_all(
		"File",
		filters=filters,
		or_filters=or_filters,
		pluck="name",
		order_by="creation asc",
		limit_page_length=limit,
	)


def move_pending_project_files():
	"""Every 10 minutes: hand any held files to a long worker. Costs a query or two when there are
	none, which is nearly always. A deploy's FLUSHDB can destroy the job this queues; the next run
	queues it again, because what is waiting is read from the File table."""
	if not _drive_configured() or not _pending_files(1):
		return
	frappe.enqueue(
		"erpnext_enhancements.google_drive.project_files.run_move_pending_project_files",
		queue="long",
		timeout=SWEEP_TIME_BUDGET + 600,
		job_id=SWEEP_JOB_ID,
		deduplicate=True,
	)


def _defer(file_name, exc):
	"""After a failed move, rolled back: count it and set when the file may be tried again. Not for
	a folder flagged missing, which keeps the file out of the sweep by itself and should let it
	move on the first run after the folder is relinked."""
	if isinstance(exc, DriveNotReady) and exc.folder_missing:
		return
	if not (frappe.db.has_column("File", ATTEMPTS_FIELD) and frappe.db.has_column("File", RETRY_AT_FIELD)):
		return
	if not frappe.db.exists("File", file_name):
		return
	attempts = cint(frappe.db.get_value("File", file_name, ATTEMPTS_FIELD)) + 1
	minutes = RETRY_MINUTES[min(attempts, len(RETRY_MINUTES)) - 1]
	frappe.db.set_value(
		"File",
		file_name,
		{ATTEMPTS_FIELD: attempts, RETRY_AT_FIELD: add_to_date(now_datetime(), minutes=minutes)},
		update_modified=False,
	)


def run_move_pending_project_files():
	"""Background job: move each held file to Drive, oldest first, one commit each, stopping at the
	time budget. One file's failure is logged (throttled: a Drive outage would otherwise write a
	row per file per run), puts that file back for a while, and the rest carry on."""
	if not _drive_configured():
		return
	deadline = time.monotonic() + SWEEP_TIME_BUDGET
	for file_name in _pending_files(SWEEP_BATCH):
		if time.monotonic() > deadline:
			return
		try:
			move_held_file(file_name)
			frappe.db.commit()
		except Exception as exc:
			traceback = frappe.get_traceback()
			frappe.db.rollback()
			flag_missing_folder(exc)
			_defer(file_name, exc)
			frappe.db.commit()
			log_error_throttled(
				f"Could not move held File {file_name} to Drive\n{traceback}",
				"Add Project Files (held file)",
				key="move-held-file",
			)


def _remove_local_copy(file_name, file_url, content_hash, thumbnail_url):
	"""Delete the bytes a moved file left on disk, unless another File still uses them (Frappe
	stores one copy per content hash and points every File with those bytes at it)."""
	from frappe.core.doctype.file.utils import delete_file

	if not file_url or file_url.startswith(("http://", "https://")):
		return
	shared = frappe.get_all(
		"File", filters={"file_url": file_url, "name": ["!=", file_name]}, limit=1, pluck="name"
	)
	if not shared and content_hash:
		shared = frappe.get_all(
			"File", filters={"content_hash": content_hash, "name": ["!=", file_name]}, limit=1, pluck="name"
		)
	if shared:
		return
	delete_file(file_url)
	if thumbnail_url:
		delete_file(thumbnail_url)


_HELD_FIELDS = (
	"name",
	"file_name",
	"file_url",
	"content_hash",
	"thumbnail_url",
	"attached_to_doctype",
	"attached_to_name",
	"custom_drive_file_id",
	PENDING_FIELD,
)


def _held_row(file_name):
	fields = list(_HELD_FIELDS)
	if frappe.db.has_column("File", KEY_FIELD):
		fields.append(KEY_FIELD)
	return frappe.db.get_value("File", file_name, fields, as_dict=True)


def _held_key(row):
	"""The key a held file travels under: the one its upload sent, else one made from its name (an
	old tab sent none), so a move a crash interrupted after the upload finds that upload."""
	key = _clean_key(row.get(KEY_FIELD))
	if key:
		return key
	return "held-" + hashlib.sha1(str(row.name).encode()).hexdigest()[:32]


def _read_held_bytes(file_name):
	"""The held file's bytes exactly as they are on disk. ``File.get_content()`` would decode a text
	file and this module would encode it again, changing the bytes of anything not saved as UTF-8
	(frappe 16.61 tries utf-8-sig, utf-8, windows-1250 and windows-1252, and drops a BOM)."""
	with open(frappe.get_doc("File", file_name).get_full_path(), "rb") as handle:
		return handle.read()


def _still_held(file_name):
	row = _held_row(file_name)
	return bool(row and row.get(PENDING_FIELD) and not row.get("custom_drive_file_id"))


def move_held_file(file_name):
	"""Move one held file into Drive and turn its File row into the Drive link, in place, so its
	name, its place on the Project and anything that links to it stay as they were. The one
	exception: when the Drive copy an earlier try left is already on the Project (the hourly walk
	linked it), that row is kept and the held row removed (:func:`_file_with_drive_id`). False when
	there was nothing to move (already moved, its Project or its bytes gone, or another run has it).

	Locks nothing across the upload: the File row is read plainly and checked again under the
	*names* lock once the bytes are in Drive."""
	row = _held_row(file_name)
	if not row or not row.get(PENDING_FIELD):
		return False
	key = _held_key(row)
	lock = _acquire("upload", key, 0)
	if not lock:
		# Another run is moving it, or a retry of its upload is in hand.
		return False
	try:
		return _move_held_file(file_name, key)
	finally:
		_release(lock)


def _move_held_file(file_name, key):
	frappe.db.commit()
	row = _held_row(file_name)
	if not row or not row.get(PENDING_FIELD):
		return False
	project = row.attached_to_name
	if row.attached_to_doctype != "Project" or not project or not frappe.db.exists("Project", project):
		# Nothing to move it into: stop trying, and leave the file where it is.
		frappe.db.set_value("File", file_name, PENDING_FIELD, None, update_modified=False)
		return False
	if row.get("custom_drive_file_id"):
		frappe.db.set_value("File", file_name, PENDING_FIELD, None, update_modified=False)
		return False

	target = row.get(PENDING_FIELD)
	target_path = "" if target == ROOT_TARGET else target
	try:
		content = _read_held_bytes(file_name)
	except FileNotFoundError:
		# The bytes are gone from disk: there is nothing to move, now or later.
		frappe.db.set_value("File", file_name, PENDING_FIELD, None, update_modified=False)
		log_sync(
			"Upload to Drive",
			"Failed",
			reference_doctype="Project",
			reference_name=project,
			file_name=row.file_name,
			error="The held copy is no longer on disk; nothing was moved.",
		)
		return False
	service, created, _reused = send_to_drive(
		project, content, row.file_name, target_path, key=key, exclude=file_name
	)

	with _named_lock("names", project, NAMES_LOCK_WAIT):
		frappe.db.commit()
		if not _still_held(file_name):
			# Deleted, or linked another way, while the bytes were on their way: nothing will
			# link this copy, so it goes to the trash rather than showing up in the folder.
			_trash_quietly(service, created["id"], f"held File {file_name} was no longer waiting")
			return False
		twin = _file_with_drive_id(project, created.get("id"), exclude=file_name)
		if twin and _same_bytes(created, content):
			# The Drive copy an earlier try left was linked by the hourly walk before this run found
			# it by key. That row is the file: it is attached and takes the held file's key first,
			# and only then does the held row go, instead of becoming a second link to the same
			# Drive file. Only when Drive holds these very bytes (size and MD5; send_to_drive reuses
			# nothing else either). Through delete_doc, so File.on_trash runs: frappe 16.61 adds the
			# "Attachment Removed" comment and removes the bytes after the commit, unless another
			# File shares their content hash.
			adopted = _adopt(twin, project, _clean_key(row.get(KEY_FIELD)))
			frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)
			log_sync(
				"Upload to Drive",
				"Skipped",
				reference_doctype="Project",
				reference_name=project,
				file_name=adopted.file_name,
				drive_file_id=created.get("id"),
				drive_link=created.get("webViewLink"),
				error=f"Already on the project as File {twin}; the held copy {file_name} was removed.",
			)
			frappe.db.commit()
			return True
		created, display = _settle_name(
			service, created, project, row.file_name, target_path, exclude=file_name
		)
		changes = {
			"file_name": display,
			"file_url": created.get("webViewLink"),
			"custom_drive_file_id": created.get("id"),
			"content_hash": None,
			"thumbnail_url": None,
			PENDING_FIELD: None,
		}
		if frappe.db.has_column("File", ATTEMPTS_FIELD):
			changes[ATTEMPTS_FIELD] = 0
		if frappe.db.has_column("File", RETRY_AT_FIELD):
			changes[RETRY_AT_FIELD] = None
		frappe.db.set_value("File", file_name, changes, update_modified=False)
		old = (file_name, row.file_url, row.content_hash, row.thumbnail_url)
		frappe.db.after_commit.add(lambda: _remove_local_copy(*old))
		log_sync(
			"Upload to Drive",
			"Success",
			reference_doctype="Project",
			reference_name=project,
			file_name=display,
			drive_file_id=created.get("id"),
			drive_link=created.get("webViewLink"),
		)
		frappe.db.commit()
	return True
