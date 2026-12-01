"""Bench-free tests for the deploy account's narrow sudo rules (v1.871.0, TASK-2026-03352).

On the production VM, Google's guest agent gives the deploy account (whose key the Cloud Build
triggers hold) and frappe NOPASSWD: ALL through its google-sudoers group. Three files take that
away and leave the deploy its own commands:

* infra/configs/deploy_sudo/sudoers -> /etc/sudoers.d/zz-sapphire-deploy. It is read after the
  agent's google_sudoers, and its "!ALL" lines win, because sudo uses the last rule that matches;
* infra/configs/deploy_sudo/bench-run -> /usr/local/lib/sapphire-deploy/bench-run, the one program
  the deploy account may run as frappe, with five verbs;
* infra/configs/install_deploy_sudo.sh, which installs both, asks sudo whether each account may run
  what it should, and undoes the install on a wrong answer.

None of them runs anywhere until a person installs them on production, so this:

* holds the three files, the two Cloud Build files and infra/upstream_auto.py to one bench-run
  path, one set of verbs and one restart command;
* runs `visudo -c -f` over the sudoers file and shellcheck over the scripts;
* runs tests/data/deploy_sudo_container_check.sh in a throwaway debian:12 container (the production
  VM's image family). The container's sudo is set up as the guest agent leaves it, the installer
  runs for real, and then sudo is asked, and the deploy account's commands are run, one by one.

The deploy itself through bench-run, with stand-ins for sudo, git and bench, runs in
tests/test_pre_migrate_backup.py (DeployThroughBenchRunTests), beside the chain it replaces. CI
sets REQUIRE_DEPLOY_SUDO_TOOLS, so a missing visudo, shellcheck or docker fails instead of skipping.

Run: python -m unittest erpnext_enhancements.tests.test_deploy_sudo -v
"""

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
SUDOERS = INFRA / "configs" / "deploy_sudo" / "sudoers"
BENCH_RUN_SRC = INFRA / "configs" / "deploy_sudo" / "bench-run"
INSTALLER = INFRA / "configs" / "install_deploy_sudo.sh"
BENCH_UPDATE = INFRA / "bench_update.sh"
DEPLOY_YAML = INFRA / "cloudbuild-deploy.yaml"
UPSTREAM_YAML = INFRA / "cloudbuild-upstream.yaml"
UPSTREAM_AUTO = INFRA / "upstream_auto.py"
VARIABLES_TF = INFRA / "variables.tf"
RUNBOOK = INFRA / "docs" / "deploy-sudo.md"
CONTAINER_CHECK = Path(__file__).resolve().parent / "data" / "deploy_sudo_container_check.sh"

BENCH_RUN = "/usr/local/lib/sapphire-deploy/bench-run"
RESTART = "/usr/bin/systemctl restart frappe-bench"
VERBS = ("deploy", "upstream", "state", "record", "health")
#: The production VM's image family (infra/compute.tf: debian-cloud/global/images/family/debian-12).
CONTAINER_IMAGE = "debian:12"

REQUIRE_TOOLS = os.environ.get("REQUIRE_DEPLOY_SUDO_TOOLS") == "1"


def _tool_or_skip(testcase, available, what):
	if available:
		return
	if REQUIRE_TOOLS:
		testcase.fail(f"{what} is required here (REQUIRE_DEPLOY_SUDO_TOOLS=1) but is not available")
	raise unittest.SkipTest(f"{what} is not available")


def _code(text):
	"""The text without comment lines, so an absence check is not satisfied by prose."""
	return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _rules():
	"""The sudoers file's entries, one string each, continuation lines joined."""
	joined = re.sub(r"\\\n\s*", " ", _code(SUDOERS.read_text(encoding="utf-8")))
	return [line.strip() for line in joined.splitlines() if line.strip()]


def _grants(account):
	"""{(runas, command)} that `account`'s lines after its `!ALL` allow, with NOPASSWD."""
	out = set()
	for rule in _rules():
		match = re.fullmatch(rf"{account} ALL=\((\w+)\) NOPASSWD: (.+)", rule)
		if match:
			for command in match.group(2).split(","):
				out.add((match.group(1), " ".join(command.split())))
	return out


def _sh_assignment(path, name):
	match = re.search(rf"^readonly {name}=(.+)$", path.read_text(encoding="utf-8"), re.M)
	return match.group(1).strip("'\"") if match else None


def _bench_run_verbs():
	"""The verbs bench-run's `case` takes."""
	code = _code(BENCH_RUN_SRC.read_text(encoding="utf-8"))
	labels = re.findall(r"^([a-z][a-z |]*)\)$", code, re.M)
	return {verb.strip() for label in labels for verb in label.split("|")}


class SudoersTests(unittest.TestCase):
	def test_the_installed_name_is_read_and_read_last(self):
		"""sudo skips a file in /etc/sudoers.d whose name has a "." or ends in "~", and reads the
		rest in byte order after /etc/sudoers. Ours must be read, and after google_sudoers (the
		guest agent's NOPASSWD: ALL) and the startup script's `deploy`."""
		name = _sh_assignment(INSTALLER, "DROPIN_NAME")
		self.assertEqual(name, "zz-sapphire-deploy")
		self.assertNotIn(".", name)
		self.assertFalse(name.endswith("~"))
		for earlier in ("google_sudoers", "deploy", "README", "90-cloud-init-users"):
			self.assertGreater(name.encode(), earlier.encode(), earlier)

	def test_each_account_is_refused_everything_before_anything_is_allowed(self):
		rules = _rules()
		for account in ("deploy", "frappe"):
			mine = [r for r in rules if r.startswith(f"{account} ")]
			self.assertEqual(mine[0], f"{account} ALL=(ALL:ALL) !ALL", account)
			self.assertEqual(mine.count(f"{account} ALL=(ALL:ALL) !ALL"), 1, account)

	def test_it_names_deploy_and_frappe_and_nobody_else(self):
		"""Everyone else's sudo, the admin's included, must be what it was."""
		for rule in _rules():
			self.assertRegex(rule, r"^(deploy|frappe) |^Defaults:deploy ", rule)
		self.assertNotRegex(_code(SUDOERS.read_text(encoding="utf-8")), r"NOPASSWD:\s*ALL")

	def test_frappe_gets_nothing(self):
		self.assertEqual([r for r in _rules() if r.startswith("frappe ")], ["frappe ALL=(ALL:ALL) !ALL"])

	def test_deploy_gets_the_restart_as_root_and_bench_runs_verbs_as_frappe(self):
		self.assertEqual(
			_grants("deploy"),
			{
				("root", RESTART),
				("frappe", f"{BENCH_RUN} deploy"),
				("frappe", f"{BENCH_RUN} upstream *"),
				("frappe", f"{BENCH_RUN} state"),
				("frappe", f"{BENCH_RUN} record"),
				("frappe", f"{BENCH_RUN} health *"),
			},
		)

	def test_the_deploy_accounts_environment_is_sudos(self):
		"""Nothing the deploy account sets reaches bench-run: not ALLOW_DOWNGRADE, not BENCH_DIR,
		not a PATH that puts its own `git` first."""
		rules = _rules()
		self.assertIn("Defaults:deploy env_reset", rules)
		self.assertIn(
			'Defaults:deploy secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"',
			rules,
		)
		self.assertNotIn("SETENV", SUDOERS.read_text(encoding="utf-8"))

	def test_visudo_accepts_it(self):
		visudo = shutil.which("visudo") or (
			"/usr/sbin/visudo" if os.path.exists("/usr/sbin/visudo") else None
		)
		_tool_or_skip(self, visudo, "visudo")
		result = subprocess.run([visudo, "-c", "-f", str(SUDOERS)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class OnePathAndOneSetOfVerbsTests(unittest.TestCase):
	def test_bench_run_is_one_path_everywhere(self):
		self.assertEqual(_sh_assignment(INSTALLER, "BENCH_RUN_DIR") + "/bench-run", BENCH_RUN)
		self.assertIn(f'BENCH_RUN = "{BENCH_RUN}"', UPSTREAM_AUTO.read_text(encoding="utf-8"))
		for yaml in (DEPLOY_YAML, UPSTREAM_YAML):
			text = yaml.read_text(encoding="utf-8")
			self.assertEqual(text.count(f"if [ -x {BENCH_RUN} ]; then"), 1, yaml.name)
			self.assertEqual(text.count(f"sudo -n -u frappe {BENCH_RUN} "), 1, yaml.name)
		for rule in _grants("deploy"):
			if rule[0] == "frappe":
				self.assertTrue(rule[1].startswith(f"{BENCH_RUN} "), rule)

	def test_bench_runs_verbs_are_the_sudoers_files(self):
		self.assertEqual(_bench_run_verbs(), set(VERBS))
		allowed = {command.split()[1] for runas, command in _grants("deploy") if runas == "frappe"}
		self.assertEqual(allowed, set(VERBS))

	def test_every_verb_the_triggers_use_is_allowed(self):
		deploy = DEPLOY_YAML.read_text(encoding="utf-8")
		upstream = UPSTREAM_YAML.read_text(encoding="utf-8")
		self.assertIn(f"sudo -n -u frappe {BENCH_RUN} deploy;", deploy)
		self.assertIn(f"sudo -n -u frappe {BENCH_RUN} upstream $$FRAPPE_TAG $$ERPNEXT_TAG;", upstream)
		used = set(
			re.findall(
				r'(?:frappe_command\(|subcommand = )f?"(\w+)', UPSTREAM_AUTO.read_text(encoding="utf-8")
			)
		)
		self.assertEqual(used, {"state", "record", "health", "upstream"})
		self.assertLessEqual(used | {"deploy"}, set(VERBS))

	def test_the_restart_is_the_one_the_triggers_run(self):
		for yaml in (DEPLOY_YAML, UPSTREAM_YAML):
			joined = " ".join(yaml.read_text(encoding="utf-8").replace("\\\n", " ").split())
			self.assertIn('sudo systemctl restart frappe-bench && exec 9>&-"', joined, yaml.name)
		self.assertIn("&& sudo systemctl restart frappe-bench && ", UPSTREAM_AUTO.read_text(encoding="utf-8"))
		self.assertIn(f'default     = "{RESTART}"', VARIABLES_TF.read_text(encoding="utf-8"))
		self.assertIn(("root", RESTART), _grants("deploy"))


class BenchRunTests(unittest.TestCase):
	def setUp(self):
		self.text = BENCH_RUN_SRC.read_text(encoding="utf-8")
		self.code = _code(self.text)

	def test_it_checks_arguments_as_bench_update_does(self):
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "TAG_RE"), _sh_assignment(BENCH_UPDATE, "TAG_RE"))
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "TIME_RE"), _sh_assignment(BENCH_UPDATE, "SINCE_RE"))
		self.assertEqual(
			_sh_assignment(BENCH_RUN_SRC, "RUN_LOCK"), _sh_assignment(BENCH_UPDATE, "RUN_LOCK_NAME")
		)
		wait = re.search(
			r"wait_s=\$\{PRE_MIGRATE_LOCK_WAIT_S:-(\d+)\}", BENCH_UPDATE.read_text(encoding="utf-8")
		)
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "LOCK_WAIT_S"), wait.group(1))

	def test_its_bench_and_account_are_fixed(self):
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "BENCH"), "/home/frappe/frappe-bench")
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "BENCH_USER"), "frappe")
		self.assertEqual(_sh_assignment(INSTALLER, "BENCH"), "/home/frappe/frappe-bench")
		self.assertIn('[ "$(id -un)" = "$BENCH_USER" ] || refuse', self.code)
		# Nothing of the caller's chooses a path: no BENCH_DIR, no ${X:-default}.
		self.assertNotIn("BENCH_DIR", self.code)
		self.assertNotRegex(self.code, r"\$\{[A-Za-z_]\w*:-")

	def test_it_never_evaluates_an_argument(self):
		for absent in ("eval", "bash -c", "sh -c", "source ", ". /"):
			self.assertNotIn(absent, self.code, absent)
		execs = re.findall(r"^\s*exec bash (.+)$", self.code, re.M)
		self.assertEqual(
			execs,
			['"$SCRIPT" deploy', '"$SCRIPT" upstream "$2" "$3"', '"$SCRIPT" "$1"', '"$SCRIPT" "$@"'],
		)

	def test_a_downgrade_is_never_passed_on(self):
		self.assertIn("unset ALLOW_DOWNGRADE", self.code)

	def test_deploy_takes_the_benchs_lock_before_the_fetch_and_hands_it_over(self):
		block = self.code[self.code.index("deploy)") : self.code.index(";;")]
		steps = [line.strip() for line in block.splitlines()[1:] if line.strip()]
		self.assertEqual(
			steps,
			[
				'[ "$#" -eq 1 ] || refuse "deploy takes no arguments"',
				'exec 8>>"$RUN_LOCK"',
				'flock --verbose -w "$LOCK_WAIT_S" 8',
				'git -C "$APP" fetch upstream main 8>&-',
				'git -C "$APP" checkout FETCH_HEAD -- infra/bench_update.sh 8>&-',
				'exec bash "$SCRIPT" deploy',
			],
		)
		script = _code(BENCH_UPDATE.read_text(encoding="utf-8"))
		deploy = script[script.index("deploy() {") : script.index("\n}\n", script.index("deploy() {"))]
		self.assertIn("holds_run_lock ||", deploy)
		self.assertNotIn("acquire_run_lock", deploy)
		self.assertLess(deploy.index("check_redis"), deploy.index("take_backup"))
		self.assertLess(deploy.index("take_backup"), deploy.index("reset --hard FETCH_HEAD"))
		self.assertLess(deploy.index("reset --hard FETCH_HEAD"), deploy.index("--site all migrate"))

	def test_shellcheck(self):
		_tool_or_skip(self, shutil.which("shellcheck"), "shellcheck")
		for path in (BENCH_RUN_SRC, INSTALLER, CONTAINER_CHECK):
			result = subprocess.run(["shellcheck", "-s", "bash", str(path)], capture_output=True, text=True)
			self.assertEqual(result.returncode, 0, f"{path.name}:\n{result.stdout}{result.stderr}")


class InstallerTests(unittest.TestCase):
	def setUp(self):
		self.code = _code(INSTALLER.read_text(encoding="utf-8"))

	def test_it_reads_no_path_from_the_environment(self):
		"""It runs as root: no variable the caller sets may move what it installs or where."""
		self.assertNotRegex(self.code, r"\$\{(?!SUDO_USER:-)\w+:-")
		for name in ("SUDOERS_D", "DROPIN", "BENCH_RUN_DIR", "BENCH_RUN", "BENCH", "BENCH_SCRIPT"):
			self.assertRegex(self.code, rf"(?m)^readonly {name}=", name)

	def test_every_command_the_triggers_run_is_asked_and_so_are_the_refusals(self):
		block = self.code[
			self.code.index("expectations() {") : self.code.index(
				"\nEOF\n", self.code.index("expectations() {")
			)
		]
		lines = [line.split() for line in block.splitlines() if line.startswith(("yes ", "no "))]
		yes = {(acct, runas, " ".join(cmd)) for want, acct, runas, *cmd in lines if want == "yes"}
		no = {(acct, runas, " ".join(cmd)) for want, acct, runas, *cmd in lines if want == "no"}
		self.assertIn(("$DEPLOY_USER", "root", RESTART), yes)
		for verb in VERBS:
			self.assertTrue(
				any(
					acct == "$DEPLOY_USER" and runas == "$BENCH_USER" and cmd.startswith(f"$BENCH_RUN {verb}")
					for acct, runas, cmd in yes
				),
				verb,
			)
		self.assertIn(("$ADMIN", "root", "/bin/bash"), yes)
		for refused in (
			("$DEPLOY_USER", "root", "/bin/bash"),
			("$DEPLOY_USER", "$BENCH_USER", "/bin/bash"),
			("$DEPLOY_USER", "root", "$BENCH_RUN deploy"),
			("$BENCH_USER", "root", "/bin/bash"),
		):
			self.assertIn(refused, no)

	def test_a_wrong_answer_undoes_the_install(self):
		install = self.code[self.code.index("install_rules() {") : self.code.index("rollback_rules() {")]
		self.assertIn("visudo -c -q", install)
		self.assertLess(install.index("visudo -c -q"), install.index("if ! verify; then"))
		self.assertEqual(install.count("undo\n"), 2)
		self.assertLess(
			install.index('install -o root -g root -m 0440 "$sudoers" "$SUDOERS_D/.$DROPIN_NAME.new"'),
			install.index('mv -f -T "$SUDOERS_D/.$DROPIN_NAME.new" "$DROPIN"'),
		)
		self.assertIn("visudo -c -q -f", self.code)

	def test_it_copies_from_the_checkout_without_following_a_link(self):
		self.assertIn("iflag=nofollow", self.code)
		self.assertIn('[ ! -L "$src" ]', self.code)


class RunbookTests(unittest.TestCase):
	def test_it_covers_checks_install_proof_deploy_and_rollback(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		for needed in (
			"install_deploy_sudo.sh --check",
			"install_deploy_sudo.sh --rollback",
			"sudo -l -U deploy",
			"gcloud builds triggers run app-deploy-prod --branch=main --project erpnext-465317 --region us-east1",
			"visudo",
			"google-sudoers",
			"sudo -i",
		):
			self.assertIn(needed, text, needed)


class ContainerTests(unittest.TestCase):
	"""The rules tried for real: tests/data/deploy_sudo_container_check.sh as root in a throwaway
	debian:12 container, with the repository mounted read-only."""

	def test_the_rules_hold_in_a_debian_12_container(self):
		docker = shutil.which("docker")
		usable = False
		if docker:
			usable = subprocess.run([docker, "info"], capture_output=True, text=True).returncode == 0
		_tool_or_skip(self, usable, "a running docker")
		result = subprocess.run(
			[
				docker,
				"run",
				"--rm",
				"-v",
				f"{REPO_ROOT}:/repo:ro",
				CONTAINER_IMAGE,
				"bash",
				"/repo/erpnext_enhancements/tests/data/deploy_sudo_container_check.sh",
			],
			capture_output=True,
			text=True,
			timeout=900,
		)
		lines = result.stdout.splitlines()
		failed = [line for line in lines if line.startswith("not ok")]
		self.assertEqual(failed, [], "\n".join(lines[-15:]) + result.stderr[-2000:])
		self.assertEqual(result.returncode, 0, "\n".join(lines[-15:]) + result.stderr[-2000:])
		self.assertIn("ALL PASSED", lines)
		self.assertGreater(len([line for line in lines if line.startswith("ok - ")]), 60)


if __name__ == "__main__":
	unittest.main()
