"""Bench-free tests for the client-IP derivation guard (utils/client_ip.py).

The classifier is standard library only, so most of this runs with no stub. The
two database-reading functions import frappe lazily; their tests put a minimal
stub in ``sys.modules`` for the duration of the test and take it out again, so
nothing leaks into another suite sharing the process.

Also pins the three things that have to agree for the fix to hold, and that live
in three different places:

* the nginx file that does the work (infra/configs/nginx-realip.conf),
* the startup script that installs it on every boot, and which Terraform renders
  through ``templatefile`` -- so a stray ``${...}`` breaks the whole VM config,
* the address list this module classifies against.

And the copy on the VM (v1.872.0): the startup script's install block is run for real
against a scratch nginx, reproducing the rollback TEST's first boot showed on
2026-12-01, and the daily check that compares the VM's copy with the repo's is run
against what that leaves behind. The nginx tests need an nginx binary; CI installs one
and sets REQUIRE_NGINX=1, so there they fail instead of skipping.

Run: python -m unittest erpnext_enhancements.tests.test_client_ip -v
"""

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements.utils import client_ip

MODULE_PATH = REPO_ROOT / "erpnext_enhancements" / "utils" / "client_ip.py"
REALIP_CONF = REPO_ROOT / "infra" / "configs" / "nginx-realip.conf"
STARTUP_SCRIPT = REPO_ROOT / "infra" / "configs" / "startup_script.sh"
HOOKS = REPO_ROOT / "erpnext_enhancements" / "hooks.py"
RUNBOOK = REPO_ROOT / "infra" / "docs" / "nginx-realip.md"
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"

#: The only template variables compute.tf passes to startup_script.sh.
TEMPLATE_VARS = {"packages", "deploy_user", "deploy_user_sudo_command", "bench_hold_fail_closed"}


def _directives(text):
	"""nginx directives as (name, args) pairs, comments stripped."""
	out = []
	for line in text.splitlines():
		line = line.split("#", 1)[0].strip()
		if not line:
			continue
		assert line.endswith(";"), f"unterminated nginx directive: {line!r}"
		name, _, args = line[:-1].partition(" ")
		out.append((name, args.strip()))
	return out


class ClassifyTests(unittest.TestCase):
	def test_google_front_end_ranges(self):
		self.assertEqual(client_ip.classify("35.191.12.34"), "gclb_proxy")
		self.assertEqual(client_ip.classify("35.191.255.255"), "gclb_proxy")
		self.assertEqual(client_ip.classify("130.211.0.1"), "gclb_proxy")
		self.assertEqual(client_ip.classify("130.211.3.254"), "gclb_proxy")

	def test_just_outside_the_front_end_ranges_is_a_client(self):
		# 130.211.0.0/22 ends at .3.255 -- a /16 guess would misfile these.
		self.assertEqual(client_ip.classify("130.211.4.1"), "public")
		self.assertEqual(client_ip.classify("35.192.0.1"), "public")

	def test_forwarding_rule_addresses(self):
		for address in client_ip.LB_FRONTEND_ADDRESSES:
			self.assertEqual(client_ip.classify(address), "load_balancer", address)

	def test_ipv4_mapped_ipv6_is_unwrapped(self):
		self.assertEqual(client_ip.classify("::ffff:35.191.1.1"), "gclb_proxy")
		self.assertEqual(client_ip.classify("::ffff:136.68.113.208"), "load_balancer")

	def test_ordinary_clients(self):
		self.assertEqual(client_ip.classify("216.162.1.2"), "public")
		self.assertEqual(client_ip.classify(" 8.8.8.8 "), "public")
		self.assertEqual(client_ip.classify("2001:4860:4860::8888"), "public")

	def test_loopback_and_private(self):
		# 127.0.0.1 is what a bench-local caller (a job, the MCP sandbox) records.
		self.assertEqual(client_ip.classify("127.0.0.1"), "loopback")
		self.assertEqual(client_ip.classify("::1"), "loopback")
		self.assertEqual(client_ip.classify("10.150.0.2"), "private")
		self.assertEqual(client_ip.classify("192.168.1.10"), "private")

	def test_missing_and_invalid(self):
		self.assertEqual(client_ip.classify(None), "missing")
		self.assertEqual(client_ip.classify(""), "missing")
		self.assertEqual(client_ip.classify("   "), "missing")
		self.assertEqual(client_ip.classify(12345), "missing")
		self.assertEqual(client_ip.classify("not-an-ip"), "invalid")
		# A whole header where one address belongs is a bug of its own, not a client.
		self.assertEqual(client_ip.classify("203.0.113.9, 35.191.1.1"), "invalid")

	def test_every_result_is_a_declared_category(self):
		for value in ("35.191.0.1", "136.68.113.208", "1.1.1.1", "10.0.0.1", "127.0.0.1", "", "x"):
			self.assertIn(client_ip.classify(value), client_ip.CATEGORIES)


class SummaryAndVerdictTests(unittest.TestCase):
	def test_summary_counts(self):
		summary = client_ip.summarize(["35.191.1.1", "136.68.113.208", "216.162.1.2", "216.162.1.2", None])
		self.assertEqual(summary["total"], 5)
		self.assertEqual(summary["proxy"], 2)
		self.assertEqual(summary["counts"]["public"], 2)
		self.assertEqual(summary["counts"]["missing"], 1)

	def test_a_working_chain_is_silent(self):
		self.assertIsNone(client_ip.regression_message(client_ip.summarize(["216.162.1.2", "71.1.2.3"])))

	def test_no_logins_is_not_evidence(self):
		self.assertIsNone(client_ip.regression_message(client_ip.summarize([])))

	def test_one_proxy_address_is_enough(self):
		message = client_ip.regression_message(client_ip.summarize(["216.162.1.2"] * 9 + ["35.191.7.7"]))
		self.assertIsNotNone(message)
		self.assertIn("1 of 10 logins", message)
		# The operator needs the file, the command and the audit, not just the symptom.
		self.assertIn("00-realip.conf", message)
		self.assertIn("infra/configs/nginx-realip.conf", message)
		self.assertIn("audit_login_ips", message)

	def test_load_balancer_collapse_is_reported_too(self):
		# The failure where the front-end ranges are trusted but the forwarding-rule
		# address is not: nginx stops on the load balancer and records it for everybody.
		message = client_ip.regression_message(client_ip.summarize(["136.68.113.208"] * 4))
		self.assertIn("0 front-end, 4 forwarding-rule", message)


class InfraAgreementTests(unittest.TestCase):
	"""The nginx file does the work; this module only watches for it failing. If
	the two lists drift, the guard either cries wolf or misses the regression."""

	def setUp(self):
		self.directives = _directives(REALIP_CONF.read_text(encoding="utf-8"))

	def test_trusted_set_matches_the_module(self):
		trusted = {args for name, args in self.directives if name == "set_real_ip_from"}
		expected = set(client_ip.GCLB_PROXY_NETWORKS) | set(client_ip.LB_FRONTEND_ADDRESSES)
		self.assertEqual(trusted, expected)

	def test_reads_forwarded_for_recursively(self):
		# Without recursion nginx takes the LAST entry -- the load balancer's own address.
		self.assertIn(("real_ip_header", "X-Forwarded-For"), self.directives)
		self.assertIn(("real_ip_recursive", "on"), self.directives)

	def test_nothing_but_realip_directives(self):
		# It is installed at http{} level into every server block; anything else in it
		# changes behaviour far from where anyone would look.
		allowed = {"set_real_ip_from", "real_ip_header", "real_ip_recursive"}
		self.assertEqual({name for name, _ in self.directives} - allowed, set())


class StartupScriptTests(unittest.TestCase):
	def setUp(self):
		self.script = STARTUP_SCRIPT.read_text(encoding="utf-8")

	def test_installs_the_repo_file_to_conf_d(self):
		self.assertIn("apps/erpnext_enhancements/infra/configs/nginx-realip.conf", self.script)
		self.assertIn("/etc/nginx/conf.d/00-realip.conf", self.script)
		self.assertTrue(REALIP_CONF.is_file())

	def test_install_is_tested_and_rolled_back(self):
		block = self.script[self.script.index("REALIP_SRC=") :]
		self.assertIn("nginx -t", block)
		self.assertIn("REALIP_DST.bak", block)

	def test_installs_before_nginx_is_reloaded(self):
		# The nginx block after it reloads nginx (and on a fresh VM first generates the
		# bench's server block); installing first means one reload picks up both. Until
		# v1.753.3 `bench setup production` did the reload, and only when it got that far.
		# The command itself, not a comment that names it.
		self.assertLess(self.script.index("REALIP_DST="), self.script.index("systemctl reload nginx"))
		self.assertLess(self.script.index("REALIP_DST="), self.script.index("bench setup nginx --yes"))

	def test_only_known_template_variables(self):
		# compute.tf renders this through templatefile(). Any other ${...} -- the
		# natural way to write a bash variable -- fails the render and with it the
		# VM's whole startup configuration.
		used = set(re.findall(r"\$\{([^}]*)\}", self.script))
		self.assertEqual(used - TEMPLATE_VARS, set())
		self.assertNotIn("%{", self.script)


class _StubbedFrappe:
	"""Installs a minimal frappe in sys.modules for one test, then removes it."""

	def __init__(self, rows):
		self.rows = rows
		self.logged = []
		self.filters = None

	def __enter__(self):
		self._saved = {k: sys.modules.get(k) for k in ("frappe", "frappe.utils")}
		frappe = types.ModuleType("frappe")
		utils = types.ModuleType("frappe.utils")

		def get_all(doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
			assert doctype == "Activity Log"
			self.filters = filters
			return [dict(r) for r in self.rows]

		frappe.get_all = get_all
		def log_error(title=None, message=None, reference_doctype=None, reference_name=None, *, defer_insert=False):
			# v16 (frappe/utils/error.py): given a message, the two are swapped when -- and
			# only when -- `title` holds a newline. Records (row title, row body).
			if message and "\n" in title:
				title, message = message, title
			self.logged.append((title, message))

		frappe.log_error = log_error
		utils.now_datetime = lambda: "NOW"
		utils.add_days = lambda value, days: f"{value}{days:+d}d"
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
	def test_daily_check_logs_a_regression(self):
		rows = [{"ip_address": "216.162.1.2"}, {"ip_address": "35.191.9.9"}]
		with _StubbedFrappe(rows) as stub:
			summary = client_ip.check_client_ip_derivation()
		self.assertEqual(summary["proxy"], 1)
		self.assertEqual(len(stub.logged), 1)
		self.assertEqual(stub.logged[0][0], client_ip.ALERT_TITLE)

	def test_daily_check_is_silent_when_healthy(self):
		with _StubbedFrappe([{"ip_address": "216.162.1.2"}]) as stub:
			client_ip.check_client_ip_derivation()
		self.assertEqual(stub.logged, [])

	def test_daily_check_reads_only_successful_logins_in_the_window(self):
		with _StubbedFrappe([]) as stub:
			client_ip.check_client_ip_derivation()
		self.assertEqual(stub.filters["operation"], "Login")
		self.assertEqual(stub.filters["status"], "Success")
		self.assertEqual(stub.filters["creation"], [">=", f"NOW-{client_ip.LOOKBACK_DAYS}d"])

	def test_audit_reports_before_and_after(self):
		rows = [
			{"creation": "2026-07-20 06:37:29", "ip_address": "35.191.1.1"},
			{"creation": "2026-08-02 18:28:37", "ip_address": "35.191.2.2"},
			{"creation": "2026-08-03 07:46:07", "ip_address": "216.162.1.2"},
			{"creation": "2026-09-01 09:00:00", "ip_address": "71.1.2.3"},
		]
		with _StubbedFrappe(rows):
			audit = client_ip.audit_login_ips()
		self.assertEqual(sorted(audit["by_month"]), ["2026-07", "2026-08", "2026-09"])
		self.assertEqual(audit["by_month"]["2026-08"]["proxy"], 1)
		self.assertEqual(audit["last_proxy_login"], "2026-08-02 18:28:37")
		self.assertEqual(audit["since_last_proxy_login"]["total"], 2)
		self.assertEqual(audit["since_last_proxy_login"]["proxy"], 0)


class WiringTests(unittest.TestCase):
	def test_no_module_level_frappe_import(self):
		# The classifier must stay importable with no bench; the frappe reads are lazy.
		tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
		for node in tree.body:
			if isinstance(node, ast.Import):
				self.assertNotIn("frappe", [a.name.split(".")[0] for a in node.names])
			if isinstance(node, ast.ImportFrom):
				self.assertNotEqual((node.module or "").split(".")[0], "frappe")

	def test_daily_check_is_scheduled(self):
		self.assertIn(
			'"erpnext_enhancements.utils.client_ip.check_client_ip_derivation"',
			HOOKS.read_text(encoding="utf-8"),
		)
		self.assertTrue(callable(client_ip.check_client_ip_derivation))


# ------------------------------------------------------------------ the VM's copy of the file

#: A hand-written copy like prod's: the realip lines as placed on 2026-08-03 (before TEST's
#: load-balancer address was added) plus the probe's log format. The format's text is made
#: up -- prod's is not in the repo -- but nginx only needs the name to resolve.
HAND_WRITTEN = (
	"# hand-written on the VM\n"
	"set_real_ip_from 35.191.0.0/16;\n"
	"set_real_ip_from 130.211.0.0/22;\n"
	"set_real_ip_from 136.68.113.208;\n"
	"real_ip_header X-Forwarded-For;\n"
	"real_ip_recursive on;\n"
	"log_format xffprobe '$remote_addr'\n"
	"\t' \"$http_x_forwarded_for\"';\n"
)

#: The probe as prod's frappe.conf has it: an access log in that format.
PROBE_LINE = "\taccess_log {logs}/xff-probe.log xffprobe;\n"

#: The line the startup script prints when it rolls the install back.
STARTUP_WARNING = '"[$(date)] WARNING: $REALIP_DST failed nginx -t; restoring the previous copy"'

REQUIRE_NGINX = os.environ.get("REQUIRE_NGINX") == "1"


def _nginx_binary():
	return shutil.which("nginx") or next((p for p in ("/usr/sbin/nginx",) if os.path.exists(p)), None)


def _need_nginx(testcase):
	if sys.platform.startswith("linux") and shutil.which("bash") and _nginx_binary():
		return
	if REQUIRE_NGINX:
		testcase.fail("nginx and bash are required here (REQUIRE_NGINX=1) but are not available")
	raise unittest.SkipTest("needs Linux with bash and an nginx binary")


class RealipFileComparisonTests(unittest.TestCase):
	def test_statements_ignore_comments_layout_and_line_breaks(self):
		self.assertEqual(
			client_ip.nginx_statements("a 1; # x\n\n  b   2\n   3 ;\n# c 4;\n"),
			["a 1", "b 2 3"],
		)

	def test_the_repo_file_matches_itself_in_any_order_and_with_other_comments(self):
		repo = REALIP_CONF.read_text(encoding="utf-8")
		reordered = "# installed by hand\n" + "".join(
			f"{s};\n" for s in reversed(client_ip.nginx_statements(repo))
		)
		diff = client_ip.compare_realip(reordered, repo)
		self.assertEqual(diff, {key: [] for key in diff})

	def test_a_hand_written_copy_like_prods(self):
		diff = client_ip.compare_realip(HAND_WRITTEN, REALIP_CONF.read_text(encoding="utf-8"))
		self.assertEqual(diff["untrusted_on_vm"], ["34.149.67.36"])
		self.assertEqual(diff["trusted_only_on_vm"], [])
		self.assertEqual(len(diff["only_on_vm"]), 1)
		self.assertTrue(diff["only_on_vm"][0].startswith("log_format xffprobe "))
		self.assertEqual(diff["only_in_repo"], [])

	def test_trusting_too_much_is_reported(self):
		repo = REALIP_CONF.read_text(encoding="utf-8")
		diff = client_ip.compare_realip(repo + "set_real_ip_from 0.0.0.0/0;\n", repo)
		self.assertEqual(diff["trusted_only_on_vm"], ["0.0.0.0/0"])

	def test_the_last_boots_rollback_and_nginxs_reason(self):
		log = (
			"[Mon] Startup script started\n"
			"nginx: the configuration file /etc/nginx/nginx.conf syntax is ok\n"
			"unrelated line\n"
			'nginx: [emerg] unknown log format "xffprobe" in /etc/nginx/conf.d/frappe.conf:12\n'
			"nginx: configuration file /etc/nginx/nginx.conf test failed\n"
			"[Mon] WARNING: /etc/nginx/conf.d/00-realip.conf failed nginx -t; restoring the previous copy\n"
			"[Mon] Startup script completed\n"
		)
		lines = client_ip.last_boot_rollback(log)
		emerg = 'nginx: [emerg] unknown log format "xffprobe" in /etc/nginx/conf.d/frappe.conf:12'
		self.assertIn(emerg, lines)
		self.assertIn(client_ip.ROLLBACK_MARKER, lines[-1])
		self.assertNotIn("unrelated line", lines)
		installed = "[Mon] Installed /etc/nginx/conf.d/00-realip.conf\n"
		self.assertEqual(client_ip.last_boot_rollback(installed), [])


class RealipInstallCheckTests(unittest.TestCase):
	"""check_realip_install against a scratch /etc/nginx, with frappe stubbed."""

	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root)
		self.conf_d = self.root / "etc" / "nginx" / "conf.d"
		self.conf_d.mkdir(parents=True)
		self.installed = self.conf_d / "00-realip.conf"
		self.log = self.root / "startup-script.log"
		self.log.write_text("[Mon] Startup script started\n")

	def check(self, **kwargs):
		args = {"installed": self.installed, "repo": REALIP_CONF, "startup_log": self.log, **kwargs}
		with _StubbedFrappe([]) as stub:
			result = client_ip.check_realip_install(**args)
		return result, stub.logged

	def test_a_copy_of_the_repo_file_is_silent(self):
		shutil.copyfile(REALIP_CONF, self.installed)
		result, logged = self.check()
		self.assertEqual(result["status"], "ok")
		self.assertEqual(logged, [])

	def test_prods_hand_written_copy_is_reported_with_the_reason(self):
		self.installed.write_text(HAND_WRITTEN)
		result, logged = self.check()
		self.assertEqual(result["status"], "differs")
		self.assertEqual(len(logged), 1)
		title, message = logged[0]
		self.assertEqual(title, client_ip.INSTALL_ALERT_TITLE)
		self.assertNotIn("\n", title)
		self.assertIn("34.149.67.36", message)
		self.assertIn("xffprobe", message)
		self.assertIn("puts this copy back on every boot", message)
		self.assertIn(client_ip.RUNBOOK, message)

	def test_the_status_by_hand_writes_nothing(self):
		# The runbook's by-hand command. The daily check would write an Error Log row, and those
		# reach their alert recipients.
		self.installed.write_text(HAND_WRITTEN)
		with _StubbedFrappe([]) as stub:
			result = client_ip.realip_install_status(
				installed=self.installed, repo=REALIP_CONF, startup_log=self.log
			)
		self.assertEqual(result["status"], "differs")
		self.assertEqual(result["untrusted_on_vm"], ["34.149.67.36"])
		self.assertEqual(stub.logged, [])

	def test_the_runbooks_by_hand_command_is_the_read_only_one(self):
		runbook = RUNBOOK.read_text(encoding="utf-8")
		self.assertIn("execute erpnext_enhancements.utils.client_ip.realip_install_status", runbook)
		self.assertNotIn("execute erpnext_enhancements.utils.client_ip.check_realip_install", runbook)

	def test_the_probe_explanation_only_when_a_log_format_differs(self):
		repo = REALIP_CONF.read_text(encoding="utf-8")
		self.installed.write_text(repo.replace("set_real_ip_from 34.149.67.36;", ""))
		_, logged = self.check()
		self.assertIn("34.149.67.36", logged[0][1])
		self.assertNotIn("xffprobe", logged[0][1])

	def test_a_missing_file_on_one_of_our_vms(self):
		result, logged = self.check()
		self.assertEqual(result["status"], "missing")
		self.assertIn("does not exist", logged[0][1])

	def test_an_unreadable_file(self):
		self.installed.mkdir()  # reading a directory fails on every platform
		result, logged = self.check()
		self.assertEqual(result["status"], "unreadable")
		self.assertEqual(len(logged), 1)

	def test_the_last_boots_reason_is_quoted(self):
		self.installed.write_text(HAND_WRITTEN)
		self.log.write_text(
			'nginx: [emerg] unknown log format "xffprobe" in /etc/nginx/conf.d/frappe.conf:12\n'
			"[Mon] WARNING: /etc/nginx/conf.d/00-realip.conf failed nginx -t; restoring the previous copy\n"
		)
		result, logged = self.check()
		self.assertEqual(len(result["last_boot"]), 2)
		self.assertIn("unknown log format", logged[0][1])

	def test_not_an_nginx_host(self):
		result, logged = self.check(installed=self.root / "nowhere" / "conf.d" / "00-realip.conf")
		self.assertEqual(result["status"], "skipped")
		self.assertEqual(logged, [])

	def test_nginx_without_our_startup_script_is_skipped(self):
		# A developer's machine with nginx installed: no realip file, no startup log.
		self.log.unlink()
		result, logged = self.check()
		self.assertEqual(result["status"], "skipped")
		self.assertEqual(logged, [])

	def test_no_repo_file_in_this_checkout(self):
		result, logged = self.check(repo=self.root / "absent.conf")
		self.assertEqual(result["status"], "skipped")
		self.assertEqual(logged, [])

	def test_defaults_point_at_the_vm_and_the_checkout(self):
		self.assertEqual(client_ip._repo_realip_conf(), REALIP_CONF)
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		self.assertIn(f"REALIP_DST={client_ip.INSTALLED_REALIP_CONF}\n", script)
		self.assertIn(f"exec > {client_ip.STARTUP_LOG} 2>&1", script)

	def test_the_marker_is_what_the_startup_script_prints(self):
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		self.assertIn(STARTUP_WARNING, script)
		printed = STARTUP_WARNING.replace("$REALIP_DST", client_ip.INSTALLED_REALIP_CONF)
		self.assertIn(client_ip.ROLLBACK_MARKER, printed)

	def test_scheduled_daily_and_the_runbook_exists(self):
		hooks = HOOKS.read_text(encoding="utf-8")
		daily = hooks[hooks.index('"daily": [') :]
		daily = daily[: daily.index("\n\t],")]
		self.assertIn('"erpnext_enhancements.utils.client_ip.check_realip_install"', daily)
		self.assertEqual(REPO_ROOT / client_ip.RUNBOOK, RUNBOOK)
		self.assertTrue(RUNBOOK.is_file())

	def test_ci_runs_the_nginx_tests_for_real(self):
		ci = CI.read_text(encoding="utf-8")
		step = ci[ci.index("name: Client-IP derivation guard (bench-free)") :]
		step = step[: step.index("- name:", 1)]
		self.assertIn('REQUIRE_NGINX: "1"', step)
		self.assertIn("[ ! -x /usr/sbin/nginx ]", step)
		self.assertIn("apt-get install -y -qq nginx", step)
		self.assertLess(step.index("apt-get install"), step.index("python -m unittest"))


class StartupRealipBlockTests(unittest.TestCase):
	"""The startup script's realip block, run for real against a scratch nginx.

	The block is cut out of startup_script.sh, its two absolute paths moved to the repo's
	file and a scratch /etc/nginx, and ``nginx`` on PATH is a wrapper that points the real
	binary at the scratch config. Output is captured the way the startup script's
	``exec > log 2>&1`` captures it, so nginx's complaint lands in the same log.
	"""

	def setUp(self):
		_need_nginx(self)
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root)
		self.etc = self.root / "etc" / "nginx"
		self.conf_d = self.etc / "conf.d"
		self.conf_d.mkdir(parents=True)
		self.logs = self.root / "logs"
		self.logs.mkdir()
		self.installed = self.conf_d / "00-realip.conf"
		self.frappe_conf = self.conf_d / "frappe.conf"
		(self.etc / "nginx.conf").write_text(
			f"pid {self.logs}/nginx.pid;\nerror_log {self.logs}/error.log;\nevents {{}}\n"
			f"http {{\n\taccess_log off;\n\tinclude {self.conf_d}/*.conf;\n}}\n"
		)
		bin_dir = self.root / "bin"
		bin_dir.mkdir()
		wrapper = bin_dir / "nginx"
		wrapper.write_text(
			f"#!/bin/sh\nexec {_nginx_binary()} -p {self.root}/ -c {self.etc}/nginx.conf "
			f'-e {self.logs}/error.log "$@"\n'
		)
		wrapper.chmod(0o755)
		self.path = f"{bin_dir}:/usr/bin:/bin"

		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		block = script[script.index("REALIP_SRC=") : script.index("# ── Ops Agent")]
		src = "/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/nginx-realip.conf"
		self.assertIn(src, block)
		self.block = self.root / "block.sh"
		self.block.write_text(block.replace(src, str(REALIP_CONF)).replace("/etc/nginx", str(self.etc)))
		self.boot_log = self.root / "startup-script.log"

	def frappe_block(self, probe):
		probe_line = PROBE_LINE.format(logs=self.logs) if probe else ""
		self.frappe_conf.write_text(
			"server {\n\tlisten 127.0.0.1:18081;\n" + probe_line + "\tlocation / { return 204; }\n}\n"
		)

	def boot(self):
		result = subprocess.run(
			["bash", str(self.block)],
			env={"PATH": self.path},
			stdout=subprocess.PIPE,
			stderr=subprocess.STDOUT,
			text=True,
			timeout=60,
		)
		self.assertEqual(result.returncode, 0, result.stdout)
		self.boot_log.write_text(result.stdout)
		return result.stdout

	def check(self):
		with _StubbedFrappe([]) as stub:
			result = client_ip.check_realip_install(
				installed=self.installed, repo=REALIP_CONF, startup_log=self.boot_log
			)
		return result, stub.logged

	def test_prods_probe_makes_every_boot_roll_back(self):
		# What TEST's first boot did on 2026-12-01, and prod will on its next.
		self.installed.write_text(HAND_WRITTEN)
		self.frappe_block(probe=True)
		out = self.boot()
		self.assertIn('unknown log format "xffprobe"', out)
		self.assertIn(client_ip.ROLLBACK_MARKER, out)
		self.assertEqual(self.installed.read_text(), HAND_WRITTEN)
		self.assertFalse(self.installed.with_name("00-realip.conf.bak").exists())
		# ...and the daily check now says so, with nginx's reason.
		result, logged = self.check()
		self.assertEqual(result["status"], "differs")
		self.assertEqual(len(logged), 1)
		self.assertIn('unknown log format "xffprobe"', logged[0][1])

	def test_with_the_probe_retired_the_repo_file_goes_in(self):
		# The operations manager's step 1 (probe line gone, the hand-written copy still in place), then a boot.
		self.installed.write_text(HAND_WRITTEN)
		self.frappe_block(probe=False)
		out = self.boot()
		self.assertIn("Installed", out)
		self.assertEqual(self.installed.read_bytes(), REALIP_CONF.read_bytes())
		result, logged = self.check()
		self.assertEqual(result["status"], "ok")
		self.assertEqual(logged, [])

	def test_a_fresh_vm_gets_the_repo_file(self):
		# Also proves the repo's file is valid nginx with the realip module this nginx has.
		self.frappe_block(probe=False)
		out = self.boot()
		self.assertIn("Installed", out)
		self.assertEqual(self.installed.read_bytes(), REALIP_CONF.read_bytes())

	def test_the_runbooks_diff_shows_only_the_probe_and_tests_address(self):
		# Step 0's stop rules read this diff: VM-side lines may only be the probe's format, and
		# repo-side lines only TEST's load-balancer address. Run the runbook's own line, with sudo
		# stubbed and the realip path moved to the scratch tree.
		lines = [
			line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if line.startswith("diff -w <(")
		]
		self.assertEqual(len(lines), 1, lines)
		self.assertIn("/etc/nginx/conf.d/00-realip.conf", lines[0])
		command = lines[0].replace("/etc/nginx/conf.d/00-realip.conf", str(self.installed))
		sudo = self.root / "bin" / "sudo"
		sudo.write_text('#!/bin/sh\nexec "$@"\n')
		sudo.chmod(0o755)
		self.installed.write_text(HAND_WRITTEN)
		result = subprocess.run(
			["bash", "-c", command],
			env={"PATH": self.path, "R": str(REALIP_CONF)},
			capture_output=True,
			text=True,
			timeout=30,
		)
		self.assertEqual(result.stderr, "")
		out = result.stdout.splitlines()
		vm_side = [line[2:] for line in out if line.startswith("< ")]
		repo_side = [line[2:] for line in out if line.startswith("> ")]
		self.assertEqual(repo_side, ["set_real_ip_from 34.149.67.36;"])
		self.assertEqual(len(vm_side), 2)
		self.assertTrue(any(line.startswith("log_format xffprobe") for line in vm_side))
		# And a copy that matches the repo's file, comments and order aside, shows nothing.
		self.installed.write_text("# by hand\n" + "".join(reversed(REALIP_CONF.read_text().splitlines(True))))
		again = subprocess.run(
			["bash", "-c", command],
			env={"PATH": self.path, "R": str(REALIP_CONF)},
			capture_output=True,
			text=True,
			timeout=30,
		)
		self.assertEqual((again.returncode, again.stdout), (0, ""))

	def test_the_runbooks_sed_removes_exactly_the_probe(self):
		# The one command the operations manager runs on prod's server block. Taken from the runbook, so the
		# two cannot drift, and run with the same GNU sed the VM has.
		lines = [line for line in RUNBOOK.read_text(encoding="utf-8").splitlines() if "sed -i '" in line]
		self.assertTrue(lines, "no sed -i line in the runbook")
		expressions = {line.split("sed -i '", 1)[1].split("'", 1)[0] for line in lines}
		self.assertEqual(len(expressions), 1, expressions)
		expression = expressions.pop()

		self.installed.write_text(HAND_WRITTEN)
		probe = PROBE_LINE.format(logs=self.logs)
		before = (
			"server {\n\tlisten 127.0.0.1:18081;\n"
			f"\taccess_log {self.logs}/access.log;\n"
			+ probe
			+ f"    access_log {self.logs}/other.log combined;\n"
			"\tlocation / { return 204; }\n}\n"
		)
		self.frappe_conf.write_text(before)
		subprocess.run(["sed", "-i", expression, str(self.frappe_conf)], check=True, timeout=30)
		self.assertEqual(self.frappe_conf.read_text(), before.replace(probe, ""))
		# With the probe gone, the next boot installs the repo's file.
		self.assertIn("Installed", self.boot())
		self.assertEqual(self.installed.read_bytes(), REALIP_CONF.read_bytes())


if __name__ == "__main__":
	unittest.main()
