"""Bench-free tests for the CI runners in ``infra/ci-runners/``: the reconciler, the VM startup script
and the Terraform around them.

The runners run code from every pull request, so most of what is held here is about what they can
NOT do:
- a runner VM has no service account, no SSH and no ingress, and Compute deletes it on a timer;
- the reconciler can create and delete VMs in its own project and read one secret, nothing more;
- the GitHub App's key, the installation token and each VM's JIT config never reach a log. Whole
  passes run below with marked fakes, a failing one included, and everything printed is searched;
- nothing in the Terraform can touch the ERPNext project or share its state bucket.

The rest is the reconciler's arithmetic (``plan()``): how many VMs a queue needs, and which VMs and
registrations are finished or stuck. No network: every call goes to a fake that answers as GitHub's
and Google's APIs do.

Run: python -m unittest erpnext_enhancements.tests.test_ci_runners -v
"""

import base64
import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNERS = ROOT / "infra" / "ci-runners"
RECONCILER = RUNNERS / "reconciler" / "reconciler.py"
STARTUP = RUNNERS / "reconciler" / "startup.sh"
README = RUNNERS / "README.md"

spec = importlib.util.spec_from_file_location("ci_runner_reconciler", RECONCILER)
rec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rec)

NOW = 1_800_000_000.0
LABEL = "gcp-ci"
PREFIX = "ci-runner-"

# Marked fakes: none of these may ever appear in anything printed.
APP_KEY = b"MARKER-APP-KEY-not-a-real-key"
GCP_TOKEN = "MARKER-GCP-TOKEN"
INSTALL_TOKEN = "MARKER-INSTALLATION-TOKEN"
JIT = "MARKER-JIT-CONFIG"
JWT_SIGNATURE = b"MARKER-JWT-SIGNATURE"
MARKERS = [APP_KEY.decode(), base64.b64encode(APP_KEY).decode(), GCP_TOKEN, INSTALL_TOKEN, JIT]


def config(**overrides):
	values = {
		"project": "runners-proj",
		"zones": ("us-east1-b",),
		"subnetwork": "https://www.googleapis.com/compute/v1/projects/runners-proj/regions/us-east1/subnetworks/ci-runners-us-east1",
		"external_ip": True,
		"machine_type": "e2-standard-2",
		"image": "projects/ubuntu-os-cloud/global/images/family/ubuntu-2604-lts-amd64",
		"disk_gb": 30,
		"provisioning_model": "SPOT",
		"max_run_seconds": 4500,
		"github_org": "org",
		"github_repos": ("repo",),
		"app_id": "Iv1.app",
		"app_key_secret": "projects/runners-proj/secrets/github-app-private-key/versions/latest",
		"label": LABEL,
		"runner_group_id": 1,
		"runner_version": "2.339.0",
		"runner_sha256": "a" * 64,
		"max_runners": 6,
		"min_idle": 0,
		"boot_timeout": 600,
		"idle_reap_after": 900,
	}
	values.update(overrides)
	cfg = rec.Config(**values)
	cfg.check()
	return cfg


def vm(name, age, status="RUNNING", zone="us-east1-b"):
	return {"name": name, "zone": zone, "status": status, "created": NOW - age}


def runner(rid, name, status="online", busy=False):
	return {"id": rid, "name": name, "status": status, "busy": busy}


def name_born(age, suffix="abc123"):
	return rec.runner_name(
		PREFIX, NOW - age, rng=type("R", (), {"token_hex": staticmethod(lambda n: suffix)})
	)


# --- plan(): the arithmetic -------------------------------------------------------------------------------


class Plan(unittest.TestCase):
	def test_nothing_queued_nothing_running_does_nothing(self):
		p = rec.plan(config(), NOW, 0, [], [])
		self.assertEqual((p.create, p.delete_vms, p.delete_runners), (0, [], []))

	def test_a_queue_with_no_runners_starts_one_vm_per_job(self):
		self.assertEqual(rec.plan(config(), NOW, 3, [], []).create, 3)

	def test_idle_and_booting_runners_count_against_the_queue(self):
		a, b = name_born(400, "aaaaaa"), name_born(30, "bbbbbb")
		runners = [runner(1, a), runner(2, b, status="offline")]
		p = rec.plan(config(), NOW, 3, runners, [vm(a, 400), vm(b, 30)])
		self.assertEqual((p.idle, p.booting, p.create), (1, 1, 1))

	def test_a_busy_runner_does_not_count_as_free(self):
		a = name_born(400)
		p = rec.plan(config(), NOW, 2, [runner(1, a, busy=True)], [vm(a, 400)])
		self.assertEqual((p.busy, p.create), (1, 2))

	def test_never_more_than_max_runners(self):
		a = name_born(400)
		p = rec.plan(config(max_runners=4), NOW, 10, [runner(1, a, busy=True)], [vm(a, 400)])
		self.assertEqual(p.create, 3)

	def test_a_stopped_vm_goes_with_its_registration(self):
		a = name_born(500)
		p = rec.plan(config(), NOW, 0, [runner(7, a, status="offline")], [vm(a, 500, status="TERMINATED")])
		self.assertEqual([n for _, n, _ in p.delete_vms], [a])
		self.assertEqual([i for i, _, _ in p.delete_runners], [7])

	def test_a_vm_past_its_run_time_goes_even_if_busy_but_its_registration_stays(self):
		a = name_born(5000)
		p = rec.plan(config(), NOW, 0, [runner(7, a, busy=True)], [vm(a, 5000)])
		self.assertEqual([n for _, n, _ in p.delete_vms], [a])
		self.assertEqual(p.delete_runners, [])

	def test_a_runner_that_never_came_online_goes_after_the_boot_timeout(self):
		a, b = name_born(700, "aaaaaa"), name_born(100, "bbbbbb")
		runners = [runner(1, a, status="offline"), runner(2, b, status="offline")]
		p = rec.plan(config(), NOW, 2, runners, [vm(a, 700), vm(b, 100)])
		self.assertEqual([n for _, n, _ in p.delete_vms], [a])
		self.assertEqual([i for i, _, _ in p.delete_runners], [1])
		self.assertEqual((p.booting, p.create), (1, 1))

	def test_a_vm_whose_runner_is_gone_goes_after_the_boot_timeout(self):
		# GitHub removes an ephemeral runner once its job is done; the VM is then powering off.
		a = name_born(700)
		p = rec.plan(config(), NOW, 0, [], [vm(a, 700)])
		self.assertEqual([r for _, _, r in p.delete_vms], ["its runner is gone"])

	def test_an_idle_runner_goes_only_when_nothing_is_queued(self):
		a = name_born(1000)
		self.assertEqual(rec.plan(config(), NOW, 0, [runner(1, a)], [vm(a, 1000)]).delete_vms[0][1], a)
		kept = rec.plan(config(), NOW, 1, [runner(1, a)], [vm(a, 1000)])
		self.assertEqual((kept.delete_vms, kept.idle, kept.create), ([], 1, 0))

	def test_a_young_idle_runner_is_kept(self):
		a = name_born(200)
		self.assertEqual(rec.plan(config(), NOW, 0, [runner(1, a)], [vm(a, 200)]).delete_vms, [])

	def test_min_idle_keeps_a_warm_runner_and_makes_one(self):
		a, b = name_born(1000, "aaaaaa"), name_born(1100, "bbbbbb")
		p = rec.plan(config(min_idle=1), NOW, 0, [runner(1, a), runner(2, b)], [vm(a, 1000), vm(b, 1100)])
		self.assertEqual(len(p.delete_vms), 1)
		self.assertEqual(p.idle, 1)
		self.assertEqual(rec.plan(config(min_idle=1), NOW, 0, [], []).create, 1)

	def test_a_registration_with_no_vm_goes_once_old_enough(self):
		old, young = name_born(400, "aaaaaa"), name_born(60, "bbbbbb")
		runners = [runner(1, old, status="offline"), runner(2, young, status="offline")]
		p = rec.plan(config(), NOW, 0, runners, [])
		self.assertEqual([i for i, _, _ in p.delete_runners], [1])

	def test_a_busy_or_online_registration_is_never_deleted(self):
		a, b = name_born(4000, "aaaaaa"), name_born(4000, "bbbbbb")
		p = rec.plan(config(), NOW, 0, [runner(1, a, busy=True), runner(2, b)], [])
		self.assertEqual(p.delete_runners, [])

	def test_names_carry_their_birth_time(self):
		name = rec.runner_name(PREFIX, NOW)
		self.assertRegex(name, r"^ci-runner-[0-9a-z]+-[0-9a-f]{6}$")
		self.assertEqual(rec.born_at(name, PREFIX), int(NOW))
		self.assertLessEqual(len(name), 63)
		self.assertIsNone(rec.born_at("someone-elses-runner", PREFIX))


# --- Whole passes against fake APIs -------------------------------------------------------------------------


class FakeResponse(io.BytesIO):
	def __enter__(self):
		return self

	def __exit__(self, *exc):
		self.close()


class FakeNet:
	"""Answers the reconciler's requests as GitHub, Compute, Secret Manager and the metadata server do."""

	def __init__(self, queued=1, runners=None, vms=None, insert_fails=False):
		self.queued = queued
		self.runners = runners or []
		self.vms = vms or []
		self.insert_fails = insert_fails
		self.calls = []
		self.inserted = []
		self.deleted = []

	def __call__(self, req, timeout=None):
		method, url = req.get_method(), req.full_url
		auth = req.get_header("Authorization") or ""
		body = json.loads(req.data) if req.data else None
		self.calls.append((method, url, auth, req.get_header("Metadata-flavor")))
		path = url.split("?")[0]

		if url.startswith(rec.METADATA):
			return self.ok({"access_token": GCP_TOKEN, "expires_in": 3599})
		if path.endswith(":access"):
			return self.ok({"payload": {"data": base64.b64encode(APP_KEY).decode()}})
		if path == f"{rec.GITHUB}/orgs/org/installation":
			return self.ok({"id": 42})
		if path == f"{rec.GITHUB}/app/installations/42/access_tokens":
			self.token_request = body
			return self.ok({"token": INSTALL_TOKEN, "expires_at": "2030-01-01T00:00:00Z"})
		if path == f"{rec.GITHUB}/repos/org/repo/actions/runs":
			runs = [{"id": 9}] if "status=queued" in url and self.queued else []
			return self.ok({"workflow_runs": runs})
		if path == f"{rec.GITHUB}/repos/org/repo/actions/runs/9/jobs":
			jobs = [{"status": "queued", "labels": [LABEL]}] * self.queued
			jobs += [
				{"status": "queued", "labels": ["ubuntu-slim"]},
				{"status": "in_progress", "labels": [LABEL]},
			]
			return self.ok({"jobs": jobs})
		if path == f"{rec.GITHUB}/orgs/org/actions/runners" and method == "GET":
			return self.ok({"runners": [*self.runners, runner(99, "someone-elses-runner", status="offline")]})
		if path == f"{rec.GITHUB}/orgs/org/actions/runners/generate-jitconfig":
			self.minted = body
			return self.ok({"runner": {"id": 555, "name": body["name"]}, "encoded_jit_config": JIT})
		if path.startswith(f"{rec.GITHUB}/orgs/org/actions/runners/") and method == "DELETE":
			self.deleted.append(("runner", path.rsplit("/", 1)[-1]))
			return self.ok(None)
		if path.endswith("/aggregated/instances"):
			items = {"zones/us-east1-b": {"instances": self.vms}} if self.vms else {}
			return self.ok({"items": items})
		if path.endswith("/zones/us-east1-b/instances") and method == "POST":
			if self.insert_fails:
				echo = json.dumps({"error": {"status": "INVALID_ARGUMENT", "message": f"bad metadata {JIT}"}})
				raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(echo.encode()))
			self.inserted.append(body)
			return self.ok({"name": "operation-1"})
		if "/instances/" in path and method == "DELETE":
			self.deleted.append(("vm", path.rsplit("/", 1)[-1]))
			return self.ok({"name": "operation-2"})
		raise AssertionError(f"unexpected call {method} {url}")

	@staticmethod
	def ok(answer):
		return FakeResponse(b"" if answer is None else json.dumps(answer).encode())


def run_pass(net, cfg=None, **kwargs):
	cfg = cfg or config()
	api = rec.Api(cfg, opener=net, clock=lambda: NOW, sign=lambda key, data: JWT_SIGNATURE)
	out, err = io.StringIO(), io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		summary = rec.reconcile(api, cfg, now=NOW, startup_script="#!/bin/bash\n", **kwargs)
	return api, summary, out.getvalue() + err.getvalue()


class WholePass(unittest.TestCase):
	def test_a_queued_job_gets_a_vm_with_no_service_account(self):
		net = FakeNet(queued=1)
		_, summary, _ = run_pass(net)
		self.assertEqual(summary["queued"], 1)
		self.assertEqual(len(net.inserted), 1)
		body = net.inserted[0]
		self.assertEqual(body["serviceAccounts"], [])
		self.assertEqual(body["scheduling"]["provisioningModel"], "SPOT")
		self.assertEqual(body["scheduling"]["instanceTerminationAction"], "DELETE")
		self.assertEqual(body["scheduling"]["maxRunDuration"], {"seconds": "4500"})
		self.assertEqual(body["labels"], {rec.VM_LABEL: "true"})
		self.assertEqual(body["networkInterfaces"][0]["accessConfigs"][0]["type"], "ONE_TO_ONE_NAT")
		meta = {item["key"]: item["value"] for item in body["metadata"]["items"]}
		self.assertEqual(meta["jit-config"], JIT)
		self.assertEqual(meta["block-project-ssh-keys"], "true")
		self.assertEqual(meta["runner-sha256"], "a" * 64)
		self.assertEqual(net.minted["labels"], [LABEL])
		self.assertEqual(net.minted["name"], body["name"])

	def test_without_external_ips_the_vm_gets_none(self):
		net = FakeNet(queued=1)
		run_pass(net, config(external_ip=False))
		self.assertNotIn("accessConfigs", net.inserted[0]["networkInterfaces"][0])

	def test_each_credential_goes_only_where_it_belongs(self):
		net = FakeNet(queued=1)
		run_pass(net)
		for method, url, auth, flavor in net.calls:
			with self.subTest(method=method, url=url):
				if url.startswith(rec.METADATA):
					self.assertEqual((auth, flavor), ("", "Google"))
				elif url.startswith(rec.GITHUB + "/orgs/org/installation") or "/access_tokens" in url:
					self.assertTrue(
						auth.startswith("Bearer ")
						and auth.endswith(base64.urlsafe_b64encode(JWT_SIGNATURE).rstrip(b"=").decode())
					)
				elif url.startswith(rec.GITHUB):
					self.assertEqual(auth, f"Bearer {INSTALL_TOKEN}")
				else:
					self.assertEqual(auth, f"Bearer {GCP_TOKEN}")
					self.assertIsNone(flavor)

	def test_the_installation_token_is_narrowed_to_two_permissions(self):
		net = FakeNet()
		run_pass(net)
		self.assertEqual(
			net.token_request,
			{"permissions": {"actions": "read", "organization_self_hosted_runners": "write"}},
		)

	def test_tokens_are_reused_across_passes(self):
		net = FakeNet(queued=0)
		api, _, _ = run_pass(net)
		with contextlib.redirect_stdout(io.StringIO()):
			rec.reconcile(api, config(), now=NOW, startup_script="")
		self.assertEqual(sum(1 for c in net.calls if c[1].endswith("/access_tokens")), 1)
		self.assertEqual(sum(1 for c in net.calls if c[1].endswith(":access")), 1)

	def test_a_refused_vm_takes_its_registration_with_it_and_the_error_leaks_nothing(self):
		net = FakeNet(queued=1, insert_fails=True)
		_, summary, printed = run_pass(net)
		self.assertIn(("runner", "555"), net.deleted)
		self.assertEqual(len(summary["errors"]), 1)
		self.assertIn("answered 400", summary["errors"][0])
		self.assertNotIn(JIT, summary["errors"][0])
		for marker in MARKERS:
			self.assertNotIn(marker, printed)

	def test_finished_vms_and_stale_registrations_are_deleted(self):
		done, stale = name_born(500, "aaaaaa"), name_born(400, "bbbbbb")
		net = FakeNet(
			queued=0,
			runners=[runner(1, done, status="offline"), runner(2, stale, status="offline")],
			vms=[
				{
					"name": done,
					"zone": "zones/us-east1-b",
					"status": "TERMINATED",
					"creationTimestamp": "2027-01-15T07:51:40Z",
				}
			],
		)
		_, summary, _ = run_pass(net)
		self.assertIn(("vm", done), net.deleted)
		self.assertEqual({r for kind, r in net.deleted if kind == "runner"}, {"1", "2"})
		self.assertNotIn(("runner", "99"), net.deleted)
		self.assertEqual(summary["created"], [])

	def test_nothing_printed_carries_a_secret(self):
		net = FakeNet(queued=2)
		_, summary, printed = run_pass(net)
		line = json.loads(printed.strip().splitlines()[-1])
		self.assertEqual(line["message"], "reconcile pass")
		self.assertEqual(len(summary["created"]), 2)
		for marker in MARKERS:
			self.assertNotIn(marker, printed)
			self.assertNotIn(marker, json.dumps(summary))


class AppJwt(unittest.TestCase):
	def test_claims(self):
		token = rec.app_jwt("Iv1.app", APP_KEY, NOW, sign=lambda key, data: b"sig")
		header, claims, _signature = token.split(".")
		pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
		self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(header))), {"alg": "RS256", "typ": "JWT"})
		body = json.loads(base64.urlsafe_b64decode(pad(claims)))
		self.assertEqual(body["iss"], "Iv1.app")
		self.assertEqual(body["iat"], int(NOW) - 60)
		self.assertLessEqual(body["exp"] - int(NOW), 600)  # GitHub's limit is ten minutes
		self.assertNotIn(APP_KEY.decode(), token)

	def test_a_real_signature_verifies(self):
		try:
			from cryptography.hazmat.primitives import hashes, serialization
			from cryptography.hazmat.primitives.asymmetric import padding, rsa
		except ImportError:
			self.skipTest("cryptography is not installed here; the reconciler's image installs it")
		key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		pem = key.private_bytes(
			serialization.Encoding.PEM,
			serialization.PrivateFormat.TraditionalOpenSSL,
			serialization.NoEncryption(),
		)
		token = rec.app_jwt("Iv1.app", pem, NOW)
		signed, _, signature = token.rpartition(".")
		raw = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
		key.public_key().verify(raw, signed.encode(), padding.PKCS1v15(), hashes.SHA256())


class ConfigChecks(unittest.TestCase):
	def test_a_github_hosted_or_generic_label_is_refused(self):
		for label in ("ubuntu-latest", "ubuntu-slim", "self-hosted"):
			with self.subTest(label=label), self.assertRaises(ValueError):
				config(label=label)

	def test_a_malformed_runner_pin_is_refused(self):
		with self.assertRaises(ValueError):
			config(runner_sha256="abc")
		with self.assertRaises(ValueError):
			config(runner_version="latest")


# --- The VM startup script ----------------------------------------------------------------------------------


class StartupScript(unittest.TestCase):
	text = STARTUP.read_text(encoding="utf-8")
	code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

	def test_it_fails_closed_and_always_powers_off(self):
		self.assertIn("set -euo pipefail", self.code)
		self.assertIn("trap 'shutdown -h now' EXIT", self.code)

	def test_the_download_is_checked_before_anything_from_it_runs(self):
		check = self.code.index("sha256sum --check")
		self.assertLess(check, self.code.index("tar -xzf"))
		self.assertLess(check, self.code.index("./run.sh"))

	def test_the_jit_config_is_never_printed(self):
		self.assertNotRegex(self.code, r"\b(set|bash) -[a-wyz]*x|xtrace")
		uses = [line.strip() for line in self.code.splitlines() if "JIT" in line]
		self.assertEqual(uses, ['JIT="$(attr jit-config)"', 'sudo -u runner -H ./run.sh --jitconfig "$JIT"'])

	def test_the_job_does_not_run_as_root(self):
		self.assertRegex(self.code, r"sudo -u runner -H \./run\.sh")

	def test_it_parses(self):
		bash = shutil.which("bash")
		if not bash:
			self.skipTest("no bash here")
		result = subprocess.run([bash, "-n"], input=self.text, capture_output=True, text=True)
		self.assertEqual(result.returncode, 0, result.stderr)


# --- The Terraform ---------------------------------------------------------------------------------------------


def hcl(path):
	"""The file without comments, so a rule cannot be satisfied (or broken) by prose."""
	text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
	kept = []
	for line in text.splitlines():
		out, quoted = [], False
		for i, ch in enumerate(line):
			if ch == '"' and (i == 0 or line[i - 1] != "\\"):
				quoted = not quoted
			if not quoted and (ch == "#" or line.startswith("//", i)):
				break
			out.append(ch)
		kept.append("".join(out))
	return "\n".join(kept)


TF = {path.name: hcl(path) for path in sorted(RUNNERS.glob("*.tf"))}
ALL_TF = "\n".join(TF.values())


def erpnext_project_ids():
	ids = set()
	for path in (ROOT / "infra").glob("*.tfvars"):
		ids.update(re.findall(r'^\s*project_id\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8"), re.M))
	return ids


class Terraform(unittest.TestCase):
	def test_it_refuses_the_erpnext_project(self):
		ids = erpnext_project_ids()
		self.assertTrue(ids, "found no ERPNext project ID in infra/*.tfvars to check against")
		validation = re.search(
			r'variable "project_id".*?condition\s*=\s*(.+?)\n', TF["variables.tf"], re.S
		).group(1)
		for project in ids:
			self.assertIn(f'var.project_id != "{project}"', validation)

	def test_no_resource_names_another_project(self):
		for match in re.finditer(r"^\s*project\s*=\s*(.+)$", ALL_TF, re.M):
			self.assertEqual(match.group(1).strip(), "var.project_id")

	def test_the_state_never_shares_the_erpnext_bucket(self):
		self.assertRegex(TF["versions.tf"], r'backend "gcs" \{\}')
		template = (RUNNERS / "backend.hcl.template").read_text(encoding="utf-8")
		for path in (ROOT / "infra").glob("backend-*.hcl"):
			bucket = re.search(r'^bucket\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8"), re.M).group(1)
			self.assertNotIn(f'"{bucket}"', template)

	def test_the_reconciler_role_is_exactly_this(self):
		block = re.search(
			r'resource "google_project_iam_custom_role".*?permissions\s*=\s*\[(.*?)\]', ALL_TF, re.S
		)
		permissions = set(re.findall(r'"([^"]+)"', block.group(1)))
		self.assertEqual(
			permissions,
			{
				"compute.disks.create",
				"compute.instances.create",
				"compute.instances.delete",
				"compute.instances.get",
				"compute.instances.list",
				"compute.instances.setLabels",
				"compute.instances.setMetadata",
				"compute.subnetworks.use",
				"compute.subnetworks.useExternalIp",
			},
		)

	def test_no_identity_can_be_handed_to_a_vm_and_no_broad_role_exists(self):
		for forbidden in (
			"setServiceAccount",
			"iam.serviceAccounts.actAs",
			"roles/iam.serviceAccountUser",
			"roles/owner",
			"roles/editor",
			"allUsers",
			"allAuthenticatedUsers",
			"google_project_iam_binding",
			"google_project_iam_policy",
		):
			self.assertNotIn(forbidden, ALL_TF)
		roles = set(re.findall(r"^\s*role\s*=\s*(.+)$", ALL_TF, re.M))
		self.assertEqual(
			{r.strip() for r in roles},
			{
				"google_project_iam_custom_role.reconciler.id",
				'"roles/secretmanager.secretAccessor"',
				'"roles/run.invoker"',
			},
		)

	def test_the_key_has_no_value_in_terraform(self):
		self.assertNotIn("google_secret_manager_secret_version", ALL_TF)
		self.assertNotIn("secret_data", ALL_TF)

	def test_nothing_is_allowed_in(self):
		self.assertNotRegex(ALL_TF, r"\ballow\s*\{")
		block = re.search(
			r'resource "google_compute_firewall" "deny_all_ingress" \{(.*?)\n\}', ALL_TF, re.S
		).group(1)
		self.assertIn('direction     = "INGRESS"', block)
		self.assertIn('protocol = "all"', block)

	def test_the_reconciler_is_internal_single_and_called_with_oidc(self):
		self.assertIn('ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY"', ALL_TF)
		self.assertRegex(ALL_TF, r"max_instance_count\s*=\s*1\b")
		self.assertRegex(ALL_TF, r"max_instance_request_concurrency\s*=\s*1\b")
		self.assertIn("oidc_token {", ALL_TF)

	def test_terraform_passes_every_setting_the_reconciler_needs(self):
		needed = set(re.findall(r'need\("([A-Z_0-9]+)"\)', RECONCILER.read_text(encoding="utf-8")))
		given = set(re.findall(r'env \{\s*name\s*=\s*"([A-Z_0-9]+)"', ALL_TF))
		self.assertEqual(needed, given)

	def test_the_pinned_runner_passes_the_reconcilers_own_check(self):
		version = re.search(r'variable "runner_version".*?default\s*=\s*"([^"]+)"', ALL_TF, re.S).group(1)
		sha = re.search(r'variable "runner_sha256".*?default\s*=\s*"([^"]+)"', ALL_TF, re.S).group(1)
		label = re.search(r'variable "runner_label".*?default\s*=\s*"([^"]+)"', ALL_TF, re.S).group(1)
		config(runner_version=version, runner_sha256=sha, label=label)

	def test_no_build_or_root_module_applies_it(self):
		# Applied by hand by the owner, never by Cloud Build from main.
		for path in list((ROOT / "infra").glob("*.tf")) + list((ROOT / "infra").glob("cloudbuild*.yaml")):
			self.assertNotIn("ci-runners", path.read_text(encoding="utf-8"), path.name)

	def test_the_filled_in_copies_and_the_key_file_are_ignored(self):
		ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
		for pattern in (
			"infra/ci-runners/backend.hcl",
			"infra/ci-runners/ci-runners.tfvars",
			"*.private-key.pem",
		):
			self.assertIn(pattern, ignored)


class Readme(unittest.TestCase):
	text = README.read_text(encoding="utf-8")

	def test_it_says_why_spot_vms_and_when_the_switch_happens(self):
		self.assertIn("Spot VMs", self.text)
		self.assertIn("Cloud Run worker pools", self.text)
		self.assertIn("CI_RUNNER_LABEL", self.text)
		self.assertIn("after the flip", self.text)


if __name__ == "__main__":
	unittest.main()
