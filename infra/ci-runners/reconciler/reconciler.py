"""CI runner reconciler: keeps one-job runner VMs matched to the CI jobs waiting for them.

Cloud Scheduler calls ``POST /reconcile`` once a minute. Each pass:
1. counts the jobs queued for the runner label in the watched repositories (GitHub's API);
2. lists the organization's runners whose names this creates, and the runner VMs in this project;
3. works out, in ``plan()``, which VMs and registrations are finished or stuck and how many new
   VMs the queue needs, up to ``MAX_RUNNERS``;
4. deletes the finished ones and creates the new ones. Each new VM gets a single-use JIT config
   that GitHub mints for that VM's name alone, runs one job, and powers itself off.

Nothing is left running when nothing is queued: scale to zero is the default.

Security, the short version (infra/ci-runners/README.md has the long one):
- This runs as its own service account in the runners' own Google Cloud project. Its custom role can
  create, list and delete VMs there and use the one subnet. It cannot attach a service account to a
  VM, and it has no access to any other project.
- The VMs it creates get **no service account**, so a job on one can reach no Google Cloud API.
- It reads one secret, the GitHub App's private key, from Secret Manager. The key signs a JWT for ten
  minutes at most. The JWT is exchanged for an installation token narrowed to two permissions:
  Actions read and the organization's self-hosted runners.
- Nothing it logs contains the key, a token or a JIT config. ``tests/test_ci_runners.py`` runs whole
  passes with marked fakes, a failing one included, and searches everything printed for them.

Standard library only, apart from ``cryptography`` to sign the JWT, imported only when signing.
"""

import base64
import datetime as dt
import http.server
import json
import os
import random
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

GITHUB = "https://api.github.com"
COMPUTE = "https://compute.googleapis.com/compute/v1"
SECRET_MANAGER = "https://secretmanager.googleapis.com/v1"
METADATA = "http://metadata.google.internal/computeMetadata/v1"
STARTUP_SCRIPT = Path(__file__).with_name("startup.sh")

VM_LABEL = "ci-runner"  # every VM this creates carries labels.ci-runner=true, and it lists only those
STOPPED = {"STOPPING", "STOPPED", "SUSPENDING", "SUSPENDED", "TERMINATED"}
GITHUB_HOSTED = re.compile(r"^(ubuntu|windows|macos)-")
# The installation token can do only this, whatever else the App is ever granted.
TOKEN_PERMISSIONS = {"actions": "read", "organization_self_hosted_runners": "write"}
# A registration with no VM is left alone this long: the VM may not be listed yet.
STALE_REGISTRATION_SECONDS = 180


class ApiError(Exception):
	"""An API answered with an error.

	The message names the method, the path and the status, and a short reason when the answer is
	not marked sensitive. Never a header, never a request body.
	"""

	def __init__(self, message, status=None):
		super().__init__(message)
		self.status = status


@dataclass(frozen=True)
class Config:
	project: str
	zones: tuple
	subnetwork: str
	external_ip: bool
	machine_type: str
	image: str
	disk_gb: int
	provisioning_model: str
	max_run_seconds: int
	github_org: str
	github_repos: tuple
	app_id: str
	app_key_secret: str
	label: str
	runner_group_id: int
	runner_version: str
	runner_sha256: str
	max_runners: int
	min_idle: int
	boot_timeout: int
	idle_reap_after: int
	name_prefix: str = "ci-runner-"

	@classmethod
	def from_env(cls, env=None):
		env = os.environ if env is None else env

		def need(name):
			value = (env.get(name) or "").strip()
			if not value:
				raise ValueError(f"{name} is not set")
			return value

		cfg = cls(
			project=need("PROJECT_ID"),
			zones=tuple(z.strip() for z in need("ZONES").split(",") if z.strip()),
			subnetwork=need("SUBNETWORK"),
			external_ip=need("EXTERNAL_IP").lower() == "true",
			machine_type=need("MACHINE_TYPE"),
			image=need("IMAGE"),
			disk_gb=int(need("DISK_GB")),
			provisioning_model=need("PROVISIONING_MODEL"),
			max_run_seconds=int(need("MAX_RUN_SECONDS")),
			github_org=need("GITHUB_ORG"),
			github_repos=tuple(r.strip() for r in need("GITHUB_REPOS").split(",") if r.strip()),
			app_id=need("GITHUB_APP_ID"),
			app_key_secret=need("APP_KEY_SECRET"),
			label=need("RUNNER_LABEL"),
			runner_group_id=int(need("RUNNER_GROUP_ID")),
			runner_version=need("RUNNER_VERSION"),
			runner_sha256=need("RUNNER_SHA256").lower(),
			max_runners=int(need("MAX_RUNNERS")),
			min_idle=int(need("MIN_IDLE_RUNNERS")),
			boot_timeout=int(need("BOOT_TIMEOUT_SECONDS")),
			idle_reap_after=int(need("IDLE_REAP_AFTER_SECONDS")),
		)
		cfg.check()
		return cfg

	def check(self):
		problems = []
		if not self.zones:
			problems.append("ZONES names no zone")
		if not self.github_repos:
			problems.append("GITHUB_REPOS names no repository")
		if self.label == "self-hosted" or GITHUB_HOSTED.match(self.label):
			problems.append("RUNNER_LABEL must be a label of these runners alone, not a GitHub-hosted one")
		if self.provisioning_model not in ("SPOT", "STANDARD"):
			problems.append("PROVISIONING_MODEL must be SPOT or STANDARD")
		if not re.fullmatch(r"\d+\.\d+\.\d+", self.runner_version):
			problems.append("RUNNER_VERSION must look like 2.339.0")
		if not re.fullmatch(r"[0-9a-f]{64}", self.runner_sha256):
			problems.append("RUNNER_SHA256 must be 64 hex digits")
		if not 0 <= self.min_idle <= self.max_runners:
			problems.append("MIN_IDLE_RUNNERS must be between 0 and MAX_RUNNERS")
		if problems:
			raise ValueError("; ".join(problems))


# --- Talking to the APIs ----------------------------------------------------------------------------


def log(severity, message, **fields):
	"""One JSON line, which Cloud Logging reads as a structured entry. Callers pass counts and names only."""
	print(json.dumps({"severity": severity, "message": message, **fields}, sort_keys=True), flush=True)


def b64url(data):
	return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def rs256(key_pem, data):
	from cryptography.hazmat.primitives import hashes, serialization
	from cryptography.hazmat.primitives.asymmetric import padding

	key = serialization.load_pem_private_key(key_pem, password=None)
	return key.sign(data, padding.PKCS1v15(), hashes.SHA256())


def app_jwt(app_id, key_pem, now, sign=rs256):
	"""The GitHub App's JWT: RS256, issued 60 seconds back for clock drift, valid nine minutes."""
	compact = {"separators": (",", ":"), "sort_keys": True}
	header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, **compact).encode())
	claims = b64url(
		json.dumps({"iat": int(now) - 60, "exp": int(now) + 540, "iss": str(app_id)}, **compact).encode()
	)
	signing_input = f"{header}.{claims}".encode()
	return f"{header}.{claims}.{b64url(sign(key_pem, signing_input))}"


def parse_time(value):
	return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def reason_from(raw):
	"""A short reason from an error answer: GitHub's ``message`` or Google's ``error.status``."""
	try:
		body = json.loads(raw or b"{}")
	except ValueError:
		return ""
	if isinstance(body.get("error"), dict):
		return str(body["error"].get("status") or body["error"].get("code") or "")[:80]
	return str(body.get("message") or "")[:120]


class Api:
	"""Signs in to Google Cloud and GitHub and makes the calls. ``opener`` and ``clock`` are for tests."""

	def __init__(self, cfg, opener=urllib.request.urlopen, clock=time.time, sign=rs256):
		self.cfg = cfg
		self.opener = opener
		self.clock = clock
		self.sign = sign
		self._gcp = ("", 0.0)
		self._github = ("", 0.0)

	def request(self, method, url, token=None, body=None, github=False, sensitive=False):
		data = None if body is None else json.dumps(body).encode()
		req = urllib.request.Request(url, data=data, method=method)
		if token:
			req.add_header("Authorization", f"Bearer {token}")
		if data is not None:
			req.add_header("Content-Type", "application/json")
		if github:
			req.add_header("Accept", "application/vnd.github+json")
			req.add_header("X-GitHub-Api-Version", "2022-11-28")
			req.add_header("User-Agent", "ci-runner-reconciler")
		elif url.startswith(METADATA):
			req.add_header("Metadata-Flavor", "Google")
		where = urllib.parse.urlsplit(url).path
		try:
			with self.opener(req, timeout=20) as resp:
				raw = resp.read()
		except urllib.error.HTTPError as err:
			try:
				reason = "" if sensitive else reason_from(err.read())
			except OSError:
				reason = ""
			raise ApiError(
				f"{method} {where} answered {err.code}" + (f": {reason}" if reason else ""), err.code
			) from None
		except (urllib.error.URLError, TimeoutError, OSError) as err:
			raise ApiError(f"{method} {where} did not answer ({type(err).__name__})") from None
		return json.loads(raw) if raw else {}

	def gcp_token(self):
		token, expires = self._gcp
		if token and self.clock() < expires - 60:
			return token
		answer = self.request("GET", f"{METADATA}/instance/service-account/default/token")
		self._gcp = (answer["access_token"], self.clock() + int(answer.get("expires_in", 300)))
		return self._gcp[0]

	def gcp(self, method, url, body=None, sensitive=False):
		return self.request(method, url, self.gcp_token(), body, sensitive=sensitive)

	def github_token(self):
		token, expires = self._github
		if token and self.clock() < expires - 300:
			return token
		secret = self.gcp("GET", f"{SECRET_MANAGER}/{self.cfg.app_key_secret}:access", sensitive=True)
		key = base64.b64decode(secret["payload"]["data"])
		jwt = app_jwt(self.cfg.app_id, key, self.clock(), self.sign)
		del key, secret
		org = urllib.parse.quote(self.cfg.github_org)
		installation = self.request("GET", f"{GITHUB}/orgs/{org}/installation", jwt, github=True)["id"]
		answer = self.request(
			"POST",
			f"{GITHUB}/app/installations/{installation}/access_tokens",
			jwt,
			{"permissions": TOKEN_PERMISSIONS},
			github=True,
			sensitive=True,
		)
		self._github = (answer["token"], parse_time(answer["expires_at"]))
		return self._github[0]

	def github(self, method, path, body=None, sensitive=False):
		return self.request(
			method, GITHUB + path, self.github_token(), body, github=True, sensitive=sensitive
		)


# --- What exists now ---------------------------------------------------------------------------------


def queued_jobs(api, cfg):
	"""Jobs waiting for the label, across the watched repositories.

	Only ``queued`` counts. A job held by ``needs`` or an approval is not waiting for a runner yet, and a
	VM started for it would sit idle.
	"""
	org = urllib.parse.quote(cfg.github_org)
	count = 0
	for repo in cfg.github_repos:
		base = f"/repos/{org}/{urllib.parse.quote(repo)}/actions/runs"
		seen = set()
		for status in ("queued", "in_progress"):
			for run in api.github("GET", f"{base}?status={status}&per_page=100").get("workflow_runs", []):
				if run["id"] in seen:
					continue
				seen.add(run["id"])
				jobs = api.github("GET", f"{base}/{run['id']}/jobs?filter=latest&per_page=100").get(
					"jobs", []
				)
				count += sum(
					1
					for job in jobs
					if job.get("status") == "queued" and cfg.label in (job.get("labels") or [])
				)
	return count


def list_runners(api, cfg):
	"""The organization's runners that this created, by name."""
	org = urllib.parse.quote(cfg.github_org)
	found = []
	for page in range(1, 11):
		batch = api.github("GET", f"/orgs/{org}/actions/runners?per_page=100&page={page}").get("runners", [])
		found += [r for r in batch if str(r.get("name", "")).startswith(cfg.name_prefix)]
		if len(batch) < 100:
			break
	return found


def list_vms(api, cfg):
	"""Every runner VM in the project, in any zone, as ``{name, zone, status, created}``."""
	query = urllib.parse.urlencode({"filter": f"labels.{VM_LABEL}=true", "returnPartialSuccess": "true"})
	url = f"{COMPUTE}/projects/{cfg.project}/aggregated/instances?{query}"
	vms = []
	while url:
		answer = api.gcp("GET", url)
		for scope in (answer.get("items") or {}).values():
			for vm in scope.get("instances") or []:
				vms.append(
					{
						"name": vm["name"],
						"zone": vm["zone"].rsplit("/", 1)[-1],
						"status": vm.get("status", ""),
						"created": parse_time(vm["creationTimestamp"]),
					}
				)
		token = answer.get("nextPageToken")
		url = (
			f"{COMPUTE}/projects/{cfg.project}/aggregated/instances?{query}&pageToken={urllib.parse.quote(token)}"
			if token
			else None
		)
	return vms


# --- Deciding --------------------------------------------------------------------------------------------


def runner_name(prefix, now, rng=secrets):
	"""``ci-runner-<seconds in base 36>-<random>``: the time it was made can be read back from the name."""
	digits, n = "", int(now)
	while True:
		n, r = divmod(n, 36)
		digits = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + digits
		if not n:
			break
	return f"{prefix}{digits}-{rng.token_hex(3)}"


def born_at(name, prefix):
	match = re.fullmatch(re.escape(prefix) + r"([0-9a-z]+)-[0-9a-f]+", name)
	return int(match.group(1), 36) if match else None


@dataclass
class Plan:
	create: int = 0
	delete_vms: list = field(default_factory=list)  # (zone, name, reason)
	delete_runners: list = field(default_factory=list)  # (runner id, name, reason)
	idle: int = 0
	booting: int = 0
	busy: int = 0


def plan(cfg, now, queued, runners, vms):
	"""What to delete and how many VMs to create, from what GitHub and Compute say now. No I/O.

	A VM goes when:
	- it is stopped (its job is done, or Spot took it back);
	- it is past its maximum run time (Compute deletes it then anyway);
	- its runner never came online within ``boot_timeout``, or is gone;
	- its runner sits idle past ``idle_reap_after`` with nothing queued, beyond the ``min_idle`` kept warm.

	A registration goes when it is offline and has no VM, once it is old enough that its VM would have
	been listed. A busy runner's registration is never deleted.
	"""
	ours = {r["name"]: r for r in runners}
	result = Plan()
	live, idle_candidates = [], []
	for vm in sorted(vms, key=lambda v: v["created"]):
		runner = ours.get(vm["name"])
		age = now - vm["created"]
		online = bool(runner) and runner.get("status") == "online"
		busy = online and bool(runner.get("busy"))
		reason = None
		if vm["status"] in STOPPED:
			reason = "stopped"
		elif age > cfg.max_run_seconds + 300:
			reason = "past its maximum run time"
		elif not busy and age > cfg.boot_timeout and not online:
			reason = "its runner never came online" if runner else "its runner is gone"
		elif online and not busy:
			idle_candidates.append((vm, runner, age))
			continue
		if reason:
			result.delete_vms.append((vm["zone"], vm["name"], reason))
			if runner and not busy:
				result.delete_runners.append((runner["id"], runner["name"], f"its VM is {reason}"))
		else:
			live.append(vm)
			if busy:
				result.busy += 1
			else:
				result.booting += 1

	kept_idle = 0
	for vm, runner, age in idle_candidates:
		if queued == 0 and age > cfg.idle_reap_after and kept_idle >= cfg.min_idle:
			result.delete_vms.append((vm["zone"], vm["name"], "idle with nothing queued"))
			result.delete_runners.append((runner["id"], runner["name"], "its VM was idle"))
		else:
			kept_idle += 1
			live.append(vm)
	result.idle = kept_idle

	vm_names = {vm["name"] for vm in vms}
	for name, runner in ours.items():
		if name in vm_names or runner.get("busy") or runner.get("status") == "online":
			continue
		born = born_at(name, cfg.name_prefix)
		if born is None or now - born > STALE_REGISTRATION_SECONDS:
			result.delete_runners.append((runner["id"], name, "no VM"))

	wanted = queued + cfg.min_idle - result.idle - result.booting
	result.create = max(0, min(wanted, cfg.max_runners - len(live)))
	return result


# --- Acting ------------------------------------------------------------------------------------------------


def instance_body(cfg, name, zone, jit_config, startup_script):
	"""The VM: one job, no service account, no SSH, deleted by Compute itself after ``max_run_seconds``."""
	interface = {"subnetwork": cfg.subnetwork}
	if cfg.external_ip:
		interface["accessConfigs"] = [{"type": "ONE_TO_ONE_NAT", "name": "External NAT"}]
	return {
		"name": name,
		"machineType": f"zones/{zone}/machineTypes/{cfg.machine_type}",
		"labels": {VM_LABEL: "true"},
		"scheduling": {
			"provisioningModel": cfg.provisioning_model,
			"instanceTerminationAction": "DELETE",
			"maxRunDuration": {"seconds": str(cfg.max_run_seconds)},
			"automaticRestart": False,
			"onHostMaintenance": "TERMINATE",
		},
		"disks": [
			{
				"boot": True,
				"autoDelete": True,
				"initializeParams": {
					"sourceImage": cfg.image,
					"diskSizeGb": str(cfg.disk_gb),
					"diskType": f"zones/{zone}/diskTypes/pd-balanced",
				},
			}
		],
		"networkInterfaces": [interface],
		"serviceAccounts": [],
		"shieldedInstanceConfig": {
			"enableSecureBoot": True,
			"enableVtpm": True,
			"enableIntegrityMonitoring": True,
		},
		"metadata": {
			"items": [
				{"key": "startup-script", "value": startup_script},
				{"key": "runner-version", "value": cfg.runner_version},
				{"key": "runner-sha256", "value": cfg.runner_sha256},
				{"key": "jit-config", "value": jit_config},
				{"key": "block-project-ssh-keys", "value": "true"},
				{"key": "enable-oslogin", "value": "TRUE"},
				{"key": "serial-port-enable", "value": "false"},
			]
		},
	}


def create_runner_vm(api, cfg, now, zone, startup_script):
	"""Mint a JIT config for a new name, then create the VM that uses it. If the VM is refused, the
	registration goes too, so no orphan waits for the next pass."""
	org = urllib.parse.quote(cfg.github_org)
	name = runner_name(cfg.name_prefix, now)
	minted = api.github(
		"POST",
		f"/orgs/{org}/actions/runners/generate-jitconfig",
		{"name": name, "runner_group_id": cfg.runner_group_id, "labels": [cfg.label], "work_folder": "_work"},
		sensitive=True,
	)
	try:
		api.gcp(
			"POST",
			f"{COMPUTE}/projects/{cfg.project}/zones/{zone}/instances",
			instance_body(cfg, name, zone, minted["encoded_jit_config"], startup_script),
			sensitive=True,
		)
	except ApiError:
		try:
			api.github("DELETE", f"/orgs/{org}/actions/runners/{minted['runner']['id']}")
		except ApiError:
			pass  # the next pass deletes it as a registration with no VM
		raise
	return name


def reconcile(api, cfg, now=None, rng=random, startup_script=None):
	"""One pass. Returns a summary of counts and names, which is also logged."""
	now = api.clock() if now is None else now
	script = STARTUP_SCRIPT.read_text(encoding="utf-8") if startup_script is None else startup_script
	errors = []
	queued = queued_jobs(api, cfg)
	runners = list_runners(api, cfg)
	vms = list_vms(api, cfg)
	decided = plan(cfg, now, queued, runners, vms)

	org = urllib.parse.quote(cfg.github_org)
	deleted_vms, deleted_runners, created = [], [], []
	for zone, name, reason in decided.delete_vms:
		try:
			api.gcp("DELETE", f"{COMPUTE}/projects/{cfg.project}/zones/{zone}/instances/{name}")
			deleted_vms.append({"name": name, "reason": reason})
		except ApiError as err:
			if err.status != 404:
				errors.append(str(err))
	for runner_id, name, reason in decided.delete_runners:
		try:
			api.github("DELETE", f"/orgs/{org}/actions/runners/{runner_id}")
			deleted_runners.append({"name": name, "reason": reason})
		except ApiError as err:
			if err.status != 404:
				errors.append(str(err))
	for _ in range(decided.create):
		zone = rng.choice(cfg.zones)
		try:
			created.append({"name": create_runner_vm(api, cfg, now, zone, script), "zone": zone})
		except ApiError as err:
			errors.append(str(err))

	summary = {
		"queued": queued,
		"idle": decided.idle,
		"booting": decided.booting,
		"busy": decided.busy,
		"created": created,
		"deleted_vms": deleted_vms,
		"deleted_runners": deleted_runners,
		"errors": errors,
	}
	log("ERROR" if errors else "INFO", "reconcile pass", **summary)
	return summary


# --- Serving ------------------------------------------------------------------------------------------------


def serve(cfg, port):
	api = Api(cfg)

	class Handler(http.server.BaseHTTPRequestHandler):
		def do_POST(self):
			if self.path != "/reconcile":
				self.send_error(404)
				return
			try:
				summary = reconcile(api, cfg)
				status = 500 if summary["errors"] else 200
			except Exception as err:
				# ApiError messages carry no secret; anything else is reported by type alone.
				message = str(err) if isinstance(err, ApiError) else type(err).__name__
				log("ERROR", "reconcile pass failed", error=message)
				status = 500
			self.send_response(status)
			self.end_headers()

		def log_message(self, *args):
			pass

	# One request at a time: Cloud Run sends one too (concurrency 1, one instance), so two passes never
	# race to create VMs for the same queued job.
	http.server.HTTPServer(("", port), Handler).serve_forever()


if __name__ == "__main__":
	try:
		config = Config.from_env()
	except ValueError as err:
		log("ERROR", "bad configuration", error=str(err))
		sys.exit(1)
	serve(config, int(os.environ.get("PORT", "8080")))
