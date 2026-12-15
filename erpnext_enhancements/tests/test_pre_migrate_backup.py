"""Bench-free tests for the pre-migrate backup and the pinned upstream update (v1.839.0).

Two rules, both enforced by files that run nowhere but on a VM:

* every app deploy (infra/cloudbuild-deploy.yaml, which runs infra/deploy/cloudbuild_deploy.sh)
  checks that Redis answers and takes a
  database backup with bench's own `backup` command before `bench migrate`, and stops when
  either fails;
* an upstream update (infra/cloudbuild-upstream.yaml) moves Frappe and ERPNext only to two
  named release tags, never to a branch head, behind the same backup.

Both run infra/bench_update.sh. These tests read the two Cloud Build files (a small reader
for the upstream file's one block scalar, cross-checked with PyYAML where it is installed)
and the deploy script the deploy file's step runs (v1.883.1), run that script whole against
stand-ins for gcloud, curl, git and ssh-keygen (DeployScriptRunTests), run the
upstream file's tag check with `sh`, and run the script itself against a scratch bench with
a stub `bench` (and a stub `df` that can report a chosen free figure) on PATH and real git
repositories standing in for frappe and erpnext. They also cover the rule that only one backup
runs at a time (an flock on the backup directory's lock file), the free-space rule (twice
the newest kept backup plus a margin) and the Redis check that comes before a migrate. That
check runs the bench's own Python: here a stand-in `env/bin/python` that loads a stub `redis`
module, and, in one class, the real Redis client against a small socket server. The script
tests need bash, git, gzip and flock, so they run on Linux; CI sets REQUIRE_DEPLOY_SCRIPT_TOOLS
so that a missing tool fails instead of skipping.

Also here, from a review of the first version: only the backup is written under a narrow file
mode (nginx serves what an update checks out and builds); a backup is written under an
unfinished name and renamed only when it is whole; one run at a time holds the bench's lock,
which the deploy's remote command is run for real to show, with stand-ins for sudo, git,
redis-cli and systemctl; and an update refuses a tag lower than what is installed.

Run: python -m unittest erpnext_enhancements.tests.test_pre_migrate_backup -v
"""

import importlib.util
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
SCRIPT = INFRA / "bench_update.sh"
DEPLOY_YAML = INFRA / "cloudbuild-deploy.yaml"
#: The deploy script, which the deploy file's one step runs (v1.883.1). It was the step's `- |`
#: argument until Cloud Build's 10,000-character limit on an argument stopped every deploy. Cloud
#: Build substitutes nothing in a file, so this is the shell's own text: `$NAME`, never `$$NAME`.
DEPLOY_SCRIPT = INFRA / "deploy" / "cloudbuild_deploy.sh"
#: Where the step finds it: the build's own checkout of its commit, in /workspace.
DEPLOY_SCRIPT_IN_BUILD = "/workspace/infra/deploy/cloudbuild_deploy.sh"
UPSTREAM_YAML = INFRA / "cloudbuild-upstream.yaml"
CLOUD_BUILD_TF = INFRA / "cloud_build.tf"

RUN_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")

#: The release pair every copy-paste example names: what production runs. Move it, and every
#: example with it, when production moves. An example left on an older pair is a downgrade
#: waiting to be pasted.
EXAMPLE_FRAPPE_TAG = "v16.60.2"
EXAMPLE_ERPNEXT_TAG = "v16.60.0"

#: Set by the CI step: a missing tool then fails these tests instead of skipping them.
REQUIRE_TOOLS = os.environ.get("REQUIRE_DEPLOY_SCRIPT_TOOLS") == "1"


def _tool_or_skip(testcase, available, what):
	if available:
		return
	if REQUIRE_TOOLS:
		testcase.fail(f"{what} is required here (REQUIRE_DEPLOY_SCRIPT_TOOLS=1) but is not available")
	raise unittest.SkipTest(f"{what} is not available")


def _code(text):
	"""The text with comment lines dropped, so an absence check is not satisfied by prose."""
	return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _script_block(path):
	"""The step's `- |` block scalar, dedented, exactly as Cloud Build hands it to `sh -c`
	(before its own `$$` -> `$` substitution). The upstream file has one; the deploy file's script
	is a file of its own since v1.883.1 (_deploy_script)."""
	lines = path.read_text(encoding="utf-8").splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == "- |")
	base = len(lines[start]) - len(lines[start].lstrip())
	block = []
	for line in lines[start + 1 :]:
		if line.strip() and len(line) - len(line.lstrip()) <= base:
			break
		block.append(line)
	return textwrap.dedent("\n".join(block)).strip("\n") + "\n"


def _deploy_script():
	"""The deploy script exactly as the deploy step's `sh` reads it: a file, so there is no Cloud
	Build `$$` escape to undo, and its Cloud Build values arrive as environment variables."""
	return DEPLOY_SCRIPT.read_text(encoding="utf-8")


def _top_level_block(path, key):
	"""`key:`'s indented lines at the top level of the file, as {name: value}."""
	lines = path.read_text(encoding="utf-8").splitlines()
	start = lines.index(f"{key}:")
	out = {}
	for line in lines[start + 1 :]:
		if line and not line.startswith(" "):
			break
		if line.strip():
			name, _, value = line.strip().partition(":")
			out[name.strip()] = value.strip()
	return out


def _cloud_build(text):
	"""Cloud Build's own escape: `$$` reaches the shell as `$`."""
	return text.replace("$$", "$")


#: bench-run, the one program the deploy user may run as frappe where infra/configs/install_deploy_sudo.sh
#: has run (v1.871.0, infra/docs/deploy-sudo.md). Each remote command tries it first.
BENCH_RUN = "/usr/local/lib/sapphire-deploy/bench-run"
#: The bench-run branch's first step: a warning in the build log when the deploy user can still
#: sudo a root shell, which goes on to the command after it either way.
ROOT_SHELL_WARNING = (
	"if sudo -n -l /bin/bash >/dev/null 2>&1; then echo 'WARNING: deploy can still sudo a root shell "
	"on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)' >&2; fi && "
	"if id -nG | tr ' ' '\\n' | grep -qxE 'docker|lxd|disk'; then echo 'WARNING: deploy is in docker, lxd or disk, which reach root "
	"without sudo (infra/docs/deploy-sudo.md)' >&2; fi && "
)
_BENCH_RUN_IF = re.compile(
	r"if \[ -x (?P<path>\S+) \]; then (?P<bench_run>.*?); else (?P<fallback>.*?); fi(?= &&)", re.S
)

#: What a prod build refuses with when main has moved past its commit (v1.877.0), in the build
#: container and on the VM alike.
PIN_REFUSAL = "a newer commit is on main; approve the newest waiting build instead"
#: The prod pin's second check, as the deploy script writes it (v1.883.1: a file, so `$`, not `$$`): the
#: first thing after the deploy user's lock, because a run can wait there up to 900s for another to
#: end and a commit can merge meanwhile. On a prod build $PIN is the build's commit and the check
#: asks GitHub for main's tip; on TEST $PIN is blank, `[ -n '' ]` is false, and none of it runs. Its
#: `;` and `exit 3` are one `if` that either ends the remote shell, with nothing changed, or does
#: nothing, so the tests below that look for a `;` or `||` letting a step run after a failure take
#: it out first, and test_the_vm_checks_main_again_under_the_deploy_users_lock checks it in place.
#: Since v1.880.0 the check reads GitHub with the read token the build container sends as the ssh
#: session's one line of standard input (the repository goes private): `read` takes it, git gets it
#: as an extra header through GIT_CONFIG_* environment, never as an argument, and `unset` drops it
#: before anything else runs. It runs, and the token is sent, only where the build's probe found a
#: bench-run older than version 2 or none ($VM_CHECK, which is then $PIN): bench-run 2 checks main
#: itself, later. No line, a refused token or an unreadable GitHub is one refusal, and main having
#: moved is another, each in its own words.
PIN_CHECK = (
	r"""if [ -n '$VM_CHECK' ]; then VMTIP= && """
	r"""if IFS= read -r T; then A=\$(printf 'x-access-token:%s' \"\$T\" | base64 | tr -d '\n') && """
	r"""VMTIP=\$(GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader """
	r"""GIT_CONFIG_VALUE_0=\"AUTHORIZATION: basic \$A\" git ls-remote $APP_REPO refs/heads/main | cut -c1-40); fi; """
	r"""unset T A; """
	r"""if [ -z \"\$VMTIP\" ]; then """
	r"""echo 'could not read the tip of main from GitHub on this VM with the read token this build sent (none """
	r"""arrived, GitHub refused it, or GitHub could not be reached), so it is not known whether $PIN is still """
	r"""the newest commit. Nothing was changed; run app-deploy-prod again, and if it fails the same way see """
	r"""infra/docs/private-repo.md, \"If the token path breaks\".' >&2; exit 3; fi; """
	r"""if [ \"\$VMTIP\" != '$PIN' ]; then """
	r"""echo \"main has moved past $PIN to \$VMTIP while this build waited for the deploy lock: a newer """
	r"""commit is on main; approve the newest waiting build instead (the one whose SHORT_SHA matches the """
	r"""tip of main). Nothing was changed.\" >&2; exit 3; fi; fi && """
)
#: What the VM's check says when it could not read main at all (no token, a refused one, no GitHub),
#: as against PIN_REFUSAL, when main has moved.
VM_TIP_UNREAD = "could not read the tip of main from GitHub on this VM with the read token this build sent"
#: The bench-run branch's step after ROOT_SHELL_WARNING (v1.878.0), as the deploy script writes it. On
#: a prod build whose VM has bench-run 2 or later, PINNED becomes the build's commit and goes to
#: `bench-run deploy` as its one argument, and bench-run checks the fetched main against it under the
#: bench's lock. On a VM still on version 1 PINNED stays blank, `deploy` goes alone (all its sudoers
#: allows) and the build log gets a NOTE. On TEST ($PIN blank) neither half of the `if` does anything.
#: Like PIN_CHECK, it is one `if` that either sets a variable or prints, so _remote_branch takes it out
#: before the tests that look for a `;` that could let a step run after a failure.
PIN_PICK = (
	r"""PINNED= && if [ -n '$PIN' ] && grep -Eqx 'readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)' """
	f"{BENCH_RUN}; then "
	r"""PINNED='$PIN'; elif [ -n '$PIN' ]; then echo 'NOTE: bench-run on this VM does not declare version 2 """
	r"""or later, so this deploy sends it no commit: a commit merged while it waits for the bench lock would """
	r"""still be installed, and only the check after the restart would see it (infra/docs/deploy-sudo.md)' >&2; """
	r"""fi && """
)
#: The bench-run branch's one call to bench-run, as the deploy script writes it: `deploy`, and the
#: commit as one more word when PIN_PICK set PINNED.
BENCH_RUN_DEPLOY = rf"sudo -n -u frappe {BENCH_RUN} deploy \${{PINNED:+\"\$PINNED\"}}"
#: The same two as the VM's shell receives them on a TEST build (no $PIN).
PIN_PICK_TEST = PIN_PICK.replace("'$PIN'", "''")
BENCH_RUN_DEPLOY_REMOTE = f'sudo -n -u frappe {BENCH_RUN} deploy ${{PINNED:+"$PINNED"}}'
#: The prod pin's third check, as the deploy script writes it: after the restart, the commit the bench
#: now runs (bench-run state's app_commit) must be $PIN, or the build fails with exit 4. bench-run
#: waits up to 900s for the bench's lock after the second check, so a commit merged then is installed
#: and only this sees it. On TEST $PIN is blank and none of it runs; on a VM without bench-run it
#: warns. Like PIN_CHECK it is one `if`, taken out before the `;`/`||` tests and checked in place by
#: test_the_vm_checks_the_commit_it_ended_on_after_the_restart.
POST_CHECK = (
	r"""if [ -n '$PIN' ]; then if [ -x /usr/local/lib/sapphire-deploy/bench-run ]; then """
	r"""NOW=\$(sudo -n -u frappe /usr/local/lib/sapphire-deploy/bench-run state 2>/dev/null | """
	r"""grep -Eo '\"app_commit\":\"[0-9a-f]{40}\"' | grep -Eo '[0-9a-f]{40}' | head -n 1) && """
	r"""if [ -z \"\$NOW\" ]; then echo \"COULD NOT CHECK THE DEPLOYED COMMIT: bench-run state did not say """
	r"""which commit prod now runs, so it is not known whether that is $PIN, the commit that was approved. """
	r"""Check prod against TEST now (infra/WORKFLOW.md, Approving a prod deploy).\" >&2 && exit 4; fi && """
	r"""if [ \"\$NOW\" != '$PIN' ]; then echo \"DEPLOYED THE WRONG COMMIT: prod now runs '\$NOW', not """
	r"""$PIN, the commit that was approved. A commit merged while this build waited for the bench's lock, """
	r"""or the code did not move. Check prod against TEST now """
	r"""(infra/WORKFLOW.md, Approving a prod deploy).\" >&2 && exit 4; fi && """
	r"""echo 'prod now runs $PIN, the commit that was approved' >&2; else """
	r"""echo 'WARNING: there is no bench-run on this VM, so the commit prod now runs was not checked """
	r"""against $PIN' >&2; fi; fi && """
)
#: What the third check says when prod ended up on another commit, and when it cannot tell.
WRONG_COMMIT = "DEPLOYED THE WRONG COMMIT: prod now runs"
#: The read token a prod build gets from the Cloud Build GitHub connection, the OAuth token gcloud
#: asks for it with, and the connection's repository resource, as the stand-ins below give them.
#: Neutral shapes on purpose: nothing here looks like a vendor's key.
READ_TOKEN = "tok-read-not-a-real-token-0001"
ACCESS_TOKEN = "tok-oauth-not-a-real-token-0002"
REPO_RESOURCE = "projects/example/locations/us-east1/connections/github/repositories/erpnext_enhancements"


def _basic_auth(token):
	"""The header git sends for a GitHub read token, as the deploy file builds it."""
	import base64

	return "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()


UNCHECKED_COMMIT = "COULD NOT CHECK THE DEPLOYED COMMIT"
#: A prod build's commit, another commit, and the repository the pin reads main from.
PIN_SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"
APP_REPO_URL = "https://github.com/sapphirefountains/erpnext_enhancements.git"


def _remote_command(block):
	"""The ssh --command, whitespace collapsed."""
	start = block.index('--command="') + len('--command="')
	end = block.index('"\n', start)
	return re.sub(r"\s+", " ", re.sub(r"\\\n\s*", " ", block[start:end])).strip()


def _remote_branch(block, branch):
	"""The remote command as the VM runs it when bench-run is installed (`bench_run`) or not
	(`fallback`): the `if` replaced by the branch taken. The deploy's prod pin checks (PIN_CHECK,
	POST_CHECK) are left out: they run before either branch and after the restart, on prod builds
	only. So is its choice of whether to pass the commit to bench-run (PIN_PICK), which only sets
	PINNED or prints a note."""
	command = _remote_command(block).replace(PIN_CHECK, "", 1).replace(POST_CHECK, "", 1)
	(match,) = list(_BENCH_RUN_IF.finditer(command))
	taken = match.group(branch)
	if branch == "bench_run":
		assert taken.startswith(ROOT_SHELL_WARNING), taken
		taken = taken[len(ROOT_SHELL_WARNING) :]
		taken = taken.removeprefix(PIN_PICK)
	return command[: match.start()] + taken + command[match.end() :]


def _remote_commands(block, branch="fallback"):
	"""The `&&`-joined commands of the ssh --command, in order, whitespace collapsed, for a VM
	without bench-run (the chain these tests were written for) unless `branch` says otherwise."""
	return [part.strip() for part in _remote_branch(block, branch).split("&&")]


def _remote_string(testcase, block, **env):
	"""What the VM's shell receives: the --command="..." word as the build step's `sh` expands
	it, with bash -n run over the result. `block` is the shell's own text: the deploy script, or
	_cloud_build() of a Cloud Build file's block."""
	_tool_or_skip(testcase, sys.platform != "win32" and shutil.which("sh") and shutil.which("bash"), "sh and bash")
	start = block.index('--command="') + len("--command=")
	word = block[start : block.index('"\n', start) + 1]
	result = subprocess.run(
		["sh", "-c", f"printf '%s' {word}"],
		env={"PATH": os.environ.get("PATH", ""), **env},
		capture_output=True,
		text=True,
		check=True,
	)
	remote = result.stdout
	parsed = subprocess.run(["bash", "-n", "-c", remote], capture_output=True, text=True)
	testcase.assertEqual(parsed.returncode, 0, parsed.stderr)
	return re.sub(r"\s+", " ", remote)


def _script_tag_re():
	match = re.search(r"^readonly TAG_RE='([^']+)'$", SCRIPT.read_text(encoding="utf-8"), re.M)
	return match.group(1)


def _script_lock_wait_default():
	match = re.search(r"wait_s=\$\{PRE_MIGRATE_LOCK_WAIT_S:-(\d+)\}", SCRIPT.read_text(encoding="utf-8"))
	return int(match.group(1))


def _script_keep():
	"""How many backups the script keeps."""
	return int(re.search(r"^readonly KEEP=(\d+)$", SCRIPT.read_text(encoding="utf-8"), re.M).group(1))


def _timeout_s(path):
	return int(re.search(r"^timeout: '(\d+)s'$", path.read_text(encoding="utf-8"), re.M).group(1))


class DeployYamlTests(unittest.TestCase):
	def setUp(self):
		self.block = _deploy_script()

	def test_the_step_stops_on_the_first_failure(self):
		self.assertTrue(self.block.startswith("#!/bin/sh\n"), self.block[:40])
		commands = [line for line in _code(self.block).splitlines() if line.strip()]
		self.assertEqual(commands[0], "set -e")

	def test_the_step_runs_the_deploy_script_from_its_own_checkout(self):
		"""v1.883.1: the step hands `sh` the script's path in /workspace, where Cloud Build checks out
		the build's own commit, the one it read the deploy file from. Its arguments are that path
		alone: no script is a Cloud Build argument any more, so none can reach the 10,000 limit."""
		try:
			import yaml
		except ImportError:
			yaml = None
		_tool_or_skip(self, yaml, "PyYAML")
		(step,) = yaml.safe_load(DEPLOY_YAML.read_text(encoding="utf-8"))["steps"]
		self.assertEqual(step["name"], "google/cloud-sdk:latest")
		self.assertEqual(step["entrypoint"], "sh")
		self.assertEqual(step["args"], [DEPLOY_SCRIPT_IN_BUILD])
		self.assertEqual(step["secretEnv"], ["DEPLOY_SSH_KEY"])
		self.assertNotIn("dir", step)
		self.assertEqual(DEPLOY_SCRIPT_IN_BUILD, "/workspace/" + DEPLOY_SCRIPT.relative_to(REPO_ROOT).as_posix())
		self.assertTrue(DEPLOY_SCRIPT.is_file())
		self.assertNotIn("- |", [line.strip() for line in DEPLOY_YAML.read_text(encoding="utf-8").splitlines()])

	def test_every_cloud_build_value_the_script_reads_arrives_through_env(self):
		"""Cloud Build substitutes nothing in a file, so each substitution the script reads must be
		passed in through the step's `env:`, by its own name. One left out would be blank, silently:
		a blank _TARGET deploys prod unpinned, a blank _ALLOW_SKIP aborts TEST when its VM is off.
		So `env:` is exactly the names the script reads that Cloud Build defines (a built-in or a
		`_` key), each as NAME=$NAME, and the script assigns none of them; DEPLOY_SSH_KEY comes from
		`secretEnv:`. The names read on the VM (`\\$NAME` in the remote command) are not the build's."""
		try:
			import yaml
		except ImportError:
			yaml = None
		_tool_or_skip(self, yaml, "PyYAML")
		code = _code(self.block)
		read = set(re.findall(r"(?<!\\)\$\{?#?([A-Za-z_][A-Za-z0-9_]*)", code))
		from_cloud_build = {
			name for name in read if name in CLOUD_BUILD_BUILT_INS or USER_SUBSTITUTION_RE.fullmatch(name)
		}
		self.assertEqual(
			from_cloud_build,
			{"COMMIT_SHA", "TRIGGER_NAME", "LOCATION", "_TARGET", "_VM_NAME", "_VM_ZONE", "_ALLOW_SKIP"},
		)
		(step,) = yaml.safe_load(DEPLOY_YAML.read_text(encoding="utf-8"))["steps"]
		self.assertEqual(sorted(step["env"]), sorted(f"{name}=${name}" for name in from_cloud_build))
		self.assertEqual(len(step["env"]), len(set(step["env"])))
		for name in from_cloud_build | {"DEPLOY_SSH_KEY"}:
			self.assertIsNone(re.search(rf"(^|[\s;&|]){name}=", code, re.M), name)
		self.assertIn("DEPLOY_SSH_KEY", read)
		self.assertEqual(step["secretEnv"], ["DEPLOY_SSH_KEY"])

	def test_the_script_holds_no_cloud_build_escape(self):
		"""`$$` was Cloud Build's escape for a `$` while the script was the step's argument. In a file
		Cloud Build never reads, `$$` is the shell's own process id: a leftover would be a bug."""
		self.assertNotIn("$$", self.block)

	def test_the_sections_the_tests_run_are_marked_once_each_in_order(self):
		markers = ["# prod pin: begin", "# prod pin: end", "# vm probe: begin", "# vm probe: end"]
		lines = self.block.splitlines()
		for marker in markers:
			self.assertEqual(lines.count(marker), 1, marker)
		self.assertEqual(sorted(markers, key=lines.index), markers)

	def test_the_script_parses_in_sh_and_bash(self):
		for shell in ("sh", "bash"):
			_tool_or_skip(self, sys.platform != "win32" and shutil.which(shell), shell)
			result = subprocess.run([shell, "-n", str(DEPLOY_SCRIPT)], capture_output=True, text=True)
			self.assertEqual(result.returncode, 0, shell + result.stderr)

	def test_shellcheck(self):
		"""v1.883.1: a file of its own, so shellcheck can read it (it could not read a YAML block).
		Its one directive is a deliberate `A && B || C`, which says why on the line above it."""
		_tool_or_skip(self, shutil.which("shellcheck"), "shellcheck")
		result = subprocess.run(["shellcheck", str(DEPLOY_SCRIPT)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.block.count("# shellcheck disable="), 1)

	def test_the_backup_comes_before_the_reset_and_migrate_in_one_and_chain(self):
		"""Fetch, Redis check, backup, reset: a failed check or backup leaves the app's code
		where it was. Only the script is taken from the fetched commit first, so the deploy
		that first carries it can run it."""
		self.assertEqual(
			_remote_commands(self.block),
			[
				r"exec 9>>\$HOME/.frappe-bench-deploy.lock",
				"flock --verbose -w 900 9",
				"sudo -u frappe bash -c 'cd /home/frappe/frappe-bench",
				r"export PATH=\$PATH:/home/frappe/.local/bin",
				"exec 9>>.deploy.lock",
				"flock --verbose -w 900 9",
				"git -C apps/erpnext_enhancements fetch upstream main 9>&-",
				"git -C apps/erpnext_enhancements checkout FETCH_HEAD -- infra/bench_update.sh 9>&-",
				"bash apps/erpnext_enhancements/infra/bench_update.sh redis 9>&-",
				"bash apps/erpnext_enhancements/infra/bench_update.sh backup 9>&-",
				"git -C apps/erpnext_enhancements reset --hard FETCH_HEAD 9>&-",
				"bench --site all migrate 9>&-",
				"bench build 9>&-",
				"redis-cli -p 13000 FLUSHDB 9>&-",
				"redis-cli -p 11000 FLUSHDB 9>&-'",
				"sudo systemctl restart frappe-bench",
				"exec 9>&-",
			],
		)

	def test_the_vm_receives_a_valid_command_with_the_backup_first(self):
		remote = _remote_string(self, self.block)
		self.assertIn(
			"export PATH=$PATH:/home/frappe/.local/bin && "
			"exec 9>>.deploy.lock && flock --verbose -w 900 9 && "
			"git -C apps/erpnext_enhancements fetch upstream main 9>&- && "
			"git -C apps/erpnext_enhancements checkout FETCH_HEAD -- infra/bench_update.sh 9>&- && "
			"bash apps/erpnext_enhancements/infra/bench_update.sh redis 9>&- && "
			"bash apps/erpnext_enhancements/infra/bench_update.sh backup 9>&- && "
			"git -C apps/erpnext_enhancements reset --hard FETCH_HEAD 9>&- && "
			"bench --site all migrate 9>&- && ",
			remote,
		)
		# A TEST build: $VM_CHECK is blank, so the pin check's `[ -n '' ]` is false and nothing in it runs.
		self.assertTrue(
			remote.startswith(
				"exec 9>>$HOME/.frappe-bench-deploy.lock && flock --verbose -w 900 9 && if [ -n '' ]; then "
			),
			remote,
		)
		self.assertIn(
			"exit 3; fi; fi && "
			f"if [ -x {BENCH_RUN} ]; then {ROOT_SHELL_WARNING}{PIN_PICK_TEST}{BENCH_RUN_DEPLOY_REMOTE}; else sudo -u frappe ",
			remote,
		)
		self.assertIn(
			"FLUSHDB 9>&-'; fi && sudo systemctl restart frappe-bench && if [ -n '' ]; then ", remote
		)
		self.assertTrue(remote.endswith(" >&2; fi; fi && exec 9>&-"), remote)

	def test_the_vm_checks_main_again_under_the_deploy_users_lock(self):
		"""A prod build waits for approval and may then wait up to 900s for the deploy user's lock,
		so a commit can merge after the build container's check. The remote shell asks again as soon
		as it holds that lock, before either branch, and so before anything on the VM changes."""
		command = _remote_command(self.block)
		self.assertEqual(command.count(PIN_CHECK), 1)
		self.assertIn(f"flock --verbose -w 900 9 && {PIN_CHECK}if [ -x {BENCH_RUN} ]; then ", command)
		self.assertEqual(command.count("ls-remote"), 1)
		prod = _remote_string(self, self.block, PIN=PIN_SHA, VM_CHECK=PIN_SHA, APP_REPO=APP_REPO_URL)
		self.assertIn(
			f"flock --verbose -w 900 9 && if [ -n '{PIN_SHA}' ]; then VMTIP= && if IFS= read -r T; then "
			"A=$(printf 'x-access-token:%s' \"$T\" | base64 | tr -d '\\n') && "
			"VMTIP=$(GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader "
			f'GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $A" git ls-remote {APP_REPO_URL} refs/heads/main | cut -c1-40); '
			f'fi; unset T A; if [ -z "$VMTIP" ]; then echo \'{VM_TIP_UNREAD} (none arrived',
			prod,
		)
		self.assertIn(
			f"""if [ "$VMTIP" != '{PIN_SHA}' ]; then echo "main has moved past {PIN_SHA} to $VMTIP while this """
			"build waited for the deploy lock: a newer commit is on main",
			prod,
		)
		self.assertIn(PIN_REFUSAL, prod)
		# The two refusals are told apart: a refused token never reads as main having moved.
		unread = prod[prod.index(VM_TIP_UNREAD) : prod.index("exit 3", prod.index(VM_TIP_UNREAD))]
		self.assertNotIn(PIN_REFUSAL, unread)
		self.assertNotIn("moved", unread)
		# A VM the probe found on bench-run 2: the build's $PIN, no $VM_CHECK, and so no check at all.
		pinned = _remote_string(self, self.block, PIN=PIN_SHA, APP_REPO=APP_REPO_URL)
		self.assertIn("flock --verbose -w 900 9 && if [ -n '' ]; then VMTIP= && ", pinned)

	def test_the_vm_checks_the_commit_it_ended_on_after_the_restart(self):
		"""bench-run waits up to 900s for the bench's lock after the second check and then fetches
		main, so a commit merged in that wait is installed. After the restart, and while the deploy
		user's lock is still held, a prod build reads back the commit the bench runs and fails loudly
		when it is not the one approved."""
		command = _remote_command(self.block)
		self.assertEqual(command.count(POST_CHECK), 1)
		self.assertIn(f"sudo systemctl restart frappe-bench && {POST_CHECK}exec 9>&-", command)
		self.assertTrue(command.endswith(f"{POST_CHECK}exec 9>&-"), command)
		prod = _remote_string(self, self.block, PIN=PIN_SHA, APP_REPO=APP_REPO_URL)
		self.assertIn(
			f"restart frappe-bench && if [ -n '{PIN_SHA}' ]; then if [ -x {BENCH_RUN} ]; then "
			f"NOW=$(sudo -n -u frappe {BENCH_RUN} state 2>/dev/null | ",
			prod,
		)
		self.assertIn(
			f"""if [ "$NOW" != '{PIN_SHA}' ]; then echo "{WRONG_COMMIT} '$NOW', not {PIN_SHA}""", prod
		)

	def test_a_waiting_build_does_not_expire_in_an_hour(self):
		"""Cloud Build's default queueTtl is an hour from creation, and the docs do not say whether a
		build waiting for approval is in the queue; an approval later than that would find it
		EXPIRED. The file sets 7 days."""
		text = DEPLOY_YAML.read_text(encoding="utf-8")
		(line,) = [line for line in text.splitlines() if line.startswith("queueTtl:")]
		self.assertEqual(line, "queueTtl: '604800s'")

	def test_the_read_token_reaches_the_vm_on_standard_input_alone(self):
		"""v1.880.0: the token goes as the ssh session's input, on prod builds only, and only to a VM
		whose own check needs it ($VM_CHECK, which the probe sets). It is never a word of the ssh
		command line, which the build log and the VM's process list can show."""
		self.assertIn(
			"""{ if [ -n "$VM_CHECK" ]; then printf '%s\\n' "$GH_TOKEN"; fi; } | gcloud compute ssh deploy@"$VM" \\\n""",
			self.block,
		)
		self.assertEqual(self.block.count("printf '%s\\n' \"$GH_TOKEN\""), 1)
		command = _remote_command(self.block)
		for name in ("GH_TOKEN", "GH_AUTH", "DEPLOY_SSH_KEY"):
			self.assertNotIn(name, command, name)
		self.assertEqual(command.count("read -r"), 1)
		code = _code(self.block)
		self.assertNotIn("set -x", code)
		for line in code.splitlines():
			if "GH_TOKEN" in line or "GH_AUTH" in line:
				self.assertFalse(line.lstrip().startswith("echo"), line)

	def test_bench_run_is_tried_first_and_the_old_chain_otherwise(self):
		"""Where bench-run is installed, the deploy user's sudo reaches frappe only through it,
		so the chain's `bash -c` would be refused; elsewhere bench-run is missing and the chain
		runs as before. Either way the locks around it and the restart after it are the same."""
		self.assertEqual(
			_remote_commands(self.block, "bench_run"),
			[
				r"exec 9>>\$HOME/.frappe-bench-deploy.lock",
				"flock --verbose -w 900 9",
				BENCH_RUN_DEPLOY,
				"sudo systemctl restart frappe-bench",
				"exec 9>&-",
			],
		)
		# One choice of branch; the other `if [ -x` is the post-restart check's own (POST_CHECK).
		command = _remote_command(self.block)
		self.assertEqual(command.count(" if [ -x "), 2)
		self.assertEqual(command.replace(POST_CHECK, "", 1).count(" if [ -x "), 1)
		self.assertIn(
			f"if [ -x {BENCH_RUN} ]; then {ROOT_SHELL_WARNING}{PIN_PICK}{BENCH_RUN_DEPLOY}; else ",
			_remote_command(self.block),
		)

	def test_the_commit_goes_to_bench_run_2_or_later_only(self):
		"""bench-run 1 takes no commit and its sudoers allows `deploy` alone, so a commit sent to it
		would be refused and the deploy would fail. The remote command reads the installed bench-run's
		own BENCH_RUN_VERSION line (the file is root's and world-readable) and passes $PIN only when
		that is 2 or more; the run tests below take both paths for real."""
		pattern = re.search(r"grep -Eqx '([^']+)' ", PIN_PICK).group(1)
		self.assertIn(f"grep -Eqx '{pattern}' {BENCH_RUN}; then", _remote_command(self.block))
		for version, pins in (
			("1", False),
			("0", False),
			("2", True),
			("9", True),
			("10", True),
			("21", True),
		):
			self.assertEqual(
				bool(re.fullmatch(pattern, f"readonly BENCH_RUN_VERSION={version}")), pins, version
			)
		for line in (
			"readonly BENCH_RUN_VERSION=2 ",
			"# readonly BENCH_RUN_VERSION=2",
			"readonly BENCH_RUN_VERSION=02",
		):
			self.assertIsNone(re.fullmatch(pattern, line), line)
		installed = re.search(
			r"^readonly BENCH_RUN_VERSION=.*$", BENCH_RUN_SRC.read_text(encoding="utf-8"), re.M
		)
		self.assertTrue(re.fullmatch(pattern, installed.group(0)), installed.group(0))

	def test_redis_is_asked_before_the_backup_the_reset_and_the_migrate(self):
		"""A migrate started while Redis is down stops partway, so the deploy asks first, with
		the script it has just fetched, and a failure there leaves everything as it was."""
		commands = _remote_commands(self.block)
		check = commands.index("bash apps/erpnext_enhancements/infra/bench_update.sh redis 9>&-")
		fetched = "git -C apps/erpnext_enhancements checkout FETCH_HEAD -- infra/bench_update.sh 9>&-"
		self.assertEqual(commands[check - 1], fetched)
		for later in (
			"bash apps/erpnext_enhancements/infra/bench_update.sh backup 9>&-",
			"git -C apps/erpnext_enhancements reset --hard FETCH_HEAD 9>&-",
			"bench --site all migrate 9>&-",
		):
			self.assertLess(check, commands.index(later), later)

	def test_one_run_at_a_time_two_locks_in_the_one_chain(self):
		"""The deploy user's lock is taken first and held through the restart: the restart is
		not the remote shell's last command, because a shell runs its last command in its
		own place and the lock would go with it. The bench's lock is taken before the fetch,
		which replaces the script a run in progress is reading, and is held by the frappe
		user's shell alone: every command after it ends with `9>&-`, so nothing a command
		leaves running can keep the lock. Both waits are the script's."""
		commands = _remote_commands(self.block)
		wait = f"flock --verbose -w {_script_lock_wait_default()} 9"
		self.assertEqual(commands[:2], [r"exec 9>>\$HOME/.frappe-bench-deploy.lock", wait])
		self.assertEqual(commands[-2:], ["sudo systemctl restart frappe-bench", "exec 9>&-"])
		opened = commands.index(f"exec 9>>{RUN_LOCK_NAME}")
		self.assertEqual(commands[opened + 1], wait)
		self.assertLess(opened, commands.index("git -C apps/erpnext_enhancements fetch upstream main 9>&-"))
		under_the_lock = commands[opened + 2 : -2]
		self.assertEqual(len(under_the_lock), 9)
		self.assertTrue(under_the_lock[-1].endswith(" 9>&-'"), under_the_lock[-1])
		for command in under_the_lock:
			self.assertTrue(command.rstrip("'").endswith(" 9>&-"), command)

	def test_nothing_after_the_backup_can_run_when_it_fails(self):
		# One `&&` chain on either branch: no `;` or `||` anywhere in the remote command could
		# let migrate, the redis flush or the restart run after a failed backup. The one `if`
		# that picks the branch fails as a whole when its branch fails, and `&&` follows it.
		for branch in ("fallback", "bench_run"):
			command = _remote_branch(self.block, branch)
			self.assertNotIn(";", command, branch)
			self.assertNotIn("||", command, branch)
		self.assertNotIn("||", _remote_command(self.block))

	def test_one_new_substitution_and_more_time(self):
		"""1200s for the deploy and its backup, plus the longest the backup may wait for
		another run's backup: a timeout ends the SSH session mid-migrate. The one substitution
		added since, _TARGET (v1.877.0), is declared blank so that app-deploy-test, which does not
		set it, still matches the file."""
		self.assertEqual(
			_top_level_block(DEPLOY_YAML, "substitutions"), {"_ALLOW_SKIP": "'false'", "_TARGET": "''"}
		)
		self.assertEqual(_script_lock_wait_default(), 900)
		self.assertGreaterEqual(_timeout_s(DEPLOY_YAML), 1200 + _script_lock_wait_default())


#: A stand-in for git, in the build container and on the VM alike: `ls-remote` prints STUB_TIP as
#: main's tip, or nothing (as when GitHub cannot be read) when it is blank. Since v1.880.0 it is also
#: GitHub refusing a private repository: it answers only when the read token arrives as the extra
#: header the deploy file builds, through GIT_CONFIG_* environment. Every call's arguments are logged.
STUB_CONTAINER_GIT = r"""#!/bin/sh
printf '%s\n' "$*" >> "$STUB_CALLS"
[ "$1" = ls-remote ] || exit 1
if [ "${GIT_CONFIG_COUNT:-}" != 1 ] || [ "${GIT_CONFIG_KEY_0:-}" != http.https://github.com/.extraheader ] ||
	[ "${GIT_CONFIG_VALUE_0:-}" != "$STUB_AUTH" ]; then
	echo "remote: Repository not found." >&2
	exit 128
fi
[ -n "$STUB_TIP" ] || { echo "fatal: unable to access the repository" >&2; exit 128; }
printf '%s\trefs/heads/main\n' "$STUB_TIP"
"""

#: A stand-in for gcloud in the build container: the trigger's repository resource (blank: the
#: trigger cannot be read) and an OAuth access token. Every call's arguments are logged.
STUB_GCLOUD = r"""#!/bin/sh
printf 'gcloud %s\n' "$*" >> "$STUB_ARGV"
case "$1 $2 $3" in
"builds triggers describe")
	[ "$4" = "$STUB_TRIGGER" ] && [ "$5" = "--region=$STUB_LOCATION" ] &&
		[ "$6" = "--format=value(repositoryEventConfig.repository)" ] || { echo "ERROR: bad call" >&2; exit 1; }
	[ -z "${STUB_NO_REPOSITORY:-}" ] || { echo; exit 0; }
	[ -n "$STUB_REPO_RES" ] || { echo "ERROR: (gcloud.builds.triggers.describe) NOT_FOUND" >&2; exit 1; }
	printf '%s\n' "$STUB_REPO_RES" ;;
"auth print-access-token ")
	[ -n "$STUB_ACCESS" ] || { echo "ERROR: (gcloud.auth.print-access-token) no credentials" >&2; exit 1; }
	printf '%s\n' "$STUB_ACCESS" ;;
*)
	exit 1 ;;
esac
"""

#: A stand-in for curl: the Cloud Build API's accessReadToken answer, given the access token in a
#: header read from standard input (`--config -`), a POST and the trigger's repository; a 403
#: when STUB_READ_TOKEN is blank. Every call's arguments are logged.
STUB_CURL = r"""#!/bin/sh
printf 'curl %s\n' "$*" >> "$STUB_ARGV"
config=$(cat)
[ -n "$STUB_ACCESS" ] && [ "$config" = "header = \"Authorization: Bearer $STUB_ACCESS\"" ] ||
	{ echo "curl: (22) The requested URL returned error: 401" >&2; exit 22; }
case " $* " in *" -X POST "*) ;; *) echo "curl: not a POST" >&2; exit 22 ;; esac
case " $* " in *" --config - "*) ;; *) echo "curl: no config" >&2; exit 22 ;; esac
last=""
for arg in "$@"; do last=$arg; done
[ "$last" = "https://cloudbuild.googleapis.com/v2/$STUB_REPO_RES:accessReadToken" ] || { echo "curl: (22) 404" >&2; exit 22; }
[ -n "$STUB_READ_TOKEN" ] || { echo "curl: (22) The requested URL returned error: 403" >&2; exit 22; }
# STUB_ANSWER, when set, is the whole answer instead: a garbled or unexpected one.
if [ -n "${STUB_ANSWER:-}" ]; then printf '%s\n' "$STUB_ANSWER"; exit 0; fi
printf '{"token": "%s", "expirationTime": "2026-12-10T00:00:00Z"}\n' "$STUB_READ_TOKEN"
"""

#: Programs either half of the pin may run, wrapped so each call's arguments are logged before the
#: real one runs. `printf` is among them: the shell's own printf never looks on PATH, so a logged
#: printf call would mean a token passed as an argument of a program.
LOGGED_TOOLS = ("base64", "tr", "cut", "grep", "python3", "printf", "sed")


def _stub_bin(testcase, tmp, stubs):
	"""A PATH directory in `tmp` holding `stubs` ({name: script}) and the LOGGED_TOOLS wrappers."""
	bin_dir = Path(tmp) / "bin"
	bin_dir.mkdir()
	for name in LOGGED_TOOLS:
		real = shutil.which(name)
		_tool_or_skip(testcase, real, name)
		stubs.setdefault(
			name, f'#!/bin/sh\nprintf \'%s %s\\n\' {name} "$*" >> "$STUB_ARGV"\nexec {real} "$@"\n'
		)
	for name, script in stubs.items():
		path = bin_dir / name
		path.write_text(script)
		path.chmod(0o755)
	return bin_dir


def _read_log(path):
	return path.read_text().splitlines() if path.exists() else []


class ProdPinTests(unittest.TestCase):
	"""The build container's half of the prod pin (v1.877.0). app-deploy-prod waits for approval
	and sets _TARGET=prod; the VM fetches main, not a commit, so a prod build goes on only while its
	own commit is the tip of main, and refuses before anything touches the VM otherwise. The check
	runs here with `sh`, Cloud Build's substitutions given as variables and stand-ins for git, gcloud
	and curl on PATH. Since v1.880.0 it reads main with a read token from the Cloud Build GitHub
	connection, so it works once the repository is private. Since v1.883.1 the build passes those
	substitutions to the script as variables too (its `env:`), so this runs it as the build does."""

	def setUp(self):
		self.block = _deploy_script()

	def test_the_pin_comes_before_anything_else(self):
		end = self.block.index("# prod pin: end")
		lines = self.block.splitlines()
		start = lines.index("set -e")
		self.assertEqual(lines[start + 1], "# prod pin: begin")
		self.assertEqual([line for line in lines[:start] if line.strip() and not line.startswith("#")], [])
		self.assertLess(end, self.block.index('"$DEPLOY_SSH_KEY"'))
		self.assertLess(end, self.block.index("gcloud compute"))

	def test_it_reads_main_from_the_apps_own_repository(self):
		self.assertIn(f"APP_REPO={APP_REPO_URL}\n", self.block)
		self.assertIn('PIN="$COMMIT_SHA"', self.block)
		self.assertIn('if [ "$_TARGET" = "prod" ]; then', self.block)

	def run_pin(self, target, commit, tip, *, stubs=None, **stub_env):
		"""(result, git's calls, every other program's calls) for one run of the pin. `stubs`
		({name: script}) replaces or adds programs on PATH."""
		_tool_or_skip(self, sys.platform != "win32" and shutil.which("sh"), "a POSIX sh")
		block = self.block
		check = block[block.index("# prod pin: begin") : block.index("# prod pin: end")]
		with tempfile.TemporaryDirectory() as tmp:
			bin_dir = _stub_bin(
				self,
				tmp,
				{"git": STUB_CONTAINER_GIT, "gcloud": STUB_GCLOUD, "curl": STUB_CURL, **(stubs or {})},
			)
			calls, argv = Path(tmp) / "calls", Path(tmp) / "argv"
			env = {
				"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
				"_TARGET": target,
				"COMMIT_SHA": commit,
				"TRIGGER_NAME": "app-deploy-prod",
				"LOCATION": "us-east1",
				"STUB_TRIGGER": "app-deploy-prod",
				"STUB_LOCATION": "us-east1",
				"STUB_REPO_RES": REPO_RESOURCE,
				"STUB_ACCESS": ACCESS_TOKEN,
				"STUB_READ_TOKEN": READ_TOKEN,
				"STUB_AUTH": _basic_auth(READ_TOKEN),
				"STUB_TIP": tip,
				"STUB_CALLS": str(calls),
				"STUB_ARGV": str(argv),
				**stub_env,
			}
			result = subprocess.run(
				["sh", "-c", "set -e\n" + check + 'echo "PIN=[$PIN] TOKEN=[${GH_TOKEN:+held}]"\n'],
				env=env,
				capture_output=True,
				text=True,
			)
			return result, _read_log(calls), _read_log(argv)

	def assert_github_never_asked(self, called, argv, why):
		self.assertEqual(called, [], why)
		self.assertEqual([line for line in argv if line.startswith(("gcloud ", "curl "))], [], why)

	def test_a_test_build_skips_it(self):
		result, called, argv = self.run_pin("", PIN_SHA, OTHER_SHA)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assert_github_never_asked(called, argv, "TEST")
		self.assertIn("PIN=[] TOKEN=[]", result.stdout)

	def test_a_prod_build_for_the_tip_of_main_goes_on_pinned_to_it(self):
		result, called, argv = self.run_pin("prod", PIN_SHA, PIN_SHA)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(called, [f"ls-remote {APP_REPO_URL} refs/heads/main"])
		self.assertIn(f"PIN=[{PIN_SHA}] TOKEN=[held]", result.stdout)
		self.assertIn(
			"gcloud builds triggers describe app-deploy-prod --region=us-east1 "
			"--format=value(repositoryEventConfig.repository)",
			argv,
		)
		self.assertIn("gcloud auth print-access-token", argv)
		(curl,) = [line for line in argv if line.startswith("curl ")]
		self.assertTrue(curl.endswith(f"/v2/{REPO_RESOURCE}:accessReadToken"), curl)

	def test_a_build_image_with_no_python3_still_reads_the_token(self):
		"""google/cloud-sdk:latest has no python3 on PATH: gcloud runs on a Python of its own. The
		first approved prod build (46fca47, v1.927.0) stopped on "python3: not found" reading the
		token. Here python3 and python fail the way they do there, and the pin goes on (v1.927.2)."""
		missing = '#!/bin/sh\necho "sh: 1: python3: not found" >&2\nexit 127\n'
		result, called, _ = self.run_pin(
			"prod", PIN_SHA, PIN_SHA, stubs={"python3": missing, "python": missing}
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn(f"PIN=[{PIN_SHA}] TOKEN=[held]", result.stdout)
		self.assertEqual(called, [f"ls-remote {APP_REPO_URL} refs/heads/main"])

	def test_the_token_is_read_from_an_answer_over_several_lines(self):
		"""Google's APIs print their JSON over several lines; the token is read from either shape. The
		value sits on the line after its key, with CRLF line ends, so this fails if the line ends are not
		taken out first."""
		answer = '{\r\n  "token":\r\n    "%s",\r\n  "expirationTime": "2026-12-16T00:00:00Z"\r\n}' % (
			READ_TOKEN
		)
		result, called, _ = self.run_pin("prod", PIN_SHA, PIN_SHA, STUB_ANSWER=answer)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn(f"PIN=[{PIN_SHA}] TOKEN=[held]", result.stdout)
		self.assertEqual(called, [f"ls-remote {APP_REPO_URL} refs/heads/main"])

	def test_the_build_container_runs_no_python(self):
		"""The deploy script runs in google/cloud-sdk:latest, which has no python3 on PATH (v1.927.2).
		A Python step on the VM belongs inside the remote command, which this test would also catch:
		say so here if one is ever needed."""
		code = "\n".join(line for line in self.block.splitlines() if not line.lstrip().startswith("#"))
		self.assertNotRegex(code, r"\bpython")

	def test_no_token_is_ever_an_argument_or_printed(self):
		"""The two tokens and the header built from the read token reach git, curl and the VM
		through environment and standard input only: an argument can show in the build log, in
		`ps` on the build host and in an error message."""
		result, called, argv = self.run_pin("prod", PIN_SHA, PIN_SHA)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		logged = "\n".join(called + argv)
		for secret in (READ_TOKEN, ACCESS_TOKEN, _basic_auth(READ_TOKEN).split()[-1]):
			self.assertNotIn(secret, logged)
			self.assertNotIn(secret, result.stdout + result.stderr)
		self.assertEqual([line for line in argv if line.startswith("printf ")], [])
		self.assertTrue([line for line in argv if line.startswith("base64")], argv)

	def test_a_prod_build_that_main_has_moved_past_refuses(self):
		result, _, _ = self.run_pin("prod", PIN_SHA, OTHER_SHA)
		self.assertEqual(result.returncode, 1)
		self.assertIn(PIN_REFUSAL, result.stdout)
		self.assertIn(f"this build is for {PIN_SHA}, but main is now at {OTHER_SHA}", result.stdout)
		self.assertIn(f"(the one whose SHORT_SHA is {OTHER_SHA[:7]})", result.stdout)
		self.assertIn("Nothing was changed", result.stdout)
		self.assertNotIn("PIN=[", result.stdout)

	def test_a_prod_build_refuses_when_main_cannot_be_read(self):
		result, _, _ = self.run_pin("prod", PIN_SHA, "")
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not read the tip of main", result.stdout)
		self.assertIn("Nothing was changed", result.stdout)

	def test_a_prod_build_refuses_when_github_turns_the_token_away(self):
		"""What a private repository answers to a missing or wrong credential. No anonymous read
		is tried after it, so a pin that passes while the repository is still public has proved
		the token path."""
		result, called, _ = self.run_pin("prod", PIN_SHA, PIN_SHA, STUB_AUTH=_basic_auth("another-token"))
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not read the tip of main", result.stdout)
		self.assertIn("Nothing was changed", result.stdout)
		self.assertEqual(called, [f"ls-remote {APP_REPO_URL} refs/heads/main"])

	def test_a_prod_build_refuses_when_no_read_token_can_be_had(self):
		"""Each step names itself when it fails, and its tool's own error stays in the log (v1.880.0):
		a token path that broke after the flip is then found from the build log, not guessed at. None
		of it prints a token, the access token included, nor the connection's answer."""
		for why, env, step in (
			(
				"the trigger cannot be read",
				{"STUB_REPO_RES": ""},
				"reading the trigger's repository (gcloud builds triggers describe app-deploy-prod) failed",
			),
			(
				"the trigger names no repository",
				{"STUB_NO_REPOSITORY": "1"},
				"the trigger app-deploy-prod names no repository of the Cloud Build GitHub connection",
			),
			(
				"gcloud has no access token",
				{"STUB_ACCESS": ""},
				"asking gcloud for this build's access token (gcloud auth print-access-token) failed",
			),
			(
				"the connection refuses a token",
				{"STUB_READ_TOKEN": ""},
				"asking the Cloud Build GitHub connection for a read token "
				f"(accessReadToken for {REPO_RESOURCE}) failed",
			),
			(
				# sed finds no "token" string in it (v1.927.2: read with sed, not python3).
				"the answer is not JSON",
				{"STUB_ANSWER": "<html>" + READ_TOKEN},
				"the connection's answer held no token of the expected shape",
			),
			(
				"the answer only mentions a token",
				{"STUB_ANSWER": '{"error": {"message": "token expired"}}'},
				"the connection's answer held no token of the expected shape",
			),
			(
				"the answer holds no token",
				{"STUB_ANSWER": '{"error": {"code": 403}}'},
				"the connection's answer held no token of the expected shape",
			),
			(
				"the token has a space in it",
				{"STUB_ANSWER": '{"token": "two words"}'},
				"the connection's answer held no token of the expected shape",
			),
		):
			result, called, _ = self.run_pin("prod", PIN_SHA, PIN_SHA, **env)
			self.assertEqual(result.returncode, 1, why)
			self.assertIn(
				"could not get a read token for this trigger's repository, so the tip of main cannot be "
				f"read: {step}. Nothing was changed",
				result.stdout,
				why,
			)
			self.assertIn("If the token path breaks", result.stdout, why)
			self.assertEqual(called, [], why)
			for secret in (READ_TOKEN, ACCESS_TOKEN, "two words"):
				self.assertNotIn(secret, result.stdout + result.stderr, why)
		# The tool's own words stay in the log beside the named step.
		result, _, _ = self.run_pin("prod", PIN_SHA, PIN_SHA, STUB_READ_TOKEN="")
		self.assertIn("curl: (22) The requested URL returned error: 403", result.stderr)

	def test_a_prod_build_without_a_full_commit_refuses(self):
		for commit in ("", PIN_SHA[:7], PIN_SHA.upper(), PIN_SHA + "0", f"{PIN_SHA}\n{PIN_SHA}", "$(true)"):
			result, called, argv = self.run_pin("prod", commit, commit)
			self.assertEqual(result.returncode, 1, repr(commit))
			self.assertIn("names no full commit", result.stdout, repr(commit))
			self.assert_github_never_asked(called, argv, repr(commit))

	def test_any_other_target_refuses(self):
		result, called, argv = self.run_pin("staging", PIN_SHA, PIN_SHA)
		self.assertEqual(result.returncode, 1)
		self.assertIn("_TARGET must be prod or blank", result.stdout)
		self.assert_github_never_asked(called, argv, "staging")


class VmPinTests(unittest.TestCase):
	"""The VM's half of the prod pin, run for real (v1.880.0): the remote command's check exactly
	as the deploy user's shell receives it, under `sh` and `bash`, fed the read token on standard
	input the way the build pipes it into `gcloud compute ssh`, with the stand-in git and the
	argument-logging wrappers on PATH."""

	def setUp(self):
		self.block = _deploy_script()

	def run_check(self, shell, pin, stdin, tip, auth=None, vm_check=None):
		"""`vm_check` is what the build's probe set: the pin (a VM on bench-run 1 or none, the default)
		or blank (a VM on bench-run 2)."""
		_tool_or_skip(self, sys.platform != "win32" and shutil.which(shell), shell)
		vm_check = pin if vm_check is None else vm_check
		remote = _remote_string(self, self.block, PIN=pin, VM_CHECK=vm_check, APP_REPO=APP_REPO_URL)
		start = remote.index("if [ -n '")
		end = remote.index("exit 3; fi; fi && ") + len("exit 3; fi; fi && ")
		check = remote[start:end] + 'echo "PASSED T=[${T-unset}] A=[${A-unset}]"'
		with tempfile.TemporaryDirectory() as tmp:
			bin_dir = _stub_bin(self, tmp, {"git": STUB_CONTAINER_GIT})
			calls, argv = Path(tmp) / "calls", Path(tmp) / "argv"
			result = subprocess.run(
				[shell, "-c", check],
				input=stdin,
				env={
					"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
					"STUB_AUTH": auth or _basic_auth(READ_TOKEN),
					"STUB_TIP": tip,
					"STUB_CALLS": str(calls),
					"STUB_ARGV": str(argv),
				},
				capture_output=True,
				text=True,
			)
			return result, _read_log(calls), _read_log(argv)

	def test_the_tip_of_main_goes_on_and_the_token_is_dropped(self):
		for shell in ("sh", "bash"):
			result, called, argv = self.run_check(shell, PIN_SHA, READ_TOKEN + "\n", PIN_SHA)
			self.assertEqual(result.returncode, 0, shell + result.stderr)
			self.assertEqual(result.stdout.strip(), "PASSED T=[unset] A=[unset]", shell)
			self.assertEqual(called, [f"ls-remote {APP_REPO_URL} refs/heads/main"], shell)
			logged = "\n".join(called + argv) + result.stdout + result.stderr
			for secret in (READ_TOKEN, _basic_auth(READ_TOKEN).split()[-1]):
				self.assertNotIn(secret, logged, shell)
			self.assertEqual([line for line in argv if line.startswith("printf ")], [], shell)

	def test_main_having_moved_ends_the_session_with_nothing_changed(self):
		for shell in ("sh", "bash"):
			result, _, _ = self.run_check(shell, PIN_SHA, READ_TOKEN + "\n", OTHER_SHA)
			self.assertEqual(result.returncode, 3, shell)
			self.assertIn(PIN_REFUSAL, result.stderr, shell)
			self.assertIn(f"main has moved past {PIN_SHA} to {OTHER_SHA} while", result.stderr, shell)
			self.assertNotIn(VM_TIP_UNREAD, result.stderr, shell)
			self.assertNotIn("PASSED", result.stdout, shell)

	def test_no_token_or_a_refused_one_ends_it_too_in_words_of_its_own(self):
		"""Not "main has moved": a person reading that would approve another build, which would be
		refused the same way. These say the token or GitHub is the trouble."""
		for shell in ("sh", "bash"):
			for stdin, tip, auth, called_once in (
				("", PIN_SHA, None, False),
				(READ_TOKEN + "\n", PIN_SHA, _basic_auth("another"), True),
				(READ_TOKEN + "\n", "", None, True),
			):
				why = (shell, stdin, tip, auth)
				result, called, _ = self.run_check(shell, PIN_SHA, stdin, tip, auth)
				self.assertEqual(result.returncode, 3, why)
				self.assertEqual(
					called, [f"ls-remote {APP_REPO_URL} refs/heads/main"] if called_once else [], why
				)
				self.assertIn(VM_TIP_UNREAD, result.stderr, why)
				self.assertIn("If the token path breaks", result.stderr, why)
				self.assertNotIn(PIN_REFUSAL, result.stderr, why)
				self.assertNotIn("moved", result.stderr, why)
				self.assertNotIn("PASSED", result.stdout, why)
				self.assertNotIn(READ_TOKEN, result.stdout + result.stderr, why)

	def test_a_vm_on_bench_run_2_is_sent_nothing_and_asks_nobody(self):
		"""The build's probe found bench-run 2, which checks main itself after its fetch: the VM's own
		check does not run, so it reads no token and asks GitHub nothing."""
		for shell in ("sh", "bash"):
			result, called, _ = self.run_check(shell, PIN_SHA, "", OTHER_SHA, vm_check="")
			self.assertEqual(result.returncode, 0, shell + result.stderr)
			self.assertEqual(result.stdout.strip(), "PASSED T=[unset] A=[unset]", shell)
			self.assertEqual(called, [], shell)

	def test_a_test_build_reads_nothing_and_asks_nobody(self):
		for shell in ("sh", "bash"):
			result, called, _ = self.run_check(shell, "", "", OTHER_SHA)
			self.assertEqual(result.returncode, 0, shell + result.stderr)
			self.assertEqual(result.stdout.strip(), "PASSED T=[unset] A=[unset]", shell)
			self.assertEqual(called, [], shell)


#: The probe's question to the VM, as the deploy script writes it: which bench-run it has, in words
#: the build reads back. Nothing in it is the build's, so it is single-quoted and sends nothing.
PROBE_COMMAND = (
	f"if [ ! -x {BENCH_RUN} ]; then echo bench-run=none; elif grep -Eqx "
	f'"readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)" {BENCH_RUN}; then echo bench-run=2+; '
	"else echo bench-run=1; fi"
)

#: A stand-in for gcloud's `compute ssh` in the build container: the probe's answer (STUB_PROBE), or
#: an ssh failure when STUB_PROBE_FAILS is set. Its arguments are logged, and what it was sent on
#: standard input is kept in STUB_STDIN.
STUB_PROBE_GCLOUD = r"""#!/bin/sh
printf 'gcloud %s\n' "$*" >> "$STUB_ARGV"
cat >> "$STUB_STDIN"
[ "$1 $2" = "compute ssh" ] || exit 1
if [ -n "${STUB_PROBE_FAILS:-}" ]; then
	echo "ERROR: (gcloud.compute.ssh) [/usr/bin/ssh] exited with return code [255]." >&2
	exit 255
fi
printf '%s' "$STUB_PROBE"
"""


class VmProbeTests(unittest.TestCase):
	"""The build container asks a prod build's VM which bench-run it has before the deploy (v1.880.0),
	so that the read token goes only to a VM whose own check of main needs it: bench-run 2 checks main
	itself, after its fetch, and gets none. Run here with `sh`, a stand-in gcloud on PATH."""

	def setUp(self):
		self.block = _deploy_script()

	def probe_block(self):
		block = self.block
		return block[block.index("# vm probe: begin") : block.index("# vm probe: end")]

	def test_it_runs_after_the_vm_is_found_running_and_before_the_deploy(self):
		self.assertLess(
			self.block.index('if [ "$STATUS" != "RUNNING" ]'), self.block.index("# vm probe: begin")
		)
		self.assertLess(self.block.index("# vm probe: end"), self.block.index('echo "🚀 Deploying to $VM"'))
		probe = self.probe_block()
		self.assertIn(f"--command='{PROBE_COMMAND}' \\\n", probe)
		self.assertIn('< /dev/null) || BENCH_RUN_AT=""', probe)
		self.assertNotIn('GH_TOKEN"', probe.replace('GH_TOKEN=""', ""))
		self.assertEqual(probe.count("gcloud compute ssh"), 1)

	def run_probe(self, pin, **env):
		"""(result, gcloud's calls, what gcloud was sent on standard input)."""
		_tool_or_skip(self, sys.platform != "win32" and shutil.which("sh"), "a POSIX sh")
		with tempfile.TemporaryDirectory() as tmp:
			bin_dir = _stub_bin(self, tmp, {"gcloud": STUB_PROBE_GCLOUD})
			argv, sent = Path(tmp) / "argv", Path(tmp) / "stdin"
			result = subprocess.run(
				[
					"sh",
					"-c",
					"set -e\n"
					+ self.probe_block()
					+ 'echo "VM_CHECK=[$VM_CHECK] TOKEN=[${GH_TOKEN:+held}]"\n',
				],
				env={
					"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
					"PIN": pin,
					"GH_TOKEN": READ_TOKEN if pin else "",
					"VM": "prod-vm",
					"ZONE": "us-east1-b",
					"STUB_ARGV": str(argv),
					"STUB_STDIN": str(sent),
					**env,
				},
				input="nothing the build would send\n",
				capture_output=True,
				text=True,
			)
			gcloud = [line for line in _read_log(argv) if line.startswith("gcloud ")]
			return result, gcloud, sent.read_text() if sent.exists() else ""

	def test_a_test_build_asks_the_vm_nothing(self):
		result, gcloud, _ = self.run_probe("")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(gcloud, [])
		self.assertIn("VM_CHECK=[] TOKEN=[]", result.stdout)

	def test_a_vm_on_bench_run_2_gets_no_token_and_no_check(self):
		result, gcloud, sent = self.run_probe(PIN_SHA, STUB_PROBE="bench-run=2+\n")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("VM_CHECK=[] TOKEN=[]", result.stdout)
		self.assertIn("prod-vm has bench-run 2 or later", result.stdout)
		self.assertIn("this build sends the VM no token", result.stdout)
		(call,) = gcloud
		self.assertTrue(
			call.startswith(
				"gcloud compute ssh deploy@prod-vm --zone=us-east1-b --ssh-key-file=/root/.ssh/id_rsa "
				"--tunnel-through-iap --command="
			),
			call,
		)
		self.assertEqual(sent, "")  # the probe's session is sent nothing, not even the build's input
		self.assertNotIn(READ_TOKEN, call + result.stdout + result.stderr)

	def test_a_vm_on_bench_run_1_or_none_gets_the_check_and_the_token(self):
		for answer in ("bench-run=1\n", "bench-run=none\n", "Warning: a notice\nbench-run=1\n"):
			result, _, sent = self.run_probe(PIN_SHA, STUB_PROBE=answer)
			self.assertEqual(result.returncode, 0, answer + result.stderr)
			self.assertIn(f"VM_CHECK=[{PIN_SHA}] TOKEN=[held]", result.stdout, answer)
			self.assertIn("with the read token this build sends it", result.stdout, answer)
			self.assertEqual(sent, "", answer)

	def test_an_answer_it_cannot_read_is_a_refusal_with_nothing_changed(self):
		for env in ({"STUB_PROBE": ""}, {"STUB_PROBE": "bench-run=3\n"}, {"STUB_PROBE_FAILS": "1"}):
			result, _, _ = self.run_probe(PIN_SHA, **env)
			self.assertEqual(result.returncode, 1, env)
			self.assertIn("could not ask prod-vm which bench-run it has", result.stdout, env)
			self.assertIn("Nothing was changed", result.stdout, env)
			self.assertNotIn("VM_CHECK=[", result.stdout, env)

	def test_the_question_is_answered_right_on_a_vm(self):
		"""The probe's own command, run against a scratch bench-run: version 2 and later, version 1 and
		earlier, and none at all."""
		_tool_or_skip(self, sys.platform != "win32" and shutil.which("bash"), "bash")
		with tempfile.TemporaryDirectory() as tmp:
			path = Path(tmp) / "bench-run"
			command = PROBE_COMMAND.replace(BENCH_RUN, str(path))
			for version, answer in (("2", "2+"), ("10", "2+"), ("1", "1"), ("0", "1"), (None, "none")):
				if version is None:
					path.unlink()
				else:
					path.write_text(f"#!/usr/bin/env bash\nreadonly BENCH_RUN_VERSION={version}\n")
					path.chmod(0o755)
				result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
				self.assertEqual(result.stdout, f"bench-run={answer}\n", version)
		self.assertIn(
			"readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)", PROBE_COMMAND
		)  # the same test PIN_PICK makes on the VM
		self.assertIn("'readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)'", PIN_PICK)


#: A stand-in for every gcloud call the deploy script makes, for running the script whole: the
#: trigger's repository and the access token as STUB_GCLOUD answers them, plus the VM's status
#: (STUB_STATUS; blank: no such VM) and its ssh sessions. The probe's session answers STUB_PROBE, or
#: fails like ssh when STUB_PROBE_FAILS is set. The deploy's session exits STUB_REMOTE_EXIT, saying
#: STUB_REMOTE_STDERR first. Each session's standard input is kept, numbered, in STUB_SESSIONS.N.
STUB_DEPLOY_GCLOUD = STUB_GCLOUD.replace(
	"*)\n\texit 1 ;;\nesac\n",
	r"""
"compute instances describe")
	[ "$4" = "$STUB_VM" ] && [ "$5" = "--zone=$STUB_ZONE" ] && [ "$6" = "--format=value(status)" ] ||
		{ echo "ERROR: bad call" >&2; exit 1; }
	[ -n "$STUB_STATUS" ] || { echo "ERROR: (gcloud.compute.instances.describe) NOT_FOUND" >&2; exit 1; }
	printf '%s\n' "$STUB_STATUS" ;;
"compute ssh deploy@$STUB_VM")
	n=$(($(cat "$STUB_SESSIONS" 2>/dev/null || echo 0) + 1))
	echo "$n" > "$STUB_SESSIONS"
	cat > "$STUB_SESSIONS.$n"
	case "$*" in
	*"echo bench-run=none"*)
		if [ -n "${STUB_PROBE_FAILS:-}" ]; then
			echo "ERROR: (gcloud.compute.ssh) [/usr/bin/ssh] exited with return code [255]." >&2
			exit 255
		fi
		printf '%s' "$STUB_PROBE" ;;
	*)
		[ -z "${STUB_REMOTE_STDERR:-}" ] || printf '%s\n' "$STUB_REMOTE_STDERR" >&2
		exit "${STUB_REMOTE_EXIT:-0}" ;;
	esac ;;
*)
	exit 1 ;;
esac
""",
)

#: A stand-in for ssh-keygen: the public half of whatever key it is given.
STUB_SSH_KEYGEN = """#!/bin/sh
printf 'ssh-keygen %s\\n' "$*" >> "$STUB_ARGV"
echo "ssh-ed25519 AAAAstand-in deploy"
"""

#: What the build's secretEnv hands the script as DEPLOY_SSH_KEY in these runs: not a key.
DEPLOY_KEY_STAND_IN = "-----BEGIN STAND-IN KEY-----\nnot a key\n-----END STAND-IN KEY-----"


class DeployScriptRunTests(unittest.TestCase):
	"""infra/deploy/cloudbuild_deploy.sh run whole, as the deploy step runs it: `sh <file>` with
	Cloud Build's values in its environment. Stand-ins answer for gcloud, curl, git and ssh-keygen,
	and every program's arguments are logged. The other classes run the pin, the probe and the
	remote command one section at a time. This one covers what sits between those sections (the
	key, the VM's status, `_ALLOW_SKIP`) and how each outcome ends the build. It runs under dash,
	the image's `sh`, and under bash. The one edit to the file is the key's directory, which
	moves from /root/.ssh to a scratch one."""

	def setUp(self):
		self.script = _deploy_script()

	def shells(self):
		for shell in ("dash", "bash"):
			_tool_or_skip(self, sys.platform != "win32" and shutil.which(shell), shell)
		return ("dash", "bash")

	def run_deploy(self, shell, target, *, status="RUNNING", allow_skip="false", tip=PIN_SHA, **stub_env):
		"""(result, every logged call, each ssh session's standard input, the key file or None)."""
		prod = target == "prod"
		vm = "prod-vm" if prod else "test-vm"
		with tempfile.TemporaryDirectory() as tmp:
			bin_dir = _stub_bin(
				self,
				tmp,
				{
					"gcloud": STUB_DEPLOY_GCLOUD,
					"curl": STUB_CURL,
					"git": STUB_CONTAINER_GIT,
					"ssh-keygen": STUB_SSH_KEYGEN,
				},
			)
			keys = Path(tmp) / "ssh"
			self.assertIn("/root/.ssh/id_rsa", self.script)
			script = Path(tmp) / "cloudbuild_deploy.sh"
			script.write_text(self.script.replace("/root/.ssh", str(keys)), encoding="utf-8")
			calls, argv, sessions = Path(tmp) / "calls", Path(tmp) / "argv", Path(tmp) / "sessions"
			trigger = "app-deploy-prod" if prod else "app-deploy-test"
			env = {
				# The step's env: and secretEnv:, and nothing else of the caller's.
				"PATH": f"{bin_dir}:/usr/local/bin:/usr/bin:/bin",
				"COMMIT_SHA": PIN_SHA,
				"TRIGGER_NAME": trigger,
				"LOCATION": "us-east1",
				"_TARGET": target,
				"_VM_NAME": vm,
				"_VM_ZONE": "us-east1-b",
				"_ALLOW_SKIP": allow_skip,
				"DEPLOY_SSH_KEY": DEPLOY_KEY_STAND_IN,
				"STUB_TRIGGER": trigger,
				"STUB_LOCATION": "us-east1",
				"STUB_REPO_RES": REPO_RESOURCE,
				"STUB_ACCESS": ACCESS_TOKEN,
				"STUB_READ_TOKEN": READ_TOKEN,
				"STUB_AUTH": _basic_auth(READ_TOKEN),
				"STUB_TIP": tip,
				"STUB_VM": vm,
				"STUB_ZONE": "us-east1-b",
				"STUB_STATUS": status,
				"STUB_PROBE": "bench-run=2+\n",
				"STUB_CALLS": str(calls),
				"STUB_ARGV": str(argv),
				"STUB_SESSIONS": str(sessions),
				**stub_env,
			}
			result = subprocess.run(
				[shell, str(script)],
				env=env,
				stdin=subprocess.DEVNULL,
				capture_output=True,
				text=True,
				encoding="utf-8",
				timeout=60,
			)
			count = int(sessions.read_text()) if sessions.exists() else 0
			sent = [Path(f"{sessions}.{n}").read_text() for n in range(1, count + 1)]
			key = (keys / "id_rsa").read_text() if (keys / "id_rsa").exists() else None
			logged = _read_log(argv) + [f"git {line}" for line in _read_log(calls)]
			for secret in (READ_TOKEN, ACCESS_TOKEN, _basic_auth(READ_TOKEN)):
				self.assertNotIn(secret, result.stdout + result.stderr, "a token reached the log")
				self.assertNotIn(secret, "\n".join(logged), "a token reached a program's arguments")
			return result, logged, sent, key

	@staticmethod
	def deploy_command(logged):
		(deploy,) = [
			line for line in logged if line.startswith("gcloud compute ssh") and "--command=exec " in line
		]
		return deploy

	def assert_refused_before_the_vm(self, result, logged, key, why):
		self.assertEqual(result.returncode, 1, why + result.stdout + result.stderr)
		self.assertIn("Nothing was changed", result.stdout, why)
		self.assertEqual([line for line in logged if line.startswith("gcloud compute")], [], why)
		self.assertIsNone(key, why)

	def test_a_test_build_deploys_unpinned_and_sends_nothing(self):
		for shell in self.shells():
			with self.subTest(shell=shell):
				result, logged, sent, key = self.run_deploy(shell, "")
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn("🚀 Deploying to test-vm", result.stdout)
				self.assertTrue(result.stdout.endswith("✅  test-vm updated\n"), result.stdout)
				self.assertEqual(sent, [""])  # one session, the deploy's, sent nothing
				self.assertEqual(key, DEPLOY_KEY_STAND_IN + "\n")
				asked = ("gcloud builds", "gcloud auth", "curl", "git")
				self.assertEqual([line for line in logged if line.startswith(asked)], [])
				command = self.deploy_command(logged)
				self.assertIn("if [ -n '' ]; then VMTIP=", command)
				self.assertNotIn(PIN_SHA, command)

	def test_a_stopped_or_missing_test_vm_is_skipped_green(self):
		for shell in self.shells():
			for status, shown in (("TERMINATED", "TERMINATED"), ("", "NOT_FOUND")):
				with self.subTest(shell=shell, status=shown):
					result, logged, sent, _ = self.run_deploy(shell, "", status=status, allow_skip="true")
					self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
					self.assertIn(f"⚠️  test-vm is {shown} — skipping", result.stdout)
					self.assertNotIn("✅", result.stdout)
					self.assertEqual(sent, [])

	def test_a_stopped_vm_without_the_skip_fails_the_build(self):
		"""Only app-deploy-test sets _ALLOW_SKIP. A stopped prod VM must fail the build, never pass
		it with nothing deployed."""
		for shell in self.shells():
			for target in ("prod", ""):
				with self.subTest(shell=shell, target=target or "unpinned"):
					result, _, sent, _ = self.run_deploy(shell, target, status="TERMINATED")
					self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
					self.assertIn("is TERMINATED — aborting", result.stdout)
					self.assertNotIn("✅", result.stdout)
					self.assertEqual(sent, [])

	def test_a_failed_deploy_session_fails_the_build(self):
		for shell in self.shells():
			with self.subTest(shell=shell):
				result, _, sent, _ = self.run_deploy(
					shell,
					"",
					STUB_REMOTE_EXIT="255",
					STUB_REMOTE_STDERR="ERROR: (gcloud.compute.ssh) [/usr/bin/ssh] exited with return code "
					"[255].",
				)
				self.assertEqual(result.returncode, 255, result.stdout + result.stderr)
				self.assertIn("exited with return code [255]", result.stderr)
				self.assertNotIn("✅", result.stdout)
				self.assertEqual(sent, [""])

	def test_prod_on_bench_run_2_deploys_the_pinned_commit_and_sends_no_token(self):
		for shell in self.shells():
			with self.subTest(shell=shell):
				result, logged, sent, key = self.run_deploy(shell, "prod")
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn(f"📌  {PIN_SHA} is the tip of main", result.stdout)
				self.assertIn("prod-vm has bench-run 2 or later", result.stdout)
				self.assertTrue(result.stdout.endswith("✅  prod-vm updated\n"), result.stdout)
				self.assertEqual(sent, ["", ""])  # the probe's session and the deploy's
				self.assertEqual(key, DEPLOY_KEY_STAND_IN + "\n")
				command = self.deploy_command(logged)
				self.assertIn("if [ -n '' ]; then VMTIP=", command)
				self.assertIn(f"PINNED='{PIN_SHA}'", command)
				self.assertIn(f"if [ \"$NOW\" != '{PIN_SHA}' ]", command)

	def test_prod_on_bench_run_1_or_none_sends_the_token_to_the_deploy_session_only(self):
		for shell in self.shells():
			for answer in ("bench-run=1\n", "bench-run=none\n"):
				with self.subTest(shell=shell, answer=answer.strip()):
					result, logged, sent, _ = self.run_deploy(shell, "prod", STUB_PROBE=answer)
					self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
					self.assertIn("with the read token this build sends it", result.stdout)
					self.assertTrue(result.stdout.endswith("✅  prod-vm updated\n"), result.stdout)
					self.assertEqual(sent, ["", READ_TOKEN + "\n"])
					self.assertIn(f"if [ -n '{PIN_SHA}' ]; then VMTIP=", self.deploy_command(logged))

	def test_a_probe_that_fails_or_cannot_be_read_stops_before_the_deploy(self):
		for shell in self.shells():
			for env in ({"STUB_PROBE_FAILS": "1"}, {"STUB_PROBE": "bench-run=3\n"}, {"STUB_PROBE": ""}):
				with self.subTest(shell=shell, env=env):
					result, logged, sent, _ = self.run_deploy(shell, "prod", **env)
					self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
					self.assertIn("could not ask prod-vm which bench-run it has", result.stdout)
					self.assertNotIn("🚀", result.stdout)
					self.assertEqual(sent, [""])  # the probe's session only
					self.assertEqual([line for line in logged if "--command=exec " in line], [])

	def test_main_moved_or_unreadable_refuses_before_the_vm(self):
		for shell in self.shells():
			for tip, said in (
				(OTHER_SHA, f"main is now at {OTHER_SHA}"),
				("", "could not read the tip of main"),
			):
				with self.subTest(shell=shell, tip=tip or "unreadable"):
					result, logged, _, key = self.run_deploy(shell, "prod", tip=tip)
					self.assert_refused_before_the_vm(result, logged, key, said)
					self.assertIn(said, result.stdout)

	def test_an_unknown_target_refuses_before_anything(self):
		for shell in self.shells():
			with self.subTest(shell=shell):
				result, logged, _, key = self.run_deploy(shell, "staging")
				self.assert_refused_before_the_vm(result, logged, key, "staging")
				self.assertIn("_TARGET must be prod or blank, not 'staging'", result.stdout)
				self.assertEqual(logged, [])

	def test_the_vms_refusals_fail_the_build_with_their_own_codes(self):
		"""Exit 3: the VM's own check of main refused before anything changed. Exit 4: after the
		restart, prod does not run the approved commit."""
		for shell in self.shells():
			for probe, code in (("bench-run=1\n", 3), ("bench-run=2+\n", 4)):
				with self.subTest(shell=shell, code=code):
					result, _, _, _ = self.run_deploy(
						shell,
						"prod",
						STUB_PROBE=probe,
						STUB_REMOTE_EXIT=str(code),
						STUB_REMOTE_STDERR=f"the VM refused ({code})",
					)
					self.assertEqual(result.returncode, code, result.stdout + result.stderr)
					self.assertIn(f"the VM refused ({code})", result.stderr)
					self.assertNotIn("✅", result.stdout)


class UpstreamYamlTests(unittest.TestCase):
	def setUp(self):
		self.text = UPSTREAM_YAML.read_text(encoding="utf-8")
		self.block = _script_block(UPSTREAM_YAML)

	def test_it_never_follows_a_branch(self):
		code = _code(self.text)
		for absent in ("--no-backup", "bench update", "--pull", "switch-to-branch", "version-16"):
			self.assertNotIn(absent, code, absent)

	def test_it_runs_the_script_with_both_tags_then_restarts(self):
		commands = _remote_commands(self.block)
		self.assertEqual(
			commands[-3:],
			[
				"bash apps/erpnext_enhancements/infra/bench_update.sh upstream $$FRAPPE_TAG $$ERPNEXT_TAG'",
				"sudo systemctl restart frappe-bench",
				"exec 9>&-",
			],
		)

	def test_it_takes_the_deploy_users_lock_first_and_the_script_takes_the_benchs(self):
		commands = _remote_commands(self.block)
		self.assertEqual(
			commands[:3],
			[
				r"exec 9>>\$$HOME/.frappe-bench-deploy.lock",
				f"flock --verbose -w {_script_lock_wait_default()} 9",
				"sudo -u frappe bash -c 'cd /home/frappe/frappe-bench",
			],
		)
		# The same file a deploy's remote shell holds (the deploy script's own text has no `$$`).
		self.assertEqual([_cloud_build(c) for c in commands[:2]], _remote_commands(_deploy_script())[:2])
		self.assertNotIn(RUN_LOCK_NAME, self.block)
		self.assertIn("acquire_run_lock", _code(SCRIPT.read_text(encoding="utf-8")))

	def test_a_downgrade_cannot_be_allowed_from_the_trigger(self):
		self.assertNotIn("ALLOW_DOWNGRADE", _code(self.text))
		self.assertNotIn("ALLOW_DOWNGRADE", _code(DEPLOY_YAML.read_text(encoding="utf-8")))
		self.assertNotIn("ALLOW_DOWNGRADE", _code(_deploy_script()))

	def test_the_vm_receives_a_valid_command_with_both_tags(self):
		remote = _remote_string(
			self, _cloud_build(self.block), FRAPPE_TAG=EXAMPLE_FRAPPE_TAG, ERPNEXT_TAG=EXAMPLE_ERPNEXT_TAG
		)
		self.assertTrue(
			remote.endswith(
				"bash apps/erpnext_enhancements/infra/bench_update.sh upstream v16.60.2 v16.60.0'; fi "
				"&& sudo systemctl restart frappe-bench && exec 9>&-"
			),
			remote,
		)
		self.assertIn(
			f"if [ -x {BENCH_RUN} ]; then {ROOT_SHELL_WARNING}sudo -n -u frappe {BENCH_RUN} upstream v16.60.2 v16.60.0; else ",
			remote,
		)

	def test_bench_run_is_tried_first_and_the_old_command_otherwise(self):
		self.assertEqual(
			_remote_commands(self.block, "bench_run")[2:],
			[
				f"sudo -n -u frappe {BENCH_RUN} upstream $$FRAPPE_TAG $$ERPNEXT_TAG",
				"sudo systemctl restart frappe-bench",
				"exec 9>&-",
			],
		)
		for branch in ("fallback", "bench_run"):
			command = _remote_branch(self.block, branch)
			self.assertNotIn(";", command, branch)
			self.assertNotIn("||", command, branch)

	def test_the_timeout_covers_the_lock_wait(self):
		self.assertGreaterEqual(_timeout_s(UPSTREAM_YAML), 2400 + _script_lock_wait_default())

	def test_the_tags_arrive_as_environment_not_script_text(self):
		self.assertIn("      - 'FRAPPE_TAG=$_FRAPPE_TAG'\n", self.text)
		self.assertIn("      - 'ERPNEXT_TAG=$_ERPNEXT_TAG'\n", self.text)
		self.assertNotIn("$_FRAPPE_TAG", self.block)
		self.assertNotIn("$_ERPNEXT_TAG", self.block)
		subs = _top_level_block(UPSTREAM_YAML, "substitutions")
		self.assertEqual(subs.get("_FRAPPE_TAG"), "''")
		self.assertEqual(subs.get("_ERPNEXT_TAG"), "''")

	def test_the_tag_check_comes_before_anything_else(self):
		end = self.block.index("# tag check: end")
		self.assertLess(end, self.block.index("DEPLOY_SSH_KEY"))
		self.assertLess(end, self.block.index("gcloud compute"))
		self.assertEqual(self.block.splitlines()[1], "# tag check: begin")

	def test_the_yaml_pattern_is_the_scripts_pattern(self):
		match = re.search(r"grep -Eq '([^']+)'", _cloud_build(self.block))
		self.assertEqual(match.group(1), _script_tag_re())
		self.assertEqual(_script_tag_re(), r"^v16\.[0-9]+\.[0-9]+$")

	def test_the_tag_check_refuses_anything_but_two_release_tags(self):
		_tool_or_skip(self, sys.platform != "win32" and shutil.which("sh"), "a POSIX sh")
		block = _cloud_build(self.block)
		check = block[block.index("# tag check: begin") : block.index("# tag check: end")]

		def run(frappe_tag, erpnext_tag):
			env = {"PATH": os.environ.get("PATH", ""), "FRAPPE_TAG": frappe_tag, "ERPNEXT_TAG": erpnext_tag}
			return subprocess.run(["sh", "-c", "set -e\n" + check], env=env, capture_output=True, text=True)

		self.assertEqual(run(EXAMPLE_FRAPPE_TAG, EXAMPLE_ERPNEXT_TAG).returncode, 0)
		for pair in (
			("", ""),
			("v16.56.0", ""),
			("", "v16.54.0"),
			("version-16", "v16.54.0"),
			("v16.56.0", "develop"),
			("v15.90.1", "v16.54.0"),
			("v16.56", "v16.54.0"),
			("16.56.0", "v16.54.0"),
			("v16.56.0-beta.1", "v16.54.0"),
			("v16.56.0\nv16.56.0", "v16.54.0"),
			("v16.56.0; true", "v16.54.0"),
			("v16.56.0", "$(true)"),
		):
			result = run(*pair)
			self.assertEqual(result.returncode, 1, pair)
			self.assertIn("nothing was changed", result.stdout, pair)

	def test_both_files_parse_as_yaml(self):
		try:
			import yaml
		except ImportError:
			yaml = None
		_tool_or_skip(self, yaml, "PyYAML")
		(step,) = yaml.safe_load(UPSTREAM_YAML.read_text(encoding="utf-8"))["steps"]
		self.assertEqual(step["entrypoint"], "sh")
		self.assertEqual(step["args"][1], _script_block(UPSTREAM_YAML))
		# The deploy file's script is a file of its own (v1.883.1): the step's one argument is its path.
		(step,) = yaml.safe_load(DEPLOY_YAML.read_text(encoding="utf-8"))["steps"]
		self.assertEqual(step["entrypoint"], "sh")
		self.assertEqual(step["args"], [DEPLOY_SCRIPT_IN_BUILD])
		doc = yaml.safe_load(self.text)
		self.assertEqual(doc["steps"][0]["env"], ["FRAPPE_TAG=$_FRAPPE_TAG", "ERPNEXT_TAG=$_ERPNEXT_TAG"])
		self.assertEqual(doc["substitutions"], {"_ALLOW_SKIP": "false", "_FRAPPE_TAG": "", "_ERPNEXT_TAG": ""})


#: Cloud Build's built-in substitutions, as its documentation lists them
#: (cloud.google.com/build/docs/configuring-builds/substitute-variable-values). Any other name
#: without a leading `_` makes Cloud Build refuse to create the build at all: "key in the template
#: "PIN" is not a valid built-in substitution". Add a name here only after finding it on that page.
CLOUD_BUILD_BUILT_INS = frozenset(
	{
		"PROJECT_ID",
		"BUILD_ID",
		"PROJECT_NUMBER",
		"LOCATION",
		"TRIGGER_NAME",
		"COMMIT_SHA",
		"REVISION_ID",
		"SHORT_SHA",
		"REPO_NAME",
		"REPO_FULL_NAME",
		"BRANCH_NAME",
		"TAG_NAME",
		"REF_NAME",
		"TRIGGER_BUILD_CONFIG_PATH",
		"SERVICE_ACCOUNT_EMAIL",
		"SERVICE_ACCOUNT",
	}
)
#: A user-defined substitution's key, which Cloud Build requires to start with `_`.
USER_SUBSTITUTION_RE = re.compile(r"_[A-Z0-9_]+")
#: Where Cloud Build reads a string: `$$`, its escape for a `$`, or a `$NAME` / `${NAME}` it
#: substitutes. A `$` before anything else it passes on untouched, which is why the single `$(`
#: in `STATUS=$(gcloud compute instances describe ...` has always run. Names are matched wider than
#: Cloud Build's own so that a `$1` or a `$name` is caught too: the shell wants `$$` there anyway.
SUBSTITUTION_RE = re.compile(r"\$(?:\$|\{(?P<braced>[A-Za-z0-9_]+)\}|(?P<bare>[A-Za-z0-9_]+))")


def _build_strings(node, where=""):
	"""Every string in a parsed Cloud Build file, as (path, string). Cloud Build substitutes into
	the strings of the build (a step's args, env, entrypoint, a secret's versionName and the rest),
	and a `#` line inside a `- |` script is part of the script's string, not a YAML comment."""
	if isinstance(node, dict):
		for key, value in node.items():
			yield from _build_strings(value, f"{where}.{key}")
	elif isinstance(node, list):
		for index, value in enumerate(node):
			yield from _build_strings(value, f"{where}[{index}]")
	elif isinstance(node, str):
		yield where, node


def _refused_substitutions(text):
	"""Each `$NAME` or `${NAME}` in the Cloud Build file `text` that Cloud Build would refuse, as
	(path, line of that string, the line itself, NAME)."""
	import yaml

	refused = []
	for where, value in _build_strings(yaml.safe_load(text)):
		lines = value.splitlines() or [""]
		for match in SUBSTITUTION_RE.finditer(value):
			name = match.group("braced") or match.group("bare")
			if not name or name in CLOUD_BUILD_BUILT_INS or USER_SUBSTITUTION_RE.fullmatch(name):
				continue
			line = value.count("\n", 0, match.start())
			refused.append((where, line + 1, lines[line].strip(), name))
	return refused


class CloudBuildSubstitutionTests(unittest.TestCase):
	"""v1.880.1. Cloud Build substitutes into every string of a build file before anything runs,
	and refuses to create the build when a `$NAME` is neither one of its built-ins nor
	`_`-prefixed. v1.880.0 wrote `$PIN` in a `#` line of the deploy script: a comment to anyone
	reading the file, but inside the `- |` block scalar, so part of the string Cloud Build reads.
	Both app-deploy-test and app-deploy-prod were refused on main's first push, nothing ran, and
	the sh runs above could not see it, because sh never reads a comment."""

	def setUp(self):
		try:
			import yaml
		except ImportError:
			yaml = None
		_tool_or_skip(self, yaml, "PyYAML")

	def test_every_cloud_build_file_substitutes_only_names_cloud_build_knows(self):
		paths = sorted(INFRA.glob("cloudbuild*.yaml"))
		self.assertLessEqual(
			{
				"cloudbuild.yaml",
				"cloudbuild-deploy.yaml",
				"cloudbuild-upstream.yaml",
				"cloudbuild-upstream-auto.yaml",
			},
			{path.name for path in paths},
		)
		for path in paths:
			with self.subTest(path=path.name):
				refused = _refused_substitutions(path.read_text(encoding="utf-8"))
				self.assertEqual(
					refused,
					[],
					f"{path.name}: Cloud Build refuses to create a build that substitutes these names "
					"(path in the file, line of that string, the line, name). Write `$$NAME` for the "
					"shell's own variable, comments inside the script included.",
				)

	def test_a_comment_inside_the_script_is_refused_as_v1_880_0_was(self):
		text = textwrap.dedent(
			"""\
			# A YAML comment is not part of the build, so $PIN here is not read.
			steps:
			  - name: 'google/cloud-sdk:latest'
			    entrypoint: 'sh'
			    args:
			      - '-c'
			      - |
			        PIN="$COMMIT_SHA"
			        # only. bench-run 2 checks main against $PIN itself, after its fetch and under the bench's lock,
			        echo "$$PIN on $_VM_NAME in ${LOCATION}" "$${#PIN}" "$$1"
			        STATUS=$(gcloud compute instances describe "$$VM")
			        echo "$$$TIP" "${VM}"
			    env:
			      - 'TARGET=$_TARGET'
			      - 'ZONE=$zone'
			"""
		)
		self.assertEqual(
			_refused_substitutions(text),
			[
				(
					".steps[0].args[1]",
					2,
					"# only. bench-run 2 checks main against $PIN itself, after its fetch and under the bench's lock,",
					"PIN",
				),
				(".steps[0].args[1]", 5, 'echo "$$$TIP" "${VM}"', "TIP"),
				(".steps[0].args[1]", 5, 'echo "$$$TIP" "${VM}"', "VM"),
				(".steps[0].env[1]", 1, "ZONE=$zone", "zone"),
			],
		)


#: Cloud Build refuses a build whose step has an argument longer than this: "invalid build: invalid
#: .steps field: build step 0 arg 1 too long (max: 10000)".
CLOUD_BUILD_ARG_LIMIT = 10_000
#: What this repository allows one, so that the addition that would cross Cloud Build's limit fails
#: here, before a merge, with room left for a fix that has to land in a hurry.
CLOUD_BUILD_ARG_BUDGET = 9_500


def _overlong_args(text):
	"""Each step argument of the Cloud Build file `text` over CLOUD_BUILD_ARG_BUDGET, as (path,
	UTF-8 bytes). Counted in bytes, which is never fewer than characters and is the stricter of the
	two readings of Cloud Build's limit: the deploy script's emoji make its bytes run ahead of its
	characters."""
	import yaml

	overlong = []
	for index, step in enumerate(yaml.safe_load(text).get("steps") or []):
		for position, arg in enumerate(step.get("args") or []):
			size = len(str(arg).encode("utf-8"))
			if size > CLOUD_BUILD_ARG_BUDGET:
				overlong.append((f".steps[{index}].args[{position}]", size))
	return overlong


class CloudBuildArgLengthTests(unittest.TestCase):
	"""v1.880.2. A step's script is one argument to Cloud Build, and Cloud Build refuses a build
	with an argument over 10,000 characters. The deploy script grew from 5,337 characters
	(v1.879.0) to 10,130 (v1.880.0); the refused `$PIN` hid it until v1.880.1 merged, and then both
	app-deploy-test and app-deploy-prod were refused again. Its notes moved to the top of the file
	(where nothing counts against the limit) and each argument is held to 9,500 here. v1.883.1 then
	moved the script itself into a file of its own (DEPLOY_SCRIPT), so it no longer counts at all;
	the budget still holds every other step's argument."""

	def setUp(self):
		try:
			import yaml
		except ImportError:
			yaml = None
		_tool_or_skip(self, yaml, "PyYAML")

	def test_every_step_argument_stays_within_the_budget(self):
		self.assertLess(CLOUD_BUILD_ARG_BUDGET, CLOUD_BUILD_ARG_LIMIT)
		for path in sorted(INFRA.glob("cloudbuild*.yaml")):
			with self.subTest(path=path.name):
				self.assertEqual(
					_overlong_args(path.read_text(encoding="utf-8")),
					[],
					f"{path.name}: a step argument is over {CLOUD_BUILD_ARG_BUDGET} bytes (Cloud Build "
					f"refuses the build past {CLOUD_BUILD_ARG_LIMIT}). Move notes out of the script "
					"into top-level comments, or the script into a file of its own.",
				)

	def test_the_deploy_script_is_a_file_not_an_argument(self):
		"""The deploy script, notes and all, can now grow past 10,000 bytes: the step's one argument
		is its path. If the script ever went back inline, the budget above would catch it; this says
		why it left."""
		import yaml

		(step,) = yaml.safe_load(DEPLOY_YAML.read_text(encoding="utf-8"))["steps"]
		self.assertEqual(
			step["args"],
			[DEPLOY_SCRIPT_IN_BUILD],
			"the deploy script runs from its file (v1.883.1); an inline script is one argument, and "
			"Cloud Build refuses one longer than 10,000 characters",
		)

	def test_an_argument_over_the_budget_is_caught(self):
		def build(size):
			script = "set -e\n" + "#" * (size - len("set -e\n"))
			return f"steps:\n  - name: 'x'\n    args:\n      - '-c'\n      - {json.dumps(script)}\n"

		self.assertEqual(_overlong_args(build(CLOUD_BUILD_ARG_BUDGET)), [])
		self.assertEqual(
			_overlong_args(build(CLOUD_BUILD_ARG_BUDGET + 1)),
			[(".steps[0].args[1]", CLOUD_BUILD_ARG_BUDGET + 1)],
		)
		# v1.880.1's deploy script: 10,131 characters, 10,167 bytes.
		self.assertEqual(_overlong_args(build(10_167)), [(".steps[0].args[1]", 10_167)])


class ExampleTagTests(unittest.TestCase):
	"""The examples are commands people paste. Each names the one release pair, and none of
	these files names any other v16 release, in an example or in a note on what was verified."""

	FILES = (SCRIPT, UPSTREAM_YAML, INFRA / "README.md", INFRA / "WORKFLOW.md")

	def test_every_example_names_the_one_release_pair(self):
		found = []
		for path in self.FILES:
			text = path.read_text(encoding="utf-8")
			found += re.findall(r"_FRAPPE_TAG=(v[0-9.]+),_ERPNEXT_TAG=(v[0-9.]+)", text)
			found += re.findall(r"bench_update\.sh upstream (v[0-9.]+) (v[0-9.]+)", text)
		self.assertGreaterEqual(len(found), 5)
		self.assertEqual(set(found), {(EXAMPLE_FRAPPE_TAG, EXAMPLE_ERPNEXT_TAG)})

	def test_no_file_names_another_release(self):
		pair = {EXAMPLE_FRAPPE_TAG, EXAMPLE_ERPNEXT_TAG}
		for path in self.FILES:
			named = set(re.findall(r"\bv16\.[0-9]+\.[0-9]+\b", path.read_text(encoding="utf-8")))
			self.assertLessEqual(named, pair, path.name)
			self.assertIn(EXAMPLE_FRAPPE_TAG, named, path.name)

	def test_the_pair_is_two_release_tags(self):
		for tag in (EXAMPLE_FRAPPE_TAG, EXAMPLE_ERPNEXT_TAG):
			self.assertRegex(tag, _script_tag_re())


class TerraformTests(unittest.TestCase):
	def _trigger(self, name):
		text = CLOUD_BUILD_TF.read_text(encoding="utf-8")
		start = text.index(f'"{name}" = {{')
		return text[start : text.index("tags =", start)]

	def test_the_upstream_triggers_carry_both_tag_substitutions_blank(self):
		for name in ("app-upstream-test", "app-upstream-prod"):
			trigger = self._trigger(name)
			self.assertRegex(trigger, r'_FRAPPE_TAG\s+= ""', name)
			self.assertRegex(trigger, r'_ERPNEXT_TAG\s+= ""', name)

	def test_the_deploy_triggers_gain_nothing(self):
		for name in ("app-deploy-test", "app-deploy-prod"):
			self.assertNotIn("_TAG", self._trigger(name), name)

	def _triggers(self):
		"""{name: its block} for every trigger in the module's repositories map, comments dropped."""
		text = _code(CLOUD_BUILD_TF.read_text(encoding="utf-8"))
		heads = list(re.finditer(r'^ {8}"([a-z0-9-]+)" = \{$', text, re.M))
		self.assertGreaterEqual(len(heads), 13)
		ends = [h.start() for h in heads[1:]] + [len(text)]
		return {h.group(1): text[h.start() : end] for h, end in zip(heads, ends, strict=True)}

	def test_only_the_prod_deploy_waits_for_approval(self):
		"""v1.877.0: a merge deploys TEST at once and prod waits for an approver. Every other
		trigger, the prod infra and upstream ones included, keeps starting when it is run."""
		triggers = self._triggers()
		waiting = {
			name for name, block in triggers.items() if re.search(r"approval_required\s*=\s*true", block)
		}
		self.assertEqual(waiting, {"app-deploy-prod"})
		self.assertEqual(_code(CLOUD_BUILD_TF.read_text(encoding="utf-8")).count("approval_required"), 1)
		# Both deploy triggers still start on the same anchored push to main.
		for name in ("app-deploy-test", "app-deploy-prod"):
			self.assertIn("branch = var.cloud_build_deploy_branch", triggers[name], name)
		self.assertNotIn("disabled          = true", triggers["app-deploy-prod"])

	def test_the_module_turns_the_flag_into_an_approval_block(self):
		"""The module's variable has carried approval_required since it was vendored, but its
		trigger resource never wrote it, so the flag alone would have gated nothing."""
		main = _code(
			(REPO_ROOT / "modules" / "cloud-build-v2-connection" / "main.tf").read_text(encoding="utf-8")
		)
		block = main[main.index('dynamic "approval_config"') :]
		block = block[: block.index("}\n  }") + 5]
		self.assertIn('for_each = each.value.approval_required ? [""] : []', block)
		self.assertIn("approval_required = true", block)
		self.assertLess(
			main.index('resource "google_cloudbuild_trigger" "triggers"'),
			main.index('dynamic "approval_config"'),
		)

	def test_only_the_prod_deploy_pins_its_commit(self):
		triggers = self._triggers()
		self.assertRegex(triggers["app-deploy-prod"], r'_TARGET\s+= "prod"')
		for name, block in triggers.items():
			if name != "app-deploy-prod":
				self.assertNotIn("_TARGET", block, name)
		deploy = _deploy_script()
		self.assertIn('if [ "$_TARGET" = "prod" ]; then', deploy)
		# The trigger's _TARGET reaches the script only through the step's env (v1.883.1).
		self.assertIn("      - '_TARGET=$_TARGET'\n", DEPLOY_YAML.read_text(encoding="utf-8"))
		self.assertIn('PIN="$COMMIT_SHA"', deploy)
		self.assertIn(PIN_REFUSAL, deploy)

	def test_approvers_are_a_variable_granted_one_role(self):
		iam = _code((INFRA / "iam.tf").read_text(encoding="utf-8"))
		start = iam.index('resource "google_project_iam_member" "cloud_build_approver"')
		binding = iam[start : iam.index("\n}\n", start)]
		self.assertIn("toset(var.cloud_build_approvers)", binding)
		self.assertIn('role     = "roles/cloudbuild.builds.approver"', binding)
		self.assertIn('var.deployment_mode == "shared"', binding)
		self.assertIn("var.provision_iam", binding)
		variables = (INFRA / "variables.tf").read_text(encoding="utf-8")
		start = variables.index('variable "cloud_build_approvers"')
		self.assertIn("default     = []", variables[start : variables.index("\n}\n", start)])
		# The repository is public: the members live in the gitignored shared.tfvars only, which this
		# test never opens (it holds secrets). The committed files may show it commented out.
		for name in ("prod.tfvars", "test.tfvars", "shared.tfvars.template", "terraform.tfvars.template"):
			for line in _code((INFRA / name).read_text(encoding="utf-8")).splitlines():
				self.assertNotIn("cloud_build_approvers", line, name)


STUB_BENCH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_CALLS"
if [ -n "${STUB_RUN_LOCK:-}" ]; then
	if flock -n "$STUB_RUN_LOCK" true; then echo run-lock-free; else echo run-lock-held; fi >> "$STUB_CALLS"
fi
if [ -n "${STUB_LEAVE_CHILD:-}" ] && [ "$*" = "$STUB_LEAVE_CHILD" ]; then
	# A process that outlives this command, holding every descriptor the command was given.
	sleep 60 </dev/null >/dev/null 2>&1 &
	printf '%s\n' "$!" > "$STUB_CHILD_PID"
fi
if [ "${1:-}" = "--site" ] && [ "${3:-}" = "backup" ]; then
	printf 'frappe-head-at-backup %s\n' "$(git -C apps/frappe rev-parse HEAD 2>/dev/null || echo none)" >> "$STUB_CALLS"
	dir=""
	args=("$@")
	for ((i = 0; i < ${#args[@]}; i++)); do
		if [ "${args[i]}" = "--backup-path" ]; then dir=${args[i + 1]}; fi
	done
	if [ -n "${STUB_BACKUP_SLEEP:-}" ]; then
		printf 'backup-begin\n' >> "$STUB_CALLS"
		sleep "$STUB_BACKUP_SLEEP"
	fi
	case "${STUB_BACKUP:-ok}" in
	fail) echo "Backup failed for Site x" >&2; exit 1 ;;
	fail-leave-child)
		# A process that outlives the failed backup, holding every descriptor bench was given.
		sleep 60 </dev/null >/dev/null 2>&1 &
		printf '%s\n' "$!" > "$STUB_CHILD_PID"
		echo "Backup failed for Site x" >&2
		exit 1
		;;
	empty) exit 0 ;;
	killed)
		# The whole run dies with the first dump half written, and no trap gets to run.
		printf 'a dump that is cut off' | gzip | head -c 12 > "$dir/20261119_000000-site1_test-database.sql.gz"
		kill -KILL "$PPID"
		exit 1
		;;
	esac
	for s in $STUB_SITES; do
		slug=${s//./_}
		case "${STUB_BACKUP:-ok}" in
		cut-off) printf 'a dump that is cut off' | gzip | head -c 12 > "$dir/20261119_000000-$slug-database.sql.gz" ;;
		encrypted) printf 'not gzip data' > "$dir/20261119_000000-$slug-database-enc.sql.gz" ;;
		*) printf 'dump' | gzip > "$dir/20261119_000000-$slug-database.sql.gz" ;;
		esac
		printf '{}' > "$dir/20261119_000000-$slug-site_config_backup.json"
	done
	if [ -n "${STUB_BACKUP_SLEEP:-}" ]; then printf 'backup-end\n' >> "$STUB_CALLS"; fi
	exit 0
fi
if [ -n "${STUB_LOCK:-}" ]; then
	if flock -n "$STUB_LOCK" true; then echo lock-free; else echo lock-held; fi >> "$STUB_CALLS"
fi
if [ -n "${STUB_WRITES:-}" ]; then
	# What an install or a build does: new directories and files, under the mask it was given.
	all="$*"
	made="sites/assets/made-by-${all// /-}"
	mkdir -p "$made"
	printf 'x' > "$made/file"
fi
if [ -n "${STUB_FAIL:-}" ] && [ "$*" = "$STUB_FAIL" ]; then exit 1; fi
exit 0
"""

#: A stand-in `df`: reports STUB_DF_AVAIL_KB as the free space when it is set, else runs the
#: real one (whose path replaces @REAL_DF@).
STUB_DF = r"""#!/usr/bin/env bash
if [ -n "${STUB_DF_AVAIL_KB:-}" ]; then
	printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
	printf 'stub 99999999 1 %s 1%% /\n' "$STUB_DF_AVAIL_KB"
	exit 0
fi
exec @REAL_DF@ "$@"
"""

#: A stand-in for the bench's own interpreter, <bench>/env/bin/python: the real one, with a stub
#: `redis` module first on its path (@PYTHON@ and @STUB_PY@ are replaced). With STUB_REDIS_REAL
#: set it finds the real client instead: the interpreter's own, or, when the value is a
#: directory, the one installed there. A wrapper, not a symlink: run through a symlink outside
#: its environment, a virtualenv's python does not find that environment's packages.
STUB_PYTHON = r"""#!/usr/bin/env bash
case "${STUB_REDIS_REAL:-}" in
"") export PYTHONPATH=@STUB_PY@ ;;
/*) export PYTHONPATH=$STUB_REDIS_REAL ;;
esac
exec @PYTHON@ "$@"
"""

#: The stub `redis` module. Each ping is written to STUB_CALLS. An address that contains a word
#: of STUB_REDIS_DOWN does not answer, one that contains a word of STUB_REDIS_REFUSE refuses the
#: sign-in, and from ping number STUB_REDIS_DOWN_FROM of the run onward nothing answers.
STUB_REDIS = r"""import os

from . import exceptions


class Redis:
	def __init__(self, url, options):
		self.url = url
		self.options = options

	@classmethod
	def from_url(cls, url, **options):
		if not url.startswith(("redis://", "rediss://", "unix://")):
			raise ValueError("Redis URL must specify one of the following schemes")
		return cls(url, options)

	def ping(self):
		calls = os.environ["STUB_CALLS"]
		done = 0
		if os.path.exists(calls):
			with open(calls) as handle:
				done = sum(1 for line in handle if line.startswith("redis-ping "))
		with open(calls, "a") as handle:
			handle.write(
				"redis-ping %s connect=%s read=%s\n"
				% (self.url, self.options.get("socket_connect_timeout"), self.options.get("socket_timeout"))
			)
		down_from = int(os.environ.get("STUB_REDIS_DOWN_FROM") or 0)
		if down_from and done + 1 >= down_from:
			raise exceptions.ConnectionError("Error 111 connecting. Connection refused.")
		if any(word in self.url for word in os.environ.get("STUB_REDIS_DOWN", "").split()):
			raise exceptions.ConnectionError("Error 111 connecting to %s. Connection refused." % self.url)
		if any(word in self.url for word in os.environ.get("STUB_REDIS_REFUSE", "").split()):
			raise exceptions.AuthenticationError("Authentication required.")
		return True
"""

STUB_REDIS_EXCEPTIONS = r"""class RedisError(Exception):
	pass


class ConnectionError(RedisError):
	pass


class AuthenticationError(ConnectionError):
	pass


class ResponseError(RedisError):
	pass
"""

#: The two addresses the scratch bench is configured for.
CACHE_URL = "redis://127.0.0.1:13000"
QUEUE_URL = "redis://127.0.0.1:11000"

LOCK_NAME = ".bench_update.lock"
RUN_LOCK_NAME = ".deploy.lock"
PARTIAL_PREFIX = ".partial-"

#: The series of the Redis client frappe pins at the example release (`redis~=7.1.0`,
#: pyproject.toml:73 at v16.60.2): the client the check runs with on a bench.
FRAPPE_REDIS_SERIES = "7.1."


class _ScratchBench(unittest.TestCase):
	SITES = ("site1.test", "site2.test")

	def setUp(self):
		_tool_or_skip(
			self,
			sys.platform.startswith("linux") and all(shutil.which(t) for t in ("bash", "git", "gzip", "flock", "df")),
			"Linux with bash, git, gzip, flock and df",
		)
		if os.geteuid() == 0:
			self.skipTest("the script refuses to run as root")
		self.tmp = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.bench = self.tmp / "frappe-bench"
		for site in self.SITES:
			(self.bench / "sites" / site).mkdir(parents=True)
			(self.bench / "sites" / site / "site_config.json").write_text("{}")
		(self.bench / "sites" / "assets").mkdir()
		(self.bench / "apps" / "frappe").mkdir(parents=True)
		self.stubs = self.tmp / "bin"
		self.stubs.mkdir()
		stub = self.stubs / "bench"
		stub.write_text(STUB_BENCH)
		stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
		df = self.stubs / "df"
		df.write_text(STUB_DF.replace("@REAL_DF@", shutil.which("df")))
		df.chmod(df.stat().st_mode | stat.S_IXUSR)
		stub_py = self.tmp / "stub-python"
		(stub_py / "redis").mkdir(parents=True)
		(stub_py / "redis" / "__init__.py").write_text(STUB_REDIS)
		(stub_py / "redis" / "exceptions.py").write_text(STUB_REDIS_EXCEPTIONS)
		self.python = self.bench / "env" / "bin" / "python"
		self.python.parent.mkdir(parents=True)
		wrapper = STUB_PYTHON.replace("@PYTHON@", sys.executable).replace("@STUB_PY@", str(stub_py))
		self.python.write_text(wrapper)
		self.python.chmod(self.python.stat().st_mode | stat.S_IXUSR)
		self.common_config = self.bench / "sites" / "common_site_config.json"
		self.write_config(redis_cache=CACHE_URL, redis_queue=QUEUE_URL)
		self.calls = self.tmp / "calls.log"
		self.root = self.bench / "pre-migrate-backups"
		self.lock = self.root / LOCK_NAME
		self.run_lock = self.bench / RUN_LOCK_NAME

	def write_config(self, **config):
		self.common_config.write_text(json.dumps(config))

	def script_env(self, **env):
		"""The script's environment; a value of None removes that variable."""
		full = {
			"PATH": f"{self.stubs}{os.pathsep}{os.environ.get('PATH', '')}",
			"HOME": str(self.tmp),
			"BENCH_DIR": str(self.bench),
			"PRE_MIGRATE_MIN_FREE_MB": "0",
			"STUB_CALLS": str(self.calls),
			"STUB_SITES": " ".join(self.SITES),
			"GIT_CONFIG_NOSYSTEM": "1",
		}
		for name, value in env.items():
			if value is None:
				full.pop(name, None)
			else:
				full[name] = value
		return full

	def run_script(self, *args, umask=None, **env):
		"""Run the script; with `umask`, as a caller whose file mode mask is that."""
		command = ["bash", str(SCRIPT), *args]
		if umask is not None:
			command = ["bash", "-c", f'umask {umask}; exec bash "$0" "$@"', str(SCRIPT), *args]
		return subprocess.run(
			command, env=self.script_env(**env), capture_output=True, text=True, timeout=120
		)

	def start_script(self, *args, **env):
		"""The script started in the background; the caller waits for it."""
		proc = subprocess.Popen(
			["bash", str(SCRIPT), *args],
			env=self.script_env(**env),
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
		)
		self.addCleanup(proc.kill)
		return proc

	def call_log(self):
		return self.calls.read_text().splitlines() if self.calls.exists() else []

	def bench_calls(self):
		"""The call log without the Redis checks."""
		return [line for line in self.call_log() if not line.startswith("redis-ping ")]

	def pings(self):
		"""The addresses pinged, in order."""
		return [line.split()[1] for line in self.call_log() if line.startswith("redis-ping ")]

	def runs(self):
		if not self.root.is_dir():
			return []
		return sorted(p.name for p in self.root.iterdir() if p.is_dir() and not p.is_symlink() and RUN_RE.match(p.name))

	def partials(self):
		"""The unfinished backups in the backup directory."""
		if not self.root.is_dir():
			return []
		return sorted(p.name for p in self.root.iterdir() if p.name.startswith(PARTIAL_PREFIX))

	@staticmethod
	def mode(path):
		return stat.S_IMODE(os.lstat(path).st_mode)

	def hold_lock(self, lock=None):
		"""Hold a lock file (the backup's by default) as another run would, until the handle closes."""
		import fcntl

		lock = lock or self.lock
		lock.parent.mkdir(exist_ok=True)
		handle = open(lock, "a")
		self.addCleanup(handle.close)
		fcntl.flock(handle, fcntl.LOCK_EX)
		return handle

	def lock_is_free(self, lock=None):
		import fcntl

		with open(lock or self.lock, "a") as handle:
			try:
				fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
			except BlockingIOError:
				return False
			fcntl.flock(handle, fcntl.LOCK_UN)
			return True

	def wait_for(self, condition, what, seconds=30):
		deadline = time.monotonic() + seconds
		while not condition():
			if time.monotonic() > deadline:
				self.fail(f"timed out waiting for {what}")
			time.sleep(0.05)


class ScriptStaticTests(unittest.TestCase):
	def test_bash_n(self):
		_tool_or_skip(self, sys.platform != "win32" and shutil.which("bash"), "bash")
		result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)

	def test_shellcheck(self):
		_tool_or_skip(self, shutil.which("shellcheck"), "shellcheck")
		result = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stdout)

	def test_strict_mode(self):
		self.assertIn("\nset -euo pipefail\n", SCRIPT.read_text(encoding="utf-8"))

	def test_the_only_deletions_are_inside_its_own_directory(self):
		code = _code(SCRIPT.read_text(encoding="utf-8"))
		removals = [line.strip() for line in code.splitlines() if re.search(r"\brm\b", line)]
		self.assertEqual(
			removals,
			[
				'rm -rf -- "${root:?}/${runs[i]:?}" ||',
				'rm -rf -- "${stale:?}" || backup_failed "could not remove the unfinished backup $stale"',
				'rm -rf -- "${PARTIAL:?}" || '
				'warn "could not remove the unfinished backup $PARTIAL; the next backup removes it"',
				'rm -f -- "$RECORD_FILE" || warn "could not remove $RECORD_FILE"',
			],
		)
		# Both of the middle two are directories named <backup dir>/.partial-<UTC time>.
		self.assertIn('for stale in "$root"/"$PARTIAL_PREFIX"*/; do', code)
		self.assertIn("PARTIAL=$root/$PARTIAL_PREFIX$stamp", code)
		self.assertIn(f"readonly PARTIAL_PREFIX={PARTIAL_PREFIX}", code)
		# The last is the automatic update's one record file (v1.864.0), which `record` itself
		# names inside <bench>/upstream-auto, and nothing else ever sets.
		self.assertEqual(code.count("RECORD_FILE="), 2)
		self.assertIn('RECORD_FILE=""', code)
		self.assertIn("dir=$BENCH_DIR/upstream-auto", code)
		self.assertIn("file=$dir/record-$(date -u +%Y%m%dT%H%M%SZ)-$$.json\n\tRECORD_FILE=$file", code)

	def test_an_unfinished_backup_can_never_be_taken_for_a_finished_one(self):
		"""Retention, the free-space rule and a person listing the directory all go by the
		name: a run's is a bare UTC time, an unfinished one's starts with a dot."""
		code = _code(SCRIPT.read_text(encoding="utf-8"))
		self.assertIn("readonly RUN_RE='^[0-9]{8}T[0-9]{6}Z$'", code)
		self.assertIsNone(RUN_RE.match(PARTIAL_PREFIX + "20261119T201500Z"))
		self.assertIn('mv -T -- "$PARTIAL" "$run_dir"', code)

	def test_the_narrow_file_mode_is_the_backups_alone(self):
		"""nginx serves what an update checks out and builds, as another user. The script's own
		mask is the ordinary one; the backup narrows it and puts it back."""
		code = _code(SCRIPT.read_text(encoding="utf-8"))
		masks = [line.strip() for line in code.splitlines() if line.strip().startswith("umask")]
		self.assertEqual(masks, ["umask 022", "umask 077", "umask 022", "umask 077", "umask 022"])
		backup = code[code.index("take_backup() {") : code.index("check_tag() {")]
		self.assertEqual(backup.count("umask 077"), 1)
		self.assertEqual(backup.count("umask 022"), 1)
		self.assertLess(backup.index("umask 077"), backup.index('mkdir -p -- "$root"'))
		# The automatic update's record file (v1.864.0) is the only other private file: it can hold
		# a pre-flight report and a build log tail. Narrowed before its directory exists, put back
		# before bench runs.
		record = code[code.index("record() {") : code.index("health() {")]
		self.assertEqual(record.count("umask 077"), 1)
		self.assertEqual(record.count("umask 022"), 1)
		self.assertLess(record.index("umask 077"), record.index('mkdir -p -- "$dir"'))
		self.assertLess(record.index("umask 022"), record.index("run bench"))

	def test_the_script_and_the_deploy_file_name_one_bench_lock(self):
		code = _code(SCRIPT.read_text(encoding="utf-8"))
		self.assertIn(f"readonly RUN_LOCK_NAME={RUN_LOCK_NAME}", code)
		self.assertIn("local wait_s lock=$BENCH_DIR/$RUN_LOCK_NAME", code)
		commands = _remote_commands(_deploy_script())
		opened = commands.index(f"exec 9>>{RUN_LOCK_NAME}")
		self.assertEqual(commands[opened - 2], "sudo -u frappe bash -c 'cd /home/frappe/frappe-bench")


class BackupTests(_ScratchBench):
	def test_a_backup_is_written_and_listed_by_name_and_size(self):
		result = self.run_script("backup")
		self.assertEqual(result.returncode, 0, result.stderr)
		(run,) = self.runs()
		run_dir = self.root / run
		self.assertEqual(
			sorted(p.name for p in run_dir.iterdir()),
			sorted(
				f"20261119_000000-{s.replace('.', '_')}-{kind}"
				for s in self.SITES
				for kind in ("database.sql.gz", "site_config_backup.json")
			),
		)
		# bench wrote into the unfinished name; the directory was renamed once it was whole.
		unfinished = self.root / (PARTIAL_PREFIX + run)
		self.assertIn(f"--site all backup --backup-path {unfinished} --ignore-backup-conf", self.call_log())
		self.assertEqual(self.partials(), [])
		for site in self.SITES:
			self.assertRegex(result.stdout, rf"\n  \S+  20261119_000000-{site.replace('.', '_')}-database\.sql\.gz\n")
		self.assertNotIn("dump", result.stdout)
		self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)

	def test_a_failed_backup_stops_with_a_clear_message(self):
		result = self.run_script("backup", STUB_BACKUP="fail")
		self.assertEqual(result.returncode, 1)
		self.assertIn("PRE-MIGRATE BACKUP FAILED: bench backup exited with an error", result.stderr)
		self.assertIn("migrated nothing", result.stderr)
		self.assertEqual(self.runs(), [])

	def test_a_backup_that_writes_no_file_fails(self):
		result = self.run_script("backup", STUB_BACKUP="empty")
		self.assertEqual(result.returncode, 1)
		self.assertIn("wrote no database file for site1.test", result.stderr)
		self.assertEqual(self.runs(), [])

	def test_every_site_needs_its_own_file(self):
		result = self.run_script("backup", STUB_SITES="site1.test")
		self.assertEqual(result.returncode, 1)
		self.assertIn("wrote no database file for site2.test", result.stderr)

	def test_three_backups_are_kept_and_the_margin_is_5_gb(self):
		"""Sized from one measurement on production (2026-11-23): a backup is 681 MiB, so
		three kept are about 2 GB and the check wants about 6.4 GB free, on a disk that had
		14 GB free. Five kept would have left little room before deploys began to refuse."""
		self.assertEqual(_script_keep(), 3)
		self.assertIn("margin_mb=${PRE_MIGRATE_MIN_FREE_MB:-5120}", SCRIPT.read_text(encoding="utf-8"))

	def test_retention_keeps_the_newest_few_and_touches_nothing_else(self):
		self.root.mkdir()
		old = [f"20260101T00000{i}Z" for i in range(7)]
		for name in old:
			(self.root / name).mkdir()
			(self.root / name / "x-database.sql.gz").write_text("old")
		(self.root / "notes").mkdir()
		(self.root / "20260101T000000Z.txt").write_text("keep")
		outside = self.tmp / "elsewhere"
		outside.mkdir()
		(outside / "keep").write_text("keep")
		(self.root / "20250101T000000Z").symlink_to(outside)
		scheduled = self.bench / "sites" / "site1.test" / "private" / "backups"
		scheduled.mkdir(parents=True)
		(scheduled / "20250101_000000-site1_test-database.sql.gz").write_text("scheduled")

		result = self.run_script("backup")
		self.assertEqual(result.returncode, 0, result.stderr)
		runs = self.runs()
		keep = _script_keep()
		self.assertEqual(len(runs), keep)
		self.assertEqual(runs[:-1], old[len(old) - (keep - 1) :])
		self.assertNotIn(runs[-1], old)
		self.assertTrue((self.root / "notes").is_dir())
		self.assertTrue((self.root / "20260101T000000Z.txt").is_file())
		self.assertTrue((self.root / "20250101T000000Z").is_symlink())
		self.assertTrue((outside / "keep").is_file())
		self.assertEqual(sorted(p.name for p in scheduled.iterdir()), ["20250101_000000-site1_test-database.sql.gz"])
		# The lock file sits beside the runs and outlives the pruning.
		self.assertTrue(self.lock.is_file())
		self.assertEqual(stat.S_IMODE(self.lock.stat().st_mode), 0o600)

	def test_retention_spares_the_backup_an_unfinished_update_names(self):
		# Review 3 of #1541: deploys share this directory, and each prunes to KEEP.
		self.root.mkdir()
		first = "20200101T000000Z"
		for name in [first] + [f"2021010{i}T000000Z" for i in range(1, _script_keep() + 1)]:
			(self.root / name).mkdir()
			(self.root / name / "x-database.sql.gz").write_text("old")
		mark = self.bench / "upstream-auto" / "upstream-state"
		mark.parent.mkdir()
		mark.write_text(f"started v16.2.0 v16.2.0 20200101T000100Z {'a' * 40} {'b' * 40} {first}\n")
		result = self.run_script("backup")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn(f"keeping {first}: the backup from before an unfinished update", result.stdout)
		self.assertIn(first, self.runs())
		self.assertEqual(len(self.runs()), _script_keep() + 1)
		# Once that update finished, it is an old backup like any other.
		mark.write_text("finished v16.2.0 v16.2.0 20200101T000200Z\n")
		time.sleep(1.1)  # the next backup's directory is named to the second
		self.assertEqual(self.run_script("backup").returncode, 0)
		self.assertNotIn(first, self.runs())
		self.assertEqual(len(self.runs()), _script_keep())

	def test_retention_runs_only_after_a_good_backup(self):
		self.root.mkdir()
		for i in range(7):
			(self.root / f"20260101T00000{i}Z").mkdir()
		self.assertEqual(self.run_script("backup", STUB_BACKUP="fail").returncode, 1)
		self.assertEqual(len(self.runs()), 7)

	def test_too_little_disk_stops_before_the_backup(self):
		result = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB=str(10**12))
		self.assertEqual(result.returncode, 1)
		self.assertIn("MB free on the disk that holds", result.stderr)
		self.assertIn("PRE-MIGRATE BACKUP FAILED", result.stderr)
		self.assertEqual(self.call_log(), [])

	def test_it_stops_clearly_without_flock(self):
		tools = self.tmp / "tools"
		tools.mkdir()
		for tool in ("bash", "basename", "dirname", "id", "env"):
			(tools / tool).symlink_to(shutil.which(tool))
		result = self.run_script("backup", PATH=f"{self.stubs}{os.pathsep}{tools}")
		self.assertEqual(result.returncode, 1, result.stderr)
		self.assertIn("PRE-MIGRATE BACKUP FAILED: flock is not installed; it ships in util-linux", result.stderr)
		self.assertEqual(self.call_log(), [])
		self.assertFalse(self.root.exists())

	def test_the_backup_directory_may_not_be_inside_sites(self):
		for bad in (str(self.bench / "sites" / "x"), str(self.bench / "sites"), "relative/dir", "/"):
			result = self.run_script("backup", PRE_MIGRATE_BACKUP_DIR=bad)
			self.assertEqual(result.returncode, 1, bad)
			self.assertIn("PRE_MIGRATE_BACKUP_DIR", result.stderr, bad)
		self.assertEqual(self.call_log(), [])

	def test_it_refuses_a_directory_that_is_not_a_bench(self):
		empty = self.tmp / "empty"
		empty.mkdir()
		result = self.run_script("backup", BENCH_DIR=str(empty))
		self.assertEqual(result.returncode, 1)
		self.assertIn("is not a bench", result.stderr)

	def test_unknown_modes_print_usage(self):
		for args in ((), ("migrate",), ("backup", "extra"), ("redis", "extra")):
			result = self.run_script(*args)
			self.assertEqual(result.returncode, 2, args)
			self.assertIn("usage:", result.stderr)
		self.assertEqual(self.call_log(), [])

	def test_only_the_owner_can_read_a_backup_whatever_mask_the_caller_has(self):
		result = self.run_script("backup", umask="022")
		self.assertEqual(result.returncode, 0, result.stderr)
		(run,) = self.runs()
		self.assertEqual(self.mode(self.root), 0o700)
		self.assertEqual(self.mode(self.root / run), 0o700)
		self.assertEqual(self.mode(self.lock), 0o600)
		files = list((self.root / run).iterdir())
		self.assertEqual(len(files), 2 * len(self.SITES))
		for path in files:
			self.assertEqual(self.mode(path), 0o600, path.name)

	def test_a_dump_that_is_cut_off_is_not_kept(self):
		"""bench exited cleanly and every site has a file, but the file is not whole."""
		result = self.run_script("backup", STUB_BACKUP="cut-off")
		self.assertEqual(result.returncode, 1)
		self.assertIn(
			"PRE-MIGRATE BACKUP FAILED: 20261119_000000-site1_test-database.sql.gz is not a whole gzip file",
			result.stderr,
		)
		self.assertEqual(self.runs(), [])
		self.assertEqual(self.partials(), [])

	def test_an_encrypted_dump_is_kept_without_the_gzip_test(self):
		result = self.run_script("backup", STUB_BACKUP="encrypted")
		self.assertEqual(result.returncode, 0, result.stderr)
		(run,) = self.runs()
		self.assertTrue((self.root / run / "20261119_000000-site1_test-database-enc.sql.gz").is_file())
		# ...and the log does not let it pass for a tested one.
		for site in self.SITES:
			name = f"20261119_000000-{site.replace('.', '_')}-database-enc.sql.gz"
			note = f"note: {name} is encrypted, so only its size was checked, not its content"
			self.assertIn(note, result.stdout)
		plain = self.run_script("backup", PRE_MIGRATE_BACKUP_DIR=str(self.tmp / "plain"))
		self.assertEqual(plain.returncode, 0, plain.stderr)
		self.assertNotIn("note:", plain.stdout)

	def test_a_folder_under_sites_without_a_site_config_is_not_a_site(self):
		"""frappe 16.60 keeps `sites/flow-server/` beside the real sites, and `sites/assets/`
		was always there. Neither has a site_config.json, so bench does not back it up
		(frappe.utils.get_sites) and the script must not wait for its dump. A symlink to a
		site is not a second site either."""
		flow = self.bench / "sites" / "flow-server"
		flow.mkdir()
		(flow / "flow.sqlite").write_text("x")
		self.assertTrue((self.bench / "sites" / "assets").is_dir())
		(self.bench / "sites" / "alias.test").symlink_to(self.bench / "sites" / self.SITES[0])
		result = self.run_script("backup")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn(f"pre-migrate backup of {' '.join(self.SITES)} into ", result.stdout)
		for not_a_site in ("flow-server", "flow_server", "assets", "alias"):
			self.assertNotIn(not_a_site, result.stdout + result.stderr, not_a_site)
		(run,) = self.runs()
		self.assertEqual(len(list((self.root / run).iterdir())), 2 * len(self.SITES))

	def test_a_bench_with_no_site_at_all_is_refused(self):
		for site in self.SITES:
			(self.bench / "sites" / site / "site_config.json").unlink()
		(self.bench / "sites" / "flow-server").mkdir()
		result = self.run_script("backup")
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"PRE-MIGRATE BACKUP FAILED: no sites found under {self.bench}/sites", result.stderr)
		self.assertEqual(self.call_log(), [])
		self.assertFalse(self.root.exists())

	def test_a_failed_backup_leaves_no_unfinished_directory(self):
		for mode in ("fail", "empty"):
			self.assertEqual(self.run_script("backup", STUB_BACKUP=mode).returncode, 1, mode)
			self.assertEqual(self.partials(), [], mode)
			self.assertEqual(self.runs(), [], mode)

	def test_a_killed_run_leaves_no_backup_name_and_the_next_run_clears_it(self):
		"""Killed outright, the script can remove nothing. What it leaves is named as
		unfinished, so retention, the free-space rule and a person restoring never take it
		for a backup; the next backup removes it, under the lock."""
		result = self.run_script("backup", STUB_BACKUP="killed")
		self.assertEqual(result.returncode, -9)
		self.assertEqual(self.runs(), [])
		(left,) = self.partials()
		self.assertTrue((self.root / left / "20261119_000000-site1_test-database.sql.gz").is_file())
		again = self.run_script("backup")
		self.assertEqual(again.returncode, 0, again.stderr)
		self.assertIn(f"removing the unfinished backup {left} that an earlier run left", again.stdout)
		self.assertEqual(len(self.runs()), 1)
		self.assertEqual(self.partials(), [])

	def test_a_stopped_run_waits_for_the_dump_keeps_its_lock_and_leaves_nothing(self):
		"""A TERM to the script alone: bench is still dumping, so the script keeps the lock
		until bench has returned, then removes the unfinished directory and ends as stopped."""
		proc = self.start_script("backup", STUB_BACKUP_SLEEP="2")
		self.wait_for(lambda: "backup-begin" in self.call_log(), "the backup to start")
		proc.terminate()
		time.sleep(0.5)
		self.assertIsNone(proc.poll())
		self.assertFalse(self.lock_is_free())
		proc.communicate(timeout=60)
		self.assertEqual(proc.returncode, 143)
		self.assertIn("backup-end", self.call_log())
		self.assertEqual(self.runs(), [])
		self.assertEqual(self.partials(), [])
		self.assertTrue(self.lock_is_free())

	def test_an_old_backup_that_cannot_be_removed_is_a_warning_not_a_failure(self):
		self.root.mkdir()
		old = [f"20260101T00000{i}Z" for i in range(6)]
		for name in old:
			(self.root / name).mkdir()
		held = self.root / old[0] / "held"
		held.mkdir()
		(held / "file").write_text("x")
		held.chmod(0o500)
		self.addCleanup(held.chmod, 0o700)
		result = self.run_script("backup")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn(
			f"warning: could not remove the older pre-migrate backup {self.root / old[0]}; remove it by hand",
			result.stderr,
		)
		# The one that could not be removed is still there, beside the newest that are kept.
		keep = _script_keep()
		runs = self.runs()
		self.assertEqual(runs[:-1], [old[0], *old[len(old) - (keep - 1) :]])
		self.assertEqual(len(runs), keep + 1)


class FreeSpaceTests(_ScratchBench):
	"""Twice the newest kept backup plus the margin, or the margin alone. The stand-in `df`
	reports an exact free figure, so each rule is checked one KB either side of the line."""

	def kept_backup(self, kb=1024):
		run = self.root / "20260101T000000Z"
		run.mkdir(parents=True)
		(run / "x-database.sql.gz").write_bytes(os.urandom(kb * 1024))
		du = subprocess.run(["du", "-sk", "--", str(run)], capture_output=True, text=True, check=True)
		return int(du.stdout.split()[0])

	def test_with_no_kept_backup_the_margin_alone_applies(self):
		short = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB="3", STUB_DF_AVAIL_KB=str(3 * 1024 - 1))
		self.assertEqual(short.returncode, 1)
		self.assertIn(
			"only 2 MB free on the disk that holds "
			f"{self.root}, and 3 MB is required: a margin of 3 MB, with no kept backup yet",
			short.stderr,
		)
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), [])
		enough = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB="3", STUB_DF_AVAIL_KB=str(3 * 1024))
		self.assertEqual(enough.returncode, 0, enough.stderr)
		self.assertEqual(len(self.runs()), 1)

	def test_with_a_kept_backup_twice_its_size_is_added_to_the_margin(self):
		kept_kb = self.kept_backup()
		need_kb = 2 * kept_kb + 3 * 1024
		short = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB="3", STUB_DF_AVAIL_KB=str(need_kb - 1))
		self.assertEqual(short.returncode, 1)
		self.assertIn(
			f"MB is required: twice the newest kept backup (20260101T000000Z, {kept_kb // 1024} MB) "
			"plus a margin of 3 MB",
			short.stderr,
		)
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), ["20260101T000000Z"])
		enough = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB="3", STUB_DF_AVAIL_KB=str(need_kb))
		self.assertEqual(enough.returncode, 0, enough.stderr)
		self.assertEqual(len(self.runs()), 2)

	def test_the_default_margin_is_5_gb(self):
		short = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB=None, STUB_DF_AVAIL_KB=str(5120 * 1024 - 1))
		self.assertEqual(short.returncode, 1)
		self.assertIn("and 5120 MB is required: a margin of 5120 MB", short.stderr)
		enough = self.run_script("backup", PRE_MIGRATE_MIN_FREE_MB=None, STUB_DF_AVAIL_KB=str(5120 * 1024))
		self.assertEqual(enough.returncode, 0, enough.stderr)


class LockTests(_ScratchBench):
	"""One backup at a time, through an flock on <backup dir>/.bench_update.lock."""

	def assertComplete(self, run):
		self.assertEqual(
			sorted(p.name for p in (self.root / run).iterdir()),
			sorted(
				f"20261119_000000-{s.replace('.', '_')}-{kind}"
				for s in self.SITES
				for kind in ("database.sql.gz", "site_config_backup.json")
			),
		)

	def test_two_overlapping_runs_take_two_complete_backups_one_after_the_other(self):
		first = self.start_script("backup", STUB_BACKUP_SLEEP="2")
		self.wait_for(lambda: "backup-begin" in self.call_log(), "the first backup to start")
		second = self.start_script("backup", STUB_BACKUP_SLEEP="2")
		out1, err1 = first.communicate(timeout=60)
		out2, err2 = second.communicate(timeout=60)
		self.assertEqual(first.returncode, 0, err1)
		self.assertEqual(second.returncode, 0, err2)
		self.assertIn("another pre-migrate backup is running; waiting up to 900s", out2)
		self.assertNotIn("waiting", out1)
		markers = [line for line in self.call_log() if line in ("backup-begin", "backup-end")]
		self.assertEqual(markers, ["backup-begin", "backup-end", "backup-begin", "backup-end"])
		runs = self.runs()
		self.assertEqual(len(runs), 2)
		for run in runs:
			self.assertComplete(run)
		self.assertTrue(self.lock_is_free())

	def test_a_backup_waits_for_a_held_lock_and_runs_once_it_is_released(self):
		handle = self.hold_lock()
		proc = self.start_script("backup", PRE_MIGRATE_LOCK_WAIT_S="30")
		time.sleep(1)
		self.assertIsNone(proc.poll())
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), [])
		handle.close()
		out, err = proc.communicate(timeout=60)
		self.assertEqual(proc.returncode, 0, err)
		self.assertIn("waiting up to 30s", out)
		(run,) = self.runs()
		self.assertComplete(run)

	def test_a_run_that_cannot_get_the_lock_in_time_fails_and_deletes_nothing(self):
		self.root.mkdir()
		old = [f"20260101T00000{i}Z" for i in range(7)]
		for name in old:
			(self.root / name).mkdir()
		self.hold_lock()
		for wait in ("1", "0"):
			result = self.run_script("backup", PRE_MIGRATE_LOCK_WAIT_S=wait)
			self.assertEqual(result.returncode, 1, wait)
			self.assertIn(
				f"PRE-MIGRATE BACKUP FAILED: another pre-migrate backup still held {self.lock} after {wait}s "
				"(PRE_MIGRATE_LOCK_WAIT_S); nothing was deleted",
				result.stderr,
			)
			self.assertIn("migrated nothing", result.stderr)
		self.assertEqual(self.runs(), old)
		self.assertEqual(self.call_log(), [])
		self.assertTrue(self.lock.is_file())

	def test_the_lock_wait_must_be_a_number(self):
		result = self.run_script("backup", PRE_MIGRATE_LOCK_WAIT_S="soon")
		self.assertEqual(result.returncode, 1)
		self.assertIn("PRE_MIGRATE_LOCK_WAIT_S must be a whole number of seconds", result.stderr)
		self.assertEqual(self.call_log(), [])

	def test_the_lock_is_released_after_a_failed_backup(self):
		"""Even when a process bench started outlives it: bench is not handed the lock."""
		pid_file = self.tmp / "child.pid"
		result = self.run_script("backup", STUB_BACKUP="fail-leave-child", STUB_CHILD_PID=str(pid_file))
		pid = int(pid_file.read_text())
		self.addCleanup(lambda: subprocess.run(["kill", str(pid)], capture_output=True))
		self.assertEqual(result.returncode, 1)
		self.assertIn("PRE-MIGRATE BACKUP FAILED: bench backup exited with an error", result.stderr)
		os.kill(pid, 0)  # the leftover process is still running
		self.assertTrue(self.lock_is_free())
		again = self.run_script("backup", PRE_MIGRATE_LOCK_WAIT_S="0")
		self.assertEqual(again.returncode, 0, again.stderr)
		self.assertEqual(len(self.runs()), 1)


class RedisCheckTests(_ScratchBench):
	"""`bench_update.sh redis`: both instances the bench is configured for must answer."""

	def test_both_answering_passes_and_changes_nothing(self):
		result = self.run_script("redis")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(
			result.stdout.splitlines(),
			[
				f"bench_update.sh: redis_cache at {CACHE_URL} answers",
				f"bench_update.sh: redis_queue at {QUEUE_URL} answers",
			],
		)
		self.assertEqual(
			self.call_log(), [f"redis-ping {url} connect=5 read=5" for url in (CACHE_URL, QUEUE_URL)]
		)
		self.assertFalse(self.root.exists())

	def test_either_one_down_fails_and_both_are_reported(self):
		for down, key, url in (("13000", "redis_cache", CACHE_URL), ("11000", "redis_queue", QUEUE_URL)):
			self.calls.unlink(missing_ok=True)
			result = self.run_script("redis", STUB_REDIS_DOWN=down)
			self.assertEqual(result.returncode, 1, down)
			self.assertIn(
				f"bench_update.sh: {key} at {url} did not answer: ConnectionError: Error 111", result.stderr
			)
			self.assertIn(
				"bench_update.sh: Redis is not ready, and a migrate started now would stop partway; "
				"nothing was changed. Start Redis (sudo systemctl start frappe-bench starts both instances), "
				"then run the same command again",
				result.stderr,
			)
			self.assertEqual(result.stdout.count(" answers"), 1)
			self.assertEqual(self.pings(), [CACHE_URL, QUEUE_URL])

	def test_the_addresses_are_the_ones_frappe_uses(self):
		"""The environment first, then the bench's common config, then frappe's defaults."""
		self.write_config(redis_cache="redis://cache.test:1", redis_queue="redis://queue.test:2")
		self.assertEqual(self.run_script("redis").returncode, 0)
		self.assertEqual(self.pings(), ["redis://cache.test:1", "redis://queue.test:2"])
		self.calls.unlink()
		env = {
			"FRAPPE_REDIS_CACHE": "redis://env-cache.test:3",
			"FRAPPE_REDIS_QUEUE": "redis://env-queue.test:4",
		}
		self.assertEqual(self.run_script("redis", **env).returncode, 0)
		self.assertEqual(self.pings(), ["redis://env-cache.test:3", "redis://env-queue.test:4"])
		self.calls.unlink()
		self.write_config()
		self.assertEqual(self.run_script("redis").returncode, 0)
		self.assertEqual(self.pings(), ["redis://127.0.0.1:13311", "redis://127.0.0.1:11311"])

	def test_a_password_in_the_address_is_never_printed(self):
		secret = "not-a-real-password-0001"
		self.write_config(redis_cache=f"redis://user:{secret}@127.0.0.1:13000/2", redis_queue=QUEUE_URL)
		for env in ({}, {"STUB_REDIS_DOWN": "13000"}, {"STUB_REDIS_REFUSE": "13000"}):
			result = self.run_script("redis", **env)
			self.assertNotIn(secret, result.stdout + result.stderr, env)
			self.assertIn("redis_cache at redis://127.0.0.1:13000", result.stdout + result.stderr, env)
		# The stub's refusal message carried the whole address, as a client's might.
		down = self.run_script("redis", STUB_REDIS_DOWN="13000")
		self.assertIn(
			"did not answer: ConnectionError: Error 111 connecting to redis://user:***@127.0.0.1", down.stderr
		)

	def test_a_cache_that_refuses_the_sign_in_is_not_ready(self):
		result = self.run_script("redis", STUB_REDIS_REFUSE="13000")
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"redis_cache at {CACHE_URL} refused the sign-in: AuthenticationError", result.stderr)
		self.assertIn("Redis is not ready", result.stderr)

	def test_a_queue_that_asks_for_a_sign_in_is_up(self):
		result = self.run_script("redis", STUB_REDIS_REFUSE="11000")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn(
			f"redis_queue at {QUEUE_URL} answers (it asks for a sign-in, which this check does not send)",
			result.stdout,
		)

	def test_an_instance_behind_sentinel_is_said_to_be_unchecked(self):
		self.write_config(redis_cache=CACHE_URL, redis_cache_sentinel_enabled=1, redis_queue=QUEUE_URL)
		result = self.run_script("redis", STUB_REDIS_DOWN="13000")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("redis_cache is reached through Redis Sentinel; not checked here", result.stdout)
		self.assertEqual(self.pings(), [QUEUE_URL])

	def test_an_address_that_is_not_a_url_fails(self):
		self.write_config(redis_cache=13000, redis_queue="http://127.0.0.1:11000")
		result = self.run_script("redis")
		self.assertEqual(result.returncode, 1)
		self.assertIn(f"redis_cache in {self.common_config} is not a URL", result.stderr)
		self.assertIn("redis_queue at http://127.0.0.1:11000 did not answer: ValueError", result.stderr)
		self.assertEqual(self.pings(), [])

	def test_a_check_that_cannot_run_fails_without_telling_anyone_to_start_redis(self):
		self.common_config.write_text("not json")
		unreadable = self.run_script("redis")
		self.common_config.unlink()
		missing = self.run_script("redis")
		for result, reason in ((unreadable, "JSONDecodeError"), (missing, "FileNotFoundError")):
			self.assertEqual(result.returncode, 1, reason)
			self.assertIn(f"could not check Redis: {reason}", result.stderr)
			self.assertIn(
				"Redis could not be checked (the reason is above); nothing was changed", result.stderr
			)
			self.assertNotIn("Start Redis", result.stderr)
		self.write_config(redis_cache=CACHE_URL, redis_queue=QUEUE_URL)
		self.python.unlink()
		result = self.run_script("redis")
		self.assertEqual(result.returncode, 1)
		self.assertIn(
			"cannot check Redis: the bench has no env/bin/python; nothing was changed", result.stderr
		)
		self.assertEqual(self.call_log(), [])

	def test_it_needs_no_flock(self):
		tools = self.tmp / "tools"
		tools.mkdir()
		for tool in ("bash", "basename", "dirname", "id", "env"):
			(tools / tool).symlink_to(shutil.which(tool))
		result = self.run_script("redis", PATH=f"{self.stubs}{os.pathsep}{tools}")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.pings(), [CACHE_URL, QUEUE_URL])


class _FakeRedis(threading.Thread):
	"""A socket server that speaks enough of the Redis protocol for a client to connect and
	ping: +PONG to PING, the server's description to HELLO (newer clients open with it, to
	choose the protocol version) and +OK to anything else, or one fixed error to every command."""

	def __init__(self, error=None):
		super().__init__(daemon=True)
		self.error = error
		self.listener = socket.socket()
		self.listener.bind(("127.0.0.1", 0))
		self.listener.listen()
		self.port = self.listener.getsockname()[1]
		self.commands = []

	def run(self):
		while True:
			try:
				conn, _ = self.listener.accept()
			except OSError:
				return
			threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

	@staticmethod
	def take_command(buffer):
		"""(words, rest) for one whole command at the head of the buffer, else (None, buffer)."""
		head, sep, rest = buffer.partition(b"\r\n")
		if not sep:
			return None, buffer
		words = []
		for _ in range(int(head[1:])):
			size, sep, rest = rest.partition(b"\r\n")
			if not sep or len(rest) < int(size[1:]) + 2:
				return None, buffer
			words.append(rest[: int(size[1:])])
			rest = rest[int(size[1:]) + 2 :]
		return words, rest

	@staticmethod
	def hello(words):
		"""The reply to HELLO [version]: seven fields, as a map in protocol 3 and a flat list in 2."""
		version = words[1] if len(words) > 1 else b"2"
		head = b"%7" if version == b"3" else b"*14"
		fields = (
			b"$6\r\nserver\r\n$5\r\nredis\r\n",
			b"$7\r\nversion\r\n$5\r\n7.0.0\r\n",
			b"$5\r\nproto\r\n:" + version + b"\r\n",
			b"$2\r\nid\r\n:1\r\n",
			b"$4\r\nmode\r\n$10\r\nstandalone\r\n",
			b"$4\r\nrole\r\n$6\r\nmaster\r\n",
			b"$7\r\nmodules\r\n*0\r\n",
		)
		return head + b"\r\n" + b"".join(fields)

	def serve(self, conn):
		buffer = b""
		with conn:
			while True:
				try:
					data = conn.recv(4096)
				except OSError:
					return
				if not data:
					return
				buffer += data
				while buffer:
					words, buffer = self.take_command(buffer)
					if words is None:
						break
					command = words[0].upper()
					self.commands.append(command)
					if self.error:
						conn.sendall(b"-" + self.error + b"\r\n")
					elif command == b"HELLO":
						conn.sendall(self.hello(words))
					else:
						conn.sendall(b"+PONG\r\n" if command == b"PING" else b"+OK\r\n")

	def stop(self):
		self.listener.close()


class RedisCheckRealClientTests(_ScratchBench):
	"""The same check with the real Redis client, against sockets: what the stub cannot show is
	which error the client raises for an instance that is down, and for one that wants a
	sign-in."""

	#: What STUB_REDIS_REAL is set to: "1" for the interpreter's own client.
	REAL = "1"

	def setUp(self):
		super().setUp()
		_tool_or_skip(self, importlib.util.find_spec("redis"), "the redis Python client")

	def server(self, error=None):
		fake = _FakeRedis(error)
		fake.start()
		self.addCleanup(fake.stop)
		return fake

	def closed_port(self):
		with socket.socket() as probe:
			probe.bind(("127.0.0.1", 0))
			return probe.getsockname()[1]

	def run_real(self, cache_port, queue_port):
		self.write_config(
			redis_cache=f"redis://127.0.0.1:{cache_port}", redis_queue=f"redis://127.0.0.1:{queue_port}/1"
		)
		return self.run_script("redis", STUB_REDIS_REAL=self.REAL)

	def test_two_instances_that_answer(self):
		cache, queue = self.server(), self.server()
		result = self.run_real(cache.port, queue.port)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(result.stdout.count(" answers\n"), 2)
		self.assertIn(b"PING", cache.commands)
		self.assertIn(b"PING", queue.commands)
		self.assertEqual(self.call_log(), [])

	def test_one_that_is_down(self):
		cache = self.server()
		for ports, key in (
			((self.closed_port(), cache.port), "redis_cache"),
			((cache.port, self.closed_port()), "redis_queue"),
		):
			result = self.run_real(*ports)
			self.assertEqual(result.returncode, 1, key)
			self.assertRegex(
				result.stderr, rf"{key} at redis://127\.0\.0\.1:\d+ did not answer: ConnectionError"
			)
			self.assertIn("Redis is not ready", result.stderr)

	def test_one_that_wants_a_sign_in(self):
		plain, locked = self.server(), self.server(b"NOAUTH Authentication required.")
		cache_locked = self.run_real(locked.port, plain.port)
		self.assertEqual(cache_locked.returncode, 1)
		self.assertRegex(cache_locked.stderr, r"redis_cache at \S+ refused the sign-in: AuthenticationError")
		queue_locked = self.run_real(plain.port, locked.port)
		self.assertEqual(queue_locked.returncode, 0, queue_locked.stderr)
		self.assertIn("answers (it asks for a sign-in, which this check does not send)", queue_locked.stdout)


class RedisCheckFrappePinTests(RedisCheckRealClientTests):
	"""The same again with the client frappe pins, which is the one the check runs with on a
	bench. CI installs it into a directory of its own (REDIS_CLIENT_AT_FRAPPE_PIN), because the
	job's other steps need the version they pin."""

	REAL = os.environ.get("REDIS_CLIENT_AT_FRAPPE_PIN", "")

	def setUp(self):
		_ScratchBench.setUp(self)
		_tool_or_skip(
			self,
			self.REAL.startswith("/") and (Path(self.REAL) / "redis").is_dir(),
			"the redis client at frappe's pin, in the directory REDIS_CLIENT_AT_FRAPPE_PIN names",
		)

	def test_it_is_the_series_frappe_pins(self):
		version = subprocess.run(
			[str(self.python), "-c", "import redis; print(redis.__version__)"],
			env=self.script_env(STUB_REDIS_REAL=self.REAL),
			capture_output=True,
			text=True,
			check=True,
		).stdout.strip()
		self.assertTrue(version.startswith(FRAPPE_REDIS_SERIES), version)


class UpstreamTests(_ScratchBench):
	def git(self, cwd, *args):
		return subprocess.run(
			[
				"git",
				"-c",
				"user.name=Test",
				"-c",
				"user.email=test@example.invalid",
				"-c",
				"commit.gpgsign=false",
				"-c",
				"tag.gpgsign=false",
				"-c",
				"init.defaultBranch=version-16",
				*args,
			],
			cwd=cwd,
			check=True,
			capture_output=True,
			text=True,
			env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.tmp)},
		).stdout.strip()

	def setUp(self):
		super().setUp()
		shutil.rmtree(self.bench / "apps" / "frappe")
		self.old, self.new = {}, {}
		for app, annotated in (("frappe", False), ("erpnext", True)):
			src = self.tmp / "remotes" / app
			src.mkdir(parents=True)
			self.git(src, "init", "-q")
			(src / "version.txt").write_text("16.1.0\n")
			(src / app).mkdir()
			(src / app / "__init__.py").write_text('__version__ = "16.1.0"\n')
			self.git(src, "add", "version.txt", app)
			self.git(src, "commit", "-q", "-m", "16.1.0")
			self.git(src, *(["tag", "-a", "-m", "v16.1.0"] if annotated else ["tag"]), "v16.1.0")
			self.git(self.bench / "apps", "clone", "-q", "-o", "upstream", str(src), app)
			(src / "version.txt").write_text("16.2.0\n")
			(src / app / "__init__.py").write_text('__version__ = "16.2.0"\n')
			self.git(src, "commit", "-q", "-am", "16.2.0")
			self.git(src, *(["tag", "-a", "-m", "v16.2.0"] if annotated else ["tag"]), "v16.2.0")
			# The branch head: past the release, and still declaring its version.
			(src / "version.txt").write_text("16.3.0-dev\n")
			self.git(src, "commit", "-q", "-am", "branch head")
			self.old[app] = self.git(self.bench / "apps" / app, "rev-parse", "HEAD")
			self.new[app] = self.git(src, "rev-parse", "v16.2.0^{commit}")

	def head(self, app):
		return self.git(self.bench / "apps" / app, "rev-parse", "HEAD")

	def assertUntouched(self):
		self.assertEqual(self.call_log(), [])
		for app in ("frappe", "erpnext"):
			self.assertEqual(self.head(app), self.old[app])
		self.assertEqual(self.runs(), [])

	def test_it_refuses_without_both_tags(self):
		for args in ((), ("v16.2.0",)):
			result = self.run_script("upstream", *args)
			self.assertEqual(result.returncode, 2, args)
			self.assertIn("usage:", result.stderr)
		self.assertUntouched()

	def test_it_refuses_a_branch_name_or_anything_but_a_release_tag(self):
		for args in (
			("version-16", "v16.2.0"),
			("v16.2.0", "version-16"),
			("v16.2.0", "develop"),
			("HEAD", "v16.2.0"),
			("v16.2", "v16.2.0"),
			("v15.0.0", "v16.2.0"),
			("16.2.0", "v16.2.0"),
			("v16.2.0-beta.1", "v16.2.0"),
			("v16.2.0\n", "v16.2.0"),
			("", "v16.2.0"),
		):
			result = self.run_script("upstream", *args)
			self.assertEqual(result.returncode, 1, args)
			self.assertIn("is not a release tag", result.stderr, args)
		self.assertUntouched()
		# ...and nothing was even fetched.
		self.assertEqual(self.git(self.bench / "apps" / "frappe", "tag", "--list", "v16.2.0"), "")

	def test_a_tag_that_does_not_exist_stops_before_the_backup(self):
		result = self.run_script("upstream", "v16.9.0", "v16.2.0")
		self.assertEqual(result.returncode, 1)
		self.assertIn("could not fetch the tag v16.9.0 of frappe", result.stderr)
		self.assertUntouched()

	def test_local_changes_stop_it_before_anything_changes(self):
		(self.bench / "apps" / "erpnext" / "version.txt").write_text("edited\n")
		result = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(result.returncode, 1)
		self.assertIn("apps/erpnext has changes to tracked files", result.stderr)
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), [])
		self.assertFalse((self.bench / "upstream-auto" / "upstream-state").exists(), "nothing started")

	def test_the_generated_lockfile_neither_blocks_an_update_nor_outlives_it(self):
		"""erpnext v16.61.0 tracks islands/yarn.lock and every `bench build` rewrites it (review of
		#1531, 2026-12-01). It must not count as a local change, and the checkout must not trip
		over it; any other tracked change is still refused (the test above)."""
		erpnext = self.bench / "apps" / "erpnext"
		(erpnext / "islands").mkdir()
		(erpnext / "islands" / "yarn.lock").write_text("v1\n")
		self.git(erpnext, "add", "islands/yarn.lock")
		self.git(erpnext, "commit", "-q", "-m", "a tracked lockfile")
		(erpnext / "islands" / "yarn.lock").write_text("rewritten by bench build\n")
		result = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("put apps/erpnext/islands/yarn.lock back to its committed copy", result.stdout)
		self.assertEqual(self.head("erpnext"), self.new["erpnext"])
		self.assertEqual(self.git(erpnext, "status", "--porcelain", "--untracked-files=no"), "")

	def test_it_backs_up_then_checks_out_exactly_the_tags_then_runs_bench(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.head("frappe"), self.new["frappe"])
		self.assertEqual(self.head("erpnext"), self.new["erpnext"])
		(run,) = self.runs()
		checked = [f"redis-ping {url} connect=5 read=5" for url in (CACHE_URL, QUEUE_URL)]
		self.assertEqual(
			self.call_log(),
			[
				*checked,
				f"--site all backup --backup-path {self.root / (PARTIAL_PREFIX + run)} --ignore-backup-conf",
				f"frappe-head-at-backup {self.old['frappe']}",
				"setup requirements",
				*checked,
				"--site all migrate",
				"build",
			],
		)
		self.assertIn("restart the bench now: sudo systemctl restart frappe-bench", result.stdout)
		# The automatic update reads where this got to (v1.868.0): finished, with the pair.
		mark = (self.bench / "upstream-auto" / "upstream-state").read_text().split()
		self.assertEqual(mark[:3], ["finished", "v16.2.0", "v16.2.0"])
		self.assertRegex(mark[3], RUN_RE)

	def test_the_lock_covers_the_backup_only(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_LOCK=str(self.lock))
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(
			self.bench_calls()[2:],
			["setup requirements", "lock-free", "--site all migrate", "lock-free", "build", "lock-free"],
		)

	def test_redis_down_stops_it_before_the_backup(self):
		for down in ("13000", "11000"):
			self.calls.unlink(missing_ok=True)
			result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_REDIS_DOWN=down)
			self.assertEqual(result.returncode, 1, down)
			self.assertIn(
				"Redis is not ready, and a migrate started now would stop partway; nothing was changed. "
				"Start Redis",
				result.stderr,
			)
			self.assertNotIn("UPSTREAM UPDATE FAILED", result.stderr)
			# Both were asked, and nothing else ran: no backup, no checkout, no bench command.
			self.assertEqual(self.pings(), [CACHE_URL, QUEUE_URL])
			self.assertEqual(self.bench_calls(), [])
			self.assertEqual(self.runs(), [])
			for app in ("frappe", "erpnext"):
				self.assertEqual(self.head(app), self.old[app])

	def test_redis_going_down_after_the_switch_stops_it_before_the_migrate(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_REDIS_DOWN_FROM="3")
		self.assertEqual(result.returncode, 1)
		(run,) = self.runs()
		self.assertEqual(
			self.bench_calls(),
			[
				f"--site all backup --backup-path {self.root / (PARTIAL_PREFIX + run)} --ignore-backup-conf",
				f"frappe-head-at-backup {self.old['frappe']}",
				"setup requirements",
			],
		)
		self.assertEqual(self.pings(), [CACHE_URL, QUEUE_URL, CACHE_URL, QUEUE_URL])
		self.assertIn("the code was switched but nothing was migrated. Start Redis", result.stderr)
		self.assertIn("then run the same command again", result.stderr)
		self.assertIn("UPSTREAM UPDATE FAILED", result.stderr)
		self.assertIn(str(self.root / run), result.stderr)
		self.assertIn(f"frappe was at commit {self.old['frappe']}", result.stderr)
		for app in ("frappe", "erpnext"):
			self.assertEqual(self.head(app), self.new[app])
		# The same command again, with Redis back, finishes the update (a second later: a run's
		# directory is named to the second).
		self.calls.unlink()
		time.sleep(1.1)
		again = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(again.returncode, 0, again.stderr)
		self.assertEqual(self.bench_calls()[-2:], ["--site all migrate", "build"])

	def test_what_an_update_writes_can_be_read_by_other_users(self):
		"""nginx serves the built assets and each app's public files from disk as another
		user. Whatever mask the caller has, the checkout, the installs, the migrate and the
		build write 0644 files in 0755 directories; the backup alone is private."""
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", umask="077", STUB_WRITES="1")
		self.assertEqual(result.returncode, 0, result.stderr)
		assets = self.bench / "sites" / "assets"
		for made in ("made-by-setup-requirements", "made-by---site-all-migrate", "made-by-build"):
			self.assertEqual(self.mode(assets / made), 0o755, made)
			self.assertEqual(self.mode(assets / made / "file"), 0o644, made)
		for app in ("frappe", "erpnext"):
			# Both files differ between the two releases, so the checkout wrote them anew.
			self.assertEqual(self.mode(self.bench / "apps" / app / "version.txt"), 0o644, app)
			self.assertEqual(self.mode(self.bench / "apps" / app / app / "__init__.py"), 0o644, app)
		(run,) = self.runs()
		self.assertEqual(self.mode(self.root), 0o700)
		self.assertEqual(self.mode(self.root / run), 0o700)
		for path in (self.root / run).iterdir():
			self.assertEqual(self.mode(path), 0o600, path.name)

	def test_one_run_at_a_time_from_the_first_check_to_the_end(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_RUN_LOCK=str(self.run_lock))
		self.assertEqual(result.returncode, 0, result.stderr)
		calls = self.bench_calls()
		self.assertEqual(
			[
				calls[i + 1]
				for i, call in enumerate(calls)
				if call in ("setup requirements", "--site all migrate", "build")
			],
			["run-lock-held"] * 3,
		)
		backup = next(i for i, call in enumerate(calls) if call.startswith("--site all backup "))
		self.assertEqual(calls[backup + 1], "run-lock-held")
		self.assertTrue(self.lock_is_free(self.run_lock))

	def test_it_waits_for_a_deploy_or_another_update_and_gives_up_with_nothing_changed(self):
		handle = self.hold_lock(self.run_lock)
		for wait in ("1", "0"):
			result = self.run_script("upstream", "v16.2.0", "v16.2.0", PRE_MIGRATE_LOCK_WAIT_S=wait)
			self.assertEqual(result.returncode, 1, wait)
			self.assertIn(
				f"a deploy or another update still held {self.run_lock} after {wait}s "
				"(PRE_MIGRATE_LOCK_WAIT_S); nothing was changed",
				result.stderr,
			)
		self.assertUntouched()
		# ...not even a tag was fetched.
		self.assertEqual(self.git(self.bench / "apps" / "frappe", "tag", "--list", "v16.2.0"), "")
		proc = self.start_script("upstream", "v16.2.0", "v16.2.0", PRE_MIGRATE_LOCK_WAIT_S="30")
		time.sleep(1)
		self.assertIsNone(proc.poll())
		handle.close()
		out, err = proc.communicate(timeout=60)
		self.assertEqual(proc.returncode, 0, err)
		self.assertIn("a deploy or another update is running; waiting up to 30s", out)
		self.assertEqual(self.head("frappe"), self.new["frappe"])

	def test_a_process_the_update_leaves_running_keeps_neither_lock(self):
		"""Nothing the script starts is handed a lock: a process that a hook, or git's
		background gc, leaves behind would otherwise hold it after the script has ended."""
		pid_file = self.tmp / "child.pid"
		result = self.run_script(
			"upstream",
			"v16.2.0",
			"v16.2.0",
			STUB_LEAVE_CHILD="--site all migrate",
			STUB_CHILD_PID=str(pid_file),
		)
		pid = int(pid_file.read_text())
		self.addCleanup(lambda: subprocess.run(["kill", str(pid)], capture_output=True))
		self.assertEqual(result.returncode, 0, result.stderr)
		os.kill(pid, 0)  # the leftover process is still running
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free())

	def test_it_refuses_a_tag_lower_than_what_is_installed(self):
		"""The script installs exactly what it is given, so an old command pasted again would
		take an app back. Either app being lower is enough, and nothing is touched."""
		self.assertEqual(self.run_script("upstream", "v16.2.0", "v16.2.0").returncode, 0)
		self.calls.unlink()
		for args, app in (
			(("v16.1.0", "v16.2.0"), "frappe"),
			(("v16.2.0", "v16.1.0"), "erpnext"),
			(("v16.1.0", "v16.1.0"), "frappe"),
		):
			result = self.run_script("upstream", *args)
			self.assertEqual(result.returncode, 1, args)
			self.assertIn(
				f"v16.1.0 is lower than the {app} that is installed (16.2.0); nothing was changed",
				result.stderr,
			)
			self.assertIn("set ALLOW_DOWNGRADE=1 to go back on purpose", result.stderr)
			self.assertNotIn("UPSTREAM UPDATE FAILED", result.stderr)
		self.assertEqual(self.call_log(), [])
		self.assertEqual(len(self.runs()), 1)
		for app in ("frappe", "erpnext"):
			self.assertEqual(self.head(app), self.new[app])

	def test_a_person_can_go_back_on_purpose(self):
		self.assertEqual(self.run_script("upstream", "v16.2.0", "v16.2.0").returncode, 0)
		time.sleep(1.1)  # a run's directory is named to the second
		result = self.run_script("upstream", "v16.1.0", "v16.1.0", ALLOW_DOWNGRADE="1")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("ALLOW_DOWNGRADE=1: frappe is not checked for a downgrade", result.stdout)
		for app in ("frappe", "erpnext"):
			self.assertEqual(self.head(app), self.old[app])
		self.assertEqual(len(self.runs()), 2)

	def test_versions_are_compared_as_versions_not_as_text(self):
		"""16.10.0 is higher than 16.9.0, though it sorts lower as text."""
		for app in ("frappe", "erpnext"):
			src = self.tmp / "remotes" / app
			for version in ("16.9.0", "16.10.0"):
				(src / app / "__init__.py").write_text(f'__version__ = "{version}"\n')
				self.git(src, "commit", "-q", "-am", version)
				self.git(src, "tag", f"v{version}")
		self.assertEqual(self.run_script("upstream", "v16.9.0", "v16.9.0").returncode, 0)
		time.sleep(1.1)
		up = self.run_script("upstream", "v16.10.0", "v16.10.0")
		self.assertEqual(up.returncode, 0, up.stderr)
		down = self.run_script("upstream", "v16.9.0", "v16.9.0")
		self.assertEqual(down.returncode, 1)
		self.assertIn("v16.9.0 is lower than the frappe that is installed (16.10.0)", down.stderr)

	def test_a_version_it_cannot_read_is_not_waved_through(self):
		app_dir = self.bench / "apps" / "frappe"
		(app_dir / "frappe" / "__init__.py").write_text("# no version here\n")
		self.git(app_dir, "commit", "-q", "-am", "no version")
		self.old["frappe"] = self.head("frappe")
		result = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(result.returncode, 1)
		self.assertIn(
			"could not read the version of frappe that is installed (apps/frappe/frappe/__init__.py), "
			"so a downgrade cannot be ruled out; nothing was changed",
			result.stderr,
		)
		self.assertUntouched()
		allowed = self.run_script("upstream", "v16.2.0", "v16.2.0", ALLOW_DOWNGRADE="1")
		self.assertEqual(allowed.returncode, 0, allowed.stderr)
		self.assertEqual(self.head("frappe"), self.new["frappe"])

	def test_the_same_version_at_another_commit_is_said_not_refused(self):
		"""A bench on the branch head declares the last release's version while holding
		commits the tag does not. The version check cannot see that, so the run says it."""
		for app in ("frappe", "erpnext"):
			app_dir = self.bench / "apps" / app
			self.git(app_dir, "fetch", "-q", "upstream", "version-16")
			self.git(app_dir, "checkout", "-q", "--detach", "FETCH_HEAD")
		result = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(result.returncode, 0, result.stderr)
		for app in ("frappe", "erpnext"):
			self.assertRegex(
				result.stdout,
				rf"note: {app} declares 16\.2\.0, the same version as v16\.2\.0, but is at another commit "
				r"\([0-9a-f]+\); the checkout moves it to the tag",
			)
			self.assertEqual(self.head(app), self.new[app])
		# The same command again is the same commit: nothing to say.
		time.sleep(1.1)
		again = self.run_script("upstream", "v16.2.0", "v16.2.0")
		self.assertEqual(again.returncode, 0, again.stderr)
		self.assertNotIn("note:", again.stdout)

	def test_a_failed_backup_switches_nothing(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_BACKUP="fail")
		self.assertEqual(result.returncode, 1)
		self.assertIn("PRE-MIGRATE BACKUP FAILED", result.stderr)
		for app in ("frappe", "erpnext"):
			self.assertEqual(self.head(app), self.old[app])
		self.assertNotIn("setup requirements", self.call_log())

	def test_a_failure_after_the_switch_says_where_the_backup_is(self):
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_FAIL="--site all migrate")
		self.assertEqual(result.returncode, 1)
		(run,) = self.runs()
		self.assertIn("UPSTREAM UPDATE FAILED", result.stderr)
		self.assertIn(str(self.root / run), result.stderr)
		self.assertIn(f"frappe was at commit {self.old['frappe']}", result.stderr)
		self.assertNotIn("build", self.call_log())
		# Switched and never finished: the mark says so, for the automatic update's next run, with
		# the way back: the commits it started from and the backup taken before it.
		mark = (self.bench / "upstream-auto" / "upstream-state").read_text().split()
		self.assertEqual(mark[:3], ["started", "v16.2.0", "v16.2.0"])
		self.assertEqual(mark[4:], [self.old["frappe"], self.old["erpnext"], run])

	def test_a_run_again_over_an_unfinished_update_keeps_its_first_way_back(self):
		# Review 3 of #1541: each run takes a backup and prunes to KEEP, and a re-run's own
		# "before" is the half-finished state. The first attempt's commits and backup must stay.
		mark_file = self.bench / "upstream-auto" / "upstream-state"
		self.assertEqual(self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_FAIL="--site all migrate").returncode, 1)
		(first,) = self.runs()
		time.sleep(1.1)  # the next backup's directory is named to the second
		result = self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_FAIL="--site all migrate")
		self.assertEqual(result.returncode, 1)
		self.assertIn("keeping its first attempt's commits and backup", result.stdout)
		mark = mark_file.read_text().split()
		self.assertEqual(mark[4:], [self.old["frappe"], self.old["erpnext"], first])
		# Its failure prints the first attempt's way back, never its own (re-review of #1541).
		second = [r for r in self.runs() if r != first][-1]
		self.assertIn(f"the database backup taken before the first attempt's switch is in {self.root / first}", result.stderr)
		self.assertIn(f"frappe was at commit {self.old['frappe']} and erpnext at commit {self.old['erpnext']} before the first attempt", result.stderr)
		self.assertIn(f"this run's own backup, {self.root / second}, was taken during the re-run", result.stderr)
		self.assertNotIn("the database backup taken before the switch is in", result.stderr)
		self.assertNotIn("before this run", result.stderr)
		# Restored onto the commits it started from: a fresh start marks its own.
		for app in ("frappe", "erpnext"):
			self.git(self.bench / "apps" / app, "checkout", "-q", "--detach", self.old[app])
		time.sleep(1.1)
		self.assertEqual(self.run_script("upstream", "v16.2.0", "v16.2.0", STUB_FAIL="--site all migrate").returncode, 1)
		mark = mark_file.read_text().split()
		self.assertEqual(mark[4:6], [self.old["frappe"], self.old["erpnext"]])
		self.assertEqual(mark[6], self.runs()[-1])


#: `sudo` as the deploy's remote command uses it: `-n` and `-u <user>` are dropped and, like the
#: real one, it hands the command none of the caller's descriptors above 2. `-l <command>` (the
#: bench-run branch asking whether a root shell is still allowed) answers no, or STUB_SUDO_LIST.
STUB_SUDO = r"""#!/usr/bin/env bash
while :; do
	case "${1:-}" in
	-n) shift ;;
	-u) shift 2 ;;
	-l) exit "${STUB_SUDO_LIST:-1}" ;;
	*) break ;;
	esac
done
exec "$@" 9>&-
"""

#: A stand-in for a command of the chain (git on the app's checkout, redis-cli, systemctl): one
#: line in the call log, with which of the two locks is held at that moment.
STUB_CHAIN_TOOL = r"""#!/usr/bin/env bash
name=$(basename "$0")
if [ "$name" = git ] && [ "${1:-}" != ls-remote ] && [[ "$*" != *apps/erpnext_enhancements* ]]; then exit 1; fi
state() { if flock -n "$1" true 2>/dev/null; then echo free; else echo held; fi; }
printf '%s %s [bench lock %s, deploy user lock %s]\n' \
	"$name" "$*" "$(state "$STUB_RUN_LOCK")" "$(state "$STUB_OUTER_LOCK")" >> "$STUB_CALLS"
# A prod build's check on the VM asks GitHub for main's tip: STUB_MAIN_TIP here, or nothing at all
# (as when GitHub cannot be read) when that is blank. Since v1.880.0 the repository is private to
# it, too: no tip without the read token the build sent, as the header the deploy file builds.
if [ "$name" = git ] && [ "$1" = ls-remote ] && [ -n "${STUB_MAIN_TIP:-}" ] &&
	[ "${GIT_CONFIG_VALUE_0:-}" = "${STUB_AUTH:-}" ]; then
	printf '%s\trefs/heads/main\n' "$STUB_MAIN_TIP"
fi
# The commit the app's checkout is at, for bench_update.sh state's app_commit (the third check).
if [ "$name" = git ] && [[ "$*" == *"rev-parse HEAD"* ]]; then
	[ -z "${STUB_APP_HEAD:-}" ] || printf '%s\n' "$STUB_APP_HEAD"
	exit 0
fi
# bench-run 2 asks what the fetch brought (FETCH_HEAD): main's tip, unless STUB_FETCHED says a newer
# commit merged after the VM's check (or, blank, that it cannot be read: rev-parse --verify fails).
if [ "$name" = git ] && [ "${3:-}" = rev-parse ] && [[ "$*" == *FETCH_HEAD* ]]; then
	fetched=${STUB_FETCHED-${STUB_MAIN_TIP:-}}
	[ -n "$fetched" ] || exit 1
	printf '%s\n' "$fetched"
fi
# bench_update.sh's `deploy <commit>` asks whether the commit is in the checkout.
if [ "$name" = git ] && [ "${3:-}" = cat-file ] && [ -n "${STUB_NO_COMMIT:-}" ]; then exit 128; fi
exit 0
"""


class DeployChainRunTests(_ScratchBench):
	"""The deploy's remote command, run for real: the text the VM's shell receives, with the
	bench's path pointed at a scratch bench, the real script in it, and stand-ins for sudo,
	git, bench, redis-cli and systemctl. It is the only place the two locks are exercised as
	the build file writes them."""

	BOTH = "[bench lock held, deploy user lock held]"
	RESTART = "systemctl restart frappe-bench [bench lock free, deploy user lock held]"
	#: Whether the remote command finds bench-run, and so can read back the commit it deployed.
	HAS_BENCH_RUN = False

	def setUp(self):
		super().setUp()
		for name, text in (
			("sudo", STUB_SUDO),
			("git", STUB_CHAIN_TOOL),
			("redis-cli", STUB_CHAIN_TOOL),
			("systemctl", STUB_CHAIN_TOOL),
		):
			stub = self.stubs / name
			stub.write_text(text)
			stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
		infra = self.bench / "apps" / "erpnext_enhancements" / "infra"
		infra.mkdir(parents=True)
		shutil.copy(SCRIPT, infra / "bench_update.sh")
		self.outer_lock = self.tmp / ".frappe-bench-deploy.lock"
		# What a TEST build sends (no pin), and what a prod build for PIN_SHA sends: with the VM's own
		# check (a VM the probe found on bench-run 1 or none, which is also sent the read token), or
		# without it (bench-run 2, sent nothing).
		self.remote = self.localized(_remote_string(self, _deploy_script()))
		self.checked_remote = self.localized(
			_remote_string(
				self, _deploy_script(), PIN=PIN_SHA, VM_CHECK=PIN_SHA, APP_REPO=APP_REPO_URL
			)
		)
		self.pinned_remote = self.localized(
			_remote_string(self, _deploy_script(), PIN=PIN_SHA, APP_REPO=APP_REPO_URL)
		)

	def localized(self, remote):
		self.assertEqual(remote.count("/home/frappe/frappe-bench "), 1)
		self.assertEqual(remote.count(" -w 900 "), 2)
		# `[ -x ]`, the version check that decides whether to pass the commit, the call, and the
		# post-restart check's own `[ -x ]` and `state`.
		self.assertEqual(remote.count(BENCH_RUN), 5)
		return remote.replace("/home/frappe/frappe-bench ", f"{self.bench} ").replace(
			BENCH_RUN, str(self.bench_run_path())
		)

	def bench_run_path(self):
		"""Where the remote command looks for bench-run: nowhere, here, so the old chain runs."""
		return self.tmp / "no-bench-run"

	def vm_checks_main(self):
		"""Whether the build's probe finds this VM older than bench-run 2 (or without it), so that a
		prod build checks main on the VM itself, with the read token it sends (v1.880.0)."""
		return True

	def run_prod(self, **env):
		"""A prod build for PIN_SHA, as the build runs it on this VM: the remote command and the
		session's input the probe's answer chooses."""
		if self.vm_checks_main():
			return self.run_chain(remote=self.checked_remote, stdin=READ_TOKEN + "\n", **env)
		return self.run_chain(remote=self.pinned_remote, stdin="", **env)

	def one_site(self):
		"""Prod has one site, and bench_update.sh `state`, which the post-restart check asks,
		speaks for exactly one: the others lose their site_config.json."""
		for site in self.SITES[1:]:
			(self.bench / "sites" / site / "site_config.json").unlink()
		return {"STUB_SITES": self.SITES[0]}

	def chain_env(self, **env):
		env.setdefault("STUB_AUTH", _basic_auth(READ_TOKEN))
		return self.script_env(STUB_RUN_LOCK=str(self.run_lock), STUB_OUTER_LOCK=str(self.outer_lock), **env)

	def run_chain(self, wait="900", remote=None, stdin=None, **env):
		"""`stdin` is what the build pipes into the ssh session: a prod build's read token."""
		return subprocess.run(
			["bash", "-c", (remote or self.remote).replace(" -w 900 ", f" -w {wait} ")],
			env=self.chain_env(**env),
			input=stdin,
			capture_output=True,
			text=True,
			timeout=120,
		)

	def test_a_prod_build_for_the_tip_of_main_deploys(self):
		"""The VM's check asks GitHub once, holding the deploy user's lock and not yet the bench's,
		and the deploy then runs exactly as a TEST build's does."""
		result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_APP_HEAD=PIN_SHA, **self.one_site())
		self.assertEqual(result.returncode, 0, result.stderr)
		calls = self.call_log()
		self.assertEqual(
			calls[0],
			f"git ls-remote {APP_REPO_URL} refs/heads/main [bench lock free, deploy user lock held]",
		)
		self.assertTrue([call for call in calls if " reset --hard FETCH_HEAD " in call])
		after = calls[calls.index(self.RESTART) + 1 :]
		self.assertFalse(
			[c for c in after if c.startswith(("redis-cli", "build", "--site all migrate"))], after
		)
		self.assertFalse([c for c in after if " reset " in c or " fetch " in c], after)
		self.assertEqual(len(self.runs()), 1)
		if self.HAS_BENCH_RUN:
			self.assertIn(f"prod now runs {PIN_SHA}, the commit that was approved", result.stderr)
		else:
			self.assertEqual(after, [])
			self.assertIn("WARNING: there is no bench-run on this VM", result.stderr)

	def test_a_prod_build_whose_bench_ends_on_another_commit_fails_loudly_after_the_restart(self):
		"""A commit merged while bench-run waited for the bench's lock is installed; the build must
		say so rather than end green. Where bench-run cannot be asked, it warns instead."""
		result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_APP_HEAD=OTHER_SHA, **self.one_site())
		self.assertIn(self.RESTART, self.call_log())
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free(self.outer_lock))
		if self.HAS_BENCH_RUN:
			self.assertEqual(result.returncode, 4, result.stderr)
			self.assertIn(f"{WRONG_COMMIT} '{OTHER_SHA}', not {PIN_SHA}", result.stderr)
			self.assertNotIn(UNCHECKED_COMMIT, result.stderr)
		else:
			self.assertEqual(result.returncode, 0, result.stderr)
			self.assertIn(f"was not checked against {PIN_SHA}", result.stderr)

	def test_a_prod_build_that_cannot_read_the_commit_it_ended_on_says_so(self):
		"""`state` that names no commit (here, two sites, which it refuses to speak for) is not a wrong
		commit of '': the build says it could not check, and still fails."""
		result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_APP_HEAD=PIN_SHA)
		self.assertIn(self.RESTART, self.call_log())
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free(self.outer_lock))
		if self.HAS_BENCH_RUN:
			self.assertEqual(result.returncode, 4, result.stderr)
			self.assertIn(f"{UNCHECKED_COMMIT}: bench-run state did not say", result.stderr)
			self.assertNotIn(WRONG_COMMIT, result.stderr)
		else:
			self.assertEqual(result.returncode, 0, result.stderr)

	def test_a_prod_build_that_main_has_moved_past_stops_on_the_vm_with_nothing_run(self):
		"""Main moved while the build waited for the deploy user's lock, or GitHub cannot be read:
		the remote shell ends with exit 3 before the fetch, the backup or the restart. The check is
		the one a VM older than bench-run 2 gets; each refusal says which of the two it is."""
		token = READ_TOKEN + "\n"
		asked = [f"git ls-remote {APP_REPO_URL} refs/heads/main [bench lock free, deploy user lock held]"]
		moved, unread = f"main has moved past {PIN_SHA} to {OTHER_SHA}", VM_TIP_UNREAD
		# Main moved; GitHub unreadable; GitHub refusing the token; and no token sent at all, where
		# the check ends before it asks (v1.880.0).
		for stdin, tip, auth, called, said in (
			(token, OTHER_SHA, None, asked, moved),
			(token, "", None, asked, unread),
			(token, PIN_SHA, _basic_auth("another-token"), asked, unread),
			("", PIN_SHA, None, [], unread),
		):
			why = repr((stdin, tip, auth))
			self.calls.unlink(missing_ok=True)
			env = {"STUB_AUTH": auth} if auth else {}
			result = self.run_chain(remote=self.checked_remote, stdin=stdin, STUB_MAIN_TIP=tip, **env)
			self.assertEqual(result.returncode, 3, why)
			self.assertIn(said, result.stderr, why)
			self.assertEqual(PIN_REFUSAL in result.stderr, said == moved, why)
			self.assertEqual(self.call_log(), called, why)
			self.assertEqual(self.runs(), [], why)
			self.assertTrue(self.lock_is_free(self.run_lock), why)
			self.assertTrue(self.lock_is_free(self.outer_lock), why)

	def test_a_test_build_never_asks_github(self):
		result = self.run_chain(STUB_MAIN_TIP=OTHER_SHA)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertFalse([call for call in self.call_log() if "ls-remote" in call])

	def test_a_whole_deploy_holds_both_locks_and_frees_them(self):
		result = self.run_chain()
		self.assertEqual(result.returncode, 0, result.stderr)
		(run,) = self.runs()
		app = "git -C apps/erpnext_enhancements"
		self.assertEqual(
			self.call_log(),
			[
				f"{app} fetch upstream main {self.BOTH}",
				f"{app} checkout FETCH_HEAD -- infra/bench_update.sh {self.BOTH}",
				f"redis-ping {CACHE_URL} connect=5 read=5",
				f"redis-ping {QUEUE_URL} connect=5 read=5",
				f"--site all backup --backup-path {self.root / (PARTIAL_PREFIX + run)} --ignore-backup-conf",
				"run-lock-held",
				"frappe-head-at-backup none",
				f"{app} reset --hard FETCH_HEAD {self.BOTH}",
				"--site all migrate",
				"run-lock-held",
				"build",
				"run-lock-held",
				f"redis-cli -p 13000 FLUSHDB {self.BOTH}",
				f"redis-cli -p 11000 FLUSHDB {self.BOTH}",
				# The restart: the frappe user's shell has ended, the deploy user's has not.
				self.RESTART,
			],
		)
		self.assertEqual(result.stdout.count("flock: getting lock took"), 2)
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free(self.outer_lock))

	def test_a_deploy_waits_for_the_run_that_holds_either_lock_then_stops_with_nothing_run(self):
		for lock in (self.run_lock, self.outer_lock):
			handle = self.hold_lock(lock)
			result = self.run_chain(wait="1")
			handle.close()
			self.assertNotEqual(result.returncode, 0, lock.name)
			self.assertIn("flock: timeout while waiting to get lock", result.stderr, lock.name)
			self.assertEqual(self.call_log(), [], lock.name)
			self.assertEqual(self.runs(), [])

	def test_a_deploy_goes_ahead_once_the_other_run_ends(self):
		handle = self.hold_lock(self.run_lock)
		proc = subprocess.Popen(
			["bash", "-c", self.remote.replace(" -w 900 ", " -w 30 ")],
			env=self.chain_env(),
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
		)
		self.addCleanup(proc.kill)
		time.sleep(1)
		self.assertIsNone(proc.poll())
		self.assertEqual(self.call_log(), [])
		handle.close()
		_, err = proc.communicate(timeout=60)
		self.assertEqual(proc.returncode, 0, err)
		self.assertEqual(self.call_log()[-1], self.RESTART)

	def test_a_process_a_command_leaves_running_keeps_neither_lock(self):
		pid_file = self.tmp / "child.pid"
		result = self.run_chain(STUB_LEAVE_CHILD="--site all migrate", STUB_CHILD_PID=str(pid_file))
		pid = int(pid_file.read_text())
		self.addCleanup(lambda: subprocess.run(["kill", str(pid)], capture_output=True))
		self.assertEqual(result.returncode, 0, result.stderr)
		os.kill(pid, 0)  # the leftover process is still running
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free(self.outer_lock))

	def test_a_failed_step_stops_the_chain_and_frees_both_locks(self):
		for env, last in (
			({"STUB_REDIS_DOWN": "13000"}, f"redis-ping {QUEUE_URL} connect=5 read=5"),
			({"STUB_BACKUP": "fail"}, "frappe-head-at-backup none"),
			({"STUB_FAIL": "--site all migrate"}, "run-lock-held"),
		):
			self.calls.unlink(missing_ok=True)
			result = self.run_chain(**env)
			self.assertNotEqual(result.returncode, 0, env)
			calls = self.call_log()
			self.assertEqual(calls[-1], last, env)
			later = ("systemctl", "redis-cli", "build")
			self.assertFalse([call for call in calls if call.startswith(later)], env)
			if "STUB_FAIL" not in env:
				self.assertFalse([call for call in calls if " reset --hard " in call], env)
			self.assertTrue(self.lock_is_free(self.run_lock))
			self.assertTrue(self.lock_is_free(self.outer_lock))


BENCH_RUN_SRC = INFRA / "configs" / "deploy_sudo" / "bench-run"


def _bench_run_version():
	return re.search(
		r"^readonly BENCH_RUN_VERSION=(\d+)$", BENCH_RUN_SRC.read_text(encoding="utf-8"), re.M
	).group(1)


class DeployThroughBenchRunTests(DeployChainRunTests):
	"""Every test above again, on a VM where bench-run is installed (v1.871.0): the remote command
	finds it and runs `bench-run deploy`, which takes the bench's lock, fetches, checks the script
	out and hands the lock to bench_update.sh's `deploy`. The calls, their order, which lock is held
	at each, and what a failure stops must all be the old chain's. bench-run here is the real file,
	with its bench, home, account and lock wait pointed at the scratch bench and this user.

	A prod build on bench-run 2 (v1.878.0) passes its commit, and the deploy is then exactly that
	commit: the tests below the inherited ones take that path, the race it closes (a commit merged
	after the VM's own check), a VM still on version 1, and every argument bench-run refuses."""

	#: The BENCH_RUN_VERSION the scratch bench-run declares; None leaves the file's own.
	installed_version = None

	HAS_BENCH_RUN = True

	def bench_run_path(self):
		return self.tmp / "bench-run"

	def write_bench_run(self, wait="900"):
		import pwd

		text = BENCH_RUN_SRC.read_text(encoding="utf-8")
		version = self.installed_version or _bench_run_version()
		for name, old, new in (
			("BENCH_RUN_VERSION", _bench_run_version(), version),
			("BENCH_USER", "frappe", pwd.getpwuid(os.getuid()).pw_name),
			("BENCH_HOME", "/home/frappe", str(self.tmp)),
			("BENCH", "/home/frappe/frappe-bench", str(self.bench)),
			("LOCK_WAIT_S", "900", wait),
			("SAFE_PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", self.script_env()["PATH"]),
		):
			old, new = f"readonly {name}={old}\n", f"readonly {name}={new}\n"
			self.assertEqual(text.count(old), 1, old)
			text = text.replace(old, new)
		# bench-run drops every variable it is handed; here the stand-ins' own settings stay.
		old = "done < <(compgen -e)\n"
		self.assertEqual(text.count(old), 1)
		text = text.replace(
			old,
			"done < <(compgen -e | grep -Ev '^(STUB_[A-Z_]*|BENCH_DIR|PRE_MIGRATE_MIN_FREE_MB|GIT_CONFIG_NOSYSTEM)$')\n",
		)
		path = self.bench_run_path()
		path.write_text(text, encoding="utf-8")
		path.chmod(0o755)

	def setUp(self):
		super().setUp()
		self.write_bench_run()

	def run_chain(self, wait="900", remote=None, stdin=None, **env):
		self.write_bench_run(wait)
		return super().run_chain(wait, remote, stdin, **env)

	def vm_checks_main(self):
		return int(self.installed_version or _bench_run_version()) < 2

	def test_a_root_shell_still_allowed_is_warned_about_and_the_deploy_goes_on(self):
		quiet = self.run_chain()
		self.assertEqual(quiet.returncode, 0, quiet.stderr)
		self.assertNotIn("WARNING: deploy can still sudo a root shell", quiet.stderr)
		self.assertIn(f"bench-run {_bench_run_version()}: deploy", quiet.stderr)
		calls = self.call_log()
		self.calls.unlink()
		time.sleep(1.1)  # the next backup's directory is named to the second
		loud = self.run_chain(STUB_SUDO_LIST="0")
		self.assertEqual(loud.returncode, 0, loud.stderr)
		self.assertIn("WARNING: deploy can still sudo a root shell on this VM", loud.stderr)
		self.assertEqual(len(self.call_log()), len(calls))
		self.assertEqual(self.call_log()[-1], self.RESTART)

	def test_the_script_refuses_a_deploy_without_the_lock(self):
		"""bench_update.sh's `deploy` never takes the bench's lock itself (the fetch must already
		be under it), so it refuses to run without it, and refuses while another run holds it."""
		script = self.bench / "apps" / "erpnext_enhancements" / "infra" / "bench_update.sh"
		result = subprocess.run(
			["bash", str(script), "deploy"], env=self.chain_env(), capture_output=True, text=True, timeout=60
		)
		self.assertEqual(result.returncode, 1)
		self.assertIn("deploy runs only under the bench's lock", result.stderr)
		handle = self.hold_lock(self.run_lock)
		result = subprocess.run(
			["bash", "-c", f'exec 8>>"{self.run_lock}" && exec bash "{script}" deploy'],
			env=self.chain_env(),
			capture_output=True,
			text=True,
			timeout=60,
		)
		handle.close()
		self.assertEqual(result.returncode, 1)
		self.assertIn("deploy runs only under the bench's lock", result.stderr)
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), [])

	# --- A prod build on bench-run 2: exactly its own commit (v1.878.0) ---------------------------

	def test_a_prod_build_for_the_tip_of_main_deploys(self):
		"""On bench-run 2 the check of main is bench-run's own, after its fetch and under the bench's
		lock; the VM makes none before it and is sent no token (v1.880.0). The script comes out of the
		commit itself, and the reset names the commit, never FETCH_HEAD, which any later fetch in the
		checkout would rewrite. The check after the restart (v1.877.0's backstop) then finds the bench
		on that commit."""
		self.assertFalse(self.vm_checks_main())
		result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_APP_HEAD=PIN_SHA, **self.one_site())
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn(f"bench-run {_bench_run_version()}: deploy", result.stderr)
		self.assertIn(
			f"main is at {PIN_SHA}, the commit this deploy is for; deploying exactly that commit",
			result.stderr,
		)
		self.assertNotIn("NOTE:", result.stderr)
		(run,) = self.runs()
		app = "git -C apps/erpnext_enhancements"
		calls = self.call_log()
		self.assertEqual(
			calls[: calls.index(self.RESTART) + 1],
			[
				f"{app} fetch upstream main {self.BOTH}",
				f"{app} rev-parse --verify --quiet FETCH_HEAD^{{commit}} {self.BOTH}",
				f"{app} checkout {PIN_SHA} -- infra/bench_update.sh {self.BOTH}",
				f"{app} cat-file -e {PIN_SHA}^{{commit}} {self.BOTH}",
				f"redis-ping {CACHE_URL} connect=5 read=5",
				f"redis-ping {QUEUE_URL} connect=5 read=5",
				f"--site all backup --backup-path {self.root / (PARTIAL_PREFIX + run)} --ignore-backup-conf",
				"run-lock-held",
				"frappe-head-at-backup none",
				f"{app} reset --hard {PIN_SHA} {self.BOTH}",
				"--site all migrate",
				"run-lock-held",
				"build",
				"run-lock-held",
				f"redis-cli -p 13000 FLUSHDB {self.BOTH}",
				f"redis-cli -p 11000 FLUSHDB {self.BOTH}",
				self.RESTART,
			],
		)
		after = calls[calls.index(self.RESTART) + 1 :]
		self.assertFalse([c for c in after if " reset " in c or " fetch " in c or " checkout " in c], after)
		self.assertIn(f"prod now runs {PIN_SHA}, the commit that was approved", result.stderr)
		self.assertTrue(self.lock_is_free(self.run_lock))
		self.assertTrue(self.lock_is_free(self.outer_lock))

	def test_a_commit_merged_after_the_vms_check_is_refused_by_bench_run_with_nothing_changed(self):
		"""The gap v1.877.0 left open: main is the build's commit when the VM asks, and a newer commit
		merges before bench-run's fetch. bench-run finds the newer commit in FETCH_HEAD and exits 3
		before it checks anything out: no backup, no reset, no restart, and both locks free. A
		FETCH_HEAD that cannot be read is refused the same way."""
		app = "git -C apps/erpnext_enhancements"
		for fetched, shown in ((OTHER_SHA, OTHER_SHA), ("", "a commit that could not be read")):
			self.calls.unlink(missing_ok=True)
			result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_FETCHED=fetched)
			self.assertEqual(result.returncode, 3, result.stderr)
			self.assertIn(f"bench-run: main is at {shown}, not {PIN_SHA}", result.stderr)
			self.assertIn(PIN_REFUSAL, result.stderr)
			self.assertIn("Nothing was deployed", result.stderr)
			self.assertEqual(
				self.call_log(),
				[
					f"{app} fetch upstream main {self.BOTH}",
					f"{app} rev-parse --verify --quiet FETCH_HEAD^{{commit}} {self.BOTH}",
				],
				repr(fetched),
			)
			self.assertEqual(self.runs(), [])
			self.assertTrue(self.lock_is_free(self.run_lock))
			self.assertTrue(self.lock_is_free(self.outer_lock))

	def test_a_vm_still_on_bench_run_1_gets_deploy_alone_and_a_note(self):
		"""Version 1's sudoers allows `deploy` alone, so the commit is not sent: the deploy is the one
		v1.877.0 made, guarded by the two checks of main, and the build log says the gap is open."""
		self.installed_version = "1"
		self.assertTrue(self.vm_checks_main())
		result = self.run_prod(STUB_MAIN_TIP=PIN_SHA, STUB_APP_HEAD=PIN_SHA, **self.one_site())
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("bench-run 1: deploy", result.stderr)
		# The VM's own check ran first, with the token the build sent it.
		self.assertEqual(
			self.call_log()[0],
			f"git ls-remote {APP_REPO_URL} refs/heads/main [bench lock free, deploy user lock held]",
		)
		self.assertIn(
			"NOTE: bench-run on this VM does not declare version 2 or later, so this deploy sends it no commit",
			result.stderr,
		)
		calls = self.call_log()
		# No look at what the fetch brought, and no commit check; `rev-parse HEAD` after the restart is
		# the post-restart check's `state`, which runs on every version.
		self.assertFalse([call for call in calls if " rev-parse --verify " in call or " cat-file " in call])
		self.assertTrue([call for call in calls if " checkout FETCH_HEAD -- infra/bench_update.sh " in call])
		self.assertTrue([call for call in calls if " reset --hard FETCH_HEAD " in call])
		self.assertIn(self.RESTART, calls)
		self.assertIn(f"prod now runs {PIN_SHA}, the commit that was approved", result.stderr)

	def test_a_test_build_sends_no_commit_and_no_note(self):
		result = self.run_chain(STUB_MAIN_TIP=OTHER_SHA)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertNotIn("NOTE:", result.stderr)
		self.assertNotIn("deploying exactly", result.stderr)
		self.assertFalse([call for call in self.call_log() if " rev-parse " in call or " cat-file " in call])

	def test_bench_run_refuses_any_other_deploy_argument_before_the_lock(self):
		"""sudo lets `deploy *` through (the narrowest pattern sudo-rs reads too), so this is the check
		that counts: exactly one argument of 40 lowercase hex digits. Anything else exits 2 with nothing
		run: no git, and not even a wait for the bench's lock, which another run holds here."""
		self.write_bench_run(wait="1")
		handle = self.hold_lock(self.run_lock)
		for args in (
			["now"],
			[PIN_SHA[:39]],
			[PIN_SHA + "0"],
			[PIN_SHA.upper()],
			[PIN_SHA, PIN_SHA],
			[PIN_SHA, ""],
			[f"{PIN_SHA}\n"],
			[f"{PIN_SHA}\nid"],
			[f"{PIN_SHA};id"],
			[f" {PIN_SHA}"],
			[""],
			["-" + PIN_SHA[1:]],
			["g" + PIN_SHA[1:]],
			["FETCH_HEAD"],
			["main"],
		):
			result = subprocess.run(
				[str(self.bench_run_path()), "deploy", *args],
				env=self.chain_env(),
				capture_output=True,
				text=True,
				timeout=30,
			)
			self.assertEqual(result.returncode, 2, (args, result.stderr))
			self.assertIn(
				"deploy takes no argument, or one full commit (40 lowercase hex digits); nothing was run",
				result.stderr,
				args,
			)
		handle.close()
		self.assertEqual(self.call_log(), [])
		self.assertEqual(self.runs(), [])

	def test_the_script_refuses_a_bad_or_missing_commit_with_nothing_changed(self):
		"""bench_update.sh's `deploy <commit>` checks the commit's shape, and that it is already in the
		checkout (it never fetches), before the Redis check, so a refusal changes nothing."""
		script = self.bench / "apps" / "erpnext_enhancements" / "infra" / "bench_update.sh"
		app = "git -C apps/erpnext_enhancements"

		def deploy(*args, **env):
			return subprocess.run(
				[
					"bash",
					"-c",
					f'exec 8>>"{self.run_lock}" && flock 8 && exec bash "{script}" deploy "$@"',
					"_",
					*args,
				],
				env=self.chain_env(**env),
				capture_output=True,
				text=True,
				timeout=60,
			)

		for args, env, said, calls in (
			([PIN_SHA.upper()], {}, "deploy takes one full commit (40 lowercase hex digits)", []),
			(["FETCH_HEAD"], {}, "deploy takes one full commit (40 lowercase hex digits)", []),
			([f"{PIN_SHA}\n"], {}, "deploy takes one full commit (40 lowercase hex digits)", []),
			(
				[PIN_SHA],
				{"STUB_NO_COMMIT": "1"},
				f"commit {PIN_SHA} is not in this app's checkout",
				[f"{app} cat-file -e {PIN_SHA}^{{commit}} [bench lock held, deploy user lock free]"],
			),
		):
			self.calls.unlink(missing_ok=True)
			result = deploy(*args, **env)
			self.assertEqual(result.returncode, 1, (args, result.stderr))
			self.assertIn(said, result.stderr, args)
			self.assertIn("nothing was changed", result.stderr, args)
			self.assertEqual(self.call_log(), calls, args)
			self.assertEqual(self.runs(), [], args)
		self.calls.unlink(missing_ok=True)
		result = deploy(PIN_SHA, PIN_SHA)
		self.assertEqual(result.returncode, 2, result.stderr)
		self.assertIn("usage:", result.stderr)
		self.assertEqual(self.call_log(), [])


if __name__ == "__main__":
	unittest.main()
