"""Bench-free tests for the automatic Frappe/ERPNext update (infra/upstream_auto.py, v1.864.0).

Nothing else runs these files before a merge puts them in charge of production's upgrades, so:

* **the release picker**: GitHub's answer filtered to published v16 releases, the soak, the pins,
  the pairing rule (Frappe at least at ERPNext's minor, never lower than installed, an ERPNext
  whose Frappe partner is still soaking waits for it), and ERPNext's declared Frappe range;
* **the pre-flight report**, against two scratch git repositories standing in for frappe and
  erpnext: new fields on a DocType whose field order we set, a removed Custom Field anchor,
  changed default permissions, a permission patch, a changed signature of a function we override,
  a new OS package;
* **the run**, with a stand-in for gcloud and ssh: every gate (switched off, another build, a
  recent build, the bench's lock, the offsite backup, a failed or unfinished run, the window), the
  holds (flagged, approve each, test VM down), the order (test, its health check, prod, its health
  check), the failure paths (each recorded, each ending on a line the alert sees) and the dry run,
  which never installs;
* **the remote command** is word for word infra/cloudbuild-upstream.yaml's, and the lines the run
  reads from an update's output are the lines infra/bench_update.sh prints;
* **the wiring**: the Cloud Build file, the trigger, the scheduler job, the alert;
* **bench_update.sh `state`, `record` and `health`** against a scratch bench (Linux, with bash,
  git and flock; CI sets REQUIRE_DEPLOY_SCRIPT_TOOLS so a missing tool fails).

Run: python -m unittest erpnext_enhancements.tests.test_upstream_auto -v
"""

import base64
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.error
from pathlib import Path

from erpnext_enhancements.platform_updates import rules
from erpnext_enhancements.tests import test_pre_migrate_backup as backup_tests

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
APP = REPO_ROOT / "erpnext_enhancements"
SCRIPT = INFRA / "bench_update.sh"
AUTO_YAML = INFRA / "cloudbuild-upstream-auto.yaml"
UPSTREAM_YAML = INFRA / "cloudbuild-upstream.yaml"
CLOUD_BUILD_TF = INFRA / "cloud_build.tf"
SCHEDULE_TF = INFRA / "upstream_schedule.tf"
VARIABLES_TF = INFRA / "variables.tf"
PROJECT_TF = INFRA / "project.tf"
REQUIRE_TOOLS = os.environ.get("REQUIRE_DEPLOY_SCRIPT_TOOLS") == "1"


def _load_upstream_auto():
	spec = importlib.util.spec_from_file_location("upstream_auto_under_test", INFRA / "upstream_auto.py")
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


u = _load_upstream_auto()
V = u.Version.parse
UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 1, 9, 45, tzinfo=UTC)  # 02:45 Mountain, a Tuesday morning


def _api(*releases):
	"""A GitHub releases API answer."""
	return [
		{
			"tag_name": tag,
			"published_at": when,
			"prerelease": pre,
			"draft": draft,
			"html_url": f"https://example.invalid/{tag}",
		}
		for tag, when, pre, draft in releases
	]


#: GitHub's answer on 2026-11-30, trimmed: v15 releases, an asset prerelease and a draft mixed in.
FRAPPE_API = _api(
	("v16.61.0", "2026-11-24T09:39:07Z", False, False),
	("v15.128.0", "2026-11-24T09:38:29Z", False, False),
	("v16.60.2", "2026-11-18T13:58:47Z", False, False),
	("v16.60.1", "2026-11-17T21:54:17Z", False, False),
	("v16.60.0", "2026-11-17T12:16:33Z", False, False),
	("assets-version-16-60-nov", "2026-11-13T10:02:21Z", True, False),
	("v16.62.0", "2026-11-30T09:00:00Z", False, True),
)
ERPNEXT_API = _api(
	("v16.61.0", "2026-11-25T09:22:17Z", False, False),
	("v15.127.0", "2026-11-25T09:08:44Z", False, False),
	("v16.60.0", "2026-11-17T15:01:17Z", False, False),
	("v16.55.0", "2026-11-12T13:55:43Z", False, False),
)


def _releases(frappe=FRAPPE_API, erpnext=ERPNEXT_API):
	return {
		"frappe": u.releases_from_api("frappe", frappe),
		"erpnext": u.releases_from_api("erpnext", erpnext),
	}


def _tool_or_skip(testcase, available, what):
	if available:
		return
	if REQUIRE_TOOLS:
		testcase.fail(f"{what} is required here (REQUIRE_DEPLOY_SCRIPT_TOOLS=1) but is not available")
	raise unittest.SkipTest(f"{what} is not available")


# =============================================================================================
# The release picker


class ReleaseTests(unittest.TestCase):
	def test_only_published_v16_releases_are_read(self):
		tags = sorted(str(r.version) for r in _releases()["frappe"])
		self.assertEqual(tags, ["16.60.0", "16.60.1", "16.60.2", "16.61.0"])

	def test_the_feed_fallback_reads_tags_and_times(self):
		feed = textwrap.dedent(
			"""\
			<?xml version="1.0" encoding="UTF-8"?>
			<feed xmlns="http://www.w3.org/2005/Atom">
			  <entry><updated>2026-11-25T09:22:17Z</updated>
			    <link rel="alternate" type="text/html" href="https://github.com/frappe/erpnext/releases/tag/v16.61.0"/></entry>
			  <entry><updated>2026-11-25T09:08:44Z</updated>
			    <link rel="alternate" type="text/html" href="https://github.com/frappe/erpnext/releases/tag/v15.127.0"/></entry>
			  <entry><updated>2026-11-13T13:44:57Z</updated>
			    <link rel="alternate" type="text/html" href="https://github.com/frappe/erpnext/releases/tag/assets-version-16-60-nov"/></entry>
			</feed>
			"""
		)
		got = u.releases_from_atom("erpnext", feed)
		self.assertEqual(
			[(str(r.version), r.published) for r in got],
			[("16.61.0", dt.datetime(2026, 11, 25, 9, 22, 17, tzinfo=UTC))],
		)

	def test_the_soak_and_the_pin(self):
		frappe = _releases()["frappe"]
		self.assertEqual(u.eligible(frappe, NOW, 2, None)[-1], V("16.61.0"))
		# Seven days back from 2026-12-01 09:45 is 11-24 09:45, so 16.61.0 (09:39) just makes it.
		self.assertEqual(u.eligible(frappe, NOW, 7, None)[-1], V("16.61.0"))
		self.assertEqual(u.eligible(frappe, NOW, 8, None)[-1], V("16.60.2"))
		self.assertEqual(u.eligible(frappe, NOW, 2, V("16.60.1"))[-1], V("16.60.1"))

	def pick(self, installed, soak=2, now=NOW, releases=None, pins=None):
		releases = releases or _releases()
		pins = pins or {}
		candidates = {app: u.eligible(releases[app], now, soak, pins.get(app)) for app in u.APPS}
		target = u.choose_pair({"frappe": V(installed[0]), "erpnext": V(installed[1])}, candidates)
		return str(target["frappe"]), str(target["erpnext"])

	def test_production_on_2026_11_30_moves_erpnext_to_16_61(self):
		self.assertEqual(self.pick(("16.61.0", "16.60.0")), ("16.61.0", "16.61.0"))

	def test_a_bench_two_minors_behind_moves_both(self):
		self.assertEqual(self.pick(("16.55.0", "16.55.0")), ("16.61.0", "16.61.0"))

	def test_never_lower_than_installed(self):
		self.assertEqual(
			self.pick(("16.61.0", "16.61.0"), pins={"frappe": V("16.60.0"), "erpnext": V("16.60.0")}),
			("16.61.0", "16.61.0"),
		)
		self.assertEqual(self.pick(("16.62.3", "16.61.0")), ("16.62.3", "16.61.0"))

	def test_an_erpnext_whose_frappe_partner_is_still_soaking_waits(self):
		# ERPNext 16.62 came out before Frappe 16.62 finished its soak: ERPNext stays on 16.61.
		releases = _releases(
			frappe=FRAPPE_API + _api(("v16.62.0", "2026-11-30T20:00:00Z", False, False)),
			erpnext=ERPNEXT_API + _api(("v16.62.0", "2026-11-28T09:00:00Z", False, False)),
		)
		self.assertEqual(self.pick(("16.61.0", "16.61.0"), releases=releases), ("16.61.0", "16.61.0"))
		# Two days after Frappe 16.62.0's release (2026-11-30 20:00 UTC), both have soaked.
		later = dt.datetime(2026, 12, 2, 20, 1, tzinfo=UTC)
		self.assertEqual(
			self.pick(("16.61.0", "16.61.0"), releases=releases, now=later), ("16.62.0", "16.62.0")
		)

	def test_frappe_never_runs_ahead_of_erpnexts_minor_but_takes_patches_of_its_own(self):
		releases = _releases(
			frappe=FRAPPE_API
			+ _api(
				("v16.62.0", "2026-11-26T09:00:00Z", False, False),
				("v16.61.1", "2026-11-26T08:00:00Z", False, False),
			),
		)
		# ERPNext's newest is 16.61: Frappe goes to the newest 16.61, not to 16.62.
		self.assertEqual(self.pick(("16.60.2", "16.60.0"), releases=releases), ("16.61.1", "16.61.0"))
		# Frappe already ahead at 16.62.0 stays there; a patch of 16.62 would be taken.
		releases["frappe"] += u.releases_from_api(
			"frappe", _api(("v16.62.1", "2026-11-27T09:00:00Z", False, False))
		)
		self.assertEqual(self.pick(("16.62.0", "16.61.0"), releases=releases), ("16.62.1", "16.61.0"))

	def test_nothing_new_is_the_installed_pair(self):
		self.assertEqual(self.pick(("16.61.0", "16.61.0")), ("16.61.0", "16.61.0"))

	def test_still_soaking_is_reported(self):
		releases = _releases(frappe=FRAPPE_API + _api(("v16.62.0", "2026-11-30T20:00:00Z", False, False)))
		waiting = u.not_yet_soaked(releases["frappe"], NOW, 2, V("16.61.0"))
		self.assertEqual([str(r.version) for r in waiting], ["16.62.0"])

	def test_erpnexts_declared_frappe_range(self):
		self.assertTrue(u.satisfies(V("16.61.0"), ">=16.60.0,<17.0.0"))
		self.assertFalse(u.satisfies(V("16.59.9"), ">=16.60.0,<17.0.0"))
		self.assertFalse(u.satisfies(V("17.0.0"), ">=16.60.0,<17.0.0"))
		self.assertIsNone(u.satisfies(V("16.61.0"), "~=16.60"))
		self.assertIsNone(u.satisfies(V("16.61.0"), ""))
		pyproject = (
			'[project]\nname = "erpnext"\n\n[tool.bench.frappe-dependencies]\nfrappe = ">=16.60.0,<17.0.0"\n'
		)
		self.assertEqual(u._frappe_range(pyproject), ">=16.60.0,<17.0.0")


# =============================================================================================
# The remote command and what it prints


def _yaml_remote_command():
	block = backup_tests._script_block(UPSTREAM_YAML)
	start = block.index('--command="') + len('--command="')
	end = block.index('"\n', start)
	command = re.sub(r"\\\n\s*", " ", block[start:end])
	command = command.replace("\\$$", "$").replace("$$FRAPPE_TAG", "@F@").replace("$$ERPNEXT_TAG", "@E@")
	return re.sub(r"\s+", " ", command).strip()


class RemoteCommandTests(unittest.TestCase):
	def test_the_update_is_the_manual_triggers_command_word_for_word(self):
		ours = re.sub(r"\s+", " ", u.update_command("v16.61.0", "v16.61.1"))
		self.assertEqual(ours, _yaml_remote_command().replace("@F@", "v16.61.0").replace("@E@", "v16.61.1"))

	def test_a_tag_that_is_not_a_release_never_reaches_a_command(self):
		for bad in ("version-16", "v16.61", "v16.61.0;reboot", "v15.1.0", "v16.61.0 v16.61.0"):
			with self.assertRaises(ValueError):
				u.update_command(bad, "v16.61.0")

	def test_the_subcommands_run_as_the_bench_owner_like_the_update(self):
		# Through bench-run where infra/configs/install_deploy_sudo.sh has put it (v1.871.0): there
		# the deploy user's sudo reaches frappe only through it. As before where it has not.
		self.assertEqual(u.BENCH_RUN, "/usr/local/lib/sapphire-deploy/bench-run")
		self.assertEqual(
			u.frappe_command("state"),
			"if [ -x /usr/local/lib/sapphire-deploy/bench-run ]; then "
			"if sudo -n -l /bin/bash >/dev/null 2>&1; then echo 'WARNING: deploy can still sudo a root shell "
			"on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)' >&2; fi && "
			"if id -nG | tr ' ' '\\n' | grep -qxE 'docker|lxd|disk'; then echo 'WARNING: deploy is in docker, lxd or disk, which reach root "
			"without sudo (infra/docs/deploy-sudo.md)' >&2; fi && "
			"sudo -n -u frappe /usr/local/lib/sapphire-deploy/bench-run state; else "
			"sudo -u frappe bash -c 'cd /home/frappe/frappe-bench && export PATH=$PATH:/home/frappe/.local/bin && "
			"bash apps/erpnext_enhancements/infra/bench_update.sh state'; fi",
		)

	def test_the_facts_are_read_from_the_lines_the_script_prints(self):
		script = SCRIPT.read_text(encoding="utf-8")
		# The wording the parser depends on, as the script writes it.
		self.assertIn(
			'say "pre-migrate backup of ${sites[*]} into $run_dir ($((avail_kb / 1024)) MB free)"', script
		)
		self.assertIn('say "$app is now at $tag (was ${WAS[$app]})"', script)
		self.assertIn('say "the database backup taken before the switch is in $LAST_BACKUP"', script)
		self.assertIn('say "$app was at commit ${WAS[$app]:-unknown} before this run"', script)
		sha_f, sha_e = "a" * 40, "b" * 40
		ok = (
			"bench_update.sh: pre-migrate backup of erp.example into /home/frappe/frappe-bench/pre-migrate-backups/20261201T094600Z (14000 MB free)\n"
			f"bench_update.sh: frappe is now at v16.61.0 (was {sha_f})\n"
			f"bench_update.sh: erpnext is now at v16.61.0 (was {sha_e})\n"
		)
		self.assertEqual(
			u.update_facts(ok),
			{
				"backup_dir": "/home/frappe/frappe-bench/pre-migrate-backups/20261201T094600Z",
				"previous": {"frappe": sha_f, "erpnext": sha_e},
			},
		)
		failed = (
			"bench_update.sh: UPSTREAM UPDATE FAILED after the code was switched; the bench was not restarted.\n"
			"bench_update.sh: the database backup taken before the switch is in /x/pre-migrate-backups/20261201T094600Z\n"
			f"bench_update.sh: frappe was at commit {sha_f} before this run\n"
			f"bench_update.sh: erpnext was at commit {sha_e} before this run\n"
		)
		self.assertEqual(u.update_facts(failed)["backup_dir"], "/x/pre-migrate-backups/20261201T094600Z")
		self.assertEqual(u.update_facts(failed)["previous"], {"frappe": sha_f, "erpnext": sha_e})

	def test_a_refusal_before_anything_changed_is_told_from_a_failure(self):
		script = SCRIPT.read_text(encoding="utf-8")
		self.assertIn("nothing was changed", script)
		self.assertIn("this run migrated nothing and switched no app", script)
		self.assertIn(u.SWITCHED_MARKER, script)
		self.assertEqual(
			u.not_started(
				"x\nbench_update.sh: Redis is not ready, and a migrate started now would stop partway; nothing was changed. Start Redis\n"
			),
			"bench_update.sh: Redis is not ready, and a migrate started now would stop partway; nothing was changed. Start Redis",
		)
		self.assertIsNone(
			u.not_started(
				"bench_update.sh: UPSTREAM UPDATE FAILED after the code was switched\nnothing was changed"
			)
		)
		self.assertIsNone(u.not_started("ssh: Connection reset by peer"))

	def test_markers_are_found_among_other_output(self):
		out = 'noise\nUPSTREAM-AUTO-JSON {"kind":"bench","lock":"free"}\nUPSTREAM-AUTO-JSON {broken\n  UPSTREAM-AUTO-JSON {"kind":"site","now":"x"}\n'
		self.assertEqual(sorted(u.by_kind(out)), ["bench", "site"])

	def test_the_runner_echoes_and_returns_the_output(self):
		code, out = u.Runner().run(
			[sys.executable, "-c", "print('one'); print('two')"], timeout=60, echo=False
		)
		self.assertEqual((code, out.split()), (0, ["one", "two"]))
		code, out = u.Runner().run(
			[sys.executable, "-c", "import sys; print(sys.stdin.read())"], timeout=60, stdin="fed", echo=False
		)
		self.assertEqual(out.strip(), "fed")

	def test_a_command_that_goes_quiet_is_stopped(self):
		code, out = u.Runner().run(
			[sys.executable, "-c", "import time; print('start', flush=True); time.sleep(30)"],
			timeout=1,
			echo=False,
		)
		self.assertEqual(code, 124)
		self.assertIn("start", out)
		self.assertIn("stopped after 1 s", out)


# =============================================================================================
# The pre-flight report, against two scratch upstream repositories


def _doctype(name, fields, permissions=None):
	return json.dumps(
		{
			"name": name,
			"doctype": "DocType",
			"fields": [{"fieldname": f, "fieldtype": "Data"} for f in fields],
			"permissions": permissions or [],
		},
		indent=1,
	)


class PreflightTests(unittest.TestCase):
	def setUp(self):
		_tool_or_skip(self, shutil.which("git"), "git")
		self.tmp = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.saved_base = u.GIT_BASE
		self.addCleanup(setattr, u, "GIT_BASE", self.saved_base)
		u.GIT_BASE = (self.tmp / "remotes").as_uri()
		self.custom = {
			"field_order": ["Project"],
			"docperm": ["Task"],
			"anchors": {"Customer": ["customer_name", "old_anchor"]},
			"watched": {
				"frappe": {
					"frappe/client.py": [
						{"function": "get_list", "why": "hooks.py overrides frappe.client.get_list"}
					]
				},
				"erpnext": {},
				"*doctype*": {
					"task": [
						{
							"function": "",
							"why": "hooks.py override_doctype_class replaces the Task controller",
						}
					]
				},
			},
		}

	def git(self, cwd, *args):
		return subprocess.run(
			[
				"git",
				"-c",
				"user.name=T",
				"-c",
				"user.email=t@example.invalid",
				"-c",
				"commit.gpgsign=false",
				"-c",
				"tag.gpgsign=false",
				*args,
			],
			cwd=cwd,
			check=True,
			capture_output=True,
			text=True,
			env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.tmp)},
		).stdout

	def repo(self, app, old_files, new_files, old="v16.60.0", new="v16.61.0"):
		src = self.tmp / "remotes" / app
		src.mkdir(parents=True)
		self.git(src, "init", "-q")
		self.git(src, "config", "uploadpack.allowFilter", "true")
		for tag, files in ((old, old_files), (new, new_files)):
			for path, text in files.items():
				target = src / path
				if text is None:
					if target.exists():
						target.unlink()
					continue
				target.parent.mkdir(parents=True, exist_ok=True)
				target.write_text(text, encoding="utf-8")
			self.git(src, "add", "-A")
			self.git(src, "commit", "-q", "--allow-empty", "-m", tag)
			self.git(src, "tag", tag)

	def run_preflight(self, installed, target):
		work = self.tmp / "work"
		work.mkdir(exist_ok=True)
		return u.preflight(
			u.Runner(),
			{a: V(v) for a, v in zip(u.APPS, installed, strict=True)},
			{a: V(v) for a, v in zip(u.APPS, target, strict=True)},
			work,
			custom=self.custom,
		)

	ERPNEXT_PYPROJECT = '[tool.bench.frappe-dependencies]\nfrappe = ">=16.60.0,<17.0.0"\n'

	def test_a_clean_patch_release_flags_nothing(self):
		self.repo(
			"frappe", {"frappe/x.py": "a = 1\n"}, {"frappe/x.py": "a = 2\n"}, "v16.61.0", "v16.61.0-unused"
		)
		self.repo(
			"erpnext",
			{"pyproject.toml": self.ERPNEXT_PYPROJECT, "erpnext/y.py": "1\n"},
			{"erpnext/y.py": "2\n"},
			"v16.61.0",
			"v16.61.1",
		)
		pre = self.run_preflight(("16.61.0", "16.61.0"), ("16.61.0", "16.61.1"))
		self.assertEqual(pre["flags"], [])
		self.assertEqual(pre["frappe_range"], ">=16.60.0,<17.0.0")
		self.assertIn("erpnext moves 16.61.0 -> 16.61.1 (patch releases only).", pre["notes"])

	def test_the_customizations_that_break_are_flagged(self):
		project = "erpnext/projects/doctype/project/project.json"
		customer = "erpnext/selling/doctype/customer/customer.json"
		task_json = "erpnext/projects/doctype/task/task.json"
		self.repo(
			"frappe",
			{
				"frappe/client.py": "def get_list(doctype, fields=None):\n\tpass\n",
				"pyproject.toml": '[deploy.dependencies.apt]\npackages = ["libgl1"]\n',
			},
			{
				"frappe/client.py": "def get_list(doctype, fields=None, limit=None):\n\tpass\n",
				"pyproject.toml": '[deploy.dependencies.apt]\npackages = ["libgl1", "libglib2.0-0"]\n',
			},
		)
		self.repo(
			"erpnext",
			{
				"pyproject.toml": self.ERPNEXT_PYPROJECT,
				project: _doctype("Project", ["project_name", "status"]),
				customer: _doctype("Customer", ["customer_name", "old_anchor"]),
				task_json: _doctype("Task", ["subject"], [{"role": "Projects User", "read": 1}]),
				"erpnext/projects/doctype/task/task.py": "class Task:\n\tpass\n",
				"erpnext/patches.txt": "[post_model_sync]\nerpnext.patches.v16_0.old_one\n",
				"erpnext/patches/v16_0/old_one.py": "def execute():\n\tpass\n",
			},
			{
				project: _doctype("Project", ["project_name", "status", "overview_tab", "budgets_tab"]),
				customer: _doctype("Customer", ["customer_name"]),
				task_json: _doctype("Task", ["subject"], [{"role": "Projects User", "read": 1, "write": 1}]),
				"erpnext/projects/doctype/task/task.py": "class Task:\n\tdef validate(self):\n\t\tpass\n",
				"erpnext/patches.txt": "[post_model_sync]\nerpnext.patches.v16_0.old_one\nerpnext.patches.v16_0.restrict_project_perms\nerpnext.patches.v16_0.rename_a_field\n",
				"erpnext/patches/v16_0/restrict_project_perms.py": 'def execute():\n\tfrappe.get_all("Custom DocPerm")\n',
				"erpnext/patches/v16_0/rename_a_field.py": "def execute():\n\tpass  # chat 'role' values, not the Role doctype\n",
			},
		)
		pre = self.run_preflight(("16.60.0", "16.60.0"), ("16.61.0", "16.61.0"))
		flags = "\n".join(pre["flags"])
		self.assertIn("get_list in frappe/client.py takes different arguments now", flags)
		self.assertIn("needs new OS packages: libglib2.0-0", flags)
		self.assertIn("Project adds budgets_tab, overview_tab", flags)
		self.assertIn("Customer removes old_anchor, which our Custom Fields are placed after", flags)
		self.assertIn("Task's default permissions change", flags)
		self.assertIn("new patch erpnext.patches.v16_0.restrict_project_perms touches permissions", flags)
		self.assertNotIn("rename_a_field", flags)
		# A changed controller we override is a note, not a hold.
		self.assertTrue(any("task/task.py changed" in n for n in pre["notes"]), pre["notes"])
		self.assertNotIn("task.py", flags)

	def test_a_frappe_outside_erpnexts_range_is_refused_not_flagged(self):
		self.repo("frappe", {"frappe/x.py": "1\n"}, {"frappe/x.py": "2\n"}, "v16.59.0", "v16.59.1")
		self.repo(
			"erpnext",
			{"pyproject.toml": self.ERPNEXT_PYPROJECT},
			{"pyproject.toml": self.ERPNEXT_PYPROJECT},
			"v16.60.0",
			"v16.61.0",
		)
		pre = self.run_preflight(("16.59.0", "16.60.0"), ("16.59.1", "16.61.0"))
		self.assertIn(
			"ERPNext 16.61.0 declares frappe >=16.60.0,<17.0.0, which 16.59.1 is not", pre["refuse"]
		)
		self.assertNotIn("declares frappe", "\n".join(pre["flags"]))


class WatchListTests(unittest.TestCase):
	def test_every_override_in_hooks_is_watched(self):
		import ast

		watched = u.watched_files()
		tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		overrides = {}
		for node in tree.body:
			if (
				isinstance(node, ast.Assign)
				and getattr(node.targets[0], "id", "") == "override_whitelisted_methods"
			):
				overrides = ast.literal_eval(node.value)
		self.assertTrue(overrides)
		for dotted in overrides:
			app = dotted.split(".", 1)[0]
			if app not in u.APPS:
				continue
			path = dotted.rsplit(".", 1)[0].replace(".", "/") + ".py"
			self.assertIn(dotted.rsplit(".", 1)[1], [e["function"] for e in watched[app][path]], dotted)
		self.assertIn("task", watched["*doctype*"])
		self.assertIn("quality_action", watched["*doctype*"])

	def test_the_watch_file_is_well_formed(self):
		data = json.loads((INFRA / "upstream_watch.json").read_text(encoding="utf-8"))
		for app in u.APPS:
			for item in data[app]:
				self.assertTrue(item["path"].startswith(app + "/") and item["path"].endswith(".py"), item)
				self.assertTrue(item["why"].strip(), item)
				self.assertIn("function", item)

	def test_signature_reads_functions_and_methods(self):
		source = "def a(x, y=1):\n\tpass\nclass B:\n\tdef c(self, *args, **kwargs):\n\t\tpass\n"
		self.assertIsNotNone(u.signature(source, "a"))
		self.assertIsNotNone(u.signature(source, "B.c"))
		self.assertIsNone(u.signature(source, "B.d"))
		self.assertNotEqual(u.signature(source, "a"), u.signature(source.replace("y=1", "y=2, z=3"), "a"))

	def test_customizations_are_read_from_the_fixtures(self):
		custom = u.customizations()
		self.assertIn("Project", custom["field_order"])
		self.assertIn("Opportunity", custom["field_order"])
		self.assertTrue(custom["docperm"])
		self.assertTrue(custom["anchors"])

	def test_the_permission_words(self):
		for hit in (
			'frappe.get_doc("Custom DocPerm")',
			"update_permission_property(",
			"permlevel",
			"'Role'",
			"add_roles(",
		):
			self.assertTrue(u.PERMISSION_WORDS.search(hit), hit)
		for miss in ("message['role']", '{"role": "assistant"}', "permission to remove this tool"):
			self.assertFalse(u.PERMISSION_WORDS.search(miss), miss)


# =============================================================================================
# The run, with stand-ins for gcloud, ssh and GitHub


def _policy(**overrides):
	policy = {
		"enabled": True,
		"approve_each": False,
		"hold_flagged": True,
		"test_policy": u.TEST_HOLD,
		"soak_days": 2,
		"pin_frappe": "",
		"pin_erpnext": "",
		"window_start": "02:30:00",
		"window_end": "05:00:00",
	}
	policy.update(overrides)
	return policy


#: The commit of this app the build checked out ($COMMIT_SHA) and, unless a test says otherwise,
#: the one prod runs (bench_update.sh state's app_commit, v1.877.0).
APP_HEAD = "c" * 40
OTHER_HEAD = "d" * 40
# main_tip's credentials, all invented: the repository the trigger builds, the build's access token
# and the connection's read token for it.
TIP_REPOSITORY = "projects/p/locations/us-east1/connections/github/repositories/erpnext_enhancements"
TIP_ACCESS = "tok-access-not-a-real-token-0003"
TIP_READ = "tok-read-not-a-real-token-0004"


def _tip_env():
	"""The environment main_tip must hand git: the read token as a basic-auth header, and no prompt."""
	basic = base64.b64encode(f"x-access-token:{TIP_READ}".encode()).decode()
	return {
		"GIT_TERMINAL_PROMPT": "0",
		"GIT_CONFIG_COUNT": "1",
		"GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
		"GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
	}


class FakeRunner:
	"""gcloud, ssh and GitHub as a scenario says they answer. Records every remote command, and
	keeps each record's status the way the agent would (rules.next_status)."""

	def __init__(self, test, **scenario):
		self.test = test
		self.s = {
			"ongoing": [],
			"recent": [],
			"vm_status": {"test-vm": "RUNNING", "prod-vm": "RUNNING"},
			"versions": {"prod-vm": ("16.61.0", "16.60.0"), "test-vm": ("16.61.0", "16.60.0")},
			"db": {},
			"lock": "free",
			"busy": "",
			"dirty": {},
			"policy": _policy(),
			"runs": [],
			"offsite": False,
			"site_now": "2026-12-01 02:45:10.123456",
			"update_code": {},
			"update_out": {},
			"health": {},
			"login": 200,
			"assets": {
				"path": "/assets/frappe/dist/js/desk.bundle.ABC123.js",
				"on_disk": True,
				"status": 200,
			},
			"state_fails": set(),
			"record_fails": set(),
			"skip_when": None,
			"after_test": {},
			"units": [
				{"unit": "frappe-bench.service", "active": "active", "restarts": 0, "active_for_s": 86400}
			],
			"upstream": {},
			"code_versions": {},
			"db_versions": {},
			"build_start": "2026-12-01T09:44:50Z",
			"watch": None,
			"app_commit": APP_HEAD,
			# What `git ls-remote <repo> refs/heads/main` answers, signed in: (exit code, output), or
			# "raise". Without the read token it answers as GitHub does for a private repository.
			"ls_remote": (0, f"{APP_HEAD}\trefs/heads/main\n"),
			# main_tip's steps before that: the trigger's repository, the access token, the read token.
			"tip_repository": (0, TIP_REPOSITORY + "\n"),
			"tip_access": (0, TIP_ACCESS + "\n"),
			"tip_read": json.dumps({"token": TIP_READ, "expirationTime": "2026-12-01T10:44:50Z"}),
		}
		self.s.update(scenario)
		self.ls_remotes = []
		self.updates = []
		self.records = []
		self.healths = []
		self.order = []
		self.status = {}

	def run(self, args, *, timeout, stdin=None, echo=True, env=None):
		if args[:2] == ["git", "ls-remote"]:
			self.ls_remotes.append(args)
			if self.s["ls_remote"] == "raise":
				raise OSError("git is not installed")
			if env != _tip_env():
				return 128, "remote: Repository not found.\nfatal: repository not found\n"
			return self.s["ls_remote"]
		if args[:4] == ["gcloud", "builds", "triggers", "describe"]:
			self.test.assertEqual(args[4:7], ["app-upstream-auto", "--project=p", "--region=us-east1"])
			return self.s["tip_repository"]
		if args == ["gcloud", "auth", "print-access-token"]:
			return self.s["tip_access"]
		if args[:3] == ["gcloud", "builds", "list"]:
			return 0, json.dumps(self.s["ongoing"] if "--ongoing" in args else self.s["recent"])
		if args[:3] == ["gcloud", "builds", "describe"]:
			self.test.assertIn("--format=value(startTime)", args)
			if self.s["build_start"] == "raise":
				raise OSError("gcloud is not installed")
			return (0, self.s["build_start"] + "\n") if self.s["build_start"] else (1, "ERROR: not found\n")
		if args[:4] == ["gcloud", "compute", "instances", "describe"]:
			return 0, self.s["vm_status"].get(args[4], "NOT_FOUND") + "\n"
		if args[:3] == ["gcloud", "compute", "ssh"]:
			vm = args[3].split("@", 1)[1]
			command = next(a for a in args if a.startswith("--command="))[len("--command=") :]
			self.test.assertIn("--tunnel-through-iap", args)
			if "bench_update.sh state" in command:
				self.order.append(("state", vm))
				return self.state(vm)
			if "bench_update.sh record" in command:
				return self.record(json.loads(stdin))
			if "bench_update.sh health" in command:
				self.order.append(("health", vm))
				self.healths.append(command)
				return self.health(vm)
			if "bench_update.sh upstream" in command:
				self.test.assertEqual(
					command, u.update_command(*re.search(r"upstream (\S+) (\S+)'", command).groups())
				)
				self.updates.append(vm)
				self.order.append(("update", vm))
				code = self.s["update_code"].get(vm, 0)
				out = self.s["update_out"].get(vm)
				if out is None:
					out = (
						"bench_update.sh: pre-migrate backup of erp.example into /b/pre-migrate-backups/20261201T094600Z (9000 MB free)\n"
						f"bench_update.sh: frappe is now at v16.61.0 (was {'a' * 40})\n"
						f"bench_update.sh: erpnext is now at v16.61.0 (was {'b' * 40})\n"
					)
					if code:
						out += "bench_update.sh: UPSTREAM UPDATE FAILED after the code was switched; the bench was not restarted.\n"
				return code, out
		raise AssertionError(f"unexpected command: {args}")

	def record(self, payload):
		self.records.append(payload)
		self.order.append(("record", payload["status"]))
		if payload["status"] in self.s["record_fails"]:
			return 1, "Traceback (most recent call last): OperationalError\n"
		key = (payload["pair"]["frappe_to"], payload["pair"]["erpnext_to"])
		old = self.status.get(key, "")
		if self.s["skip_when"] and payload["status"] == self.s["skip_when"]:
			old = rules.SKIPPED  # a person's Skip landed just before this write
		new = rules.next_status(old, payload["status"], bool(payload.get("dry_run")))
		self.status[key] = new
		return 0, u.MARKER + json.dumps({"kind": "record", "name": "UPD-x", "status": new, "emailed": False})

	def state(self, vm):
		if vm in self.s["state_fails"]:
			return 255, "ssh: connect to host: Connection timed out\n"
		later = self.s["after_test"] if self.updates else {}
		frappe, erpnext = self.s["versions"][vm]
		db = self.s["db"].get(vm, (frappe, erpnext))
		bench = {
			"kind": "bench",
			"site": "erp.example",
			"lock": self.s["lock"],
			"busy": self.s["busy"],
			"app_commit": later.get("app_commit", self.s["app_commit"]),
			"apps": {
				"frappe": {"version": frappe, "commit": "a" * 40},
				"erpnext": {"version": erpnext, "commit": "b" * 40},
			},
			"dirty": later.get("dirty", self.s["dirty"]),
			"units": later.get("units", self.s["units"]),
			"upstream": later.get("upstream", self.s["upstream"]),
			"apps_commits": None,
			"versions": {
				"frappe": frappe,
				"erpnext": erpnext,
				"erpnext_enhancements": "1.868.0",
				"payments": "16.0.1",
				**self.s["code_versions"],
			},
		}
		del bench["apps_commits"]
		if bench["app_commit"] is None:  # bench_update.sh from before v1.877.0
			del bench["app_commit"]
		if bench["units"] is None:  # bench_update.sh from before the units were reported
			del bench["units"]
		site = {
			"kind": "site",
			"now": self.s["site_now"],
			"policy": later.get("policy", self.s["policy"]),
			"installed": {
				"frappe": db[0],
				"erpnext": db[1],
				"erpnext_enhancements": "1.868.0",
				"payments": "16.0.1",
				**self.s["db_versions"],
			},
			"runs": later.get("runs", self.s["runs"]),
			"offsite_backup_running": self.s["offsite"],
		}
		warning = "".join(line + "\n" for line in self.s.get("sudo_warnings", {}).get(vm, []))
		return 0, warning + u.MARKER + json.dumps(bench) + "\n" + u.MARKER + json.dumps(site) + "\n"

	def health(self, vm):
		now = ("16.61.0", "16.61.0") if vm in self.updates else self.s["db"].get(vm, self.s["versions"][vm])
		default = {
			"versions": {"frappe": now[0], "erpnext": now[1]},
			"new_error_kinds": [],
			"recurring_errors": [],
			"deleted_doctypes": [],
		}
		site = {**default, **self.s["health"].get(vm, {})}
		down = site.pop("web_down", False)
		web = {
			"kind": "web",
			"status": 0 if down else 200,
			"tries": 1,
			"login": 0 if down else self.s["login"],
		}
		assets = {"kind": "assets", **self.s["assets"]}
		settled = [{"unit": "frappe-bench.service", "active": "active", "restarts": 0, "active_for_s": 200}]
		watch = self.s["watch"] or {"before": settled, "after": [dict(settled[0], active_for_s=500)]}
		units = {"kind": "units", "watched_s": 300, **(watch if watch != "missing" else {})}
		items = (
			(web, assets, {"kind": "health", **site})
			if down or watch == "missing"
			else (web, units, assets, {"kind": "health", **site})
		)
		return 0, "".join(u.MARKER + json.dumps(item) + "\n" for item in items)

	def http_get(self, url, *, accept):
		return json.dumps(FRAPPE_API if "/frappe/releases" in url else ERPNEXT_API)

	def http_post(self, url, *, bearer, body="{}"):
		self.test.assertEqual(
			(url, bearer, body), (u.READ_TOKEN_URL.format(repository=TIP_REPOSITORY), TIP_ACCESS, "{}")
		)
		if self.s["tip_read"] == "raise":
			raise urllib.error.URLError("refused")
		return self.s["tip_read"]


class RunTests(unittest.TestCase):
	def setUp(self):
		self.flags = []
		self.refuse = []
		saved = u.preflight
		self.addCleanup(setattr, u, "preflight", saved)
		u.preflight = lambda runner, installed, target, workdir, custom=None: {
			"flags": list(self.flags),
			"notes": [],
			"refuse": list(self.refuse),
			"frappe_range": ">=16.60.0,<17.0.0",
		}

	def go(self, dry_run=False, commit=APP_HEAD, **scenario):
		runner = FakeRunner(self, **scenario)
		config = u.Config(
			project="p",
			region="us-east1",
			build_id="this-build",
			prod_vm="prod-vm",
			prod_zone="us-east4-a",
			test_vm="test-vm",
			test_zone="us-central1-a",
			ssh_key="/k",
			dry_run=dry_run,
			commit=commit,
		)
		from contextlib import redirect_stdout
		from io import StringIO

		buffer = StringIO()
		with redirect_stdout(buffer):
			code = u.Orchestrator(config, runner=runner, now=lambda: NOW).run()
		runner.output = buffer.getvalue()
		last = runner.output.strip().splitlines()[-1]
		return code, last, runner

	def statuses(self, runner):
		return [r["status"] for r in runner.records]

	def test_a_clean_release_goes_test_then_prod_and_is_recorded(self):
		code, last, runner = self.go()
		self.assertEqual(code, 0)
		self.assertEqual(last, "UPSTREAM-AUTO: DONE installed frappe 16.61.0 and erpnext 16.61.0")
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])
		updates = [i for i, step in enumerate(runner.order) if step[0] == "update"]
		self.assertEqual(runner.order[updates[0] + 1], ("health", "test-vm"))
		self.assertEqual(runner.order[updates[1] + 1], ("health", "prod-vm"))
		self.assertEqual(self.statuses(runner)[0], "Running")
		self.assertEqual(self.statuses(runner)[-1], "Succeeded")
		self.assertIn("health 2026-12-01T02:45:10'", runner.healths[-1])
		self.assertEqual(
			runner.records[0]["pair"],
			{
				"frappe_from": "v16.61.0",
				"frappe_to": "v16.61.0",
				"erpnext_from": "v16.60.0",
				"erpnext_to": "v16.61.0",
			},
		)
		running = [r for r in runner.records if r["fields"].get("backup_dir")]
		self.assertEqual(running[-1]["fields"]["backup_dir"], "/b/pre-migrate-backups/20261201T094600Z")

	def test_it_holds_while_prod_is_behind_main(self):
		"""Since v1.877.0 a merge reaches prod only once its app-deploy-prod build is approved, and
		the pre-flight reads main's fixtures and hooks. Until prod runs the build's own commit, the
		run installs nothing, on TEST or prod, and says why."""
		code, last, runner = self.go(app_commit=OTHER_HEAD)
		self.assertEqual((code, runner.updates, runner.records), (0, [], []))
		self.assertTrue(
			last.startswith(
				"UPSTREAM-AUTO: SKIPPED prod runs erpnext_enhancements ddddddd and main is at ccccccc"
			),
			last,
		)
		self.assertIn("waiting for its prod approval", last)

	def test_a_commit_it_cannot_read_on_either_side_is_attention(self):
		unreadable = {"ls_remote": (128, "fatal: unable to access the repository\n")}
		for words, kwargs in (
			("this build names no commit", {"commit": "", **unreadable}),
			("this build names no commit", {"commit": "main", **unreadable}),
			("this build names no commit", {"commit": "", "ls_remote": "raise"}),
			("this build names no commit", {"commit": "", "ls_remote": (0, "")}),
			("this build names no commit", {"commit": "", "tip_read": "raise"}),
			(
				"this build names no commit",
				{"commit": "", "tip_repository": (1, "ERROR: PERMISSION_DENIED\n")},
			),
			("prod does not report which commit", {"app_commit": None}),
			("prod does not report which commit", {"app_commit": ""}),
		):
			with self.subTest(**{k: repr(v) for k, v in kwargs.items()}):
				code, last, runner = self.go(**kwargs)
				self.assertEqual((code, runner.updates), (1, []))
				self.assertTrue(last.startswith("UPSTREAM-AUTO: ATTENTION"), last)
				self.assertIn(words, last)

	def test_a_blank_commit_reads_mains_tip_from_github(self):
		"""Whether Cloud Build fills $COMMIT_SHA for the Pub/Sub trigger was not known when this was
		written. A blank one must not stop every night's run: the script reads main's tip itself and
		holds prod to that, and the log says which path it took."""
		code, last, runner = self.go(commit="")
		self.assertEqual(runner.ls_remotes, [["git", "ls-remote", u.APP_REPO, "refs/heads/main"]])
		self.assertEqual((code, runner.updates), (0, ["test-vm", "prod-vm"]))
		self.assertTrue(last.startswith("UPSTREAM-AUTO: DONE"), last)
		self.assertIn(
			"this build's commit of erpnext_enhancements: ccccccc (COMMIT_SHA is blank, so main's tip, read from GitHub)",
			runner.output,
		)
		# And prod behind that tip is held, exactly as with a commit the build named.
		code, last, runner = self.go(commit="", app_commit=OTHER_HEAD)
		self.assertEqual((code, runner.updates), (0, []))
		self.assertTrue(
			last.startswith("UPSTREAM-AUTO: SKIPPED prod runs erpnext_enhancements ddddddd"), last
		)

	def test_a_commit_the_build_names_is_used_without_asking_github(self):
		code, last, runner = self.go()
		self.assertEqual((code, runner.ls_remotes), (0, []))
		self.assertIn(
			"this build's commit of erpnext_enhancements: ccccccc (the build's COMMIT_SHA)", runner.output
		)

	class TipAnswers:
		"""Answers main_tip's four steps. `answers` overrides one by name: repository, access, read
		(http_post's text) or ls_remote; "raise" makes that step raise. Records every call."""

		def __init__(self, **answers):
			self.answers = {
				"repository": (0, f"WARNING: a gcloud notice\n{TIP_REPOSITORY}\n"),
				"access": (0, f"WARNING: a gcloud notice\n{TIP_ACCESS}\n"),
				"read": json.dumps({"token": TIP_READ, "expirationTime": "2026-12-01T10:44:50Z"}),
				"ls_remote": (0, f"{APP_HEAD}\trefs/heads/main\n"),
				**answers,
			}
			self.calls = []

		def _answer(self, step):
			if self.answers[step] == "raise":
				raise OSError(f"{step} failed")
			if isinstance(self.answers[step], BaseException):
				raise self.answers[step]
			return self.answers[step]

		def run(self, args, **kw):
			self.calls.append((args, kw))
			if args[:4] == ["gcloud", "builds", "triggers", "describe"]:
				return self._answer("repository")
			if args == ["gcloud", "auth", "print-access-token"]:
				return self._answer("access")
			if args[:2] == ["git", "ls-remote"]:
				return self._answer("ls_remote")
			raise AssertionError(f"unexpected command: {args}")

		def http_post(self, url, *, bearer, body="{}"):
			self.calls.append(([url], {"bearer": bearer, "body": body}))
			return self._answer("read")

	def _tip(self, **answers):
		"""(main_tip's answer, the runner); what main_tip told `say` is in runner.said."""
		runner = self.TipAnswers(**answers)
		runner.said = []
		return u.main_tip(runner, project="p", region="us-east1", say=runner.said.append), runner

	def test_main_tip_keeps_only_the_line_for_main(self):
		tip = APP_HEAD.upper()
		for answer, want in (
			((0, f"{APP_HEAD}\trefs/heads/main\n"), APP_HEAD),
			((0, f"warning: redirecting to https://github.com/x.git/\n{tip}\trefs/heads/main\n"), APP_HEAD),
			((0, f"{OTHER_HEAD}\trefs/heads/mainline\n"), ""),
			((0, "c" * 39 + "\trefs/heads/main\n"), ""),
			((0, ""), ""),
			((128, f"{APP_HEAD}\trefs/heads/main\n"), ""),
			("raise", ""),
		):
			with self.subTest(answer=answer):
				got, runner = self._tip(ls_remote=answer)
				self.assertEqual(got, want)
				args, kw = runner.calls[-1]
				self.assertEqual(args, ["git", "ls-remote", u.APP_REPO, "refs/heads/main"])
				self.assertEqual((kw["timeout"], kw["echo"], kw["env"]), (60, False, _tip_env()))

	def test_main_tip_signs_in_with_the_connections_read_token_and_shows_it_nowhere(self):
		"""Once the repository is private an anonymous read fails, so main_tip asks the Cloud Build
		connection for a read token for the repository its own trigger builds. Neither that token nor
		the access token that pays for it may be an argument (any process on the box can read
		those) or reach the build log."""
		got, runner = self._tip()
		self.assertEqual(got, APP_HEAD)
		(describe, d_kw), (access, a_kw), (post, p_kw), (ls_remote, l_kw) = runner.calls
		self.assertEqual(
			describe,
			[
				"gcloud",
				"builds",
				"triggers",
				"describe",
				"app-upstream-auto",
				"--project=p",
				"--region=us-east1",
				"--format=value(sourceToBuild.repository)",
			],
		)
		self.assertEqual(access, ["gcloud", "auth", "print-access-token"])
		self.assertEqual(
			(post, p_kw),
			(
				[f"https://cloudbuild.googleapis.com/v2/{TIP_REPOSITORY}:accessReadToken"],
				{"bearer": TIP_ACCESS, "body": "{}"},
			),
		)
		self.assertEqual(l_kw["env"], _tip_env())
		for args, kw in ((describe, d_kw), (access, a_kw), (ls_remote, l_kw)):
			self.assertFalse(kw["echo"], args)
			self.assertNotIn("stdin", kw)
			for secret in (TIP_ACCESS, TIP_READ, _tip_env()["GIT_CONFIG_VALUE_0"].split()[-1]):
				self.assertFalse(any(secret in a for a in args), (secret, args))

	def test_main_tip_gives_up_at_any_failed_step_and_never_reads_anonymously(self):
		"""Each refusal names its step in the build log (v1.880.0), with an exit code or an exception's
		type: a broken token path is then found from the log, not guessed at."""
		describe = (
			"reading the repository the app-upstream-auto trigger builds (gcloud builds triggers describe)"
		)
		access = "asking gcloud for this build's access token (gcloud auth print-access-token)"
		post = "asking the Cloud Build GitHub connection for a read token (accessReadToken)"
		answer = "reading the read token out of the connection's answer"
		forbidden = urllib.error.HTTPError(u.READ_TOKEN_URL, 403, "Forbidden", None, None)
		cases = {
			"trigger unreadable": (
				{"repository": (1, "ERROR: (gcloud.builds.triggers.describe) PERMISSION_DENIED\n")},
				f"{describe} exited 1",
			),
			"trigger names no repository": (
				{"repository": (0, "\n")},
				f"{describe} printed no repository of the Cloud Build GitHub connection",
			),
			"trigger names something else": (
				{"repository": (0, "infra-repo\n")},
				f"{describe} printed no repository of the Cloud Build GitHub connection",
			),
			"gcloud missing": ({"repository": "raise"}, f"{describe} raised OSError"),
			"no access token": (
				{"access": (1, "ERROR: (gcloud.auth.print-access-token) no credentials\n")},
				f"{access} exited 1",
			),
			"access token with a space": (
				{"access": (0, "not a token\n")},
				f"{access} printed nothing shaped like a token",
			),
			"read token unreachable": ({"read": "raise"}, f"{post} raised OSError"),
			"read token refused": ({"read": forbidden}, f"{post} raised HTTPError (HTTP 403)"),
			"read token answer not JSON": ({"read": "<html>"}, f"{answer} raised JSONDecodeError"),
			"read token answer without a token": (
				{"read": json.dumps({"error": {"code": 403}})},
				f"{answer} found no token of the expected shape in it",
			),
			"read token answer a list": (
				{"read": json.dumps(["x"])},
				f"{answer} found no token of the expected shape in it",
			),
			"read token with a quote": (
				{"read": json.dumps({"token": 'a"b'})},
				f"{answer} found no token of the expected shape in it",
			),
		}
		for name, (answers, step) in cases.items():
			with self.subTest(name):
				got, runner = self._tip(**answers)
				self.assertEqual(got, "")
				self.assertFalse([c for c in runner.calls if c[0][:2] == ["git", "ls-remote"]], runner.calls)
				self.assertEqual(runner.said, [f"main's tip could not be read from GitHub: {step}"])
				for secret in (TIP_ACCESS, TIP_READ, 'a"b', "not a token", "PERMISSION_DENIED", "Forbidden"):
					self.assertNotIn(secret, runner.said[0], name)
		# GitHub itself refusing, or answering without main, is the last step's failure.
		ls_remote = "reading main from GitHub with the read token (git ls-remote)"
		for answer, why in (
			((128, "remote: Repository not found.\nfatal: repository not found\n"), "exited 128"),
			((0, f"{OTHER_HEAD}\trefs/heads/mainline\n"), "printed no line for refs/heads/main"),
			("raise", "raised OSError"),
		):
			with self.subTest(ls_remote=answer):
				got, runner = self._tip(ls_remote=answer)
				self.assertEqual(got, "")
				self.assertEqual(
					runner.said, [f"main's tip could not be read from GitHub: {ls_remote} {why}"]
				)
		# Without a project and a region it cannot name the trigger, so it asks nothing at all.
		for project, region in (("", "us-east1"), ("p", ""), ("", "")):
			runner, said = self.TipAnswers(), []
			self.assertEqual(u.main_tip(runner, project=project, region=region, say=said.append), "")
			self.assertEqual(runner.calls, [])
			self.assertEqual(
				said,
				[
					"main's tip could not be read from GitHub: naming this build's trigger needs the project "
					"and the region, and one is blank"
				],
			)
		# Nobody to tell is no reason to fail.
		self.assertEqual(u.main_tip(self.TipAnswers(read="raise"), project="p", region="us-east1"), "")

	def test_a_tip_it_cannot_read_names_the_failed_step_in_the_runs_log(self):
		code, last, runner = self.go(commit="", tip_read="raise")
		self.assertTrue(last.startswith("UPSTREAM-AUTO: ATTENTION"), last)
		self.assertIn(
			"main's tip could not be read from GitHub: asking the Cloud Build GitHub connection for a read "
			"token (accessReadToken) raised URLError",
			runner.output,
		)

	def test_the_runner_hands_extra_environment_to_the_command_only(self):
		code, out = u.Runner().run(
			[
				sys.executable,
				"-c",
				"import os; print(os.environ['UPSTREAM_AUTO_TEST_VALUE'], os.environ.get('PATH') is not None)",
			],
			timeout=60,
			echo=False,
			env={"UPSTREAM_AUTO_TEST_VALUE": "handed"},
		)
		self.assertEqual((code, out.split()), (0, ["handed", "True"]))
		self.assertNotIn("UPSTREAM_AUTO_TEST_VALUE", os.environ)

	def test_the_repository_is_read_in_one_place(self):
		"""main_tip is the only reader of this repository in the file, and it reads signed in."""
		text = (REPO_ROOT / "infra" / "upstream_auto.py").read_text(encoding="utf-8")
		self.assertEqual(text.count("APP_REPO"), 2)  # the constant and main_tip's read
		self.assertEqual(text.count('"ls-remote"'), 1)
		self.assertEqual(text.count("sapphirefountains/erpnext_enhancements"), 1)
		self.assertEqual(text.count('"GIT_CONFIG_VALUE_0"'), 1)
		self.assertEqual(u.APP_REPO, "https://github.com/sapphirefountains/erpnext_enhancements.git")
		self.assertEqual(
			u.READ_TOKEN_URL, "https://cloudbuild.googleapis.com/v2/{repository}:accessReadToken"
		)
		self.assertEqual(u.UPSTREAM_TRIGGER, "app-upstream-auto")
		# The trigger it asks about is the one cloudbuild-upstream-auto.yaml runs under.
		self.assertIn(
			'name            = "app-upstream-auto"',
			(REPO_ROOT / "infra" / "upstream_schedule.tf").read_text(encoding="utf-8"),
		)

	def test_what_needs_a_person_still_alerts_while_prod_is_behind_main(self):
		"""The hold is SKIPPED, which sends no alert, and prod can be behind main for days while a
		deploy waits. Every check that needs a person must come before it, or a crash loop, a dirty tree
		or a half-finished update would skip in silence every night (re-review of #1562)."""
		loop = [{"unit": "frappe-bench.service", "active": "active", "restarts": 15, "active_for_s": 40}]
		sudo = "WARNING: deploy can still sudo a root shell on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)"
		half = {"prod-vm": ("16.61.0", "16.61.0"), "test-vm": ("16.61.0", "16.60.0")}
		cases = {
			"crash loop": ({"units": loop}, "restarted itself (15 automatic restarts)"),
			"wide sudo": (
				{"sudo_warnings": {"prod-vm": [sudo]}},
				"reaches more than its narrow sudo rules allow",
			),
			"dirty tree": (
				{"dirty": {"erpnext": ["erpnext/hooks.py"], "frappe": []}},
				"has changes to tracked files",
			),
			"drift": ({"db_versions": {"erpnext_enhancements": "1.849.1"}}, "Re-run app-deploy-prod"),
			"unreadable mark": (
				{"upstream": {"phase": "unreadable"}},
				"upstream-state on prod cannot be read",
			),
			"unfinished update": (
				{"upstream": self.MARK, "versions": self.DONE},
				"switched the code and never finished",
			),
			"code and database": (
				{"versions": half, "db": {"prod-vm": ("16.61.0", "16.60.0")}},
				"code and database disagree",
			),
		}
		for name, (scenario, words) in cases.items():
			with self.subTest(name):
				code, last, runner = self.go(app_commit=OTHER_HEAD, **scenario)
				self.assertEqual((code, runner.updates), (1, []))
				self.assertTrue(last.startswith("UPSTREAM-AUTO: ATTENTION"), last)
				self.assertIn(words, last)

	def test_an_approved_retry_goes_on_while_prod_is_behind_main(self):
		"""Finishing prod's half-switched frappe and erpnext with the tags a person approved after the
		failure is not held by a deploy waiting for approval: upstream does not move this app."""
		code, last, runner = self.go(
			upstream=self.MARK, versions=self.DONE, runs=self.late(), app_commit=OTHER_HEAD
		)
		self.assertEqual((code, runner.updates), (0, ["prod-vm"]), last)
		self.assertIn("approved Retry of an unfinished update, so it goes on", runner.output)
		self.assertIn("its pre-flight report describes main's customizations, not prod's", runner.output)

	def test_a_prod_deploy_approved_during_the_test_stage_keeps_prod_away(self):
		code, last, runner = self.go(after_test={"app_commit": OTHER_HEAD})
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertTrue(
			last.startswith(
				"UPSTREAM-AUTO: SKIPPED prod not started: prod runs erpnext_enhancements ddddddd"
			),
			last,
		)
		# GitHub is asked once a run, not again before prod.
		code, last, runner = self.go(commit="", after_test={"app_commit": OTHER_HEAD})
		self.assertEqual((len(runner.ls_remotes), runner.updates), (1, ["test-vm"]))
		self.assertEqual(runner.output.count("this build's commit of erpnext_enhancements:"), 1)

	def test_a_dry_run_notes_a_prod_behind_main_and_goes_on(self):
		code, last, runner = self.go(dry_run=True, app_commit=OTHER_HEAD)
		self.assertEqual((code, runner.updates), (0, []))
		self.assertTrue(last.startswith("UPSTREAM-AUTO: DONE dry run"), last)

	def test_the_commit_comes_from_the_build(self):
		env = {"PROJECT_ID": "p", "REGION": "r", "PROD_VM": "v", "PROD_ZONE": "z", "SSH_KEY_FILE": "/k"}
		self.assertEqual(u.Config.from_env({**env, "COMMIT": APP_HEAD.upper() + "\n"}).commit, APP_HEAD)
		self.assertEqual(u.Config.from_env(env).commit, "")
		yaml_text = (REPO_ROOT / "infra" / "cloudbuild-upstream-auto.yaml").read_text(encoding="utf-8")
		self.assertIn("      - 'COMMIT=$COMMIT_SHA'\n", yaml_text)

	def test_switched_off_does_nothing(self):
		code, last, runner = self.go(policy=_policy(enabled=False))
		self.assertEqual((code, runner.updates, runner.records), (0, [], []))
		self.assertTrue(last.startswith("UPSTREAM-AUTO: SKIPPED automatic updates are switched off"))

	def test_every_gate_keeps_it_away(self):
		cases = {
			"another build is running": {
				"ongoing": [{"id": "other", "substitutions": {"TRIGGER_NAME": "app-deploy-prod"}}]
			},
			"a build finished less than 30 minutes ago": {
				"recent": [{"id": "other", "substitutions": {"TRIGGER_NAME": "app-deploy-prod"}}]
			},
			"the bench's lock is held": {"lock": "held"},
			"the offsite backup is running": {"offsite": True},
			"UPD-16.60.2-16.60.0 is Failed": {
				"runs": [
					{
						"name": "UPD-16.60.2-16.60.0",
						"status": "Failed",
						"frappe_to": "v16.60.2",
						"erpnext_to": "v16.60.0",
					}
				]
			},
			"outside the update window": {"site_now": "2026-12-01 09:15:00.000000"},
		}
		for words, scenario in cases.items():
			with self.subTest(words):
				code, last, runner = self.go(**scenario)
				self.assertEqual((code, runner.updates), (0, []))
				self.assertTrue(last.startswith("UPSTREAM-AUTO: SKIPPED"), last)
				self.assertIn(words, last)

	def test_a_build_list_that_cannot_be_read_is_attention_not_a_silent_skip(self):
		class NoList(FakeRunner):
			def run(self, args, **kw):
				if args[:3] == ["gcloud", "builds", "list"]:
					return 1, "ERROR: (gcloud.builds.list) PERMISSION_DENIED"
				return super().run(args, **kw)

		config = u.Config(
			"p", "us-east1", "this-build", "prod-vm", "z", "test-vm", "z", "/k", False, APP_HEAD
		)
		runner = NoList(self)
		from contextlib import redirect_stdout
		from io import StringIO

		buffer = StringIO()
		with redirect_stdout(buffer):
			code = u.Orchestrator(config, runner=runner, now=lambda: NOW).run()
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn(
			"UPSTREAM-AUTO: ATTENTION could not list the running Cloud Build builds", buffer.getvalue()
		)

	def test_its_own_build_does_not_count_as_another(self):
		code, last, runner = self.go(ongoing=[{"id": "this-build"}])
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])

	def test_outside_the_window_queues_the_release(self):
		code, last, runner = self.go(site_now="2026-12-01 13:00:00.000000")
		self.assertEqual(self.statuses(runner), ["Queued"])

	def test_up_to_date_records_nothing(self):
		code, last, runner = self.go(versions={"prod-vm": ("16.61.0", "16.61.0")})
		self.assertEqual(
			(code, last, runner.records),
			(0, "UPSTREAM-AUTO: DONE up to date: frappe 16.61.0, erpnext 16.61.0", []),
		)

	def test_a_flagged_release_waits_and_installs_nothing(self):
		self.flags = ["erpnext: new patch x touches permissions (Custom DocPerm)."]
		code, last, runner = self.go()
		self.assertEqual((code, runner.updates, self.statuses(runner)), (0, [], ["Waiting for Approval"]))
		self.assertIn("FLAGGED", runner.records[0]["fields"]["preflight_report"])
		self.assertEqual(runner.records[0]["fields"]["flagged"], 1)

	def test_a_flagged_release_installs_when_holding_is_off_or_it_is_approved(self):
		self.flags = ["a flag"]
		code, last, runner = self.go(policy=_policy(hold_flagged=False))
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])
		approved = [
			{
				"name": "UPD-16.61.0-16.61.0",
				"status": "Approved",
				"frappe_to": "v16.61.0",
				"erpnext_to": "v16.61.0",
			}
		]
		code, last, runner = self.go(runs=approved)
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])

	def test_approve_each_holds_a_clean_release(self):
		code, last, runner = self.go(policy=_policy(approve_each=True))
		self.assertEqual((runner.updates, self.statuses(runner)), ([], ["Waiting for Approval"]))

	def test_a_skipped_release_stays_skipped(self):
		skipped = [
			{
				"name": "UPD-16.61.0-16.61.0",
				"status": "Skipped",
				"frappe_to": "v16.61.0",
				"erpnext_to": "v16.61.0",
			}
		]
		code, last, runner = self.go(runs=skipped)
		self.assertEqual((code, runner.updates, runner.records), (0, [], []))
		self.assertIn("was skipped by hand", last)

	def test_a_test_vm_that_is_down_holds_prod(self):
		code, last, runner = self.go(vm_status={"test-vm": "TERMINATED", "prod-vm": "RUNNING"})
		self.assertEqual((code, runner.updates, self.statuses(runner)), (0, [], ["Waiting for Approval"]))
		self.assertIn("test VM TERMINATED", runner.records[0]["fields"]["hold_reason"])

	def test_approving_sends_it_to_prod_without_test(self):
		approved = [
			{
				"name": "UPD-16.61.0-16.61.0",
				"status": "Approved",
				"frappe_to": "v16.61.0",
				"erpnext_to": "v16.61.0",
				"without_test": 1,
			}
		]
		code, last, runner = self.go(runs=approved, vm_status={"test-vm": "NOT_FOUND", "prod-vm": "RUNNING"})
		self.assertEqual((code, runner.updates), (0, ["prod-vm"]))
		self.assertIn(
			"not run: the test VM is NOT_FOUND (approved for prod without test)",
			runner.records[0]["fields"]["test_result"],
		)

	def test_go_without_test_when_settings_say_so(self):
		code, last, runner = self.go(
			policy=_policy(test_policy=u.TEST_SKIP), vm_status={"test-vm": "TERMINATED", "prod-vm": "RUNNING"}
		)
		self.assertEqual(runner.updates, ["prod-vm"])

	def test_a_test_vm_failure_never_writes_prods_way_back(self):
		# Re-review of #1541: the record's backup and commits are prod's way back. A test VM's go to
		# the log, or a Retry after a test failure would keep them as prod's.
		code, last, runner = self.go(update_code={"test-vm": 1})
		failed_record = runner.records[-1]
		self.assertEqual(failed_record["status"], "Failed")
		self.assertNotIn("backup_dir", failed_record["fields"])
		self.assertNotIn("previous_commits", failed_record["fields"])
		self.assertIn("The test VM's own backup: /b/pre-migrate-backups/20261201T094600Z", failed_record["log"])
		# Retry, then prod fails: the record gets prod's own.
		code, last, runner = self.go(runs=self.approved(without_test=0), update_code={"prod-vm": 1})
		failed_record = runner.records[-1]
		self.assertEqual(failed_record["status"], "Failed")
		self.assertEqual(failed_record["fields"]["backup_dir"], "/b/pre-migrate-backups/20261201T094600Z")
		self.assertEqual(failed_record["fields"]["previous_commits"], f"erpnext {'b' * 40}, frappe {'a' * 40}")
		self.assertNotIn("rerun", failed_record["fields"])

	def test_a_failed_test_update_stops_before_prod(self):
		code, last, runner = self.go(update_code={"test-vm": 1})
		self.assertEqual((code, runner.updates), (1, ["test-vm"]))
		self.assertEqual(last, "UPSTREAM-AUTO: FAILED the update failed on test (exit 1)")
		self.assertEqual(self.statuses(runner)[-1], "Failed")

	def test_an_unhealthy_test_site_stops_before_prod(self):
		code, last, runner = self.go(
			health={"test-vm": {"new_error_kinds": [{"method": "ImportError in hooks", "count": 3}]}}
		)
		self.assertEqual((code, runner.updates), (1, ["test-vm"]))
		self.assertIn("new kinds of Error Log appeared: ImportError in hooks (x3)", last)

	def test_a_failed_prod_update_is_recorded_with_the_way_back(self):
		code, last, runner = self.go(update_code={"prod-vm": 2})
		self.assertEqual((code, runner.updates), (1, ["test-vm", "prod-vm"]))
		failed = runner.records[-1]
		self.assertEqual(failed["status"], "Failed")
		self.assertEqual(failed["fields"]["backup_dir"], "/b/pre-migrate-backups/20261201T094600Z")
		self.assertIn("frappe " + "a" * 40, failed["fields"]["previous_commits"])
		self.assertIn("UPSTREAM UPDATE FAILED", failed["log"])

	def test_every_health_failure_on_prod_is_a_failure(self):
		cases = {
			"did not answer /api/method/ping": {"web_down": True},
			"erpnext reports 16.60.0, not 16.61.0": {"versions": {"frappe": "16.61.0", "erpnext": "16.60.0"}},
			"DocTypes were deleted during the update": {"deleted_doctypes": ["Project Scope of Work"]},
			"ERPNext could not be asked": {"error": "ImportError: cannot import name"},
		}
		for words, health in cases.items():
			with self.subTest(words):
				code, last, runner = self.go(health={"prod-vm": health})
				self.assertEqual(code, 1)
				self.assertTrue(
					last.startswith("UPSTREAM-AUTO: FAILED updated, but the health check failed on prod"),
					last,
				)
				self.assertIn(words, last)
				self.assertEqual(self.statuses(runner)[-1], "Failed")

	def test_recurring_errors_do_not_fail_the_health_check(self):
		code, last, runner = self.go(
			health={"prod-vm": {"recurring_errors": [{"method": "Offsite Backup: prune failed", "count": 1}]}}
		)
		self.assertEqual(code, 0)

	def test_a_deploy_that_starts_during_the_test_run_keeps_prod_away(self):
		runner_holder = {}

		class Busy(FakeRunner):
			def run(self, args, **kw):
				if args[:3] == ["gcloud", "builds", "list"] and "--ongoing" in args and self.updates:
					return 0, json.dumps([{"id": "d", "substitutions": {"TRIGGER_NAME": "app-deploy-prod"}}])
				return super().run(args, **kw)

		config = u.Config(
			"p", "us-east1", "this-build", "prod-vm", "z", "test-vm", "z", "/k", False, APP_HEAD
		)
		runner = Busy(self)
		runner_holder["r"] = runner
		from contextlib import redirect_stdout
		from io import StringIO

		with redirect_stdout(StringIO()):
			code = u.Orchestrator(config, runner=runner, now=lambda: NOW).run()
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertEqual(self.statuses(runner)[-1], "Queued")

	def test_prod_unreachable_is_attention_and_changes_nothing(self):
		code, last, runner = self.go(state_fails={"prod-vm"})
		self.assertEqual((code, runner.updates, runner.records), (1, [], []))
		self.assertTrue(last.startswith("UPSTREAM-AUTO: ATTENTION could not read prod's state"), last)

	def test_a_dry_run_installs_nothing_even_through_closed_gates(self):
		code, last, runner = self.go(dry_run=True, ongoing=[{"id": "other"}], policy=_policy(enabled=False))
		self.assertEqual((code, runner.updates), (0, []))
		self.assertEqual(
			last, "UPSTREAM-AUTO: DONE dry run: would install; the health check as it runs now: healthy"
		)
		self.assertIn("health", [step[0] for step in runner.order])
		self.assertTrue(runner.records[0]["dry_run"])
		self.flags = ["a flag"]
		code, last, runner = self.go(dry_run=True)
		self.assertTrue(
			last.startswith(
				"UPSTREAM-AUTO: DONE dry run: would wait for approval: the pre-flight report flagged it"
			),
			last,
		)
		self.assertEqual(runner.updates, [])

	def test_a_bad_pin_is_attention(self):
		code, last, runner = self.go(policy=_policy(pin_frappe="version-16"))
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("ATTENTION", last)

	def test_a_pin_holds_a_release_back(self):
		code, last, runner = self.go(policy=_policy(pin_erpnext="v16.60.0"))
		self.assertEqual((code, runner.updates), (0, []))
		self.assertIn("up to date", last)

	def approved(self, **extra):
		return [
			{
				"name": "UPD-16.61.0-16.61.0",
				"status": "Approved",
				"frappe_to": "v16.61.0",
				"erpnext_to": "v16.61.0",
				**extra,
			}
		]

	# 1: code ahead of its database with no mark: nothing says who switched it, so a person finishes it.
	def test_code_ahead_of_its_database_with_no_mark_is_finished_by_hand(self):
		half = {"prod-vm": ("16.61.0", "16.61.0"), "test-vm": ("16.61.0", "16.60.0")}
		db = {"prod-vm": ("16.61.0", "16.60.0")}
		code, last, runner = self.go(versions=half, db=db, runs=self.approved())
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("No mark from `bench_update.sh upstream` says how this happened", last)
		self.assertIn("finish it by hand with `bench_update.sh upstream v16.61.0 v16.61.0`", last)

	def test_code_and_database_that_disagree_without_a_retry_need_a_person(self):
		half = {"prod-vm": ("16.61.0", "16.61.0"), "test-vm": ("16.61.0", "16.60.0")}
		db = {"prod-vm": ("16.61.0", "16.60.0")}
		for runs in ([], self.approved(status="Waiting for Approval")):
			code, last, runner = self.go(versions=half, db=db, runs=runs)
			self.assertEqual((code, runner.updates, runner.records), (1, [], []))
			self.assertIn("ATTENTION prod's code and database disagree", last)
			self.assertIn("database 16.61.0 / 16.60.0", last)
		# Every night after reports it, never "up to date".
		code, last, runner = self.go(versions=half, db=db, dry_run=True)
		self.assertIn("ATTENTION prod's code and database disagree", last)

	# 2: the switch and a Skip are read again before prod, and Skip is final.
	def test_switching_off_during_the_test_stage_keeps_prod_away(self):
		code, last, runner = self.go(after_test={"policy": _policy(enabled=False)})
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertIn("prod not started: automatic updates were switched off during the test stage", last)
		self.assertEqual(self.statuses(runner)[-1], "Queued")

	def test_a_skip_during_the_test_stage_keeps_prod_away_and_stays_skipped(self):
		skipped_now = [
			{
				"name": "UPD-16.61.0-16.61.0",
				"status": "Skipped",
				"frappe_to": "v16.61.0",
				"erpnext_to": "v16.61.0",
			}
		]
		code, last, runner = self.go(after_test={"runs": skipped_now}, skip_when="Queued")
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertIn("skipped by hand during the test stage", last)
		self.assertNotIn("Succeeded", self.statuses(runner))

	def test_a_skip_that_lands_before_the_running_record_stops_the_run(self):
		code, last, runner = self.go(skip_when="Running")
		self.assertEqual((code, runner.updates), (0, []))
		self.assertIn("is Skipped; nothing was started", last)

	# 3: the health check covers /login and a hashed bundle.
	def test_the_health_check_fails_on_login_and_on_the_bundle(self):
		bundle = "/assets/frappe/dist/js/desk.bundle.ABC123.js"
		cases = {
			"/login answered 500, not 200": {"login": 500},
			"is named in assets.json but is not on disk": {
				"assets": {"path": bundle, "on_disk": False, "status": 404}
			},
			"answered 404 through nginx, not 200": {
				"assets": {"path": bundle, "on_disk": True, "status": 404}
			},
			"no bundle could be read from assets.json": {
				"assets": {"error": "assets.json could not be read"}
			},
		}
		for words, scenario in cases.items():
			with self.subTest(words):
				code, last, runner = self.go(**scenario)
				self.assertEqual((code, runner.updates), (1, ["test-vm"]))
				self.assertIn(words, last)

	# 4: a dirty tree is a person's job, and a refusal before the backup is "not started".
	def test_a_dirty_tree_needs_a_person_and_starts_nothing(self):
		code, last, runner = self.go(dirty={"erpnext": ["erpnext/hooks.py"], "frappe": []})
		self.assertEqual((code, runner.updates, runner.records), (1, [], []))
		self.assertIn("ATTENTION apps/erpnext has changes to tracked files (erpnext/hooks.py)", last)

	def test_an_update_that_refused_before_changing_anything_is_not_a_failure(self):
		refusals = {
			"apps/erpnext has changes to tracked files; nothing was changed.": "bench_update.sh: apps/erpnext has changes to tracked files; nothing was changed. See them with: git status\n",
			"this run migrated nothing and switched no app": "bench_update.sh: PRE-MIGRATE BACKUP FAILED: only 10 MB free\nbench_update.sh: this run migrated nothing and switched no app; stopping here.\n",
			"flock: timeout while waiting to get lock": "flock: timeout while waiting to get lock\n",
		}
		for words, out in refusals.items():
			for vm in ("test-vm", "prod-vm"):
				with self.subTest(words=words, vm=vm):
					code, last, runner = self.go(update_code={vm: 1}, update_out={vm: out})
					self.assertEqual(code, 1)
					self.assertIn("ATTENTION", last)
					self.assertIn("the update did not start, nothing was changed", last)
					self.assertNotIn("Failed", self.statuses(runner))
					self.assertEqual(self.statuses(runner)[-1], "Queued")

	def test_a_switched_code_failure_is_a_failure_even_with_a_refusal_line_earlier(self):
		out = (
			"bench_update.sh: note: nothing was changed by the fetch\n"
			"bench_update.sh: UPSTREAM UPDATE FAILED after the code was switched; the bench was not restarted.\n"
		)
		code, last, runner = self.go(update_code={"prod-vm": 1}, update_out={"prod-vm": out})
		self.assertEqual(self.statuses(runner)[-1], "Failed")

	# 5: a retry's health check counts errors from its first attempt as new.
	def test_a_retry_passes_its_first_attempts_start_to_the_health_check(self):
		code, last, runner = self.go(runs=self.approved(first_started_on="2026-11-28 02:50:01.000000"))
		self.assertEqual(code, 0, last)
		self.assertTrue(
			all(h.endswith("health 2026-12-01T02:45:10 2026-11-28T02:50:01'; fi") for h in runner.healths),
			runner.healths,
		)
		code, last, runner = self.go()
		self.assertTrue(
			all(h.endswith("health 2026-12-01T02:45:10'; fi") for h in runner.healths), runner.healths
		)

	# 6: no silent installs, no silent killed builds.
	def test_no_vm_is_touched_when_the_running_record_cannot_be_written(self):
		code, last, runner = self.go(record_fails={"Running"})
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("ATTENTION the Running record could not be written", last)

	def test_a_record_left_running_needs_a_person(self):
		code, last, runner = self.go(runs=self.approved(status="Running"))
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn(
			"ATTENTION UPD-16.61.0-16.61.0 is still Running from a build that ended without finishing", last
		)

	def test_prod_is_not_started_without_the_time_for_it(self):
		# Cloud Build started this build 5000 s ago (the image pull, the source fetch, a slow test
		# stage): an update and a health check no longer fit in what is left of its 7800 s.
		code, last, runner = self.go(build_start="2026-12-01T07:45:00Z")
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertIn("of the build's 10800 s are left", last)

	# 8: a migrate the bench's lock does not see.
	def test_a_running_migrate_keeps_it_away(self):
		code, last, runner = self.go(busy="a migrate holds sites/erp.example/locks/bench_migrate.lock")
		self.assertEqual((code, runner.updates), (0, []))
		self.assertIn("SKIPPED a migrate holds", last)

	# 9: a refusal is not a hold an approval can lift.
	def test_a_refused_pair_never_installs_even_approved(self):
		self.refuse = ["ERPNext 16.61.0 declares frappe >=16.62.0,<17.0.0, which 16.61.0 is not"]
		for runs in ([], self.approved(without_test=1)):
			code, last, runner = self.go(runs=runs)
			self.assertEqual((code, runner.updates), (1, []))
			self.assertIn("ATTENTION refused: ERPNext 16.61.0 declares", last)
			self.assertIn("Refused", runner.records[0]["fields"]["hold_reason"])

	# 10b: Retry is not Approve.
	def test_a_retry_with_the_test_vm_down_waits_for_approve(self):
		code, last, runner = self.go(
			runs=self.approved(without_test=0), vm_status={"test-vm": "NOT_FOUND", "prod-vm": "RUNNING"}
		)
		self.assertEqual((code, runner.updates, self.statuses(runner)), (0, [], ["Waiting for Approval"]))
		self.assertIn("Approve sends it to prod untested", runner.records[0]["fields"]["hold_reason"])

	# Follow-up A: the bench's units, read before anything starts and watched after each restart.
	def test_a_bench_that_restarted_itself_recently_needs_a_person(self):
		loop = [{"unit": "frappe-bench.service", "active": "active", "restarts": 15, "active_for_s": 40}]
		code, last, runner = self.go(units=loop)
		self.assertEqual((code, runner.updates, runner.records), (1, [], []))
		self.assertIn("ATTENTION frappe-bench.service restarted itself (15 automatic restarts)", last)
		self.assertIn("journalctl -u frappe-bench.service", last)

	def test_every_crash_looping_unit_is_named(self):
		loop = [
			{"unit": "frappe-bench.service", "active": "active", "restarts": 3, "active_for_s": 40},
			{"unit": "frappe-bench-frappe-web.service", "active": "active", "restarts": 9, "active_for_s": 20},
		]
		code, last, runner = self.go(units=loop)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("frappe-bench.service restarted itself (3 automatic restarts)", last)
		self.assertIn("frappe-bench-frappe-web.service restarted itself (9 automatic restarts)", last)

	def test_a_vm_script_older_than_main_says_so(self):
		code, last, runner = self.go(units=None)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("prod's bench_update.sh is older than main", last)
		code, last, runner = self.go(watch="missing")
		self.assertEqual((code, runner.updates), (1, ["test-vm"]))
		self.assertIn("test-vm's bench_update.sh is older than main", last)

	def test_a_bench_restarted_by_hand_recently_only_waits(self):
		fresh = [{"unit": "frappe-bench.service", "active": "active", "restarts": 0, "active_for_s": 300}]
		code, last, runner = self.go(units=fresh)
		self.assertEqual((code, runner.updates), (0, []))
		self.assertIn("SKIPPED frappe-bench.service was restarted 5 min ago; waiting for it to settle", last)

	def test_units_that_are_down_or_unreadable_need_a_person(self):
		cases = {
			"frappe-bench.service is failed on prod": [
				{"unit": "frappe-bench.service", "active": "failed", "restarts": 3, "active_for_s": -1}
			],
			"the bench's systemd units could not be read": [],
			"uptime or restart count could not be read": [
				{"unit": "frappe-bench.service", "active": "active", "restarts": -1, "active_for_s": 999999}
			],
		}
		for words, units in cases.items():
			with self.subTest(words):
				code, last, runner = self.go(units=units)
				self.assertEqual((code, runner.updates), (1, []))
				self.assertIn(words, last)

	def test_a_deploy_account_wider_than_its_sudo_rules_needs_a_person(self):
		"""bench-run's branch warns when the deploy account can still sudo a root shell, or is back in
		docker, lxd or disk (v1.871.0). On prod's `state` that is ATTENTION before anything installs,
		so it reaches the alert and the email, not only a build log; a dry run notes it."""
		lines = {
			"root shell": "WARNING: deploy can still sudo a root shell on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)",
			"groups": "WARNING: deploy is in docker, lxd or disk, which reach root without sudo (infra/docs/deploy-sudo.md)",
		}
		for name, line in lines.items():
			with self.subTest(name):
				code, last, runner = self.go(sudo_warnings={"prod-vm": [line]})
				self.assertEqual((code, runner.updates), (1, []))
				self.assertIn("ATTENTION the deploy account reaches more than its narrow sudo rules allow", last)
				self.assertIn(line, last)
		code, last, runner = self.go(sudo_warnings={"test-vm": [lines["groups"]]})
		self.assertEqual(code, 0, last)
		self.assertTrue(all(line.startswith(u.SUDO_WARNINGS) for line in lines.values()))
		self.assertTrue(
			all(start in u.ROOT_SHELL_WARNING for start in u.SUDO_WARNINGS), "the prefixes are the warnings' own"
		)

	def test_a_crash_loop_that_starts_during_the_test_stage_keeps_prod_away(self):
		loop = [
			{"unit": "frappe-bench-frappe-web.service", "active": "active", "restarts": 2, "active_for_s": 30}
		]
		code, last, runner = self.go(after_test={"units": loop})
		self.assertEqual((code, runner.updates), (1, ["test-vm"]))
		self.assertIn("ATTENTION prod not started: frappe-bench-frappe-web.service restarted itself", last)
		self.assertEqual(self.statuses(runner)[-1], "Queued")

	def test_local_changes_that_appear_during_the_test_stage_need_a_person(self):
		# Review 3 of #1541: the check before prod downgraded this to SKIPPED, with no email.
		code, last, runner = self.go(after_test={"dirty": {"erpnext": ["erpnext/hooks.py"], "frappe": []}})
		self.assertEqual((code, runner.updates), (1, ["test-vm"]))
		self.assertIn("ATTENTION prod not started: apps/erpnext has changes to tracked files", last)

	def test_a_unit_restarted_by_hand_during_the_test_stage_only_waits(self):
		fresh = [{"unit": "frappe-bench.service", "active": "active", "restarts": 0, "active_for_s": 120}]
		code, last, runner = self.go(after_test={"units": fresh})
		self.assertEqual((code, runner.updates), (0, ["test-vm"]))
		self.assertIn("SKIPPED prod not started: frappe-bench.service was restarted 2 min ago", last)

	def test_the_health_watch_fails_on_a_restart(self):
		before = [{"unit": "frappe-bench.service", "active": "active", "restarts": 0, "active_for_s": 200}]
		cases = {
			"restarted itself during the 300 s watch (0 -> 2 automatic restarts)": {
				"before": before,
				"after": [dict(before[0], restarts=2, active_for_s=20)],
			},
			"started again during the 300 s watch": {
				"before": before,
				"after": [dict(before[0], active_for_s=20)],
			},
			"frappe-bench.service is activating": {
				"before": before,
				"after": [dict(before[0], active="activating")],
			},
			"could not be read after the update": {"before": before, "after": []},
			# The update's restart set the count to 0: a unit already at 1 when the watch began
			# crashed between that restart and the watch.
			"restarted itself after the update's restart (1 automatic restarts)": {
				"before": [dict(before[0], restarts=1)],
				"after": [dict(before[0], restarts=1, active_for_s=500)],
			},
			"restart count or uptime could not be read after the update": {
				"before": before,
				"after": [dict(before[0], active_for_s=-1)],
			},
		}
		for words, watch in cases.items():
			with self.subTest(words):
				code, last, runner = self.go(watch=watch)
				self.assertEqual((code, runner.updates), (1, ["test-vm"]))
				self.assertIn(words, last)

	def test_a_dry_run_does_not_count_an_old_restart(self):
		# Prod as it stands restarted itself once, weeks ago, and has been up since: no update's
		# restart reset its count, so the count means nothing to a dry run's look (re-review of #1541).
		old = [{"unit": "frappe-bench.service", "active": "active", "restarts": 1, "active_for_s": 999999}]
		code, last, runner = self.go(dry_run=True, units=old, watch={"before": old, "after": old})
		self.assertIn("the health check as it runs now: healthy", last)

	def test_the_health_call_has_time_for_the_watch(self):
		# The worst case of `health`: 36 pings of up to 10 s with 5 s between, the 300 s watch, the
		# ping and /login again (10 s and 30 s), the bundle (20 s), and ssh plus `bench execute`.
		self.assertGreaterEqual(u.HEALTH_BUDGET_S, 36 * (10 + 5) + 300 + 10 + 30 + 20 + 120)
		source = (INFRA / "upstream_auto.py").read_text(encoding="utf-8")
		self.assertIn("frappe_command(subcommand), echo=False, timeout=HEALTH_BUDGET_S", source)

	# Follow-up B: an update that switched the code and never finished, even with the versions stamped.
	def test_an_unfinished_upstream_with_stamped_versions_needs_a_person(self):
		marker = {"phase": "started", "frappe": "v16.61.0", "erpnext": "v16.61.0", "at": "20261201T094600Z"}
		done_db = {"prod-vm": ("16.61.0", "16.61.0"), "test-vm": ("16.61.0", "16.60.0")}
		code, last, runner = self.go(upstream=marker, versions=done_db)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn(
			"the last `bench_update.sh upstream` (frappe v16.61.0, erpnext v16.61.0, started 20261201T094600Z)",
			last,
		)
		self.assertIn(
			"No Platform Update names that pair: finish it by hand with `bench_update.sh upstream v16.61.0 v16.61.0`",
			last,
		)
		self.assertIn("run `bench_update.sh clear-mark` on prod", last)

	# The night before, at 02:40 site time (09:40 UTC), this automation started the update, and
	# `upstream` marked it at 09:46 UTC on prod. Prod's mark names the commits it started from.
	MARK = {
		"phase": "started",
		"frappe": "v16.61.0",
		"erpnext": "v16.61.0",
		"at": "20261130T094600Z",
		"was_frappe": "c" * 40,
		"was_erpnext": "d" * 40,
		"backup": "20261130T094500Z",
	}
	DONE = {"prod-vm": ("16.61.0", "16.61.0"), "test-vm": ("16.61.0", "16.60.0")}

	def late(self, **extra):
		# The operations manager pressed Retry at 08:00 site time (15:00 UTC), after the 09:46 UTC mark.
		return self.approved(
			frappe_from="v16.61.0",
			erpnext_from="v16.60.0",
			first_started_on="2026-11-30 02:40:00",
			started_on="2026-11-30 02:40:00",
			approved_on="2026-11-30 08:00:00",
			**extra,
		)

	def test_a_retry_of_a_late_failure_reruns_upstream_on_prod_with_the_records_pair(self):
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=self.late())
		self.assertEqual(code, 0, last)
		# No test stage: it ran when this update started, and cannot reproduce prod's state.
		self.assertEqual(runner.updates, ["prod-vm"])
		self.assertEqual(runner.records[0]["pair"]["erpnext_from"], "v16.60.0")
		self.assertIn("finishes prod's interrupted update", runner.records[0]["fields"]["test_result"])
		self.assertEqual(self.statuses(runner)[-1], "Succeeded")
		# The record's way back is the first attempt's, from the mark, not this run's own: the
		# switched commits and a backup of the half-migrated database (re-review of #1541).
		healthy = next(r for r in runner.records if r["log"].startswith("prod: updated and healthy"))
		self.assertEqual(healthy["fields"]["backup_dir"], "/b/pre-migrate-backups/20261130T094500Z")
		self.assertEqual(healthy["fields"]["previous_commits"], f"erpnext {'d' * 40}, frappe {'c' * 40}")
		self.assertEqual(healthy["fields"]["rerun"], 1)
		self.assertIn("/b/pre-migrate-backups/20261201T094600Z", healthy["log"])

	def test_a_retry_of_prods_interrupted_update_goes_with_the_test_vm_down(self):
		# Review 3 of #1541: Retry sets without_test=0, and TEST NOT_FOUND held it for a second press.
		code, last, runner = self.go(
			upstream=self.MARK,
			versions=self.DONE,
			runs=self.late(without_test=0),
			vm_status={"test-vm": "NOT_FOUND", "prod-vm": "RUNNING"},
		)
		self.assertEqual((code, runner.updates), (0, ["prod-vm"]), last)
		self.assertEqual(self.statuses(runner)[-1], "Succeeded")

	def test_an_approval_given_before_someone_elses_run_failed_reruns_nothing(self):
		# Approved (without test) at 03:00 site time on 11-29, never started by this automation; the
		# manual trigger ran the pair on 11-30 and failed after the switch.
		runs = self.approved(
			frappe_from="v16.61.0",
			erpnext_from="v16.60.0",
			without_test=1,
			approved_on="2026-11-29 03:00:00",
		)
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=runs)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("was approved before that update stopped, so that approval is not a decision", last)
		self.assertIn("bench_update.sh clear-mark", last)

	def test_this_automations_start_alone_is_no_decision(self):
		# Re-review of #1541: the automation started the pair at 02:40, the test VM updated, prod was
		# skipped, and a person's manual prod run failed at 09:46 UTC. No one decided after that.
		runs = self.approved(started_on="2026-11-30 02:40:00", approved_on="2026-11-29 03:00:00")
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=runs)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("is not a decision about its failure", last)

	def test_an_old_automation_start_is_not_this_update(self):
		runs = self.approved(started_on="2026-11-28 02:40:00", approved_on="2026-11-28 08:00:00")
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=runs)
		self.assertEqual((code, runner.updates), (1, []))

	def test_an_approval_after_the_failure_reruns_it(self):
		# 08:00 site time on 11-30 is 15:00 UTC, after the 09:46 UTC mark: a person decided knowing.
		runs = self.approved(frappe_from="v16.61.0", erpnext_from="v16.60.0", approved_on="2026-11-30 08:00:00")
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=runs)
		self.assertEqual((code, runner.updates), (0, ["prod-vm"]), last)

	def test_a_restored_update_leaves_a_stale_mark_that_does_not_stop_the_run(self):
		# Restored by hand onto the commits the mark names (the stand-in's prod is on a*40/b*40),
		# with the database restored too: code and database agree.
		mark = dict(self.MARK, was_frappe="a" * 40, was_erpnext="b" * 40)
		code, last, runner = self.go(upstream=mark)
		self.assertEqual((code, runner.updates), (0, ["test-vm", "prod-vm"]), last)
		# Restored onto other commits: the mark stands, and the text says how to clear it.
		code, last, runner = self.go(upstream=self.MARK)
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("run `bench_update.sh clear-mark` on prod", last)

	def test_a_finish_whose_mark_was_not_written_does_not_stop_the_run(self):
		succeeded = self.approved(status="Succeeded")
		code, last, runner = self.go(upstream=self.MARK, versions=self.DONE, runs=succeeded)
		self.assertEqual((code, runner.updates), (0, []), last)
		self.assertIn("DONE up to date: frappe 16.61.0, erpnext 16.61.0", last)

	def test_the_attention_text_names_the_button_that_works(self):
		marker = {"phase": "started", "frappe": "v16.61.0", "erpnext": "v16.61.0", "at": "20261201T094600Z"}
		for status, words in (
			("Failed", "Press Retry on UPD-16.61.0-16.61.0"),
			("Waiting for Approval", "Press Approve on UPD-16.61.0-16.61.0"),
			("Queued", "Press Approve on UPD-16.61.0-16.61.0"),
		):
			with self.subTest(status):
				code, last, runner = self.go(upstream=marker, runs=self.approved(status=status))
				if status == "Failed":
					# A Failed record blocks first (SKIPPED, nothing new to report: the operations manager was emailed when
					# it failed); the button text is the one `_what_to_press` gives, checked below.
					self.assertEqual(code, 0)
					self.assertIn("is Failed", last)
				else:
					self.assertEqual(code, 1)
					self.assertIn(words, last)
		self.assertIn(
			"Press Retry",
			u._what_to_press({"name": "X", "status": "Failed"}, {"frappe": "v1", "erpnext": "v2"}),
		)
		self.assertIn(
			"so no button reruns it",
			u._what_to_press(
				{"name": "X", "status": "Skipped"}, {"frappe": "v16.61.0", "erpnext": "v16.61.0"}
			),
		)

	def test_a_finished_marker_or_none_changes_nothing(self):
		for marker in (
			{},
			{"phase": "finished", "frappe": "v16.61.0", "erpnext": "v16.60.0", "at": "20261130T094600Z"},
		):
			code, last, runner = self.go(upstream=marker)
			self.assertEqual((code, runner.updates), (0, ["test-vm", "prod-vm"]), marker)

	def test_an_unreadable_marker_needs_a_person(self):
		code, last, runner = self.go(upstream={"phase": "unreadable"})
		self.assertEqual((code, runner.updates), (1, []))
		self.assertIn("upstream-auto/upstream-state on prod cannot be read", last)

	# Follow-up C: every installed app, not only frappe and erpnext.
	def test_another_apps_code_and_database_that_disagree_need_a_person(self):
		code, last, runner = self.go(db_versions={"erpnext_enhancements": "1.849.1"})
		self.assertEqual((code, runner.updates, runner.records), (1, [], []))
		self.assertIn("erpnext_enhancements (code 1.868.0, database 1.849.1)", last)
		self.assertIn("Re-run app-deploy-prod", last)

	def test_an_app_the_database_does_not_know_is_not_drift(self):
		code, last, runner = self.go(code_versions={"not_installed_app": "0.0.1"})
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])

	# Follow-up F: no start time, the budget counts from the script.
	def test_an_unreadable_build_start_counts_from_now(self):
		code, last, runner = self.go(build_start="")
		self.assertEqual(runner.updates, ["test-vm", "prod-vm"])

	def test_cloud_builds_start_time_keeps_its_nanoseconds(self):
		self.assertEqual(
			u.parse_time("2026-12-01T09:44:50.123456789Z"),
			dt.datetime(2026, 12, 1, 9, 44, 50, 123456, tzinfo=UTC),
		)
		code, last, runner = self.go(build_start="2026-12-01T07:45:00.987654321Z")
		self.assertIn("of the build's 10800 s are left", last)

	def test_a_start_time_that_raises_still_ends_on_the_line_the_alert_reads(self):
		code, last, runner = self.go(build_start="raise")
		self.assertEqual((code, runner.updates), (1, []))
		self.assertEqual(last, "UPSTREAM-AUTO: ATTENTION OSError: gcloud is not installed")

	def test_the_final_line_is_what_the_alert_watches_for(self):
		filter_text = SCHEDULE_TF.read_text(encoding="utf-8")
		for kind in ("FAILED", "ATTENTION"):
			self.assertIn(f'textPayload:\\"UPSTREAM-AUTO: {kind}\\"', filter_text)
		source = (INFRA / "upstream_auto.py").read_text(encoding="utf-8")
		self.assertIn('print(f"UPSTREAM-AUTO: {outcome.kind} {outcome.message}"', source)


# =============================================================================================
# The wiring


class WiringTests(unittest.TestCase):
	def test_the_statuses_are_the_doctypes(self):
		from erpnext_enhancements.platform_updates import rules

		self.assertEqual(u.STATUSES, rules.STATUSES)
		self.assertEqual(u.BLOCKING, rules.BLOCKING)
		self.assertEqual((u.TEST_HOLD, u.TEST_SKIP), (rules.TEST_HOLD, rules.TEST_SKIP))
		self.assertEqual(u.MARKER, rules.MARKER)
		doctype = json.loads(
			(APP / "platform_updates/doctype/platform_update/platform_update.json").read_text(
				encoding="utf-8"
			)
		)
		status = next(f for f in doctype["fields"] if f["fieldname"] == "status")
		self.assertEqual(tuple(status["options"].split("\n")), u.STATUSES)

	def test_the_build_file_runs_the_script_with_settings_from_substitutions(self):
		text = AUTO_YAML.read_text(encoding="utf-8")
		block = backup_tests._script_block(AUTO_YAML)
		# google/cloud-sdk:latest has no python3 on PATH (v1.927.2): the step falls back to the Python
		# gcloud runs on, and never names a bare python3 it may not have.
		self.assertIn(
			"PY=$(command -v python3 || gcloud info --format='value(basic.python_location)') || PY=\"\"\n"
			'[ -x "$$PY" ] || { echo "❌  no Python 3 in this build image, so the update cannot run. Nothing was '
			'changed."; exit 1; }\n'
			'if [ -z "$${SSL_CERT_FILE:-}" ] && [ -r /etc/ssl/certs/ca-certificates.crt ]; then\n'
			"  export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt\n"
			"fi\n"
			'exec "$$PY" infra/upstream_auto.py run\n',
			block,
		)
		self.assertNotIn("exec python3", block)
		self.assertNotIn("$_", block, "a substitution must reach the script as an environment variable")
		for env in (
			"PROJECT_ID=$PROJECT_ID",
			"BUILD_ID=$BUILD_ID",
			"REGION=$LOCATION",
			"PROD_VM=$_PROD_VM_NAME",
			"PROD_ZONE=$_PROD_VM_ZONE",
			"TEST_VM=$_TEST_VM_NAME",
			"TEST_ZONE=$_TEST_VM_ZONE",
			"DRY_RUN=$_DRY_RUN",
		):
			self.assertIn(f"- '{env}'", text)
		subs = backup_tests._top_level_block(AUTO_YAML, "substitutions")
		self.assertEqual(subs["_DRY_RUN"], "'false'")
		for name in ("_PROD_VM_NAME", "_PROD_VM_ZONE", "_TEST_VM_NAME", "_TEST_VM_ZONE"):
			self.assertIn(name, subs)
		self.assertIn("DEPLOY_SSH_KEY/versions/latest", text)
		self.assertGreaterEqual(backup_tests._timeout_s(AUTO_YAML), 2 * u.UPDATE_TIMEOUT_S + 600)
		try:
			import yaml
		except ImportError:
			if REQUIRE_TOOLS:
				self.fail("PyYAML is required here")
			return
		parsed = yaml.safe_load(text)
		self.assertEqual(parsed["steps"][0]["secretEnv"], ["DEPLOY_SSH_KEY"])

	def test_the_step_finds_a_python_in_an_image_with_no_python3(self):
		"""The step's last lines, run under bash with a PATH that holds only a stand-in gcloud (so no
		python3, as in google/cloud-sdk:latest), reach the Python gcloud names, with SSL_CERT_FILE
		set to the image's bundle when it has one and nothing set it (v1.927.2)."""
		bash = shutil.which("bash")
		if sys.platform == "win32" or not bash:
			self.skipTest("needs bash")
		block = backup_tests._script_block(AUTO_YAML)
		tail = block[block.index("PY=$(") :].replace("$$", "$")
		probe = 'import os, sys; print("ran", sys.argv[1:], os.environ.get("SSL_CERT_FILE"))'
		tail = tail.replace("infra/upstream_auto.py run", f"-c '{probe}' run")
		bundle = "/etc/ssl/certs/ca-certificates.crt"
		expected_cert = bundle if os.access(bundle, os.R_OK) else None

		def run(gcloud_script, **env):
			with tempfile.TemporaryDirectory() as tmp:
				gcloud = Path(tmp) / "gcloud"
				gcloud.write_text(gcloud_script)
				gcloud.chmod(0o755)
				return subprocess.run(
					[bash, "-c", "set -e\n" + tail],
					env={"PATH": tmp, **env},
					capture_output=True,
					text=True,
				)

		names_python = (
			'#!/bin/sh\n[ "$*" = "info --format=value(basic.python_location)" ] || exit 1\n'
			f"echo '{sys.executable}'\n"
		)
		result = run(names_python)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(result.stdout, f"ran ['run'] {expected_cert}\n")
		# A certificate file someone already set is left alone.
		result = run(names_python, SSL_CERT_FILE="/somewhere/else.pem")
		self.assertEqual(result.stdout, "ran ['run'] /somewhere/else.pem\n", result.stderr)
		# With no python3 and gcloud answering nothing, or failing, it refuses in words.
		blank, failing = "#!/bin/sh\nexit 0\n", "#!/bin/sh\necho boom >&2\nexit 2\n"
		for why, script in (("blank", blank), ("failing", failing)):
			result = run(script)
			self.assertEqual(result.returncode, 1, why + result.stdout + result.stderr)
			self.assertIn("no Python 3 in this build image", result.stdout, why)

	def test_the_update_budget_is_the_manual_triggers(self):
		self.assertEqual(backup_tests._timeout_s(UPSTREAM_YAML), u.UPDATE_TIMEOUT_S)

	def test_the_trigger_is_started_by_pubsub_and_names_both_vms(self):
		tf = SCHEDULE_TF.read_text(encoding="utf-8")
		start = tf.index('resource "google_cloudbuild_trigger" "upstream_auto" {')
		block = tf[start : tf.index("\n}\n", start)]
		self.assertIn("topic = google_pubsub_topic.upstream_auto[0].id", block)
		self.assertIn('repository = module.cloud_build_connection[0].repository_ids["infra-repo"]', block)
		self.assertIn("path       = var.cloudbuild_upstream_auto_yaml_path", block)
		self.assertRegex(tf, r'upstream_auto_ref += "refs/heads/main"')
		for line in (
			"_PROD_VM_NAME = var.standard_vm_name",
			"_PROD_VM_ZONE = local.standalone_vm_zone",
			"_TEST_VM_NAME = var.spot_vm_name",
			"_TEST_VM_ZONE = local.spot_vm_zone",
			'_DRY_RUN      = "false"',
		):
			self.assertIn(line, block)
		self.assertNotIn("app-upstream-auto", CLOUD_BUILD_TF.read_text(encoding="utf-8"))
		variables = VARIABLES_TF.read_text(encoding="utf-8")
		self.assertIn('default     = "infra/cloudbuild-upstream-auto.yaml"', variables)

	def test_the_schedule_is_niks_and_only_publishes(self):
		variables = VARIABLES_TF.read_text(encoding="utf-8")
		self.assertRegex(
			variables, r'variable "upstream_auto_schedule" \{[^}]*default     = "45 2 \* \* 2-5"'
		)
		self.assertRegex(
			variables, r'variable "upstream_auto_time_zone" \{[^}]*default     = "America/Denver"'
		)
		self.assertRegex(variables, r'variable "upstream_auto_alert_email" \{[^}]*default     = ""')
		tf = SCHEDULE_TF.read_text(encoding="utf-8")
		code = "\n".join(line for line in tf.splitlines() if not line.lstrip().startswith("#"))
		self.assertIn("topic_name = google_pubsub_topic.upstream_auto[0].id", code)
		# Never retried: Cloud Scheduler's own default is retryCount 0, so the job sets no retry_config
		# (v1.926.2: a block that only restates the default is a diff on every plan), and no
		# attempt_deadline, which a Pub/Sub target does not use. A retry policy coming back fails here.
		self.assertNotIn("retry_config", code)
		self.assertNotIn("retry_count", code)
		self.assertNotIn("attempt_deadline", code)
		self.assertIn('var.deployment_mode == "shared"', code)
		# The finding this fixes: no identity of ours may run triggers or act as the build's account.
		# The one actAs here is Cloud Build's own service agent on the build's account (review 3 of
		# #1541), the grant iam.tf gives it on the provisioner; test_the_build_runs_as_its_own_narrow_
		# account pins it to that member and that account.
		agent_grant = code[code.index('resource "google_service_account_iam_member" "upstream_auto_builder_agent_user"') :]
		agent_grant = agent_grant[: agent_grant.index("\n}\n") + 3]
		self.assertIn("@gcp-sa-cloudbuild.iam.gserviceaccount.com", agent_grant)
		rest = code.replace(agent_grant, "")
		for granted in (
			"cloudbuild.builds.editor",
			"serviceAccountUser",
			"http_target",
			":run",
			"roles/owner",
			"roles/editor",
		):
			self.assertNotIn(granted, rest)
		project = PROJECT_TF.read_text(encoding="utf-8")
		self.assertIn('["cloudscheduler.googleapis.com", "pubsub.googleapis.com"]', project)
		self.assertIn("local.upstream_auto_apis,", project)

	def test_the_build_runs_as_its_own_narrow_account(self):
		tf = SCHEDULE_TF.read_text(encoding="utf-8")
		code = "\n".join(line.split("#", 1)[0] for line in tf.splitlines())
		roles = set(re.findall(r'"(roles/[a-zA-Z.]+)"', code))
		self.assertEqual(
			roles,
			{
				"roles/iap.tunnelResourceAccessor",
				"roles/compute.viewer",
				"roles/cloudbuild.builds.viewer",
				"roles/logging.logWriter",
				"roles/secretmanager.secretAccessor",
				"roles/cloudbuild.readTokenAccessor",
				"roles/iam.serviceAccountUser",
			},
		)
		# serviceAccountUser goes to Cloud Build's service agent on this one account, as iam.tf
		# gives it on the provisioner, and to nothing else.
		grant = code[code.index('resource "google_service_account_iam_member" "upstream_auto_builder_agent_user"') :]
		grant = grant[: grant.index("\n}\n")]
		self.assertIn("service_account_id = google_service_account.upstream_auto_builder[0].name", grant)
		self.assertIn("@gcp-sa-cloudbuild.iam.gserviceaccount.com", grant)
		self.assertEqual(code.count('"roles/iam.serviceAccountUser"'), 1)
		self.assertIn("secret_id = google_secret_manager_secret.deploy_ssh_key[0].secret_id", code)
		self.assertIn(
			"service_account = local.upstream_auto_build_sa ? google_service_account.upstream_auto_builder[0].id : local.cb_service_account",
			code,
		)
		variables = VARIABLES_TF.read_text(encoding="utf-8")
		self.assertRegex(variables, r'variable "upstream_auto_build_sa" \{[^}]*default     = true')

	def arrow_block(self, systemd):
		"""The startup script's pyarrow block, run against a scratch /etc/systemd/system with a
		systemctl that only logs. Returns the systemctl calls."""
		_tool_or_skip(self, shutil.which("bash"), "bash")
		script = (INFRA / "configs" / "startup_script.sh").read_text(encoding="utf-8")
		block = script[script.index("# ── pyarrow's allocator") : script.index("# ── Bench processes (systemd)")]
		self.assertNotIn("${", block, "a Terraform templatefile: no brace-style shell variables")
		block = block.replace("/etc/systemd/system", str(systemd))
		stubs = systemd.parent / "stubs"
		stubs.mkdir(exist_ok=True)
		log = systemd.parent / "systemctl.log"
		(stubs / "systemctl").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n')
		(stubs / "systemctl").chmod(0o755)
		subprocess.run(
			["bash", "-c", block],
			check=True,
			env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"},
			capture_output=True,
		)
		return log.read_text().splitlines() if log.exists() else []

	def test_the_startup_script_keeps_the_pyarrow_setting(self):
		"""ARROW_DEFAULT_MEMORY_POOL=system lived only as the operations manager's hand-made drop-in on prod (2026-12-01).
		Under honcho the startup script keeps that drop-in (same path, same two lines, written only when
		missing). After the cutover the units carry it, and the honcho-era drop-in goes, before the
		units' refresh, whose preflight refuses it (review 3 of #1541)."""
		with tempfile.TemporaryDirectory() as tmp:
			systemd = Path(tmp) / "systemd"
			systemd.mkdir()
			dropin = systemd / "frappe-bench.service.d" / "arrow-memory-pool.conf"
			# honcho: written, then left alone.
			(systemd / "frappe-bench.service").write_text("[Service]\nExecStart=/usr/bin/honcho start\n")
			self.assertEqual(self.arrow_block(systemd), ["daemon-reload"])
			self.assertEqual(dropin.read_text(), "[Service]\nEnvironment=ARROW_DEFAULT_MEMORY_POOL=system\n")
			self.assertEqual(self.arrow_block(systemd), ["daemon-reload"], "nothing new the second time")
			# The operations manager's own file, however he laid it out, is never rewritten.
			dropin.write_text("# Noah, 2026-12-01\n[Service]\nEnvironment=ARROW_DEFAULT_MEMORY_POOL=system\n")
			self.arrow_block(systemd)
			self.assertTrue(dropin.read_text().startswith("# Noah"))
			# cut over: the drop-in goes.
			(systemd / "frappe-bench.service").write_text("# erpnext_enhancements: production process units\n")
			calls = self.arrow_block(systemd)
			self.assertFalse(dropin.exists())
			self.assertFalse(dropin.parent.exists())
			self.assertEqual(calls[-1], "daemon-reload")
		script = (INFRA / "configs" / "startup_script.sh").read_text(encoding="utf-8")
		self.assertLess(script.index('rm -f "$ARROW_DROPIN"'), script.index('bash "$UNITS_INSTALLER"'))
		for name in ("frappe-bench-frappe-web", "frappe-bench-frappe-schedule", "frappe-bench-frappe-short-worker@", "frappe-bench-frappe-long-worker@"):
			unit = (INFRA / "configs" / "systemd" / f"{name}.service").read_text(encoding="utf-8")
			self.assertIn("\nEnvironment=ARROW_DEFAULT_MEMORY_POOL=system\n", unit, name)

	def test_a_build_that_fails_before_the_script_alerts(self):
		tf = SCHEDULE_TF.read_text(encoding="utf-8")
		self.assertIn(
			'resource.labels.build_trigger_id=\\"${google_cloudbuild_trigger.upstream_auto[0].trigger_id}\\" AND (severity>=ERROR OR textPayload=~\\"^ERROR: \\")',
			tf,
		)

	def test_the_build_budget_is_the_build_files(self):
		self.assertEqual(backup_tests._timeout_s(AUTO_YAML), u.BUILD_TIMEOUT_S)
		self.assertGreater(u.BUILD_TIMEOUT_S, 2 * u.UPDATE_TIMEOUT_S + u.HEALTH_BUDGET_S)
		# A whole test stage plus all of prod's fit, so a slow test stage never leaves prod SKIPPED
		# for time, which sends no alert (re-review of #1541).
		self.assertGreaterEqual(
			u.BUILD_TIMEOUT_S, 2 * (u.UPDATE_TIMEOUT_S + u.HEALTH_BUDGET_S) + u.RECORD_MARGIN_S
		)

	def test_no_address_or_project_in_the_repository(self):
		for path in (AUTO_YAML, SCHEDULE_TF, INFRA / "upstream_auto.py"):
			text = path.read_text(encoding="utf-8")
			self.assertNotRegex(
				text, r"[A-Za-z0-9._%+-]+@(?!example\.invalid)[A-Za-z0-9.-]+\.[a-z]{2,}", path.name
			)
			self.assertNotIn("erpnext-465317", text, path.name)


# =============================================================================================
# bench_update.sh state, record and health, on a scratch bench

STUB_EXECUTE = r"""
if [ "${3:-}" = "execute" ]; then
	case "${4:-}" in
	*.agent.record)
		path=$(printf '%s' "${6:-}" | sed -n "s/^{'path': '\(.*\)'}$/\1/p")
		{
			printf 'record-file %s\n' "$path"
			printf 'record-mode %s\n' "$(stat -c %a "$path")"
			printf 'record-dir-mode %s\n' "$(stat -c %a "$(dirname "$path")")"
			printf 'record-body %s\n' "$(cat "$path")"
		} >> "$STUB_CALLS"
		;;
	esac
	if [ -n "${STUB_EXECUTE_OUT:-}" ]; then printf '%s\n' "$STUB_EXECUTE_OUT"; fi
	exit "${STUB_EXECUTE_EXIT:-0}"
fi
"""

STUB_CURL = r"""#!/usr/bin/env bash
printf 'curl %s\n' "$*" >> "$STUB_CALLS"
code=${STUB_CURL_CODE:-200}
case "$*" in
*/login*) code=${STUB_LOGIN_CODE:-$code} ;;
*/assets/*) code=${STUB_ASSET_CODE:-$code} ;;
esac
printf '%s' "$code"
[ "$code" = 000 ] && exit 7
exit 0
"""


STUB_SYSTEMCTL = r"""#!/usr/bin/env bash
# `systemctl show [--timestamp=unix] -p PROP --value -- UNIT`, from STUB_UNITS: space-separated
# "unit:active:restarts:age_seconds". After STUB_UNITS_AFTER_CALLS calls it answers from
# STUB_UNITS_LATER instead, so a test can change the units during a health check's watch.
n=0
if [ -n "${STUB_SYSTEMCTL_COUNT:-}" ]; then
	[ -f "$STUB_SYSTEMCTL_COUNT" ] && n=$(cat "$STUB_SYSTEMCTL_COUNT")
	n=$((n + 1))
	printf '%s' "$n" > "$STUB_SYSTEMCTL_COUNT"
fi
units=${STUB_UNITS:-}
if [ -n "${STUB_UNITS_AFTER_CALLS:-}" ] && [ "$n" -gt "$STUB_UNITS_AFTER_CALLS" ]; then units=${STUB_UNITS_LATER:-}; fi
[ "${1:-}" = show ] || exit 0
prop="" unit=""
while [ "$#" -gt 0 ]; do
	case $1 in
	-p) prop=$2; shift ;;
	--) unit=$2; shift ;;
	esac
	shift
done
for spec in $units; do
	IFS=: read -r name active restarts age <<<"$spec"
	if [ "$name" = "$unit" ]; then
		case $prop in
		LoadState) echo loaded ;;
		ActiveState) echo "$active" ;;
		NRestarts) echo "$restarts" ;;
		ActiveEnterTimestamp) echo "@$(($(date +%s) - age))" ;;
		esac
		exit 0
	fi
done
if [ "$prop" = LoadState ]; then echo not-found; fi
"""


class BenchSubcommandTests(backup_tests._ScratchBench):
	SITES = ("erp.example",)

	def setUp(self):
		super().setUp()
		stub = self.stubs / "bench"
		text = backup_tests.STUB_BENCH
		first_newline = text.index("\n", text.index("\n") + 1)
		stub.write_text(text[: first_newline + 1] + STUB_EXECUTE + text[first_newline + 1 :])
		curl = self.stubs / "curl"
		curl.write_text(STUB_CURL)
		curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
		systemctl = self.stubs / "systemctl"
		systemctl.write_text(STUB_SYSTEMCTL)
		systemctl.chmod(systemctl.stat().st_mode | stat.S_IXUSR)
		self.bundle = "/assets/frappe/dist/js/desk.bundle.ABC123.js"
		(self.bench / "sites" / "assets" / "assets.json").write_text(
			json.dumps({"desk.bundle.js": self.bundle, "other.bundle.css": "/assets/frappe/dist/css/x.css"})
		)
		(self.bench / "sites" / "assets" / "frappe" / "dist" / "js").mkdir(parents=True)
		(self.bench / "sites" / self.bundle.lstrip("/")).write_text("bundle")
		for app, version in (("frappe", "16.61.0"), ("erpnext", "16.60.0")):
			path = self.bench / "apps" / app
			(path / app).mkdir(parents=True, exist_ok=True)
			(path / app / "__init__.py").write_text(f'__version__ = "{version}"\n')
			subprocess.run(["git", "init", "-q"], cwd=path, check=True)
			subprocess.run(
				[
					"git",
					"-c",
					"user.name=T",
					"-c",
					"user.email=t@example.invalid",
					"-c",
					"commit.gpgsign=false",
					"commit",
					"-q",
					"--allow-empty",
					"-m",
					"x",
				],
				cwd=path,
				check=True,
				env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.tmp)},
			)

	def script_env(self, **env):
		"""Every run here gets a settled bench unit and no five-minute watch, unless a test says so."""
		defaults = {
			"UPSTREAM_HEALTH_WATCH_S": "0",
			"STUB_UNITS": "frappe-bench.service:active:0:86400",
			"STUB_SYSTEMCTL_COUNT": str(self.tmp / f"systemctl-{len(os.listdir(self.tmp))}.count"),
		}
		return super().script_env(**{**defaults, **env})

	def kinds(self, out):
		"""The marker lines by kind: `health` prints the units line before the web line, since the
		ping and /login it reports are asked again after the watch."""
		return {line["kind"]: line for line in self.marker_lines(out)}

	def marker_lines(self, out):
		return [json.loads(line[len(u.MARKER) :]) for line in out.splitlines() if line.startswith(u.MARKER)]

	def test_state_prints_the_bench_then_asks_erpnext(self):
		result = self.run_script("state", STUB_EXECUTE_OUT=u.MARKER + '{"kind":"site","now":"x"}')
		self.assertEqual(result.returncode, 0, result.stderr)
		bench, site = self.marker_lines(result.stdout)
		self.assertEqual(bench["kind"], "bench")
		self.assertEqual(bench["site"], "erp.example")
		self.assertEqual(bench["lock"], "free")
		self.assertEqual(bench["apps"]["frappe"]["version"], "16.61.0")
		self.assertEqual(bench["apps"]["erpnext"]["version"], "16.60.0")
		self.assertRegex(bench["apps"]["erpnext"]["commit"], r"^[0-9a-f]{40}$")
		# This app's own commit (v1.877.0); the scratch bench has no checkout of it.
		self.assertEqual(bench["app_commit"], "")
		self.assertEqual(site, {"kind": "site", "now": "x"})
		self.assertEqual(bench["busy"], "")
		self.assertEqual(bench["dirty"], {"frappe": [], "erpnext": []})
		(unit,) = bench["units"]
		self.assertEqual(
			(unit["unit"], unit["active"], unit["restarts"]), ("frappe-bench.service", "active", 0)
		)
		self.assertTrue(86390 <= unit["active_for_s"] <= 86410, unit)
		self.assertEqual(bench["upstream"], {})
		self.assertEqual(bench["versions"], {"erpnext": "16.60.0", "frappe": "16.61.0"})
		self.assertEqual(
			self.bench_calls(),
			["--site erp.example execute erpnext_enhancements.platform_updates.agent.state"],
		)
		self.assertTrue(self.lock_is_free(self.run_lock))

	def test_state_says_when_the_lock_is_held(self):
		self.hold_lock(self.run_lock)
		result = self.run_script("state")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.marker_lines(result.stdout)[0]["lock"], "held")

	def git_in(self, app, *args):
		return subprocess.run(
			[
				"git",
				"-c",
				"user.name=T",
				"-c",
				"user.email=t@example.invalid",
				"-c",
				"commit.gpgsign=false",
				*args,
			],
			cwd=self.bench / "apps" / app,
			check=True,
			capture_output=True,
			text=True,
			env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.tmp)},
		).stdout

	def test_state_reports_local_changes_but_not_the_generated_lockfile(self):
		erpnext = self.bench / "apps" / "erpnext"
		(erpnext / "islands").mkdir()
		(erpnext / "islands" / "yarn.lock").write_text("v1\n")
		(erpnext / "erpnext" / "hooks.py").write_text("x = 1\n")
		self.git_in("erpnext", "add", "-A")
		self.git_in("erpnext", "commit", "-q", "-m", "tracked")
		(erpnext / "islands" / "yarn.lock").write_text("rewritten by bench build\n")
		result = self.run_script("state")
		self.assertEqual(self.marker_lines(result.stdout)[0]["dirty"], {"frappe": [], "erpnext": []})
		(erpnext / "erpnext" / "hooks.py").write_text("x = 2\n")
		result = self.run_script("state")
		self.assertEqual(
			self.marker_lines(result.stdout)[0]["dirty"], {"frappe": [], "erpnext": ["erpnext/hooks.py"]}
		)

	def test_state_reports_every_unit_and_a_crash_loop(self):
		units = "frappe-bench.service:active:0:86400 frappe-bench-frappe-web.service:active:15:40"
		bench = self.marker_lines(self.run_script("state", STUB_UNITS=units).stdout)[0]
		web = next(u for u in bench["units"] if u["unit"] == "frappe-bench-frappe-web.service")
		self.assertEqual((web["active"], web["restarts"]), ("active", 15))
		self.assertTrue(30 <= web["active_for_s"] <= 50, web)
		bench = self.marker_lines(
			self.run_script("state", STUB_UNITS="frappe-bench.service:failed:3:0").stdout
		)[0]
		self.assertEqual(bench["units"][0]["active"], "failed")

	def test_state_reports_the_last_upstreams_mark(self):
		marker = self.bench / "upstream-auto" / "upstream-state"
		marker.parent.mkdir()
		marker.write_text("started v16.62.0 v16.62.0 20261203T094600Z\n")
		bench = self.marker_lines(self.run_script("state").stdout)[0]
		self.assertEqual(
			bench["upstream"],
			{
				"phase": "started",
				"frappe": "v16.62.0",
				"erpnext": "v16.62.0",
				"at": "20261203T094600Z",
				"was_frappe": "",
				"was_erpnext": "",
				"backup": "",
			},
		)
		marker.write_text(f"started v16.62.0 v16.62.0 20261203T094600Z {'c' * 40} {'d' * 40} 20261203T094500Z\n")
		bench = self.marker_lines(self.run_script("state").stdout)[0]
		self.assertEqual(
			(bench["upstream"]["was_frappe"], bench["upstream"]["was_erpnext"], bench["upstream"]["backup"]),
			("c" * 40, "d" * 40, "20261203T094500Z"),
		)
		marker.write_text('started v16.62.0 "; rm -rf ~ 20261203T094600Z\n')
		bench = self.marker_lines(self.run_script("state").stdout)[0]
		self.assertEqual(bench["upstream"], {"phase": "unreadable"})

	def test_clear_mark_moves_the_mark_aside_under_the_run_lock(self):
		marker = self.bench / "upstream-auto" / "upstream-state"
		marker.parent.mkdir()
		marker.write_text("started v16.62.0 v16.62.0 20261203T094600Z\n")
		handle = self.hold_lock(self.run_lock)
		result = self.run_script("clear-mark", PRE_MIGRATE_LOCK_WAIT_S="0")
		self.assertEqual(result.returncode, 1)
		self.assertTrue(marker.exists(), "never while a deploy or an update runs")
		handle.close()
		result = self.run_script("clear-mark")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertFalse(marker.exists())
		self.assertEqual(
			(marker.parent / "upstream-state.cleared").read_text(), "started v16.62.0 v16.62.0 20261203T094600Z\n"
		)
		self.assertEqual(self.marker_lines(self.run_script("state").stdout)[0]["upstream"], {})
		self.assertIn("there is no mark to clear", self.run_script("clear-mark").stdout)

	def test_state_reports_every_apps_version(self):
		extra = self.bench / "apps" / "erpnext_enhancements" / "erpnext_enhancements"
		extra.mkdir(parents=True)
		(extra / "__init__.py").write_text('__version__ = "1.868.0"\n')
		odd = self.bench / "apps" / "Bad-Name" / "Bad-Name"
		odd.mkdir(parents=True)
		(odd / "__init__.py").write_text('__version__ = "1.0.0"\n')
		bench = self.marker_lines(self.run_script("state").stdout)[0]
		self.assertEqual(
			bench["versions"], {"erpnext": "16.60.0", "erpnext_enhancements": "1.868.0", "frappe": "16.61.0"}
		)

	def test_state_says_when_a_migrate_is_running(self):
		lock = self.bench / "sites" / "erp.example" / "locks" / "bench_migrate.lock"
		lock.parent.mkdir(parents=True)
		lock.touch()
		self.assertEqual(self.marker_lines(self.run_script("state").stdout)[0]["busy"], "")
		self.hold_lock(lock)
		busy = self.marker_lines(self.run_script("state").stdout)[0]["busy"]
		self.assertEqual(busy, "a migrate holds sites/erp.example/locks/bench_migrate.lock")

	def test_state_says_when_a_migrate_process_is_running(self):
		pgrep = self.stubs / "pgrep"
		pgrep.write_text(
			'#!/usr/bin/env bash\nprintf "pgrep %s\\n" "$*" >> "$STUB_CALLS"\nexit "${STUB_PGREP_EXIT:-1}"\n'
		)
		pgrep.chmod(pgrep.stat().st_mode | stat.S_IXUSR)
		self.assertEqual(self.marker_lines(self.run_script("state").stdout)[0]["busy"], "")
		busy = self.marker_lines(self.run_script("state", STUB_PGREP_EXIT="0").stdout)[0]["busy"]
		self.assertEqual(busy, "a bench migrate process is running")

	def stub_findmnt(self):
		"""findmnt as the VM would answer for /proc: STUB_PROC_OPTIONS, or a failure when
		STUB_FINDMNT_EXIT is set. The call is recorded, so a test can see what was asked."""
		findmnt = self.stubs / "findmnt"
		findmnt.write_text(
			"#!/usr/bin/env bash\n"
			'printf "findmnt %s\\n" "$*" >> "$STUB_CALLS"\n'
			'[ -z "${STUB_FINDMNT_EXIT:-}" ] || exit "$STUB_FINDMNT_EXIT"\n'
			'printf "%s\\n" "${STUB_PROC_OPTIONS:-rw,nosuid,nodev,noexec,relatime}"\n'
		)
		findmnt.chmod(findmnt.stat().st_mode | stat.S_IXUSR)

	def proc(self, **env):
		result = self.run_script("state", **env)
		self.assertEqual(result.returncode, 0, result.stderr)
		return self.marker_lines(result.stdout)[0]["proc"]

	def test_state_says_whether_other_accounts_processes_are_hidden(self):
		"""v1.921.0: infra/configs/proc_hidepid.sh mounts /proc with hidepid=invisible and adds a bus
		policy that keeps systemd's process lists to root. `state` says how much of that holds, and
		only says it: a visible /proc refuses nothing."""
		self.stub_findmnt()
		policy = self.tmp / "procview-systemd1.conf"
		hidden = "rw,nosuid,nodev,noexec,relatime,gid=997,hidepid=invisible"
		self.assertEqual(self.proc(PROC_DBUS_POLICY=str(policy)), "visible")
		self.assertEqual(
			self.proc(STUB_PROC_OPTIONS="rw,nosuid,nodev,noexec,relatime,hidepid=off", PROC_DBUS_POLICY=str(policy)),
			"visible",
		)
		# /proc hidden, but systemd still lists every process over D-Bus.
		self.assertEqual(self.proc(STUB_PROC_OPTIONS=hidden, PROC_DBUS_POLICY=str(policy)), "partly")
		policy.write_text("<busconfig/>\n")
		self.assertEqual(self.proc(STUB_PROC_OPTIONS=hidden, PROC_DBUS_POLICY=str(policy)), "hidden")
		# The kernel's older spelling of the same mode.
		self.assertEqual(
			self.proc(STUB_PROC_OPTIONS="rw,relatime,hidepid=2,gid=997", PROC_DBUS_POLICY=str(policy)), "hidden"
		)
		# A word that only contains the option is not the option.
		self.assertEqual(
			self.proc(STUB_PROC_OPTIONS="rw,xhidepid=invisible", PROC_DBUS_POLICY=str(policy)), "visible"
		)
		self.assertIn("findmnt -n -o OPTIONS /proc", Path(self.calls).read_text())

	def test_the_policy_path_is_the_one_the_script_writes(self):
		script = (REPO_ROOT / "infra" / "configs" / "proc_hidepid.sh").read_text(encoding="utf-8")
		self.assertIn('DBUS_DIR=${DBUS_DIR:-/etc/dbus-1/system.d}', script)
		self.assertIn("readonly DBUS_POLICY_NAME=procview-systemd1.conf", script)
		self.assertIn(
			"policy=${PROC_DBUS_POLICY:-/etc/dbus-1/system.d/procview-systemd1.conf}",
			backup_tests.SCRIPT.read_text(encoding="utf-8"),
		)

	def test_state_says_unknown_when_findmnt_cannot_answer(self):
		self.stub_findmnt()
		self.assertEqual(self.proc(STUB_FINDMNT_EXIT="1"), "unknown")

	def test_state_refuses_a_bench_with_two_sites(self):
		(self.bench / "sites" / "second.example").mkdir()
		(self.bench / "sites" / "second.example" / "site_config.json").write_text("{}")
		result = self.run_script("state")
		self.assertEqual(result.returncode, 1)
		self.assertIn("exactly one site", result.stderr)
		self.assertEqual(self.bench_calls(), [])

	def test_record_passes_a_private_file_and_removes_it(self):
		body = json.dumps({"pair": {"frappe_to": "v16.61.0"}, "log": "it's a 'quoted' line"})
		result = subprocess.run(
			["bash", str(SCRIPT), "record"],
			input=body,
			env=self.script_env(),
			capture_output=True,
			text=True,
			timeout=60,
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		calls = self.call_log()
		path = next(line.split(" ", 1)[1] for line in calls if line.startswith("record-file "))
		self.assertTrue(path.startswith(str(self.bench / "upstream-auto" / "record-")))
		self.assertIn("record-mode 600", calls)
		self.assertIn("record-dir-mode 700", calls)
		self.assertIn(f"record-body {body}", calls)
		self.assertFalse(Path(path).exists())
		self.assertIn(
			f"--site erp.example execute erpnext_enhancements.platform_updates.agent.record --kwargs {{'path': '{path}'}}",
			calls,
		)

	def test_record_refuses_nothing_and_too_much(self):
		for body in ("", "x" * (1048576 + 1)):
			result = subprocess.run(
				["bash", str(SCRIPT), "record"],
				input=body,
				env=self.script_env(),
				capture_output=True,
				text=True,
				timeout=60,
			)
			self.assertEqual(result.returncode, 1, len(body))
		self.assertEqual([c for c in self.bench_calls() if "execute" in c], [])
		self.assertEqual(list((self.bench / "upstream-auto").iterdir()), [])

	def test_health_asks_the_web_workers_then_erpnext(self):
		self.write_config(
			redis_cache=backup_tests.CACHE_URL, redis_queue=backup_tests.QUEUE_URL, webserver_port=8123
		)
		result = self.run_script(
			"health", "2026-12-01T02:45:10", STUB_EXECUTE_OUT=u.MARKER + '{"kind":"health"}'
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		lines = self.kinds(result.stdout)
		web, units, assets = lines["web"], lines["units"], lines["assets"]
		self.assertEqual(list(lines), ["units", "web", "assets", "health"])
		self.assertEqual(web, {"kind": "web", "status": 200, "tries": 1, "login": 200})
		self.assertEqual((units["kind"], units["watched_s"]), ("units", 0))
		self.assertEqual([u["unit"] for u in units["before"]], ["frappe-bench.service"])
		self.assertEqual([u["unit"] for u in units["after"]], ["frappe-bench.service"])
		self.assertEqual(assets, {"kind": "assets", "path": self.bundle, "on_disk": True, "status": 200})
		calls = self.call_log()
		self.assertIn(
			"curl -s -o /dev/null -w %{http_code} --max-time 10 -H Host: erp.example http://127.0.0.1:8123/api/method/ping",
			calls,
		)
		self.assertIn(
			"curl -s -o /dev/null -w %{http_code} --max-time 30 -H Host: erp.example http://127.0.0.1:8123/login",
			calls,
		)
		self.assertIn(
			f"curl -s -o /dev/null -w %{{http_code}} --max-time 20 -H Host: erp.example http://127.0.0.1:80{self.bundle}",
			calls,
		)
		self.assertIn(
			"--site erp.example execute erpnext_enhancements.platform_updates.agent.health --kwargs {'since': '2026-12-01T02:45:10', 'baseline_until': ''}",
			calls,
		)

	def test_health_passes_a_retrys_baseline_and_reports_each_check(self):
		result = self.run_script(
			"health",
			"2026-12-01T02:45:10",
			"2026-11-28T02:50:01",
			STUB_LOGIN_CODE="500",
			STUB_ASSET_CODE="404",
			UPSTREAM_HEALTH_NGINX_PORT="8080",
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		lines = self.kinds(result.stdout)
		web, assets = lines["web"], lines["assets"]
		self.assertEqual(web["login"], 500)
		self.assertEqual(assets["status"], 404)
		self.assertIn(f"http://127.0.0.1:8080{self.bundle}", " ".join(self.call_log()))
		self.assertIn("'baseline_until': '2026-11-28T02:50:01'", " ".join(self.call_log()))
		(self.bench / "sites" / self.bundle.lstrip("/")).unlink()
		assets = self.kinds(self.run_script("health", "2026-12-01T02:45:10").stdout)["assets"]
		self.assertFalse(assets["on_disk"])
		(self.bench / "sites" / "assets" / "assets.json").write_text("not json")
		assets = self.kinds(self.run_script("health", "2026-12-01T02:45:10").stdout)["assets"]
		self.assertEqual(assets, {"kind": "assets", "error": "assets.json could not be read"})

	def test_health_watches_the_units_and_asks_again_after(self):
		count = self.tmp / "watch.count"
		result = self.run_script(
			"health",
			"2026-12-01T02:45:10",
			UPSTREAM_HEALTH_WATCH_S="1",
			STUB_SYSTEMCTL_COUNT=str(count),
			STUB_UNITS="frappe-bench.service:active:0:200",
			STUB_UNITS_AFTER_CALLS="4",
			STUB_UNITS_LATER="frappe-bench.service:active:2:5",
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		units = self.kinds(result.stdout)["units"]
		self.assertEqual(units["watched_s"], 1)
		self.assertEqual(units["before"][0]["restarts"], 0)
		self.assertEqual(units["after"][0]["restarts"], 2)
		pings = [c for c in self.call_log() if c.startswith("curl ") and "/api/method/ping" in c]
		self.assertEqual(len(pings), 2, "the ping is asked again after the watch")

	def test_health_gives_up_after_its_tries_and_still_asks_erpnext(self):
		result = self.run_script(
			"health",
			"2026-12-01T02:45:10",
			STUB_CURL_CODE="000",
			UPSTREAM_HEALTH_TRIES="3",
			UPSTREAM_HEALTH_WAIT_S="0",
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(
			self.marker_lines(result.stdout)[0], {"kind": "web", "status": 0, "tries": 3, "login": 0}
		)
		self.assertEqual(
			len([c for c in self.call_log() if c.startswith("curl ") and "/api/method/ping" in c]), 3
		)
		self.assertEqual([c for c in self.call_log() if "/login" in c], [])

	def test_health_refuses_a_time_that_is_not_one(self):
		for since in ("2026-12-01 02:45:10", "yesterday", "2026-12-01T02:45:10'; rm -rf ~; '", ""):
			result = self.run_script("health", since)
			self.assertEqual(result.returncode, 1, since)
			result = self.run_script("health", "2026-12-01T02:45:10", since or "x")
			self.assertEqual(result.returncode, 1, since)
		self.assertEqual(self.call_log(), [])


if __name__ == "__main__":
	unittest.main()
