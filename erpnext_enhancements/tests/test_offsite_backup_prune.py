"""Bench-free tests for offsite backup retention: prune by trashing, never by deleting.

Stubs a minimal ``frappe`` and the Google client libraries (no site, no bench, no
network) so ``offsite_backup/drive.py``, ``offsite_backup/backup.py`` and the settings
controller import under plain unittest. The stubs go in at ``setUpModule``, execution
time rather than import time, so they never fool the bench-only suites' ``import
frappe`` skip-guards, and ``tearDownModule`` puts back whatever was there before.

What is being guarded (v1.847.1). Until then pruning called ``files().delete()``,
which is permanent deletion. On a Shared Drive that needs the Manager role, and the
backup folder is shared with the service account as Content manager, which may move
objects to the trash and may not delete them outright. The first real prune on
production, 2026-11-30, picked the four objects past the 90-day retention and got
HTTP 404 "File not found" for each of them, objects the listing had returned a moment
earlier, and wrote four Error Log rows, about three more every night after. So:

* pruning trashes (``files().update(body={"trashed": True})``) on all drives, and
  nothing in the module can call ``files().delete()`` any more;
* both safety floors still hold: the newest ``min_keep`` objects are never pruned,
  and nothing is pruned when the listing is shorter than ``min_keep``;
* several failures make **one** Error Log row that names every object, and the row's
  title survives v16's newline heuristic;
* a 404 is still reported, in the Error Log and in the log row's details, and one
  failure does not stop the rest from being trashed;
* Test Connection checks ``canTrashChildren``, which a Content manager share has,
  not ``canDeleteChildren``, which it never has.

The Drive service is a fake that records each call, so the tests go through the real
``drive.trash_file`` and ``drive._execute`` rather than a patched-out transport.

Run: python -m unittest erpnext_enhancements.tests.test_offsite_backup_prune
"""

import ast
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP_DIR = REPO_ROOT / "erpnext_enhancements"
DRIVE_PY = APP_DIR / "offsite_backup" / "drive.py"
BACKUP_PY = APP_DIR / "offsite_backup" / "backup.py"

PRUNE_TITLE = "Offsite Backup: prune failed"

drive = None
backup = None
settings_module = None

STATE = {}

_STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.model",
	"frappe.model.document",
	"googleapiclient",
	"googleapiclient.errors",
	"googleapiclient.discovery",
	"googleapiclient.http",
	"google",
	"google.oauth2",
	"google.oauth2.service_account",
	"erpnext_enhancements.email_style",
	"erpnext_enhancements.offsite_backup.drive",
	"erpnext_enhancements.offsite_backup.backup",
	"erpnext_enhancements.offsite_backup.doctype.offsite_backup_settings.offsite_backup_settings",
)
_SAVED_MODULES = {}


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def __setattr__(self, key, value):
		self[key] = value


class _Throw(Exception):
	"""What the stub's ``frappe.throw`` raises."""


class HttpError(Exception):
	"""Shaped like ``googleapiclient.errors.HttpError``: ``resp.status`` is what
	``drive._is_retryable`` reads, and ``str()`` reads like the real one's, which
	is the text ``_prune`` records."""

	def __init__(self, status, reason, file_id="obj"):
		self.resp = types.SimpleNamespace(status=status)
		self.status_code = status
		self.reason = reason
		self.uri = f"https://www.googleapis.com/drive/v3/files/{file_id}?supportsAllDrives=true&alt=json"
		super().__init__(f'<HttpError {status} when requesting {self.uri} returned "{reason}">')

	def __str__(self):
		return self.args[0]


def _not_found(file_id):
	return HttpError(404, f"File not found: {file_id}.", file_id)


def _reset_state():
	STATE.clear()
	STATE.update(
		{
			"errors": [],  # (title, message) of each Error Log row, as v16 stores them
			"sleeps": [],
		}
	)


def _v16_log_error(
	title=None, message=None, reference_doctype=None, reference_name=None, *, defer_insert=False
):
	"""``frappe.log_error`` as v16 stores it (``frappe/utils/error.py``): given a message,
	the two are swapped when, and only when, ``title`` holds a newline. ``"\\n" in None``
	raises, as it does on v16, for a message with no title."""
	if message:
		if "\n" in title:
			title, message = message, title
	STATE["errors"].append((title, message or ""))


def _install_stubs():
	for name in _STUBBED:
		if name in sys.modules:
			_SAVED_MODULES[name] = sys.modules[name]

	frappe = types.ModuleType("frappe")
	frappe._dict = _Dict
	frappe.flags = _Dict()
	frappe.conf = _Dict()
	frappe.local = _Dict(site="test.local")
	frappe.session = _Dict(user="tester@example.com")
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe.only_for = lambda *a, **k: None
	frappe.bold = lambda s: s
	frappe.get_traceback = lambda *a, **k: (
		'Traceback (most recent call last):\n  File "drive.py", line 1\nHttpError: boom'
	)
	frappe.log_error = _v16_log_error

	def _throw(message, *a, **k):
		raise _Throw(message)

	frappe.throw = _throw
	frappe.get_cached_doc = lambda *a, **k: STATE["settings_doc"]
	frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda *a, **k: None)
	frappe.__dict__["_"] = lambda s: s

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(v or 0)
	utils.escape_html = lambda s: s
	utils.now_datetime = datetime.now
	utils.add_to_date = lambda d, **k: d + timedelta(**k)
	utils.time_diff_in_hours = lambda a, b: (a - b).total_seconds() / 3600
	utils.time_diff_in_seconds = lambda a, b: (a - b).total_seconds()
	frappe.utils = utils

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = type("Document", (), {})
	model.document = document
	frappe.model = model

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document

	# backup.py imports email_style only to wrap alert emails, which these tests
	# never send; the real module pulls in half the app.
	email_style = types.ModuleType("erpnext_enhancements.email_style")
	email_style.wrap = lambda body, **k: body
	email_style.callout = lambda text, tone=None: text
	email_style.code = lambda text: text
	sys.modules["erpnext_enhancements.email_style"] = email_style

	googleapiclient = types.ModuleType("googleapiclient")
	errors = types.ModuleType("googleapiclient.errors")
	errors.HttpError = HttpError
	discovery = types.ModuleType("googleapiclient.discovery")
	discovery.build = lambda *a, **k: None
	http_mod = types.ModuleType("googleapiclient.http")
	http_mod.MediaFileUpload = object
	googleapiclient.errors = errors
	googleapiclient.discovery = discovery
	googleapiclient.http = http_mod
	sys.modules["googleapiclient"] = googleapiclient
	sys.modules["googleapiclient.errors"] = errors
	sys.modules["googleapiclient.discovery"] = discovery
	sys.modules["googleapiclient.http"] = http_mod

	google = types.ModuleType("google")
	oauth2 = types.ModuleType("google.oauth2")
	service_account = types.ModuleType("google.oauth2.service_account")
	service_account.Credentials = types.SimpleNamespace(
		from_service_account_info=lambda info, scopes=None: None
	)
	oauth2.service_account = service_account
	google.oauth2 = oauth2
	sys.modules["google"] = google
	sys.modules["google.oauth2"] = oauth2
	sys.modules["google.oauth2.service_account"] = service_account

	# Imported fresh against these stubs, whatever another suite left behind.
	for name in _STUBBED[-3:]:
		sys.modules.pop(name, None)


def setUpModule():
	global drive, backup, settings_module
	_install_stubs()
	_reset_state()
	from erpnext_enhancements.offsite_backup import backup as backup_module
	from erpnext_enhancements.offsite_backup import drive as drive_module
	from erpnext_enhancements.offsite_backup.doctype.offsite_backup_settings import (
		offsite_backup_settings as settings_mod,
	)

	drive = drive_module
	backup = backup_module
	settings_module = settings_mod
	# A retryable failure must never cost a test real seconds.
	drive.time = types.SimpleNamespace(sleep=lambda s: STATE["sleeps"].append(s))


def tearDownModule():
	for name in _STUBBED:
		sys.modules.pop(name, None)
	sys.modules.update(_SAVED_MODULES)
	_SAVED_MODULES.clear()


# ------------------------------------------------------------- fake Drive


class _Request:
	def __init__(self, run):
		self._run = run

	def execute(self):
		return self._run()


class FakeDrive:
	"""Records every call. ``fail`` maps an object id to the exception its trash
	raises; ``report_untrashed`` makes Drive answer without marking it trashed."""

	def __init__(self, listing=None):
		self.listing = list(listing or [])
		self.calls = []
		self.fail = {}
		self.report_untrashed = False
		self.list_raises = None

	def files(self):
		return _Files(self)

	def calls_named(self, name):
		return [kwargs for call, kwargs in self.calls if call == name]

	def trashed_ids(self):
		return [kwargs["fileId"] for kwargs in self.calls_named("update")]


class _Files:
	def __init__(self, fake):
		self.fake = fake

	def update(self, **kwargs):
		self.fake.calls.append(("update", kwargs))

		def run():
			exc = self.fake.fail.get(kwargs["fileId"])
			if exc:
				raise exc
			trashed = bool((kwargs.get("body") or {}).get("trashed")) and not self.fake.report_untrashed
			return {"id": kwargs["fileId"], "name": "x", "trashed": trashed}

		return _Request(run)

	def delete(self, **kwargs):
		self.fake.calls.append(("delete", kwargs))
		return _Request(lambda: {})

	def list(self, **kwargs):
		self.fake.calls.append(("list", kwargs))

		def run():
			if self.fake.list_raises:
				raise self.fake.list_raises
			return {"files": list(self.fake.listing)}

		return _Request(run)


def _obj(n, age_days, created=None):
	"""One listed object, ``age_days`` old. Ids and names are made up."""
	if created is None:
		stamp = datetime.now(timezone.utc) - timedelta(days=age_days)
		created = stamp.strftime("%Y-%m-%dT%H:%M:%S.000Z")
	return {"id": f"obj-{n}", "name": f"backup-{n}-database.sql.gz-enc", "createdTime": created}


def _settings(retention_days=90, min_keep=3):
	return _Dict(retention_days=retention_days, min_keep=min_keep)


def _prune(fake, **settings):
	return backup._prune(fake, "folder-x", "drive-x", _settings(**settings))


# ----------------------------------------------------------------- drive.py


class TestTrashFile(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_trash_is_an_update_marking_trashed_on_all_drives(self):
		fake = FakeDrive()
		drive.trash_file(fake, "obj-1")
		self.assertEqual(fake.calls_named("delete"), [])
		(call,) = fake.calls_named("update")
		self.assertEqual(call["fileId"], "obj-1")
		self.assertEqual(call["body"], {"trashed": True})
		# Omitted against a Shared Drive, the API answers as if the object did not exist.
		self.assertIs(call["supportsAllDrives"], True)

	def test_an_answer_without_trashed_is_a_failure(self):
		fake = FakeDrive()
		fake.report_untrashed = True
		with self.assertRaises(RuntimeError):
			drive.trash_file(fake, "obj-1")

	def test_a_404_is_raised_at_once_not_retried(self):
		fake = FakeDrive()
		fake.fail["obj-1"] = _not_found("obj-1")
		with self.assertRaises(HttpError):
			drive.trash_file(fake, "obj-1")
		self.assertEqual(len(fake.calls_named("update")), 1)
		self.assertEqual(STATE["sleeps"], [])

	def test_a_transient_503_is_retried(self):
		fake = FakeDrive()
		fake.fail["obj-1"] = HttpError(503, "Backend Error", "obj-1")
		with self.assertRaises(HttpError):
			drive.trash_file(fake, "obj-1")
		# _execute re-runs the same request, backing off between attempts.
		self.assertEqual(len(STATE["sleeps"]), drive.MAX_ATTEMPTS - 1)

	def test_nothing_in_the_module_can_permanently_delete(self):
		"""``files().delete()`` needs the Manager role this key does not have, and
		must not come back by way of a convenience helper either."""
		self.assertFalse(hasattr(drive, "delete_file"))
		for path in (DRIVE_PY, BACKUP_PY):
			tree = ast.parse(path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if isinstance(node, ast.Attribute) and node.attr == "delete_file":
					self.fail(f"{path.name}:{node.lineno} refers to delete_file")
				if (
					isinstance(node, ast.Call)
					and isinstance(node.func, ast.Attribute)
					and node.func.attr == "delete"
					and isinstance(node.func.value, ast.Call)
					and isinstance(node.func.value.func, ast.Attribute)
					and node.func.value.func.attr == "files"
				):
					self.fail(f"{path.name}:{node.lineno} calls files().delete()")


# ----------------------------------------------------------------- _prune


class TestPruneTrashes(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_objects_past_retention_are_trashed_and_counted(self):
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), _obj(4, 100), _obj(5, 120)])
		pruned, info = _prune(fake)
		self.assertEqual(pruned, 2)
		self.assertEqual(sorted(fake.trashed_ids()), ["obj-4", "obj-5"])
		self.assertEqual(fake.calls_named("delete"), [])
		self.assertEqual([item["id"] for item in info["trashed"]], ["obj-4", "obj-5"])
		self.assertEqual(info["trash_errors"], [])
		self.assertIn("trash", info["action"])
		self.assertEqual(STATE["errors"], [])

	def test_nothing_inside_retention_is_touched(self):
		fake = FakeDrive([_obj(n, n) for n in range(1, 10)])
		pruned, _info = _prune(fake)
		self.assertEqual(pruned, 0)
		self.assertEqual(fake.trashed_ids(), [])

	def test_min_keep_newest_are_kept_even_when_old(self):
		# Every object is past retention: only the floor stands between them and the trash.
		fake = FakeDrive([_obj(n, 100 + n) for n in range(1, 6)])
		pruned, _info = _prune(fake, min_keep=3)
		self.assertEqual(pruned, 2)
		# The three newest (101, 102, 103 days) stay; the two oldest go.
		self.assertEqual(sorted(fake.trashed_ids()), ["obj-4", "obj-5"])

	def test_a_listing_shorter_than_min_keep_prunes_nothing(self):
		fake = FakeDrive([_obj(1, 200), _obj(2, 300)])
		pruned, info = _prune(fake, min_keep=3)
		self.assertEqual(pruned, 0)
		self.assertEqual(fake.trashed_ids(), [])
		self.assertIn("min_keep", info["action"])

	def test_retention_off_prunes_nothing_and_lists_nothing(self):
		fake = FakeDrive([_obj(n, 400) for n in range(1, 10)])
		pruned, _info = _prune(fake, retention_days=0)
		self.assertEqual(pruned, 0)
		self.assertEqual(fake.calls, [])

	def test_an_unreadable_timestamp_is_left_alone(self):
		fake = FakeDrive(
			[
				_obj(1, 1),
				_obj(2, 2),
				_obj(3, 3),
				_obj(4, 0, created="not a time"),
				_obj(5, 0, created="2020-01-01T00:00:00"),  # naive: no zone, no guess
				_obj(6, 150),
			]
		)
		pruned, info = _prune(fake)
		self.assertEqual(pruned, 1)
		self.assertEqual(fake.trashed_ids(), ["obj-6"])
		self.assertEqual(info["unparseable_created_time"], 2)

	def test_trashed_objects_are_excluded_from_the_listing(self):
		# Otherwise last night's trash would count toward tonight's min_keep floor.
		fake = FakeDrive([_obj(1, 1)] * 3)
		_prune(fake)
		(listed,) = fake.calls_named("list")
		self.assertIn("trashed = false", listed["q"])


class TestPruneFailures(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_several_failures_make_one_error_log_row_naming_each(self):
		"""The 2026-11-30 run: four objects, four 404s, four rows. Now one."""
		old = [_obj(n, 90 + n) for n in range(4, 8)]
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), *old])
		for item in old:
			fake.fail[item["id"]] = _not_found(item["id"])

		pruned, info = _prune(fake)

		self.assertEqual(pruned, 0)
		self.assertEqual(len(STATE["errors"]), 1)
		title, message = STATE["errors"][0]
		self.assertEqual(title, PRUNE_TITLE)
		for item in old:
			self.assertIn(item["name"], message)
			self.assertIn(item["id"], message)
		self.assertIn("4 of 4", message)
		self.assertEqual(sorted(e["id"] for e in info["trash_errors"]), sorted(i["id"] for i in old))
		self.assertIn("4 could not be trashed", info["action"])

	def test_a_404_is_reported_and_the_rest_are_still_trashed(self):
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), _obj(4, 100), _obj(5, 110), _obj(6, 120)])
		fake.fail["obj-5"] = _not_found("obj-5")

		pruned, info = _prune(fake)

		self.assertEqual(pruned, 2)
		self.assertEqual(sorted(e["id"] for e in info["trashed"]), ["obj-4", "obj-6"])
		(error,) = info["trash_errors"]
		self.assertEqual(error["id"], "obj-5")
		self.assertIn("404", error["error"])
		self.assertIn("File not found", error["error"])
		(row,) = STATE["errors"]
		self.assertEqual(row[0], PRUNE_TITLE)
		self.assertIn("404", row[1])
		self.assertIn("backup-5-database.sql.gz-enc", row[1])
		self.assertIn("1 of 3", row[1])

	def test_a_single_one_line_failure_keeps_its_title(self):
		"""v16 swaps title and message when the title holds a newline; a fixed one-line
		title passed by keyword must come through as the title even when the failure's
		own text is a single line."""
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), _obj(4, 100)])
		fake.fail["obj-4"] = RuntimeError("one line, no newline")
		_prune(fake)
		(row,) = STATE["errors"]
		self.assertEqual(row[0], PRUNE_TITLE)
		self.assertIn("one line, no newline", row[1])

	def test_no_error_log_row_when_everything_is_trashed(self):
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), _obj(4, 100)])
		_prune(fake)
		self.assertEqual(STATE["errors"], [])

	def test_a_broken_error_log_does_not_fail_the_backup(self):
		fake = FakeDrive([_obj(1, 1), _obj(2, 2), _obj(3, 3), _obj(4, 100)])
		fake.fail["obj-4"] = _not_found("obj-4")
		real = backup.frappe.log_error

		def broken(*a, **k):
			raise RuntimeError("Error Log is down")

		backup.frappe.log_error = broken
		try:
			pruned, info = _prune(fake)
		finally:
			backup.frappe.log_error = real
		self.assertEqual(pruned, 0)
		self.assertEqual(len(info["trash_errors"]), 1)

	def test_a_failed_listing_prunes_nothing_and_says_so_once(self):
		fake = FakeDrive([_obj(n, 200) for n in range(1, 10)])
		fake.list_raises = HttpError(403, "Forbidden", "folder-x")
		pruned, info = _prune(fake)
		self.assertEqual(pruned, 0)
		self.assertEqual(fake.trashed_ids(), [])
		self.assertEqual([row[0] for row in STATE["errors"]], ["Offsite Backup: prune listing failed"])
		self.assertIn("Nothing pruned", info["action"])


class TestUnverifiedUploadIsTrashed(unittest.TestCase):
	def setUp(self):
		_reset_state()
		handle, self.path = tempfile.mkstemp(suffix="-database.sql.gz-enc")
		os.write(handle, b"x" * 10)
		os.close(handle)
		self._real_upload = drive.upload_file

	def tearDown(self):
		drive.upload_file = self._real_upload
		os.unlink(self.path)

	def test_a_size_mismatch_trashes_the_remote_object(self):
		drive.upload_file = lambda *a, **k: {"id": "obj-up", "size": "9"}
		fake = FakeDrive()
		with self.assertRaises(RuntimeError):
			backup._upload_and_verify(fake, self.path, "folder-x")
		self.assertEqual(fake.trashed_ids(), ["obj-up"])
		self.assertEqual(fake.calls_named("delete"), [])


# ------------------------------------------------------------ Test Connection


class TestTestConnection(unittest.TestCase):
	"""What a Content manager share looks like on a Shared Drive folder: may add,
	may trash, may not permanently delete."""

	CONTENT_MANAGER = {"canAddChildren": True, "canTrashChildren": True, "canDeleteChildren": False}

	def setUp(self):
		_reset_state()
		self._real = (drive.get_drive_service, drive.check_folder, drive.list_backup_files)
		drive.get_drive_service = lambda key: object()
		drive.list_backup_files = lambda *a, **k: []
		self.capabilities = dict(self.CONTENT_MANAGER)
		drive.check_folder = lambda service, folder_id: {
			"id": folder_id,
			"name": "Backups",
			"mimeType": "application/vnd.google-apps.folder",
			"driveId": "drive-x",
			"capabilities": self.capabilities,
		}

	def tearDown(self):
		drive.get_drive_service, drive.check_folder, drive.list_backup_files = self._real

	def _run(self, retention_days=90):
		doc = _Dict(drive_folder_id="folder-x", retention_days=retention_days)
		doc.get_password = lambda *a, **k: '{"type": "service_account"}'
		STATE["settings_doc"] = doc
		return settings_module.test_connection()

	def test_a_content_manager_share_passes(self):
		result = self._run()
		self.assertEqual(result["problems"], [])
		self.assertTrue(result["ok"])

	def test_a_share_that_cannot_trash_is_a_problem(self):
		self.capabilities["canTrashChildren"] = False
		result = self._run()
		self.assertFalse(result["ok"])
		self.assertTrue(any("trash" in problem for problem in result["problems"]))

	def test_permanent_delete_rights_are_not_enough_on_their_own(self):
		# The capability the old check read. It is not what pruning uses.
		self.capabilities = {"canAddChildren": True, "canDeleteChildren": True, "canTrashChildren": False}
		result = self._run()
		self.assertFalse(result["ok"])

	def test_retention_off_does_not_need_trash_rights(self):
		self.capabilities["canTrashChildren"] = False
		result = self._run(retention_days=0)
		self.assertEqual(result["problems"], [])


if __name__ == "__main__":
	unittest.main()
