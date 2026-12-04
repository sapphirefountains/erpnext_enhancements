"""Platform Updates: the ERPNext half of the automatic Frappe/ERPNext update (v1.864.0).

``test_upstream_auto.py`` holds the run in Cloud Build. This suite holds what the site does with it:

* **the schema**: the statuses are the rules' (and ``infra/upstream_auto.py``'s), every field a
  run writes exists, every setting the automation reads exists, the settings ship switched off
  with the operations manager's picks (2-day soak, flagged releases held, test-site hold), and only System Manager
  can read either DocType;
* **the rules**: a pair is four v16 tags and never a downgrade, a dry run never moves a record a
  person or a live run moved, when an email goes out, the log's cap, what an install overtakes;
* **the agent** on a frappe stub: ``state`` reads the settings without writing them, ``record``
  writes one record per pair and emails once per move (never twice for a held release), an
  install closes the older open records, nothing ever raises (``bench execute`` would run the
  method a second time), and ``health`` tells a new kind of error from a recurring one;
* **the buttons**: POST only, System Manager only, and each from the statuses it makes sense in.

Own CI step: installs a frappe stub in setUpModule.

Run: python -m unittest erpnext_enhancements.tests.test_platform_updates -v
"""

import ast
import contextlib
import datetime as dt
import io
import json
import sys
import types
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
PU = APP / "platform_updates"
UPDATE_JSON = PU / "doctype/platform_update/platform_update.json"
SETTINGS_JSON = PU / "doctype/platform_update_settings/platform_update_settings.json"
_STUBBED = ("frappe", "frappe.utils", "erpnext_enhancements.email_style")
_saved = {}


def _load(path):
	return json.loads(Path(path).read_text(encoding="utf-8"))


def _fields(path):
	return {f["fieldname"]: f for f in _load(path)["fields"]}


class _Dict(dict):
	"""frappe._dict: a row read by key or by attribute."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as error:
			raise AttributeError(key) from error


class FakeDoc:
	"""Enough of a Document for the agent and the buttons: attribute and get() reads, update(),
	insert() and save() into the stub database."""

	def __init__(self, store, doctype, **values):
		self.__dict__["_store"] = store
		self.__dict__["doctype"] = doctype
		self.__dict__["flags"] = types.SimpleNamespace()
		self.__dict__["_new"] = "name" not in values
		self.__dict__["values"] = dict(values)

	def __getattr__(self, key):
		return self.values.get(key)

	def __setattr__(self, key, value):
		self.values[key] = value

	def get(self, key, default=None):
		return self.values.get(key, default)

	def update(self, values):
		self.values.update(values)

	def is_new(self):
		return self._new

	def insert(self):
		from erpnext_enhancements.platform_updates import rules

		self.values["name"] = rules.record_name(self.values)  # the controller's autoname
		self.__dict__["_new"] = False
		self._store.saved(self)

	def save(self):
		self._store.saved(self)


class Store:
	def __init__(self, frappe):
		self.frappe = frappe
		self.rows = {}
		self.saves = []

	def saved(self, doc):
		self.rows[doc.values["name"]] = dict(doc.values)
		self.saves.append((doc.values["name"], doc.values.get("status")))


def setUpModule():
	for name in _STUBBED:
		_saved[name] = sys.modules.get(name)
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe.calls = []
	frappe.session = types.SimpleNamespace(user="noah@example.invalid")
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe.throw = lambda message, *a, **k: (_ for _ in ()).throw(frappe.ValidationError(message))
	frappe.ValidationError = type("ValidationError", (Exception,), {})
	frappe.only_for = lambda role: frappe.calls.append(("only_for", role))
	frappe.log_error = lambda *a, **k: frappe.calls.append(("log_error",))
	frappe.get_traceback = lambda *a, **k: "Traceback"
	frappe.sendmail = lambda **kw: frappe.calls.append(("sendmail", kw))
	frappe.store = Store(frappe)
	frappe.settings = {}
	frappe.sql_answers = []

	def get_doc(doctype, name):
		return FakeDoc(frappe.store, doctype, **frappe.store.rows[name])

	def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None):
		frappe.calls.append(("get_all", doctype))
		if doctype == "Platform Update":
			rows = list(frappe.store.rows.values())
			filters = filters or {}
			if "status" in filters:
				rows = [r for r in rows if r.get("status") in filters["status"][1]]
			if "name" in filters:
				rows = [r for r in rows if r["name"] != filters["name"][1]]
			return [_Dict(r) for r in rows]
		if doctype == "Installed Application":
			return [types.SimpleNamespace(app_name=a, app_version=v) for a, v in frappe.installed.items()]
		if doctype == "Deleted Document":
			return list(frappe.deleted)
		return []

	frappe.get_doc = get_doc
	frappe.get_all = get_all
	frappe.new_doc = lambda doctype: FakeDoc(frappe.store, doctype)
	frappe.get_single = lambda doctype: FakeDoc(frappe.store, doctype, name=doctype, **frappe.settings)
	frappe.installed = {}
	frappe.deleted = []
	frappe.offsite_running = False

	def sql(query, values=None, as_dict=False):
		frappe.calls.append(("sql", query, values))
		return frappe.sql_answers.pop(0) if frappe.sql_answers else []

	frappe.db = types.SimpleNamespace(
		exists=lambda doctype, name=None: (doctype == "Platform Update" and name in frappe.store.rows)
		or (doctype == "Offsite Backup Log" and frappe.offsite_running),
		commit=lambda: frappe.calls.append(("commit",)),
		rollback=lambda: frappe.calls.append(("rollback",)),
		sql=sql,
	)

	utils = types.ModuleType("frappe.utils")
	utils.now = lambda: "2026-12-01 02:50:00.000000"
	utils.now_datetime = lambda: dt.datetime(2026, 12, 1, 2, 50)
	utils.add_to_date = lambda d, hours=0, **k: d + dt.timedelta(hours=hours)
	utils.add_days = lambda d, n: d + dt.timedelta(days=n)
	utils.get_datetime = lambda text: dt.datetime.fromisoformat(text)
	utils.cint = lambda v=0, *a, **k: int(float(v or 0))
	utils.get_url_to_form = lambda doctype, name: f"https://erp.example.invalid/desk/{doctype}/{name}"
	frappe.utils = utils

	email_style = types.ModuleType("erpnext_enhancements.email_style")
	for name in ("callout", "kv", "button", "p", "h", "code", "links"):
		setattr(email_style, name, (lambda n: lambda *a, **k: f"<{n}>")(name))
	email_style.wrap = lambda body, **k: f"<wrap>{body}</wrap>"

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["erpnext_enhancements.email_style"] = email_style
	# `from erpnext_enhancements import email_style` reads the package attribute first.
	import erpnext_enhancements

	_saved["package_email_style"] = getattr(erpnext_enhancements, "email_style", None)
	erpnext_enhancements.email_style = email_style
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.platform_updates."):
			del sys.modules[name]


def tearDownModule():
	for name in _STUBBED:
		if _saved.get(name) is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = _saved[name]
	import erpnext_enhancements

	if _saved.get("package_email_style") is None:
		erpnext_enhancements.__dict__.pop("email_style", None)
	else:
		erpnext_enhancements.email_style = _saved["package_email_style"]
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.platform_updates."):
			del sys.modules[name]


def _frappe():
	return sys.modules["frappe"]


def _reset(settings=None):
	frappe = _frappe()
	frappe.calls.clear()
	frappe.store.rows.clear()
	frappe.store.saves.clear()
	frappe.settings = {
		"notify": "noah@example.invalid",
		"enabled": 1,
		"approve_each": 0,
		"hold_flagged": 1,
		"test_policy": "Hold prod until test is updated",
		"soak_days": 2,
		"window_start": dt.timedelta(hours=2, minutes=30),
		"window_end": "05:00:00",
		"pin_frappe": None,
		"pin_erpnext": "",
		**(settings or {}),
	}
	frappe.sql_answers = []
	frappe.installed = {}
	frappe.deleted = []
	frappe.offsite_running = False
	return frappe


PAIR = {
	"frappe_from": "v16.61.0",
	"frappe_to": "v16.61.0",
	"erpnext_from": "v16.60.0",
	"erpnext_to": "v16.61.0",
}


def _emitted(fn, *args):
	out = io.StringIO()
	with contextlib.redirect_stdout(out):
		result = fn(*args)
	lines = [line for line in out.getvalue().splitlines() if line.startswith("UPSTREAM-AUTO-JSON ")]
	return result, [json.loads(line[len("UPSTREAM-AUTO-JSON ") :]) for line in lines]


# =============================================================================================


class SchemaTests(unittest.TestCase):
	def test_the_statuses_are_the_rules(self):
		from erpnext_enhancements.platform_updates import rules

		status = _fields(UPDATE_JSON)["status"]
		self.assertEqual(tuple(status["options"].split("\n")), rules.STATUSES)
		self.assertEqual(status.get("read_only"), 1)

	def test_every_field_a_run_writes_exists(self):
		from erpnext_enhancements.platform_updates import rules

		fields = _fields(UPDATE_JSON)
		for name in (
			*rules.RUN_FIELDS,
			*rules.PAIR_FIELDS,
			"title",
			"status",
			"log",
			"started_on",
			"first_started_on",
			"finished_on",
			"approved_by",
			"approved_on",
			"without_test",
		):
			self.assertIn(name, fields)
		for name, field in fields.items():
			if field["fieldtype"] not in ("Section Break", "Column Break"):
				self.assertEqual(field.get("read_only"), 1, f"{name} must be read-only on the form")

	def test_every_setting_the_automation_reads_exists_and_ships_off(self):
		from erpnext_enhancements.platform_updates import rules

		fields = _fields(SETTINGS_JSON)
		for name in (*rules.POLICY_FIELDS, "notify"):
			self.assertIn(name, fields)
		self.assertEqual(fields["enabled"]["default"], "0")
		self.assertEqual(fields["soak_days"]["default"], "2")
		self.assertEqual(fields["hold_flagged"]["default"], "1")
		self.assertEqual(fields["approve_each"]["default"], "0")
		self.assertEqual(fields["test_policy"]["options"].split("\n"), [rules.TEST_HOLD, rules.TEST_SKIP])
		self.assertEqual(fields["test_policy"]["default"], rules.TEST_HOLD)
		self.assertEqual(rules.hms(fields["window_start"]["default"]), "02:30:00")
		self.assertEqual(rules.hms(fields["window_end"]["default"]), "05:00:00")
		self.assertEqual(_load(SETTINGS_JSON)["issingle"], 1)

	def test_only_system_manager_reads_either(self):
		for path in (UPDATE_JSON, SETTINGS_JSON):
			roles = {p["role"] for p in _load(path)["permissions"]}
			self.assertEqual(roles, {"System Manager"}, path.name)

	def test_nobody_creates_a_record_by_hand(self):
		perms = _load(UPDATE_JSON)["permissions"]
		self.assertEqual([p.get("create") for p in perms], [0])

	def test_the_module_is_registered(self):
		modules = (APP / "modules.txt").read_text(encoding="utf-8").splitlines()
		self.assertIn("Platform Updates", modules)
		self.assertEqual(_load(UPDATE_JSON)["module"], "Platform Updates")
		self.assertEqual(_load(PU / "module_def/platform_updates.json")["module_name"], "Platform Updates")


class RulesTests(unittest.TestCase):
	def setUp(self):
		from erpnext_enhancements.platform_updates import rules

		self.rules = rules

	def test_a_pair_is_four_release_tags_and_never_a_downgrade(self):
		r = self.rules
		self.assertEqual(r.clean_pair(PAIR), PAIR)
		for bad in (
			{**PAIR, "frappe_to": "version-16"},
			{**PAIR, "erpnext_to": "v16.59.0"},
			{**PAIR, "frappe_from": ""},
			{},
		):
			with self.assertRaises(ValueError):
				r.clean_pair(bad)
		self.assertEqual(r.record_name(PAIR), "UPD-16.61.0-16.61.0")
		self.assertEqual(r.title(PAIR), "frappe 16.61.0 / erpnext 16.61.0")

	def test_a_dry_run_never_moves_a_record_a_person_or_a_live_run_moved(self):
		r = self.rules
		self.assertEqual(r.next_status("", r.RUNNING, True), r.DRY_RUN)
		self.assertEqual(r.next_status(r.DRY_RUN, None, True), r.DRY_RUN)
		for status in (r.WAITING, r.APPROVED, r.FAILED, r.SKIPPED, r.SUCCEEDED):
			self.assertEqual(r.next_status(status, r.DRY_RUN, True), status)
		self.assertEqual(r.next_status(r.WAITING, r.RUNNING, False), r.RUNNING)
		# Skipped is final for a run: a Skip pressed while a run was going is never undone, unless
		# that run failed after changing something; then the failure must stop the automation.
		for requested in (r.RUNNING, r.SUCCEEDED, r.QUEUED, r.WAITING, None):
			self.assertEqual(r.next_status(r.SKIPPED, requested, False), r.SKIPPED)
		self.assertEqual(r.next_status(r.SKIPPED, r.FAILED, False), r.FAILED)
		self.assertTrue(r.should_email(r.SKIPPED, r.FAILED, False))
		self.assertEqual(r.next_status(r.SKIPPED, r.FAILED, True), r.SKIPPED)
		self.assertTrue(r.run_may_write("", True))
		self.assertTrue(r.run_may_write(r.DRY_RUN, True))
		self.assertFalse(r.run_may_write(r.FAILED, True))
		self.assertTrue(r.run_may_write(r.FAILED, False))
		with self.assertRaises(ValueError):
			r.next_status("", "Done", False)

	def test_when_an_email_goes_out(self):
		r = self.rules
		self.assertTrue(r.should_email("", r.WAITING, False))
		self.assertFalse(r.should_email(r.WAITING, r.WAITING, False))
		self.assertFalse(r.should_email(r.WAITING, r.RUNNING, False))
		self.assertTrue(r.should_email(r.RUNNING, r.SUCCEEDED, False))
		self.assertTrue(r.should_email(r.RUNNING, r.FAILED, False))
		self.assertTrue(r.should_email(r.DRY_RUN, r.DRY_RUN, True))

	def test_the_fields_a_run_may_set(self):
		got = self.rules.clean_fields(
			{
				"flagged": 1,
				"status": "Succeeded",
				"name": "x",
				"approved_by": "me",
				"result": 5,
				"started": 1,
				"health": None,
			}
		)
		self.assertEqual(got, {"flagged": 1, "result": "5", "started": True})

	def test_the_only_link_a_run_may_set_is_a_cloud_build_page(self):
		"""The record step is one of bench-run's verbs (v1.871.0), and the link is emailed: a stolen
		deploy key must not be able to mail any other link from ERPNext."""
		ok = "https://console.cloud.google.com/cloud-build/builds;region=us-east1/abc-123?project=p-1"
		self.assertEqual(self.rules.clean_fields({"build_url": ok}), {"build_url": ok})
		for bad in (
			"https://example.com/cloud-build/builds",
			"http://console.cloud.google.com/cloud-build/builds;region=us-east1/abc",
			"https://console.cloud.google.com.example.com/cloud-build/builds",
			"https://console.cloud.google.com/cloud-build/builds\nhttps://example.com",
			'https://console.cloud.google.com/cloud-build/builds"><a href="https://example.com">',
			"javascript:alert(1)",
			5,
		):
			self.assertEqual(self.rules.clean_fields({"build_url": bad}), {}, bad)

	def test_the_log_keeps_its_newest_lines(self):
		r = self.rules
		log = ""
		for i in range(3000):
			log = r.append_log(log, "2026-12-01 02:50:00", f"line {i} " + "x" * 40)
		self.assertLessEqual(len(log), r.LOG_MAX_CHARS)
		self.assertTrue(log.endswith("line 2999 " + "x" * 40))
		self.assertTrue(log.startswith("2026-12-01"))
		self.assertEqual(r.append_log("a", "t", ""), "a")
		self.assertIn("[dry run] hi", r.append_log("", "t", "hi", True))

	def test_what_an_install_overtakes(self):
		r = self.rules
		self.assertTrue(r.superseded(PAIR, {"frappe_to": "v16.60.2", "erpnext_to": "v16.61.0"}))
		self.assertFalse(r.superseded(PAIR, {"frappe_to": "v16.62.0", "erpnext_to": "v16.61.0"}))
		self.assertFalse(r.superseded(PAIR, {"frappe_to": "junk", "erpnext_to": "v16.61.0"}))

	def test_subjects_recipients_and_times(self):
		r = self.rules
		self.assertEqual(
			r.subject(r.FAILED, PAIR, False), "Frappe/ERPNext update FAILED: erpnext 16.60.0 -> 16.61.0"
		)
		self.assertTrue(r.subject(r.WAITING, PAIR, True).startswith("[dry run] "))
		self.assertEqual(
			r.recipients("a@x.example, b@y.example\nnot-an-address\n"), ["a@x.example", "b@y.example"]
		)
		self.assertEqual(r.hms(dt.timedelta(hours=2, minutes=30)), "02:30:00")
		self.assertEqual(r.hms("5:00"), "05:00:00")
		self.assertEqual(r.hms(None), "")


class AgentStateTests(unittest.TestCase):
	def test_state_reads_the_settings_and_the_records(self):
		frappe = _reset()
		frappe.store.rows["UPD-16.60.2-16.60.0"] = {
			"name": "UPD-16.60.2-16.60.0",
			"status": "Succeeded",
			"frappe_to": "v16.60.2",
			"erpnext_to": "v16.60.0",
		}
		frappe.offsite_running = True
		frappe.installed = {"frappe": "16.61.0", "erpnext": "16.61.0"}
		from erpnext_enhancements.platform_updates import agent

		result, (site,) = _emitted(agent.state)
		self.assertIsNone(result)
		self.assertEqual(site["kind"], "site")
		self.assertEqual(site["now"], "2026-12-01 02:50:00.000000")
		self.assertTrue(site["offsite_backup_running"])
		policy = site["policy"]
		self.assertIs(policy["enabled"], True)
		self.assertIs(policy["approve_each"], False)
		self.assertEqual(policy["window_start"], "02:30:00")
		self.assertEqual(policy["pin_frappe"], "")
		self.assertEqual(policy["soak_days"], 2)
		self.assertEqual(len(site["runs"]), 1)
		self.assertEqual(site["installed"], {"frappe": "16.61.0", "erpnext": "16.61.0"})
		self.assertEqual(frappe.store.saves, [], "state never writes")

	def test_state_never_raises(self):
		frappe = _reset()
		from erpnext_enhancements.platform_updates import agent

		saved = frappe.get_single
		frappe.get_single = lambda doctype: (_ for _ in ()).throw(RuntimeError("database gone"))
		try:
			result, (site,) = _emitted(agent.state)
		finally:
			frappe.get_single = saved
		self.assertEqual(site["error"], "RuntimeError: database gone")


class AgentRecordTests(unittest.TestCase):
	def record(self, path_payload, tmp):
		from erpnext_enhancements.platform_updates import agent

		path = Path(tmp) / "r.json"
		path.write_text(json.dumps(path_payload), encoding="utf-8")
		_, (result,) = _emitted(agent.record, str(path))
		return result

	def sends(self):
		return [c[1] for c in _frappe().calls if c[0] == "sendmail"]

	def setUp(self):
		import tempfile

		self.tmp = tempfile.mkdtemp()
		self.addCleanup(__import__("shutil").rmtree, self.tmp, True)

	def test_a_held_release_is_written_once_and_emailed_once(self):
		frappe = _reset()
		payload = {
			"pair": PAIR,
			"status": "Waiting for Approval",
			"log": "Held: flagged.",
			"fields": {"hold_reason": "flagged", "flagged": 1, "preflight_report": "FLAGGED:\n- x"},
		}
		result = self.record(payload, self.tmp)
		self.assertEqual(
			result,
			{
				"kind": "record",
				"name": "UPD-16.61.0-16.61.0",
				"status": "Waiting for Approval",
				"emailed": True,
			},
		)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual(row["title"], "frappe 16.61.0 / erpnext 16.61.0")
		self.assertEqual(row["flagged"], 1)
		self.assertIn("Held: flagged.", row["log"])
		(mail,) = self.sends()
		self.assertEqual(mail["recipients"], ["noah@example.invalid"])
		self.assertEqual(
			mail["subject"], "Frappe/ERPNext update waits for your approval: erpnext 16.60.0 -> 16.61.0"
		)
		self.assertTrue(mail["now"])
		# The next night finds it still held: written again, not emailed again.
		result = self.record(payload, self.tmp)
		self.assertFalse(result["emailed"])
		self.assertEqual(len(self.sends()), 1)
		self.assertEqual(frappe.store.rows["UPD-16.61.0-16.61.0"]["log"].count("Held: flagged."), 2)

	def test_a_run_stamps_its_start_and_finish(self):
		frappe = _reset()
		self.record(
			{"pair": PAIR, "status": "Running", "log": "Started.", "fields": {"started": 1}}, self.tmp
		)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual(row["started_on"], "2026-12-01 02:50:00.000000")
		self.assertIsNone(row["finished_on"])
		self.assertEqual(self.sends(), [])
		self.record(
			{
				"pair": PAIR,
				"status": "Failed",
				"log": "prod failed",
				"fields": {"finished": 1, "backup_dir": "/b/x"},
			},
			self.tmp,
		)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual(
			(row["status"], row["finished_on"], row["backup_dir"]),
			("Failed", "2026-12-01 02:50:00.000000", "/b/x"),
		)
		self.assertEqual(len(self.sends()), 1)

	def test_the_first_start_is_kept_across_retries(self):
		frappe = _reset()
		self.record(
			{"pair": PAIR, "status": "Running", "log": "Started.", "fields": {"started": 1}}, self.tmp
		)
		frappe.store.rows["UPD-16.61.0-16.61.0"]["first_started_on"] = "2026-11-28 02:50:01"
		self.record(
			{"pair": PAIR, "status": "Running", "log": "Started again.", "fields": {"started": 1}}, self.tmp
		)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual(row["first_started_on"], "2026-11-28 02:50:01")
		self.assertEqual(row["started_on"], "2026-12-01 02:50:00.000000")

	def test_the_way_back_is_prods_own_and_survives_a_rerun(self):
		# Re-review of #1541: the test VM fails (the run sends no backup or commits for it), the operations manager
		# presses Retry, prod fails after its switch: the record names prod's backup and commits.
		frappe = _reset()
		test_failed = {"finished": 1, "test_result": "the update failed on test (exit 1)"}
		self.record({"pair": PAIR, "status": "Failed", "log": "test failed", "fields": test_failed}, self.tmp)
		self.assertFalse(frappe.store.rows["UPD-16.61.0-16.61.0"].get("backup_dir"))
		prod = {"finished": 1, "backup_dir": "/b/20261130T094500Z", "previous_commits": "erpnext c, frappe d"}
		self.record({"pair": PAIR, "status": "Failed", "log": "prod failed late", "fields": prod}, self.tmp)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual((row["backup_dir"], row["previous_commits"]), ("/b/20261130T094500Z", "erpnext c, frappe d"))
		# A re-run over that half-finished update keeps them, whatever it sends.
		rerun = {"rerun": 1, "backup_dir": "/b/20261201T094500Z", "previous_commits": "erpnext x, frappe y"}
		self.record({"pair": PAIR, "status": "Running", "log": "re-run", "fields": rerun}, self.tmp)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual((row["backup_dir"], row["previous_commits"]), ("/b/20261130T094500Z", "erpnext c, frappe d"))
		# A fresh run, after a restore, writes its own: that is the way back now.
		fresh = {"backup_dir": "/b/20261202T094500Z", "previous_commits": "erpnext c, frappe d"}
		self.record({"pair": PAIR, "status": "Running", "log": "fresh", "fields": fresh}, self.tmp)
		self.assertEqual(frappe.store.rows["UPD-16.61.0-16.61.0"]["backup_dir"], "/b/20261202T094500Z")

	def test_state_names_when_a_record_was_approved(self):
		import inspect

		from erpnext_enhancements.platform_updates import agent

		self.assertIn('"approved_on"', inspect.getsource(agent.state))

	def test_a_dry_run_never_overwrites_a_failed_runs_link_or_report(self):
		frappe = _reset()
		frappe.store.rows["UPD-16.61.0-16.61.0"] = {
			"name": "UPD-16.61.0-16.61.0",
			"status": "Failed",
			**PAIR,
			"build_url": "https://console.cloud.google.com/the-failed-build",
			"preflight_report": "the report it failed with",
			"log": "",
		}
		self.record(
			{
				"pair": PAIR,
				"status": "Dry Run",
				"dry_run": True,
				"log": "would install",
				"fields": {
					"build_url": "https://console.cloud.google.com/a-dry-run",
					"preflight_report": "new",
				},
			},
			self.tmp,
		)
		row = frappe.store.rows["UPD-16.61.0-16.61.0"]
		self.assertEqual(
			(row["status"], row["build_url"], row["preflight_report"]),
			("Failed", "https://console.cloud.google.com/the-failed-build", "the report it failed with"),
		)
		self.assertIn("[dry run] would install", row["log"])

	def test_a_run_that_was_going_never_revives_a_skipped_release(self):
		frappe = _reset()
		frappe.store.rows["UPD-16.61.0-16.61.0"] = {
			"name": "UPD-16.61.0-16.61.0",
			"status": "Skipped",
			**PAIR,
			"log": "",
		}
		result = self.record({"pair": PAIR, "status": "Succeeded", "log": "Prod: updated"}, self.tmp)
		self.assertEqual(result["status"], "Skipped")
		self.assertEqual(frappe.store.rows["UPD-16.61.0-16.61.0"]["status"], "Skipped")
		self.assertEqual(self.sends(), [])

	def test_an_install_closes_the_records_it_overtakes(self):
		frappe = _reset()
		frappe.store.rows["UPD-16.60.2-16.60.0"] = {
			"name": "UPD-16.60.2-16.60.0",
			"status": "Waiting for Approval",
			"frappe_to": "v16.60.2",
			"erpnext_to": "v16.60.0",
			"log": "",
		}
		frappe.store.rows["UPD-16.62.0-16.62.0"] = {
			"name": "UPD-16.62.0-16.62.0",
			"status": "Waiting for Approval",
			"frappe_to": "v16.62.0",
			"erpnext_to": "v16.62.0",
			"log": "",
		}
		self.record({"pair": PAIR, "status": "Succeeded", "log": "done"}, self.tmp)
		self.assertEqual(frappe.store.rows["UPD-16.60.2-16.60.0"]["status"], "Skipped")
		self.assertIn("UPD-16.61.0-16.61.0 installed", frappe.store.rows["UPD-16.60.2-16.60.0"]["log"])
		self.assertEqual(frappe.store.rows["UPD-16.62.0-16.62.0"]["status"], "Waiting for Approval")

	def test_a_dry_run_leaves_an_approval_alone_and_says_so(self):
		frappe = _reset()
		frappe.store.rows["UPD-16.61.0-16.61.0"] = {
			"name": "UPD-16.61.0-16.61.0",
			"status": "Approved",
			**PAIR,
			"log": "",
		}
		result = self.record(
			{"pair": PAIR, "status": "Dry Run", "dry_run": True, "log": "would install"}, self.tmp
		)
		self.assertEqual(result["status"], "Approved")
		self.assertIn("[dry run] would install", frappe.store.rows["UPD-16.61.0-16.61.0"]["log"])
		(mail,) = self.sends()
		self.assertTrue(mail["subject"].startswith("[dry run] "))

	def test_no_address_means_no_email(self):
		_reset({"notify": ""})
		result = self.record({"pair": PAIR, "status": "Failed", "log": "x"}, self.tmp)
		self.assertFalse(result["emailed"])

	def test_a_bad_record_is_an_error_line_never_an_exception(self):
		frappe = _reset()
		result = self.record({"pair": {**PAIR, "frappe_to": "version-16"}, "status": "Running"}, self.tmp)
		self.assertIn("ValueError", result["error"])
		self.assertIn(("rollback",), frappe.calls)
		self.assertEqual(frappe.store.rows, {})

	def test_a_failed_send_is_logged_and_dropped(self):
		frappe = _reset()
		saved = frappe.sendmail
		frappe.sendmail = lambda **kw: (_ for _ in ()).throw(OSError("smtp down"))
		try:
			result = self.record({"pair": PAIR, "status": "Failed", "log": "x"}, self.tmp)
		finally:
			frappe.sendmail = saved
		self.assertEqual((result["status"], result["emailed"]), ("Failed", False))
		self.assertIn(("log_error",), frappe.calls)


class AgentHealthTests(unittest.TestCase):
	def test_a_new_kind_of_error_is_told_from_a_recurring_one(self):
		frappe = _reset()
		frappe.installed = {"frappe": "16.61.0", "erpnext": "16.61.0", "erpnext_enhancements": "1.864.0"}
		frappe.deleted = ["Project Scope of Work"]
		frappe.sql_answers = [
			[
				types.SimpleNamespace(method="ImportError: hooks", n=4),
				types.SimpleNamespace(method="Offsite Backup: prune failed", n=1),
			],
			[
				("Offsite Backup: prune failed",),
				("login_via_google() missing 2 required positional arguments",),
			],
		]
		from erpnext_enhancements.platform_updates import agent

		_, (health,) = _emitted(agent.health, "2026-12-01T02:45:10")
		self.assertEqual(health["versions"]["erpnext"], "16.61.0")
		self.assertEqual(health["new_error_kinds"], [{"method": "ImportError: hooks", "count": 4}])
		self.assertEqual(health["recurring_errors"], [{"method": "Offsite Backup: prune failed", "count": 1}])
		self.assertEqual(health["deleted_doctypes"], ["Project Scope of Work"])
		since_query = next(c[1] for c in frappe.calls if c[0] == "sql")
		self.assertIn("group by method", since_query)
		baseline = [c[2] for c in frappe.calls if c[0] == "sql"][1]
		self.assertEqual(
			baseline, (dt.datetime(2026, 11, 24, 2, 45, 10), dt.datetime(2026, 12, 1, 2, 45, 10))
		)

	def test_a_retrys_baseline_ends_at_its_first_attempt(self):
		frappe = _reset()
		frappe.sql_answers = [
			[types.SimpleNamespace(method="ImportError: hooks", n=2)],
			[],
		]
		from erpnext_enhancements.platform_updates import agent

		_, (health,) = _emitted(agent.health, "2026-12-01T02:45:10", "2026-11-28T02:50:01")
		baseline = [c[2] for c in frappe.calls if c[0] == "sql"][1]
		self.assertEqual(baseline, (dt.datetime(2026, 11, 21, 2, 50, 1), dt.datetime(2026, 11, 28, 2, 50, 1)))
		self.assertEqual(health["new_error_kinds"], [{"method": "ImportError: hooks", "count": 2}])

	def test_health_never_raises(self):
		_reset()
		from erpnext_enhancements.platform_updates import agent

		_, (health,) = _emitted(agent.health, "not a time")
		self.assertIn("error", health)


class ButtonTests(unittest.TestCase):
	def setUp(self):
		self.frappe = _reset()
		from erpnext_enhancements.platform_updates import api

		self.api = api

	def put(self, status):
		self.frappe.store.rows["UPD-16.61.0-16.61.0"] = {
			"name": "UPD-16.61.0-16.61.0",
			"status": status,
			**PAIR,
			"log": "",
		}

	def status(self):
		return self.frappe.store.rows["UPD-16.61.0-16.61.0"]["status"]

	def test_approve(self):
		for status in ("Waiting for Approval", "Queued", "Dry Run"):
			self.put(status)
			self.assertEqual(self.api.approve("UPD-16.61.0-16.61.0")["status"], "Approved")
			row = self.frappe.store.rows["UPD-16.61.0-16.61.0"]
			self.assertEqual(row["approved_by"], "noah@example.invalid")
			self.assertEqual(row["without_test"], 1)
			self.assertIn(
				"Approved: it installs at the next scheduled run, without the test site if the test VM is down (noah@example.invalid)",
				row["log"],
			)
		for status in ("Running", "Succeeded", "Failed", "Skipped", "Approved"):
			self.put(status)
			with self.assertRaises(self.frappe.ValidationError):
				self.api.approve("UPD-16.61.0-16.61.0")
			self.assertEqual(self.status(), status)
		self.assertIn(("only_for", "System Manager"), self.frappe.calls)

	def test_retry(self):
		for status in ("Failed", "Running"):
			self.put(status)
			self.assertEqual(self.api.retry("UPD-16.61.0-16.61.0")["status"], "Approved")
			self.assertEqual(self.frappe.store.rows["UPD-16.61.0-16.61.0"]["without_test"], 0)
		self.put("Waiting for Approval")
		with self.assertRaises(self.frappe.ValidationError):
			self.api.retry("UPD-16.61.0-16.61.0")

	def test_skip(self):
		for status in ("Waiting for Approval", "Approved", "Queued", "Failed", "Running", "Dry Run"):
			self.put(status)
			self.assertEqual(self.api.skip("UPD-16.61.0-16.61.0")["status"], "Skipped")
		for status in ("Succeeded", "Skipped"):
			self.put(status)
			with self.assertRaises(self.frappe.ValidationError):
				self.api.skip("UPD-16.61.0-16.61.0")

	def test_every_button_is_post_only(self):
		tree = ast.parse((PU / "api.py").read_text(encoding="utf-8"))
		found = {}
		for node in tree.body:
			if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
				found[node.name] = [ast.unparse(d) for d in node.decorator_list]
		self.assertEqual(sorted(found), ["approve", "retry", "skip"])
		for name, decorators in found.items():
			self.assertEqual(decorators, ["frappe.whitelist(methods=['POST'])"], name)
		agent = ast.parse((PU / "agent.py").read_text(encoding="utf-8"))
		decorated = [n.name for n in ast.walk(agent) if isinstance(n, ast.FunctionDef) and n.decorator_list]
		self.assertEqual(decorated, [], "the agent runs from bench execute, never over HTTP")

	def test_the_form_buttons_call_these_methods(self):
		js = (PU / "doctype/platform_update/platform_update.js").read_text(encoding="utf-8")
		self.assertIn('"erpnext_enhancements.platform_updates.api."', js)
		for method in ("approve", "retry", "skip"):
			self.assertIn(f'"{method}"', js)


if __name__ == "__main__":
	unittest.main()
