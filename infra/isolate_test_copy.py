#!/usr/bin/env python3
"""Switch off everything a TEST copy of production could do to the outside world, then check it.

A copy of prod's database carries prod's live integration state: an enabled scheduler, the
QuickBooks grant, Stripe's live key, Plaid, mail accounts, the Google service account, Twilio
through the Triton gateway, the social accounts. Booted as it is, it would rotate prod's
QuickBooks refresh token (the hourly refresh checks only ``realm_id``), charge saved cards
(Stripe's hourly autopay sweep), rewrite or delete prod's calendar events (they are keyed on the
site name, and a copy keeps prod's), move files out of prod's watched Drive folder, trash prod's
older offsite backups, text staff and publish social posts. infra/docs/test-environment.md has
the whole procedure; this script is its isolation step.

Run it ON THE TEST VM, as the frappe user, from the bench's sites directory. Keep the file in
frappe's home rather than /tmp: Python puts the script's own directory first on sys.path, and
anyone can write to /tmp. Call the bench's Python by its full path: on prod and its copies `sites`
is a symlink to /data/frappe-sites, so `../env/bin/python` from inside it does not exist. Nothing
in the script itself depends on where the bench is: frappe finds it from its own install, and the
site from the current directory.

    sudo -iu frappe
    cd ~/frappe-bench/sites
    ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com           # read only
    ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com --apply   # switch off, re-check
    ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com --apply \
        --allow-users pat@example.com,sam@example.com                                # and only these sign in

After the isolation, each allow-listed person enrolls an authenticator app on TEST (two-factor sign-in
stays on: beta is public). The copy cannot email the setup QR code, so the script shows it in the
terminal instead, for the operations manager to show that person in person:

    ~/frappe-bench/env/bin/python ~/isolate_test_copy.py --site erp.sapphirefountains.com --otp-enroll pat@example.com

Exit status 0 means every line reads off; 1 means at least one does not; 2 means it refused to run.

It refuses on any machine but the test VM. The copy keeps prod's site name, so the same command
typed into the wrong SSH window would disconnect production for real; the GCE metadata server's
instance name is the one thing the two machines cannot share.

Every write is a plain database write (``frappe.db.set_single_value`` and SQL): no settings
controller runs, so no ``on_update`` can call out while its integration is being switched off.
For the same reason it never calls the app's QuickBooks code. It does what
``quickbooks_online.core.utils.clear_oauth_tokens`` does -- forgets the tokens and the realm
locally -- and never ``core.api.disconnect``, which revokes the grant at Intuit, and that grant is
prod's.

It also takes away every credential the copy carries that would work against prod or prod's
backups: every encrypted secret in ``__Auth`` (then it replaces the site's ``encryption_key``, which
also encrypts prod's backups, so prod's key is no longer on TEST at all), the sessions and OAuth
tokens and codes that predate the isolation, and every user's API key. With ``--allow-users``
it also disables every user but the ones named (plus Administrator), so the copy's prod data is
reachable only by the people testing on it.

Keys it removes (``admin_alert_recipients``) are deleted from both ``site_config.json`` and
``common_site_config.json``, since frappe merges the two; the report names any file that still
holds one.

Two markers in site_config.json make a later ``--check`` meaningful: ``test_copy_isolated_at``
(set once, at the first ``--apply``: sessions, tokens and keys older than it are prod's) and
``test_copy_key_replaced_at`` (prod's encryption key is gone; any secret stored since is TEST's
own).

Stdlib and frappe only, so it runs on whatever app version the copy happens to have.
"""

import argparse
import base64
import json
import os
import sys
import urllib.request

#: The test VM. The production VM's name is refused outright, as is any name containing "prod".
EXPECTED_INSTANCE = "test-erpnext-spot-vm"
PRODUCTION_INSTANCE = "production-erpnext-standard-vm"
METADATA_INSTANCE_NAME = "http://metadata.google.internal/computeMetadata/v1/instance/name"

TEST_HOST_NAME = "https://beta.erp.sapphirefountains.com"

#: (doctype, fieldname, safe value, what it does if left on). Checked against each DocType's JSON
#: by tests/test_isolate_test_copy.py, so a renamed field fails the build instead of this script.
SWITCHES = (
	("System Settings", "enable_scheduler", 0, "the scheduler (runbook 2.3)"),
	(
		"System Settings",
		"disable_user_pass_login",
		0,
		"staff sign in to prod with Google only; the copy has no Google secret, so it needs passwords",
	),
	(
		"QuickBooks Online Settings",
		"realm_id",
		"",
		"the hourly token refresh checks only this: it would rotate prod's Intuit refresh token",
	),
	("QuickBooks Online Settings", "sync_enabled", 0, "hourly CDC pull and daily attachment mirror"),
	("QuickBooks Online Settings", "status", "Not Connected", "what the settings page shows"),
	("Accounting Intake Settings", "intake_enabled", 0, "moves files out of prod's watched Drive folder"),
	(
		"Accounting Intake Settings",
		"qbo_writeback_enabled",
		0,
		"creates Bills and Payments in live QuickBooks",
	),
	("Stripe Payments Settings", "enabled", 0, "the hourly autopay sweep charges saved cards"),
	("ERPNext Enhancements Settings", "dunning_enabled", 0, "overdue-invoice emails and retries"),
	("ERPNext Enhancements Settings", "briefing_enabled", 0, "the Gemini morning briefing"),
	("Plaid Banking Settings", "plaid_enabled", 0, "hourly balance refresh"),
	("Plaid Settings", "enabled", 0, "ERPNext's own Plaid link"),
	("Plaid Settings", "automatic_sync", 0, "ERPNext's own Plaid transaction sync"),
	("MDM Settings", "provider_mode", "Mock", "device sync; lock, wipe, reboot and patch go to the mock"),
	("MDM Settings", "miradore_enabled", 0, "Miradore device sync"),
	("MDM Settings", "action1_enabled", 0, "Action1 sync and token refresh"),
	("Project Folder Google Drive Settings", "create_customer_folders", 0, "folders in prod's Shared Drive"),
	(
		"Project Folder Google Drive Settings",
		"create_opportunity_folders",
		0,
		"folders in prod's Shared Drive",
	),
	("Calendar Sync Settings", "enabled", 0, "same site name as prod: rewrites or deletes prod's events"),
	("Google Settings", "enable", 0, "Frappe's own Google integrations"),
	("Triton Settings", "gateway_url", "", "every SMS and call; it has no other switch"),
	("Product Feedback Settings", "paused", 1, "hourly feedback breakdowns through Triton"),
	("Marketing Settings", "enabled", 0, "publishes due posts to the public social accounts"),
	("Marketing Settings", "alerts_paused", 1, "the 06:15 marketing alert email"),
	("Web Store Settings", "enabled", 0, "website store sync"),
	("Carrier Tracking Settings", "enabled", 0, "FedEx and UPS lookups"),
	("Offsite Backup Settings", "enabled", 0, "uploads into prod's backup folder nightly"),
	("Offsite Backup Settings", "retention_days", 0, "0 turns pruning off: it trashes prod's older backups"),
	("Offsite Backup Settings", "drive_folder_id", "", "Run Backup Now ignores enabled"),
	("Travel Settings", "google_maps_api_key", "", "billable geocoding and Routes backfills"),
	("GA4 Settings", "credentials_json", "", "nightly Analytics and Search Console pull"),
	("SMS Settings", "sms_gateway_url", "", "Frappe's own SMS gateway"),
)

#: Every Password field on these Singles is reported, deleted and blanked one by one, so the
#: report names each integration's credential. Anyone with the settings page can tick a switch
#: back on; a credential that is not there reaches nothing. The fields are read from the site's
#: own meta, so one added later is covered too, and every app Single with a Password field must
#: be listed (tests/test_isolate_test_copy.py). The blanket ``__Auth`` wipe below then takes every
#: other encrypted secret, listed or not.
SECRET_SINGLES = (
	"QuickBooks Online Settings",
	"Accounting Intake Settings",
	"Stripe Payments Settings",
	"Plaid Settings",
	"MDM Settings",
	"Project Folder Google Drive Settings",
	"Calendar Sync Settings",
	"Google Settings",
	"Triton Settings",
	"Marketing Connections",
	"Web Store Settings",
	"Carrier Tracking Settings",
	"Training Settings",
	"Offsite Backup Settings",
	"Travel Settings",
	# Inbound-only secrets (Turnstile, the web-lead secret, the rental calendar feed key). Gone
	# too: a public form or feed on TEST needs its own test key entered there.
	"ERPNext Enhancements Settings",
	"Rental Settings",
	# The Anthropic API key and the optional Google Chat service account key (v1.898.0).
	"Claude Chat Settings",
)

#: Doctypes that belong to Frappe or ERPNext rather than this app (the tests skip them when they
#: hold the list against the app's DocType JSON).
CORE_DOCTYPES = frozenset({"System Settings", "Google Settings", "Plaid Settings", "SMS Settings"})

#: The only text fields whose stored value the report prints: enumerations with nothing secret in
#: them. Every other text field (a maps key, a realm id, a Drive folder id, a credentials file, a
#: gateway URL) is shown as "set (N chars)" or "empty", because the report gets pasted into chats
#: and Tasks. Numbers (switches) always print.
PRINTABLE_TEXT_FIELDS = frozenset(
	{("QuickBooks Online Settings", "status"), ("MDM Settings", "provider_mode")}
)


def shown_value(doctype, fieldname, value, safe):
	"""What the report prints for a switch's stored value: never a credential."""
	if isinstance(safe, int) or (doctype, fieldname) in PRINTABLE_TEXT_FIELDS:
		return repr(value)
	text = "" if value is None else str(value)
	return f"set ({len(text)} chars)" if text else "empty"


#: site_config.json. pause_scheduler stays on for the copy's whole life (runbook 2.9).
SITE_CONFIG = {
	"pause_scheduler": 1,
	"mute_emails": 1,
	"host_name": TEST_HOST_NAME,
	"my_work_nudge_disabled": 1,
	"my_work_escalation_disabled": 1,
	"my_work_digest_disabled": 1,
}
#: Fallback recipients for the offsite-backup watchdog and the security alerts. Removed from BOTH
#: config files: frappe reads site_config.json over common_site_config.json, so a key left in the
#: common file still reaches the site (it does on prod's copy, where nothing else would remove it).
SITE_CONFIG_REMOVE = ("admin_alert_recipients",)

#: site_config markers (see the module docstring).
ISOLATED_AT_KEY = "test_copy_isolated_at"
KEY_REPLACED_AT_KEY = "test_copy_key_replaced_at"
ALLOWED_USERS_KEY = "test_copy_allowed_users"
#: Before the first --apply there is no marker: every row counts as prod's.
NO_MARKER_YET = "9999-12-31 23:59:59"
#: Never disabled by --allow-users.
ALWAYS_ENABLED_USERS = ("Administrator", "Guest")

#: (label, count query, fix queries). Each count must read 0 once isolated. A query with
#: ``%(isolated_at)s`` counts only rows older than the isolation marker, so sessions, tokens and
#: keys TEST makes for itself afterwards never read as a failure.
TABLE_RULES = (
	(
		"Email Accounts sending or receiving",
		"SELECT COUNT(*) FROM `tabEmail Account` WHERE enable_incoming = 1 OR enable_outgoing = 1",
		("UPDATE `tabEmail Account` SET enable_incoming = 0, enable_outgoing = 0",),
	),
	(
		"Email Account passwords stored",
		"SELECT COUNT(*) FROM `__Auth` WHERE doctype = 'Email Account'",
		("DELETE FROM `__Auth` WHERE doctype = 'Email Account'",),
	),
	(
		"Email Queue rows not sent",
		"SELECT COUNT(*) FROM `tabEmail Queue` WHERE status <> 'Sent'",
		(
			"DELETE FROM `tabEmail Queue Recipient` WHERE parent IN "
			"(SELECT name FROM `tabEmail Queue` WHERE status <> 'Sent')",
			"DELETE FROM `tabEmail Queue` WHERE status <> 'Sent'",
		),
	),
	(
		"Webhooks enabled",
		"SELECT COUNT(*) FROM `tabWebhook` WHERE enabled = 1",
		("UPDATE `tabWebhook` SET enabled = 0",),
	),
	(
		"OAuth tokens cached (Token Cache)",
		"SELECT COUNT(*) FROM `tabToken Cache`",
		(
			"DELETE FROM `__Auth` WHERE doctype = 'Token Cache'",
			"DELETE FROM `tabToken Cache`",
		),
	),
	(
		"Banks holding a Plaid access token",
		"SELECT COUNT(*) FROM `tabBank` WHERE IFNULL(plaid_access_token, '') <> ''",
		("UPDATE `tabBank` SET plaid_access_token = NULL",),
	),
	(
		"Sessions from before the isolation (prod's sign-ins)",
		"SELECT COUNT(*) FROM `tabSessions` WHERE lastupdate < %(isolated_at)s",
		("DELETE FROM `tabSessions` WHERE lastupdate < %(isolated_at)s",),
	),
	(
		"OAuth bearer tokens from before the isolation",
		"SELECT COUNT(*) FROM `tabOAuth Bearer Token` WHERE creation < %(isolated_at)s",
		("DELETE FROM `tabOAuth Bearer Token` WHERE creation < %(isolated_at)s",),
	),
	(
		"OAuth authorization codes from before the isolation",
		"SELECT COUNT(*) FROM `tabOAuth Authorization Code` WHERE creation < %(isolated_at)s",
		("DELETE FROM `tabOAuth Authorization Code` WHERE creation < %(isolated_at)s",),
	),
	(
		# The secret half is an encrypted __Auth row, which the wipe below deletes.
		"Users holding a prod API key",
		"SELECT COUNT(*) FROM `tabUser` WHERE IFNULL(api_key, '') <> '' AND modified < %(isolated_at)s",
		(
			"UPDATE `tabUser` SET api_key = NULL, api_secret = NULL "
			"WHERE IFNULL(api_key, '') <> '' AND modified < %(isolated_at)s",
		),
	),
	(
		# Each user's authenticator seed (<user>_otpsecret) and its set-up flag (<user>_otplogin) sit
		# in tabDefaultValue under parent "__2fa", encrypted with the site key, not in __Auth. Once the
		# key is replaced, prod's seeds cannot be decrypted, and frappe throws "Encryption key is
		# invalid" at that user's sign-in. They are prod's seeds besides. --otp-enroll makes new ones.
		"Two-factor seeds copied from prod",
		"SELECT COUNT(*) FROM `tabDefaultValue` WHERE parent = '__2fa' AND creation < %(isolated_at)s",
		("DELETE FROM `tabDefaultValue` WHERE parent = '__2fa' AND creation < %(isolated_at)s",),
	),
)


def _read_json(path):
	"""A config file as a dict; a missing file is an empty one."""
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except FileNotFoundError:
		return {}


class Refused(Exception):
	"""Raised when the script is not on the test VM."""


def fetch_instance_name(timeout=3):
	"""The GCE instance name, from the metadata server (reachable under any egress lockdown)."""
	request = urllib.request.Request(METADATA_INSTANCE_NAME, headers={"Metadata-Flavor": "Google"})
	with urllib.request.urlopen(request, timeout=timeout) as response:
		return response.read().decode().strip()


def instance_guard(name, expected=EXPECTED_INSTANCE):
	"""Refuse unless ``name`` is the test VM. Raises Refused with the reason."""
	if not name:
		raise Refused("could not read this machine's GCE instance name from the metadata server")
	if name == PRODUCTION_INSTANCE or "prod" in name.lower():
		raise Refused(f"this is {name!r}: production. Nothing was changed.")
	if name != expected:
		raise Refused(f"this is {name!r}, not the test VM {expected!r}. Nothing was changed.")


class Isolator:
	"""Reads (check) and writes (apply) the switches through a frappe-like module."""

	def __init__(
		self,
		frappe,
		site_config_writer=None,
		new_key=None,
		allow_users=None,
		config_files=None,
		read_config=None,
	):
		self.frappe = frappe
		self.write_site_config = site_config_writer
		# {"site_config.json": path, "common_site_config.json": path}: the files a removed key can
		# live in. Without them the merged view is all there is (and only the site file is written).
		self.config_files = config_files or {}
		self.read_config = read_config or _read_json
		# Fernet.generate_key() is exactly this; spelled out so the script needs no cryptography.
		self.new_key = new_key or (lambda: base64.urlsafe_b64encode(os.urandom(32)).decode())
		self.allow_users = sorted({u.strip() for u in (allow_users or []) if u.strip()})
		self.lines = []  # (ok, label, detail)

	# -- helpers -------------------------------------------------------------------------------
	def _doctype_exists(self, doctype):
		return bool(self.frappe.db.exists("DocType", doctype))

	def _fieldtype(self, doctype, fieldname):
		field = self.frappe.get_meta(doctype).get_field(fieldname)
		return field.fieldtype if field else None

	def _password_fields(self, doctype):
		return [f.fieldname for f in self.frappe.get_meta(doctype).fields if f.fieldtype == "Password"]

	def _stored_secret(self, doctype, fieldname):
		rows = self.frappe.db.sql(
			"SELECT COUNT(*) FROM `__Auth` WHERE doctype = %s AND name = %s AND fieldname = %s",
			(doctype, doctype, fieldname),
		)
		return bool(rows and rows[0][0])

	@staticmethod
	def _is_off(current, safe):
		if isinstance(safe, int):
			try:
				return int(current or 0) == safe
			except (TypeError, ValueError):
				return False
		return (current or "") == safe

	def _record(self, ok, label, detail=""):
		self.lines.append((ok, label, detail))

	# -- the three groups ----------------------------------------------------------------------
	def switches(self, apply):
		for doctype, fieldname, safe, why in SWITCHES:
			label = f"{doctype}.{fieldname}"
			if not self._doctype_exists(doctype):
				self._record(True, label, "DocType not on this site: nothing to switch off")
				continue
			if not self._fieldtype(doctype, fieldname):
				self._record(False, label, "FIELD MISSING on this site: check it by hand")
				continue
			current = self.frappe.db.get_single_value(doctype, fieldname)
			if apply and not self._is_off(current, safe):
				self.frappe.db.set_single_value(doctype, fieldname, safe)
				current = self.frappe.db.get_single_value(doctype, fieldname)
			ok = self._is_off(current, safe)
			# The safe value is a constant of this script, so printing it never leaks anything.
			shown = shown_value(doctype, fieldname, current, safe)
			self._record(ok, label, f"= {shown}" + ("" if ok else f" (want {safe!r}: {why})"))

	def secrets(self, apply):
		# Once prod's key is replaced, every secret stored since is TEST's own (a Stripe test key
		# for the UAT, say): reported, never deleted, never a failure. See encrypted_secrets.
		replaced = self.frappe.get_site_config().get(KEY_REPLACED_AT_KEY)
		for doctype in SECRET_SINGLES:
			if not self._doctype_exists(doctype):
				self._record(True, f"{doctype} secrets", "DocType not on this site")
				continue
			for fieldname in self._password_fields(doctype):
				if apply and not replaced and self._stored_secret(doctype, fieldname):
					self.frappe.db.sql(
						"DELETE FROM `__Auth` WHERE doctype = %s AND name = %s AND fieldname = %s",
						(doctype, doctype, fieldname),
					)
					self.frappe.db.set_single_value(doctype, fieldname, None)
				stored = self._stored_secret(doctype, fieldname)
				if not stored:
					self._record(True, f"{doctype}.{fieldname}", "none stored")
				elif replaced:
					self._record(True, f"{doctype}.{fieldname}", "stored since, under TEST's own key")
				else:
					self._record(False, f"{doctype}.{fieldname}", "stored, encrypted with prod's key")

	def _marker(self):
		return self.frappe.get_site_config().get(ISOLATED_AT_KEY) or NO_MARKER_YET

	def _sql(self, query):
		if "%(isolated_at)s" in query:
			return self.frappe.db.sql(query, {"isolated_at": self._marker()})
		return self.frappe.db.sql(query)

	def tables(self, apply):
		for label, count_sql, fixes in TABLE_RULES:
			try:
				count = self._sql(count_sql)[0][0]
				if apply and count:
					for statement in fixes:
						self._sql(statement)
					count = self._sql(count_sql)[0][0]
			except Exception as exc:  # a table this site lacks: report it, carry on with the rest
				self._record(False, label, f"ERROR {type(exc).__name__}: {exc}: check it by hand")
				continue
			self._record(not count, label, f"{count}")

	def site_config(self, apply):
		conf = self.frappe.get_site_config()
		for key, safe in SITE_CONFIG.items():
			if apply and conf.get(key) != safe:
				self.write_site_config(key, safe)
				conf = self.frappe.get_site_config()
			ok = conf.get(key) == safe
			self._record(
				ok, f"site_config {key}", f"= {conf.get(key)!r}" + ("" if ok else f" (want {safe!r})")
			)
		for key in SITE_CONFIG_REMOVE:
			holders = self._holders(key)
			if apply and holders:
				for name in holders:
					# frappe's update_site_config deletes a key whose value is "None", in whichever
					# file site_config_path names (the common file included).
					self.write_site_config(key, "None", site_config_path=self.config_files.get(name))
				holders = self._holders(key)
			detail = f"set in {' and '.join(holders)}" if holders else "absent"
			self._record(not holders, f"site_config {key}", detail)

	def _holders(self, key):
		"""The config files that still hold ``key``: each file read on its own, not the merged view."""
		if not self.config_files:
			return ["site config"] if key in self.frappe.get_site_config() else []
		return [name for name, path in self.config_files.items() if key in self.read_config(path)]

	def encrypted_secrets(self, apply):
		"""Every encrypted __Auth row goes, then the site gets a new encryption_key.

		Once the key is replaced, prod's rows are gone (the wipe is checked to have emptied the
		table first), so a secret stored afterwards was encrypted with TEST's own key. The old key
		also encrypts prod's backups, which is reason enough to replace it even with nothing left
		to decrypt. User passwords are hashes (encrypted = 0) and stay.
		"""
		label = "Encrypted secrets and prod's encryption_key"
		count_sql = "SELECT COUNT(*) FROM `__Auth` WHERE encrypted = 1"
		replaced = self.frappe.get_site_config().get(KEY_REPLACED_AT_KEY)
		try:
			count = self.frappe.db.sql(count_sql)[0][0]
			if apply and not replaced:
				if count:
					self.frappe.db.sql("DELETE FROM `__Auth` WHERE encrypted = 1")
					self.frappe.db.commit()  # gone before the key changes, never the other way round
					count = self.frappe.db.sql(count_sql)[0][0]
				if not count:
					self.write_site_config("encryption_key", self.new_key())
					self.write_site_config(KEY_REPLACED_AT_KEY, self.frappe.utils.now())
					replaced = self.frappe.get_site_config().get(KEY_REPLACED_AT_KEY)
		except Exception as exc:
			self._record(False, label, f"ERROR {type(exc).__name__}: {exc}: check it by hand")
			return
		if replaced:
			self._record(True, label, f"key replaced {replaced}; {count} stored since, under TEST's own key")
		else:
			self._record(False, label, f"{count} stored, and encryption_key is still prod's")

	def users(self, apply):
		"""With --allow-users, only the named people (and Administrator) can sign in."""
		conf = self.frappe.get_site_config()
		allowed = conf.get(ALLOWED_USERS_KEY)
		if apply and self.allow_users:
			allowed = self.allow_users
			self.write_site_config(ALLOWED_USERS_KEY, allowed)
		label = "Users enabled outside the allow list"
		if not allowed:
			self._record(True, label, "no allow list (--allow-users): every prod user can still sign in")
			return
		keep = tuple(sorted(set(allowed) | set(ALWAYS_ENABLED_USERS)))
		marks = ", ".join(["%s"] * len(keep))
		count_sql = f"SELECT COUNT(*) FROM `tabUser` WHERE enabled = 1 AND name NOT IN ({marks})"
		try:
			count = self.frappe.db.sql(count_sql, keep)[0][0]
			if apply and count:
				self.frappe.db.sql(
					f"UPDATE `tabUser` SET enabled = 0 WHERE enabled = 1 AND name NOT IN ({marks})", keep
				)
				count = self.frappe.db.sql(count_sql, keep)[0][0]
		except Exception as exc:
			self._record(False, label, f"ERROR {type(exc).__name__}: {exc}: check it by hand")
			return
		self._record(not count, label, f"{count} (allowed: {', '.join(allowed)})")

	def run(self, apply):
		if apply:
			# Maintenance mode first: nobody signs in to a half-isolated copy. Lifting it is the
			# person's last step, after this script reports every line off.
			self.write_site_config("maintenance_mode", 1)
			# Set once: a re-run keeps the first marker, so it never signs TEST's own users out.
			if not self.frappe.get_site_config().get(ISOLATED_AT_KEY):
				self.write_site_config(ISOLATED_AT_KEY, self.frappe.utils.now())
		self.site_config(apply)
		self.switches(apply)
		self.secrets(apply)
		self.tables(apply)
		self.users(apply)
		if apply:
			self.frappe.db.commit()
		self.encrypted_secrets(apply)
		if apply:
			self.frappe.db.commit()
			# Settings, defaults and the 2FA rows are cached in Redis; a stale cache would keep
			# refusing passwords, or keep a switch on, until the next restart.
			self.frappe.clear_cache()
		return all(ok for ok, _, _ in self.lines)

	def report(self, apply, site, instance):
		conf = self.frappe.get_site_config()
		failed = [line for line in self.lines if not line[0]]
		out = [
			f"isolate_test_copy {'--apply' if apply else '--check'} on {instance}, site {site}",
			f"maintenance_mode = {conf.get('maintenance_mode')!r} (lift it only once every line reads OK)",
			"",
		]
		out += [f"{'OK  ' if ok else 'FAIL'}  {label}  {detail}".rstrip() for ok, label, detail in self.lines]
		out += ["", f"{len(self.lines) - len(failed)} OK, {len(failed)} FAIL"]
		return "\n".join(out)


def enroll_otp(frappe, user, twofactor, render_qr=None, out=print):
	"""Give ``user`` a new TEST-only authenticator seed and show its QR code in the terminal.

	Refuses unless the copy is isolated (prod's key replaced, so no seed it prints could be prod's)
	and ``user`` is on the allow-list. The new seed replaces any the user had; marking set-up done
	(<user>_otplogin) stops frappe trying to email the QR at the first sign-in, which the copy
	cannot send. Returns an exit status.
	"""
	conf = frappe.get_site_config()
	allowed = conf.get(ALLOWED_USERS_KEY) or []
	if not conf.get(KEY_REPLACED_AT_KEY):
		out("REFUSED: the copy is not isolated yet (run --apply first): a seed shown now could be prod's.")
		return 2
	if user not in allowed:
		out(f"REFUSED: {user!r} is not on the allow-list ({', '.join(allowed) or 'none set'}).")
		return 2
	if not frappe.db.get_single_value("System Settings", "enable_two_factor_auth"):
		out("Two-factor sign-in is off on this copy, so there is nothing to enroll.")
		return 1
	twofactor.clear_default(user + "_otplogin")
	twofactor.clear_default(user + "_otpsecret")
	secret = twofactor.get_otpsecret_for_(user)  # makes a new seed, encrypted with TEST's key
	twofactor.set_default(user + "_otplogin", 1)
	frappe.db.commit()
	issuer = frappe.get_system_settings("otp_issuer_name") or "Frappe Framework"
	uri = twofactor.pyotp.TOTP(secret).provisioning_uri(user, issuer_name=issuer)
	out(f"Authenticator set-up for {user} on TEST ({issuer}). Show this to {user} in person;")
	out("never screenshot it, paste it or send it. Run `clear` when they have scanned it.")
	out("")
	if render_qr:
		out(render_qr(uri))
	out(f"Or type this key into the app by hand: {secret}")
	out("Their first sign-in on TEST: their TEST password, then the 6-digit code from the app.")
	return 0


def _terminal_qr(uri):
	from pyqrcode import create  # a frappe dependency (frappe/twofactor.py uses it)

	return create(uri).terminal(quiet_zone=1)


def main(argv=None):
	parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
	parser.add_argument("--site", required=True, help="the copy's site name (it keeps prod's)")
	parser.add_argument("--apply", action="store_true", help="switch everything off, then check")
	parser.add_argument(
		"--allow-users",
		default="",
		help="with --apply: comma-separated user ids (emails) who keep access; every other user is disabled",
	)
	parser.add_argument(
		"--otp-enroll",
		metavar="USER",
		help="after --apply: show a new authenticator QR code for one allow-listed user, in the terminal",
	)
	parser.add_argument("--instance", default=EXPECTED_INSTANCE, help=argparse.SUPPRESS)
	args = parser.parse_args(argv)
	if args.otp_enroll and args.apply:
		parser.error("--otp-enroll runs on its own, after --apply")

	try:
		name = fetch_instance_name()
	except OSError as exc:
		name = ""
		print(f"metadata server: {exc}", file=sys.stderr)
	try:
		instance_guard(name, args.instance)
	except Refused as exc:
		print(f"REFUSED: {exc}", file=sys.stderr)
		return 2

	import frappe
	import frappe.utils
	from frappe.installer import update_site_config

	frappe.init(site=args.site, sites_path=".")
	frappe.connect()
	if args.otp_enroll:
		import frappe.twofactor

		try:
			return enroll_otp(frappe, args.otp_enroll.strip(), frappe.twofactor, render_qr=_terminal_qr)
		finally:
			frappe.destroy()
	try:
		isolator = Isolator(
			frappe,
			site_config_writer=update_site_config,
			allow_users=args.allow_users.split(","),
			config_files={
				"site_config.json": frappe.get_site_path("site_config.json"),
				"common_site_config.json": os.path.join(frappe.local.sites_path, "common_site_config.json"),
			},
		)
		ok = isolator.run(apply=args.apply)
		print(isolator.report(args.apply, args.site, name))
	finally:
		frappe.destroy()
	return 0 if ok else 1


if __name__ == "__main__":
	sys.exit(main())
