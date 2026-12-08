"""Add Project Files: uploads from the Project form that go to Google Drive first (v1.885.0).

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

1. finds the project's Drive folder, and creates it when the project has none yet
   (:func:`ensure_project_folder`, ``<customer folder>/<project id> - <project name>`` plus the
   standard subfolders, the same layout the Opportunity hand-off and the Drive Link Manager make);
2. picks the subfolder (:func:`resolve_target`): what the person chose, or by default photos and
   videos to ``Project Management/Pictures`` and everything else to the project folder itself;
3. uploads the bytes there with the service account;
4. inserts a link-only ``File`` on the Project: ``file_url`` is the Drive ``webViewLink``,
   ``custom_drive_file_id`` the Drive id, no bytes in ERPNext. This is the same shape the hourly
   shadow sync gives a file it finds in Drive (``drive_sync._sync_folder_shadows``), named the same
   way (:func:`drive_sync._shadow_display_name`), and the shadow walk skips every Drive id a File
   already carries. So the Project shows the file once, now and after every later walk.

## When Drive does not answer

The file is never lost and never refused for Drive's sake. :func:`_hold_in_erpnext` saves it as an
ordinary **private** File on the Project with ``custom_drive_pending_folder`` set to the folder it
was meant for, and the person is told it will move. :func:`move_pending_project_files` runs every
10 minutes and moves each held file into Drive, turning the same File row into a Drive link and
deleting the local copy (:func:`move_held_file`). The state lives in the database, not in a queued
job, so a deploy's Redis ``FLUSHDB`` (which destroys every queued job) cannot lose one. The same
path covers a project whose linked folder is flagged missing: nothing moves until a System Manager
relinks it in the Drive Link Manager, and then everything held for it moves on the next run.

``drive_sync.on_file_attached`` (the old mirror, which copies an ordinary attachment to Drive and
keeps the bytes in ERPNext too) skips a held file, so a held file goes to Drive once, into the
folder that was chosen, and does not also keep a copy here.

## What this does not change

The form's own attach and drag-and-drop are untouched: those files are still stored in ERPNext and
mirrored to the project folder by ``drive_sync``. Files already on a Project stay where they are.
"""

import io
import mimetypes
import time

import frappe
from frappe import _
from frappe.utils import cint

from erpnext_enhancements.google_drive.drive_sync import (
	GOOGLE_API_RETRIES,
	MISSING_FLAG_FIELD,
	SHADOW_PATH_SEPARATOR,
	SYNCED_DOCTYPES,
	_shadow_display_name,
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
from erpnext_enhancements.utils.error_throttle import log_error_throttled

#: The File field that marks a file the button kept in ERPNext because Drive did not take it. It
#: holds the folder the file is waiting for (``ROOT_TARGET`` for the project folder itself);
#: empty means nothing is waiting.
PENDING_FIELD = "custom_drive_pending_folder"

FOLDER_FIELD = SYNCED_DOCTYPES["Project"]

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


def flag_missing_folder(exc):
	"""After a rollback: stamp the project whose folder Google could not find. The daily
	``drive_sync.reconcile_drive_links`` clears the flag again if the folder turns out to exist."""
	if isinstance(exc, DriveNotReady) and exc.folder_missing and exc.project:
		set_folder_missing("Project", exc.project, 1)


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


def ensure_project_folder(project, service, shared_drive_id):
	"""The project's Drive folder id, made now if the project has none.

	The Project row is locked first (``for_update``), so two uploads at once make one folder, and
	an existing folder of the same name under the customer is linked rather than duplicated. A
	project whose linked folder is flagged missing gets no new one: that link is fixed in the Drive
	Link Manager, and until then its uploads are held (:class:`DriveNotReady`)."""
	fields = ["name", FOLDER_FIELD, "project_name", "customer", "project_type"]
	has_missing = frappe.db.has_column("Project", MISSING_FLAG_FIELD)
	if has_missing:
		fields.append(MISSING_FLAG_FIELD)
	row = frappe.db.get_value("Project", project, fields, as_dict=True, for_update=True)
	if not row:
		raise DriveNotReady(f"Project {project} does not exist")
	if row.get(FOLDER_FIELD):
		if has_missing and cint(row.get(MISSING_FLAG_FIELD)):
			raise DriveNotReady("The project's Drive folder is missing")
		return row.get(FOLDER_FIELD)

	parent = _customer_folder(service, shared_drive_id, row.get("customer"))
	folder_name = f"{row.name} - {row.get('project_name') or ''}".strip(" -")
	folder_id = find_folder(service, folder_name, parent, shared_drive_id)
	if not folder_id:
		folder_id, _link = create_folder(service, folder_name, parent, shared_drive_id)
	create_project_subfolders(service, folder_id, shared_drive_id, project_type=row.get("project_type"))
	# db-level, as every other writer of this field: folder_link_guard refuses the change on an
	# ordinary save by anyone but a System Manager, and this runs as the person uploading.
	frappe.db.set_value("Project", project, FOLDER_FIELD, folder_id, update_modified=False)
	set_folder_missing("Project", project, 0)
	log_sync(
		"Provision Folder",
		"Success",
		reference_doctype="Project",
		reference_name=project,
		file_name=folder_name,
		drive_file_id=folder_id,
	)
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


def _upload_bytes(service, content, drive_name, parent_id):
	from googleapiclient.http import MediaIoBaseUpload

	media = MediaIoBaseUpload(
		io.BytesIO(content),
		mimetype=_media_type(drive_name) or "application/octet-stream",
		chunksize=DRIVE_CHUNK_BYTES,
		resumable=True,
	)
	return (
		service.files()
		.create(
			body={"name": drive_name, "parents": [parent_id]},
			media_body=media,
			supportsAllDrives=True,
			fields="id, name, webViewLink",
		)
		.execute(num_retries=GOOGLE_API_RETRIES)
	)


def _is_not_found(exc):
	resp = getattr(exc, "resp", None)
	return getattr(resp, "status", None) == 404


def send_to_drive(project, content, filename, target_path, exclude=None):
	"""Put ``content`` in the project's Drive folder. Returns ``(created, file_name)``: Google's
	answer (``id``, ``webViewLink``) and the ``File.file_name`` it should have. Raises
	:class:`DriveNotReady` when Drive is not set up or the project's folder is gone, and whatever
	Google raised for anything else."""
	if not _drive_configured():
		raise DriveNotReady("Google Drive is not set up")
	service, shared_drive_id = get_drive_service()
	folder_id = ensure_project_folder(project, service, shared_drive_id)
	parent_id = ensure_subfolder(service, folder_id, target_path, shared_drive_id)
	drive_name, display = unique_names(project, filename, target_path, exclude=exclude)
	try:
		created = _upload_bytes(service, content, drive_name, parent_id)
	except Exception as exc:
		if _is_not_found(exc) and not _segments(target_path):
			# The project folder itself is gone: the record is told (flag_missing_folder, after the
			# caller's rollback), so the form and the Open Drive Folder button say so, and this file
			# is held until the folder is relinked.
			raise DriveNotReady(
				"The project's Drive folder is missing", project=project, folder_missing=True
			) from exc
		raise
	return created, display


def _insert_link_file(project, created, display, size):
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": display,
			"file_url": created.get("webViewLink"),
			"is_private": 1,
			"file_size": size,
			"custom_drive_file_id": created.get("id"),
			"attached_to_doctype": "Project",
			"attached_to_name": project,
		}
	)
	# A link-only row: Frappe's duplicate probe means nothing for it (see the long note in
	# drive_sync._sync_folder_shadows on what that probe once did to every insert).
	file_doc.flags.ignore_duplicate_entry_error = True
	file_doc.insert(ignore_permissions=True)
	return file_doc


def _hold_in_erpnext(project, content, filename, target_path):
	"""Keep the file as a private ERPNext attachment that :func:`move_pending_project_files` will
	move to Drive. Raises only what saving any upload would (disk full, over Frappe's limit)."""
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": clean_filename(filename),
			"attached_to_doctype": "Project",
			"attached_to_name": project,
			"folder": "Home/Attachments",
			"is_private": 1,
			"content": content,
			PENDING_FIELD: "/".join(_segments(target_path)) or ROOT_TARGET,
		}
	)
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

	limit = _max_upload_bytes()
	if len(content) > limit:
		frappe.throw(
			_(
				"{0} is larger than {1} MB. Put it in the project's Drive folder instead "
				"(View > Open Drive Folder); it shows on the project within the hour."
			).format(filename, limit // (1024 * 1024))
		)

	project_type = frappe.db.get_value("Project", project, "project_type")
	target_path = resolve_target(frappe.form_dict.get("target"), filename, project_type)

	try:
		created, display = send_to_drive(project, content, filename, target_path)
	except Exception as exc:
		reason = str(exc) if isinstance(exc, DriveNotReady) else _("Google Drive did not answer")
		traceback = frappe.get_traceback()
		# Undo whatever was half-done. A folder made in Drive before the upload failed loses its
		# link here, and is found by name and linked on the next try (ensure_project_folder looks
		# before it creates).
		frappe.db.rollback()
		flag_missing_folder(exc)
		# Throttled: during a Drive outage one person's twenty photos would be twenty rows.
		log_error_throttled(
			f"Add Project Files: holding {filename} on {project} in ERPNext\n{traceback}",
			"Add Project Files",
			key="hold",
		)
		file_doc = _hold_in_erpnext(project, content, filename, target_path)
		return _result(
			file_doc,
			"erpnext",
			_("{0}. Saved in ERPNext for now; it moves to the Drive folder by itself.").format(reason),
		)

	file_doc = _insert_link_file(project, created, display, len(content))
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
	the folder choices, the size limit, and how many of this project's files are still waiting."""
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
		"pending": pending,
	}


# ------------------------------------------------------------------ the held-file sweep


def _pending_files(limit):
	if not frappe.db.has_column("File", PENDING_FIELD):
		return []
	return frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Project", PENDING_FIELD: ["is", "set"]},
		pluck="name",
		order_by="creation asc",
		limit_page_length=limit,
	)


def move_pending_project_files():
	"""Every 10 minutes: hand any held files to a long worker. Costs one query when there are none,
	which is nearly always. A deploy's FLUSHDB can destroy the job this queues; the next run queues
	it again, because what is waiting is read from the File table."""
	if not _drive_configured() or not _pending_files(1):
		return
	frappe.enqueue(
		"erpnext_enhancements.google_drive.project_files.run_move_pending_project_files",
		queue="long",
		timeout=SWEEP_TIME_BUDGET + 600,
		job_id=SWEEP_JOB_ID,
		deduplicate=True,
	)


def run_move_pending_project_files():
	"""Background job: move each held file to Drive, oldest first, one commit each, stopping at the
	time budget. One file's failure is logged (throttled: a Drive outage would otherwise write a
	row per file per run) and the rest carry on."""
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


def move_held_file(file_name):
	"""Move one held file into Drive and turn its File row into the Drive link, in place, so its
	name, its place on the Project and anything that links to it stay as they were. False when
	there was nothing to move (already moved, or its Project is gone)."""
	row = frappe.db.get_value(
		"File",
		file_name,
		[
			"name",
			"file_name",
			"file_url",
			"content_hash",
			"thumbnail_url",
			"attached_to_doctype",
			"attached_to_name",
			"custom_drive_file_id",
			PENDING_FIELD,
		],
		as_dict=True,
		for_update=True,
	)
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
	content = frappe.get_doc("File", file_name).get_content()
	if isinstance(content, str):
		content = content.encode("utf-8")
	created, display = send_to_drive(project, content, row.file_name, target_path, exclude=file_name)

	frappe.db.set_value(
		"File",
		file_name,
		{
			"file_name": display,
			"file_url": created.get("webViewLink"),
			"custom_drive_file_id": created.get("id"),
			"content_hash": None,
			"thumbnail_url": None,
			PENDING_FIELD: None,
		},
		update_modified=False,
	)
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
	return True
