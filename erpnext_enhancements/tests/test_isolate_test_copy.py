"""Bench-free tests for TEST-copy isolation (v1.862.0).

TEST is rebuilt as a copy of production: disks made from prod's snapshots, so it boots with
prod's database, scheduler and credentials. Three things keep that copy from acting on the
outside world, and none of them runs anywhere before a person uses it on a VM:

* infra/isolate_test_copy.py, which switches every integration off and takes away every
  credential that would work against prod: every encrypted secret, then the encryption key
  itself, plus prod's sessions, OAuth tokens and API keys. Its lists are held here against each
  DocType's JSON (a renamed field fails the build, not the script at 1 a.m.), every app Single
  with a Password field must be listed, and it is run end to end against a fake site, including
  the refusal on any machine but the test VM (the copy keeps prod's site name);
* startup_script.sh's bench-hold, both halves run for real with a stub curl, sleep and
  systemctl (Linux only): first thing at boot, fail closed, and again after the unit refresh;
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
SITE_CONFIG = "/sites/erp.example/site_config.json"
COMMON_CONFIG = "/sites/common_site_config.json"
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
		auth = self.site.auth  # {(doctype, name, fieldname): encrypted}
		if query.startswith("SELECT COUNT(*) FROM `__Auth` WHERE doctype = %s"):
			return [[1 if tuple(values) in auth else 0]]
		if query.startswith("DELETE FROM `__Auth` WHERE doctype = %s"):
			auth.pop(tuple(values), None)
			return []
		if query == "SELECT COUNT(*) FROM `__Auth` WHERE encrypted = 1":
			return [[sum(1 for enc in auth.values() if enc)]]
		if query == "DELETE FROM `__Auth` WHERE encrypted = 1":
			for key in [k for k, enc in auth.items() if enc and k not in self.site.stubborn_auth]:
				del auth[key]
			return []
		if "FROM `tabUser` WHERE enabled = 1 AND name NOT IN" in query or query.startswith(
			"UPDATE `tabUser` SET enabled = 0"
		):
			keep = set(values)
			if query.startswith("UPDATE"):
				for user in self.site.users:
					if user not in keep:
						self.site.users[user] = 0
				return []
			return [[sum(1 for u, on in self.site.users.items() if on and u not in keep)]]
		for label, count_sql, fixes in iso.TABLE_RULES:
			if "%(isolated_at)s" in query and values != {"isolated_at": self.site.expected_marker()}:
				raise AssertionError(f"marker not passed: {values!r}")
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
		# Encrypted secrets beyond the listed Singles (OAuth clients, API secrets, the payments
		# app), and a user's password hash, which is not encrypted and must survive.
		self.auth = {
			("Connected App", "google", "client_secret"): 1,
			("Social Login Key", "google", "client_secret"): 1,
			("User", "someone@example.com", "api_secret"): 1,
			("Stripe Settings", "Stripe", "secret_key"): 1,
			("User", "someone@example.com", "password"): 0,
		}
		self.stubborn_auth = set()
		self.tables = {label: 3 for label, _, _ in iso.TABLE_RULES}
		self.broken_tables = set()
		self.users = {"Administrator": 1, "Guest": 1, "lena@example.com": 1, "customer@example.com": 1}
		self.clock = iter(f"2026-12-02 10:00:{n:02d}.000000" for n in range(60))
		# site_config.json; common_site_config.json is self.common. frappe merges them, the site's
		# file winning, and that merged view is what get_site_config() returns.
		self.conf = {
			"admin_alert_recipients": ["x"],
			"host_name": "https://prod.example",
			"encryption_key": "PRODKEY",
		}
		self.common = {}
		self.cache_clears = 0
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
			self.auth[(doctype, doctype, "some_secret")] = 1
		self.db = FakeDB(self)

	def expected_marker(self):
		return self.conf.get(iso.ISOLATED_AT_KEY) or iso.NO_MARKER_YET

	def frappe(self):
		return SimpleNamespace(
			db=self.db,
			get_meta=lambda dt: FakeMeta(self.meta[dt]),
			get_site_config=lambda: {**self.common, **self.conf},
			utils=SimpleNamespace(now=lambda: next(self.clock)),
			clear_cache=self._clear_cache,
		)

	def _clear_cache(self):
		self.cache_clears += 1

	def _file(self, path):
		return self.common if path == COMMON_CONFIG else self.conf

	def write_conf(self, key, value, site_config_path=None):
		target = self._file(site_config_path)
		if value == "None":
			target.pop(key, None)
		else:
			target[key] = value

	def read_config(self, path):
		return dict(self._file(path))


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

	def test_otp_enroll_is_refused_off_the_test_vm_and_cannot_ride_with_apply(self):
		err = io.StringIO()
		with (
			mock.patch.object(iso, "fetch_instance_name", return_value="production-erpnext-standard-vm"),
			mock.patch.dict(sys.modules, {"frappe": None}),
			redirect_stderr(err),
		):
			self.assertEqual(iso.main(["--site", "x", "--otp-enroll", "lena@example.com"]), 2)
		with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
			iso.main(["--site", "x", "--apply", "--otp-enroll", "lena@example.com"])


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

	def test_every_app_single_with_a_secret_is_listed(self):
		# The blanket __Auth wipe takes every encrypted secret anyway; the list is what names
		# each integration's credential in the report, so a new one should be added to it.
		for name, data in DOCTYPES.items():
			if not data.get("issingle"):
				continue
			if any(f.get("fieldtype") == "Password" for f in data.get("fields", [])):
				with self.subTest(single=name):
					self.assertIn(
						name, iso.SECRET_SINGLES, "a new Single holds a secret: add it to SECRET_SINGLES"
					)
		for name in iso.SECRET_SINGLES:
			if name not in iso.CORE_DOCTYPES:
				with self.subTest(listed=name):
					self.assertIn(name, DOCTYPES)
					self.assertTrue(DOCTYPES[name].get("issingle"))
		self.assertFalse(hasattr(iso, "SECRETS_KEPT"), "nothing encrypted survives isolation any more")

	def test_only_enumerations_print_their_value(self):
		# Everything else that is text is shown as "set (N chars)": the report is pasted into chats.
		text_switches = {(d, f) for d, f, safe, _ in iso.SWITCHES if isinstance(safe, str)}
		self.assertLessEqual(iso.PRINTABLE_TEXT_FIELDS, text_switches)
		for _doctype, fieldname in iso.PRINTABLE_TEXT_FIELDS:
			self.assertNotRegex(fieldname, r"(key|secret|token|password|credential|_id|url)", fieldname)

	def test_it_never_reaches_for_the_apps_quickbooks_code(self):
		# core.api.disconnect revokes the grant at Intuit, and on a copy that grant is prod's.
		code = _code_only(SCRIPT)
		for word in ("disconnect", "revoke", "erpnext_enhancements", "clear_oauth_tokens", "requests"):
			self.assertNotIn(word, code)

	def test_the_counts_are_plain_sql_without_stray_percent_signs(self):
		# frappe.db.sql treats % as a placeholder; a LIKE pattern here would silently count 0.
		# The one placeholder allowed is the isolation marker.
		for _, count_sql, fixes in iso.TABLE_RULES:
			for statement in (count_sql, *fixes):
				self.assertNotIn("%", statement.replace("%(isolated_at)s", ""))

	def test_prod_credentials_are_covered(self):
		labels = " | ".join(label for label, _, _ in iso.TABLE_RULES)
		for table in ("tabSessions", "tabOAuth Bearer Token", "tabOAuth Authorization Code", "tabUser"):
			with self.subTest(table=table):
				self.assertTrue(any(f"`{table}`" in count for _, count, _ in iso.TABLE_RULES), labels)
		# Sessions, tokens and keys made on TEST after the isolation are its own: only older rows count.
		for _, count_sql, fixes in iso.TABLE_RULES:
			if any(t in count_sql for t in ("tabSessions", "tabOAuth", "api_key")):
				self.assertIn("< %(isolated_at)s", count_sql)
				for fix in fixes:
					self.assertIn("< %(isolated_at)s", fix)


class IsolatorTests(unittest.TestCase):
	def run_once(self, site, apply, allow_users=None):
		isolator = iso.Isolator(
			site.frappe(),
			site_config_writer=site.write_conf,
			new_key=lambda: "TESTKEY",
			allow_users=allow_users,
			config_files={"site_config.json": SITE_CONFIG, "common_site_config.json": COMMON_CONFIG},
			read_config=site.read_config,
		)
		ok = isolator.run(apply=apply)
		return ok, isolator

	def test_apply_turns_password_sign_in_back_on_and_removes_prods_two_factor_seeds(self):
		site = FakeSite()
		ok, isolator = self.run_once(site, apply=False)
		lines = {label: good for good, label, _ in isolator.lines}
		self.assertFalse(lines["System Settings.disable_user_pass_login"])
		self.assertFalse(lines["Two-factor seeds copied from prod"])
		self.assertEqual(site.cache_clears, 0, "a --check must not touch the cache")
		ok, isolator = self.run_once(site, apply=True)
		self.assertTrue(ok, [line for line in isolator.lines if not line[0]])
		self.assertEqual(site.singles["System Settings"]["disable_user_pass_login"], 0)
		self.assertEqual(site.tables["Two-factor seeds copied from prod"], 0)
		self.assertEqual(site.cache_clears, 1)

	def test_a_key_only_in_the_common_config_is_found_and_removed(self):
		# Prod's copy keeps admin_alert_recipients in common_site_config.json, where deleting it
		# from the site's file could never reach it: the operations manager's first --apply ended 97 OK, 1 FAIL.
		site = FakeSite()
		site.conf.pop("admin_alert_recipients")
		site.common["admin_alert_recipients"] = ["ops@example.com"]
		ok, isolator = self.run_once(site, apply=False)
		lines = {label: (good, detail) for good, label, detail in isolator.lines}
		self.assertFalse(lines["site_config admin_alert_recipients"][0])
		self.assertEqual(lines["site_config admin_alert_recipients"][1], "set in common_site_config.json")
		ok, isolator = self.run_once(site, apply=True)
		self.assertTrue(ok, [line for line in isolator.lines if not line[0]])
		self.assertNotIn("admin_alert_recipients", site.common)
		self.assertNotIn("admin_alert_recipients", {**site.common, **site.conf})

	def test_config_files_are_read_one_by_one_and_a_missing_one_is_empty(self):
		root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, root)
		(root / "common_site_config.json").write_text(json.dumps({"admin_alert_recipients": ["x"]}))
		self.assertEqual(
			iso._read_json(str(root / "common_site_config.json")), {"admin_alert_recipients": ["x"]}
		)
		self.assertEqual(iso._read_json(str(root / "missing.json")), {})

	def test_a_key_in_both_files_is_removed_from_both(self):
		site = FakeSite()
		site.common["admin_alert_recipients"] = ["ops@example.com"]
		ok, isolator = self.run_once(site, apply=False)
		lines = {label: detail for _, label, detail in isolator.lines}
		self.assertEqual(
			lines["site_config admin_alert_recipients"], "set in site_config.json and common_site_config.json"
		)
		self.run_once(site, apply=True)
		self.assertNotIn("admin_alert_recipients", site.conf)
		self.assertNotIn("admin_alert_recipients", site.common)

	def test_the_common_file_keeps_its_other_keys(self):
		site = FakeSite()
		site.common.update({"admin_alert_recipients": ["x"], "redis_cache": "redis://127.0.0.1:13000"})
		self.run_once(site, apply=True)
		self.assertEqual(site.common, {"redis_cache": "redis://127.0.0.1:13000"})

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
		# Every encrypted secret is gone; the password hash stays.
		self.assertEqual(site.auth, {("User", "someone@example.com", "password"): 0})
		self.assertEqual(site.conf["encryption_key"], "TESTKEY")
		self.assertIn(iso.KEY_REPLACED_AT_KEY, site.conf)
		self.assertIn(iso.ISOLATED_AT_KEY, site.conf)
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

	def test_the_report_never_prints_a_credential(self):
		fakes = {
			("Travel Settings", "google_maps_api_key"): "fake-maps-key-not-for-print-0001",
			("QuickBooks Online Settings", "realm_id"): "fake-realm-not-for-print-9130",
			("Offsite Backup Settings", "drive_folder_id"): "fake-folder-not-for-print-abc",
			("GA4 Settings", "credentials_json"): "/private/files/fake-creds-not-for-print.json",
			("Triton Settings", "gateway_url"): "https://gateway.example/fake-not-for-print",
		}
		for apply in (False, True):
			with self.subTest(apply=apply):
				site = FakeSite()
				for (doctype, fieldname), value in fakes.items():
					site.singles[doctype][fieldname] = value
				site.singles["QuickBooks Online Settings"]["status"] = "Connected"
				_, isolator = self.run_once(site, apply=apply)
				report = isolator.report(apply, "erp.sapphirefountains.com", "test-erpnext-spot-vm")
				for value in fakes.values():
					self.assertNotIn(value, report)
					self.assertNotIn("not-for-print", report)
				if not apply:
					self.assertIn("Travel Settings.google_maps_api_key  = set (32 chars)", report)
					self.assertIn("QuickBooks Online Settings.status  = 'Connected'", report)
				else:
					self.assertIn("Travel Settings.google_maps_api_key  = empty", report)

	def test_a_secret_stored_after_the_key_change_is_tests_own(self):
		site = FakeSite()
		self.run_once(site, apply=True)
		site.auth[("Stripe Payments Settings", "Stripe Payments Settings", "secret_key")] = 1  # a test key
		site.meta["Stripe Payments Settings"]["secret_key"] = "Password"
		ok, isolator = self.run_once(site, apply=False)
		lines = {label: (good, detail) for good, label, detail in isolator.lines}
		self.assertTrue(lines["Encrypted secrets and prod's encryption_key"][0])
		self.assertIn("1 stored since", lines["Encrypted secrets and prod's encryption_key"][1])
		# The per-integration line still names it, so the report shows what someone entered, and
		# a re-run of --apply leaves it alone.
		self.assertTrue(lines["Stripe Payments Settings.secret_key"][0])
		self.assertIn("TEST's own key", lines["Stripe Payments Settings.secret_key"][1])
		self.assertTrue(ok, [line for line in isolator.lines if not line[0]])
		self.run_once(site, apply=True)
		self.assertIn(("Stripe Payments Settings", "Stripe Payments Settings", "secret_key"), site.auth)
		self.assertEqual(site.conf["encryption_key"], "TESTKEY")

	def test_the_key_is_not_replaced_while_prod_secrets_remain(self):
		site = FakeSite()
		site.stubborn_auth.add(("Connected App", "google", "client_secret"))
		ok, isolator = self.run_once(site, apply=True)
		self.assertFalse(ok)
		self.assertEqual(site.conf["encryption_key"], "PRODKEY")
		self.assertNotIn(iso.KEY_REPLACED_AT_KEY, site.conf)
		bad = [line for line in isolator.lines if not line[0]]
		self.assertEqual([line[1] for line in bad], ["Encrypted secrets and prod's encryption_key"])

	def test_the_isolation_marker_is_set_once(self):
		site = FakeSite()
		self.run_once(site, apply=True)
		first = site.conf[iso.ISOLATED_AT_KEY]
		self.run_once(site, apply=True)
		self.assertEqual(site.conf[iso.ISOLATED_AT_KEY], first)

	def test_before_any_apply_every_session_counts_as_prods(self):
		site = FakeSite()
		ok, isolator = self.run_once(site, apply=False)  # the fake asserts the marker passed
		lines = {label: good for good, label, _ in isolator.lines}
		self.assertFalse(lines["Sessions from before the isolation (prod's sign-ins)"])

	def test_allow_users_disables_everyone_else(self):
		site = FakeSite()
		ok, isolator = self.run_once(site, apply=True, allow_users=["lena@example.com", " "])
		self.assertTrue(ok, [line for line in isolator.lines if not line[0]])
		self.assertEqual(
			site.users,
			{"Administrator": 1, "Guest": 1, "lena@example.com": 1, "customer@example.com": 0},
		)
		self.assertEqual(site.conf[iso.ALLOWED_USERS_KEY], ["lena@example.com"])
		# A later --check reads the stored list without being told it again.
		site.users["customer@example.com"] = 1
		ok, _ = self.run_once(site, apply=False)
		self.assertFalse(ok)

	def test_without_an_allow_list_the_report_says_everyone_can_sign_in(self):
		site = FakeSite()
		_, isolator = self.run_once(site, apply=True)
		lines = {label: (good, detail) for good, label, detail in isolator.lines}
		self.assertTrue(lines["Users enabled outside the allow list"][0])
		self.assertIn("every prod user can still sign in", lines["Users enabled outside the allow list"][1])
		self.assertEqual(site.users["customer@example.com"], 1)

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


class FakeTwoFactor:
	"""frappe.twofactor as enroll_otp uses it."""

	def __init__(self, defaults):
		self.defaults = defaults
		self.pyotp = SimpleNamespace(
			TOTP=lambda secret: SimpleNamespace(
				provisioning_uri=lambda name, issuer_name: (
					f"otpauth://totp/{issuer_name}:{name}?secret={secret}&issuer={issuer_name}"
				)
			)
		)

	def clear_default(self, key):
		self.defaults.pop(key, None)

	def set_default(self, key, value):
		self.defaults[key] = value

	def get_otpsecret_for_(self, user):
		return self.defaults.setdefault(user + "_otpsecret", "NEWTESTSEED2345")


class EnrollTests(unittest.TestCase):
	def setUp(self):
		self.conf = {
			iso.KEY_REPLACED_AT_KEY: "2026-12-02 10:00:00",
			iso.ALLOWED_USERS_KEY: ["lena@example.com"],
		}
		self.settings = {"enable_two_factor_auth": 1}
		self.defaults = {"lena@example.com_otpsecret": "PRODSEEDCOPIED77", "lena@example.com_otplogin": 1}
		self.committed = []
		self.frappe = SimpleNamespace(
			get_site_config=lambda: dict(self.conf),
			get_system_settings=lambda key: {"otp_issuer_name": "Sapphire TEST"}.get(key),
			db=SimpleNamespace(
				get_single_value=lambda dt, field: self.settings.get(field),
				commit=lambda: self.committed.append(1),
			),
		)
		self.twofactor = FakeTwoFactor(self.defaults)
		self.out = []
		self.qr_for = []

	def enroll(self, user="lena@example.com"):
		def qr(uri):
			self.qr_for.append(uri)
			return "<qr>"

		return iso.enroll_otp(self.frappe, user, self.twofactor, render_qr=qr, out=self.out.append)

	def test_a_new_seed_replaces_prods_and_its_qr_is_shown(self):
		self.assertEqual(self.enroll(), 0)
		self.assertEqual(self.defaults["lena@example.com_otpsecret"], "NEWTESTSEED2345")
		self.assertEqual(self.defaults["lena@example.com_otplogin"], 1)
		self.assertTrue(self.committed)
		uri = "otpauth://totp/Sapphire TEST:lena@example.com?secret=NEWTESTSEED2345&issuer=Sapphire TEST"
		self.assertEqual(self.qr_for, [uri])
		text = "\n".join(self.out)
		self.assertNotIn("PRODSEEDCOPIED77", text)
		self.assertIn("<qr>", text)
		self.assertIn("in person", text)

	def test_refused_before_the_copy_is_isolated(self):
		del self.conf[iso.KEY_REPLACED_AT_KEY]
		self.assertEqual(self.enroll(), 2)
		self.assertEqual(self.defaults["lena@example.com_otpsecret"], "PRODSEEDCOPIED77")
		self.assertEqual(self.qr_for, [])

	def test_refused_for_anyone_off_the_allow_list(self):
		self.assertEqual(self.enroll("someone@example.com"), 2)
		self.assertNotIn("someone@example.com_otpsecret", self.defaults)
		self.assertEqual(self.qr_for, [])

	def test_nothing_to_do_when_two_factor_is_off(self):
		self.settings["enable_two_factor_auth"] = 0
		self.assertEqual(self.enroll(), 1)
		self.assertEqual(self.qr_for, [])


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "runs a shell block")
class StartupHoldTests(unittest.TestCase):
	"""The startup script's two hold blocks, cut out and run with a stub curl, sleep and systemctl.

	The first reads bench-hold at the very top of the script and stops the bench; the second,
	after the unit refresh (which enables frappe-bench), disables it again and starts only Redis.
	"""

	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root)
		self.bin = self.root / "bin"
		self.bin.mkdir()
		self.log = self.root / "calls.log"
		self.units = self.root / "etc" / "systemd" / "system"
		self.units.mkdir(parents=True)
		(self.units / "frappe-bench.service").write_text("[Unit]\n")
		self.script = STARTUP_SCRIPT.read_text(encoding="utf-8")
		self._exe("systemctl", f'echo "systemctl $*" >> {self.log}')
		self._exe("sleep", f'echo "sleep $*" >> {self.log}')

	def _exe(self, name, body):
		path = self.bin / name
		path.write_text(f"#!/bin/sh\n{body}\n")
		path.chmod(0o755)

	def _block(self, start_marker, end_marker, prefix="", suffix="", template=None):
		start = self.script.index(start_marker)
		block = self.script[start : self.script.index(end_marker, start)]
		# What compute.tf's templatefile() would substitute.
		for name, value in (template or {}).items():
			block = block.replace("${" + name + "}", value)
		self.assertNotIn("${", block, "a template variable the test did not render")
		path = self.root / "block.sh"
		path.write_text(prefix + block.replace("/etc/systemd/system", str(self.units)) + suffix)
		result = subprocess.run(
			["bash", str(path)],
			env={"PATH": f"{self.bin}:/usr/bin:/bin"},
			capture_output=True,
			text=True,
			timeout=30,
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		calls = self.log.read_text().splitlines() if self.log.exists() else []
		return result.stdout, calls

	def read_hold(self, curl_body, fail_closed=True):
		"""fail_closed=True is the isolated TEST copy's render, False prod's."""
		self._exe("curl", f'echo "curl" >> {self.log}\n{curl_body}')
		out, calls = self._block(
			"# ── Isolation hold, before anything else",
			"# ── Is this a first-boot or a reboot?",
			suffix='\necho "HOLD=$BENCH_HOLD"\n',
			template={"bench_hold_fail_closed": "true" if fail_closed else "false"},
		)
		return out.strip().splitlines()[-1], [c for c in calls if c != "curl"], calls.count("curl")

	def test_hold_true_stops_the_bench_first_thing(self):
		hold, calls, tries = self.read_hold(
			"printf 'HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\n\\r\\ntrue'"
		)
		self.assertEqual(hold, "HOLD=true")
		self.assertEqual(calls, ["systemctl disable frappe-bench", "systemctl stop frappe-bench"])
		self.assertEqual(tries, 1)

	def test_a_404_is_the_only_answer_that_means_no_hold(self):
		hold, calls, tries = self.read_hold("printf 'HTTP/1.1 404 Not Found\\r\\n\\r\\nnot found'")
		self.assertEqual(hold, "HOLD=none")
		self.assertEqual(calls, [])
		self.assertEqual(tries, 1)

	def test_another_value_is_not_a_hold(self):
		hold, calls, _ = self.read_hold("printf 'HTTP/1.1 200 OK\\r\\n\\r\\nfalse'")
		self.assertEqual(hold, "HOLD=false")
		self.assertEqual(calls, [])

	def test_errors_retry_then_hold(self):
		for body in ("printf 'HTTP/1.1 503 Service Unavailable\\r\\n\\r\\n'", "exit 7"):
			with self.subTest(body=body):
				self.log.unlink(missing_ok=True)
				hold, calls, tries = self.read_hold(body)
				self.assertEqual(hold, "HOLD=true")
				self.assertEqual(tries, 10)
				self.assertEqual(
					calls[-2:], ["systemctl disable frappe-bench", "systemctl stop frappe-bench"]
				)
				self.assertEqual(sum(1 for c in calls if c.startswith("sleep")), 9)  # between tries

	# -- prod's render: fails open -----------------------------------------------------------------
	def test_on_prod_an_error_or_no_answer_is_no_hold(self):
		for body in ("printf 'HTTP/1.1 503 Service Unavailable\\r\\n\\r\\n'", "exit 7", "exit 28"):
			with self.subTest(body=body):
				self.log.unlink(missing_ok=True)
				hold, calls, tries = self.read_hold(body, fail_closed=False)
				self.assertEqual(hold, "HOLD=none")
				self.assertEqual(tries, 1, "prod does not wait on a metadata server that will not answer")
				self.assertEqual(calls, [])

	def test_on_prod_a_404_is_no_hold(self):
		hold, calls, tries = self.read_hold(
			"printf 'HTTP/1.1 404 Not Found\\r\\n\\r\\nnot found'", fail_closed=False
		)
		self.assertEqual((hold, calls, tries), ("HOLD=none", [], 1))

	def test_on_prod_only_an_explicit_true_holds(self):
		hold, calls, _ = self.read_hold("printf 'HTTP/1.1 200 OK\\r\\n\\r\\ntrue'", fail_closed=False)
		self.assertEqual(hold, "HOLD=true")
		self.assertEqual(calls, ["systemctl disable frappe-bench", "systemctl stop frappe-bench"])

	def start_block(self, hold):
		_, calls = self._block(
			"# ── Start the bench (while held: only its Redis)",
			"# ── Ensure deploy user exists",
			prefix=f"BENCH_HOLD={hold}\n",
		)
		return calls

	def test_held_vm_disables_the_bench_again_and_runs_only_redis(self):
		self.assertEqual(
			self.start_block("true"),
			[
				"systemctl disable frappe-bench",
				"systemctl start frappe-bench-redis-cache frappe-bench-redis-queue",
			],
		)

	def test_no_hold_starts_the_bench_as_before(self):
		self.assertEqual(
			self.start_block("none"), ["systemctl enable frappe-bench", "systemctl start frappe-bench"]
		)

	def test_the_first_boot_install_never_runs_while_held(self):
		self.assertIn('if [ "$SKIP_FIRST_BOOT" = false ] && [ "$BENCH_HOLD" = "true" ]; then', self.script)
		self.assertLess(
			self.script.index("# ── Isolation hold, before anything else"),
			self.script.index("# ── Mount data disk"),
		)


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

	def test_test_tfvars_states_the_isolation_switch_and_pins_the_zone(self):
		# Explicit either way: true while a fresh copy of prod is being built and isolated, false
		# once its lockdown is lifted (step 9). Left out, it would silently mean false.
		self.assertRegex(self.test_vars, r"(?m)^test_vm_isolation\s*=\s*(true|false)\s*$")
		self.assertIn("Set it back to true BEFORE building TEST from prod's snapshots again", self.test_vars)
		self.assertRegex(self.test_vars, r'(?m)^spot_vm_zone\s*=\s*"us-central1-a"')
		# A snapshot name committed here would read as if it rebuilt the disks on every apply.
		self.assertNotRegex(self.test_vars, r"(?m)^spot_vm_(boot|data)_snapshot\s*=")

	def test_only_the_isolated_test_vm_fails_closed(self):
		# Two renders of startup_script.sh: prod's must never hold its bench on a metadata error.
		prod_render = self.compute[self.compute.index("startup_script_raw = templatefile(") :]
		prod_render = prod_render[: prod_render.index("})")]
		self.assertIn("bench_hold_fail_closed   = false", prod_render)
		spot_render = self.compute[self.compute.index("spot_startup_script_raw = templatefile(") :]
		spot_render = spot_render[: spot_render.index("})")]
		self.assertIn("bench_hold_fail_closed   = var.test_vm_isolation", spot_render)
		compute_vm = self.compute[
			re.search(r"(?m)^\s+compute_vm_config = yamldecode\(", self.compute).start() :
		]
		compute_vm = compute_vm[: compute_vm.index("}))")]
		self.assertIn("local.startup_script_yaml", compute_vm)
		self.assertNotIn("spot_startup_script_yaml", compute_vm)
		spot_vm = self.compute[re.search(r"(?m)^\s+spot_vm_config = yamldecode\(", self.compute).start() :]
		spot_vm = spot_vm[: spot_vm.index("}))")]
		self.assertIn("local.spot_startup_script_yaml", spot_vm)

	def test_bench_hold_metadata_follows_the_isolation_switch(self):
		self.assertIn("bench_hold                         = var.test_vm_isolation", self.compute)
		self.assertIn('bench-hold: "true"', self.spot_yaml)

	def test_the_data_snapshot_lookup_matches_the_disk_actually_snapshotted(self):
		# "-data-disk" was the pre-July name; every snapshot since is of "-data-restored".
		self.assertNotIn("-data-disk.*", self.compute)
		self.assertIn('filter      = "sourceDisk eq \\".*${var.spot_vm_name}-data.*\\""', self.compute)


if __name__ == "__main__":
	unittest.main()
