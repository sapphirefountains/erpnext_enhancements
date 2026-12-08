"""Bench-free tests for Add Project Files (``google_drive/project_files.py``, v1.888.0).

The operations manager asked for a button that sends a project's files and photos to its Google
Drive folder first and links them in ERPNext, so each file exists once and shows once. What these
hold:

* **Drive first.** An upload lands in the project's Drive folder (photos and videos in Project
  Management/Pictures unless the person chose another folder) and the Project gets a link-only
  ``File``: the Drive ``webViewLink``, the Drive id, private, no bytes.
* **Once.** The hourly shadow sync, run over a Drive listing that holds the uploaded file, adds no
  second row for it and does not rename it: the File carries the Drive id the walk keys on, under
  the name the walk would give it. Two camera shots both called ``image.jpg`` stay two rows.
* **The folder is made when missing**, under the customer's linked folder, else the customer's name,
  else "Unknown Customer", and an existing folder of that name is linked rather than duplicated. A
  folder flagged missing is never replaced behind the Drive Link Manager's back.
* **Never lost.** Drive down, not set up, or the folder gone: the file is kept as a private ERPNext
  attachment marked with the folder it is waiting for, and the 10-minute sweep moves it later,
  turning the same File row into the Drive link and deleting the local copy unless another File
  still uses those bytes. The old mirror (``drive_sync.on_file_attached``) leaves a held file alone.
* **Refusals**: no bytes (a request straight to the method), not a Project, over the size limit.
* **One row per Drive file** (second review of #1575): a Drive copy an earlier try left, which the
  hourly walk linked as a shadow before the retry or the sweep found it, is adopted rather than
  linked a second time.

A minimal ``frappe`` and the Google client libraries are stubbed in ``setUpModule`` (execution time,
so the bench-only suites' ``import frappe`` skip-guards are never fooled). Every name is invented.

Run: python -m unittest erpnext_enhancements.tests.test_project_files_upload
"""

import datetime
import hashlib
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

pf = None  # google_drive.project_files
drive_sync = None
STATE = {}
TMP = None  # real files for the held copies, so the sweep reads bytes off a disk


class _Dict(dict):
	def __getattr__(self, key):
		if key == "flags":
			# A Document's ``flags`` is an attribute, not a field: keep it out of the row.
			flags = self.__dict__["flags"] = _Dict()
			return flags
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


class _HttpError(Exception):
	def __init__(self, status):
		super().__init__(f"http {status}")
		self.resp = types.SimpleNamespace(status=status)


# ------------------------------------------------------------------ an in-memory File table


def _match_one(row, field, op, arg):
	value = row.get(field)
	op = op.lower()
	if op == "=":
		if isinstance(arg, str) and isinstance(value, str):
			# MariaDB's _ci collation: "IMAGE.jpg" and "image.jpg" are the same name.
			return value.casefold() == arg.casefold()
		return value == arg
	if op == "is":
		return (arg == "set") == bool(value)
	if op == "!=":
		return value != arg
	if op == "in":
		return value in arg
	if op == "not in":
		return value not in arg
	if op == "<=":
		return value is not None and value <= arg
	if op == "like":
		return str(arg).strip("%") in str(value or "")
	raise AssertionError(f"filter op {op} not stubbed")


def _matches(row, filters, or_filters=None):
	if isinstance(filters, (list, tuple)):
		conditions = [tuple(condition) for condition in filters]
	else:
		conditions = []
		for field, wanted in (filters or {}).items():
			if isinstance(wanted, (list, tuple)):
				conditions.append((field, wanted[0], wanted[1] if len(wanted) > 1 else None))
			else:
				conditions.append((field, "=", wanted))
	if not all(_match_one(row, field, op, arg) for field, op, arg in conditions):
		return False
	if or_filters and not any(_match_one(row, field, op, arg) for field, op, arg in or_filters):
		return False
	return True


class _FileDoc(_Dict):
	def _store(self):
		if not self.get("name"):
			STATE["seq"] += 1
			self["name"] = f"file-{STATE['seq']}"
		if "content" in self:
			content = self.pop("content")
			self["file_url"] = f"/private/files/{self.get('file_name')}"
			self["content_hash"] = f"hash-{len(content)}-{self.get('file_name')}"
			STATE["disk"][self["file_url"]] = content
			path = os.path.join(STATE["tmp"], self["name"])
			with open(path, "wb") as handle:
				handle.write(content)
			STATE["paths"][self["file_url"]] = path
		STATE["files"].append(self)
		STATE["inserted"].append(self)
		STATE["events"].append(("insert", self.get("file_name")))
		return self

	def insert(self, ignore_permissions=False, **kw):
		failure = STATE.get("insert_raises")
		if failure and self.get("custom_drive_file_id"):
			# The link-only insert, after the bytes are in Drive (a deadlock, a lost connection).
			STATE["insert_raises"] = None
			raise failure
		return self._store()

	def save(self, ignore_permissions=False, **kw):
		return self._store()

	def db_set(self, field, value, update_modified=True):
		self[field] = value

	def get_content(self):
		# frappe 16.61 decodes a text file (utf-8-sig, utf-8, windows-1250, windows-1252).
		content = STATE["disk"][self["file_url"]]
		if (mimetypes.guess_type(self.get("file_name") or "")[0] or "").startswith("text/"):
			for encoding in ("utf-8-sig", "utf-8", "windows-1250", "windows-1252"):
				try:
					return content.decode(encoding)
				except UnicodeDecodeError:
					continue
		return content

	def get_full_path(self):
		return STATE["paths"][self["file_url"]]

	def validate_file_extension(self):
		name = self.get("file_name") or ""
		extension = name.rsplit(".", 1)[-1].upper() if "." in name else ""
		if extension in STATE["refused_ext"]:
			raise _ValidationError(f"File type of {extension} is not allowed")

	def validate_attachment_limit(self):
		if STATE["attachment_full"]:
			raise _ValidationError("Maximum Attachment Limit has been reached")


class _ProjectDoc(_Dict):
	def check_permission(self, ptype="read"):
		STATE["perm_checks"].append((self["name"], ptype))
		if ptype == "write" and not STATE["can_write"]:
			raise _PermissionError("no write")

	def has_permission(self, ptype="read"):
		return ptype != "write" or STATE["can_write"]


def _reset_state():
	STATE.clear()
	STATE.update(
		{
			"seq": 0,
			"files": [],
			"inserted": [],
			"disk": {},
			"deleted_paths": [],
			"logs": [],
			"errors": [],
			"throttled": [],
			"enqueued": [],
			"rollbacks": 0,
			"commits": 0,
			"after_commit": [],
			"perm_checks": [],
			"can_write": True,
			"configured": True,
			"template": [],
			"max_file_size": 1000 * 1024 * 1024,
			"projects": {
				"PRJ-1": _Dict(
					name="PRJ-1",
					project_name="Fountain Plaza",
					customer="CUST-1",
					project_type="Build",
					custom_drive_folder_id="fold-PRJ-1",
					custom_drive_folder_missing=0,
				),
			},
			"customers": {
				"CUST-1": _Dict(
					customer_name="Acme Water Co", custom_drive_folder_id="", custom_drive_folder_missing=0
				),
			},
			# Drive: (parent id, name) -> folder id; the service's own uploads.
			"drive_folders": {},
			"drive_created": [],
			"subfolder_calls": [],
			"upload_raises": None,
			"service_raises": None,
			"sync_enabled": 1,
			# Named locks, commits, inserts and uploads, in the order they happened.
			"events": [],
			"busy_locks": set(),
			"on_get_lock": {},
			"lock_waits": [],
			"on_upload": None,
			"fail_parents": set(),
			"drive_existing": [],
			"drive_updates": [],
			"drive_queries": [],
			"paths": {},
			"tmp": tempfile.mkdtemp(dir=TMP),
			"now": datetime.datetime(2026, 12, 8, 9, 0, 0),
			"refused_ext": set(),
			"attachment_full": False,
			"insert_raises": None,
			"deleted_docs": [],
			"comments": [],
		}
	)


# ------------------------------------------------------------------ a fake Drive


def _link(file_id):
	return f"https://drive.google.com/file/d/{file_id}/view?usp=drivesdk"


def _md5(content):
	return hashlib.md5(content).hexdigest()


class _Request:
	def __init__(self, body, media=None):
		self.body = body
		self.media = media

	def execute(self, num_retries=0):
		STATE["num_retries"] = num_retries
		if STATE["upload_raises"]:
			raise STATE["upload_raises"]
		if self.body["parents"][0] in STATE["fail_parents"]:
			raise _HttpError(500)
		file_id = f"drv-{len(STATE['drive_created']) + 1}"
		content = self.media.content if self.media else b""
		# Google answers with the fields asked for: the size (a string) and the MD5 of the bytes.
		stored = {"size": str(len(content)), "md5Checksum": _md5(content)}
		STATE["drive_created"].append({"id": file_id, "webViewLink": _link(file_id), **stored, **self.body})
		STATE["events"].append(("upload", self.body["name"]))
		if STATE["on_upload"]:
			STATE["on_upload"]()
		return {"id": file_id, "name": self.body["name"], "webViewLink": _link(file_id), **stored}


class _Call:
	def __init__(self, fn):
		self.fn = fn

	def execute(self, num_retries=0):
		return self.fn()


def _drive_files():
	return STATE["drive_existing"] + STATE["drive_created"]


class _Files:
	def create(self, body=None, media_body=None, supportsAllDrives=False, fields=None):
		STATE["create_kwargs"] = {
			"supportsAllDrives": supportsAllDrives,
			"fields": fields,
			"media": media_body,
		}
		return _Request(body, media_body)

	def list(self, q=None, **kwargs):
		STATE["drive_queries"].append((q, kwargs))

		def run():
			key = re.search(r"value='([^']*)'", q).group(1)
			parent = re.search(r"'([^']*)' in parents", q).group(1)
			hits = [
				{
					"id": f["id"],
					"name": f["name"],
					"webViewLink": f.get("webViewLink"),
					"size": f.get("size"),
					"md5Checksum": f.get("md5Checksum"),
				}
				for f in _drive_files()
				if (f.get("appProperties") or {}).get(pf.DRIVE_KEY_PROPERTY) == key
				and parent in (f.get("parents") or [])
				and not f.get("trashed")
			]
			return {"files": hits}

		return _Call(run)

	def update(self, fileId=None, body=None, supportsAllDrives=False, fields=None):
		def run():
			STATE["drive_updates"].append((fileId, dict(body)))
			for f in _drive_files():
				if f["id"] == fileId:
					f.update(body)
					return {"id": f["id"], "name": f["name"], "webViewLink": f.get("webViewLink")}
			return {"id": fileId, **body}

		return _Call(run)


class _Service:
	def files(self):
		return _Files()


class _Media:
	def __init__(self, stream, mimetype=None, chunksize=None, resumable=False):
		self.content = stream.getvalue()
		self.mimetype = mimetype
		self.chunksize = chunksize
		self.resumable = resumable


def _find_folder(service, name, parent_id, shared_drive_id=None):
	return STATE["drive_folders"].get((parent_id, name))


def _create_folder(service, name, parent_id, shared_drive_id=None):
	folder_id = f"new-{name}"
	STATE["drive_folders"][(parent_id, name)] = folder_id
	return folder_id, f"https://drive.google.com/drive/folders/{folder_id}"


def _create_project_subfolders(service, folder_id, shared_drive_id, project_type=None):
	STATE["subfolder_calls"].append((folder_id, project_type))


def _get_drive_service():
	if STATE["service_raises"]:
		raise STATE["service_raises"]
	return _Service(), "shared-drive"


# ------------------------------------------------------------------ the frappe stub


def _install_stubs():
	frappe = types.ModuleType("frappe")
	frappe._dict = _Dict
	frappe.flags = _Dict()
	frappe.local = types.SimpleNamespace()
	frappe.form_dict = _Dict()
	frappe.session = _Dict(user="someone@example.com")
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe.ValidationError = _ValidationError
	frappe.PermissionError = _PermissionError
	frappe.get_traceback = lambda: "Traceback (most recent call last):\nValueError: boom"
	frappe.__dict__["_"] = lambda s, *a, **k: s

	def _throw(message, *a, **k):
		raise _ValidationError(message)

	frappe.throw = _throw

	def _log_error(title=None, message=None, *a, **k):
		STATE["errors"].append((title, message))

	frappe.log_error = _log_error
	frappe.enqueue = lambda method, **kwargs: STATE["enqueued"].append((method, kwargs))

	def _cached_doc(doctype, *a, **k):
		return _Dict(
			attachment_sync_enabled=STATE["sync_enabled"],
			service_account_json="****" if STATE["configured"] else "",
			shared_drive_id="shared-drive" if STATE["configured"] else "",
			project_folder_template=STATE["template"],
		)

	frappe.get_cached_doc = _cached_doc
	frappe.get_single = _cached_doc

	def _get_doc(doctype=None, name=None, *a, **k):
		if isinstance(doctype, dict):
			payload = doctype
			if payload.get("doctype") == "Drive Sync Log":
				row = _Dict(payload)
				row.insert = lambda **kw: STATE["logs"].append(dict(payload))
				return row
			return _FileDoc(payload)
		if doctype == "Project":
			return _ProjectDoc(STATE["projects"][name])
		if doctype == "File":
			return next(row for row in STATE["files"] if row["name"] == name)
		raise AssertionError(f"get_doc({doctype}) not stubbed")

	frappe.get_doc = _get_doc

	def _table(doctype):
		if doctype == "File":
			return STATE["files"]
		if doctype == "Project":
			return list(STATE["projects"].values())
		if doctype == "Drive Sync Log":
			return []
		raise AssertionError(f"table {doctype} not stubbed")

	def _get_all(
		doctype,
		filters=None,
		fields=None,
		pluck=None,
		order_by=None,
		limit_page_length=None,
		limit=None,
		or_filters=None,
		**kw,
	):
		rows = [row for row in _table(doctype) if _matches(row, filters, or_filters)]
		cap = limit_page_length or limit
		if cap:
			rows = rows[:cap]
		if pluck:
			return [row.get(pluck) for row in rows]
		return [_Dict(row) for row in rows]

	frappe.get_all = _get_all

	def _get_value(doctype, name, fields, as_dict=False, for_update=False, **kw):
		if for_update:
			STATE.setdefault("locked", []).append((doctype, name))
		if isinstance(name, dict):
			row = next((r for r in _table(doctype) if _matches(r, name)), None)
		elif doctype == "Project":
			row = STATE["projects"].get(name)
		elif doctype == "Customer":
			row = STATE["customers"].get(name)
		elif doctype == "File":
			row = next((r for r in STATE["files"] if r["name"] == name), None)
		else:
			raise AssertionError(f"get_value({doctype}) not stubbed")
		if row is None:
			return None
		if isinstance(fields, (list, tuple)):
			picked = _Dict({f: row.get(f) for f in fields})
			return picked if as_dict else [picked[f] for f in fields]
		return row.get(fields)

	def _set_value(doctype, name, field, value=None, update_modified=True, **kw):
		changes = field if isinstance(field, dict) else {field: value}
		if doctype == "Project":
			STATE["projects"][name].update(changes)
		elif doctype == "File":
			next(r for r in STATE["files"] if r["name"] == name).update(changes)
			STATE["events"].append(("set", name, tuple(sorted(changes))))
		else:
			raise AssertionError(f"set_value({doctype}) not stubbed")

	def _exists(doctype, filters=None, *a, **k):
		if isinstance(filters, str):
			if doctype == "Project":
				return filters if filters in STATE["projects"] else None
			return filters if any(r["name"] == filters for r in _table(doctype)) else None
		hits = [row for row in _table(doctype) if _matches(row, filters)]
		return hits[0].get("name") if hits else None

	def _rollback(*a, **k):
		STATE["rollbacks"] += 1
		STATE["events"].append(("rollback",))

	def _commit(*a, **k):
		STATE["commits"] += 1
		STATE["events"].append(("commit",))

	def _delete_doc(doctype, name, force=False, ignore_permissions=False, **kw):
		# frappe 16.61 delete_doc -> File.on_trash: an "Attachment Removed" comment on the parent,
		# and after the commit the bytes, unless another File shares their content hash.
		if doctype != "File":
			raise AssertionError(f"delete_doc({doctype}) not stubbed")
		row = next(r for r in STATE["files"] if r["name"] == name)
		STATE["files"].remove(row)
		STATE["events"].append(("delete_doc", name))
		STATE["deleted_docs"].append((name, force, ignore_permissions))
		STATE["comments"].append(
			(
				"Attachment Removed",
				row.get("attached_to_doctype"),
				row.get("attached_to_name"),
				row["file_name"],
			)
		)

		def delete_file_on_disk():
			shared = row.get("content_hash") and any(
				r.get("content_hash") == row.get("content_hash") for r in STATE["files"]
			)
			if row.get("content_hash") and not shared:
				STATE["deleted_paths"].append(row.get("file_url"))

		STATE["after_commit"].append(delete_file_on_disk)

	frappe.delete_doc = _delete_doc

	def _sql(query, values=None, *a, **k):
		q = " ".join(query.split()).lower()
		if q.startswith("select get_lock("):
			name, wait = values
			STATE["events"].append(("get_lock", name))
			STATE["lock_waits"].append((name, wait))
			hook = STATE["on_get_lock"].pop(name, None)
			if hook:
				hook()  # what another request committed while this one waited
			return ((0,),) if name in STATE["busy_locks"] else ((1,),)
		if q.startswith("select release_lock("):
			STATE["events"].append(("release_lock", values[0]))
			return ((1,),)
		if q.startswith("update `tabproject` set `custom_drive_folder_id`") and "coalesce" in q:
			folder_id, project = values
			STATE["events"].append(("claim", project))
			row = STATE["projects"].get(project)
			if row is not None and not row.get("custom_drive_folder_id"):
				row["custom_drive_folder_id"] = folder_id
			return ()
		raise AssertionError(f"sql not stubbed: {query}")

	frappe.db = types.SimpleNamespace(
		get_value=_get_value,
		set_value=_set_value,
		exists=_exists,
		count=lambda doctype, filters=None: len([r for r in _table(doctype) if _matches(r, filters)]),
		has_column=lambda *a, **k: True,
		rollback=_rollback,
		commit=_commit,
		sql=_sql,
		after_commit=types.SimpleNamespace(add=lambda fn: STATE["after_commit"].append(fn)),
	)

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(v or 0)
	utils.now_datetime = lambda: STATE["now"]
	utils.add_to_date = lambda date, minutes=0, **kw: date + datetime.timedelta(minutes=minutes)
	frappe.utils = utils

	core = types.ModuleType("frappe.core")
	api = types.ModuleType("frappe.core.api")
	api_file = types.ModuleType("frappe.core.api.file")
	api_file.get_max_file_size = lambda: STATE["max_file_size"]
	doctype_pkg = types.ModuleType("frappe.core.doctype")
	file_pkg = types.ModuleType("frappe.core.doctype.file")
	file_utils = types.ModuleType("frappe.core.doctype.file.utils")
	file_utils.delete_file = lambda path: STATE["deleted_paths"].append(path)
	for name, module in {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.core": core,
		"frappe.core.api": api,
		"frappe.core.api.file": api_file,
		"frappe.core.doctype": doctype_pkg,
		"frappe.core.doctype.file": file_pkg,
		"frappe.core.doctype.file.utils": file_utils,
	}.items():
		sys.modules[name] = module

	googleapiclient = types.ModuleType("googleapiclient")
	errors = types.ModuleType("googleapiclient.errors")
	errors.HttpError = _HttpError
	discovery = types.ModuleType("googleapiclient.discovery")
	discovery.build = lambda *a, **k: None
	http_mod = types.ModuleType("googleapiclient.http")
	http_mod.MediaIoBaseUpload = _Media
	googleapiclient.errors, googleapiclient.discovery, googleapiclient.http = errors, discovery, http_mod
	sys.modules["googleapiclient"] = googleapiclient
	sys.modules["googleapiclient.errors"] = errors
	sys.modules["googleapiclient.discovery"] = discovery
	sys.modules["googleapiclient.http"] = http_mod
	google = sys.modules.get("google") or types.ModuleType("google")
	oauth2 = types.ModuleType("google.oauth2")
	service_account = types.ModuleType("google.oauth2.service_account")
	service_account.Credentials = types.SimpleNamespace(from_service_account_info=lambda *a, **k: None)
	oauth2.service_account = service_account
	google.oauth2 = oauth2
	sys.modules["google"] = google
	sys.modules["google.oauth2"] = oauth2
	sys.modules["google.oauth2.service_account"] = service_account


def setUpModule():
	global pf, drive_sync, TMP
	TMP = tempfile.mkdtemp(prefix="ee-project-files-")
	_install_stubs()
	_reset_state()
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.google_drive"):
			del sys.modules[name]
	from erpnext_enhancements.google_drive import drive_sync as sync_module
	from erpnext_enhancements.google_drive import project_files as module

	drive_sync = sync_module
	pf = module
	pf.find_folder = _find_folder
	pf.create_folder = _create_folder
	pf.create_project_subfolders = _create_project_subfolders
	pf.get_drive_service = _get_drive_service
	pf.log_error_throttled = lambda message, title, **kw: STATE["throttled"].append((title, message))


def tearDownModule():
	shutil.rmtree(TMP, ignore_errors=True)


def _upload(
	content=b"jpeg-bytes",
	filename="IMG_0001.jpg",
	project="PRJ-1",
	target="auto",
	doctype="Project",
	key=None,
):
	sys.modules["frappe"].local.uploaded_file = content
	sys.modules["frappe"].local.uploaded_filename = filename
	sys.modules["frappe"].form_dict = _Dict(doctype=doctype, docname=project, target=target)
	if key is not None:
		sys.modules["frappe"].form_dict["upload_key"] = key
	pf.frappe.form_dict = sys.modules["frappe"].form_dict
	return pf.receive_project_file()


PICTURES = ("fold-PRJ-1", "Project Management")


def _with_pictures_folder():
	STATE["drive_folders"][PICTURES] = "pm"
	STATE["drive_folders"][("pm", "Pictures")] = "pics"


class TestChoosingTheFolder(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_photos_and_videos_go_to_pictures_by_default(self):
		for name in ("IMG_0001.jpg", "shot.HEIC", "clip.mov", "walkthrough.mp4", "plan.png"):
			self.assertEqual(pf.resolve_target("auto", name), "Project Management/Pictures", name)

	def test_everything_else_goes_to_the_project_folder(self):
		for name in ("contract.pdf", "budget.xlsx", "part.SLDPRT", "notes", "mov"):
			self.assertEqual(pf.resolve_target("auto", name), "", name)

	def test_a_chosen_folder_is_honoured(self):
		self.assertEqual(pf.resolve_target("Design", "IMG_0001.jpg"), "Design")
		self.assertEqual(pf.resolve_target("/", "IMG_0001.jpg"), "")

	def test_a_folder_outside_the_template_is_automatic_not_a_path(self):
		# An old tab or a hand-made request must not choose an arbitrary Drive path.
		self.assertEqual(pf.resolve_target("../../Elsewhere", "contract.pdf"), "")
		self.assertEqual(pf.resolve_target("Elsewhere", "IMG_0001.jpg"), "Project Management/Pictures")

	def test_a_template_without_pictures_sends_photos_to_the_project_folder(self):
		STATE["template"] = [_Dict(folder_path="Design", project_type=None)]
		self.assertEqual(pf.resolve_target("auto", "IMG_0001.jpg"), "")

	def test_targets_offer_automatic_project_folder_and_the_template(self):
		values = [choice["value"] for choice in pf.upload_targets()]
		self.assertEqual(values[:2], [pf.AUTO_TARGET, pf.ROOT_TARGET])
		self.assertIn("Project Management/Pictures", values)
		labels = [choice["label"] for choice in pf.upload_targets()]
		self.assertIn("Project Management › Pictures", labels)
		self.assertNotEqual(pf.AUTO_TARGET, "", "an empty Select value reads as nothing chosen")


class TestDriveFirstUpload(unittest.TestCase):
	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_a_photo_goes_to_pictures_and_the_project_gets_a_link_only_file(self):
		result = _upload()
		self.assertEqual(result["stored"], "drive")
		created = STATE["drive_created"][0]
		self.assertEqual(created["parents"], ["pics"])
		self.assertEqual(created["name"], "IMG_0001.jpg")
		self.assertTrue(STATE["create_kwargs"]["supportsAllDrives"])
		media = STATE["create_kwargs"]["media"]
		self.assertEqual(media.content, b"jpeg-bytes")
		self.assertTrue(media.resumable)
		self.assertEqual(media.chunksize % (256 * 1024), 0, "Drive wants chunks in 256 KB multiples")
		[file_doc] = STATE["inserted"]
		self.assertEqual(file_doc["file_url"], "https://drive.google.com/file/d/drv-1/view?usp=drivesdk")
		self.assertEqual(file_doc["custom_drive_file_id"], "drv-1")
		self.assertEqual(file_doc["is_private"], 1)
		self.assertEqual(
			(file_doc["attached_to_doctype"], file_doc["attached_to_name"]), ("Project", "PRJ-1")
		)
		self.assertEqual(file_doc["file_name"], "Project Management › Pictures › IMG_0001.jpg")
		self.assertNotIn("content", file_doc)
		self.assertEqual(STATE["disk"], {}, "no bytes are kept in ERPNext")
		self.assertNotIn(pf.PENDING_FIELD, file_doc)
		self.assertEqual(result["file_url"], file_doc["file_url"])
		self.assertIn(("PRJ-1", "write"), STATE["perm_checks"])
		self.assertEqual(
			[(log["action"], log["status"]) for log in STATE["logs"]], [("Upload to Drive", "Success")]
		)

	def test_a_document_goes_to_the_project_folder(self):
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["fold-PRJ-1"])
		self.assertEqual(STATE["inserted"][0]["file_name"], "contract.pdf")

	def test_a_missing_subfolder_is_made(self):
		STATE["drive_folders"].clear()
		_upload()
		self.assertEqual(STATE["drive_folders"][PICTURES], "new-Project Management")
		self.assertEqual(STATE["drive_folders"][("new-Project Management", "Pictures")], "new-Pictures")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["new-Pictures"])

	def test_two_camera_shots_with_one_name_stay_two_files(self):
		# Frappe's sidebar draws one row per file_name and deletes every file of that name.
		_upload(filename="image.jpg")
		_upload(filename="IMAGE.jpg")
		names = [f["file_name"] for f in STATE["inserted"]]
		self.assertEqual(
			names,
			["Project Management › Pictures › image.jpg", "Project Management › Pictures › IMAGE (2).jpg"],
		)
		self.assertEqual([c["name"] for c in STATE["drive_created"]], ["image.jpg", "IMAGE (2).jpg"])

	def test_a_folder_part_in_the_browser_name_is_dropped(self):
		_upload(filename="C:\\Users\\someone\\Pictures\\site.jpg")
		self.assertEqual(STATE["drive_created"][0]["name"], "site.jpg")


class TestOnceOnTheProject(unittest.TestCase):
	"""The hourly shadow walk over a listing that holds the uploaded file adds nothing for it."""

	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_the_shadow_walk_neither_duplicates_nor_renames_an_upload(self):
		_upload(filename="IMG_0001.jpg")
		[uploaded] = STATE["inserted"]

		def folder(id_, name):
			return {
				"id": id_,
				"name": name,
				"mimeType": drive_sync.FOLDER_MIME,
				"webViewLink": f"https://drive.google.com/drive/folders/{id_}",
			}

		item = {
			"id": "drv-1",
			"name": "IMG_0001.jpg",
			"mimeType": "image/jpeg",
			"webViewLink": "https://drive.google.com/file/d/drv-1/view?usp=drivesdk",
		}
		index = {
			"children": {
				"fold-PRJ-1": [folder("pm", "Project Management")],
				"pm": [folder("pics", "Pictures")],
				"pics": [item],
			},
			"ids": {"fold-PRJ-1", "pm", "pics", "drv-1"},
		}
		before = len(STATE["files"])
		drive_sync._sync_folder_shadows(None, "Project", "PRJ-1", "fold-PRJ-1", {}, index)
		same_id = [f for f in STATE["files"] if f.get("custom_drive_file_id") == "drv-1"]
		self.assertEqual(len(same_id), 1, "the upload must show once")
		self.assertEqual(
			uploaded["file_name"],
			"Project Management › Pictures › IMG_0001.jpg",
			"the walk keeps the name the upload gave it",
		)
		# The two folders were new to ERPNext and get their usual folder shadows; nothing else.
		self.assertEqual(len(STATE["files"]) - before, 2)


class TestFolderIsMadeWhenMissing(unittest.TestCase):
	def setUp(self):
		_reset_state()
		STATE["projects"]["PRJ-1"]["custom_drive_folder_id"] = ""

	def test_under_the_customers_linked_folder(self):
		STATE["customers"]["CUST-1"]["custom_drive_folder_id"] = "cust-folder"
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertEqual(
			STATE["drive_folders"][("cust-folder", "PRJ-1 - Fountain Plaza")], "new-PRJ-1 - Fountain Plaza"
		)
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_id"], "new-PRJ-1 - Fountain Plaza")
		self.assertEqual(STATE["subfolder_calls"], [("new-PRJ-1 - Fountain Plaza", "Build")])
		folder_lock = pf._lock_name("folder", "PRJ-1")
		self.assertIn(("get_lock", folder_lock), STATE["events"], "two uploads at once must make one folder")
		self.assertIn(("release_lock", folder_lock), STATE["events"])
		self.assertEqual(STATE.get("locked", []), [], "and no row lock")
		self.assertEqual(STATE["logs"][0]["action"], "Provision Folder")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["new-PRJ-1 - Fountain Plaza"])

	def test_by_customer_name_when_the_customer_has_no_live_folder(self):
		STATE["customers"]["CUST-1"].update(custom_drive_folder_id="dead", custom_drive_folder_missing=1)
		STATE["drive_folders"][("shared-drive", "Acme Water Co")] = "acme"
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertIn(("acme", "PRJ-1 - Fountain Plaza"), STATE["drive_folders"])

	def test_unknown_customer_when_the_project_has_none(self):
		STATE["projects"]["PRJ-1"]["customer"] = ""
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertIn(("shared-drive", "Unknown Customer"), STATE["drive_folders"])
		self.assertIn(("new-Unknown Customer", "PRJ-1 - Fountain Plaza"), STATE["drive_folders"])

	def test_an_existing_folder_of_that_name_is_linked_not_duplicated(self):
		STATE["customers"]["CUST-1"]["custom_drive_folder_id"] = "cust-folder"
		STATE["drive_folders"][("cust-folder", "PRJ-1 - Fountain Plaza")] = "already-there"
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_id"], "already-there")
		self.assertEqual(len([k for k in STATE["drive_folders"] if k[1] == "PRJ-1 - Fountain Plaza"]), 1)


class TestHeldWhenDriveDoesNotTakeIt(unittest.TestCase):
	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def _assert_held(self, result, target):
		self.assertEqual(result["stored"], "erpnext")
		[held] = STATE["inserted"]
		self.assertEqual(held["is_private"], 1)
		self.assertTrue(held["file_url"].startswith("/private/files/"))
		self.assertEqual(held[pf.PENDING_FIELD], target)
		self.assertEqual((held["attached_to_doctype"], held["attached_to_name"]), ("Project", "PRJ-1"))
		self.assertIn(held["file_url"], STATE["disk"])
		return held

	def test_drive_down(self):
		STATE["upload_raises"] = _HttpError(503)
		result = _upload()
		self._assert_held(result, "Project Management/Pictures")
		self.assertEqual(STATE["rollbacks"], 1)
		self.assertEqual(len(STATE["throttled"]), 1, "logged, throttled")
		self.assertIn("moves to the Drive folder by itself", result["message"])

	def test_drive_not_set_up(self):
		STATE["configured"] = False
		self._assert_held(_upload(content=b"%PDF", filename="contract.pdf"), pf.ROOT_TARGET)
		self.assertEqual(STATE["drive_created"], [])

	def test_service_account_unusable(self):
		STATE["service_raises"] = RuntimeError("Failed to initialize Google Drive service")
		self._assert_held(_upload(), "Project Management/Pictures")

	def test_a_folder_flagged_missing_is_not_replaced(self):
		STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"] = 1
		self._assert_held(_upload(), "Project Management/Pictures")
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_id"], "fold-PRJ-1")
		self.assertEqual(STATE["drive_created"], [])

	def test_a_404_on_the_project_folder_flags_it_after_the_rollback(self):
		STATE["upload_raises"] = _HttpError(404)
		self._assert_held(_upload(content=b"%PDF", filename="contract.pdf"), pf.ROOT_TARGET)
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"], 1)

	def test_the_old_mirror_leaves_a_held_file_alone(self):
		STATE["upload_raises"] = _HttpError(503)
		_upload()
		STATE["enqueued"].clear()
		drive_sync.on_file_attached(STATE["inserted"][0])
		self.assertEqual(STATE["enqueued"], [])

	def test_the_old_mirror_still_mirrors_an_ordinary_attachment(self):
		ordinary = _FileDoc(
			name="f-old",
			attached_to_doctype="Project",
			attached_to_name="PRJ-1",
			file_url="/private/files/a.pdf",
		)
		drive_sync.on_file_attached(ordinary)
		self.assertEqual(
			[m for m, _kw in STATE["enqueued"]],
			["erpnext_enhancements.google_drive.drive_sync.upload_attachment_to_drive"],
		)


class TestRefusals(unittest.TestCase):
	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_no_bytes_is_refused(self):
		# A request straight to the method, not through upload_file.
		with self.assertRaises(_ValidationError):
			_upload(content=None)
		self.assertEqual(STATE["inserted"], [])

	def test_only_a_project(self):
		with self.assertRaises(_ValidationError):
			_upload(doctype="Customer")

	def test_write_permission_is_required(self):
		STATE["can_write"] = False
		with self.assertRaises(_PermissionError):
			_upload()
		self.assertEqual(STATE["drive_created"], [])

	def test_over_the_limit_is_refused_and_pointed_at_drive(self):
		too_big = b"x" * (pf.MAX_UPLOAD_BYTES + 1)
		with self.assertRaises(_ValidationError) as caught:
			_upload(content=too_big, filename="long.mov")
		self.assertIn("Drive folder", str(caught.exception))
		self.assertEqual(STATE["drive_created"], [])
		self.assertEqual(STATE["inserted"], [], "not held either: it would never fit")

	def test_frappes_lower_limit_wins(self):
		STATE["max_file_size"] = 5
		with self.assertRaises(_ValidationError):
			_upload(content=b"123456")


class TestHeldFileSweep(unittest.TestCase):
	def setUp(self):
		_reset_state()
		_with_pictures_folder()
		STATE["upload_raises"] = _HttpError(503)
		_upload(content=b"jpeg-bytes", filename="IMG_0002.jpg")
		STATE["upload_raises"] = None
		self.held = STATE["inserted"][0]
		STATE["inserted"].clear()
		STATE["logs"].clear()

	def test_nothing_held_queues_nothing(self):
		self.held[pf.PENDING_FIELD] = None
		pf.move_pending_project_files()
		self.assertEqual(STATE["enqueued"], [])

	def test_held_files_queue_one_deduplicated_job(self):
		pf.move_pending_project_files()
		[(method, kwargs)] = STATE["enqueued"]
		self.assertEqual(
			method, "erpnext_enhancements.google_drive.project_files.run_move_pending_project_files"
		)
		self.assertEqual(kwargs["job_id"], pf.SWEEP_JOB_ID)
		self.assertTrue(kwargs["deduplicate"])
		self.assertEqual(kwargs["queue"], "long")

	def test_not_set_up_queues_nothing(self):
		STATE["configured"] = False
		pf.move_pending_project_files()
		self.assertEqual(STATE["enqueued"], [])

	def test_a_held_file_becomes_the_drive_link_in_place(self):
		local_url = self.held["file_url"]
		name = self.held["name"]
		pf.run_move_pending_project_files()
		self.assertEqual(self.held["name"], name, "same File row")
		self.assertEqual(self.held["file_url"], "https://drive.google.com/file/d/drv-1/view?usp=drivesdk")
		self.assertEqual(self.held["custom_drive_file_id"], "drv-1")
		self.assertIsNone(self.held[pf.PENDING_FIELD])
		self.assertIsNone(self.held["content_hash"])
		self.assertEqual(self.held["file_name"], "Project Management › Pictures › IMG_0002.jpg")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["pics"])
		self.assertEqual(STATE["inserted"], [], "no second File row")
		self.assertEqual(STATE.get("locked", []), [], "no row lock while the bytes go to Google")
		# The local bytes go only after the commit.
		self.assertEqual(STATE["deleted_paths"], [])
		for fn in STATE["after_commit"]:
			fn()
		self.assertEqual(STATE["deleted_paths"], [local_url])

	def test_shared_bytes_stay_on_disk(self):
		STATE["files"].append(_FileDoc(name="other", file_url=self.held["file_url"], content_hash="x"))
		pf.run_move_pending_project_files()
		for fn in STATE["after_commit"]:
			fn()
		self.assertEqual(STATE["deleted_paths"], [])

	def test_its_own_name_does_not_count_as_taken(self):
		pf.run_move_pending_project_files()
		self.assertEqual(STATE["drive_created"][0]["name"], "IMG_0002.jpg")

	def test_one_failure_does_not_stop_the_rest(self):
		STATE["upload_raises"] = _HttpError(503)
		_upload(content=b"jpeg-2", filename="IMG_0003.jpg")
		STATE["upload_raises"] = None
		second = STATE["inserted"][-1]
		calls = {"n": 0}
		real = _Request.execute

		def flaky(self_, num_retries=0):
			calls["n"] += 1
			if calls["n"] == 1:
				raise _HttpError(500)
			return real(self_, num_retries)

		_Request.execute = flaky
		try:
			pf.run_move_pending_project_files()
		finally:
			_Request.execute = real
		self.assertTrue(self.held[pf.PENDING_FIELD], "the first stays held")
		self.assertIsNone(second[pf.PENDING_FIELD], "the second moved")
		self.assertTrue(any("IMG" in m or "held File" in m for _t, m in STATE["throttled"]))

	def test_a_project_that_is_gone_stops_the_retries(self):
		del STATE["projects"]["PRJ-1"]
		self.assertFalse(pf.move_held_file(self.held["name"]))
		self.assertIsNone(self.held[pf.PENDING_FIELD])
		self.assertTrue(self.held["file_url"].startswith("/private/files/"), "left where it is")


class TestUploadContext(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_context(self):
		ctx = pf.get_upload_context("PRJ-1")
		self.assertTrue(ctx["can_upload"])
		self.assertTrue(ctx["drive_configured"])
		self.assertTrue(ctx["folder_linked"])
		self.assertFalse(ctx["folder_missing"])
		self.assertEqual(ctx["max_file_size"], pf.MAX_UPLOAD_BYTES)
		self.assertEqual(ctx["pending"], 0)
		self.assertEqual(ctx["targets"][0]["value"], pf.AUTO_TARGET)

	def test_read_only_person(self):
		STATE["can_write"] = False
		self.assertFalse(pf.get_upload_context("PRJ-1")["can_upload"])


def _hold(content=b"jpeg-bytes", filename="IMG_0002.jpg", project="PRJ-1", key=None):
	"""A file the button kept in ERPNext because Drive did not answer."""
	STATE["upload_raises"] = _HttpError(503)
	try:
		_upload(content=content, filename=filename, project=project, key=key)
	finally:
		STATE["upload_raises"] = None
	return STATE["inserted"][-1]


def _drive_copy(file_id, content=b"jpeg-bytes", name="IMG_0001.jpg", parents=("pics",), key=None, **extra):
	"""A file already in Drive under an upload key, as an earlier try left it."""
	return {
		"id": file_id,
		"name": name,
		"parents": list(parents),
		"appProperties": {pf.DRIVE_KEY_PROPERTY: key or KEY},
		"webViewLink": _link(file_id),
		"size": str(len(content)),
		"md5Checksum": _md5(content),
		**extra,
	}


def _second_project():
	STATE["projects"]["PRJ-2"] = _Dict(
		name="PRJ-2",
		project_name="Harbor Walk",
		customer="CUST-1",
		project_type="Build",
		custom_drive_folder_id="fold-PRJ-2",
		custom_drive_folder_missing=0,
	)


KEY = "k3y-0123456789abcdefXYZ"


class TestLocksAreShort(unittest.TestCase):
	"""Review, item 1: nothing holds the Project's row lock while bytes go to Google."""

	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def _between(self, start, end):
		events = STATE["events"]
		return events[events.index(start) : events.index(end) + 1]

	def test_a_project_with_a_folder_takes_no_row_lock_and_no_folder_lock(self):
		_upload()
		self.assertEqual(STATE.get("locked", []), [], "no SELECT ... FOR UPDATE on the Project")
		taken = [name for event, *rest in STATE["events"] if event == "get_lock" for name in rest]
		self.assertNotIn(pf._lock_name("folder", "PRJ-1"), taken)

	def test_the_name_and_the_insert_are_settled_after_the_upload_under_the_names_lock(self):
		_upload()
		names = pf._lock_name("names", "PRJ-1")
		events = STATE["events"]
		self.assertLess(
			events.index(("upload", "IMG_0001.jpg")),
			events.index(("get_lock", names)),
			"no lock is held while the bytes go to Google",
		)
		inside = self._between(("get_lock", names), ("release_lock", names))
		self.assertIn(("insert", "Project Management › Pictures › IMG_0001.jpg"), inside)
		insert_at = inside.index(("insert", "Project Management › Pictures › IMG_0001.jpg"))
		self.assertIn(("commit",), inside[:insert_at], "a fresh read of the names other uploads took")
		self.assertIn(("commit",), inside[insert_at:], "committed before the next upload may look")

	def test_making_a_folder_is_locked_and_committed_before_the_upload(self):
		STATE["projects"]["PRJ-1"]["custom_drive_folder_id"] = ""
		_upload(content=b"%PDF", filename="contract.pdf")
		folder = pf._lock_name("folder", "PRJ-1")
		inside = self._between(("get_lock", folder), ("release_lock", folder))
		self.assertIn(("claim", "PRJ-1"), inside)
		self.assertIn(("commit",), inside[inside.index(("claim", "PRJ-1")) :])
		events = STATE["events"]
		self.assertLess(events.index(("release_lock", folder)), events.index(("upload", "contract.pdf")))
		self.assertEqual(STATE.get("locked", []), [])
		self.assertEqual(dict(STATE["lock_waits"])[folder], pf.FOLDER_LOCK_WAIT)

	def test_a_folder_made_while_this_upload_waited_for_the_lock_is_used(self):
		STATE["projects"]["PRJ-1"]["custom_drive_folder_id"] = ""
		STATE["on_get_lock"][pf._lock_name("folder", "PRJ-1")] = lambda: STATE["projects"]["PRJ-1"].update(
			custom_drive_folder_id="theirs"
		)
		_upload(content=b"%PDF", filename="contract.pdf")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["theirs"])
		self.assertEqual(STATE["subfolder_calls"], [], "no second folder")
		self.assertNotIn(("claim", "PRJ-1"), STATE["events"])

	def test_a_folder_the_opportunity_hand_off_linked_meanwhile_stands(self):
		STATE["projects"]["PRJ-1"]["custom_drive_folder_id"] = ""
		real = pf.create_project_subfolders

		def meanwhile(service, folder_id, shared_drive_id, project_type=None):
			STATE["projects"]["PRJ-1"]["custom_drive_folder_id"] = "from-the-hand-off"

		pf.create_project_subfolders = meanwhile
		try:
			_upload(content=b"%PDF", filename="contract.pdf")
		finally:
			pf.create_project_subfolders = real
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_id"], "from-the-hand-off")
		self.assertEqual(STATE["drive_created"][0]["parents"], ["from-the-hand-off"])
		self.assertEqual(
			(STATE["logs"][0]["action"], STATE["logs"][0]["status"]), ("Provision Folder", "Skipped")
		)

	def test_a_name_another_upload_took_meanwhile_is_renamed_in_drive(self):
		def another_upload_commits():
			STATE["files"].append(
				_FileDoc(
					name="theirs",
					attached_to_doctype="Project",
					attached_to_name="PRJ-1",
					file_name="Project Management › Pictures › image.jpg",
				)
			)

		STATE["on_upload"] = another_upload_commits
		_upload(filename="image.jpg")
		[mine] = STATE["inserted"]
		self.assertEqual(mine["file_name"], "Project Management › Pictures › image (2).jpg")
		self.assertEqual(STATE["drive_updates"], [("drv-1", {"name": "image (2).jpg"})])
		self.assertEqual(STATE["drive_created"][0]["name"], "image (2).jpg", "Drive and ERPNext agree")

	def test_a_busy_names_lock_holds_the_file_instead_of_failing(self):
		STATE["busy_locks"].add(pf._lock_name("names", "PRJ-1"))
		result = _upload(key=KEY)
		self.assertEqual(result["stored"], "erpnext")
		self.assertEqual(STATE["inserted"][0][pf.KEY_FIELD], KEY, "the sweep finds the Drive copy by it")

	def test_the_sweep_locks_no_file_row(self):
		held = _hold()
		STATE["events"].clear()
		pf.run_move_pending_project_files()
		self.assertIsNone(held[pf.PENDING_FIELD])
		self.assertEqual(STATE.get("locked", []), [])
		names = pf._lock_name("names", "PRJ-1")
		self.assertLess(
			STATE["events"].index(("upload", "IMG_0002.jpg")), STATE["events"].index(("get_lock", names))
		)


class TestTheSweepIsNeverStuck(unittest.TestCase):
	"""Review, item 2: one blocked project or one bad file never stalls the held-file sweep."""

	def setUp(self):
		_reset_state()
		_with_pictures_folder()
		_second_project()

	def test_a_project_whose_folder_is_missing_is_left_out(self):
		blocked = [_hold(filename=f"IMG_{i}.jpg") for i in range(3)]
		healthy = _hold(content=b"%PDF", filename="contract.pdf", project="PRJ-2")
		STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"] = 1
		self.assertEqual(pf._pending_files(1), [healthy["name"]], "older blocked files do not take the batch")
		pf.run_move_pending_project_files()
		self.assertIsNone(healthy[pf.PENDING_FIELD])
		self.assertTrue(all(f[pf.PENDING_FIELD] for f in blocked))
		self.assertTrue(all(not f.get(pf.RETRY_AT_FIELD) for f in blocked), "never tried, never deferred")
		# Relinked in the Drive Link Manager: they all move on the next run.
		STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"] = 0
		pf.run_move_pending_project_files()
		self.assertTrue(all(f[pf.PENDING_FIELD] is None for f in blocked))

	def test_a_failure_waits_longer_each_time_and_the_rest_still_move(self):
		stuck = _hold()
		later = _hold(content=b"%PDF", filename="contract.pdf", project="PRJ-2")
		STATE["fail_parents"].add("pics")  # PRJ-1's Pictures folder refuses every upload
		pf.run_move_pending_project_files()
		self.assertEqual(stuck[pf.ATTEMPTS_FIELD], 1)
		self.assertEqual(stuck[pf.RETRY_AT_FIELD], STATE["now"] + datetime.timedelta(minutes=10))
		self.assertIsNone(later[pf.PENDING_FIELD], "the file behind it moved")
		self.assertEqual(pf._pending_files(50), [], "waiting out its retry")
		STATE["now"] += datetime.timedelta(minutes=11)
		self.assertEqual(pf._pending_files(50), [stuck["name"]])
		pf.run_move_pending_project_files()
		self.assertEqual(stuck[pf.ATTEMPTS_FIELD], 2)
		self.assertEqual(stuck[pf.RETRY_AT_FIELD], STATE["now"] + datetime.timedelta(minutes=30))

	def test_the_wait_tops_out_at_a_day(self):
		stuck = _hold()
		stuck[pf.ATTEMPTS_FIELD] = 40
		STATE["fail_parents"].add("pics")
		pf.run_move_pending_project_files()
		self.assertEqual(stuck[pf.RETRY_AT_FIELD], STATE["now"] + datetime.timedelta(days=1))

	def test_a_moved_file_clears_its_count(self):
		stuck = _hold()
		stuck.update({pf.ATTEMPTS_FIELD: 3, pf.RETRY_AT_FIELD: STATE["now"] - datetime.timedelta(minutes=1)})
		pf.run_move_pending_project_files()
		self.assertIsNone(stuck[pf.PENDING_FIELD])
		self.assertEqual(stuck[pf.ATTEMPTS_FIELD], 0)
		self.assertIsNone(stuck[pf.RETRY_AT_FIELD])

	def test_a_missing_project_folder_flags_the_project_instead_of_deferring_the_file(self):
		held = _hold(content=b"%PDF", filename="contract.pdf")
		STATE["upload_raises"] = _HttpError(404)
		pf.run_move_pending_project_files()
		STATE["upload_raises"] = None
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"], 1)
		self.assertFalse(held.get(pf.RETRY_AT_FIELD), "it moves on the first run after the relink")
		self.assertEqual(pf._pending_files(50), [])


class TestRetryingIsSafe(unittest.TestCase):
	"""Review, item 3: a failure the person saw may have succeeded, so Retry must not duplicate."""

	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_a_retry_after_a_lost_answer_returns_the_same_file(self):
		first = _upload(key=KEY)
		second = _upload(key=KEY)
		self.assertEqual(second["name"], first["name"])
		self.assertEqual(second["stored"], "drive")
		self.assertEqual(len(STATE["drive_created"]), 1, "sent to Drive once")
		[file_doc] = STATE["inserted"]
		self.assertEqual(file_doc[pf.KEY_FIELD], KEY)
		self.assertEqual(STATE["drive_created"][0]["appProperties"], {pf.DRIVE_KEY_PROPERTY: KEY})

	def test_a_retry_while_the_first_try_still_runs_says_so_and_sends_nothing(self):
		STATE["busy_locks"].add(pf._lock_name("upload", KEY))
		with self.assertRaises(_ValidationError) as caught:
			_upload(key=KEY)
		self.assertIn("still being saved", str(caught.exception))
		self.assertEqual(STATE["drive_created"], [])
		self.assertEqual(STATE["inserted"], [])
		self.assertEqual(dict(STATE["lock_waits"])[pf._lock_name("upload", KEY)], pf.UPLOAD_LOCK_WAIT)

	def test_a_first_try_that_finished_during_the_wait_is_seen(self):
		upload_lock = pf._lock_name("upload", KEY)

		def first_try_commits():
			STATE["files"].append(
				_FileDoc(
					name="theirs",
					attached_to_doctype="Project",
					attached_to_name="PRJ-1",
					file_name="Project Management › Pictures › IMG_0001.jpg",
					file_url=_link("drv-0"),
					custom_drive_file_id="drv-0",
					**{pf.KEY_FIELD: KEY},
				)
			)

		STATE["on_get_lock"][upload_lock] = first_try_commits
		result = _upload(key=KEY)
		self.assertEqual((result["name"], result["stored"]), ("theirs", "drive"))
		self.assertEqual(STATE["drive_created"], [])
		events = STATE["events"]
		self.assertEqual(
			events[events.index(("get_lock", upload_lock)) + 1], ("commit",), "read after a commit"
		)
		self.assertIn(("release_lock", upload_lock), events)

	def test_an_upload_that_reached_drive_but_never_its_file_is_linked_not_sent_again(self):
		# The worker was killed between Google's answer and the insert.
		STATE["drive_existing"].append(_drive_copy("drv-early"))
		result = _upload(key=KEY)
		self.assertEqual(result["stored"], "drive")
		self.assertEqual(STATE["drive_created"], [], "not sent again")
		self.assertEqual(STATE["inserted"][0]["custom_drive_file_id"], "drv-early")
		[(query, kwargs)] = STATE["drive_queries"]
		self.assertIn("trashed = false", query)
		self.assertEqual(kwargs["driveId"], "shared-drive")

	def test_a_trashed_copy_or_one_in_another_folder_does_not_count(self):
		for file_id, parents, trashed in (("in-trash", ["pics"], True), ("elsewhere", ["other"], False)):
			STATE["drive_existing"].append(_drive_copy(file_id, parents=parents, trashed=trashed))
		_upload(key=KEY)
		self.assertEqual(len(STATE["drive_created"]), 1)

	def test_a_refused_extension_never_reaches_drive(self):
		STATE["refused_ext"].add("EXE")
		with self.assertRaises(_ValidationError):
			_upload(content=b"MZ", filename="setup.exe", key=KEY)
		self.assertEqual(STATE["drive_created"], [])
		self.assertEqual(STATE["inserted"], [], "not held either: it would be refused there too")

	def test_the_attachment_limit_is_asked_before_drive(self):
		STATE["attachment_full"] = True
		with self.assertRaises(_ValidationError):
			_upload()
		self.assertEqual(STATE["drive_created"], [])

	def test_a_retry_of_a_saved_file_is_answered_even_at_the_attachment_limit(self):
		first = _upload(key=KEY)
		STATE["attachment_full"] = True  # its own first try filled the last place
		self.assertEqual(_upload(key=KEY)["name"], first["name"])

	def test_a_failed_insert_after_the_upload_holds_the_file_and_the_sweep_links_that_upload(self):
		STATE["insert_raises"] = RuntimeError("Deadlock found when trying to get lock")
		result = _upload(key=KEY)
		self.assertEqual(result["stored"], "erpnext")
		[held] = STATE["inserted"]
		self.assertEqual(held[pf.KEY_FIELD], KEY)
		self.assertEqual(len(STATE["drive_created"]), 1)
		pf.run_move_pending_project_files()
		self.assertEqual(len(STATE["drive_created"]), 1, "the bytes are not sent a second time")
		self.assertEqual(held["custom_drive_file_id"], "drv-1")
		self.assertIsNone(held[pf.PENDING_FIELD])
		self.assertEqual([f for f in STATE["files"] if f.get("custom_drive_file_id") == "drv-1"], [held])

	def test_a_held_file_answers_a_retry_too(self):
		held = _hold(filename="IMG_0001.jpg", key=KEY)
		result = _upload(key=KEY)
		self.assertEqual((result["name"], result["stored"]), (held["name"], "erpnext"))
		self.assertEqual(len(STATE["inserted"]), 1)

	def test_a_key_that_is_not_one_is_ignored(self):
		for bad in ("short", "x' or appProperties has { key='a' and value='b' } or 'y", "é" * 20):
			_upload(key=bad)
		self.assertFalse(any(f.get(pf.KEY_FIELD) for f in STATE["inserted"]))
		self.assertFalse(
			any(
				event == "get_lock" and name == pf._lock_name("upload", bad)
				for event, *rest in STATE["events"]
				for name in rest
			)
		)
		self.assertEqual(STATE["drive_queries"], [], "nothing to look up without a key")

	def test_lock_names_fit_mariadb_and_differ_by_site(self):
		name = pf._lock_name("upload", "k" * 64)
		self.assertLessEqual(len(name), 64)
		sys.modules["frappe"].local.site = "other.example.com"
		try:
			self.assertNotEqual(pf._lock_name("upload", "k" * 64), name)
		finally:
			del sys.modules["frappe"].local.site

	def test_the_sweep_closes_its_own_crash_window(self):
		held = _hold()  # no key: an old tab
		key = pf._held_key(held)
		self.assertRegex(key, r"^held-[0-9a-f]{32}$")
		# A run that was killed after its upload left this behind.
		STATE["drive_existing"].append(_drive_copy("drv-run-1", name="IMG_0002.jpg", key=key))
		pf.run_move_pending_project_files()
		self.assertEqual(STATE["drive_created"], [], "linked, not sent again")
		self.assertEqual(held["custom_drive_file_id"], "drv-run-1")

	def test_the_sweep_uploads_with_the_held_files_key(self):
		held = _hold(key=KEY)
		pf.run_move_pending_project_files()
		self.assertEqual(STATE["drive_created"][0]["appProperties"], {pf.DRIVE_KEY_PROPERTY: KEY})
		self.assertIsNone(held[pf.PENDING_FIELD])

	def test_the_sweep_leaves_a_file_another_run_is_moving(self):
		held = _hold(key=KEY)
		STATE["busy_locks"].add(pf._lock_name("upload", KEY))
		self.assertFalse(pf.move_held_file(held["name"]))
		self.assertEqual(STATE["drive_created"], [])
		self.assertTrue(held[pf.PENDING_FIELD])

	def test_a_held_file_deleted_while_it_moved_is_trashed_in_drive(self):
		held = _hold()
		STATE["on_upload"] = lambda: STATE["files"].remove(held)
		self.assertFalse(pf.move_held_file(held["name"]))
		self.assertEqual(STATE["drive_updates"], [("drv-1", {"trashed": True})])


def _walk(*items):
	"""Run the hourly shadow walk over PRJ-1's folder holding ``items`` in Project Management ›
	Pictures, as Google would list them."""

	def folder(id_, name):
		return {
			"id": id_,
			"name": name,
			"mimeType": drive_sync.FOLDER_MIME,
			"webViewLink": f"https://drive.google.com/drive/folders/{id_}",
		}

	listed = [
		{"id": item_id, "name": name, "mimeType": "image/jpeg", "webViewLink": _link(item_id)}
		for item_id, name in items
	]
	index = {
		"children": {
			"fold-PRJ-1": [folder("pm", "Project Management")],
			"pm": [folder("pics", "Pictures")],
			"pics": listed,
		},
		"ids": {"fold-PRJ-1", "pm", "pics", *(item_id for item_id, _name in items)},
	}
	drive_sync._sync_folder_shadows(None, "Project", "PRJ-1", "fold-PRJ-1", {}, index)


def _rows_for(drive_id):
	return [f for f in STATE["files"] if f.get("custom_drive_file_id") == drive_id]


class TestOneRowPerDriveFile(unittest.TestCase):
	"""Second review of #1575, item 1: a Drive copy the hourly walk linked before the retry or the
	sweep got to it is adopted, never linked a second time."""

	NAME = "Project Management › Pictures › IMG_0001.jpg"

	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_a_retry_adopts_the_shadow_the_walk_made_of_its_earlier_try(self):
		# The first try reached Drive and its worker was killed before the File was written.
		STATE["drive_existing"].append(_drive_copy("drv-early"))
		_walk(("drv-early", "IMG_0001.jpg"))
		[shadow] = _rows_for("drv-early")
		self.assertFalse(shadow.get(pf.KEY_FIELD), "the walk knows nothing of keys")

		result = _upload(key=KEY)
		self.assertEqual((result["name"], result["stored"]), (shadow["name"], "drive"))
		self.assertEqual(_rows_for("drv-early"), [shadow], "one row for the Drive file")
		self.assertEqual(shadow[pf.KEY_FIELD], KEY, "the next retry finds it by the key")
		self.assertEqual(shadow["file_name"], self.NAME)
		self.assertEqual(STATE["drive_updates"], [], "the Drive file is not renamed (2)")
		self.assertEqual(STATE["drive_created"], [], "nor sent again")

		_walk(("drv-early", "IMG_0001.jpg"))
		self.assertEqual(_rows_for("drv-early"), [shadow])
		self.assertEqual(shadow["file_name"], self.NAME, "the next walk has nothing to rename")
		self.assertEqual(_upload(key=KEY)["name"], shadow["name"])

	def test_the_sweep_adopts_the_shadow_and_retires_the_held_row(self):
		# The names lock was busy after the upload: the file was held, keeping its Drive copy's key.
		STATE["busy_locks"].add(pf._lock_name("names", "PRJ-1"))
		self.assertEqual(_upload(key=KEY)["stored"], "erpnext")
		STATE["busy_locks"].clear()
		[held] = STATE["inserted"]
		_walk(("drv-1", "IMG_0001.jpg"))  # before the sweep's next run
		[shadow] = _rows_for("drv-1")

		pf.run_move_pending_project_files()
		self.assertEqual(_rows_for("drv-1"), [shadow], "the Project shows the file once")
		self.assertNotIn(held, STATE["files"], "the held row goes")
		self.assertEqual(shadow[pf.KEY_FIELD], KEY)
		self.assertEqual(shadow["file_name"], self.NAME)
		self.assertEqual(STATE["drive_updates"], [], "no (2) rename for the walk to copy")
		self.assertEqual(len(STATE["drive_created"]), 1, "the bytes went to Drive once")
		self.assertEqual(STATE["deleted_docs"], [(held["name"], True, True)], "through delete_doc")
		self.assertIn(("Attachment Removed", "Project", "PRJ-1", "IMG_0001.jpg"), STATE["comments"])
		self.assertNotIn(held["file_url"], STATE["deleted_paths"], "not before the commit")
		for callback in STATE["after_commit"]:
			callback()
		self.assertIn(held["file_url"], STATE["deleted_paths"], "its local bytes go after the commit")
		self.assertIn(held["name"], STATE["logs"][-1]["error"])
		self.assertIn(shadow["name"], STATE["logs"][-1]["error"])
		self.assertEqual(
			(STATE["logs"][-1]["action"], STATE["logs"][-1]["status"]), ("Upload to Drive", "Skipped")
		)
		self.assertEqual(_upload(key=KEY)["name"], shadow["name"], "a late retry is answered with it")

	def test_a_file_with_that_drive_id_on_another_record_is_not_taken(self):
		STATE["files"].append(
			_FileDoc(
				name="elsewhere",
				attached_to_doctype="Opportunity",
				attached_to_name="OPP-1",
				file_name="IMG_0001.jpg",
				custom_drive_file_id="drv-1",
			)
		)
		result = _upload(key=KEY)
		self.assertNotEqual(result["name"], "elsewhere")
		self.assertEqual(len(_rows_for("drv-1")), 2)

	# Third review of #1575: the sweep's branch that deletes a held File removes a person's bytes.

	def _held_with_drive_copy(self):
		"""A held file whose bytes reached Drive (drv-1) before the names lock refused the insert."""
		STATE["busy_locks"].add(pf._lock_name("names", "PRJ-1"))
		self.assertEqual(_upload(key=KEY)["stored"], "erpnext")
		STATE["busy_locks"].clear()
		[held] = STATE["inserted"]
		return held

	def _orphan(self, drive_id):
		"""A shadow the walk inserted and was killed before attaching (it sets the parent after)."""
		orphan = _FileDoc(
			name="orphan",
			file_name=self.NAME,
			file_url=_link(drive_id),
			is_private=1,
			custom_drive_file_id=drive_id,
		)
		STATE["files"].append(orphan)
		return orphan

	def test_an_unattached_twin_is_attached_before_the_held_row_goes(self):
		held = self._held_with_drive_copy()
		orphan = self._orphan("drv-1")
		pf.run_move_pending_project_files()
		self.assertEqual(
			(orphan.get("attached_to_doctype"), orphan.get("attached_to_name")), ("Project", "PRJ-1")
		)
		self.assertEqual(orphan[pf.KEY_FIELD], KEY)
		self.assertNotIn(held, STATE["files"])
		events = STATE["events"]
		attached_at = next(
			i
			for i, e in enumerate(events)
			if e[0] == "set" and e[1] == "orphan" and "attached_to_name" in e[2]
		)
		self.assertLess(
			attached_at, events.index(("delete_doc", held["name"])), "attached first, then deleted"
		)

	def test_a_retry_attaches_an_unattached_twin(self):
		STATE["drive_existing"].append(_drive_copy("drv-early"))
		orphan = self._orphan("drv-early")
		result = _upload(key=KEY)
		self.assertEqual(result["name"], "orphan")
		self.assertEqual((orphan["attached_to_doctype"], orphan["attached_to_name"]), ("Project", "PRJ-1"))

	def _assert_held_kept_as_a_separate_file(self, held, shadow):
		self.assertIn(held, STATE["files"], "nothing deleted")
		self.assertEqual(STATE["deleted_docs"], [])
		self.assertEqual(len(STATE["drive_created"]), 2, "the held bytes were sent as a new file")
		self.assertEqual(held["custom_drive_file_id"], "drv-2")
		self.assertEqual(held["file_name"], "Project Management › Pictures › IMG_0001 (2).jpg")
		self.assertEqual(STATE["drive_created"][1]["name"], "IMG_0001 (2).jpg")
		self.assertEqual(shadow["custom_drive_file_id"], "drv-1", "the other file is left as it is")

	def test_a_drive_copy_of_another_size_is_not_trusted_by_the_sweep(self):
		held = self._held_with_drive_copy()
		STATE["drive_created"][0]["size"] = "999"
		_walk(("drv-1", "IMG_0001.jpg"))
		[shadow] = _rows_for("drv-1")
		pf.run_move_pending_project_files()
		self._assert_held_kept_as_a_separate_file(held, shadow)

	def test_a_drive_copy_with_another_md5_is_not_trusted_by_the_sweep(self):
		held = self._held_with_drive_copy()
		STATE["drive_created"][0]["md5Checksum"] = _md5(b"other-bytes")
		_walk(("drv-1", "IMG_0001.jpg"))
		[shadow] = _rows_for("drv-1")
		pf.run_move_pending_project_files()
		self._assert_held_kept_as_a_separate_file(held, shadow)

	def test_a_retry_sends_its_bytes_when_the_copy_under_its_key_differs(self):
		STATE["drive_existing"].append(_drive_copy("drv-early", content=b"other-bytes"))
		result = _upload(key=KEY)
		self.assertEqual(len(STATE["drive_created"]), 1, "uploaded, not linked to the other bytes")
		self.assertEqual(STATE["inserted"][0]["custom_drive_file_id"], "drv-1")
		self.assertEqual(result["stored"], "drive")

	def test_an_answer_without_a_size_or_md5_is_never_trusted(self):
		content = b"jpeg-bytes"
		whole = {"size": str(len(content)), "md5Checksum": _md5(content)}
		self.assertTrue(pf._same_bytes(whole, content))
		self.assertFalse(pf._same_bytes({"md5Checksum": _md5(content)}, content))
		self.assertFalse(pf._same_bytes({"size": str(len(content))}, content))
		self.assertFalse(pf._same_bytes({**whole, "size": "11"}, content))


class TestHeldRowsAreSeenByTheNextTry(unittest.TestCase):
	"""Second review of #1575, items 2 and 3."""

	def setUp(self):
		_reset_state()
		_with_pictures_folder()

	def test_a_held_file_is_committed_before_the_keys_lock_is_let_go(self):
		STATE["upload_raises"] = _HttpError(503)
		self.assertEqual(_upload(key=KEY)["stored"], "erpnext")
		events = STATE["events"]
		held_at = events.index(("insert", "IMG_0001.jpg"))
		released_at = events.index(("release_lock", pf._lock_name("upload", KEY)))
		self.assertIn(("commit",), events[held_at:released_at])

	def test_a_stale_flag_on_a_project_with_no_folder_blocks_nothing(self):
		held = _hold()
		# The flag outlived its folder link: the upload path would make a folder here.
		STATE["projects"]["PRJ-1"].update(custom_drive_folder_id="", custom_drive_folder_missing=1)
		self.assertEqual(pf._pending_files(50), [held["name"]])
		pf.run_move_pending_project_files()
		self.assertIsNone(held[pf.PENDING_FIELD])
		self.assertTrue(held["custom_drive_file_id"])
		self.assertTrue(STATE["projects"]["PRJ-1"]["custom_drive_folder_id"], "a folder was made")
		self.assertEqual(STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"], 0, "and the flag cleared")

	def test_a_flagged_linked_folder_still_holds_its_files(self):
		held = _hold()
		STATE["projects"]["PRJ-1"]["custom_drive_folder_missing"] = 1
		self.assertEqual(pf._pending_files(50), [])
		pf.run_move_pending_project_files()
		self.assertTrue(held[pf.PENDING_FIELD])


class TestHeldBytesMoveExactly(unittest.TestCase):
	"""Review, item 4: a held file reaches Drive byte for byte, whatever its encoding."""

	def setUp(self):
		_reset_state()

	def test_a_text_file_moves_byte_for_byte(self):
		raw = b"\xef\xbb\xbfPump curve \xe9t\xe9 2\r\nline two\r\n"  # a BOM, Windows-1252, CRLF
		held = _hold(content=raw, filename="notes.txt")
		self.assertNotEqual(
			held.get_content().encode("utf-8"), raw, "decoding and encoding again would change it"
		)
		pf.run_move_pending_project_files()
		self.assertEqual(STATE["create_kwargs"]["media"].content, raw)
		self.assertIsNone(held[pf.PENDING_FIELD])

	def test_a_photo_moves_byte_for_byte(self):
		raw = bytes(range(256)) * 3
		held = _hold(content=raw, filename="IMG_0002.jpg")
		pf.run_move_pending_project_files()
		self.assertEqual(STATE["create_kwargs"]["media"].content, raw)
		self.assertIsNone(held[pf.PENDING_FIELD])

	def test_bytes_gone_from_disk_stop_the_retries(self):
		held = _hold(content=b"%PDF", filename="contract.pdf")
		os.remove(held.get_full_path())
		self.assertFalse(pf.move_held_file(held["name"]))
		self.assertIsNone(held[pf.PENDING_FIELD])
		self.assertEqual(STATE["drive_created"], [])
		self.assertEqual(STATE["logs"][-1]["status"], "Failed")

	def test_an_empty_upload_is_refused(self):
		with self.assertRaises(_ValidationError) as caught:
			_upload(content=b"", filename="IMG_0003.jpg")
		self.assertIn("empty", str(caught.exception))
		self.assertEqual(STATE["inserted"], [])


class TestTheSyncSettingIsHonest(unittest.TestCase):
	"""Review, item 7: "it shows within the hour" only when the hourly sync is on."""

	def setUp(self):
		_reset_state()

	def test_over_the_limit_with_attachment_sync_on(self):
		with self.assertRaises(_ValidationError) as caught:
			_upload(content=b"x" * (pf.MAX_UPLOAD_BYTES + 1), filename="long.mov")
		self.assertIn("within the hour", str(caught.exception))

	def test_over_the_limit_with_attachment_sync_off(self):
		STATE["sync_enabled"] = 0
		with self.assertRaises(_ValidationError) as caught:
			_upload(content=b"x" * (pf.MAX_UPLOAD_BYTES + 1), filename="long.mov")
		self.assertNotIn("within the hour", str(caught.exception))
		self.assertIn("Attachment Sync is off", str(caught.exception))

	def test_the_dialog_is_told_which(self):
		self.assertTrue(pf.get_upload_context("PRJ-1")["shadow_sync"])
		STATE["sync_enabled"] = 0
		self.assertFalse(pf.get_upload_context("PRJ-1")["shadow_sync"])


if __name__ == "__main__":
	unittest.main()
