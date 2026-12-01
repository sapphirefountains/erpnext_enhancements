"""Bench-free tests for the daily disk-space check (utils/disk_space.py).

The measuring and judging are standard library only and take their ``statvfs`` and ``stat`` as
arguments, so most of this runs with fakes and no stub. :func:`check_disk_space` imports frappe
lazily; its tests put a minimal stub in ``sys.modules`` for the duration of the test and take it
out again, so nothing leaks into another suite sharing the process.

The numbers are production's, measured 2026-11-30: a 49 GiB boot disk with 9.7 GiB free that holds
the bench, and a 196 GiB data disk with about 165 GiB free that holds MariaDB and the site.

Run: python -m unittest erpnext_enhancements.tests.test_disk_space -v
"""

import ast
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements.utils import disk_space

MODULE_PATH = REPO_ROOT / "erpnext_enhancements" / "utils" / "disk_space.py"
HOOKS = REPO_ROOT / "erpnext_enhancements" / "hooks.py"
RUNBOOK = REPO_ROOT / "infra" / "README.md"
INFRA = REPO_ROOT / "infra"
OPS_AGENT_CONFIG = INFRA / "configs" / "ops-agent.yaml"
STARTUP_SCRIPT = INFRA / "configs" / "startup_script.sh"

GIB = 1024**3
BLOCK = 4096

BOOT = 1
DATA = 2


def _vfs(total_gib, free_gib, inodes=3_000_000, free_inodes=2_000_000):
	return types.SimpleNamespace(
		f_frsize=BLOCK,
		f_blocks=int(total_gib * GIB / BLOCK),
		f_bavail=int(free_gib * GIB / BLOCK),
		f_files=inodes,
		f_favail=free_inodes,
	)


class FakeDisks:
	"""Two filesystems, mounted by path prefix, like production."""

	def __init__(self, boot=(49.0, 9.7), data=(196.0, 165.0), boot_inodes=None, missing=(), unreadable=()):
		self.mounts = {"/data": (DATA, _vfs(*data)), "/": (BOOT, _vfs(*boot, *(boot_inodes or ())))}
		self.missing = set(missing)
		self.unreadable = set(unreadable)

	def _mount(self, path):
		if path in self.unreadable:
			raise PermissionError(path)
		if path in self.missing:
			raise FileNotFoundError(path)
		for prefix in ("/data", "/"):
			if prefix in self.mounts and (path == prefix or path.startswith(prefix.rstrip("/") + "/")):
				return self.mounts[prefix]
		raise FileNotFoundError(path)

	def statvfs(self, path):
		return self._mount(path)[1]

	def stat(self, path):
		return types.SimpleNamespace(st_dev=self._mount(path)[0])

	def measure(self, path):
		return disk_space.measure(path, statvfs=self.statvfs, stat=self.stat)


PROD_WATCHED = [
	("the bench (code, virtualenv, assets, logs)", "/home/frappe/frappe-bench"),
	("the pre-migrate backups", "/home/frappe/frappe-bench/pre-migrate-backups"),
	("the site's files", "/data/frappe-sites/erp.example.com"),
	("the site's scheduled backups", "/data/frappe-sites/erp.example.com/private/backups"),
	("temporary files", "/tmp"),
	("MariaDB's data", "/data/mysql/"),
]


class MeasureTests(unittest.TestCase):
	def test_reads_df_avail_not_raw_free(self):
		disks = FakeDisks(boot=(49.0, 9.7))
		found = disks.measure("/home/frappe/frappe-bench")
		self.assertEqual(found["device"], BOOT)
		self.assertAlmostEqual(found["free_bytes"] / GIB, 9.7, places=2)
		self.assertAlmostEqual(found["total_bytes"] / GIB, 49.0, places=2)

	def test_missing_directory_is_measured_at_its_parent(self):
		# The pre-migrate backups directory does not exist before the first run; it still
		# lands on the boot disk, so it must be reported there.
		missing = "/home/frappe/frappe-bench/pre-migrate-backups"
		disks = FakeDisks(missing={missing})
		found = disks.measure(missing)
		self.assertEqual(found["device"], BOOT)
		self.assertEqual(found["path"], "/home/frappe/frappe-bench")

	def test_unreadable_path_is_none_not_a_crash(self):
		disks = FakeDisks(unreadable={"/data/mysql"})
		self.assertIsNone(disks.measure("/data/mysql"))


class GroupTests(unittest.TestCase):
	def test_production_layout_is_two_filesystems(self):
		disks = FakeDisks()
		groups = disk_space.group_by_filesystem(PROD_WATCHED, measure_fn=disks.measure)
		self.assertEqual([g["device"] for g in groups], [BOOT, DATA])
		self.assertEqual(
			groups[0]["labels"],
			["the bench (code, virtualenv, assets, logs)", "the pre-migrate backups", "temporary files"],
		)
		self.assertEqual(
			groups[1]["labels"], ["the site's files", "the site's scheduled backups", "MariaDB's data"]
		)

	def test_unmeasurable_paths_are_reported_not_dropped(self):
		disks = FakeDisks()
		watched = [*PROD_WATCHED, ("somewhere odd", "/nonexistent-root-thing")]
		disks.mounts.pop("/")  # nothing is mounted at / now, so the bench cannot be read either
		groups = disk_space.group_by_filesystem(watched, measure_fn=disks.measure)
		self.assertIsNone(groups[-1]["device"])
		self.assertIn("somewhere odd (/nonexistent-root-thing)", groups[-1]["unread"])

	def test_empty_paths_are_skipped(self):
		disks = FakeDisks()
		groups = disk_space.group_by_filesystem([("nothing", ""), ("none", None)], measure_fn=disks.measure)
		self.assertEqual(groups, [])


class JudgeTests(unittest.TestCase):
	def _groups(self, **kwargs):
		return disk_space.group_by_filesystem(PROD_WATCHED, measure_fn=FakeDisks(**kwargs).measure)

	def test_production_today_alerts_on_the_boot_disk_only(self):
		boot, data = self._groups()
		problem = disk_space.judge(boot)
		self.assertIsNotNone(problem)
		self.assertIn("9.7 GiB free of 49.0 GiB", problem)
		self.assertIn("at least 10.0 GiB", problem)
		self.assertIn("the pre-migrate backups", problem)
		self.assertIsNone(disk_space.judge(data))

	def test_a_grown_boot_disk_is_quiet(self):
		boot, _ = self._groups(boot=(98.0, 58.7))
		self.assertIsNone(disk_space.judge(boot))

	def test_the_larger_rule_wins(self):
		# 10% of 196 GiB is 19.6 GiB, more than the 10 GiB floor.
		self.assertAlmostEqual(disk_space.required_free_bytes(196 * GIB) / GIB, 19.6)
		# 10% of 49 GiB is 4.9 GiB, so the 10 GiB floor applies.
		self.assertAlmostEqual(disk_space.required_free_bytes(49 * GIB) / GIB, 10.0)
		_, data = self._groups(data=(196.0, 15.0))
		self.assertIn("at least 19.6 GiB", disk_space.judge(data))

	def test_inodes_alone_can_make_a_disk_low(self):
		boot, _ = self._groups(boot=(98.0, 50.0), boot_inodes=(3_000_000, 100_000))
		problem = disk_space.judge(boot)
		self.assertIsNotNone(problem)
		self.assertIn("inodes", problem)
		self.assertNotIn("GiB free of", problem)

	def test_thresholds_are_parameters(self):
		boot, _ = self._groups()
		self.assertIsNone(disk_space.judge(boot, min_free_gib=8, min_free_percent=10))

	def test_the_unread_entry_is_never_judged(self):
		self.assertIsNone(disk_space.judge({"device": None, "unread": ["x"]}))


class MessageTests(unittest.TestCase):
	def test_no_problems_no_message(self):
		self.assertIsNone(disk_space.alert_message("erp.example.com", []))

	def test_message_names_the_site_the_problem_and_the_runbook(self):
		message = disk_space.alert_message(
			"erp.example.com", ["The disk that holds X has 1 GiB free."], ["y (/z)"]
		)
		self.assertIn("erp.example.com", message)
		self.assertIn("  - The disk that holds X has 1 GiB free.", message)
		self.assertIn("Could not measure: y (/z).", message)
		self.assertIn("Runbook: disk space on the production VM", message)
		self.assertIn("twice the newest pre-migrate backup plus 5 GB", message)

	def test_title_is_one_line(self):
		# frappe v16's log_error swaps title and message when the title holds a newline.
		self.assertNotIn("\n", disk_space.ALERT_TITLE)
		self.assertLessEqual(len(disk_space.ALERT_TITLE), 140)

	def test_the_runbook_it_names_exists(self):
		self.assertIn("Runbook: disk space on the production VM", RUNBOOK.read_text(encoding="utf-8"))


class ConfTests(unittest.TestCase):
	def test_defaults_when_missing_or_bad(self):
		self.assertEqual(disk_space._conf_number({}, "k", 10.0, 0, 100), 10.0)
		self.assertEqual(disk_space._conf_number(None, "k", 10.0, 0, 100), 10.0)
		self.assertEqual(disk_space._conf_number({"k": "lots"}, "k", 10.0, 0, 100), 10.0)
		self.assertEqual(disk_space._conf_number({"k": 250}, "k", 10.0, 0, 100), 10.0)
		self.assertEqual(disk_space._conf_number({"k": -1}, "k", 10.0, 0, 100), 10.0)

	def test_a_valid_value_is_used(self):
		self.assertEqual(disk_space._conf_number({"k": "15"}, "k", 10.0, 0, 100), 15.0)
		self.assertEqual(disk_space._conf_number({"k": 0}, "k", 10.0, 0, 100), 0.0)


class _StubbedFrappe:
	"""Installs a minimal frappe in sys.modules for one test, then removes it."""

	def __init__(self, conf=None, datadir="/data/mysql/", sql_raises=False):
		self.conf = conf or {}
		self.datadir = datadir
		self.sql_raises = sql_raises
		self.logged = []

	def __enter__(self):
		self._saved = {k: sys.modules.get(k) for k in ("frappe", "frappe.utils")}
		frappe = types.ModuleType("frappe")
		utils = types.ModuleType("frappe.utils")

		def log_error(
			title=None, message=None, reference_doctype=None, reference_name=None, *, defer_insert=False
		):
			# v16 (frappe/utils/error.py): given a message, the two are swapped when -- and
			# only when -- `title` holds a newline. Records (row title, row body).
			if message and "\n" in title:
				title, message = message, title
			self.logged.append((title, message))

		def sql(query, *args, **kwargs):
			if self.sql_raises:
				raise RuntimeError("database gone")
			assert query.strip().lower() == "select @@datadir"
			return ((self.datadir,),)

		frappe.log_error = log_error
		frappe.conf = self.conf
		frappe.local = types.SimpleNamespace(site="erp.example.com")
		frappe.db = types.SimpleNamespace(sql=sql)
		frappe.get_site_path = lambda *parts: "/".join(("/data/frappe-sites/erp.example.com", *parts))
		utils.get_bench_path = lambda: "/home/frappe/frappe-bench"
		frappe.utils = utils
		sys.modules["frappe"] = frappe
		sys.modules["frappe.utils"] = utils
		return self

	def __exit__(self, *exc):
		for name, module in self._saved.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module
		return False


class FrappeSideTests(unittest.TestCase):
	def setUp(self):
		# The real filesystem calls are swapped for the fake disks for the duration of each test.
		self.disks = FakeDisks()
		real_measure = disk_space.measure

		def fake_measure(path):
			return real_measure(path, statvfs=self.disks.statvfs, stat=self.disks.stat)

		for patcher in (
			mock.patch.object(disk_space, "measure", fake_measure),
			mock.patch.object(disk_space.os.path, "realpath", lambda p: p),
			mock.patch.object(disk_space.os.path, "isdir", lambda p: p.startswith("/data/mysql")),
			mock.patch.object(disk_space.tempfile, "gettempdir", lambda: "/tmp"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_low_boot_disk_writes_one_error_log_row(self):
		with _StubbedFrappe() as stub:
			summary = disk_space.check_disk_space()
		self.assertEqual(len(stub.logged), 1)
		title, body = stub.logged[0]
		self.assertEqual(title, disk_space.ALERT_TITLE)
		self.assertIn("erp.example.com", body)
		self.assertIn("the bench (code, virtualenv, assets, logs)", body)
		self.assertNotIn("MariaDB's data", body)
		self.assertEqual([fs["low"] for fs in summary["filesystems"]], [True, False])
		self.assertIn("MariaDB's data", summary["filesystems"][1]["holds"])

	def test_healthy_disks_are_silent(self):
		self.disks = FakeDisks(boot=(98.0, 58.7))
		with _StubbedFrappe() as stub:
			disk_space.check_disk_space()
		self.assertEqual(stub.logged, [])

	def test_site_config_can_lower_the_threshold(self):
		with _StubbedFrappe(conf={"disk_space_alert_min_free_gib": 8}) as stub:
			disk_space.check_disk_space()
		self.assertEqual(stub.logged, [])

	def test_a_database_error_does_not_stop_the_check(self):
		with _StubbedFrappe(sql_raises=True) as stub:
			summary = disk_space.check_disk_space()
		self.assertEqual(len(stub.logged), 1)
		holds = [label for fs in summary["filesystems"] for label in fs["holds"]]
		self.assertNotIn("MariaDB's data", holds)

	def test_a_remote_datadir_is_not_measured(self):
		with _StubbedFrappe(datadir="/var/lib/mysql/") as stub:
			summary = disk_space.check_disk_space()
		holds = [label for fs in summary["filesystems"] for label in fs["holds"]]
		self.assertNotIn("MariaDB's data", holds)
		self.assertEqual(len(stub.logged), 1)


class OpsAgentTests(unittest.TestCase):
	"""The Ops Agent half of TASK-2026-03326: its config, the boot-time install, and the IAM grant.

	On production the agent was installed but its service account held no roles, so every write
	was refused and the refusals filled the boot disk's logs. The fix lives in three files that
	must agree, like the realip fix in test_client_ip.
	"""

	#: The file's every non-comment line. Only a metrics section: the agent merges this file with
	#: its built-in config, so a logging section here would replace Google's syslog and journald
	#: collection. The processor reuses the built-in ID, which the built-in default pipeline runs.
	EXPECTED_OPS_AGENT_LINES = [
		"metrics:",
		"  processors:",
		"    metrics_filter:",
		"      type: exclude_metrics",
		"      metrics_pattern:",
		"      - agent.googleapis.com/processes/*",
	]

	def test_config_excludes_process_metrics_and_nothing_else(self):
		# Standard library only: PyYAML is not installed in CI.
		lines = [
			line.rstrip()
			for line in OPS_AGENT_CONFIG.read_text(encoding="utf-8").splitlines()
			if line.strip() and not line.lstrip().startswith("#")
		]
		self.assertEqual(lines, self.EXPECTED_OPS_AGENT_LINES)

	def test_config_reads_as_yaml_with_pyyaml_too(self):
		"""A second opinion where PyYAML is installed (it is not in CI)."""
		try:
			import yaml
		except ImportError:
			self.skipTest("PyYAML is not installed")
		config = yaml.safe_load(OPS_AGENT_CONFIG.read_text(encoding="utf-8"))
		self.assertEqual(
			config,
			{
				"metrics": {
					"processors": {
						"metrics_filter": {
							"type": "exclude_metrics",
							"metrics_pattern": ["agent.googleapis.com/processes/*"],
						}
					}
				}
			},
		)

	def test_startup_script_installs_it_and_rolls_back(self):
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		self.assertIn(
			"OPSAGENT_SRC=/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/ops-agent.yaml",
			script,
		)
		self.assertIn("OPSAGENT_DST=/etc/google-cloud-ops-agent/config.yaml", script)
		block = script[script.index("OPSAGENT_SRC=") : script.index("# ── nginx server block")]
		# Only where the agent exists, only when the file differs, and back to the old copy if the
		# agent will not start with the new one.
		self.assertIn("[ -d /etc/google-cloud-ops-agent ]", block)
		self.assertIn('! cmp -s "$OPSAGENT_SRC" "$OPSAGENT_DST"', block)
		self.assertIn("systemctl restart google-cloud-ops-agent", block)
		self.assertIn('mv -f "$OPSAGENT_DST.bak" "$OPSAGENT_DST"', block)
		# A Terraform templatefile: a brace-style shell variable would be read as a template one.
		self.assertNotIn("${", block)

	def test_iam_grants_both_writer_roles_to_the_vm_account(self):
		iam = (INFRA / "iam.tf").read_text(encoding="utf-8")
		self.assertIn('resource "google_project_iam_member" "compute_vm_observability"', iam)
		self.assertIn('"roles/logging.logWriter"', iam)
		self.assertIn('"roles/monitoring.metricWriter"', iam)
		self.assertIn("module.compute_vm[each.value.vm].service_account_iam_email", iam)

	def test_prod_turns_the_grant_on_and_the_default_is_off(self):
		variables = (INFRA / "variables.tf").read_text(encoding="utf-8")
		start = variables.index('variable "grant_vm_observability_roles"')
		self.assertIn("default     = false", variables[start : variables.index("}", start)])
		prod = (INFRA / "prod.tfvars").read_text(encoding="utf-8")
		self.assertRegex(prod, r"(?m)^grant_vm_observability_roles\s*=\s*true\s*$")


class WiringTests(unittest.TestCase):
	def test_no_module_level_frappe_import(self):
		# The measuring and judging must stay importable with no bench; the frappe reads are lazy.
		tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
		for node in tree.body:
			if isinstance(node, ast.Import):
				self.assertNotIn("frappe", [a.name.split(".")[0] for a in node.names])
			if isinstance(node, ast.ImportFrom):
				self.assertNotEqual((node.module or "").split(".")[0], "frappe")

	def test_daily_check_is_scheduled(self):
		self.assertIn(
			'"erpnext_enhancements.utils.disk_space.check_disk_space"',
			HOOKS.read_text(encoding="utf-8"),
		)
		self.assertTrue(callable(disk_space.check_disk_space))


if __name__ == "__main__":
	unittest.main()
