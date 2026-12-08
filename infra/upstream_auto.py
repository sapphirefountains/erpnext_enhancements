#!/usr/bin/env python3
"""Automatic Frappe and ERPNext updates: pick a soaked release pair, check it, install it on test, then prod.

Cloud Scheduler publishes to the `app-upstream-auto` Pub/Sub topic on the operations manager's schedule (Monday to
Thursday nights at 02:45 Mountain, picked 2026-11-30). The topic starts the Cloud Build trigger of the
same name, and infra/cloudbuild-upstream-auto.yaml runs this file. It installs nothing itself: every
update goes through infra/bench_update.sh `upstream`, the one supported path, with the same remote
command infra/cloudbuild-upstream.yaml uses. What this file adds is the choosing and the checking:

1. **Gates.** It stays away when:
   - another Cloud Build build is running, or one finished in the last 30 minutes (a deploy started
     within about 30 minutes of another has failed before);
   - the bench's lock is held, a migrate is running on the VM, or the offsite backup is running;
   - the automation is switched off in ERPNext (Platform Update Settings);
   - an earlier run is left Failed (SKIPPED) or Running (ATTENTION: only a killed build leaves one);
   - an app has changes to tracked files (ATTENTION: `upstream` would refuse);
   - prod's code and database disagree, from an update that switched the code and did not finish its
     migrate (ATTENTION). Retry on that record runs `upstream` again with the same tags;
   - prod does not run this app's commit that the build checked out, main's tip (SKIPPED). Since
     v1.877.0 a merge reaches prod only once its app-deploy-prod build is approved, and the
     pre-flight below reads main's fixtures and hooks, not prod's. The build's commit is its
     $COMMIT_SHA, or main's tip read from GitHub when that is blank (main_tip, signed in with the
     Cloud Build connection's read token); the log says which. Either commit unreadable is
     ATTENTION. It is read after every check above that ends ATTENTION, so those still alert while
     a deploy waits, and an approved Retry of an unfinished update (below) is not held by it. It is
     read again before prod.
   A gate that cannot be read counts as closed.
2. **The pair.** The newest published v16 release of each app (from GitHub's releases, never a
   prerelease or a draft) that is at least `soak_days` old, not above a pin, and never lower than
   what is installed. ERPNext is chosen first. Frappe follows it, up to ERPNext's minor version (or
   Frappe's own minor, when Frappe is already ahead), because the two release in step every week. An
   ERPNext release whose Frappe partner has not finished its soak waits for it.
3. **The pre-flight report.** For each app that moves, a shallow fetch of both tags and a diff. It
   flags, and a flagged release waits for the operations manager's approval:
   - new or removed fields on a DocType whose field order we set (Project broke this way at 16.60);
   - removed fields our Custom Fields are placed after;
   - changed default permissions on a DocType we give Custom DocPerms;
   - new patches that touch permissions;
   - changed signatures of upstream functions we override or monkeypatch;
   - new OS packages.
   A Frappe outside the range ERPNext declares (or a range it cannot read) is refused outright: no
   approval overrides that.
4. **Test, then prod.** The update runs on the test VM and is health-checked there; then every gate
   is read again from prod (the switch, a Skip pressed meanwhile, the window, the build's remaining
   time) and prod gets the same. The health check: /api/method/ping and /login answer, one hashed
   bundle from assets.json is on disk and served, `tabInstalled Application` shows the new versions,
   no new kind of Error Log appeared (a retry counts from its first attempt), and no DocType was
   force-deleted (CLAUDE.md's `remove_orphan_doctypes` trap). When the test VM is not running, prod
   holds until the operations manager presses Approve (Platform Update Settings can say otherwise). The test VM has
   been NOT_FOUND since 2026-09, so an approved release goes to prod untested.
5. **The record.** One `Platform Update` per release pair on prod, written as Running before any VM
   is touched, with the report, the results, the backup directory and the commits each app was on.
   ERPNext emails the operations manager when it waits for him, succeeds or fails. A failure stops every later run until
   the operations manager presses Retry or Skip on it. An update that refused before changing anything (a dirty tree,
   a lock, Redis down before the backup) is "not started", not a failure.

Every outcome ends on one of these lines, which the log-based alert in infra/upstream_schedule.tf
watches for the last two:

    UPSTREAM-AUTO: DONE ...        nothing needed doing, or the update went through
    UPSTREAM-AUTO: SKIPPED ...     a gate was closed; nothing was changed
    UPSTREAM-AUTO: FAILED ...      an update or its health check failed; the run is recorded
    UPSTREAM-AUTO: ATTENTION ...   a person is needed, and nothing was changed by this run: prod
                                   unreachable, GitHub unreadable, a bad pin, a refused pair, a dirty
                                   tree, a code/database disagreement, a record left Running

Standard library only: it runs in the stock google/cloud-sdk image. Runbook: infra/README.md,
section 13, "Automatic updates".

    python3 infra/upstream_auto.py run          # what the trigger runs
    python3 infra/upstream_auto.py pick --installed 16.61.0 16.61.0 --soak-days 2
"""

from __future__ import annotations

import argparse
import ast
import base64
import dataclasses
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "erpnext_enhancements"
WATCH_FILE = Path(__file__).resolve().parent / "upstream_watch.json"

APPS = ("frappe", "erpnext")
TAG_RE = re.compile(r"^v16\.(\d+)\.(\d+)$")
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
MARKER = "UPSTREAM-AUTO-JSON "
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
#: This repository, read by main_tip and nothing else in this file.
APP_REPO = "https://github.com/sapphirefountains/erpnext_enhancements.git"
#: The trigger this build runs under. Its source is this repository in the Cloud Build GitHub
#: connection, and main_tip asks that connection for a read token for it.
UPSTREAM_TRIGGER = "app-upstream-auto"
#: The connection's short-lived read token for one repository (Cloud Build API v2; no gcloud command
#: calls it). The app deploy (infra/deploy/cloudbuild_deploy.sh) asks the same endpoint for its pin.
READ_TOKEN_URL = "https://cloudbuild.googleapis.com/v2/{repository}:accessReadToken"
REPOSITORY_RE = re.compile(r"^projects/[^/\s]+/locations/[^/\s]+/connections/[^/\s]+/repositories/[^/\s]+$")
#: An OAuth access token or a GitHub token: one word, nothing a header or the shell would read twice.
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]+$")
#: How long after another build finishes this one stays away.
DEPLOY_GAP_MINUTES = 30
#: The remote update's own budget: 2400 s for the update and its backup plus one 900 s lock wait,
#: as infra/cloudbuild-upstream.yaml allows.
UPDATE_TIMEOUT_S = 3300
#: Cloud Build's own timeout for the automatic build (cloudbuild-upstream-auto.yaml; a test holds
#: the two equal). Prod is never started with less than an update, a health check and the records'
#: writes left of it, so the build cannot be killed mid-update by its own timeout. It holds a whole
#: test stage (an update and a health check) plus all of prod's, so a slow test stage cannot leave
#: prod SKIPPED for time, which sends no alert; the update window still bounds prod's start.
BUILD_TIMEOUT_S = 10800
#: The health check: up to three minutes for the site to answer, five of watching the bench's units
#: for a restart (bench_update.sh, UPSTREAM_HEALTH_WATCH_S), then ERPNext's own checks.
HEALTH_BUDGET_S = 1100
SSH_TIMEOUT_S = 600
# What prod's update leaves room for after its health check: the Succeeded record's write (and the
# Running one before it), each a short `bench execute` over ssh.
RECORD_MARGIN_S = 300
#: A bench unit up for less than this is still settling after a restart (SKIPPED), or, when it
#: restarted itself, possibly crash-looping (ATTENTION): on 2026-12-01 the development server
#: segfaulted fifteen times, and a migrate started then lost Redis partway.
RECENT_RESTART_S = 1800
GITHUB_API = "https://api.github.com/repos/frappe/{app}/releases?per_page=50"
GITHUB_ATOM = "https://github.com/frappe/{app}/releases.atom"
GIT_BASE = os.environ.get("UPSTREAM_GIT_BASE", "https://github.com/frappe")
USER_AGENT = "erpnext-enhancements-upstream-auto"

#: The record statuses, as Platform Update's status field spells them.
WAITING = "Waiting for Approval"
APPROVED = "Approved"
QUEUED = "Queued"
RUNNING = "Running"
SUCCEEDED = "Succeeded"
FAILED = "Failed"
SKIPPED = "Skipped"
DRY_RUN = "Dry Run"
STATUSES = (WAITING, APPROVED, QUEUED, RUNNING, SUCCEEDED, FAILED, SKIPPED, DRY_RUN)
#: A record in one of these stops every later run until the operations manager presses Retry or Skip on it.
BLOCKING = (FAILED, RUNNING)

#: Platform Update Settings.test_policy's two options.
TEST_HOLD = "Hold prod until test is updated"
TEST_SKIP = "Go to prod without test"

#: Names that make a new upstream patch a permission change worth a look. Checked against
#: frappe 16.56 -> 16.60.2 and erpnext 16.60 -> 16.61: the bare word "permission" also matched a
#: patch that only removes an AI tool, and a lower-case "role" matched chat message roles, so the
#: DocType name Role is matched in its own case only.
PERMISSION_WORDS = re.compile(
	r"(?i:DocPerm|add_permission|remove_permission|set_permission|update_permission_property|"
	r"reset_perms|setup_custom_perms|permlevel|Role Profile|Has Role|User Permission|add_roles?\b|"
	r"remove_roles?\b)|[\"']Role[\"']"
)


class RemoteError(RuntimeError):
	"""A command on a VM did not return what was expected."""


# ---------------------------------------------------------------------------------------------
# Versions and releases


@dataclasses.dataclass(frozen=True, order=True)
class Version:
	major: int
	minor: int
	patch: int

	@classmethod
	def parse(cls, text: str) -> Version:
		match = VERSION_RE.match((text or "").strip())
		if not match:
			raise ValueError(f"not a version: {text!r}")
		return cls(*(int(part) for part in match.groups()))

	@property
	def tag(self) -> str:
		return f"v{self}"

	def __str__(self) -> str:
		return f"{self.major}.{self.minor}.{self.patch}"


@dataclasses.dataclass(frozen=True)
class Release:
	app: str
	version: Version
	published: dt.datetime
	url: str = ""


def parse_time(text: str) -> dt.datetime:
	"""An ISO 8601 time from GitHub (`2026-11-25T09:22:17Z`) or Cloud Build (`startTime`, which has
	nanoseconds: `2026-12-01T09:44:50.123456789Z`), as an aware UTC datetime. Fractions past
	microseconds are dropped: datetime holds no more, and older Pythons refuse them."""
	text = re.sub(r"(\.\d{6})\d+", r"\1", text.strip())
	value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
	if value.tzinfo is None:
		value = value.replace(tzinfo=dt.timezone.utc)
	return value.astimezone(dt.timezone.utc)


def releases_from_api(app: str, payload: list) -> list[Release]:
	"""The published v16 releases in a GitHub releases API answer. Prereleases, drafts and every
	tag that is not exactly v16.MINOR.PATCH are left out."""
	out = []
	for item in payload or []:
		tag = (item.get("tag_name") or "").strip()
		if (
			not TAG_RE.match(tag)
			or item.get("prerelease")
			or item.get("draft")
			or not item.get("published_at")
		):
			continue
		out.append(
			Release(app, Version.parse(tag), parse_time(item["published_at"]), item.get("html_url") or "")
		)
	return out


def releases_from_atom(app: str, text: str) -> list[Release]:
	"""The fallback: GitHub's releases feed, when the API refuses (it is rate-limited by address,
	and Cloud Build's addresses are shared). The feed has no prerelease flag, so only the strict
	tag pattern keeps a prerelease out, and `updated` stands in for the publication time, which
	can only make the soak longer."""
	ns = {"a": "http://www.w3.org/2005/Atom"}
	out = []
	for entry in ET.fromstring(text).findall("a:entry", ns):
		link = entry.find("a:link", ns)
		href = link.get("href", "") if link is not None else ""
		tag = href.rstrip("/").rsplit("/", 1)[-1]
		updated = entry.findtext("a:updated", default="", namespaces=ns)
		if TAG_RE.match(tag) and updated:
			out.append(Release(app, Version.parse(tag), parse_time(updated), href))
	return out


def eligible(releases: list[Release], now: dt.datetime, soak_days: int, pin: Version | None) -> list[Version]:
	"""The versions old enough to install, and not above the pin."""
	cutoff = now - dt.timedelta(days=soak_days)
	return sorted(
		{r.version for r in releases if r.published <= cutoff and (pin is None or r.version <= pin)}
	)


def not_yet_soaked(
	releases: list[Release], now: dt.datetime, soak_days: int, installed: Version
) -> list[Release]:
	"""Newer releases still inside their soak, for the log."""
	cutoff = now - dt.timedelta(days=soak_days)
	return sorted(
		(r for r in releases if r.version > installed and r.published > cutoff), key=lambda r: r.version
	)


def choose_pair(installed: dict[str, Version], candidates: dict[str, list[Version]]) -> dict[str, Version]:
	"""The pair to install: never lower than what is installed, and Frappe at least at ERPNext's
	minor version.

	ERPNext is tried newest first. For each, Frappe is the newest candidate up to that ERPNext's
	minor (or up to Frappe's own minor, when Frappe is already ahead, so a patch of the Frappe
	minor already running is still taken). The first ERPNext whose Frappe reaches its minor wins;
	an ERPNext release whose Frappe partner is still soaking therefore waits for it. When none
	qualifies, ERPNext stays and Frappe takes what its own minor allows.
	"""
	inst_f, inst_e = installed["frappe"], installed["erpnext"]
	erpnext_options = sorted(
		{v for v in candidates.get("erpnext", []) if v >= inst_e} | {inst_e}, reverse=True
	)

	def frappe_for(erpnext: Version) -> Version:
		cap = max(erpnext.minor, inst_f.minor)
		options = [
			v
			for v in candidates.get("frappe", [])
			if v >= inst_f and v.major == inst_f.major and v.minor <= cap
		]
		return max([inst_f, *options])

	for erpnext in erpnext_options:
		frappe = frappe_for(erpnext)
		if frappe.minor >= erpnext.minor:
			return {"frappe": frappe, "erpnext": erpnext}
	return {"frappe": frappe_for(inst_e), "erpnext": inst_e}


def satisfies(version: Version, spec: str) -> bool | None:
	"""Whether `version` meets a PEP 440-style range such as `>=16.60.0,<17.0.0`. None when the
	range uses anything this does not read (it is then reported, never guessed)."""
	ops = {
		">=": lambda a, b: a >= b,
		"<=": lambda a, b: a <= b,
		">": lambda a, b: a > b,
		"<": lambda a, b: a < b,
		"==": lambda a, b: a == b,
		"!=": lambda a, b: a != b,
	}
	clauses = [c.strip() for c in (spec or "").split(",") if c.strip()]
	if not clauses:
		return None
	for clause in clauses:
		match = re.match(r"^(>=|<=|==|!=|>|<)\s*v?(\d+(?:\.\d+){0,2})$", clause)
		if not match:
			return None
		parts = [int(p) for p in match.group(2).split(".")] + [0, 0]
		if not ops[match.group(1)](version, Version(*parts[:3])):
			return False
	return True


def read_toml_value(text: str, table: str, key: str) -> str | None:
	"""One string or list value from a TOML table, read by hand: the stock image's Python may
	predate tomllib, and these files are simple. Returns the raw right-hand side."""
	current = None
	for raw in text.splitlines():
		line = raw.strip()
		if line.startswith("[") and line.endswith("]"):
			current = line.strip("[]").strip()
			continue
		if current == table and "=" in line and line.split("=", 1)[0].strip() == key:
			return line.split("=", 1)[1].strip()
	return None


def toml_strings(value: str | None) -> list[str]:
	return re.findall(r'"([^"]*)"', value or "")


# ---------------------------------------------------------------------------------------------
# Running commands


class Runner:
	"""Runs a command, echoing its output to the build log as it comes, and returns it. Tests
	replace this with a stand-in."""

	def run(
		self,
		args: list[str],
		*,
		timeout: int,
		stdin: str | None = None,
		echo: bool = True,
		env: dict[str, str] | None = None,
	):
		# env adds to this process's environment, for a value that must not be an argument (main_tip).
		proc = subprocess.Popen(
			args,
			stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
			env={**os.environ, **env} if env else None,
			stdout=subprocess.PIPE,
			stderr=subprocess.STDOUT,
			text=True,
			encoding="utf-8",
			errors="replace",
			# Its own process group, so the watchdog stops gcloud's ssh child too: that child holds
			# the output pipe, and killing gcloud alone would leave the read below waiting on it.
			start_new_session=(os.name == "posix"),
		)
		# A watchdog, not a check between lines: a command that goes quiet must still be stopped,
		# so that the run ends on its own final line before Cloud Build's timeout kills it unseen.
		expired = threading.Event()

		def stop():
			expired.set()
			try:
				if os.name == "posix":
					os.killpg(proc.pid, signal.SIGKILL)
				else:
					proc.kill()
			except (ProcessLookupError, PermissionError):
				pass

		watchdog = threading.Timer(timeout, stop)
		watchdog.daemon = True
		watchdog.start()
		lines = []
		try:
			if stdin is not None:
				try:
					proc.stdin.write(stdin)
					proc.stdin.close()
				except OSError:
					pass
			with proc.stdout:
				for line in proc.stdout:
					lines.append(line)
					if echo:
						sys.stdout.write("    | " + line)
						sys.stdout.flush()
			code = proc.wait()
		finally:
			watchdog.cancel()
		if expired.is_set():
			lines.append(f"\n(stopped after {timeout} s)\n")
			code = 124
		return code, "".join(lines)

	def http_get(self, url: str, *, accept: str) -> str:
		request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": USER_AGENT})
		with urllib.request.urlopen(request, timeout=30) as response:
			return response.read().decode("utf-8")

	def http_post(self, url: str, *, bearer: str, body: str = "{}") -> str:
		"""A JSON POST signed with an OAuth access token, which travels in a header: never an argument,
		never the log."""
		request = urllib.request.Request(
			url,
			data=body.encode("utf-8"),
			method="POST",
			headers={
				"Authorization": f"Bearer {bearer}",
				"Content-Type": "application/json",
				"User-Agent": USER_AGENT,
			},
		)
		with urllib.request.urlopen(request, timeout=30) as response:
			return response.read().decode("utf-8")


#: The one program the deploy user may run as frappe on a VM where infra/configs/install_deploy_sudo.sh
#: has run (infra/docs/deploy-sudo.md). It checks each verb's arguments and runs bench_update.sh.
BENCH_RUN = "/usr/local/lib/sapphire-deploy/bench-run"
#: Said in the build log on a VM where bench-run is installed but the deploy account can still sudo
#: a root shell (the sudoers file is missing, or something read after it grants more), or is back in
#: a group that reaches root without sudo. It warns and goes on; the command after it runs either way.
ROOT_SHELL_WARNING = (
	"if sudo -n -l /bin/bash >/dev/null 2>&1; then "
	"echo 'WARNING: deploy can still sudo a root shell on this VM, so the narrow sudo rules are not "
	"in force (infra/docs/deploy-sudo.md)' >&2; fi && "
	"if id -nG | tr ' ' '\\n' | grep -qxE 'docker|lxd|disk'; then echo 'WARNING: deploy is in docker, lxd or disk, which reach root "
	"without sudo (infra/docs/deploy-sudo.md)' >&2; fi && "
)
#: The start of each line ROOT_SHELL_WARNING can print. Seen on prod's `state`, either one ends the
#: run ATTENTION before anything installs (a dry run notes it): a person must look.
SUDO_WARNINGS = ("WARNING: deploy can still sudo a root shell", "WARNING: deploy is in docker, lxd or disk")


def frappe_command(subcommand: str) -> str:
	"""A bench_update.sh subcommand run as the bench's owner, as infra/cloudbuild-upstream.yaml
	runs `upstream`: through bench-run where it is installed, and as before where it is not."""
	return (
		f"if [ -x {BENCH_RUN} ]; then "
		f"{ROOT_SHELL_WARNING}"
		f"sudo -n -u frappe {BENCH_RUN} {subcommand}; else "
		"sudo -u frappe bash -c 'cd /home/frappe/frappe-bench && "
		"export PATH=$PATH:/home/frappe/.local/bin && "
		f"bash apps/erpnext_enhancements/infra/bench_update.sh {subcommand}'; fi"
	)


def update_command(frappe_tag: str, erpnext_tag: str) -> str:
	"""The remote update, word for word the one in infra/cloudbuild-upstream.yaml (the tests hold
	the two equal): the deploy user's lock, the script's `upstream`, the restart."""
	for tag in (frappe_tag, erpnext_tag):
		if not TAG_RE.match(tag):
			raise ValueError(f"not a release tag: {tag!r}")
	return (
		"exec 9>>$HOME/.frappe-bench-deploy.lock && "
		"flock --verbose -w 900 9 && "
		+ frappe_command(f"upstream {frappe_tag} {erpnext_tag}")
		+ " && sudo systemctl restart frappe-bench && "
		"exec 9>&-"
	)


def markers(output: str) -> list[dict]:
	"""Every `UPSTREAM-AUTO-JSON {...}` line in a command's output."""
	found = []
	for line in output.splitlines():
		line = line.strip()
		if line.startswith(MARKER):
			try:
				found.append(json.loads(line[len(MARKER) :]))
			except ValueError:
				continue
	return found


def by_kind(output: str) -> dict[str, dict]:
	return {item.get("kind"): item for item in markers(output) if isinstance(item, dict)}


#: The lines bench_update.sh (and the deploy user's flock) print when an update stopped before it
#: changed anything. Their absence, or the switched-code line, means the bench may have moved.
NOT_STARTED_MARKERS = (
	"nothing was changed",
	"this run migrated nothing and switched no app",
	"flock: timeout while waiting to get lock",
)
SWITCHED_MARKER = "UPSTREAM UPDATE FAILED after the code was switched"


def not_started(output: str) -> str | None:
	"""The reason an update refused before it changed anything (a dirty tree, a missing tag, Redis
	down before the backup, no disk for the backup, a lock held), or None when it may have changed
	something. Such a refusal is not a failed update: nothing needs restoring."""
	if SWITCHED_MARKER in output:
		return None
	for line in reversed(output.splitlines()):
		if any(marker in line for marker in NOT_STARTED_MARKERS):
			return line.strip()[-300:]
	return None


def update_facts(output: str) -> dict:
	"""What a remote update said about where things stand: the backup it took and the commit each
	app was on, in its success and its failure wording."""
	facts = {"backup_dir": "", "previous": {}}
	for line in output.splitlines():
		match = re.search(r"pre-migrate backup of .* into (\S+) \(", line) or re.search(
			r"the database backup taken before the switch is in (\S+)", line
		)
		if match:
			facts["backup_dir"] = match.group(1)
		match = re.search(r"\b(frappe|erpnext) is now at \S+ \(was ([0-9a-f]{7,40})\)", line) or re.search(
			r"\b(frappe|erpnext) was at commit ([0-9a-f]{7,40}) before this run", line
		)
		if match:
			facts["previous"][match.group(1)] = match.group(2)
	return facts


# ---------------------------------------------------------------------------------------------
# The pre-flight report


def scrub(name: str) -> str:
	return name.strip().lower().replace(" ", "_").replace("-", "_")


def _fixture_rows(name: str) -> list[dict]:
	rows = []
	for path in sorted((APP_DIR / "fixtures").glob(name)):
		try:
			data = json.loads(path.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			continue
		rows.extend(r for r in data if isinstance(r, dict))
	return rows


def customizations() -> dict:
	"""What upstream changes can break, read from this repository's own fixtures and hooks."""
	field_order = sorted(
		{
			r["doc_type"]
			for r in _fixture_rows("property_setter.json")
			if r.get("property") == "field_order" and r.get("doc_type")
		}
	)
	docperm = sorted({r["parent"] for r in _fixture_rows("custom_docperm.json") if r.get("parent")})
	anchors: dict[str, set[str]] = {}
	for row in _fixture_rows("custom_field*.json"):
		if row.get("dt") and row.get("insert_after"):
			anchors.setdefault(row["dt"], set()).add(row["insert_after"])
	return {
		"field_order": field_order,
		"docperm": docperm,
		"anchors": {k: sorted(v) for k, v in anchors.items()},
		"watched": watched_files(),
	}


def watched_files() -> dict[str, dict[str, list[dict]]]:
	"""Upstream code ours depends on, per app: {path: [{"function": qualname or "", "why": ...}]}.

	The overridden whitelisted methods and DocType classes come from hooks.py itself, so a new
	override is watched without anyone remembering to add it; the runtime monkeypatches are
	listed in upstream_watch.json. A watched function whose signature changes (or that is gone)
	flags the release, because our replacement must take the same arguments; any other change to
	a watched file is a note in the report."""
	watched: dict[str, dict[str, list[dict]]] = {app: {} for app in APPS}
	try:
		tree = ast.parse((APP_DIR / "hooks.py").read_text(encoding="utf-8"))
	except (OSError, SyntaxError):
		tree = ast.Module(body=[], type_ignores=[])
	for node in tree.body:
		if not (
			isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
		):
			continue
		name = node.targets[0].id
		try:
			value = ast.literal_eval(node.value)
		except ValueError:
			continue
		if name == "override_whitelisted_methods" and isinstance(value, dict):
			for dotted in value:
				app = dotted.split(".", 1)[0]
				if app in watched:
					module, function = dotted.rsplit(".", 1)
					watched[app].setdefault(module.replace(".", "/") + ".py", []).append(
						{"function": function, "why": f"hooks.py overrides {dotted}"}
					)
		elif name in ("override_doctype_class", "extend_doctype_class") and isinstance(value, dict):
			for doctype in value:
				watched.setdefault("*doctype*", {}).setdefault(scrub(doctype), []).append(
					{"function": "", "why": f"hooks.py {name} replaces the {doctype} controller"}
				)
	try:
		extra = json.loads(WATCH_FILE.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		extra = {}
	for app in APPS:
		for item in extra.get(app, []):
			watched[app].setdefault(item["path"], []).append(
				{"function": item.get("function", ""), "why": item["why"]}
			)
	return watched


def signature(source: str | None, qualname: str) -> str | None:
	"""The argument list of a top-level function or a class's method, as a comparable string, or
	None when the source does not define it."""
	if not source or not qualname:
		return None
	try:
		body = ast.parse(source).body
	except SyntaxError:
		return None
	*classes, function = qualname.split(".")
	for cls in classes:
		node = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == cls), None)
		if node is None:
			return None
		body = node.body
	node = next(
		(n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function),
		None,
	)
	return ast.dump(node.args) if node is not None else None


def _check_watched(git, app, old, new, path, entries, flags, notes):
	"""A changed watched file: a flag when a watched function's arguments changed or it is gone,
	else a note."""
	before, after = git.show(old, path), git.show(new, path)
	quiet = []
	for entry in entries:
		function = entry.get("function")
		if function:
			was, now = signature(before, function), signature(after, function)
			if was is None and now is None:
				notes.append(
					f"{app}: {path} changed; it did not define {function} before either ({entry['why']})."
				)
				continue
			if now is None:
				flags.append(f"{app}: {path} no longer defines {function}, and {entry['why']}.")
				continue
			if was != now:
				flags.append(
					f"{app}: {function} in {path} takes different arguments now, and {entry['why']}."
				)
				continue
		quiet.append(entry["why"])
	if quiet:
		notes.append(
			f"{app}: {path} changed ({'; '.join(sorted(set(quiet)))}); no watched signature changed."
		)


class _TipStepFailed(Exception):
	"""main_tip's way out of a failed step: which step, and why, in words safe for the build log."""

	def __init__(self, step: str, why: str):
		super().__init__(step, why)
		self.step, self.why = step, why


def _failure(exc: BaseException) -> str:
	"""An exception as main_tip logs it: its type, and an HTTP status where it has one. Never its text,
	which for some exceptions quotes what the command or the server said."""
	code = getattr(exc, "code", None)
	return f"raised {type(exc).__name__}" + (f" (HTTP {code})" if isinstance(code, int) else "")


def main_tip(runner: Runner, *, project: str = "", region: str = "", say=None) -> str:
	"""The commit at the tip of this repository's main branch, read from GitHub, or "" when it cannot
	be read. A build whose $COMMIT_SHA is blank holds prod to this instead (Orchestrator._build_commit).

	It is the one place this file reads the repository, and the read is signed in, so that it goes on
	working once the repository is private (infra/docs/private-repo.md). The credential is the Cloud
	Build GitHub connection's short-lived read token for the repository this build's own trigger
	builds: the trigger names the repository, the build's access token pays for the token, and git
	sends the token. The app deploy (infra/deploy/cloudbuild_deploy.sh) reads the same tip the same
	way, in shell, for its own pin.

	No token is ever an argument or a line of the log: the access token goes in a request header, the
	read token reaches git through its environment, and nothing here echoes. Any step that fails gives
	"", and there is no anonymous read to fall back on: a fallback would hide a credential that had
	stopped working until the day the repository went private. It reads one ref with a short timeout
	and keeps only a line that is exactly a commit and that ref: git's warnings share the output
	(Runner merges stderr in).

	When it gives up it tells `say` which step failed (v1.880.0), so that a token path that has broken
	is found from the build log rather than guessed at. The line holds the step's name and an exit code
	or an exception's type, never a command's output or an exception's text: the access token step's
	output is the token itself, and one rule for every step keeps that from changing by accident."""
	try:
		if not (project and region):
			raise _TipStepFailed("naming this build's trigger", "needs the project and the region, and one is blank")

		def run(step: str, args: list[str], **extra) -> str:
			try:
				code, out = runner.run(args, timeout=60, echo=False, **extra)
			except Exception as exc:
				raise _TipStepFailed(step, _failure(exc)) from None
			if code != 0:
				raise _TipStepFailed(step, f"exited {code}")
			return out

		step = f"reading the repository the {UPSTREAM_TRIGGER} trigger builds (gcloud builds triggers describe)"
		describe = [
			"gcloud",
			"builds",
			"triggers",
			"describe",
			UPSTREAM_TRIGGER,
			f"--project={project}",
			f"--region={region}",
			"--format=value(sourceToBuild.repository)",
		]
		repository = _last_matching_line(run(step, describe), REPOSITORY_RE)
		if not repository:
			raise _TipStepFailed(step, "printed no repository of the Cloud Build GitHub connection")
		step = "asking gcloud for this build's access token (gcloud auth print-access-token)"
		access = _last_matching_line(run(step, ["gcloud", "auth", "print-access-token"]), TOKEN_RE)
		if not access:
			raise _TipStepFailed(step, "printed nothing shaped like a token")
		step = "asking the Cloud Build GitHub connection for a read token (accessReadToken)"
		try:
			answer = runner.http_post(READ_TOKEN_URL.format(repository=repository), bearer=access)
		except Exception as exc:
			raise _TipStepFailed(step, _failure(exc)) from None
		step = "reading the read token out of the connection's answer"
		try:
			answer = json.loads(answer)
		except Exception as exc:
			raise _TipStepFailed(step, _failure(exc)) from None
		token = answer.get("token") if isinstance(answer, dict) else None
		if not isinstance(token, str) or not TOKEN_RE.match(token):
			raise _TipStepFailed(step, "found no token of the expected shape in it")
		basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
		step = "reading main from GitHub with the read token (git ls-remote)"
		out = run(
			step,
			["git", "ls-remote", APP_REPO, "refs/heads/main"],
			env={
				"GIT_TERMINAL_PROMPT": "0",
				"GIT_CONFIG_COUNT": "1",
				"GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
				"GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
			},
		)
		for line in out.splitlines():
			commit, _, ref = line.strip().partition("\t")
			if ref == "refs/heads/main" and COMMIT_RE.match(commit.lower()):
				return commit.lower()
		raise _TipStepFailed(step, "printed no line for refs/heads/main")
	except _TipStepFailed as failed:
		# The caller turns "" into ATTENTION; this line says where the read stopped.
		if say is not None:
			say(f"main's tip could not be read from GitHub: {failed.step} {failed.why}")
		return ""


def _last_matching_line(out: str, pattern: re.Pattern) -> str:
	"""The last line of a command's output that is wholly `pattern`: gcloud's warnings share it."""
	for line in reversed(out.splitlines()):
		if pattern.match(line.strip()):
			return line.strip()
	return ""


class Git:
	"""A scratch repository holding two tags of one upstream app, fetched shallow and without
	file contents until one is read."""

	def __init__(self, runner: Runner, root: Path, app: str):
		self.runner = runner
		self.dir = root / app
		self.dir.mkdir(parents=True, exist_ok=True)

	def _git(self, *args: str, timeout: int = 600) -> str:
		code, out = self.runner.run(["git", "-C", str(self.dir), *args], timeout=timeout, echo=False)
		if code != 0:
			raise RemoteError(f"git {' '.join(args[:2])} failed: {out.strip()[-400:]}")
		return out

	def fetch(self, url: str, tags: list[str]) -> None:
		self._git("init", "--quiet")
		self._git("remote", "add", "origin", url)
		refspecs = [f"refs/tags/{t}:refs/tags/{t}" for t in tags]
		self._git(
			"fetch",
			"--quiet",
			"--depth=1",
			"--filter=blob:none",
			"--no-tags",
			"origin",
			*refspecs,
			timeout=1200,
		)

	def changed(self, old: str, new: str) -> list[tuple[str, str]]:
		out = self._git("diff", "--no-renames", "--name-status", old, new)
		rows = []
		for line in out.splitlines():
			status, _, path = line.partition("\t")
			if path:
				rows.append((status.strip()[:1], path.strip()))
		return rows

	def show(self, ref: str, path: str) -> str | None:
		code, out = self.runner.run(
			["git", "-C", str(self.dir), "show", f"{ref}:{path}"], timeout=600, echo=False
		)
		return out if code == 0 else None


def _fields(doc_json: str | None) -> dict:
	try:
		data = json.loads(doc_json or "")
	except ValueError:
		return {}
	return data if isinstance(data, dict) else {}


def preflight(
	runner: Runner,
	installed: dict[str, Version],
	target: dict[str, Version],
	workdir: Path,
	custom: dict | None = None,
) -> dict:
	"""The report for moving from `installed` to `target`: {flags, notes, frappe_range}."""
	custom = custom or customizations()
	flags: list[str] = []
	notes: list[str] = []
	frappe_range = None
	field_order = set(custom["field_order"])
	docperm = set(custom["docperm"])
	anchors = {k: set(v) for k, v in custom["anchors"].items()}
	doctype_watch = custom["watched"].get("*doctype*", {})
	for app in APPS:
		old, new = installed[app].tag, target[app].tag
		if old == new:
			if app == "erpnext":
				git = Git(runner, workdir, app)
				git.fetch(f"{GIT_BASE}/{app}", [new])
				frappe_range = _frappe_range(git.show(new, "pyproject.toml"))
			continue
		if target[app].minor != installed[app].minor:
			notes.append(f"{app} moves to a new minor version: {installed[app]} -> {target[app]}.")
		else:
			notes.append(f"{app} moves {installed[app]} -> {target[app]} (patch releases only).")
		git = Git(runner, workdir, app)
		git.fetch(f"{GIT_BASE}/{app}", [old, new])
		changed = git.changed(old, new)
		notes.append(f"{app}: {len(changed)} files changed.")
		watched = custom["watched"].get(app, {})
		for status, path in changed:
			if path in watched:
				_check_watched(git, app, old, new, path, watched[path], flags, notes)
			parts = path.split("/")
			if (
				len(parts) >= 3
				and parts[-3] == "doctype"
				and parts[-1] == f"{parts[-2]}.py"
				and parts[-2] in doctype_watch
			):
				reasons = "; ".join(e["why"] for e in doctype_watch[parts[-2]])
				if status == "D":
					flags.append(f"{app}: {path} is deleted upstream, and {reasons}.")
				else:
					notes.append(
						f"{app}: {path} changed, and {reasons}; read its diff before relying on the override."
					)
			match = re.match(rf"^{app}/.+/doctype/([a-z0-9_]+)/\1\.json$", path)
			if match:
				_check_doctype(git, app, old, new, status, path, field_order, docperm, anchors, flags)
		_check_patches(git, app, old, new, flags)
		_check_apt(git, app, old, new, flags)
		if app == "erpnext":
			frappe_range = _frappe_range(git.show(new, "pyproject.toml"))
	# Not a flag: an approval cannot make ERPNext run on a Frappe it does not declare.
	refuse: list[str] = []
	if frappe_range is None:
		refuse.append(
			"could not read the Frappe versions ERPNext declares it supports ([tool.bench.frappe-dependencies])"
		)
	else:
		ok = satisfies(target["frappe"], frappe_range)
		if ok is False:
			refuse.append(
				f"ERPNext {target['erpnext']} declares frappe {frappe_range}, which {target['frappe']} is not"
			)
		elif ok is None:
			refuse.append(f"could not read ERPNext's declared Frappe range {frappe_range!r}")
		else:
			notes.append(
				f"ERPNext {target['erpnext']} declares frappe {frappe_range}; {target['frappe']} meets it."
			)
	return {"flags": flags, "notes": notes, "refuse": refuse, "frappe_range": frappe_range}


def _frappe_range(pyproject: str | None) -> str | None:
	if not pyproject:
		return None
	value = read_toml_value(pyproject, "tool.bench.frappe-dependencies", "frappe")
	strings = toml_strings(value)
	return strings[0] if strings else None


def _check_doctype(git, app, old, new, status, path, field_order, docperm, anchors, flags):
	before = _fields(git.show(old, path)) if status != "A" else {}
	after = _fields(git.show(new, path)) if status != "D" else {}
	name = after.get("name") or before.get("name") or ""
	if not name:
		return
	old_fields = {f.get("fieldname") for f in before.get("fields") or [] if f.get("fieldname")}
	new_fields = {f.get("fieldname") for f in after.get("fields") or [] if f.get("fieldname")}
	added, removed = sorted(new_fields - old_fields), sorted(old_fields - new_fields)
	if status == "D" and name in (field_order | docperm | set(anchors)):
		flags.append(f"{app}: the DocType {name} is deleted upstream, and we customize it.")
		return
	if name in field_order and (added or removed):
		words = []
		if added:
			words.append("adds " + ", ".join(added))
		if removed:
			words.append("removes " + ", ".join(removed))
		flags.append(
			f"{app}: {name} {' and '.join(words)}. We set {name}'s field order (property_setter.json), so "
			"new fields land wherever the old order puts them; check the form (as Project at 16.60, "
			"tests/test_project_budget_tab_layout.py)."
		)
	lost = sorted(anchors.get(name, set()) & set(removed))
	if lost:
		flags.append(
			f"{app}: {name} removes {', '.join(lost)}, which our Custom Fields are placed after (insert_after)."
		)
	if name in docperm and status == "M" and before.get("permissions") != after.get("permissions"):
		flags.append(
			f"{app}: {name}'s default permissions change, and we give it Custom DocPerms (custom_docperm.json)."
		)


def _patch_lines(text: str | None) -> set[str]:
	lines = set()
	for raw in (text or "").splitlines():
		line = raw.split("#", 1)[0].strip()
		if line and not line.startswith("["):
			lines.add(line)
	return lines


def _check_patches(git, app, old, new, flags):
	added = sorted(
		_patch_lines(git.show(new, f"{app}/patches.txt")) - _patch_lines(git.show(old, f"{app}/patches.txt"))
	)
	for entry in added:
		if entry.startswith("execute:"):
			source = entry
		else:
			source = git.show(new, entry.split()[0].replace(".", "/") + ".py") or ""
		hits = sorted({m.group(0) for m in PERMISSION_WORDS.finditer(source)}, key=str.lower)
		if hits:
			flags.append(f"{app}: new patch {entry} touches permissions ({', '.join(hits[:5])}).")


def _check_apt(git, app, old, new, flags):
	def packages(ref):
		return set(
			toml_strings(
				read_toml_value(git.show(ref, "pyproject.toml") or "", "deploy.dependencies.apt", "packages")
			)
		)

	extra = sorted(packages(new) - packages(old))
	if extra:
		flags.append(
			f"{app} {new} needs new OS packages: {', '.join(extra)}. Install them as root "
			"(sudo apt-get install ...) before the update; bench does not."
		)


def report_text(installed, target, pre, waiting, releases) -> str:
	"""The report as plain text, for the record and the email."""
	lines = [
		f"frappe  {installed['frappe']} -> {target['frappe']}",
		f"erpnext {installed['erpnext']} -> {target['erpnext']}",
		"",
	]
	if pre.get("refuse"):
		lines.append("REFUSED (approving does not override this):")
		lines.extend(f"- {reason}" for reason in pre["refuse"])
		lines.append("")
	if pre["flags"]:
		lines.append("FLAGGED:")
		lines.extend(f"- {flag}" for flag in pre["flags"])
	else:
		lines.append("Nothing flagged.")
	lines.append("")
	lines.extend(pre["notes"])
	notes_links = []
	for app in APPS:
		for r in sorted(releases.get(app, []), key=lambda r: r.version):
			if installed[app] < r.version <= target[app] and r.url:
				notes_links.append(f"- {app} {r.version}: {r.url}")
	if notes_links:
		lines += ["", "Release notes:", *notes_links]
	if waiting:
		lines += ["", "Newer releases still soaking:"]
		lines += [f"- {r.app} {r.version} (published {r.published:%Y-%m-%d %H:%M} UTC)" for r in waiting]
	return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# The run


@dataclasses.dataclass
class Config:
	project: str
	region: str
	build_id: str
	prod_vm: str
	prod_zone: str
	test_vm: str
	test_zone: str
	ssh_key: str
	dry_run: bool
	#: The commit of this repository the build runs ($COMMIT_SHA): the fixtures and hooks.py the
	#: pre-flight reads (customizations()). Prod must run the same commit (_prod_lags_main). Blank,
	#: or anything but a full commit, and main's tip is read from GitHub instead (main_tip).
	commit: str = ""

	@classmethod
	def from_env(cls, env=os.environ) -> Config:
		missing = [
			k for k in ("PROJECT_ID", "REGION", "PROD_VM", "PROD_ZONE", "SSH_KEY_FILE") if not env.get(k)
		]
		if missing:
			raise SystemExit(f"upstream_auto: missing settings: {', '.join(missing)}")
		return cls(
			project=env["PROJECT_ID"],
			region=env["REGION"],
			build_id=env.get("BUILD_ID", ""),
			prod_vm=env["PROD_VM"],
			prod_zone=env["PROD_ZONE"],
			test_vm=env.get("TEST_VM", ""),
			test_zone=env.get("TEST_ZONE", ""),
			ssh_key=env["SSH_KEY_FILE"],
			dry_run=(env.get("DRY_RUN", "").strip().lower() == "true"),
			commit=env.get("COMMIT", "").strip().lower(),
		)


class Outcome(Exception):
	"""Ends the run with one of the four final lines."""

	def __init__(self, kind: str, message: str):
		super().__init__(message)
		self.kind = kind
		self.message = message


def done(message):
	return Outcome("DONE", message)


def skipped(message):
	return Outcome("SKIPPED", message)


def attention(message):
	return Outcome("ATTENTION", message)


def failed(message):
	return Outcome("FAILED", message)


class Orchestrator:
	def __init__(self, config: Config, runner: Runner | None = None, now=None):
		self.config = config
		self.runner = runner or Runner()
		self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
		self.pair: dict | None = None
		self.record_name = ""
		self.recorded_status = ""
		self._build_start: dt.datetime | None = None
		# The mark of the half-finished update a run is finishing, or None: its commits and backup
		# are the record's way back, not the re-run's own.
		self._rerun_mark: dict | None = None
		# (commit, where it came from) once _build_commit has read it: GitHub is asked once a run.
		self._commit: tuple[str, str] | None = None

	# -- plumbing --------------------------------------------------------------------------

	def say(self, message: str) -> None:
		print(f"upstream_auto: {message}", flush=True)

	def gcloud(self, *args: str, timeout: int = 120) -> tuple[int, str]:
		return self.runner.run(
			["gcloud", *args, f"--project={self.config.project}"], timeout=timeout, echo=False
		)

	def ssh(
		self,
		vm: str,
		zone: str,
		command: str,
		*,
		stdin: str | None = None,
		timeout: int = SSH_TIMEOUT_S,
		echo=True,
	):
		return self.runner.run(
			[
				"gcloud",
				"compute",
				"ssh",
				f"deploy@{vm}",
				f"--zone={zone}",
				f"--project={self.config.project}",
				f"--ssh-key-file={self.config.ssh_key}",
				"--tunnel-through-iap",
				"--quiet",
				f"--command={command}",
			],
			timeout=timeout,
			stdin=stdin,
			echo=echo,
		)

	def build_url(self) -> str:
		if not self.config.build_id:
			return ""
		return (
			f"https://console.cloud.google.com/cloud-build/builds;region={self.config.region}/"
			f"{self.config.build_id}?project={self.config.project}"
		)

	# -- gates -----------------------------------------------------------------------------

	def builds_gate(self) -> str | None:
		"""Why another build keeps this one away, or None. A list that cannot be read keeps it
		away too, and says so as ATTENTION rather than SKIPPED: a role the build's service account
		lacks would otherwise skip every night in silence."""
		region = f"--region={self.config.region}"
		code, out = self.gcloud("builds", "list", region, "--ongoing", "--format=json")
		if code != 0:
			raise attention(
				"could not list the running Cloud Build builds (the build's service account needs cloudbuild.builds.list)"
			)
		try:
			ongoing = [b for b in json.loads(out or "[]") if b.get("id") != self.config.build_id]
		except ValueError:
			raise attention("could not read the running Cloud Build builds")
		if ongoing:
			names = ", ".join(sorted({_build_name(b) for b in ongoing}))
			return f"another build is running ({names})"
		since = (self._now() - dt.timedelta(minutes=DEPLOY_GAP_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
		code, out = self.gcloud(
			"builds", "list", region, f'--filter=finishTime>"{since}"', "--format=json", "--limit=20"
		)
		if code != 0:
			raise attention(
				"could not list the recent Cloud Build builds (the build's service account needs cloudbuild.builds.list)"
			)
		try:
			recent = [b for b in json.loads(out or "[]") if b.get("id") != self.config.build_id]
		except ValueError:
			raise attention("could not read the recent Cloud Build builds")
		if recent:
			names = ", ".join(sorted({_build_name(b) for b in recent}))
			return f"a build finished less than {DEPLOY_GAP_MINUTES} minutes ago ({names})"
		return None

	def vm_status(self, vm: str, zone: str) -> str:
		if not vm or not zone:
			return "NOT_CONFIGURED"
		code, out = self.gcloud(
			"compute", "instances", "describe", vm, f"--zone={zone}", "--format=value(status)"
		)
		return out.strip() if code == 0 and out.strip() else "NOT_FOUND"

	def state(self, vm: str, zone: str) -> dict:
		code, out = self.ssh(vm, zone, frappe_command("state"), echo=False)
		found = by_kind(out)
		if "bench" not in found:
			raise RemoteError(
				f"`bench_update.sh state` on {vm} gave no bench state (exit {code}): {out.strip()[-600:]}"
			)
		site = found.get("site") or {}
		if code != 0 or site.get("error") or "policy" not in site:
			raise RemoteError(
				f"`bench_update.sh state` on {vm} could not read ERPNext (exit {code}): "
				f"{site.get('error') or out.strip()[-600:]}"
			)
		warnings = [line.strip() for line in out.splitlines() if line.strip().startswith(SUDO_WARNINGS)]
		return {"bench": found["bench"], "site": site, "warnings": warnings}

	# -- the record on prod ----------------------------------------------------------------

	def record(self, status: str | None, *, log: str, **fields) -> bool:
		"""Write the Platform Update for this pair on prod. Returns whether it was written. A record
		that cannot be written is said in the log; the caller decides whether that stops the run
		(it does before any VM is touched: no install without its audit trail)."""
		if not self.pair:
			return False
		payload = {
			"pair": self.pair,
			"status": status,
			"log": log,
			"dry_run": self.config.dry_run,
			"fields": {k: v for k, v in fields.items() if v is not None},
		}
		payload["fields"].setdefault("build_id", self.config.build_id)
		payload["fields"].setdefault("build_url", self.build_url())
		try:
			code, out = self.ssh(
				self.config.prod_vm,
				self.config.prod_zone,
				frappe_command("record"),
				stdin=json.dumps(payload),
				echo=False,
			)
			result = by_kind(out).get("record") or {}
			if code != 0 or result.get("error") or not result.get("name"):
				self.say(
					f"could not write the Platform Update record (exit {code}): {result.get('error') or out.strip()[-400:]}"
				)
				return False
			self.record_name = result["name"]
			self.recorded_status = result.get("status", "")
			self.say(
				f"recorded {self.record_name}: {self.recorded_status}"
				+ (" (emailed)" if result.get("emailed") else "")
			)
			return True
		except Exception as exc:
			self.say(f"could not write the Platform Update record: {type(exc).__name__}: {exc}")
			return False

	# -- the health check ------------------------------------------------------------------

	def health(
		self,
		vm: str,
		zone: str,
		since: str,
		target: dict[str, Version],
		baseline_until: str | None = None,
		after_update: bool = False,
	) -> tuple[bool, str, dict]:
		"""Ask a VM how it is. The checks are the ones the 2026-11-23 outage would have failed:
		that day the ping and database reads worked while every page, /login included, errored and
		nothing reached the Error Log. So beside the ping: /login must answer 200, and one hashed
		bundle named in assets.json must be on disk and served."""
		subcommand = f"health {since}" + (f" {baseline_until}" if baseline_until else "")
		code, out = self.ssh(vm, zone, frappe_command(subcommand), echo=False, timeout=HEALTH_BUDGET_S)
		found = by_kind(out)
		web, assets, site = found.get("web") or {}, found.get("assets") or {}, found.get("health") or {}
		units = found.get("units") or {}
		problems = []
		if web.get("status") == 200 and "units" not in found:
			problems.append(
				f"{vm}'s bench_update.sh is older than main: its health check does not watch the bench's units"
			)
		elif web.get("status") == 200 or units:
			problems.extend(unit_watch_problems(units, after_update=after_update))
		if web.get("status") != 200:
			problems.append(
				f"the site did not answer /api/method/ping (last answer: {web.get('status', 'none')})"
			)
		elif web.get("login") != 200:
			problems.append(f"/login answered {web.get('login', 'nothing')}, not 200")
		if not assets.get("path"):
			problems.append(
				f"no bundle could be read from assets.json ({assets.get('error') or 'no answer'})"
			)
		elif not assets.get("on_disk"):
			problems.append(
				f"{assets['path']} is named in assets.json but is not on disk (did the build run?)"
			)
		elif assets.get("status") != 200:
			problems.append(f"{assets['path']} answered {assets.get('status')} through nginx, not 200")
		if site.get("error") or not site:
			problems.append(f"ERPNext could not be asked: {site.get('error') or out.strip()[-400:]}")
		else:
			versions = site.get("versions") or {}
			for app in APPS:
				if versions.get(app) != str(target[app]):
					problems.append(f"{app} reports {versions.get(app) or 'nothing'}, not {target[app]}")
			if site.get("deleted_doctypes"):
				problems.append(
					"DocTypes were deleted during the update (bench migrate force-deletes a DocType whose "
					f"controller fails to import): {', '.join(site['deleted_doctypes'])}"
				)
			new_kinds = site.get("new_error_kinds") or []
			if new_kinds:
				problems.append(
					"new kinds of Error Log appeared: "
					+ "; ".join(f"{k.get('method')} (x{k.get('count')})" for k in new_kinds[:5])
				)
		summary = "healthy" if not problems else "; ".join(problems)
		return (
			(not problems and code == 0),
			summary,
			{"web": web, "units": units, "assets": assets, "health": site},
		)

	# -- the whole run ---------------------------------------------------------------------

	def run(self) -> int:
		try:
			self._build_start = self._build_started()
			self._run()
		except Outcome as outcome:
			return self._finish(outcome)
		except Exception as exc:  # a bug here must still end on a line the alert sees
			kind = "FAILED" if self.recorded_status == RUNNING else "ATTENTION"
			if kind == "FAILED":
				self.record(
					FAILED, log=f"The run stopped on an error: {type(exc).__name__}: {exc}", result=str(exc)
				)
			return self._finish(Outcome(kind, f"{type(exc).__name__}: {exc}"))
		return self._finish(done("finished"))

	def _finish(self, outcome: Outcome) -> int:
		print(f"UPSTREAM-AUTO: {outcome.kind} {outcome.message}", flush=True)
		return 0 if outcome.kind in ("DONE", "SKIPPED") else 1

	def _run(self) -> None:
		cfg = self.config
		self.say(
			f"build {cfg.build_id or '(none)'}; {'DRY RUN, nothing will be installed' if cfg.dry_run else 'live run'}"
		)
		try:
			reason = self.builds_gate()
		except Outcome:
			if not cfg.dry_run:
				raise
			reason = None
		if reason and not cfg.dry_run:
			raise skipped(reason)
		try:
			prod = self.state(cfg.prod_vm, cfg.prod_zone)
		except RemoteError as exc:
			raise attention(f"could not read prod's state: {exc}") from exc
		policy, runs = prod["site"]["policy"], prod["site"].get("runs") or []
		notes: list[str] = []
		if not policy.get("enabled") and not cfg.dry_run:
			raise skipped("automatic updates are switched off (Platform Update Settings)")
		blocker = next((r for r in runs if r.get("status") in BLOCKING), None)
		if blocker and not cfg.dry_run:
			if blocker.get("status") == RUNNING:
				# Nothing ever leaves a record Running on purpose: a build that ended there was killed
				# (a timeout, a cancel, a lost VM), and it must reach a person, not skip each night.
				raise attention(
					f"{blocker.get('name')} is still Running from a build that ended without finishing; "
					"read that build's log, check prod's versions, then press Retry or Skip on it"
				)
			raise skipped(
				f"{blocker.get('name')} is {blocker.get('status')}; nothing installs until it is retried or skipped"
			)
		busy = self._busy(prod)
		if busy and not cfg.dry_run:
			raise skipped(busy)
		unit_problem = self._units(prod)
		if unit_problem:
			kind, why = unit_problem
			if not cfg.dry_run:
				raise Outcome(kind, why)
			notes.append(f"Prod: {why}.")
		if prod.get("warnings"):
			why = "the deploy account reaches more than its narrow sudo rules allow: " + "; ".join(prod["warnings"])
			if not cfg.dry_run:
				raise attention(why)
			notes.append(f"Prod: {why}.")
		dirty = self._dirty(prod)
		if dirty:
			if not cfg.dry_run:
				raise attention(f"{dirty}; `bench_update.sh upstream` would refuse, so nothing was started")
			notes.append(f"Prod: {dirty}.")

		code, db = self._installed(prod), self._db_versions(prod)
		drift = self._other_app_drift(prod)
		if drift:
			raise attention(
				f"prod's code and database disagree for {drift}: a deploy's migrate did not finish. Re-run "
				"app-deploy-prod (infra/README.md, section 13), then the next run goes on"
			)
		installed, forced = code, None
		marker = prod["bench"].get("upstream") or {}
		if marker.get("phase") == "unreadable":
			raise attention(
				"upstream-auto/upstream-state on prod cannot be read; look at it before anything installs"
			)
		commits = {
			app: ((prod["bench"].get("apps") or {}).get(app) or {}).get("commit") or "" for app in APPS
		}
		unfinished, why, marked_at, named = None, "", None, None
		if marker.get("phase") == "started":
			try:
				unfinished = {app: Version.parse(marker[app]) for app in APPS}
				marked_at = _mark_time(marker.get("at"))
			except (KeyError, ValueError) as exc:
				raise attention(f"upstream-auto/upstream-state on prod names no release pair: {exc}") from exc
			named = _named(runs, {app: unfinished[app].tag for app in APPS})
			was = {app: marker.get(f"was_{app}") or "" for app in APPS}
			started = f"frappe {marker['frappe']}, erpnext {marker['erpnext']}, started {marker.get('at')}"
			if all(was.values()) and commits == was and code == db:
				# A restore: the code is back on the commits that update started from, and the
				# database agrees with it. The mark is stale; the next `upstream` replaces it.
				self.say(
					f"the last `bench_update.sh upstream` ({started}) was rolled back; its mark is stale"
				)
				unfinished = None
			elif code == db == unfinished and (named or {}).get("status") == SUCCEEDED:
				# Installed and recorded, but its `finished` mark was never written (a full disk, say).
				self.say(
					f"the last `bench_update.sh upstream` ({started}) finished: {named.get('name')} is Succeeded"
				)
				unfinished = None
			else:
				why = (
					f"the last `bench_update.sh upstream` ({started}) switched the code and never finished: "
					"its migrate, an after_migrate hook or its build failed"
				)
		elif code != db:
			unfinished = code
			why = (
				f"prod's code and database disagree (code frappe {code['frappe']} / erpnext {code['erpnext']}, "
				f"database {db['frappe']} / {db['erpnext']}): something switched the code and did not finish "
				"its migrate"
			)
		if unfinished:
			tags = {app: unfinished[app].tag for app in APPS}
			named = named or _named(runs, tags)
			decision = None
			if marked_at and named and named.get("status") == APPROVED and not cfg.dry_run:
				decision = self._decided_after(named, marked_at, prod)
			if not decision:
				raise attention(f"{why}. {_what_to_press(named, tags, marked=marked_at is not None)}")
			self.say(
				f"{why}; {named.get('name')} is approved ({decision}), so `upstream` runs again with its tags"
			)
			installed = {app: _version_or(named.get(f"{app}_from"), db[app]) for app in APPS}
			forced = unfinished
			self._rerun_mark = marker

		# Prod behind main holds the run, but only here: a crash loop, wide sudo, a dirty tree, drift,
		# an unreadable mark or an unfinished update must still reach the alert while a deploy waits
		# for approval, not end SKIPPED in silence. An approved Retry is not held. It finishes prod's
		# half-switched frappe and erpnext with the tags a person approved after the failure, and this
		# app is not moved by `upstream`; leaving prod half-updated until a merge is approved is worse.
		lag = self._prod_lags_main(prod)
		if lag:
			kind, why = lag
			if forced:
				self.say(f"{why}; this run is an approved Retry of an unfinished update, so it goes on")
				notes.append(
					f"Prod: {why}. This run is an approved Retry of an unfinished update, so it went on; "
					"its pre-flight report describes main's customizations, not prod's."
				)
			elif not cfg.dry_run:
				raise Outcome(kind, why)
			else:
				notes.append(f"Prod: {why}.")

		if forced:
			target = forced
			releases: dict[str, list[Release]] = {app: [] for app in APPS}
			waiting: list[Release] = []
		else:
			try:
				pins = {
					app: Version.parse(policy[f"pin_{app}"]) if policy.get(f"pin_{app}") else None
					for app in APPS
				}
				soak = int(policy.get("soak_days") if policy.get("soak_days") is not None else 2)
			except (ValueError, TypeError) as exc:
				raise attention(
					f"Platform Update Settings has a pin or soak this cannot read: {exc}"
				) from exc
			releases = self._releases()
			now = self._now()
			candidates = {app: eligible(releases[app], now, soak, pins[app]) for app in APPS}
			target = choose_pair(installed, candidates)
			waiting = [r for app in APPS for r in not_yet_soaked(releases[app], now, soak, target[app])]
			for r in waiting:
				self.say(
					f"{r.app} {r.version} is still soaking (published {r.published:%Y-%m-%d %H:%M} UTC, {soak} days)"
				)
			if target == installed:
				if cfg.dry_run:
					ok, summary, _ = self.health(
						cfg.prod_vm, cfg.prod_zone, _since(prod["site"].get("now")), installed
					)
					raise done(
						f"dry run: up to date (frappe {installed['frappe']}, erpnext {installed['erpnext']}); "
						f"the health check as it runs now: {summary}"
					)
				raise done(f"up to date: frappe {installed['frappe']}, erpnext {installed['erpnext']}")
		self.pair = {
			"frappe_from": installed["frappe"].tag,
			"frappe_to": target["frappe"].tag,
			"erpnext_from": installed["erpnext"].tag,
			"erpnext_to": target["erpnext"].tag,
		}
		self.say(
			f"candidate: frappe {installed['frappe']} -> {target['frappe']}, erpnext {installed['erpnext']} -> {target['erpnext']}"
		)
		existing = self._existing(runs)
		status = existing.get("status") or ""
		if status == SKIPPED and not cfg.dry_run:
			raise skipped(f"{existing.get('name')} was skipped by hand; waiting for a newer release")

		with tempfile.TemporaryDirectory(prefix="upstream-auto-") as work:
			try:
				pre = preflight(self.runner, installed, target, Path(work))
			except RemoteError as exc:
				raise attention(f"the pre-flight report could not be made: {exc}") from exc
		report = report_text(installed, target, pre, waiting, releases)
		if notes:
			report += "\n\n" + "\n".join(notes)
		print(report, flush=True)
		flagged = int(bool(pre["flags"]))
		if pre["refuse"]:
			# Not a flag: approving cannot override it. ERPNext says which Frappe it runs on.
			refusal = "; ".join(pre["refuse"])
			if not cfg.dry_run:
				self.record(
					None if status == APPROVED else WAITING,
					log=f"Refused: {refusal}",
					hold_reason=f"Refused (approving does not override this): {refusal}",
					preflight_report=report,
					flagged=flagged,
				)
			raise attention(f"refused: {refusal}")
		approved = status == APPROVED
		without_test = approved and bool(existing.get("without_test"))
		holds = []
		if pre["flags"] and policy.get("hold_flagged"):
			holds.append("the pre-flight report flagged it")
		if policy.get("approve_each"):
			holds.append("every release waits for approval (Platform Update Settings)")

		if cfg.dry_run:
			would = "wait for approval: " + "; ".join(holds) if holds and not approved else "install"
			ok, summary, _ = self.health(
				cfg.prod_vm, cfg.prod_zone, _since(prod["site"].get("now")), installed
			)
			self.record(
				DRY_RUN,
				log=f"Dry run: this release would {would}. The health check as it runs now on prod: {summary}.",
				preflight_report=report,
				flagged=flagged,
			)
			raise done(f"dry run: would {would}; the health check as it runs now: {summary}")
		if holds and not approved:
			self.record(
				WAITING,
				log="Held: " + "; ".join(holds) + ".",
				hold_reason="; ".join(holds),
				preflight_report=report,
				flagged=flagged,
			)
			raise done("waiting for approval: " + "; ".join(holds))
		window = self._window(prod, policy)
		if window:
			if status not in (APPROVED, WAITING):
				self.record(QUEUED, log=f"Not started: {window}.", preflight_report=report, flagged=flagged)
			raise skipped(window)
		back = APPROVED if approved else QUEUED

		# Test first, except for a run that finishes prod's own interrupted update: the test stage
		# ran (or a person waived it) when that update started, and the test VM cannot show what
		# prod's half-finished state will do.
		test_result = None
		if forced:
			test_result = (
				"not run: this run finishes prod's interrupted update of the same pair, which the test "
				"stage cannot reproduce"
			)
		elif (test_status := self.vm_status(cfg.test_vm, cfg.test_zone)) != "RUNNING":
			hold_for_test = (policy.get("test_policy") or TEST_HOLD) == TEST_HOLD
			if hold_for_test and not without_test:
				self.record(
					WAITING,
					log=f"Held: the test VM is {test_status}, so the release could not be tried there first.",
					hold_reason=f"test VM {test_status}; Approve sends it to prod untested",
					preflight_report=report,
					flagged=flagged,
				)
				raise done(f"waiting for approval: the test VM is {test_status}")
			test_result = f"not run: the test VM is {test_status}" + (
				" (approved for prod without test)" if without_test else ""
			)
		# No install without its audit trail: the Running record is written before any VM is touched,
		# and a person's Skip that landed meanwhile wins.
		written = self.record(
			RUNNING,
			log="Started.",
			preflight_report=report,
			flagged=flagged,
			started=1,
			test_result=test_result,
		)
		if not written:
			raise attention("the Running record could not be written on prod, so nothing was started")
		if self.recorded_status != RUNNING:
			raise skipped(f"{self.record_name} is {self.recorded_status}; nothing was started")
		baseline = _since(existing.get("first_started_on")) if existing.get("first_started_on") else None
		if test_result is None:
			test_result = self._update_one(
				"test", cfg.test_vm, cfg.test_zone, target, back, baseline=baseline
			)
			self.record(RUNNING, log=f"Test: {test_result}", test_result=test_result)

		# Then prod, after every gate again from a fresh read: the test run took time, and a person
		# may have switched the automation off or skipped this release meanwhile.
		try:
			reason = self.builds_gate()
		except Outcome as outcome:
			self.record(back, log=f"Prod not started: {outcome.message}.")
			raise
		if reason:
			self.record(back, log=f"Prod not started: {reason}.")
			raise skipped(f"prod not started: {reason}")
		try:
			prod = self.state(cfg.prod_vm, cfg.prod_zone)
		except RemoteError as exc:
			self.record(back, log=f"Prod not started: its state could not be read: {exc}")
			raise attention(f"could not read prod's state before updating it: {exc}") from exc
		fresh = self._existing(prod["site"].get("runs") or [])
		if fresh.get("status") == SKIPPED:
			self.record(None, log="Prod not started: the release was skipped by hand during the test stage.")
			raise skipped("prod not started: the release was skipped by hand during the test stage")
		# Each reason keeps its own kind, as at the first check: waiting things are SKIPPED, but a
		# dirty tree or a crash loop found now needs a person just as much as one found then.
		why, kind = None, "SKIPPED"
		if not prod["site"]["policy"].get("enabled"):
			why = "automatic updates were switched off during the test stage"
		why = why or self._window(prod, prod["site"]["policy"]) or self._busy(prod)
		if not why:
			dirty = self._dirty(prod)
			if dirty:
				why, kind = f"{dirty}; `bench_update.sh upstream` would refuse", "ATTENTION"
		if not why:
			unit_problem = self._units(prod)
			if unit_problem:
				kind, why = unit_problem
		if not why and not forced:
			# A prod deploy approved during the test stage moves prod off the commit the pre-flight read.
			lag = self._prod_lags_main(prod)
			if lag:
				kind, why = lag
		if not why and (self._installed(prod), self._db_versions(prod)) != (code, db):
			why = "prod's versions changed while test was updated"
		left = BUILD_TIMEOUT_S - (self._now() - (self._build_start or self._now())).total_seconds()
		if not why and left < UPDATE_TIMEOUT_S + HEALTH_BUDGET_S + RECORD_MARGIN_S:
			why = f"only {int(left)} s of the build's {BUILD_TIMEOUT_S} s are left, too few for prod's update"
		if why:
			self.record(back, log=f"Prod not started: {why}.")
			raise Outcome(kind, f"prod not started: {why}")
		prod_result = self._update_one(
			"prod", cfg.prod_vm, cfg.prod_zone, target, back, since=prod["site"].get("now"), baseline=baseline
		)
		self.record(SUCCEEDED, log=f"Prod: {prod_result}", prod_result=prod_result, finished=1)
		raise done(f"installed frappe {target['frappe']} and erpnext {target['erpnext']}")

	def _update_one(
		self, where: str, vm: str, zone: str, target, back: str, since: str | None = None, baseline=None
	) -> str:
		"""Update one VM and check it. Returns the result line, or records what happened and ends
		the run: a refusal before anything changed is "not started" (the record goes back to
		`back`, the run ends ATTENTION); anything after the switch is a failure."""
		if since is None:
			try:
				since = self.state(vm, zone)["site"].get("now")
			except RemoteError as exc:
				self.record(back, log=f"{where}: not started, its state could not be read: {exc}")
				raise attention(f"{where}: not started, its state could not be read: {exc}") from exc
		since = _since(since)
		self.say(f"updating {where} ({vm}) to frappe {target['frappe']} and erpnext {target['erpnext']}")
		code, out = self.ssh(
			vm, zone, update_command(target["frappe"].tag, target["erpnext"].tag), timeout=UPDATE_TIMEOUT_S
		)
		details, facts_line = self._way_back(where, update_facts(out))
		tail = "\n".join(out.strip().splitlines()[-25:])
		if code != 0:
			refused = not_started(out)
			if refused:
				self.record(back, log=f"{where}: not started, nothing was changed: {refused}\n{tail}")
				raise attention(f"{where}: the update did not start, nothing was changed: {refused}")
			result = f"the update failed on {where} (exit {code})"
			self.record(
				FAILED,
				log=f"{where}: {result}.{facts_line}\n{tail}",
				result=result,
				finished=1,
				**{f"{where}_result": result},
				**details,
			)
			raise failed(result)
		ok, summary, health = self.health(vm, zone, since, target, baseline_until=baseline, after_update=True)
		if not ok:
			result = f"updated, but the health check failed on {where}: {summary}"
			self.record(
				FAILED,
				log=f"{where}: {result}.{facts_line}",
				result=result,
				health=json.dumps(health, indent=1),
				finished=1,
				**{f"{where}_result": result},
				**details,
			)
			raise failed(result)
		if where == "prod":
			self.record(
				RUNNING,
				log=f"{where}: updated and healthy.{facts_line}",
				health=json.dumps(health, indent=1),
				**details,
			)
		return f"updated and healthy ({target['frappe'].tag} / {target['erpnext'].tag})"

	def _way_back(self, where: str, facts: dict) -> tuple[dict, str]:
		"""The record's way back from an update's output, and a log line for the rest. Only prod's
		backup and commits are prod's way back: the test VM's go to the log, or a Retry after a test
		failure would keep them as prod's. A run that finishes a half-finished prod update sends its
		mark's commits and backup instead of its own, which are the switched commits and a backup of
		the half-migrated database, and says it is a re-run, so the record keeps what it has."""
		commits = ", ".join(f"{a} {c}" for a, c in sorted(facts["previous"].items()))
		if where != "prod":
			line = f" The {where} VM's own backup: {facts['backup_dir'] or 'not named'}; commits before: {commits or 'not named'}."
			return {}, line
		mark = self._rerun_mark
		if not mark:
			return {"backup_dir": facts["backup_dir"] or None, "previous_commits": commits or None}, ""
		first_commits = (
			f"erpnext {mark['was_erpnext']}, frappe {mark['was_frappe']}"
			if mark.get("was_frappe") and mark.get("was_erpnext")
			else None
		)
		first_backup = (
			f"{facts['backup_dir'].rsplit('/', 1)[0]}/{mark['backup']}"
			if mark.get("backup") and "/" in facts["backup_dir"]
			else None
		)
		line = (
			" A re-run over the half-finished update: the way back is still the first attempt's. This "
			f"run's own backup, of the half-migrated database, is {facts['backup_dir'] or 'not named'}."
		)
		return {"backup_dir": first_backup, "previous_commits": first_commits, "rerun": 1}, line

	def _existing(self, runs: list[dict]) -> dict:
		if not self.pair:
			return {}
		return next(
			(
				r
				for r in runs
				if r.get("frappe_to") == self.pair["frappe_to"]
				and r.get("erpnext_to") == self.pair["erpnext_to"]
			),
			{},
		)

	def _installed(self, state: dict) -> dict[str, Version]:
		"""The versions the code on disk declares (what bench_update.sh's downgrade check reads)."""
		apps = state["bench"].get("apps") or {}
		try:
			return {app: Version.parse((apps.get(app) or {}).get("version", "")) for app in APPS}
		except ValueError as exc:
			raise attention(f"could not read the installed versions: {exc}") from exc

	def _db_versions(self, state: dict) -> dict[str, Version]:
		"""The versions the database was last migrated to (`tabInstalled Application`, which every
		migrate that gets far enough rewrites)."""
		installed = state["site"].get("installed") or {}
		try:
			return {app: Version.parse(installed.get(app) or "") for app in APPS}
		except ValueError as exc:
			raise attention(f"could not read tabInstalled Application's versions: {exc}") from exc

	def _build_started(self) -> dt.datetime:
		"""When Cloud Build started this build. Its timeout runs from then, not from this script,
		which starts after the image pull and the source fetch."""
		if self.config.build_id:
			code, out = self.gcloud(
				"builds",
				"describe",
				self.config.build_id,
				f"--region={self.config.region}",
				"--format=value(startTime)",
			)
			if code == 0 and out.strip():
				try:
					return parse_time(out.strip())
				except ValueError:
					pass
			self.say("could not read this build's start time; counting the build's budget from now")
		return self._now()

	def _decided_after(self, named: dict, marked_at: dt.datetime, prod: dict) -> str | None:
		"""Why this run may run `upstream` again over a half-finished pair, or None: only a person's
		Approve or Retry pressed after the mark, that is, with that update's failure known. A failure
		of this automation's own leaves the record Failed (or Running, when the build was killed), so
		it always takes a Retry; an approval given before someone else's run of the pair failed (the
		manual trigger, a person) is not a decision about that failure.

		The record's time is the site's clock, and the mark's is UTC. The site's offset is read from
		its own clock against this one, to the quarter hour."""
		site_now = _site_naive(prod["site"].get("now"))
		if site_now is None:
			return None
		offset = round((site_now - self._now().replace(tzinfo=None)).total_seconds() / 900) * 900
		approved = _site_to_utc(named.get("approved_on"), offset)
		if approved and approved > marked_at:
			return "a person approved it after that update stopped"
		return None

	@staticmethod
	def _units(state: dict) -> tuple[str, str] | None:
		"""Whether the bench's units are settled: (kind, why) when not. A unit that restarted itself
		recently may be crash-looping, and a migrate started then loses Redis partway; one a person or a
		deploy restarted only needs time."""
		if "units" not in state["bench"]:
			return (
				"ATTENTION",
				"prod's bench_update.sh is older than main: its `state` reports no systemd units (deploy main first)",
			)
		units = state["bench"].get("units")
		if not units:
			return ("ATTENTION", "the bench's systemd units could not be read on prod")
		closed, settling = [], []
		for unit in units:
			name, up, restarts = unit.get("unit"), unit.get("active_for_s", -1), unit.get("restarts", -1)
			if unit.get("active") != "active":
				closed.append(f"{name} is {unit.get('active')} on prod")
			elif up < 0 or restarts < 0:
				closed.append(f"{name}'s uptime or restart count could not be read on prod")
			elif up < RECENT_RESTART_S and restarts > 0:
				closed.append(
					f"{name} restarted itself ({restarts} automatic restarts) and has been up only "
					f"{up // 60} min: a crash loop? Read `journalctl -u {name}` (in UTC) before anything installs"
				)
			elif up < RECENT_RESTART_S:
				settling.append(f"{name} was restarted {up // 60} min ago; waiting for it to settle")
		if closed:
			return ("ATTENTION", "; ".join(closed))
		if settling:
			return ("SKIPPED", "; ".join(settling))
		return None

	@staticmethod
	def _other_app_drift(state: dict) -> str:
		"""Apps other than frappe and erpnext whose code and database versions differ, as text."""
		code = state["bench"].get("versions") or {}
		db = state["site"].get("installed") or {}
		drift = [
			f"{app} (code {code[app]}, database {version})"
			for app, version in sorted(db.items())
			if app not in APPS and code.get(app) and version and code[app] != version
		]
		return ", ".join(drift)

	@staticmethod
	def _busy(state: dict) -> str | None:
		if state["bench"].get("lock") != "free":
			return "the bench's lock is held (a deploy or an update by hand is running)"
		if state["bench"].get("busy"):
			return f"{state['bench']['busy']} on prod"
		if state["site"].get("offsite_backup_running"):
			return "the offsite backup is running"
		return None

	def _prod_lags_main(self, state: dict) -> tuple[str, str] | None:
		"""(kind, why) when prod does not run the commit of this app that this build checked out.

		The pre-flight judges a release against this checkout's fixtures and hooks.py, which is main's
		tip. Since v1.877.0 a merge reaches prod only once someone approves its app-deploy-prod build,
		so prod can be behind main for hours, and a report about main's customizations would then not
		be a report about prod's. That is the normal state while a deploy waits, so it is SKIPPED; a
		commit that cannot be read on either side is ATTENTION, since nothing can then be judged."""
		want, _ = self._build_commit()
		have = str(state["bench"].get("app_commit") or "")
		if not COMMIT_RE.match(want):
			return (
				"ATTENTION",
				"this build names no commit of erpnext_enhancements (COMMIT_SHA is blank) and the tip of "
				"main could not be read from GitHub, so it cannot tell whether prod runs the code its "
				"pre-flight reads",
			)
		if not COMMIT_RE.match(have):
			return (
				"ATTENTION",
				"prod does not report which commit of erpnext_enhancements it runs (its bench_update.sh "
				"predates v1.877.0, or the checkout cannot be read), so the pre-flight cannot be matched to it",
			)
		if have != want:
			return (
				"SKIPPED",
				f"prod runs erpnext_enhancements {have[:7]} and main is at {want[:7]}: a merged change is "
				'waiting for its prod approval (infra/WORKFLOW.md, "Approving a prod deploy"). The '
				"pre-flight reads main's fixtures and hooks, so nothing installs until prod runs main's tip",
			)
		return None

	def _build_commit(self) -> tuple[str, str]:
		"""(commit, where it came from): the build's $COMMIT_SHA, or, when that is blank, main's tip
		read from GitHub. The Pub/Sub trigger that starts this build builds `main` from
		source_to_build, and whether Cloud Build fills $COMMIT_SHA there was not known when this was
		written; the log line _prod_lags_main writes says which path a run took. The tip can be newer
		than the checkout only if main moved in the build's first seconds, and then prod is behind it
		too, unless a prod deploy finished in those same seconds, so the fallback errs to SKIPPED.
		Read once a run, and logged then."""
		if self._commit is None:
			if COMMIT_RE.match(self.config.commit):
				self._commit = (self.config.commit, "the build's COMMIT_SHA")
			else:
				tip = main_tip(
					self.runner, project=self.config.project, region=self.config.region, say=self.say
				)
				self._commit = (
					(tip, "COMMIT_SHA is blank, so main's tip, read from GitHub")
					if tip
					else ("", "COMMIT_SHA is blank, and main's tip could not be read from GitHub")
				)
			want, source = self._commit
			self.say(f"this build's commit of erpnext_enhancements: {want[:7] or 'none'} ({source})")
		return self._commit

	@staticmethod
	def _dirty(state: dict) -> str | None:
		dirty = state["bench"].get("dirty") or {}
		parts = [
			f"apps/{app} has changes to tracked files ({', '.join(files[:5])})"
			for app, files in dirty.items()
			if files
		]
		return "; ".join(parts) or None

	def _releases(self) -> dict[str, list[Release]]:
		out = {}
		for app in APPS:
			try:
				out[app] = releases_from_api(
					app,
					json.loads(
						self.runner.http_get(GITHUB_API.format(app=app), accept="application/vnd.github+json")
					),
				)
				continue
			except (urllib.error.URLError, ValueError, OSError) as exc:
				self.say(
					f"GitHub's releases API did not answer for {app} ({exc}); reading the releases feed instead"
				)
			try:
				out[app] = releases_from_atom(
					app, self.runner.http_get(GITHUB_ATOM.format(app=app), accept="application/atom+xml")
				)
			except (urllib.error.URLError, ET.ParseError, ValueError, OSError) as exc:
				raise attention(f"could not read {app}'s releases from GitHub: {exc}") from exc
		return out

	def _window(self, state: dict, policy: dict) -> str | None:
		"""Why it is not time to start an update, by the site's own clock, or None."""
		now = (state["site"].get("now") or "")[11:19]
		start, end = (
			(policy.get("window_start") or "02:30:00")[:8],
			(policy.get("window_end") or "05:00:00")[:8],
		)
		if len(now) != 8:
			return "the site's clock could not be read"
		if not (start <= now < end):
			return f"outside the update window ({start}-{end} site time; it is {now})"
		return None


def unit_watch_problems(units: dict, *, after_update: bool = True) -> list[str]:
	"""What the health check's watch of the bench's units says is wrong, from bench_update.sh's
	`units` line: a unit that is not active, one that restarted itself during the watch, or, after an
	update, at all since the update's own restart (which set its count to 0), or one that came up
	again during the watch. Every unit is reported, not only the first."""
	before = {u.get("unit"): u for u in units.get("before") or []}
	after = units.get("after") or []
	if not after:
		return ["the bench's systemd units could not be read after the update"]
	problems = []
	for unit in after:
		name, was = unit.get("unit"), before.get(unit.get("unit")) or {}
		restarts = unit.get("restarts", -1)
		if unit.get("active") != "active":
			problems.append(f"{name} is {unit.get('active')}")
		elif restarts < 0 or unit.get("active_for_s", -1) < 0:
			problems.append(f"{name}'s restart count or uptime could not be read after the update")
		elif restarts > was.get("restarts", -1) >= 0:
			problems.append(
				f"{name} restarted itself during the {units.get('watched_s')} s watch "
				f"({was.get('restarts')} -> {restarts} automatic restarts)"
			)
		elif restarts > 0 and after_update:
			# The update's own restart set the count to 0, so any restart since is the unit's own. A
			# dry run's look at prod as it stands has no such restart: an old count means nothing.
			problems.append(
				f"{name} restarted itself after the update's restart ({restarts} automatic restarts)"
			)
		elif 0 <= unit.get("active_for_s", -1) < was.get("active_for_s", -1):
			problems.append(f"{name} started again during the {units.get('watched_s')} s watch")
	return problems


def _what_to_press(named: dict | None, tags: dict[str, str], *, marked: bool = True) -> str:
	"""What settles an unfinished update, named for the record's status. `marked` is whether
	`bench_update.sh upstream` left its mark: without one, nothing says who switched the code, and
	only a person can finish it."""
	by_hand = (
		f"finish it by hand with `bench_update.sh upstream {tags['frappe']} {tags['erpnext']}`, or restore "
		"(infra/README.md, section 13)"
	)
	clear = (
		" If it was restored or finished some other way, run `bench_update.sh clear-mark` on prod."
		if marked
		else ""
	)
	if not marked:
		return (
			"No mark from `bench_update.sh upstream` says how this happened (a migrate by hand, or a VM "
			f"script older than main): {by_hand}"
		)
	if named is None:
		return f"No Platform Update names that pair: {by_hand}.{clear}"
	status = named.get("status")
	if status in (FAILED, RUNNING):
		return f"Press Retry on {named.get('name')} to run `upstream` again with the same tags, or restore.{clear}"
	if status in (WAITING, QUEUED, DRY_RUN):
		return f"Press Approve on {named.get('name')} to run `upstream` again with the same tags, or restore.{clear}"
	if status == APPROVED:
		return (
			f"{named.get('name')} was approved before that update stopped, so that approval is not a "
			f"decision about its failure and no button reruns it: {by_hand}.{clear}"
		)
	return f"{named.get('name')} is {status}, so no button reruns it: {by_hand}.{clear}"


def _named(runs: list[dict], tags: dict[str, str]) -> dict | None:
	"""The Platform Update for a release pair, from `state`'s list, or None."""
	return next(
		(r for r in runs if r.get("frappe_to") == tags["frappe"] and r.get("erpnext_to") == tags["erpnext"]),
		None,
	)


def _mark_time(text: str | None) -> dt.datetime:
	"""The time in `upstream`'s mark (UTC, `20261201T094600Z`)."""
	return dt.datetime.strptime(text or "", "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)


def _site_naive(text: str | None) -> dt.datetime | None:
	"""A time from the site (its clock, no zone: `2026-12-01 02:45:10.123456`), or None."""
	match = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", str(text or ""))
	return dt.datetime.fromisoformat(f"{match.group(1)} {match.group(2)}") if match else None


def _site_to_utc(text: str | None, offset_s: int) -> dt.datetime | None:
	naive = _site_naive(text)
	if naive is None:
		return None
	return (naive - dt.timedelta(seconds=offset_s)).replace(tzinfo=dt.timezone.utc)


def _version_or(text: str | None, fallback: Version) -> Version:
	try:
		return Version.parse(text or "")
	except ValueError:
		return fallback


def _build_name(build: dict) -> str:
	subs = build.get("substitutions") or {}
	return subs.get("TRIGGER_NAME") or build.get("buildTriggerId") or build.get("id", "?")


def _since(site_now: str | None) -> str:
	"""The site's clock, as the `health` subcommand takes it (YYYY-MM-DDTHH:MM:SS)."""
	match = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", site_now or "")
	if not match:
		raise RemoteError(f"the site's clock could not be read: {site_now!r}")
	return f"{match.group(1)}T{match.group(2)}"


# ---------------------------------------------------------------------------------------------


def main(argv=None) -> int:
	parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
	sub = parser.add_subparsers(dest="command", required=True)
	sub.add_parser("run", help="what the trigger runs")
	pick = sub.add_parser("pick", help="print the pair the rules choose, from GitHub's releases")
	pick.add_argument("--installed", nargs=2, metavar=("FRAPPE", "ERPNEXT"), required=True)
	pick.add_argument("--soak-days", type=int, default=2)
	args = parser.parse_args(argv)
	# A remote line in a character the build's locale cannot print must not end the run.
	for stream in (sys.stdout, sys.stderr):
		if hasattr(stream, "reconfigure"):
			stream.reconfigure(errors="replace")
	if args.command == "run":
		return Orchestrator(Config.from_env()).run()
	runner = Runner()
	installed = {"frappe": Version.parse(args.installed[0]), "erpnext": Version.parse(args.installed[1])}
	now = dt.datetime.now(dt.timezone.utc)
	releases = {
		app: releases_from_api(
			app, json.loads(runner.http_get(GITHUB_API.format(app=app), accept="application/vnd.github+json"))
		)
		for app in APPS
	}
	target = choose_pair(installed, {app: eligible(releases[app], now, args.soak_days, None) for app in APPS})
	print(json.dumps({app: target[app].tag for app in APPS}))
	return 0


if __name__ == "__main__":
	sys.exit(main())
