"""Bench-free pytest suite for renaming the old Service and Events jobs (``project_enhancements/job_number_rename.py``, v1.899.0).

The operations manager, 2026-12-10: every Service and Events job still numbered ``PRJ-#####`` moves to
``SRV-#####`` / ``EVT-#####`` with the same number, by Project Type; ``PRJ-00101`` stays (``SRV-00101``
exists); the SRV- and EVT- counters move to the PRJ- counter first; visits and Drive folders follow.

What fails expensively and quietly here, and so is pinned:

* a counter left **below** a renamed number (the next new job collides with a renamed one, mid-hand-off);
* a rename that is **not whole**: the job renamed and a visit left on the old number, or the visit
  series not carried (the job's next visit is V001 again and the save fails on a duplicate name);
* a failure that **raises out of the scheduler**, or is **retried every five minutes**;
* anything happening while the switch is **off**, or a Build job, a clash or a non-PRJ name renamed;
* a Drive folder renamed when its name does **not** start with the old number, or a dead connection
  tried once per folder per run;
* the old number **not finding** the job afterwards (Desk search and QuickBooks have their own suites;
  the visit lookup is here);
* the failure wait or the Drive pause **wiped by the next rename**: ``rename_doc`` ends with
  ``frappe.clear_cache()``, which the stub here does too, sparing only hooks.py's
  ``persistent_cache_keys``;
* a run **in the working day** (each rename clears the whole site cache), or a job **retyped after**
  its prefix's naming rule existed renamed for good;
* the counters left for the first run instead of moved **at deploy** by the patch.

A plain pytest module with its own ``frappe`` stub, so CI runs it in a ``python -m pytest`` step of its
own (``python -m unittest`` cannot collect function tests).
"""

import ast
import copy
import importlib
import importlib.util
import json
import re
import sys
import time
import types
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
MODULE = "erpnext_enhancements.project_enhancements.job_number_rename"
PATCH = "erpnext_enhancements.patches.move_job_rename_counters"

#: When prod's SRV- and EVT- naming rules were made, a time before that, and a time in the window.
RULES_CREATED = datetime(2026, 11, 19, 12, 58, 9)
BEFORE_RULES = datetime(2026, 11, 1, 9, 0)
EVENING = datetime(2026, 12, 10, 21, 0)


def persistent_cache_keys():
	"""hooks.py's ``persistent_cache_keys``: the patterns ``frappe.clear_cache()`` spares."""
	tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
	return next(
		ast.literal_eval(node.value)
		for node in tree.body
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "persistent_cache_keys"
	)


class Doc(dict):
	"""A dict that answers attribute reads, like a frappe._dict row."""

	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			raise AttributeError(name) from None


class HttpError(Exception):
	"""Stands in for ``googleapiclient.errors.HttpError``."""


class Site:
	"""The tables the module reads and writes, with commit and rollback."""

	DATA = ("projects", "visits", "rules", "series", "calendar", "drive_logs", "link_candidates")

	def __init__(self):
		self.projects = {}
		self.visits = {}
		self.rules = {}
		self.series = {}
		self.calendar = []
		self.drive_logs = []
		self.link_candidates = []
		self.now = EVENING
		self.log_scans = 0
		self.switch = 0
		self.columns = True
		self.lock_free = True
		self.fail_rename = set()
		self.calls = []
		self.errors = []
		self.cache = {}
		self.ttls = {}
		self.searched = []
		self.for_update = []
		self.folders = {}
		self.folder_renames = []
		self.drive_configured = True
		self.drive_down = False
		self._saved = self._snapshot()

	def _snapshot(self):
		return copy.deepcopy({key: getattr(self, key) for key in self.DATA})

	def commit(self):
		self.calls.append(("commit",))
		self._saved = self._snapshot()

	def rollback(self, *a, **k):
		self.calls.append(("rollback",))
		for key, value in copy.deepcopy(self._saved).items():
			setattr(self, key, value)

	def project(self, name, project_type, **fields):
		self.projects[name] = {"project_type": project_type, "creation": BEFORE_RULES, **fields}

	def rule(self, prefix, counter, created=RULES_CREATED):
		self.rules[prefix] = {"name": "rule-" + prefix, "counter": counter, "creation": created}

	def renames(self):
		return [(c[1], c[2], c[3]) for c in self.calls if c[0] == "rename"]


def install_frappe_stub(site):
	frappe = types.ModuleType("frappe")

	class ValidationError(Exception):
		pass

	frappe.ValidationError = ValidationError

	def sql(query, values=None, as_dict=False, **k):
		q = " ".join(query.split())
		if "GET_LOCK" in q:
			return [[1 if site.lock_free else 0]]
		if "RELEASE_LOCK" in q:
			return [[1]]
		if "FROM `tabProject` WHERE `name` REGEXP" in q:
			pattern = re.compile(values["pattern"])
			rows = [
				Doc(name=name, project_type=p["project_type"], creation=p["creation"])
				for name, p in sorted(site.projects.items())
				if pattern.search(name) and p["project_type"] in values["types"]
			]
			return rows
		if q.startswith("UPDATE `tabProject` SET `custom_former_name`"):
			old, new = values
			site.projects[new]["custom_former_name"] = old
			return []
		if q.startswith("UPDATE `tabDrive Link Candidate`"):
			new, doctype, old = values
			for row in site.link_candidates:
				if row["reference_doctype"] == doctype and row["reference_name"] == old:
					row["reference_name"] = new
			return []
		if "FROM `tabSeries` WHERE `name` LIKE" in q:
			start = values[0][:-1]
			return [(key, current) for key, current in sorted(site.series.items()) if key.startswith(start)]
		if q.startswith("INSERT INTO `tabSeries`"):
			key, current, _again = values
			site.series[key] = max(site.series.get(key, 0), current)
			return []
		if "AS former" in q:
			rows = []
			for name, p in sorted(site.projects.items()):
				if not p.get("custom_former_name") or not p.get("custom_drive_folder_id"):
					continue
				if "custom_drive_folder_missing" in q and p.get("custom_drive_folder_missing"):
					continue
				rows.append(
					Doc(name=name, former=p["custom_former_name"], folder_id=p["custom_drive_folder_id"])
				)
			return rows
		if "FROM `tabDrive Sync Log`" in q:
			retired_reason, since, action, doctype = values
			site.log_scans += 1
			counts = {}
			for log in site.drive_logs:
				if (
					log["creation"] >= since
					and log["action"] == action
					and log["reference_doctype"] == doctype
				):
					retired = int((log.get("error") or "") == retired_reason)
					key = (log["reference_name"], log["status"], retired)
					counts[key] = counts.get(key, 0) + 1
			return [(name, log_status, retired, n) for (name, log_status, retired), n in counts.items()]
		raise AssertionError("unexpected SQL: " + q)

	def exists(doctype, name=None, *a, **k):
		if doctype == "DocType":
			return name
		if doctype == "Project":
			return name if name in site.projects else None
		if doctype == "Sapphire Maintenance Record":
			return name if name in site.visits else None
		return None

	def get_value(doctype, filters, field=None, for_update=False, order_by="creation", **k):
		if doctype == "Document Naming Rule":
			if for_update:
				site.for_update.append(filters)
			for rule in site.rules.values():
				if rule["name"] == filters:
					return rule["counter"]
			return None
		if doctype == "Sapphire Maintenance Record" and isinstance(filters, dict):
			assert order_by is None, "get_value's default order_by=creation returns the newest match"
			wanted = filters.get("legacy_name")
			return next((n for n, v in site.visits.items() if v.get("legacy_name") == wanted), None)
		if doctype == "Project" and isinstance(filters, dict):
			assert order_by is None
			wanted = filters.get("custom_former_name")
			return next((n for n, p in site.projects.items() if p.get("custom_former_name") == wanted), None)
		raise AssertionError(f"unexpected get_value {doctype} {filters} {field}")

	def set_value(doctype, name, field, value=None, update_modified=True):
		if doctype == "Document Naming Rule":
			for rule in site.rules.values():
				if rule["name"] == name:
					rule["counter"] = value
			site.calls.append(("counter", name, value))
			return
		if doctype == "Calendar Sync Link":
			row = next(r for r in site.calendar if r["name"] == name)
			row.update(field)
			return
		raise AssertionError(f"unexpected set_value {doctype}")

	def get_single_value(doctype, field):
		assert (doctype, field) == ("Projects Settings", "custom_rename_old_job_numbers")
		if isinstance(site.switch, Exception):
			raise site.switch
		return site.switch

	def has_column(doctype, column):
		if isinstance(site.columns, Exception):
			raise site.columns
		return site.columns

	def count(doctype, filters=None):
		return sum(1 for p in site.projects.values() if p.get("custom_former_name"))

	frappe.db = types.SimpleNamespace(
		sql=sql,
		exists=exists,
		get_value=get_value,
		set_value=set_value,
		get_single_value=get_single_value,
		has_column=has_column,
		count=count,
		commit=site.commit,
		rollback=site.rollback,
	)

	def get_all(doctype, filters=None, fields=None, pluck=None, order_by=None, limit=None, **k):
		filters = filters or {}
		if doctype == "Project":
			wanted = filters["name"][1]
			return [n for n in wanted if n in site.projects]
		if doctype == "Document Naming Rule":
			assert filters["document_type"] == "Project"
			prefix = filters["prefix"]
			if isinstance(prefix, list):
				assert prefix[0] == "in" and fields == ["prefix", "creation"]
				return [
					Doc(prefix=key, creation=rule["creation"])
					for key, rule in sorted(site.rules.items())
					if key in prefix[1]
				]
			rule = site.rules.get(prefix)
			return [rule["name"]] if rule else []
		if doctype == "Sapphire Maintenance Record":
			start = filters["name"][1][:-1]
			return sorted(n for n in site.visits if n.startswith(start))
		if doctype == "Calendar Sync Link":
			return [
				Doc(name=r["name"], source_ref=r["source_ref"])
				for r in site.calendar
				if r["source_doctype"] == filters["source_doctype"]
				and r["source_name"] == filters["source_name"]
			]
		raise AssertionError(f"unexpected get_all {doctype}")

	frappe.get_all = get_all
	spared = persistent_cache_keys()

	# frappe.rename_doc's own signature on Frappe 16 (frappe/__init__.py): no ignore_permissions.
	def rename_doc(
		doctype,
		old,
		new,
		force=False,
		merge=False,
		*,
		ignore_if_exists=False,
		show_alert=True,
		rebuild_search=True,
	):
		site.calls.append(
			(
				"rename",
				doctype,
				old,
				new,
				{"force": force, "show_alert": show_alert, "rebuild_search": rebuild_search},
			)
		)
		if (doctype, old) in site.fail_rename:
			raise RuntimeError(f"rename of {old} failed")
		table = site.projects if doctype == "Project" else site.visits
		assert new not in table, "rename_doc refuses a name that exists"
		table[new] = table.pop(old)
		if doctype == "Project":
			for visit in site.visits.values():
				if visit.get("project") == old:
					visit["project"] = new
		# And it ends with frappe.clear_cache(), which deletes every site key except those matching
		# persistent_cache_keys (frappe/cache_manager.py at v16.63.2: redis KEYS globs).
		for key in list(site.cache):
			if not any(fnmatch(key, pattern) for pattern in spared):
				del site.cache[key]
		return new

	frappe.rename_doc = rename_doc

	class Cache:
		def get_value(self, key):
			return site.cache.get(key)

		def set_value(self, key, value, expires_in_sec=None):
			site.cache[key] = value
			site.ttls[key] = expires_in_sec

	frappe.cache = Cache()
	frappe.log_error = lambda title=None, message=None, **k: site.errors.append((title, message))
	frappe.get_traceback = lambda *a, **k: "traceback"
	frappe.logger = lambda *a, **k: types.SimpleNamespace(info=lambda *a, **k: None)

	# What the project_enhancements package __init__ (and the modules it imports) read at import time,
	# as tests/test_job_prefixes.py stubs them.
	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda value=0, *a, **k: float(value or 0)
	utils.cint = lambda value=0, *a, **k: int(float(value or 0))
	utils.getdate = lambda value=None: value
	utils.nowdate = lambda: "2026-12-10"
	utils.now_datetime = lambda: site.now
	utils.get_fullname = lambda user: user
	frappe.utils = utils
	frappe._ = lambda message=None, *a, **k: message
	frappe.whitelist = lambda *a, **k: (lambda fn: fn)
	frappe.get_doc = lambda *a, **k: None
	frappe.has_permission = lambda *a, **k: True
	frappe.get_app_path = lambda *parts: str(APP.joinpath(*parts[1:]))

	global_search = types.ModuleType("frappe.utils.global_search")
	global_search.rebuild_for_doctype = lambda doctype: site.searched.append(doctype)
	utils.global_search = global_search

	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.global_search"] = global_search
	return frappe


def install_drive_stubs(site):
	errors = types.ModuleType("googleapiclient.errors")
	errors.HttpError = HttpError
	client = types.ModuleType("googleapiclient")
	client.errors = errors

	drive_utils = types.ModuleType("erpnext_enhancements.google_drive.drive_utils")
	drive_utils.get_service_account_info = lambda: {"key": "x"} if site.drive_configured else None
	drive_utils.get_drive_service = lambda: ("service", "shared-drive")

	def get_folder_meta(service, folder_id, shared_drive_id=None):
		if site.drive_down:
			raise OSError("no route to host")
		folder = site.folders.get(folder_id)
		if isinstance(folder, Exception):
			raise folder
		return folder

	def rename_folder(service, folder_id, new_name, shared_drive_id=None):
		site.folder_renames.append((folder_id, new_name))
		site.folders[folder_id]["name"] = new_name
		return folder_id, "link"

	drive_utils.get_folder_meta = get_folder_meta
	drive_utils.rename_folder = rename_folder

	drive_sync = types.ModuleType("erpnext_enhancements.google_drive.drive_sync")

	def log_sync(action, status, reference_doctype=None, reference_name=None, **fields):
		site.drive_logs.append(
			{
				"creation": str(site.now),
				"action": action,
				"status": status,
				"reference_doctype": reference_doctype,
				"reference_name": reference_name,
				**fields,
			}
		)

	drive_sync.log_sync = log_sync
	sys.modules["googleapiclient"] = client
	sys.modules["googleapiclient.errors"] = errors
	sys.modules["erpnext_enhancements.google_drive.drive_utils"] = drive_utils
	sys.modules["erpnext_enhancements.google_drive.drive_sync"] = drive_sync


def _load(frappe):
	for name in list(sys.modules):
		if name.startswith(MODULE) or name.startswith(
			"erpnext_enhancements.project_enhancements.job_prefixes"
		):
			del sys.modules[name]
	module = importlib.import_module(MODULE)
	module.frappe = frappe
	module.job_prefixes.frappe = frappe
	return module


@pytest.fixture()
def env():
	site = Site()
	frappe = install_frappe_stub(site)
	install_drive_stubs(site)
	return site, _load(frappe)


def prod_like(site):
	"""The shape of prod on 2026-12-10, in miniature."""
	site.rule("PRJ-", 787)
	site.rule("SRV-", 101)
	site.rule("EVT-", 1)
	site.project("PRJ-00026", "Service")
	site.project("PRJ-00101", "Service")
	site.project("SRV-00101", "Service")
	site.project("PRJ-00179", "Service", custom_drive_folder_id="F179")
	site.project("PRJ-00566", "Build")
	site.project("PRJ-00784", "Events")
	site.project("PRJ-00786", "Service")
	site.visits["PRJ-00179-2026-V001"] = {"project": "PRJ-00179", "legacy_name": "4lvpg04h6h"}
	site.visits["PRJ-00179-2026-V002"] = {"project": "PRJ-00179"}
	site.series["PRJ-00179-2026-V"] = 5
	site.calendar.append(
		{
			"name": "CAL-1",
			"source_doctype": "Sapphire Maintenance Record",
			"source_name": "PRJ-00179-2026-V001",
			"source_ref": "Sapphire Maintenance Record|PRJ-00179-2026-V001|visit",
			"content_hash": "abc",
		}
	)
	site.folders["F179"] = {"id": "F179", "name": "PRJ-00179 - Fountain Repair", "trashed": False}
	site.commit()
	site.calls.clear()


def later():
	return time.monotonic() + 600


# ---------------------------------------------------------------------- pure helpers


def test_new_name_keeps_the_number_and_changes_the_letters(env):
	_site, m = env
	assert m.new_name_for("PRJ-00566", "Service") == "SRV-00566"
	assert m.new_name_for("PRJ-00566", "Events") == "EVT-00566"
	for project_type in ("Build", "Design", "Products", "", None):
		assert m.new_name_for("PRJ-00566", project_type) is None, project_type
	for name in ("PRJ-566", "PRJ-005661", "SRV-00101", "EVT-00001", "prj-00566", "XPRJ-00566", "", None):
		assert m.new_name_for(name, "Service") is None, name


def test_the_sql_test_is_the_python_test():
	"""The REGEXP MariaDB runs picks exactly the names OLD_NAME does."""
	site = Site()
	m = _load(install_frappe_stub(site))
	assert m.OLD_NAME_SQL == "^PRJ-[0-9]{5}$"
	for name in ("PRJ-00566", "PRJ-566", "PRJ-005661", "SRV-00566", "PRJ-00566-2026-V001"):
		assert bool(re.search(m.OLD_NAME_SQL, name)) == bool(m.OLD_NAME.match(name)), name


def test_carry_changes_only_a_leading_job_number(env):
	_site, m = env
	assert m.carry("PRJ-00179-2026-V001", "PRJ-00179", "SRV-00179") == "SRV-00179-2026-V001"
	assert m.carry("PRJ-00179-2026-V", "PRJ-00179", "SRV-00179") == "SRV-00179-2026-V"
	assert m.carry("PRJ-00179 - Fountain Repair", "PRJ-00179", "SRV-00179") == "SRV-00179 - Fountain Repair"
	assert m.carry("PRJ-00179", "PRJ-00179", "SRV-00179") == "SRV-00179"
	assert m.carry("PRJ-001790 - Other", "PRJ-00179", "SRV-00179") is None, "a longer number is another job"
	assert m.carry("Smith Residence - PRJ-00179", "PRJ-00179", "SRV-00179") is None
	assert m.carry("", "PRJ-00179", "SRV-00179") is None
	assert m.carry("PRJ-00179 - x", "", "SRV-00179") is None


# ---------------------------------------------------------------------- what is renamed


def test_candidates_by_type_with_the_clash_set_aside(env):
	site, m = env
	prod_like(site)
	to_rename, clashes = m.candidates()
	assert to_rename == [
		("PRJ-00026", "SRV-00026"),
		("PRJ-00179", "SRV-00179"),
		("PRJ-00784", "EVT-00784"),
		("PRJ-00786", "SRV-00786"),
	]
	assert clashes == [("PRJ-00101", "SRV-00101")], "SRV-00101 was taken by a new job on 2026-12-02"


def test_a_job_made_after_its_rule_is_not_renamed_when_retyped(env):
	"""Made after the SRV- rule and still PRJ-, so it was not Service at insert. A retype while the
	switch is on must not rename it for good; only the backlog is renamed."""
	site, m = env
	prod_like(site)
	site.project("PRJ-00788", "Service", creation=datetime(2026, 12, 5, 10, 0))
	site.project("PRJ-00789", "Events", creation=RULES_CREATED)
	to_rename, clashes = m.candidates()
	assert [old for old, _new in to_rename] == ["PRJ-00026", "PRJ-00179", "PRJ-00784", "PRJ-00786"]
	assert clashes == [("PRJ-00101", "SRV-00101")]
	assert m.status()["to_rename"] == 4


def test_a_prefix_without_a_naming_rule_renames_nothing(env):
	site, m = env
	prod_like(site)
	del site.rules["EVT-"]
	to_rename, _clashes = m.candidates()
	assert [new for _old, new in to_rename] == ["SRV-00026", "SRV-00179", "SRV-00786"]


def test_the_prj_rule_is_not_the_cutoff(env):
	"""The PRJ- rule (made 2025-07-16) is older than every job here; it must not be read as a cutoff."""
	site, m = env
	prod_like(site)
	site.rule("PRJ-", 787, created=datetime(2025, 7, 16))
	assert len(m.candidates()[0]) == 4


# ---------------------------------------------------------------------- the counters


def test_counters_move_to_the_prj_counter_before_the_first_rename(env):
	site, m = env
	prod_like(site)
	moved = m.ensure_counters(m.candidates()[0])
	assert moved == {"EVT-": (1, 787), "SRV-": (101, 787)}
	assert site.rules["SRV-"]["counter"] == 787 and site.rules["EVT-"]["counter"] == 787
	assert site.rules["PRJ-"]["counter"] == 787, "the PRJ- rule is never touched"
	assert set(site.for_update) == {
		"rule-SRV-",
		"rule-EVT-",
	}, "read FOR UPDATE, as DocumentNamingRule.apply does"


def test_counters_do_not_move_again_once_above_every_renamed_number(env):
	site, m = env
	prod_like(site)
	site.rule("SRV-", 790)
	site.rule("EVT-", 788)
	site.rule("PRJ-", 795)
	assert m.ensure_counters(m.candidates()[0]) == {}, "no gaps: new numbers are not dragged along with PRJ-"
	assert site.rules["SRV-"]["counter"] == 790


def test_a_job_retyped_later_moves_the_counter_again(env):
	site, m = env
	site.rule("PRJ-", 800)
	site.rule("SRV-", 790)
	assert m.ensure_counters([("PRJ-00795", "SRV-00795")]) == {"SRV-": (790, 800)}


def test_a_prefix_without_a_rule_is_left_alone(env):
	site, m = env
	site.rule("PRJ-", 787)
	assert m.ensure_counters([("PRJ-00784", "EVT-00784")]) == {}


# ---------------------------------------------------------------------- one rename


def test_a_rename_is_whole(env):
	site, m = env
	prod_like(site)
	renamed = m.rename_batch(later())
	assert renamed == [
		("PRJ-00026", "SRV-00026"),
		("PRJ-00179", "SRV-00179"),
		("PRJ-00784", "EVT-00784"),
		("PRJ-00786", "SRV-00786"),
	]
	assert "SRV-00179" in site.projects and "PRJ-00179" not in site.projects
	assert site.projects["SRV-00179"]["custom_former_name"] == "PRJ-00179"
	assert sorted(site.visits) == ["SRV-00179-2026-V001", "SRV-00179-2026-V002"]
	assert site.visits["SRV-00179-2026-V001"]["legacy_name"] == "4lvpg04h6h", "the oldest name still opens it"
	assert site.series["SRV-00179-2026-V"] == 5, "the next visit is V006, not V001 again"
	assert site.series["PRJ-00179-2026-V"] == 5, "the old row stays"
	assert site.calendar[0]["source_name"] == "SRV-00179-2026-V001"
	assert site.calendar[0]["source_ref"] == "Sapphire Maintenance Record|SRV-00179-2026-V001|visit"
	assert site.calendar[0]["content_hash"] == "", "the next sync rewrites the event"
	assert "PRJ-00101" in site.projects and "PRJ-00566" in site.projects, "the clash and the Build job stay"
	assert site.searched == ["Project", "Sapphire Maintenance Record"]
	assert site.errors == []


def test_rename_doc_is_called_as_frappe_16_accepts(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	for _doctype, old, _new in site.renames():
		call = next(c for c in site.calls if c[0] == "rename" and c[2] == old)
		assert call[4] == {"force": True, "show_alert": False, "rebuild_search": False}, old
	order = [c[3] for c in site.calls if c[0] == "rename"][1:4]
	assert order == [
		"SRV-00179",
		"SRV-00179-2026-V001",
		"SRV-00179-2026-V002",
	], "the job first, then its visits"


def test_the_counters_are_committed_before_any_rename(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	kinds = [c[0] for c in site.calls]
	assert kinds.index("counter") < kinds.index("commit") < kinds.index("rename")


def test_a_failed_visit_rolls_the_whole_job_back_and_the_rest_carry_on(env):
	site, m = env
	prod_like(site)
	site.fail_rename.add(("Sapphire Maintenance Record", "PRJ-00179-2026-V002"))
	renamed = m.rename_batch(later())
	assert ("PRJ-00179", "SRV-00179") not in renamed
	assert "PRJ-00179" in site.projects and "SRV-00179" not in site.projects
	assert sorted(site.visits) == ["PRJ-00179-2026-V001", "PRJ-00179-2026-V002"]
	assert "SRV-00179-2026-V" not in site.series
	assert ("PRJ-00786", "SRV-00786") in renamed
	assert [title for title, _message in site.errors] == ["Job number rename"]
	assert "PRJ-00179" in site.errors[0][1] and "SRV-00179" in site.errors[0][1]


def test_a_failed_job_waits_instead_of_failing_every_five_minutes(env):
	site, m = env
	prod_like(site)
	site.fail_rename.add(("Project", "PRJ-00179"))
	m.rename_batch(later())
	site.calls.clear()
	m.rename_batch(later())
	assert not any(c[0] == "rename" and c[2] == "PRJ-00179" for c in site.calls)
	assert len(site.errors) == 1


def test_the_next_rename_clears_the_cache_but_spares_the_waits(env):
	"""rename_doc ends with frappe.clear_cache(). The failure wait and the Drive pause live under
	persistent_cache_keys, so the jobs renamed after a failure do not wipe them."""
	site, m = env
	prod_like(site)
	site.fail_rename.add(("Project", "PRJ-00179"))
	site.cache["dynamic_link_map::Project"] = ["x"]
	site.cache[m.DRIVE_PAUSE_KEY] = 1
	m.rename_batch(later())
	assert "SRV-00786" in site.projects, "renamed after the failure, so its cache clear came later"
	assert "dynamic_link_map::Project" not in site.cache, "the stub clears the cache as Frappe does"
	assert site.cache[m.FAILED_KEY] == ["PRJ-00179"]
	assert site.ttls[m.FAILED_KEY] == m.RETRY_AFTER, "a spared key still expires"
	assert site.cache[m.DRIVE_PAUSE_KEY] == 1


def test_every_key_the_renamer_keeps_is_spared(env):
	_site, m = env
	patterns = persistent_cache_keys()
	assert "job_number_rename:*" in patterns
	source = (APP / "project_enhancements" / "job_number_rename.py").read_text(encoding="utf-8")
	keys = re.findall(r'^[A-Z_]+_KEY = "([^"]+)"', source, re.M)
	assert sorted(keys) == sorted([m.FAILED_KEY, m.DRIVE_PAUSE_KEY, m.FOLDERS_DONE_KEY])
	for key in keys:
		assert any(fnmatch(key, pattern) for pattern in patterns), key


def test_a_visit_name_already_taken_stops_the_job_before_anything_moves(env):
	site, m = env
	prod_like(site)
	site.visits["SRV-00179-2026-V001"] = {"project": "SRV-00999"}
	site.commit()
	m.rename_batch(later())
	assert "PRJ-00179" in site.projects
	assert not any(c[0] == "rename" and c[2] == "PRJ-00179" for c in site.calls)


def test_the_drive_link_suggestions_follow_the_job(env):
	"""Drive Link Candidate names the record in a Data field, which rename_doc does not follow."""
	site, m = env
	prod_like(site)
	site.link_candidates.extend(
		[
			{"reference_doctype": "Project", "reference_name": "PRJ-00179"},
			{"reference_doctype": "Customer", "reference_name": "PRJ-00179"},
			{"reference_doctype": "Project", "reference_name": "PRJ-00566"},
		]
	)
	site.commit()
	m.rename_batch(later())
	assert [r["reference_name"] for r in site.link_candidates] == ["SRV-00179", "PRJ-00179", "PRJ-00566"]


def test_a_rolled_back_job_keeps_its_suggestions(env):
	site, m = env
	prod_like(site)
	site.link_candidates.append({"reference_doctype": "Project", "reference_name": "PRJ-00179"})
	site.commit()
	site.fail_rename.add(("Sapphire Maintenance Record", "PRJ-00179-2026-V002"))
	m.rename_batch(later())
	assert site.link_candidates[0]["reference_name"] == "PRJ-00179"


def test_the_batch_cap_and_the_deadline(env):
	site, m = env
	prod_like(site)
	assert len(m.rename_batch(later(), limit=2)) == 2
	assert m.rename_batch(time.monotonic() - 1) == [], "past the deadline nothing is renamed"


def test_without_the_column_the_rename_still_runs(env):
	"""A site migrating to v1.899.0 runs code before custom_former_name exists."""
	site, m = env
	prod_like(site)
	site.columns = False
	assert m.rename_batch(later())
	assert "custom_former_name" not in site.projects["SRV-00179"]


# ---------------------------------------------------------------------- the switch and the entry points


def test_nothing_happens_while_the_switch_is_off(env):
	site, m = env
	prod_like(site)
	m.run_scheduled()
	assert site.calls == [] and "PRJ-00179" in site.projects


@pytest.mark.parametrize("switch", [None, "", RuntimeError("no such field")])
def test_a_missing_or_unreadable_switch_is_off(env, switch):
	site, m = env
	prod_like(site)
	site.switch = switch
	assert m.is_enabled() is False
	m.run_scheduled()
	assert site.calls == []


def test_switched_on_it_renames_jobs_and_folders(env):
	site, m = env
	prod_like(site)
	site.switch = 1
	m.run_scheduled()
	assert "SRV-00786" in site.projects
	assert site.folders["F179"]["name"] == "SRV-00179 - Fountain Repair"


@pytest.mark.parametrize(
	"hour, inside",
	[
		(19, True),
		(21, True),
		(23, True),
		(0, True),
		(4, True),
		(5, False),
		(8, False),
		(12, False),
		(18, False),
	],
)
def test_the_window_is_the_evening_and_the_night(env, hour, inside):
	_site, m = env
	assert m.WINDOW == (19, 5), "19:00 to 05:00, site time"
	assert m.in_window(hour) is inside


def test_a_window_that_does_not_wrap_midnight(env):
	_site, m = env
	assert [hour for hour in range(24) if m.in_window(hour, (9, 17))] == list(range(9, 17))


def test_nothing_happens_in_the_working_day_even_switched_on(env):
	"""Each rename clears the whole site cache: e-sign emailed codes, the time-off lock, link maps."""
	site, m = env
	prod_like(site)
	site.switch = 1
	site.now = datetime(2026, 12, 11, 14, 30)
	m.run_scheduled()
	assert site.calls == [] and "PRJ-00179" in site.projects
	site.now = datetime(2026, 12, 11, 4, 59)
	m.run_scheduled()
	assert "SRV-00179" in site.projects


def test_the_scheduler_never_raises(env):
	site, m = env
	prod_like(site)
	site.switch = 1
	m.run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
	m.run_scheduled()
	assert site.errors and site.calls[-1] == ("rollback",)


def test_a_second_run_waits_for_the_lock(env):
	site, m = env
	prod_like(site)
	site.lock_free = False
	assert m.run() == {"busy": True}
	assert site.renames() == []


def test_status_lists_what_is_left(env):
	site, m = env
	prod_like(site)
	before = m.status()
	assert before["to_rename"] == 4 and before["clashes"] == ["PRJ-00101"] and before["renamed"] == 0
	m.run(drive_budget=0)
	after = m.status()
	assert after["to_rename"] == 0 and after["renamed"] == 4 and after["folders_to_rename"] == 1


# ---------------------------------------------------------------------- Drive folders


def test_a_folder_is_renamed_only_from_its_old_number(env):
	site, m = env
	prod_like(site)
	site.project("SRV-00777", "Service", custom_former_name="PRJ-00777", custom_drive_folder_id="F777")
	site.folders["F777"] = {"id": "F777", "name": "Smith Residence", "trashed": False}
	site.project("SRV-00778", "Service", custom_former_name="PRJ-00778", custom_drive_folder_id="F778")
	site.folders["F778"] = {"id": "F778", "name": "PRJ-00778 - Gone", "trashed": True}
	m.rename_batch(later())
	outcomes = m.rename_folders(later())
	assert outcomes == {"renamed": 1, "kept": 1, "gone": 1}
	assert site.folder_renames == [("F179", "SRV-00179 - Fountain Repair")]
	logs = {log["reference_name"]: log for log in site.drive_logs}
	assert logs["SRV-00179"]["status"] == "Success" and logs["SRV-00179"]["action"] == "Rename Folder"
	assert logs["SRV-00179"]["payload"] == {"from": "PRJ-00179 - Fountain Repair"}
	assert logs["SRV-00777"]["status"] == "Skipped" and logs["SRV-00778"]["status"] == "Skipped"
	assert m.pending_folders() == [], "Success and Skipped are both done"


@pytest.mark.parametrize(
	"current, former, new, target",
	[
		(
			"PRJ-121 Water Feature Repair",
			"PRJ-00121",
			"SRV-00121",
			"SRV-00121 Water Feature Repair",
		),
		("PRJ-00179 - Fountain Repair", "PRJ-00179", "SRV-00179", "SRV-00179 - Fountain Repair"),
		("PRJ-0121 Lobby", "PRJ-00121", "SRV-00121", "SRV-00121 Lobby"),
		(
			"PRJ-214 Spray Ring Fountain Rental",
			"PRJ-00214",
			"EVT-00214",
			"EVT-00214 Spray Ring Fountain Rental",
		),
		("PRJ-121-2025 Spring Start-Up", "PRJ-00121", "SRV-00121", "SRV-00121-2025 Spring Start-Up"),
		("PRJ-121", "PRJ-00121", "SRV-00121", "SRV-00121"),
	],
)
def test_a_folder_with_the_jobs_own_number_short_or_full_is_renamed(env, current, former, new, target):
	"""Only the leading number changes, to the full new name; the rest stays as somebody typed it."""
	_site, m = env
	assert m.folder_target(current, former, new) == (target, None)


@pytest.mark.parametrize(
	"current, why",
	[
		("PRJ-125 Courtyard Water Level", "KEPT_OTHER_JOB"),
		("PRJ-1210 Other Job", "KEPT_OTHER_JOB"),
		("PRJ-12 Other Job", "KEPT_OTHER_JOB"),
		("SRV-00125 Courtyard Water Level", "KEPT_OTHER_JOB"),
		("OPP000103 Controller Updates", "KEPT_DEAL"),
		("CRM-OPP-2026-00112 - Smith Residence", "KEPT_DEAL"),
		("Lobby Fountain Repair", "KEPT_NO_NUMBER"),
		("Smith Residence - PRJ-121", "KEPT_NO_NUMBER"),
		("", "KEPT_NO_NUMBER"),
		("SRV-00121 Water Feature Repair", "KEPT_ALREADY"),
	],
)
def test_a_folder_that_is_not_this_jobs_keeps_its_name_and_says_why(env, current, why):
	_site, m = env
	assert m.folder_target(current, "PRJ-00121", "SRV-00121") == (None, getattr(m, why))


def test_a_short_number_folder_is_renamed(env):
	site, m = env
	prod_like(site)
	site.folders["F179"]["name"] = "PRJ-179 Fountain Repair"
	m.rename_batch(later())
	assert m.rename_folders(later()) == {"renamed": 1}
	assert site.folder_renames == [("F179", "SRV-00179 Fountain Repair")]
	assert site.drive_logs[-1]["payload"] == {"from": "PRJ-179 Fountain Repair"}


def test_a_folder_shared_with_another_job_is_renamed_once_by_its_own_job(env):
	"""SRV-00132 links SRV-00125's folder: the folder takes SRV-00125's new name, and only that."""
	site, m = env
	for number in ("125", "132"):
		site.project(
			"SRV-00" + number, "Service", custom_former_name="PRJ-00" + number, custom_drive_folder_id="F125"
		)
	site.folders["F125"] = {"id": "F125", "name": "PRJ-125 Courtyard Water Level", "trashed": False}
	assert m.rename_folders(later()) == {"renamed": 1, "kept": 1}
	assert site.folder_renames == [("F125", "SRV-00125 Courtyard Water Level")]
	logs = {log["reference_name"]: log for log in site.drive_logs}
	assert logs["SRV-00132"]["status"] == "Skipped"
	assert logs["SRV-00132"]["error"] == m.KEPT_OTHER_JOB


def _skipped_by_v1_899(site, m, name, folder_id, folder_name):
	"""A renamed job whose folder v1.899.0 left alone: the log row it wrote, and its settled cache."""
	site.project(name, "Service", custom_former_name="PRJ-" + name[4:], custom_drive_folder_id=folder_id)
	site.folders[folder_id] = {"id": folder_id, "name": folder_name, "trashed": False}
	site.drive_logs.append(
		{
			"creation": "2026-12-10 19:05:18",
			"action": m.DRIVE_ACTION,
			"status": "Skipped",
			"reference_doctype": "Project",
			"reference_name": name,
			"file_name": folder_name,
			"drive_file_id": folder_id,
			"error": m.RETIRED_SKIP,
		}
	)
	site.cache["job_number_rename:folders_done"] = [name]


def test_a_folder_v1_899_left_alone_is_tried_again_until_it_has_its_own_row(env):
	site, m = env
	_skipped_by_v1_899(site, m, "SRV-00121", "F121", "PRJ-121 Water Feature Repair")
	_skipped_by_v1_899(site, m, "SRV-00103", "F103", "Lobby Fountain Repair")
	assert m.pending_folders() == [
		("SRV-00103", "PRJ-00103", "F103"),
		("SRV-00121", "PRJ-00121", "F121"),
	], "neither the retired reason nor v1.899.0's cache key settles a folder"
	assert m.rename_folders(later()) == {"renamed": 1, "kept": 1}
	assert site.folder_renames == [("F121", "SRV-00121 Water Feature Repair")]
	assert [log["error"] for log in site.drive_logs if log["reference_name"] == "SRV-00103"] == [
		m.RETIRED_SKIP,
		m.KEPT_NO_NUMBER,
	]
	assert m.pending_folders() == [], "each now has a row of its own"
	site.cache.clear()
	assert m.pending_folders() == [] and m.rename_folders(later()) == {}, "safe to run again after a deploy"
	assert len(site.folder_renames) == 1


def test_nothing_writes_the_retired_reason_any_more(env):
	site, m = env
	prod_like(site)
	for number, folder_name in (
		("777", "Smith Residence"),
		("778", "OPP000049 Pillar Rental"),
		("779", "PRJ-125 x"),
	):
		site.project(
			"SRV-00" + number,
			"Service",
			custom_former_name="PRJ-00" + number,
			custom_drive_folder_id="F" + number,
		)
		site.folders["F" + number] = {"id": "F" + number, "name": folder_name, "trashed": False}
	m.rename_batch(later())
	assert m.rename_folders(later()) == {"renamed": 1, "kept": 3}
	assert m.RETIRED_SKIP not in [log.get("error") for log in site.drive_logs]


def test_a_drive_error_is_tried_three_times_then_left(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	site.folders["F179"] = HttpError("403 insufficient permissions")
	for _attempt in range(4):
		m.rename_folders(later())
	failed = [log for log in site.drive_logs if log["status"] == "Failed"]
	assert len(failed) == m.DRIVE_ATTEMPTS == 3


def test_no_connection_pauses_drive_for_an_hour(env):
	"""The TEST site has no way out: one attempt an hour, not one per folder per run."""
	site, m = env
	prod_like(site)
	site.project("SRV-00777", "Service", custom_former_name="PRJ-00777", custom_drive_folder_id="F777")
	m.rename_batch(later())
	site.drive_down = True
	assert m.rename_folders(later()) == {}
	assert site.cache.get(m.DRIVE_PAUSE_KEY) == 1
	assert len(site.errors) == 1 and site.drive_logs == []
	site.drive_down = False
	assert m.rename_folders(later()) == {}, "paused"


def test_no_drive_set_up_means_no_drive_work(env):
	site, m = env
	prod_like(site)
	site.drive_configured = False
	m.rename_batch(later())
	assert m.rename_folders(later()) == {}
	assert site.folder_renames == [] and site.errors == []


def test_a_folder_marked_missing_is_left_out(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	site.projects["SRV-00179"]["custom_drive_folder_missing"] = 1
	assert m.pending_folders() == []


def test_once_every_folder_is_settled_the_log_is_not_read(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	assert m.rename_folders(later()) == {"renamed": 1}
	assert m.pending_folders() == []
	scans = site.log_scans
	assert m.pending_folders() == [] and m.rename_folders(later()) == {}
	assert site.log_scans == scans, "nothing left, so no scan of the Drive Sync Log"
	assert site.ttls[m.FOLDERS_DONE_KEY] == m.FOLDERS_DONE_TTL, "a spared key still expires"
	site.project("SRV-00790", "Service", custom_former_name="PRJ-00790", custom_drive_folder_id="F790")
	assert m.pending_folders() == [("SRV-00790", "PRJ-00790", "F790")]
	assert site.log_scans == scans + 1, "a newly renamed job is read for"
	site.cache.clear()
	m.pending_folders()
	assert site.log_scans == scans + 2, "after a deploy flushes the cache, one scan writes it again"


# ---------------------------------------------------------------------- the old number still finds things


def _visit_names(site):
	path = APP / "sapphire_maintenance" / "visit_names.py"
	spec = importlib.util.spec_from_file_location("visit_names_under_test", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_a_visit_opens_by_the_number_it_had_under_the_old_job_number(env):
	site, m = env
	prod_like(site)
	m.rename_batch(later())
	names = _visit_names(site)
	assert names.current_visit_name("SRV-00179-2026-V001") == "SRV-00179-2026-V001"
	assert names.current_visit_name("PRJ-00179-2026-V001") == "SRV-00179-2026-V001"
	assert names.current_visit_name("4lvpg04h6h") == "SRV-00179-2026-V001", "the v1.610.0 names still work"
	assert names.current_visit_name("PRJ-00179-2026-V009") is None
	assert names.current_visit_name("PRJ-00566-2026-V001") is None, "a job that was never renamed"
	assert names.current_visit_name("") is None
	site.columns = RuntimeError("table missing")
	assert names.current_visit_name("PRJ-00179-2026-V001") is None, "never raises"


# ---------------------------------------------------------------------- the counters at deploy


def _patch():
	sys.modules.pop(PATCH, None)
	module = importlib.import_module(PATCH)
	module.frappe = sys.modules["frappe"]
	return module


def test_the_patch_moves_the_counters_and_renames_nothing(env, capsys):
	site, m = env
	prod_like(site)
	patch = _patch()
	patch.execute()
	assert site.rules["SRV-"]["counter"] == 787 and site.rules["EVT-"]["counter"] == 787
	assert site.rules["PRJ-"]["counter"] == 787
	assert site.calls[-1] == ("commit",)
	assert site.renames() == [] and "PRJ-00179" in site.projects, "renaming waits for the switch"
	out = capsys.readouterr().out
	assert "SRV- counter 101 -> 787" in out and "EVT- counter 1 -> 787" in out
	site.calls.clear()
	patch.execute()
	assert not any(c[0] == "counter" for c in site.calls), "safe twice"


def test_the_patch_never_raises(env):
	"""A patch that raises aborts bench migrate, which is the deploy."""
	site, m = env
	prod_like(site)
	patch = _patch()
	m.candidates = lambda: (_ for _ in ()).throw(RuntimeError("no such column"))
	patch.execute()
	assert site.calls[-1] == ("rollback",)
	assert [title for title, _message in site.errors] == ["move_job_rename_counters"]
	assert site.rules["SRV-"]["counter"] == 101


def test_the_patch_runs_after_model_sync():
	entries = [line.strip() for line in (APP / "patches.txt").read_text(encoding="utf-8").splitlines()]
	assert entries.count(PATCH) == 1
	section = [entry for entry in entries[: entries.index(PATCH)] if entry.startswith("[")][-1]
	assert section == "[post_model_sync]"


# ---------------------------------------------------------------------- fixtures and wiring


def _fixture(name):
	return json.loads((APP / "fixtures" / name).read_text(encoding="utf-8"))


def test_the_previous_number_field_is_searchable_and_read_only():
	fields = {r["name"]: r for r in _fixture("custom_field.json")}
	former = fields["Project-custom_former_name"]
	assert (former["dt"], former["fieldname"], former["fieldtype"]) == (
		"Project",
		"custom_former_name",
		"Data",
	)
	assert former["read_only"] == 1 and former["no_copy"] == 1, "a Duplicate must not inherit it"
	assert former["in_global_search"] == 1 and former["search_index"] == 1
	assert former["insert_after"] in {r["fieldname"] for r in fields.values() if r["dt"] == "Project"}
	setters = {r["name"]: r for r in _fixture("property_setter.json")}
	search_fields = [f.strip() for f in setters["Project-main-search_fields"]["value"].split(",")]
	assert "custom_former_name" in search_fields, "the Project link search finds the old number"


def test_the_switch_is_off_by_default():
	fields = {r["name"]: r for r in _fixture("custom_field.json")}
	switch = fields["Projects Settings-custom_rename_old_job_numbers"]
	assert (switch["dt"], switch["fieldtype"]) == ("Projects Settings", "Check")
	assert switch["default"] == "0"
	section = fields["Projects Settings-custom_job_numbers_section"]
	assert switch["insert_after"] == section["fieldname"]
	assert section["insert_after"] == "fetch_timesheet_in_sales_invoice", "ERPNext's last field on the form"


def test_the_drive_log_accepts_the_action():
	meta = json.loads(
		(APP / "google_drive" / "doctype" / "drive_sync_log" / "drive_sync_log.json").read_text(
			encoding="utf-8"
		)
	)
	action = next(f for f in meta["fields"] if f["fieldname"] == "action")
	assert "Rename Folder" in action["options"].split("\n")


def test_it_runs_every_five_minutes_on_its_own_key():
	source = (APP / "hooks.py").read_text(encoding="utf-8")
	tree = ast.parse(source)
	events = next(
		ast.literal_eval(node.value)
		for node in tree.body
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "scheduler_events"
	)
	assert events["cron"]["3-59/5 * * * *"] == [MODULE + ".run_scheduled"]
	assert source.count('"3-59/5 * * * *"') == 1, "a repeated cron key silently replaces the first"
	everywhere = [key for key, methods in events["cron"].items() if MODULE + ".run_scheduled" in methods]
	assert everywhere == ["3-59/5 * * * *"]
	assert events["cron"]["*/5 * * * *"] == [
		"erpnext_enhancements.travel_management.change_alerts.send_due_change_alerts"
	], "the trip alerts' key is untouched"
