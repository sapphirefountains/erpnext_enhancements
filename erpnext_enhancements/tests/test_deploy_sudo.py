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
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
SUDOERS = INFRA / "configs" / "deploy_sudo" / "sudoers"
BENCH_RUN_SRC = INFRA / "configs" / "deploy_sudo" / "bench-run"
INSTALLER = INFRA / "configs" / "install_deploy_sudo.sh"
BENCH_UPDATE = INFRA / "bench_update.sh"
#: What infra/cloudbuild-deploy.yaml's one step runs (v1.880.3): the deploy's shell, as it reads it.
DEPLOY_SCRIPT = INFRA / "deploy" / "cloudbuild_deploy.sh"
UPSTREAM_YAML = INFRA / "cloudbuild-upstream.yaml"
UPSTREAM_AUTO = INFRA / "upstream_auto.py"
VARIABLES_TF = INFRA / "variables.tf"
RUNBOOK = INFRA / "docs" / "deploy-sudo.md"
CONTAINER_CHECK = Path(__file__).resolve().parent / "data" / "deploy_sudo_container_check.sh"

BENCH_RUN = "/usr/local/lib/sapphire-deploy/bench-run"
RESTART = "/usr/bin/systemctl restart frappe-bench"
#: The sudoers file's arguments for the two verbs that take them: a wildcard each, which leaves the
#: check to bench-run. Not regular expressions: C sudo takes them from 1.9.10, but sudo-rs (newer
#: Ubuntu releases, and the CI runner's visudo) refuses them, and a VM moved to it would stop deploying.
UPSTREAM_ARGS = "upstream *"
HEALTH_ARGS = "health *"
#: A prod deploy's commit (bench-run 2, v1.878.0): the same trailing wildcard. sudo-rs forbids every
#: other wildcard in arguments, so forty [0-9a-f] classes would stop a VM moved to it from deploying.
DEPLOY_ARGS = "deploy *"
#: The one argument bench-run's `deploy` takes, as bench-run and bench_update.sh both spell it.
COMMIT_RE = "^[0123456789abcdef]{40}$"
#: What each remote command's bench-run branch says when the deploy account could still sudo a
#: root shell (tests/test_pre_migrate_backup.py holds the same text).
ROOT_SHELL_WARNING = (
	"if sudo -n -l /bin/bash >/dev/null 2>&1; then echo 'WARNING: deploy can still sudo a root shell "
	"on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)' >&2; fi && "
	"if id -nG | tr ' ' '\\n' | grep -qxE 'docker|lxd|disk'; then echo 'WARNING: deploy is in docker, lxd or disk, which reach root "
	"without sudo (infra/docs/deploy-sudo.md)' >&2; fi && "
)
#: The three files the runbook fetches and checks, as its sha256sum list names them.
PUBLISHED = {
	"install_deploy_sudo.sh": INSTALLER,
	"deploy_sudo/sudoers": SUDOERS,
	"deploy_sudo/bench-run": BENCH_RUN_SRC,
}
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
				("frappe", f"{BENCH_RUN} {DEPLOY_ARGS}"),
				("frappe", f"{BENCH_RUN} {UPSTREAM_ARGS}"),
				("frappe", f"{BENCH_RUN} state"),
				("frappe", f"{BENCH_RUN} record"),
				("frappe", f"{BENCH_RUN} {HEALTH_ARGS}"),
			},
		)
		frappe_side = SUDOERS.read_text(encoding="utf-8").split("deploy ALL=(frappe)", 1)[1]
		self.assertEqual(_code(frappe_side).count("*"), 3)

	def test_the_three_wildcards_leave_the_arguments_to_bench_run(self):
		"""`upstream *`, `health *` and `deploy *` let any arguments past sudo; bench-run checks them,
		with bench_update.sh's own patterns, before anything runs (BenchRunTests here, the run tests in
		test_pre_migrate_backup, and the container check, which runs each refused shape for real).
		Regular expressions in sudoers would check them twice, but only C sudo 1.9.10 and later reads
		them: sudo-rs, which newer Ubuntu releases ship (the CI runner's visudo is sudo-rs), refuses
		them, and a VM moved to it would stop every deploy. Character classes are the same story: C sudo
		reads them, sudo-rs allows no wildcard in arguments but a final "*"."""
		frappe_side = _code(SUDOERS.read_text(encoding="utf-8").split("deploy ALL=(frappe)", 1)[1])
		self.assertNotIn(" ^", frappe_side)
		self.assertNotIn("$,", frappe_side)
		self.assertNotIn("[", frappe_side)
		self.assertNotIn("?", frappe_side)
		for line in frappe_side.splitlines():
			if "*" in line:
				self.assertRegex(line, r" \*(, \\)?$", line)
		code = _code(BENCH_RUN_SRC.read_text(encoding="utf-8"))
		self.assertIn("[[ $2 =~ $TAG_RE ]] && [[ $3 =~ $TAG_RE ]]", code)
		self.assertIn("[[ $2 =~ $TIME_RE ]] && [[ ${3:-$2} =~ $TIME_RE ]]", code)
		self.assertIn('[ "$#" -eq 3 ]', code)
		self.assertIn('{ [ "$#" -eq 2 ] || [ "$#" -eq 3 ]; }', code)
		self.assertIn('elif [ "$#" -eq 2 ] && [[ $2 =~ $COMMIT_RE ]]; then', code)
		self.assertEqual(_sh_assignment(BENCH_RUN_SRC, "COMMIT_RE"), COMMIT_RE)
		self.assertEqual(_sh_assignment(BENCH_UPDATE, "COMMIT_RE"), COMMIT_RE)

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
		"""Only C sudo's visudo, the one production runs (Debian 12, sudo 1.9.13). The CI runner
		(ubuntu-26.04) ships sudo-rs, whose visudo parses a different language, so there this is left
		to the container check, which runs Debian 12's visudo over the same file."""
		visudo = shutil.which("visudo") or (
			"/usr/sbin/visudo" if os.path.exists("/usr/sbin/visudo") else None
		)
		_tool_or_skip(self, visudo, "visudo")
		version = subprocess.run([visudo, "-V"], capture_output=True, text=True)
		first = (version.stdout or version.stderr).splitlines()[:1]
		if not re.match(r"visudo version 1\.\d", first[0] if first else ""):
			self.skipTest(
				f"this visudo is not C sudo's ({first[0] if first else 'no version'}); the container check runs it"
			)
		result = subprocess.run([visudo, "-c", "-f", str(SUDOERS)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def _after_the_restart(joined, is_deploy):
	"""What the remote command does after `sudo systemctl restart frappe-bench`. On the deploy that
	is first a prod build's check of the commit it deployed (v1.877.0; POST_CHECK in
	tests/test_pre_migrate_backup.py runs it), one `if` that does nothing on TEST; then, on both
	files, only the command that closes the deploy user's lock."""
	after = joined.split("sudo systemctl restart frappe-bench && ", 1)[1]
	if is_deploy:
		assert after.startswith("if [ -n '$PIN' ]; then "), after[:80]
		after = after[after.index(" fi; fi && ") + len(" fi; fi && ") :]
	return after


class OnePathAndOneSetOfVerbsTests(unittest.TestCase):
	def test_bench_run_is_one_path_everywhere(self):
		self.assertEqual(_sh_assignment(INSTALLER, "BENCH_RUN_DIR") + "/bench-run", BENCH_RUN)
		self.assertIn(f'BENCH_RUN = "{BENCH_RUN}"', UPSTREAM_AUTO.read_text(encoding="utf-8"))
		# The deploy asks bench-run twice: `deploy`, and after the restart a prod build's `state`
		# (the commit it deployed, v1.877.0), each behind its own `if [ -x ]`.
		for yaml, times in ((DEPLOY_SCRIPT, 2), (UPSTREAM_YAML, 1)):
			text = yaml.read_text(encoding="utf-8")
			self.assertEqual(text.count(f"if [ -x {BENCH_RUN} ]; then"), times, yaml.name)
			self.assertEqual(text.count(f"sudo -n -u frappe {BENCH_RUN} "), times, yaml.name)
		self.assertIn(
			f"sudo -n -u frappe {BENCH_RUN} state 2>/dev/null | ", DEPLOY_SCRIPT.read_text(encoding="utf-8")
		)
		for rule in _grants("deploy"):
			if rule[0] == "frappe":
				self.assertTrue(rule[1].startswith(f"{BENCH_RUN} "), rule)

	def test_bench_runs_verbs_are_the_sudoers_files(self):
		self.assertEqual(_bench_run_verbs(), set(VERBS))
		allowed = {
			command.split()[1].lstrip("^") for runas, command in _grants("deploy") if runas == "frappe"
		}
		self.assertEqual(allowed, set(VERBS))

	def test_every_verb_the_triggers_use_is_allowed(self):
		deploy = DEPLOY_SCRIPT.read_text(encoding="utf-8")
		upstream = UPSTREAM_YAML.read_text(encoding="utf-8")
		self.assertIn(f'sudo -n -u frappe {BENCH_RUN} deploy \\${{PINNED:+\\"\\$PINNED\\"}};', deploy)
		self.assertIn(f"sudo -n -u frappe {BENCH_RUN} upstream $$FRAPPE_TAG $$ERPNEXT_TAG;", upstream)
		used = set(
			re.findall(
				r'(?:frappe_command\(|subcommand = )f?"(\w+)', UPSTREAM_AUTO.read_text(encoding="utf-8")
			)
		)
		self.assertEqual(used, {"state", "record", "health", "upstream"})
		self.assertLessEqual(used | {"deploy"}, set(VERBS))

	def test_the_restart_is_the_one_the_triggers_run(self):
		for yaml in (DEPLOY_SCRIPT, UPSTREAM_YAML):
			joined = " ".join(yaml.read_text(encoding="utf-8").replace("\\\n", " ").split())
			self.assertIn("sudo systemctl restart frappe-bench && ", joined, yaml.name)
			self.assertTrue(
				_after_the_restart(joined, yaml == DEPLOY_SCRIPT).startswith('exec 9>&-"'), yaml.name
			)
		self.assertIn("&& sudo systemctl restart frappe-bench && ", UPSTREAM_AUTO.read_text(encoding="utf-8"))
		self.assertIn(f'default     = "{RESTART}"', VARIABLES_TF.read_text(encoding="utf-8"))
		self.assertIn(("root", RESTART), _grants("deploy"))

	def test_each_command_warns_when_a_root_shell_is_still_allowed(self):
		"""Where bench-run is installed, every remote command first asks sudo whether the deploy
		account could still get a root shell and says so in the build log, then goes on."""
		for yaml, after in ((DEPLOY_SCRIPT, "PINNED= && "), (UPSTREAM_YAML, "sudo -n -u frappe ")):
			joined = " ".join(yaml.read_text(encoding="utf-8").replace("\\\n", " ").split())
			self.assertIn(f"if [ -x {BENCH_RUN} ]; then {ROOT_SHELL_WARNING}{after}", joined, yaml.name)
		self.assertIn(
			f"if [ -x {BENCH_RUN} ]; then {ROOT_SHELL_WARNING}sudo -n -u frappe {BENCH_RUN} state; else ",
			self.upstream_auto().frappe_command("state"),
		)

	def test_the_group_warning_matches_whole_group_names_only(self):
		"""`grep -w` counts `-` as a word boundary, so a group called docker-users would have warned
		on every deploy and stopped the nightly update at ATTENTION. Each group name is matched whole.
		Run for real, with a stand-in `id`."""
		_tool_or_skip(self, sys.platform.startswith("linux") and shutil.which("bash"), "Linux with bash")
		check = ROOT_SHELL_WARNING.split("fi && ")[1] + "fi"
		self.assertTrue(
			check.startswith("if id -nG | tr ' ' '\\n' | grep -qxE 'docker|lxd|disk'; then"), check
		)
		cases = {
			"deploy adm docker-users lxd-agent diskless": False,
			"deploy adm google-sudoers": False,
			"deploy": False,
			"deploy adm docker": True,
			"deploy lxd": True,
			"deploy disk adm": True,
		}
		with tempfile.TemporaryDirectory() as stubs:
			stub = Path(stubs) / "id"
			for groups, warns in cases.items():
				stub.write_text(f"#!/bin/sh\necho '{groups}'\n", encoding="utf-8")
				stub.chmod(0o755)
				result = subprocess.run(
					["bash", "-c", check],
					env={"PATH": f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}"},
					capture_output=True,
					text=True,
				)
				self.assertEqual(result.returncode, 0, groups)
				self.assertEqual("WARNING: deploy is in docker, lxd or disk" in result.stderr, warns, groups)

	def upstream_auto(self):
		import importlib.util
		import sys

		name = "upstream_auto_for_sudo_tests"
		spec = importlib.util.spec_from_file_location(name, UPSTREAM_AUTO)
		module = importlib.util.module_from_spec(spec)
		sys.modules[name] = module  # its dataclasses look their module up there
		self.addCleanup(sys.modules.pop, name, None)
		spec.loader.exec_module(module)
		return module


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
			[
				'"$SCRIPT" deploy',
				'"$SCRIPT" deploy "$pin"',
				'"$SCRIPT" upstream "$2" "$3"',
				'"$SCRIPT" "$1"',
				'"$SCRIPT" "$@"',
			],
		)

	def test_it_drops_the_callers_environment_and_sets_its_own(self):
		"""Whatever sudo was told to keep, nothing the caller set (ALLOW_DOWNGRADE, BENCH_DIR,
		PRE_MIGRATE_*, GIT_*, PATH) reaches git or bench_update.sh; `bash -p` keeps BASH_ENV,
		SHELLOPTS and exported functions out before the first line runs."""
		self.assertEqual(self.text.splitlines()[0], "#!/bin/bash -p")
		cleanup = self.code.index("done < <(compgen -e)")
		self.assertIn('unset "$name"', self.code[:cleanup])
		exports = re.findall(r"^export (.+)$", self.code, re.M)
		self.assertEqual(
			exports,
			[
				"PATH=$SAFE_PATH:$BENCH_HOME/.local/bin",
				"HOME=$BENCH_HOME USER=$BENCH_USER LOGNAME=$BENCH_USER LANG=C.UTF-8",
				"BENCH_RUN_VERSION",
			],
		)
		self.assertLess(cleanup, self.code.index("export PATH="))
		self.assertLess(self.code.index("export BENCH_RUN_VERSION"), self.code.index('case "${1:-}" in'))
		self.assertEqual(
			_sh_assignment(BENCH_RUN_SRC, "SAFE_PATH"),
			"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
		)

	def test_it_has_a_version_that_state_reports(self):
		self.assertRegex(_sh_assignment(BENCH_RUN_SRC, "BENCH_RUN_VERSION"), r"^[1-9][0-9]*$")
		self.assertIn("printf 'bench-run %s: %s\\n' \"$BENCH_RUN_VERSION\"", self.code)
		state = _code(BENCH_UPDATE.read_text(encoding="utf-8"))
		state = state[state.index("state() {") : state.index("\n}\n", state.index("state() {"))]
		self.assertIn('"bench_run":"%s"', state)
		self.assertIn("run_version=${BENCH_RUN_VERSION:-}", state)
		self.assertIn("run_version=${run_version//[^0-9]/}", state)

	def test_deploy_takes_the_benchs_lock_before_the_fetch_and_hands_it_over(self):
		block = self.code[self.code.index("deploy)") : self.code.index(";;")]
		steps = [line.strip() for line in block.splitlines()[1:] if line.strip()]
		self.assertEqual(
			steps,
			[
				'if [ "$#" -eq 1 ]; then',
				'pin=""',
				'elif [ "$#" -eq 2 ] && [[ $2 =~ $COMMIT_RE ]]; then',
				"pin=$2",
				"else",
				'refuse "deploy takes no argument, or one full commit (40 lowercase hex digits)"',
				"fi",
				'exec 8>>"$RUN_LOCK"',
				'flock --verbose -w "$LOCK_WAIT_S" 8',
				'git -C "$APP" fetch upstream main 8>&-',
				'if [ -z "$pin" ]; then',
				'git -C "$APP" checkout FETCH_HEAD -- infra/bench_update.sh 8>&-',
				'exec bash "$SCRIPT" deploy',
				"fi",
				"fetched=$(git -C \"$APP\" rev-parse --verify --quiet 'FETCH_HEAD^{commit}' 8>&-) || "
				'fetched="a commit that could not be read"',
				'[ "$fetched" = "$pin" ] || moved "$pin" "$fetched"',
				"printf 'bench-run: main is at %s, the commit this deploy is for; deploying exactly that commit\\n' "
				'"$pin" >&2',
				'git -C "$APP" checkout "$pin" -- infra/bench_update.sh 8>&-',
				'exec bash "$SCRIPT" deploy "$pin"',
			],
		)
		script = _code(BENCH_UPDATE.read_text(encoding="utf-8"))
		deploy = script[script.index("deploy() {") : script.index("\n}\n", script.index("deploy() {"))]
		self.assertIn("holds_run_lock ||", deploy)
		self.assertNotIn("acquire_run_lock", deploy)
		self.assertNotIn(" fetch ", deploy)
		self.assertIn("local target=FETCH_HEAD", deploy)
		self.assertLess(deploy.index("holds_run_lock"), deploy.index("[[ $1 =~ $COMMIT_RE ]]"))
		self.assertLess(deploy.index("[[ $1 =~ $COMMIT_RE ]]"), deploy.index('cat-file -e "$1^{commit}"'))
		self.assertLess(deploy.index('cat-file -e "$1^{commit}"'), deploy.index("target=$1"))
		self.assertLess(deploy.index("target=$1"), deploy.index("check_redis"))
		self.assertLess(deploy.index("check_redis"), deploy.index("take_backup"))
		self.assertLess(deploy.index("take_backup"), deploy.index('reset --hard "$target"'))
		self.assertLess(deploy.index('reset --hard "$target"'), deploy.index("--site all migrate"))

	def test_deploy_with_a_commit_exits_3_before_anything_is_checked_out(self):
		"""The refusal the deploy script's own VM check uses (infra/deploy/cloudbuild_deploy.sh: exit 3,
		the same words), and
		it comes after the fetch, under the lock, and before the checkout of the script."""
		moved = self.code[
			self.code.index("moved() {") : self.code.index("\n}\n", self.code.index("moved() {"))
		]
		self.assertIn("exit 3", moved)
		self.assertIn("a newer commit is on main; approve the newest waiting build instead", moved)
		self.assertIn("Nothing was deployed", moved)
		block = self.code[self.code.index("deploy)") : self.code.index(";;")]
		self.assertLess(block.index("flock --verbose"), block.index("fetch upstream main"))
		self.assertLess(block.index("fetch upstream main"), block.index("rev-parse --verify --quiet"))
		self.assertLess(block.index('moved "$pin" "$fetched"'), block.index('checkout "$pin" --'))
		self.assertEqual(block.count(" fetch "), 1)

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
		commit = "0123456789abcdef0123456789abcdef01234567"
		self.assertRegex(commit, COMMIT_RE)
		self.assertIn(("$DEPLOY_USER", "$BENCH_USER", f"$BENCH_RUN deploy {commit}"), yes)
		for refused in (
			("$DEPLOY_USER", "root", "/bin/bash"),
			("$DEPLOY_USER", "$BENCH_USER", "/bin/bash"),
			("$DEPLOY_USER", "root", "$BENCH_RUN deploy"),
			("$DEPLOY_USER", "root", f"$BENCH_RUN deploy {commit}"),
			("$DEPLOY_USER", "$BENCH_USER", "$BENCH_RUN clear-mark"),
			("$DEPLOY_USER", "$BENCH_USER", "$BENCH_RUN deploynow"),
			("$BENCH_USER", "root", "/bin/bash"),
		):
			self.assertIn(refused, no)

	def test_any_way_out_of_a_half_done_install_undoes_it(self):
		"""A wrong answer, an error, or the SSH window closing (SIGHUP) mid-install: the EXIT trap
		undoes it while INSTALLING is 1, from the first change to the last check."""
		install = self.code[self.code.index("install_rules() {") : self.code.index("rollback_rules() {")]
		first_change = install.index('install -o root -g root -m 0755 "$bench_run"')
		self.assertLess(install.index("INSTALLING=1"), first_change)
		self.assertLess(install.index('cp -p -- "$DROPIN"'), install.index("INSTALLING=1"))
		self.assertLess(install.index("visudo -c -q"), install.index("verify ||"))
		self.assertLess(install.index("verify ||"), install.index("real_call ||"))
		self.assertLess(install.index("real_call ||"), install.index("INSTALLING=0"))
		self.assertLess(
			install.index('install -o root -g root -m 0440 "$sudoers" "$SUDOERS_D/.$DROPIN_NAME.new"'),
			install.index('mv -f -T "$SUDOERS_D/.$DROPIN_NAME.new" "$DROPIN"'),
		)
		on_exit = self.code[
			self.code.index("on_exit() {") : self.code.index("\n}\n", self.code.index("on_exit() {"))
		]
		self.assertIn('if [ "$INSTALLING" -eq 1 ]; then undo; fi', on_exit)
		for trap in (
			"trap on_exit EXIT",
			"trap 'exit 129' HUP",
			"trap 'exit 130' INT",
			"trap 'exit 143' TERM",
		):
			self.assertIn(trap, self.code)
		self.assertIn("visudo -c -q -f", self.code)

	def test_the_whole_configuration_must_pass_visudo_before_an_install_and_never_stops_a_rollback(self):
		"""Without -f, visudo checks every included file's owner and mode (0440) too, which sudo itself
		does not, so a 0644 file in /etc/sudoers.d (as the startup script wrote it before v1.871.0)
		passed sudo but would fail the install's own `visudo -c` and undo every install. Preflight says
		so first, with the chmod. A rollback runs every step whatever visudo says, and only reports."""
		problems = self.code[
			self.code.index("config_problems() {") : self.code.index(
				"\n}\n", self.code.index("config_problems() {")
			)
		]
		self.assertIn("out=$(visudo -c 2>&1) && return 0", problems)
		self.assertIn("sudo chmod 0440 $file", problems)
		preflight = self.code[self.code.index("preflight() {") : self.code.index("same_as() {")]
		self.assertIn('while IFS= read -r line; do note "$line"; done < <(config_problems)', preflight)
		rollback = self.code[self.code.index("rollback_rules() {") :]
		rollback = rollback[: rollback.index("\n}\n")]
		removals = rollback.index('for path in "$DROPIN" "$BENCH_RUN"; do')
		self.assertIn("set +e", rollback[:removals])
		self.assertNotIn("die", rollback)
		self.assertLess(removals, rollback.index("config_problems"))
		self.assertLess(rollback.index('restore_groups "${pairs[@]}"'), rollback.index("config_problems"))

	def test_a_rollback_checks_what_it_removed_and_cannot_be_cut_off(self):
		"""Each removal is checked, not assumed, and whatever stayed (a file, a membership it could not
		put back) is listed and ends the rollback non-zero. A hangup or Ctrl-C mid-rollback is ignored,
		and the groups record is replaced whole (written aside, then renamed), never emptied first."""
		rollback = self.code[self.code.index("rollback_rules() {") :]
		rollback = rollback[: rollback.index("\n}\n")]
		self.assertLess(
			rollback.index("trap '' HUP INT TERM"), rollback.index('for path in "$DROPIN" "$BENCH_RUN"; do')
		)
		self.assertIn('if [ -e "$path" ]; then\n\t\t\tleft+=("$path")', rollback)
		self.assertIn('left+=("the group memberships still listed in $GROUPS_FILE")', rollback)
		self.assertIn(
			'printf \'%s\\n\' "${pairs[@]}" >"$GROUPS_FILE.new" && mv -f -T "$GROUPS_FILE.new" "$GROUPS_FILE"',
			rollback,
		)
		self.assertNotIn('rm -f -- "$GROUPS_FILE"\n\t\tprintf', rollback)
		self.assertTrue(rollback.rstrip().endswith("return 1\n\tfi"), rollback[-120:])
		self.assertIn("rollback) rollback_rules || exit 1 ;;", self.code)
		on_exit = self.code[
			self.code.index("on_exit() {") : self.code.index("\n}\n", self.code.index("on_exit() {"))
		]
		self.assertLess(on_exit.index("set +e"), on_exit.index("undo"))
		startup = (INFRA / "configs" / "startup_script.sh").read_text(encoding="utf-8")
		self.assertIn("chmod 0440 /etc/sudoers.d/${deploy_user}", startup)

	def test_it_runs_only_from_a_copy_only_root_can_change(self):
		"""The bench's checkout belongs to frappe; run from there, the installer (as root) would run
		whatever frappe left in it. So it refuses unless its directory, every directory above, and its
		three files are root's alone, and it never runs git or anything as frappe."""
		main = self.code[self.code.index('[ "$(id -u)" -eq 0 ] || die "run it with sudo"') :]
		self.assertLess(main.index("check_source"), main.index("STAGE=$(mktemp -d)"))
		self.assertLess(main.index("check_source"), main.index("case $MODE in"))
		source = self.code[
			self.code.index("check_source() {") : self.code.index(
				"\n}\n", self.code.index("check_source() {")
			)
		]
		for part in (
			'root_only_path "$HERE"',
			'root_only_path "$HERE/deploy_sudo"',
			'root_only_file "$HERE/${0##*/}"',
			'root_only_file "$SRC_SUDOERS"',
			'root_only_file "$SRC_BENCH_RUN"',
		):
			self.assertIn(part, source)
		for absent in ("git ", 'runuser -u "$BENCH_USER"', "su -"):
			self.assertNotIn(absent, self.code, absent)
		self.assertIn("iflag=nofollow", self.code)

	def test_it_takes_the_two_accounts_out_of_groups_that_reach_root_and_can_put_them_back(self):
		"""Google's guest agent puts an account it creates into docker and lxd when those groups exist,
		and either is root with no sudo at all. The install takes deploy and frappe out of those groups,
		inside the window an undo covers, writes each membership down first, and checks after its sudo
		questions that they are gone; an undo puts back what this run took, a rollback what any install
		took, and a membership it cannot put back stays on the record."""
		self.assertEqual(_sh_assignment(INSTALLER, "ROOT_GROUPS"), "docker lxd disk")
		self.assertEqual(_sh_assignment(INSTALLER, "GROUPS_FILE"), "$STATE_DIR/removed-groups")
		take = self.code[
			self.code.index("take_root_groups() {") : self.code.index(
				"\n}\n", self.code.index("take_root_groups() {")
			)
		]
		self.assertLess(take.index('>>"$GROUPS_FILE"'), take.index('gpasswd -d "$account" "$group"'))
		self.assertIn('for account in "$DEPLOY_USER" "$BENCH_USER"; do', take)
		install = self.code[self.code.index("install_rules() {") : self.code.index("rollback_rules() {")]
		self.assertLess(install.index("INSTALLING=1"), install.index("take_root_groups"))
		self.assertLess(install.index("verify ||"), install.index("groups_clear ||"))
		self.assertLess(install.index("groups_clear ||"), install.index("INSTALLING=0"))
		undo = self.code[self.code.index("undo() {") : self.code.index("\n}\n", self.code.index("undo() {"))]
		self.assertIn('restore_groups "${TAKEN[@]+"${TAKEN[@]}"}"', undo)
		rollback = self.code[self.code.index("rollback_rules() {") :]
		self.assertIn('restore_groups "${pairs[@]}"', rollback)
		restore = self.code[
			self.code.index("restore_groups() {") : self.code.index(
				"\n}\n", self.code.index("restore_groups() {")
			)
		]
		self.assertIn('restored+=("$pair")', restore)
		self.assertIn("grep -vxF -f <(printf '%s\\n' \"${restored[@]}\")", restore)
		# The only groups it ever changes are these, and only for these two accounts.
		self.assertEqual(self.code.count("gpasswd -d"), 1)
		self.assertEqual(self.code.count('gpasswd -a "$account" "$group"'), 1)

	def test_its_real_call_runs_as_deploy_detached_and_read_only(self):
		real = self.code[
			self.code.index("real_call() {") : self.code.index("\n}\n", self.code.index("real_call() {"))
		]
		self.assertIn(
			'setsid -w runuser -u "$DEPLOY_USER" -- sudo -n -u "$BENCH_USER" "$BENCH_RUN" state', real
		)
		self.assertIn('UPSTREAM-AUTO-JSON {"kind":"bench"', real)

	def test_a_rollback_says_when_the_old_chain_cannot_run(self):
		rollback = self.code[self.code.index("rollback_rules() {") :]
		self.assertIn('runuser -u "$DEPLOY_USER" -- sudo -n -u "$BENCH_USER" /usr/bin/bash -c true', rollback)
		self.assertIn("deploys will FAIL now", rollback)


class RunbookTests(unittest.TestCase):
	def test_it_covers_checks_install_proof_deploy_and_rollback(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		for needed in (
			'sudo bash "$D/install_deploy_sudo.sh" --check',
			'sudo bash "$D/install_deploy_sudo.sh"\n',
			'sudo bash "$D/install_deploy_sudo.sh" --rollback',
			"sudo -l -U deploy",
			"gcloud builds triggers run app-deploy-prod --branch=main --project erpnext-465317 --region us-east1",
			"visudo",
			"google-sudoers",
			"sudo -i",
			"https://raw.githubusercontent.com/sapphirefountains/erpnext_enhancements/$C/infra/configs/$f",
			"sha256sum -c",
			"D=/root/deploy-sudo-$C",
			"Roll back on each VM first, then revert",
		):
			self.assertIn(needed, text, needed)
		self.assertNotIn("gpasswd -d deploy google-sudoers", text)
		self.assertNotIn(
			"/home/frappe/frappe-bench/apps/erpnext_enhancements/infra/configs/install_deploy_sudo.sh", text
		)

	def test_it_publishes_the_sha256_of_each_file_it_fetches(self):
		"""The runbook fetches the three files from GitHub at the merge commit and checks them
		against these values, so they must be the files' own, in the same commit."""
		import hashlib

		text = RUNBOOK.read_text(encoding="utf-8")
		block = text[text.index("<<'SUMS'\n") + len("<<'SUMS'\n") : text.index("\nSUMS\n")]
		listed = dict(reversed(line.split("  ", 1)) for line in block.splitlines())
		self.assertEqual(set(listed), set(PUBLISHED))
		for name, path in PUBLISHED.items():
			self.assertEqual(listed[name], hashlib.sha256(path.read_bytes()).hexdigest(), name)

	def test_a_private_repository_still_has_a_way_to_get_the_files(self):
		"""raw.githubusercontent.com answers 404 once the repository is private, so the runbook also
		reads the files out of the VM's own checkout: git as frappe (root never runs git in a checkout
		another account owns), the bytes written by root, and one sha256 block that both ways share."""
		text = RUNBOOK.read_text(encoding="utf-8")
		section = text[text.index("## Get the files") : text.index("## Step 1: check")]
		self.assertIn(
			'sudo -u frappe git -C "$A" cat-file blob "$C:infra/configs/$f" | sudo tee "$D/$f"', section
		)
		self.assertIn(
			'sudo -u frappe flock /home/frappe/frappe-bench/.deploy.lock git -C "$A" fetch upstream main',
			section,
		)
		self.assertNotRegex(section, r"(?m)^\s*sudo git ")
		self.assertEqual(text.count("<<'SUMS'"), 1)
		self.assertLess(section.index("cat-file blob"), section.index("<<'SUMS'"))
		self.assertLess(section.index("raw.githubusercontent.com"), section.index("<<'SUMS'"))
		self.assertIn('"Once it is private" block', text[text.index("## Installing bench-run 2") :])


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
