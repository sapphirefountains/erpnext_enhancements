"""Bench-free pytest suite for customer email capture (the Gmail add-on, option (d) of
``docs/customer-email-capture.md``, picked by the operations manager on 2026-12-14).

Pinned here:

* the rules (``crm_enhancements/email_capture_rules.py``): address parsing, the block list (with
  subdomains, winning over a customer on the same thread), internal-only and automated mail, the
  open-record rule (On Hold is open), subject tags, which target is proposed, the size caps, and the
  claims a Google ID token must carry;
* the engine (``crm_enhancements/email_capture.py``): nothing is written for a person who has not
  opted in, for an Account, Opportunity or Project they cannot read, for a record of another
  Account, or for a blocked thread; a message already in ERPNext is never written again; the
  permission check runs in the order that does not reveal whether a record exists; undo finds only
  the person's own rows and deletes for good;
* the two hooks a captured email must never reach: the Vertex AI reply draft and accounting intake;
* the endpoint: it refuses before any work without a valid identity, runs as the token's person,
  empties the form data, and answers every refusal in one shape;
* the shape: the add-on's scopes and whitelist, no secret and no Authorization header in it, the
  settings' defaults, the DocTypes' permissions, the hooks wiring and the guest register.

A plain pytest module with its own ``frappe`` stub, so CI runs it in a ``python -m pytest`` step of
its own (``python -m unittest`` cannot collect function tests). Addresses and names are invented.
"""

import ast
import base64
import datetime
import importlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))
APP = REPO_ROOT / "erpnext_enhancements"
CRM = APP / "crm_enhancements"
ADDON = REPO_ROOT / "gmail_addon"
HOOKS = APP / "hooks.py"
API_PY = APP / "api" / "email_capture.py"
REGISTER = APP / "tests" / "data" / "guest_endpoints.json"

STAFF = "test-sales@sapphirefountains.com"
BUYER = "buyer@acme.example"
INTERNAL = ("sapphirefountains.com",)


# ------------------------------------------------------------------------------- frappe stub


class _Dict(dict):
	"""``frappe._dict``: attribute reads, None for a missing key."""

	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def update(self, *a, **k):
		dict.update(self, *a, **k)
		return self


class FakeDoc:
	"""Enough of a Document: attribute and ``get`` reads, flags, insert and save recorded in ``log``."""

	def __init__(self, data, log, new=True):
		self.__dict__["data"] = dict(data)
		self.__dict__["flags"] = _Dict()
		self.__dict__["log"] = log
		self.__dict__["new"] = new

	def __getattr__(self, key):
		return self.data.get(key)

	def __setattr__(self, key, value):
		self.data[key] = value

	def get(self, key, default=None):
		return self.data.get(key, default)

	def set(self, key, value):
		self.data[key] = value

	def append(self, key, value):
		self.data.setdefault(key, []).append(_Dict(value))

	def is_new(self):
		return self.new

	def insert(self, ignore_permissions=False):
		self.data.setdefault("name", f"{self.data['doctype'].replace(' ', '')}-{len(self.log) + 1}")
		self.log.append(
			("insert", self.data["doctype"], dict(self.data), _Dict(self.flags), ignore_permissions)
		)
		self.__dict__["new"] = False
		return self

	def save(self, ignore_permissions=False):
		self.log.append(
			("save", self.data.get("doctype"), dict(self.data), _Dict(self.flags), ignore_permissions)
		)
		return self


class ValidationError(Exception):
	pass


class PermissionError_(Exception):
	pass


class DuplicateEntryError(Exception):
	pass


class UniqueValidationError(ValidationError):
	pass


class RateLimitExceededError(ValidationError):
	pass


def install_frappe_stub():
	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	limiter = types.ModuleType("frappe.rate_limiter")
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")

	def cint(value=0, *a, **k):
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return 0

	class Document:
		def __init__(self, **kw):
			self.__dict__.update(kw)
			self.flags = _Dict()

		def get(self, key, default=None):
			return self.__dict__.get(key, default)

		def set(self, key, value):
			setattr(self, key, value)

	utils.cint = cint
	utils.get_system_timezone = lambda: "America/Denver"
	limiter.rate_limit = lambda *a, **k: lambda fn: fn
	document.Document = Document
	model.document = document
	frappe.utils = utils
	frappe.rate_limiter = limiter
	frappe.model = model
	frappe._ = lambda message=None, *a, **k: message
	frappe._dict = _Dict
	frappe.whitelist = lambda *a, **k: lambda fn: fn
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError_
	frappe.DuplicateEntryError = DuplicateEntryError
	frappe.UniqueValidationError = UniqueValidationError
	frappe.RateLimitExceededError = RateLimitExceededError
	frappe.db = types.SimpleNamespace(
		has_column=lambda *a, **k: True,
		exists=lambda *a, **k: None,
		get_value=lambda *a, **k: None,
		set_value=lambda *a, **k: None,
		sql=lambda *a, **k: [],
		savepoint=lambda *a, **k: None,
		rollback=lambda *a, **k: None,
	)
	frappe.get_all = lambda *a, **k: []
	frappe.get_list = lambda *a, **k: []
	frappe.get_roles = lambda user=None: ["Desk User"]
	frappe.has_permission = lambda *a, **k: True
	frappe.log_error = lambda *a, **k: None
	frappe.clear_messages = lambda: None
	frappe.parse_json = lambda value: json.loads(value) if isinstance(value, str) else value
	frappe.enqueue = lambda *a, **k: None
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.local = types.SimpleNamespace(form_dict=_Dict(id_token="x", payload="customer email"))

	def set_user(user):
		frappe.session.user = user
		frappe.local.form_dict = _Dict()

	frappe.set_user = set_user

	def throw(message, exc=ValidationError, title=None):
		raise exc(message)

	frappe.throw = throw
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.rate_limiter"] = limiter
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	return frappe


FRESH = (
	"erpnext_enhancements.crm_enhancements.email_capture",
	"erpnext_enhancements.api.email_capture",
	"erpnext_enhancements.api.communication",
	"erpnext_enhancements.accounting_intake.channels",
	"erpnext_enhancements.utils.user_rate_limit",
	"erpnext_enhancements.claude_chat.google_token",
	"erpnext_enhancements.crm_enhancements.doctype.",
)


@pytest.fixture()
def env():
	frappe = install_frappe_stub()
	for name in list(sys.modules):
		if name.startswith(FRESH):
			del sys.modules[name]
	rules = importlib.import_module("erpnext_enhancements.crm_enhancements.email_capture_rules")
	capture = importlib.import_module("erpnext_enhancements.crm_enhancements.email_capture")
	api = importlib.import_module("erpnext_enhancements.api.email_capture")
	return types.SimpleNamespace(frappe=frappe, rules=rules, capture=capture, api=api, log=[])


@pytest.fixture()
def rules():
	return importlib.import_module("erpnext_enhancements.crm_enhancements.email_capture_rules")


def msg(frm, to, subject="Pump quote", message_id="m1@acme.example", **extra):
	out = {
		"from": frm,
		"to": to,
		"cc": "",
		"bcc": "",
		"subject": subject,
		"message_id": message_id,
		"date": "2026-12-14T17:30:00.000Z",
		"body_html": "<p>Hello</p>",
		"body_text": "Hello",
		"attachments": [],
	}
	out.update(extra)
	return out


# ------------------------------------------------------------------------------------- rules


def test_addresses_parse_names_and_lists(rules):
	assert rules.normalize_address("Pat Buyer <Buyer@ACME.example>") == BUYER
	assert rules.normalize_address("not an address") == ""
	assert rules.split_addresses(
		'"Buyer, Pat" <buyer@acme.example>, b@globex.example', ["c@initech.example"]
	) == [
		BUYER,
		"b@globex.example",
		"c@initech.example",
	]
	assert rules.display_name("Pat Buyer <buyer@acme.example>") == "Pat Buyer"


def test_lookup_keys_try_the_tag_second(rules):
	assert rules.lookup_keys("pat+orders@acme.example") == ["pat+orders@acme.example", "pat@acme.example"]
	assert rules.lookup_keys(BUYER) == [BUYER]


def test_domain_lists_are_tidied(rules):
	text = "@Intuit.com, empower.com\nnot a domain; payroll@WCF.com intuit.com"
	assert rules.parse_domain_list(text) == ["intuit.com", "empower.com", "wcf.com"]
	assert rules.parse_lines(
		"id-1.apps.googleusercontent.com\n\n id-2 , id-1.apps.googleusercontent.com"
	) == [
		"id-1.apps.googleusercontent.com",
		"id-2",
	]


def test_block_list_defaults_are_the_operations_managers_four_domains(rules):
	assert rules.DEFAULT_BLOCKED_DOMAINS == ("intuit.com", "empower.com", "empowerretirement.com", "wcf.com")
	assert all("@" not in d for d in rules.DEFAULT_BLOCKED_DOMAINS)


@pytest.mark.parametrize(
	("domain", "blocked"),
	[
		("intuit.com", True),
		("notification.intuit.com", True),
		("notintuit.com", False),
		("empowerretirement.com", True),
		("acme.example", False),
		("", False),
	],
)
def test_block_list_matches_subdomains_only_on_a_dot(rules, domain, blocked):
	assert rules.domain_in(domain, rules.DEFAULT_BLOCKED_DOMAINS) is blocked


def test_blocked_wins_over_a_customer_on_the_same_thread(rules):
	messages = [
		msg(STAFF, BUYER),
		msg(BUYER, STAFF, message_id="m2@acme.example", cc="Payroll <payroll@notification.intuit.com>"),
	]
	reason = rules.thread_skip_reason(messages, INTERNAL, set(), rules.DEFAULT_BLOCKED_DOMAINS)
	assert reason == rules.SKIP_BLOCKED


def test_internal_only_threads_are_refused(rules):
	colleague = "test-pm@sapphirefountains.com"
	personal = "owner@gmail.com"
	assert rules.thread_skip_reason([msg(STAFF, colleague)], INTERNAL, set(), ()) == rules.SKIP_INTERNAL
	# A staff member writing from a personal address is still staff when it is their account's address.
	assert rules.thread_skip_reason([msg(STAFF, personal)], INTERNAL, {personal}, ()) == rules.SKIP_INTERNAL
	assert rules.thread_skip_reason([msg(STAFF, BUYER)], INTERNAL, set(), ()) is None


@pytest.mark.parametrize(
	("extra", "automated"),
	[
		({"auto_submitted": "auto-replied"}, True),
		({"auto_submitted": "no"}, False),
		({"precedence": "bulk"}, True),
		({"precedence": "list"}, True),
		({"from": "No Reply <noreply@acme.example>"}, True),
		({"from": "noreply+bounce@acme.example"}, True),
		({"from": "mailer-daemon@googlemail.com"}, True),
		({}, False),
	],
)
def test_automated_messages_are_skipped(rules, extra, automated):
	message = msg(BUYER, STAFF)
	message.update(extra)
	assert rules.is_automated(message) is automated


def test_a_message_between_staff_inside_a_customer_thread_is_skipped(rules):
	forward = msg(STAFF, "test-pm@sapphirefountains.com", message_id="m3@sapphirefountains.com")
	assert rules.message_skip_reason(forward, INTERNAL, set()) == rules.SKIP_INTERNAL
	assert rules.message_skip_reason(msg(BUYER, STAFF), INTERNAL, set()) is None


def test_direction(rules):
	assert rules.direction(f"Account Exec <{STAFF}>", INTERNAL) == "Sent"
	assert rules.direction(BUYER, INTERNAL) == "Received"


def test_pick_account(rules):
	assert rules.pick_account(["ACME", "ACME"]) == {"account": "ACME", "choices": ["ACME"]}
	assert rules.pick_account(["GLOBEX", "ACME"]) == {"account": None, "choices": ["ACME", "GLOBEX"]}
	assert rules.pick_account([]) == {"account": None, "choices": []}


def test_domain_suggestion_is_never_for_free_mail(rules):
	generic = rules.DEFAULT_GENERIC_DOMAINS
	assert rules.domain_suggestion("gmail.com", generic, ["ACME"]) is None
	assert rules.domain_suggestion("acme.example", generic, ["ACME", "ACME"]) == "ACME"
	assert rules.domain_suggestion("acme.example", generic, ["ACME", "GLOBEX"]) is None
	assert rules.domain_suggestion("acme.example", generic, []) is None


@pytest.mark.parametrize(
	("doctype", "status", "is_open"),
	[
		("Opportunity", "Qualification", True),
		("Opportunity", "Negotiation/Review", True),
		("Opportunity", "On Hold", True),
		("Opportunity", "Lost", False),
		("Opportunity", "Closed Won", False),
		("Project", "Active", True),
		("Project", "Client Hold", True),
		("Project", "Parked", True),
		("Project", "Completed", False),
		("Project", "Invoiced", False),
		("Project", "Paid", False),
		("Project", "Canceled", False),
		("Customer", "Active", False),
	],
)
def test_open_records(rules, doctype, status, is_open):
	assert rules.is_open({"doctype": doctype, "status": status}) is is_open


def test_subject_tags(rules):
	assert rules.subject_tag("Re: Pump quote [PRJ-00580]") == ("Project", "PRJ-00580")
	assert rules.subject_tag("[prj-00580] then [SRV-00123]") == ("Project", "SRV-00123")
	assert rules.subject_tag("Deal [CRM-OPP-2026-00229]") == ("Opportunity", "CRM-OPP-2026-00229")
	assert rules.subject_tag("PRJ-00580 without brackets") is None


def _cand(doctype, name, status, contact=None):
	return {"doctype": doctype, "name": name, "status": status, "contact_person": contact}


def test_pick_target_order(rules):
	one = [_cand("Project", "PRJ-00001", "Active"), _cand("Opportunity", "CRM-OPP-2026-00001", "Lost")]
	assert rules.pick_target(one)["target"] == ("Project", "PRJ-00001")
	assert rules.pick_target(one)["how"] == "only_open"

	two = [
		_cand("Opportunity", "CRM-OPP-2026-00001", "Qualification", "CONT-1"),
		_cand("Opportunity", "CRM-OPP-2026-00002", "On Hold", "CONT-2"),
	]
	assert rules.pick_target(two) == {
		"target": None,
		"how": "none",
		"choices": [
			("Opportunity", "CRM-OPP-2026-00001"),
			("Opportunity", "CRM-OPP-2026-00002"),
		],
	}
	assert rules.pick_target(two, ["CONT-2"])["target"] == ("Opportunity", "CRM-OPP-2026-00002")
	assert rules.pick_target(two, ["CONT-2"])["how"] == "contact"
	previous = ("Opportunity", "CRM-OPP-2026-00001")
	assert rules.pick_target(two, ["CONT-2"], thread_target=previous)["how"] == "thread"
	tag = ("Project", "PRJ-00009")
	assert rules.pick_target(two, ["CONT-2"], thread_target=previous, explicit=tag)["target"] == tag
	assert rules.pick_target([])["target"] is None


def test_message_ids(rules):
	assert rules.clean_message_id(" <CAB123@mail.gmail.com> ") == "CAB123@mail.gmail.com"
	assert rules.clean_message_id("no-at-sign") == ""
	assert rules.reference_ids("<a@x.example> <b@x.example>", "<a@x.example>") == [
		"a@x.example",
		"b@x.example",
	]


def test_body_choice(rules):
	assert rules.choose_body("<p>Hi</p>", "Hi", 100) == ("<p>Hi</p>", False)
	content, truncated = rules.choose_body("<p>" + "x" * 200 + "</p>", "line one\nline <two>", 100)
	assert content == "line one<br>line &lt;two&gt;"
	assert truncated is True
	content, truncated = rules.choose_body("", "y" * 150, 100)
	assert content == "y" * 100 and truncated is True


def test_attachment_caps(rules):
	mb = 1024 * 1024
	files = [
		{"name": "big.zip", "size": 11 * mb, "index": 0},
		{"name": "a.pdf", "size": 9 * mb, "index": 1},
		{"name": "b.pdf", "size": 9 * mb, "index": 2},
		{"name": "c.pdf", "size": 8 * mb, "index": 3},
	]
	plan = rules.attachment_plan(files, 10 * mb, 25 * mb)
	assert [(p["name"], p["accepted"], p["reason"]) for p in plan] == [
		("big.zip", False, "too_large"),
		("a.pdf", True, None),
		("b.pdf", True, None),
		("c.pdf", False, "message_cap"),
	]
	assert [p["index"] for p in plan] == [0, 1, 2, 3]
	# Earlier uploads to the same message count against its total.
	assert (
		rules.attachment_plan([{"name": "d.pdf", "size": 2 * mb}], 10 * mb, 25 * mb, 24 * mb)[0]["reason"]
		== "message_cap"
	)


def test_file_names_are_made_safe(rules):
	assert rules.safe_file_name("..\\..\\etc/passwd") == "passwd"
	assert rules.safe_file_name('q<u>o"te?.pdf') == "q_u_o_te_.pdf"
	assert rules.safe_file_name("") == "attachment"
	long = rules.safe_file_name("a" * 300 + ".pdf")
	assert len(long) == 140 and long.endswith(".pdf")


def test_a_file_frappe_renamed_still_counts_as_uploaded(rules):
	assert rules.is_stored_as("invoice.pdf", "invoice.pdf")
	assert rules.is_stored_as("invoicea1b2c3.pdf", "invoice.pdf")
	assert rules.is_stored_as("READMEa1b2c3", "README")
	assert not rules.is_stored_as("invoice-final.pdf", "invoice.pdf")
	assert not rules.is_stored_as("invoicea1b2c3.png", "invoice.pdf")
	wanted = [
		{"name": "image001.png", "size": 10},
		{"name": "image001.png", "size": 10},
		{"name": "quote.pdf", "size": 99},
	]
	stored = [
		{"file_name": "image001f00d12.png", "file_size": 10},
		{"file_name": "quote.pdf", "file_size": 98},
	]
	assert rules.not_yet_stored(wanted, stored) == [wanted[1], wanted[2]]
	assert rules.not_yet_stored(wanted[:1], []) == wanted[:1]


def _claims(**over):
	claims = {
		"iss": "https://accounts.google.com",
		"email": "TEST-SALES@sapphirefountains.com",
		"email_verified": True,
		"hd": "sapphirefountains.com",
	}
	claims.update(over)
	return claims


def test_identity_claims(rules):
	assert rules.identity_email(_claims(), "sapphirefountains.com") == STAFF
	assert rules.identity_email(_claims(iss="accounts.google.com"), "sapphirefountains.com") == STAFF
	for over, reason in [
		({"iss": "https://evil.example"}, "invalid_token"),
		({"email_verified": False}, "unverified"),
		({"hd": None}, "wrong_domain"),
		({"hd": "acme.example"}, "wrong_domain"),
		({"email": "someone@gmail.com", "hd": "sapphirefountains.com"}, "wrong_domain"),
	]:
		with pytest.raises(rules.IdentityRefused) as caught:
			rules.identity_email(_claims(**over), "sapphirefountains.com")
		assert caught.value.reason == reason
	with pytest.raises(rules.IdentityRefused) as caught:
		rules.identity_email(_claims(), "")
	assert caught.value.reason == "not_configured"


def _jwt(payload):
	part = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
	return "header." + part + ".signature"


def test_unverified_audience_is_read_and_sanitized(rules):
	assert (
		rules.unverified_audience(_jwt({"aud": "123-abc.apps.googleusercontent.com"}))
		== "123-abc.apps.googleusercontent.com"
	)
	assert rules.unverified_audience(_jwt({"aud": ["x.apps", "y"]})) == "x.apps"
	assert rules.unverified_audience(_jwt({"aud": "<script>alert(1)</script>"})) == "scriptalert1script"
	assert rules.unverified_audience("garbage") == ""


def test_dates_land_in_the_site_time_zone(rules):
	assert rules.local_datetime("2026-12-14T17:30:00.123Z", "America/Denver") == datetime.datetime(
		2026, 12, 14, 10, 30
	)
	assert rules.local_datetime("2026-07-01T12:00:00Z", "America/Denver") == datetime.datetime(
		2026, 7, 1, 6, 0
	)
	assert rules.local_datetime("not a date", "America/Denver") is None
	assert rules.local_datetime("", "America/Denver") is None


# ------------------------------------------------------------------------------------ engine


def test_can_read_checks_the_doctype_then_existence_then_the_record(env):
	calls = []

	def has_permission(doctype, ptype="read", doc=None, user=None):
		calls.append(("perm", doctype, doc))
		return doc is None or doc != "SECRET"

	env.frappe.has_permission = has_permission
	env.frappe.db.exists = lambda doctype, name: calls.append(("exists", name)) or name != "MISSING"
	assert env.capture.can_read("Customer", "ACME", STAFF) is True
	assert env.capture.can_read("Customer", "SECRET", STAFF) is False
	calls.clear()
	assert env.capture.can_read("Customer", "MISSING", STAFF) is False
	# A missing record is never asked about at record level: that is what leaks "not found".
	assert ("perm", "Customer", "MISSING") not in calls
	calls.clear()
	env.frappe.has_permission = lambda doctype, ptype="read", doc=None, user=None: calls.append(doc) or False
	assert env.capture.can_read("Customer", "ACME", STAFF) is False
	assert calls == [None]
	assert env.capture.can_read("Customer", "", STAFF) is False


def _settings_cfg(env, **over):
	cfg = env.frappe._dict(
		enabled=True,
		audiences=["client-1.apps.googleusercontent.com"],
		workspace_domain="sapphirefountains.com",
		internal_domains=list(INTERNAL),
		blocked_domains=list(env.rules.DEFAULT_BLOCKED_DOMAINS),
		generic_domains=list(env.rules.DEFAULT_GENERIC_DOMAINS),
		max_file_bytes=10 * 1024 * 1024,
		max_message_bytes=25 * 1024 * 1024,
	)
	cfg.update(over)
	return cfg


def test_identify_refuses_before_verifying_a_token_for_another_client(env, monkeypatch):
	google_token = importlib.import_module("erpnext_enhancements.claude_chat.google_token")
	verified = []
	monkeypatch.setattr(google_token, "verify", lambda token, expect: verified.append(expect) or _claims())
	cfg = _settings_cfg(env)
	with pytest.raises(env.rules.IdentityRefused) as caught:
		env.capture.identify(_jwt({"aud": "other.apps.googleusercontent.com"}), cfg)
	assert caught.value.reason == "unknown_client"
	assert "other.apps.googleusercontent.com" in caught.value.message
	assert verified == []
	with pytest.raises(env.rules.IdentityRefused) as caught:
		env.capture.identify(_jwt({"aud": "x"}), _settings_cfg(env, audiences=[]))
	assert caught.value.reason == "not_configured"


def test_identify_maps_a_valid_token_to_an_enabled_staff_account(env, monkeypatch):
	google_token = importlib.import_module("erpnext_enhancements.claude_chat.google_token")
	seen = {}

	def verify(token, expect):
		seen.update(expect)
		return _claims()

	monkeypatch.setattr(google_token, "verify", verify)
	users = {STAFF: {"name": STAFF, "enabled": 1, "user_type": "System User"}}
	env.frappe.db.get_value = lambda doctype, key, fields=None, as_dict=False: (
		users.get(key) if isinstance(key, str) else None
	)
	token = _jwt({"aud": "client-1.apps.googleusercontent.com"})
	assert env.capture.identify(token, _settings_cfg(env)) == STAFF
	assert seen["audience"] == "client-1.apps.googleusercontent.com"
	assert seen["emails"] is None

	def rejected(token, expect):
		raise google_token.TokenRejected("expired")

	monkeypatch.setattr(google_token, "verify", rejected)
	with pytest.raises(env.rules.IdentityRefused) as caught:
		env.capture.identify(token, _settings_cfg(env))
	assert caught.value.reason == "invalid_token"
	assert token not in caught.value.message


@pytest.mark.parametrize(
	"row",
	[
		None,
		{"name": STAFF, "enabled": 0, "user_type": "System User"},
		{"name": STAFF, "enabled": 1, "user_type": "Website User"},
		{"name": "Administrator", "enabled": 1, "user_type": "System User"},
	],
)
def test_only_an_enabled_staff_account_may_log(env, row):
	env.frappe.db.get_value = lambda *a, **k: row
	with pytest.raises(env.rules.IdentityRefused) as caught:
		env.capture.resolve_user(STAFF)
	assert caught.value.reason == "no_account"


@pytest.fixture()
def world(env, monkeypatch):
	"""A customer thread: one Contact at ACME, one open Project, nothing logged yet."""
	c = env.capture
	state = types.SimpleNamespace(
		denied=set(), opted_in=True, existing={}, records=None, log=env.log, belongs={"PRJ-00001": "ACME"}
	)
	state.records = [
		{
			"doctype": "Project",
			"name": "PRJ-00001",
			"status": "Active",
			"contact_person": None,
			"title": "Fountain",
		}
	]
	monkeypatch.setattr(c, "is_opted_in", lambda user: state.opted_in)
	monkeypatch.setattr(c, "internal_users", lambda: {STAFF})
	monkeypatch.setattr(
		c, "existing_by_message_id", lambda ids: {k: v for k, v in state.existing.items() if k in ids}
	)
	monkeypatch.setattr(
		c, "find_contacts", lambda addresses: {BUYER: ["CONT-1"]} if BUYER in addresses else {}
	)
	monkeypatch.setattr(c, "accounts_of_contacts", lambda contacts: {"CONT-1": ["ACME"]})
	monkeypatch.setattr(c, "accounts_at_domain", lambda domain: [])
	monkeypatch.setattr(
		c, "account_records", lambda account: list(state.records) if account == "ACME" else []
	)
	monkeypatch.setattr(c, "thread_target", lambda *a: None)
	monkeypatch.setattr(
		c, "target_belongs", lambda doctype, name, account: state.belongs.get(name) == account
	)
	monkeypatch.setattr(c, "can_read", lambda doctype, name, user: (doctype, name) not in state.denied)
	monkeypatch.setattr(c, "titles", lambda doctype, names: {n: n for n in names})
	monkeypatch.setattr(c, "_system_timezone", lambda: "America/Denver")
	env.frappe.get_doc = lambda data, *a, **k: FakeDoc(data, state.log)
	return state


def _thread():
	return [
		msg(f"Account Exec <{STAFF}>", f"Pat <{BUYER}>", message_id="<m1@sapphirefountains.com>"),
		msg(
			BUYER,
			STAFF,
			subject="Re: Pump quote",
			message_id="<m2@acme.example>",
			in_reply_to="<m1@sapphirefountains.com>",
		),
	]


def _inserts(state, doctype=None):
	return [entry for entry in state.log if entry[0] == "insert" and (doctype is None or entry[1] == doctype)]


def test_lookup_before_opting_in_matches_nothing(env, world, monkeypatch):
	world.opted_in = False
	monkeypatch.setattr(env.capture, "find_contacts", lambda *a: pytest.fail("matched before opt-in"))
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out == {"ok": True, "opted_in": False, "status": "opt_in"}


def test_lookup_proposes_the_only_open_record(env, world):
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["status"] == "ready"
	assert out["account"]["name"] == "ACME"
	assert out["proposed"] == {"doctype": "Project", "name": "PRJ-00001", "how": "only_open"}
	assert out["new_count"] == 2
	assert _inserts(world) == []


def test_lookup_hides_an_account_the_person_cannot_read(env, world):
	world.denied.add(("Customer", "ACME"))
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["status"] == "unknown"
	assert out["account"] is None and out["account_choices"] == []


def test_lookup_hides_a_record_the_person_cannot_read(env, world):
	world.denied.add(("Project", "PRJ-00001"))
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["targets"] == [] and out["proposed"] is None


def test_log_refuses_without_opt_in(env, world):
	world.opted_in = False
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread(), "ACME")
	assert caught.value.reason == "opt_in"
	assert world.log == []


def test_log_refuses_an_account_the_person_cannot_read(env, world):
	world.denied.add(("Customer", "GLOBEX"))
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread(), "GLOBEX")
	assert caught.value.reason == "permission"
	assert world.log == []


def test_log_refuses_a_target_the_person_cannot_read(env, world):
	world.denied.add(("Project", "PRJ-00001"))
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(
			STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": "Project", "name": "PRJ-00001"}
		)
	assert caught.value.reason == "permission"
	assert world.log == []


def test_log_refuses_another_accounts_record(env, world):
	world.belongs["PRJ-00002"] = "GLOBEX"
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(
			STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": "Project", "name": "PRJ-00002"}
		)
	assert caught.value.reason == "wrong_account"
	assert world.log == []


@pytest.mark.parametrize("doctype", ["Customer", "Contact", "Communication", "User"])
def test_log_lands_only_on_opportunities_and_projects(env, world, doctype):
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(
			STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": doctype, "name": "X"}
		)
	assert caught.value.reason == "bad_request"
	assert world.log == []


def test_log_refuses_a_blocked_thread(env, world):
	thread = _thread()
	thread[1]["cc"] = "payroll@notification.intuit.com"
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(STAFF, _settings_cfg(env), "t1", thread, "ACME")
	assert caught.value.reason == "blocked"
	assert world.log == []


def test_log_lands_each_new_message_once(env, world):
	thread = _thread()
	thread[1]["attachments"] = [{"name": "drawing.pdf", "size": 1000, "index": 0}]
	world.existing["m1@sapphirefountains.com"] = {"communication": "COMM-OLD", "captured_by": None}
	out = env.capture.log_thread(
		STAFF, _settings_cfg(env), "t1", thread, "ACME", {"doctype": "Project", "name": "PRJ-00001"}
	)
	assert [r["state"] for r in out["results"]] == ["logged", "landed"]
	assert out["logged"] == 1
	comms = _inserts(world, "Communication")
	assert len(comms) == 1
	_, _, data, flags, ignore = comms[0]
	assert data["sent_or_received"] == "Received"
	assert data["message_id"] == "m2@acme.example"
	assert data["reference_doctype"] == "Project" and data["reference_name"] == "PRJ-00001"
	assert data["communication_medium"] == "Email"
	assert "email_account" not in data
	assert data["communication_date"] == datetime.datetime(2026, 12, 14, 10, 30)
	assert flags.email_capture is True
	assert flags.email_capture_links == [
		("Customer", "ACME"),
		("Contact", "CONT-1"),
		("Project", "PRJ-00001"),
	]
	assert ignore is True
	captured = _inserts(world, "Captured Email")
	assert len(captured) == 1
	assert captured[0][2]["captured_by"] == STAFF
	assert captured[0][2]["account"] == "ACME"
	landed = out["results"][1]
	assert landed["uploads"] == [
		{"name": "drawing.pdf", "size": 1000, "index": 0, "accepted": True, "reason": None}
	]


def test_a_duplicate_message_id_is_reported_as_logged(env, world, monkeypatch):
	rolled = []
	env.frappe.db.rollback = lambda save_point=None: rolled.append(save_point)

	def clash(*a, **k):
		raise env.frappe.UniqueValidationError("Duplicate entry")

	monkeypatch.setattr(env.capture, "_land_message", clash)
	out = env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread()[1:], "ACME")
	assert out["results"][0]["state"] == "logged"
	assert rolled == ["email_capture_message"]


def test_a_shortened_body_says_so(env, world):
	thread = _thread()[1:]
	thread[0].update(body_html="", body_text="cut here", body_truncated=True)
	env.capture.log_thread(STAFF, _settings_cfg(env), "t1", thread, "ACME")
	content = _inserts(world, "Communication")[0][2]["content"]
	assert content.startswith("cut here") and "Shortened" in content


def test_a_new_communication_without_a_reply_parent_still_lands(env, world):
	env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread(), "ACME")
	comms = _inserts(world, "Communication")
	assert [c[2]["sent_or_received"] for c in comms] == ["Sent", "Received"]
	# Without a target the email references the Account itself.
	assert comms[0][2]["reference_doctype"] == "Customer" and comms[0][2]["reference_name"] == "ACME"


def test_attachments_go_only_to_the_persons_own_message_within_the_caps(env, world):
	rows = {
		"m2@acme.example": _Dict(
			name="CE-1", communication="COMM-1", captured_by=STAFF, attachment_bytes=0, attachments=0
		),
	}
	locked = []

	def get_value(doctype, filters, fields=None, as_dict=False, for_update=False):
		locked.append(for_update)
		return rows.get(filters.get("message_id"))

	env.frappe.db.get_value = get_value
	cfg = _settings_cfg(env, max_file_bytes=1000, max_message_bytes=1500)
	content = base64.b64encode(b"x" * 600).decode()
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.add_attachment(
			"test-pm@sapphirefountains.com", cfg, "<m2@acme.example>", "a.pdf", content
		)
	assert caught.value.reason == "not_found"
	too_big = base64.b64encode(b"x" * 5000).decode()
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.add_attachment(STAFF, cfg, "m2@acme.example", "a.pdf", too_big)
	assert caught.value.reason == "too_large"
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.add_attachment(STAFF, cfg, "m2@acme.example", "a.pdf", "not base64!!")
	assert caught.value.reason == "bad_request"
	rows["m2@acme.example"].attachment_bytes = 1200
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.add_attachment(STAFF, cfg, "m2@acme.example", "a.pdf", content)
	assert caught.value.reason == "message_cap"
	assert _inserts(world) == [] and not [e for e in world.log if e[0] == "save"]

	rows["m2@acme.example"].attachment_bytes = 0
	out = env.capture.add_attachment(STAFF, cfg, "m2@acme.example", "../a.pdf", content)
	assert out == {"ok": True, "file": "a.pdf"}
	assert locked and all(locked)
	saved = [e for e in world.log if e[0] == "save"]
	assert saved[0][1] == "File"
	assert saved[0][2]["is_private"] == 1
	assert (
		saved[0][2]["attached_to_doctype"] == "Communication" and saved[0][2]["attached_to_name"] == "COMM-1"
	)


def test_an_upload_already_stored_is_not_sent_again(env, world):
	rows = {
		"m2@acme.example": _Dict(
			name="CE-1", communication="COMM-1", captured_by=STAFF, attachment_bytes=600, attachments=1
		),
	}
	env.frappe.db.get_value = lambda doctype, filters, *a, **k: rows.get(filters.get("message_id"))
	env.frappe.get_all = lambda doctype, **k: [_Dict(file_name="aa1b2c3.pdf", file_size=600)]
	cfg = _settings_cfg(env, max_file_bytes=1000, max_message_bytes=1000)
	content = base64.b64encode(b"x" * 600).decode()
	# Already there: answered as such, not refused by the cap the stored file itself filled.
	assert env.capture.add_attachment(STAFF, cfg, "m2@acme.example", "a.pdf", content)["already"] is True
	assert [e for e in world.log if e[0] == "save"] == []
	plan = env.capture.pending_uploads(
		cfg,
		"COMM-1",
		[{"name": "a.pdf", "size": 600, "index": 0}, {"name": "b.pdf", "size": 500, "index": 1}],
		600,
	)
	assert [(p["name"], p["accepted"], p["reason"]) for p in plan] == [("b.pdf", False, "message_cap")]


def test_undo_finds_only_the_persons_own_rows_and_deletes_for_good(env):
	seen = {}
	deleted = []

	def get_all(doctype, filters=None, fields=None, **k):
		seen.update(filters)
		return [_Dict(name="CE-1", account="ACME", communication="COMM-1")]

	env.frappe.get_all = get_all
	env.frappe.delete_doc = lambda *a, **k: deleted.append((a, k))
	out = env.capture.undo(STAFF, ["<m2@acme.example>"])
	assert out == {"ok": True, "removed": 1}
	assert seen["captured_by"] == STAFF
	assert seen["message_id"] == ["in", ["m2@acme.example"]]
	(args, kwargs) = deleted[0]
	assert args == ("Captured Email", "CE-1")
	assert kwargs["delete_permanently"] is True and kwargs["flags"] == {"delete_permanently": True}
	# A System Manager may undo anyone's.
	seen.clear()
	env.frappe.get_roles = lambda user=None: ["System Manager"]
	env.capture.undo("test-admin@sapphirefountains.com", ["m2@acme.example"])
	assert "captured_by" not in seen


def test_only_the_person_who_logged_an_email_may_move_it(env, monkeypatch):
	row = FakeDoc(
		{"doctype": "Captured Email", "name": "CE-1", "captured_by": STAFF, "account": "ACME"}, [], new=False
	)
	env.frappe.get_doc = lambda *a, **k: row
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.move_one("test-pm@sapphirefountains.com", "CE-1", None)
	assert caught.value.reason == "permission"
	with pytest.raises(env.capture.CaptureRefused):
		env.capture.move_choices("test-pm@sapphirefountains.com", "CE-1")


# ------------------------------------------------------------------------------------- hooks


def _comm(log, new=False, **data):
	base = {
		"doctype": "Communication",
		"name": "COMM-1",
		"communication_medium": "Email",
		"sent_or_received": "Received",
	}
	base.update(data)
	return FakeDoc(base, log, new=new)


def test_is_captured(env):
	captured = {"COMM-1"}
	env.frappe.db.exists = lambda doctype, filters: filters.get("communication") in captured
	doc = _comm([])
	assert env.capture.is_captured(doc) is True
	assert env.capture.is_captured(_comm([], name="COMM-2")) is False
	flagged = _comm([], new=True, name=None)
	flagged.flags.email_capture = True
	assert env.capture.is_captured(flagged) is True
	assert env.capture.is_captured(_comm([], new=True)) is False
	assert env.capture.is_captured(_comm([], communication_medium="Phone")) is False

	def broken(*a, **k):
		raise RuntimeError("no such table")

	env.frappe.db.exists = broken
	assert env.capture.is_captured(doc) is False


def test_validate_resets_links_to_what_capture_chose(env):
	doc = _comm([], new=True, name=None)
	doc.set("timeline_links", [_Dict(link_doctype="Contact", link_name="Staff Contact")])
	doc.flags.email_capture_links = [("Customer", "ACME"), ("Contact", "CONT-1"), ("Customer", "ACME")]
	env.capture.on_communication_validate(doc)
	assert [(link.link_doctype, link.link_name) for link in doc.timeline_links] == [
		("Customer", "ACME"),
		("Contact", "CONT-1"),
	]


def test_validate_keeps_a_captured_emails_stored_links_on_a_later_save(env):
	env.frappe.db.exists = lambda doctype, filters: True
	env.frappe.db.sql = lambda *a, **k: [("Customer", "ACME"), ("Project", "PRJ-00001")]
	doc = _comm([])
	doc.set("timeline_links", [_Dict(link_doctype="Contact", link_name="Staff Contact")])
	env.capture.on_communication_validate(doc)
	assert [(link.link_doctype, link.link_name) for link in doc.timeline_links] == [
		("Customer", "ACME"),
		("Project", "PRJ-00001"),
	]


def test_validate_leaves_every_other_email_alone(env):
	env.frappe.db.exists = lambda doctype, filters: False
	env.frappe.db.sql = lambda *a, **k: pytest.fail("read links of an email that is not captured")
	doc = _comm([])
	links = [_Dict(link_doctype="Contact", link_name="CONT-9")]
	doc.set("timeline_links", links)
	env.capture.on_communication_validate(doc)
	assert doc.timeline_links is links
	sms = _comm([], communication_medium="SMS")
	sms.set("timeline_links", links)
	env.capture.on_communication_validate(sms)
	assert sms.timeline_links is links


def test_the_ai_reply_draft_is_never_queued_for_captured_email(env):
	queued = []
	env.frappe.enqueue = lambda *a, **k: queued.append(k.get("communication_name"))
	env.frappe.db.exists = lambda doctype, filters: filters.get("communication") == "COMM-CAPTURED"
	communication = importlib.import_module("erpnext_enhancements.api.communication")
	flagged = _comm([], new=True, name="COMM-NEW")
	flagged.flags.email_capture = True
	communication.after_insert_communication(flagged)
	communication.after_insert_communication(_comm([], name="COMM-CAPTURED"))
	assert queued == []
	communication.after_insert_communication(_comm([], name="COMM-INBOX"))
	assert queued == ["COMM-INBOX"]


def test_accounting_intake_never_sees_captured_email(env):
	for name in ("intake", "audit"):
		stub = types.ModuleType("erpnext_enhancements.accounting_intake." + name)
		stub.ingest_document = lambda **k: pytest.fail("a captured email reached accounting intake")
		stub.log_intake = lambda *a, **k: None
		sys.modules["erpnext_enhancements.accounting_intake." + name] = stub
	env.frappe.get_cached_doc = lambda doctype: _Dict(intake_enabled=1, email_account="Test Intake Account")
	files_read = []
	env.frappe.get_all = lambda doctype, **k: files_read.append(k["filters"]["attached_to_name"]) or []
	env.frappe.db.exists = lambda doctype, filters: (
		doctype == "Captured Email" and filters.get("communication") == "COMM-CAPTURED"
	)
	channels = importlib.import_module("erpnext_enhancements.accounting_intake.channels")
	flagged = _comm([], name="COMM-MOVED")
	flagged.flags.email_capture = True
	channels.email_from_communication(flagged)
	channels.email_from_communication(_comm([], name="COMM-CAPTURED"))
	assert files_read == []
	channels.email_from_communication(_comm([], name="COMM-INBOX"))
	assert files_read == ["COMM-INBOX"]


# ---------------------------------------------------------------------------------- endpoint


def test_endpoint_refuses_without_a_token_or_while_off(env, monkeypatch):
	monkeypatch.setattr(env.capture, "identify", lambda *a: pytest.fail("identified while it should refuse"))
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	assert env.api.addon("lookup", None, {})["error"] == "invalid_token"
	assert env.api.addon("drop_tables", "tok", {})["error"] == "bad_request"
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env, enabled=False))
	assert env.api.addon("lookup", "tok", {})["error"] == "disabled"
	assert env.frappe.session.user == "Guest"


def test_endpoint_runs_as_the_tokens_person_and_forgets_the_form(env, monkeypatch):
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	seen = {}

	def describe(user, cfg, thread_id, messages, account=None):
		seen.update(
			user=user, session=env.frappe.session.user, form=dict(env.frappe.local.form_dict), account=account
		)
		return {"ok": True}

	monkeypatch.setattr(env.capture, "describe", describe)
	assert env.api.addon(
		"lookup", "tok", json.dumps({"thread_id": "t1", "messages": [], "account": "ACME"})
	) == {"ok": True}
	assert seen == {"user": STAFF, "session": STAFF, "form": {}, "account": "ACME"}


def test_endpoint_answers_every_refusal_in_one_shape(env, monkeypatch):
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	rolled = []
	env.frappe.db.rollback = lambda *a, **k: rolled.append(1)

	def refuse_identity(token, cfg):
		raise env.rules.IdentityRefused("no_account", "There is no enabled ERPNext staff account.")

	monkeypatch.setattr(env.capture, "identify", refuse_identity)
	out = env.api.addon("log", "tok", {})
	assert out == {
		"ok": False,
		"error": "no_account",
		"message": "There is no enabled ERPNext staff account.",
	}
	assert env.frappe.session.user == "Guest"

	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	for exc, code in [
		(env.capture.CaptureRefused("permission", "no"), "permission"),
		(env.frappe.PermissionError("no"), "permission"),
		(env.frappe.RateLimitExceededError("slow down"), "rate_limited"),
		(env.frappe.ValidationError("bad"), "invalid"),
	]:

		def boom(*a, _exc=exc, **k):
			raise _exc

		monkeypatch.setattr(env.capture, "log_thread", boom)
		out = env.api.addon("log", "tok", {})
		assert out["ok"] is False and out["error"] == code
	assert len(rolled) == 5


# ------------------------------------------------------------------------------------- shape


def _decorators(path, name):
	tree = ast.parse(path.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.FunctionDef) and node.name == name:
			return [ast.unparse(d) for d in node.decorator_list]
	raise AssertionError(name + " not found")


def test_endpoints_are_post_only_where_they_write():
	addon = _decorators(API_PY, "addon")
	assert "frappe.whitelist(allow_guest=True, methods=['POST'])" in addon
	assert any(d.startswith("rate_limit(") for d in addon)
	assert _decorators(API_PY, "move_captured") == ["frappe.whitelist(methods=['POST'])"]
	assert _decorators(API_PY, "list_move_targets") == ["frappe.whitelist(methods=['GET'])"]


def test_the_guest_endpoint_is_registered():
	register = json.loads(REGISTER.read_text(encoding="utf-8"))
	entry = register["erpnext_enhancements.api.email_capture.addon"]
	assert "Google ID token" in entry["check"]


def test_hooks_wire_the_validate_reset():
	text = HOOKS.read_text(encoding="utf-8")
	assert (
		'"validate": "erpnext_enhancements.crm_enhancements.email_capture.on_communication_validate"' in text
	)
	assert "erpnext_enhancements.api.communication.after_insert_communication" in text
	assert "erpnext_enhancements.accounting_intake.channels.email_from_communication" in text


def test_the_add_on_asks_only_for_the_open_thread():
	manifest = json.loads((ADDON / "appsscript.json").read_text(encoding="utf-8"))
	assert sorted(manifest["oauthScopes"]) == sorted(
		[
			"https://www.googleapis.com/auth/gmail.addons.execute",
			"https://www.googleapis.com/auth/gmail.addons.current.message.readonly",
			"https://www.googleapis.com/auth/script.external_request",
			"https://www.googleapis.com/auth/userinfo.email",
			"openid",
		]
	)
	assert manifest["urlFetchWhitelist"] == [
		"https://erp.sapphirefountains.com/",
		"https://beta.erp.sapphirefountains.com/",
	]
	assert manifest["addOns"]["gmail"]["contextualTriggers"][0]["onTriggerFunction"] == "onGmailMessageOpen"


def test_the_add_on_holds_no_secret_and_sends_the_token_in_the_body():
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	# Absence checks read the code without its comments, which explain these very words.
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	assert "ScriptApp.getIdentityToken()" in bare
	assert "id_token: token" in bare
	assert "Authorization" not in bare and "headers" not in bare
	assert not re.search(r"api[_-]?(key|secret)|password|client_secret|\bsid\b", bare, re.IGNORECASE)
	assert "erpnext_enhancements.api.email_capture.addon" in code
	# ERPNext answers with Message-IDs as it stores them; the add-on must key its messages the same way.
	assert "message_id: cleanId_(" in bare
	for name in [
		"onHomepage",
		"onGmailMessageOpen",
		"onLog",
		"onUndoThread",
		"onUndoOne",
		"onMove",
		"onOptIn",
	]:
		assert f"function {name}(" in code


def _doctype(folder):
	return json.loads((CRM / "doctype" / folder / (folder + ".json")).read_text(encoding="utf-8"))


def test_settings_defaults_are_the_picks():
	fields = {f["fieldname"]: f for f in _doctype("email_capture_settings")["fields"]}
	rules = importlib.import_module("erpnext_enhancements.crm_enhancements.email_capture_rules")
	assert fields["enabled"]["default"] == "0"
	assert fields["blocked_domains"]["default"].split("\n") == list(rules.DEFAULT_BLOCKED_DOMAINS)
	assert fields["generic_domains"]["default"].split("\n") == list(rules.DEFAULT_GENERIC_DOMAINS)
	assert fields["internal_domains"]["default"] == "sapphirefountains.com"
	assert fields["max_file_mb"]["default"] == "10"
	assert fields["max_message_mb"]["default"] == "25"


def test_captured_email_is_made_by_code_and_read_by_its_owner():
	meta = _doctype("captured_email")
	assert meta["in_create"] == 1
	fields = {f["fieldname"]: f for f in meta["fields"]}
	assert fields["message_id"]["unique"] == 1 and fields["message_id"]["length"] == 255
	perms = {p["role"]: p for p in meta["permissions"]}
	assert set(perms) == {"System Manager", "Desk User"}
	assert perms["Desk User"]["if_owner"] == 1
	for p in perms.values():
		assert not p.get("create") and not p.get("write")
	assert {p["role"] for p in _doctype("email_capture_settings")["permissions"]} == {"System Manager"}
	assert {p["role"] for p in _doctype("email_capture_user")["permissions"]} == {"System Manager"}


def test_settings_validate(env):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.email_capture_settings.email_capture_settings"
	)
	doc = module.EmailCaptureSettings(
		enabled=0,
		addon_client_ids=" id-1.apps.googleusercontent.com , id-1.apps.googleusercontent.com",
		google_workspace_domain=" @SapphireFountains.com ",
		internal_domains="sapphirefountains.com",
		blocked_domains="payroll@Intuit.com\nwcf.com",
		generic_domains="gmail.com",
		max_file_mb=10,
		max_message_mb=25,
	)
	doc.validate()
	assert doc.addon_client_ids == "id-1.apps.googleusercontent.com"
	assert doc.google_workspace_domain == "sapphirefountains.com"
	assert doc.blocked_domains == "intuit.com\nwcf.com"
	doc.max_file_mb = 19
	with pytest.raises(ValidationError):
		doc.validate()
	doc.max_file_mb, doc.max_message_mb = 10, 5
	with pytest.raises(ValidationError):
		doc.validate()
	doc.max_message_mb, doc.enabled, doc.addon_client_ids = 25, 1, ""
	with pytest.raises(ValidationError):
		doc.validate()


def test_deleting_a_captured_email_deletes_its_communication(env):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.captured_email.captured_email"
	)
	deleted = []
	env.frappe.db.exists = lambda doctype, name: True
	env.frappe.delete_doc = lambda *a, **k: deleted.append((a, k))
	doc = module.CapturedEmail(communication="COMM-1")
	doc.flags.delete_permanently = True
	doc.after_delete()
	assert deleted == [
		(("Communication", "COMM-1"), {"ignore_permissions": True, "delete_permanently": True})
	]
