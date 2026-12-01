"""Bench-free tests for TEST-copy isolation (v1.857.0).

TEST is rebuilt as a copy of production: disks made from prod's snapshots, so it boots with
prod's database, scheduler and credentials. Three things keep that copy from acting on the
outside world, and none of them runs anywhere before a person uses it on a VM:

* infra/isolate_test_copy.py, which switches every integration off and deletes its stored
  secrets. Its lists are held here against each DocType's JSON (a renamed field fails the
  build, not the script at 1 a.m.), every app Single with a Password field must be in it or
  carry a reason, and it is run end to end against a fake site, including the refusal on any
  machine but the test VM (the copy keeps prod's site name);
* startup_script.sh's bench-hold, run for real with a stub curl and systemctl (Linux only);
* the Terraform: an egress lockdown in the test state only, which the VM waits for, and a
  termination action that is no longer DELETE, which is how the test VM disappeared.

Run: python -m unittest erpnext_enhancements.tests.test_isolate_test_copy -v
"""

import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "isolate_test_copy.py"
STARTUP_SCRIPT = REPO_ROOT / "infra" / "configs" / "startup_script.sh"
INFRA = REPO_ROOT / "infra"
APP = REPO_ROOT / "erpnext_enhancements"


def _load_script():
	spec = importlib.util.spec_from_file_location("isolate_test_copy", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


iso = _load_script()


def _app_doctypes():
	"""{DocType name: parsed JSON} for every DocType this app ships."""
	out = {}
	for path in APP.glob("**/doctype/*/*.json"):
		try:
			data = json.loads(path.read_text(encoding="utf-8"))
		except (ValueError, UnicodeDecodeError):
			continue
		if isinstance(data, dict) and data.get("doctype") == "DocType" and data.get("name"):
			out[data["name"]] = data
	return out


DOCTYPES = _app_doctypes()


def _code_only(path):
	"""The file's source with comments and string literals (docstrings included) removed."""
	tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
	dropped = {tokenize.COMMENT, tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
	return " ".join(t.string for t in tokens if t.type not in dropped)


# -- a fake site -------------------------------------------------------------------------------


class FakeMeta:
	def __init__(self, fields):
		self.fields = [SimpleNamespace(fieldname=k, fieldtype=v) for k, v in fields.items()]

	def get_field(self, fieldname):
		return next((f for f in self.fields if f.fieldname == fieldname), None)


class FakeDB:
	def __init__(self, site):
		self.site = site
		self.committed = False
		self.writes = []

	def exists(self, doctype, name):
		return doctype == "DocType" and name in self.site.meta

	def get_single_value(self, doctype, fieldname):
		return self.site.singles.get(doctype, {}).get(fieldname)

	def set_single_value(self, doctype, fieldname, value):
		self.writes.append((doctype, fieldname, value))
		self.site.singles.setdefault(doctype, {})[fieldname] = value

	def sql(self, query, values=None):
		if query.startswith("SELECT COUNT(*) FROM `__Auth` WHERE doctype = %s"):
			return [[1 if tuple(values) in self.site.auth else 0]]
		if query.startswith("DELETE FROM `__Auth` WHERE doctype = %s"):
			self.site.auth.discard(tuple(values))
			return []
		for label, count_sql, fixes in iso.TABLE_RULES:
			if query == count_sql:
				if label in self.site.broken_tables:
					raise RuntimeError("Table doesn't exist")
				return [[self.site.tables.get(label, 0)]]
			if query in fixes:
				self.site.tables[label] = 0
				return []
		raise AssertionError(f"unexpected SQL: {query}")

	def commit(self):
		self.committed = True


class FakeSite:
	"""A copy of production as the script finds it: everything on, every secret stored."""

	def __init__(self):
		self.meta = {}
		self.singles = {}
		self.auth = set()
		self.tables = {label: 3 for label, _, _ in iso.TABLE_RULES}
		self.broken_tables = set()
		self.conf = {"admin_alert_recipients": ["x"], "host_name": "https://prod.example"}
		for doctype, fieldname, safe, _ in iso.SWITCHES:
			fields = self.meta.setdefault(doctype, {})
			fields[fieldname] = "Check" if isinstance(safe, int) else "Data"
			on = (
				(1 - safe)
				if isinstance(safe, int) and safe in (0, 1)
				else (90 if isinstance(safe, int) else "on")
			)
			self.singles.setdefault(doctype, {})[fieldname] = on
		for doctype in iso.SECRET_SINGLES:
			fields = self.meta.setdefault(doctype, {})
			fields["some_secret"] = "Password"
			self.auth.add((doctype, doctype, "some_secret"))
		self.db = FakeDB(self)

	def frappe(self):
		return SimpleNamespace(
			db=self.db, get_meta=lambda dt: FakeMeta(self.meta[dt]), get_site_config=lambda: dict(self.conf)
		)

	def write_conf(self, key, value):
		if value == "None":
			self.conf.pop(key, None)
		else:
			self.conf[key] = value


# -- the tests ---------------------------------------------------------------------------------


class GuardTests(unittest.TestCase):
	def test_only_the_test_vm_passes(self):
		iso.instance_guard("test-erpnext-spot-vm")
		for name in ("", "production-erpnext-standard-vm", "prod-anything", "other-vm"):
			with self.subTest(name=name), self.assertRaises(iso.Refused):
				iso.instance_guard(name)

	def test_a_prod_name_is_refused_even_when_it_is_the_one_asked_for(self):
		with self.assertRaises(iso.Refused):
			iso.instance_guard("production-erpnext-standard-vm", expected="production-erpnext-standard-vm")

	def test_main_refuses_before_it_touches_frappe(self):
		def boom(*a, **k):
			raise AssertionError("frappe imported on a refused run")

		for fetched in (OSError("no metadata server"), "production-erpnext-standard-vm"):
			with self.subTest(fetched=fetched):
				side = (
					{"side_effect": fetched} if isinstance(fetched, Exception) else {"return_value": fetched}
				)
				err = io.StringIO()
				with (
					mock.patch.object(iso, "fetch_instance_name", **side),
					mock.patch.dict(sys.modules, {"frappe": None}),
					redirect_stderr(err),
				):
					self.assertEqual(iso.main(["--site", "erp.sapphirefountains.com", "--apply"]), 2)
				self.assertIn("REFUSED", err.getvalue())


class PlanTests(unittest.TestCase):
	def test_every_switch_names_a_real_field_and_a_valid_value(self):
		for doctype, fieldname, safe, why in iso.SWITCHES:
			with self.subTest(switch=f"{doctype}.{fieldname}"):
				self.assertTrue(why)
				if doctype in iso.CORE_DOCTYPES:
					continue
				self.assertIn(doctype, DOCTYPES, "not a DocType this app ships: add it to CORE_DOCTYPES?")
				self.assertTrue(DOCTYPES[doctype].get("issingle"), "set_single_value needs a Single")
				field = next(
					(f for f in DOCTYPES[doctype]["fields"] if f.get("fieldname") == fieldname), None
				)
				self.assertIsNotNone(field, "field renamed or removed")
				kind = field["fieldtype"]
				if kind == "Check":
					self.assertIn(safe, (0, 1))
				elif kind == "Int":
					self.assertIsInstance(safe, int)
				elif kind == "Select":
					self.assertIn(safe, field.get("options", "").split("\n"))
				else:
					self.assertIsInstance(safe, str)

	def test_every_app_single_with_a_secret_is_cleared_or_kept_for_a_reason(self):
		for name, data in DOCTYPES.items():
			if not data.get("issingle"):
				continue
			if any(f.get("fieldtype") == "Password" for f in data.get("fields", [])):
				with self.subTest(single=name):
					self.assertTrue(
						name in iso.SECRET_SINGLES or iso.SECRETS_KEPT.get(name),
						"a new Single holds a secret: add it to SECRET_SINGLES, or to SECRETS_KEPT with a reason",
					)
		for name in iso.SECRET_SINGLES:
			if name not in iso.CORE_DOCTYPES:
				with self.subTest(listed=name):
					self.assertIn(name, DOCTYPES)
					self.assertTrue(DOCTYPES[name].get("issingle"))
		self.assertFalse(set(iso.SECRET_SINGLES) & set(iso.SECRETS_KEPT))

	def test_it_never_reaches_for_the_apps_quickbooks_code(self):
		# core.api.disconnect revokes the grant at Intuit, and on a copy that grant is prod's.
		code = _code_only(SCRIPT)
		for word in ("disconnect", "revoke", "erpnext_enhancements", "clear_oauth_tokens", "requests"):
			self.assertNotIn(word, code)

	def test_the_counts_are_plain_sql_without_percent_signs(self):
		# frappe.db.sql treats % as a placeholder; a LIKE pattern here would silently count 0.
		for _, count_sql, fixes in iso.TABLE_RULES:
			for statement in (count_sql, *fixes):
				self.assertNotIn("%", statement)


class IsolatorTests(unittest.TestCase):
	def run_once(self, site, apply):
		isolator = iso.Isolator(site.frappe(), site_config_writer=site.write_conf)
		ok = isolator.run(apply=apply)
		return ok, isolator

	def test_check_on_a_fresh_copy_fails_and_writes_nothing(self):
		site = FakeSite()
		ok, isolator = self.run_once(site, apply=False)
		self.assertFalse(ok)
		self.assertEqual(site.db.writes, [])
		self.assertFalse(site.db.committed)
		self.assertIn("admin_alert_recipients", site.conf)
		report = isolator.report(False, "erp.sapphirefountains.com", "test-erpnext-spot-vm")
		self.assertIn("FAIL  Stripe Payments Settings.enabled", report)
		self.assertIn("FAIL  QuickBooks Online Settings.realm_id", report)

	def test_apply_switches_everything_off_and_a_second_check_passes(self):
		site = FakeSite()
		ok, isolator = self.run_once(site, apply=True)
		failed = [line for line in isolator.lines if not line[0]]
		self.assertTrue(ok, failed)
		self.assertTrue(site.db.committed)
		self.assertEqual(site.auth, set())
		self.assertEqual(set(site.tables.values()), {0})
		self.assertEqual(site.conf["maintenance_mode"], 1)
		self.assertEqual(site.conf["pause_scheduler"], 1)
		self.assertEqual(site.conf["mute_emails"], 1)
		self.assertEqual(site.conf["host_name"], iso.TEST_HOST_NAME)
		self.assertNotIn("admin_alert_recipients", site.conf)
		for doctype, fieldname, safe, _ in iso.SWITCHES:
			self.assertEqual(site.singles[doctype][fieldname], safe, f"{doctype}.{fieldname}")
		ok, _ = self.run_once(site, apply=False)
		self.assertTrue(ok)

	def test_a_doctype_the_site_lacks_is_fine_and_a_missing_field_is_not(self):
		site = FakeSite()
		del site.meta["Marketing Settings"]
		site.meta["Web Store Settings"].pop("enabled")
		ok, isolator = self.run_once(site, apply=True)
		lines = {label: (good, detail) for good, label, detail in isolator.lines}
		self.assertTrue(lines["Marketing Settings.enabled"][0])
		self.assertFalse(lines["Web Store Settings.enabled"][0])
		self.assertIn("FIELD MISSING", lines["Web Store Settings.enabled"][1])
		self.assertFalse(ok)

	def test_a_missing_table_is_reported_and_the_rest_still_runs(self):
		site = FakeSite()
		site.broken_tables.add("Banks holding a Plaid access token")
		ok, isolator = self.run_once(site, apply=True)
		self.assertFalse(ok)
		bad = [line for line in isolator.lines if not line[0]]
		self.assertEqual([line[1] for line in bad], ["Banks holding a Plaid access token"])
		self.assertEqual(site.tables["Webhooks enabled"], 0)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "runs a shell block")
class StartupHoldTests(unittest.TestCase):
	"""The startup script's hold block, cut out and run with a stub curl and systemctl."""

	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root)
		self.bin = self.root / "bin"
		self.bin.mkdir()
		self.log = self.root / "calls.log"
		units = self.root / "etc" / "systemd" / "system"
		units.mkdir(parents=True)
		(units / "frappe-bench.service").write_text("[Unit]\n")
		script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		start = script.index("BENCH_HOLD=$(")
		end = script.index("# ── Ensure deploy user exists")
		block = script[start:end].replace("/etc/systemd/system", str(units))
		self.block = self.root / "block.sh"
		self.block.write_text(block)
		self._exe("systemctl", f'echo "systemctl $*" >> {self.log}')

	def _exe(self, name, body):
		path = self.bin / name
		path.write_text(f"#!/bin/sh\n{body}\n")
		path.chmod(0o755)

	def run_block(self, curl_body):
		self._exe("curl", curl_body)
		result = subprocess.run(
			["bash", str(self.block)],
			env={"PATH": f"{self.bin}:/usr/bin:/bin"},
			capture_output=True,
			text=True,
			timeout=30,
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		return self.log.read_text().splitlines() if self.log.exists() else []

	def test_held_vm_stops_the_bench_and_runs_only_redis(self):
		calls = self.run_block('case "$*" in *bench-hold*) printf true;; *) exit 22;; esac')
		self.assertIn("systemctl stop frappe-bench", calls)
		self.assertIn("systemctl start frappe-bench-redis-cache frappe-bench-redis-queue", calls)
		self.assertNotIn("systemctl start frappe-bench", calls)

	def test_no_attribute_starts_the_bench_as_before(self):
		# The metadata server answers 404 for an attribute that is not set: curl -f exits 22.
		calls = self.run_block("exit 22")
		self.assertEqual(calls, ["systemctl enable frappe-bench", "systemctl start frappe-bench"])

	def test_any_other_value_is_not_a_hold(self):
		calls = self.run_block("printf false")
		self.assertIn("systemctl start frappe-bench", calls)
		self.assertNotIn("systemctl stop frappe-bench", calls)


class TerraformTests(unittest.TestCase):
	def setUp(self):
		self.compute = (INFRA / "compute.tf").read_text(encoding="utf-8")
		self.spot_yaml = (INFRA / "configs" / "spot_vm.yaml").read_text(encoding="utf-8")
		self.test_vars = (INFRA / "test.tfvars").read_text(encoding="utf-8")
		self.prod_vars = (INFRA / "prod.tfvars").read_text(encoding="utf-8")

	def _resource(self, kind, name):
		start = self.compute.index(f'resource "{kind}" "{name}"')
		return self.compute[start : self.compute.index("\n}\n", start)]

	def test_a_preempted_test_vm_is_no_longer_deleted(self):
		self.assertNotRegex(self.spot_yaml, r'termination_action:\s*"DELETE"')
		self.assertIn('termination_action: "${spot_vm_termination_action}"', self.spot_yaml)
		self.assertRegex(self.test_vars, r'(?m)^spot_vm_termination_action\s*=\s*"STOP"')

	def test_the_lockdown_exists_only_in_the_test_state_and_denies_all_egress(self):
		rule = self._resource("google_compute_firewall", "test_vm_egress_lockdown")
		self.assertIn('var.deployment_mode == "test"', rule)
		self.assertIn("var.test_vm_isolation", rule)
		self.assertIn('direction          = "EGRESS"', rule)
		self.assertIn('destination_ranges = ["0.0.0.0/0"]', rule)
		self.assertRegex(rule, r'deny \{\s*protocol = "all"\s*\}')
		self.assertIn("target_tags        = [local.test_vm_isolation_tag]", rule)
		self.assertNotIn("test_vm_isolation", self.prod_vars)

	def test_the_vm_waits_for_the_lockdown(self):
		# Anchored to a line start: compute.tf keeps a commented-out copy of the module above it.
		start = re.search(r'(?m)^module "spot_vm" \{', self.compute).start()
		module = self.compute[start : self.compute.index("\n}\n", start)]
		self.assertIn("depends_on = [google_compute_firewall.test_vm_egress_lockdown]", module)
		self.assertIn("provisioning_model = var.spot_vm_provisioning_model", module)

	def test_test_tfvars_builds_an_isolated_vm_in_the_load_balancers_zone(self):
		self.assertRegex(self.test_vars, r"(?m)^test_vm_isolation\s*=\s*true")
		self.assertRegex(self.test_vars, r'(?m)^spot_vm_zone\s*=\s*"us-central1-a"')
		# A snapshot name committed here would read as if it rebuilt the disks on every apply.
		self.assertNotRegex(self.test_vars, r"(?m)^spot_vm_(boot|data)_snapshot\s*=")

	def test_bench_hold_metadata_follows_the_isolation_switch(self):
		self.assertIn("bench_hold                         = var.test_vm_isolation", self.compute)
		self.assertIn('bench-hold: "true"', self.spot_yaml)

	def test_the_data_snapshot_lookup_matches_the_disk_actually_snapshotted(self):
		# "-data-disk" was the pre-July name; every snapshot since is of "-data-restored".
		self.assertNotIn("-data-disk.*", self.compute)
		self.assertIn('filter      = "sourceDisk eq \\".*${var.spot_vm_name}-data.*\\""', self.compute)


if __name__ == "__main__":
	unittest.main()
