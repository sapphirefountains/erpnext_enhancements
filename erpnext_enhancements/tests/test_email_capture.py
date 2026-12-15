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
* what an outside sender wrote (subject, body, display name) is sanitized before it is stored, even
  when it is JSON, which Frappe's own save-time sanitizer passes through unchanged;
* undo and move in the add-on reach only the clicking person's rows, whatever their roles; a System
  Manager's untick of a person's switch sticks; a captured email sets no first response;
* the Communication hooks: links a person added by hand stay, Frappe's own additions go; deleting the
  Communication deletes its row, and a row never blocks a delete;
* the two hooks a captured email must never reach: the Vertex AI reply draft and accounting intake;
* the endpoint: it refuses before any work without a valid identity, runs as the token's person,
  empties the form data, and answers every refusal in one shape;
* Email Templates in Gmail (``crm_enhancements/addon_templates.py``, v1.924.0): only templates named
  "Team - Title" with ``use_html`` off are offered; each once per record of its DocType on the matched
  Account that the person can read; an Account, Contact or record they cannot read is never offered
  or rendered, and every check runs before the record is loaded; no capture opt-in is needed;
* the shape: the add-on's scopes and whitelist, no secret and no Authorization header in it, the
  settings' defaults, the DocTypes' permissions, the hooks wiring and the guest register.
  The add-on never sends an email: it only writes into a draft the person is editing.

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

	def add_link(self, link_doctype, link_name):
		"""Frappe's Communication.add_link: the row carries the record's title."""
		self.append(
			"timeline_links",
			{"link_doctype": link_doctype, "link_name": link_name, "link_title": f"title of {link_name}"},
		)

	def db_set(self, *a, **k):
		self.log.append(("db_set", self.data.get("doctype"), a, k))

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


class _Meta:
	def __init__(self, fields):
		self.fields = set(fields)

	def has_field(self, fieldname):
		return fieldname in self.fields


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

	html_utils = types.ModuleType("frappe.utils.html_utils")
	html_utils.calls = []

	def sanitize_html(html, linkify=False, always_sanitize=False, disallowed_tags=None):
		"""Frappe's rule at v16.63.2: unless ``always_sanitize``, JSON text and text without tags come
		back unchanged. Otherwise unsafe parts go (a crude stand-in for nh3: scripts and on* attributes)."""
		html_utils.calls.append((html, always_sanitize))
		if not isinstance(html, str):
			return html
		if not always_sanitize:
			try:
				json.loads(html)
				return html
			except ValueError:
				pass
			if "<" not in html:
				return html
		html = re.sub(r"<script.*?</script>", "", html, flags=re.IGNORECASE | re.DOTALL)
		return re.sub(r"""\s+on\w+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", html, flags=re.IGNORECASE)

	html_utils.sanitize_html = sanitize_html
	utils.html_utils = html_utils
	utils.cint = cint
	utils.now_datetime = lambda: datetime.datetime(2026, 12, 14, 12, 0)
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
		table_exists=lambda *a, **k: True,
		delete=lambda *a, **k: None,
	)
	frappe.get_meta = lambda doctype: _Meta(set())
	frappe.get_all = lambda *a, **k: []
	frappe.get_list = lambda *a, **k: []
	frappe.get_roles = lambda user=None: ["Desk User"]
	frappe.has_permission = lambda *a, **k: True
	frappe.log_error = lambda *a, **k: None
	frappe.get_traceback = lambda with_context=False: ""
	frappe.clear_messages = lambda: None
	frappe.parse_json = lambda value: json.loads(value) if isinstance(value, str) else value
	frappe.enqueue = lambda *a, **k: None
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.flags = _Dict()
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
	sys.modules["frappe.utils.html_utils"] = html_utils
	sys.modules["frappe.rate_limiter"] = limiter
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	return frappe


FRESH = (
	"erpnext_enhancements.crm_enhancements.email_capture",
	"erpnext_enhancements.crm_enhancements.addon_templates",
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
	# Before the API: its ``from crm_enhancements import addon_templates`` would otherwise take the
	# package's attribute, which still names the previous test's module and the previous stub.
	importlib.import_module("erpnext_enhancements.crm_enhancements.addon_templates")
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
	assert out == {"ok": True, "opted_in": False, "status": "opt_in", "can_opt_in": True}


def test_lookup_proposes_the_only_open_record(env, world):
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["status"] == "ready"
	assert out["account"]["name"] == "ACME"
	assert out["proposed"] == {
		"doctype": "Project",
		"name": "PRJ-00001",
		"how": "only_open",
		"title": "Fountain",
		"status": "Active",
	}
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


def test_what_an_outside_sender_wrote_is_sanitized_even_as_json(env, world):
	html_utils = sys.modules["frappe.utils.html_utils"]
	# The hole being closed: Frappe's save-time sanitizer hands JSON text back as it is.
	payload = '"<img src=x onerror=alert(1)>"'
	assert html_utils.sanitize_html(payload) == payload
	html_utils.calls.clear()
	thread = _thread()[1:]
	thread[0].update(
		{
			"from": '"<svg onload=alert(3)>" <buyer@acme.example>',
			"subject": payload,
			"body_html": '["<img src=x onerror=alert(2)>"]',
		}
	)
	out = env.capture.log_thread(STAFF, _settings_cfg(env), "t1", thread, "ACME")
	assert out["logged"] == 1
	data = _inserts(world, "Communication")[0][2]
	for field in ("subject", "content", "sender_full_name"):
		assert "onerror" not in data[field] and "onload" not in data[field], field
	# A subject and a sender's name are plain text: no tag survives at all.
	assert "<" not in data["subject"] and "<" not in data["sender_full_name"]
	assert data["sender_full_name"] == BUYER
	assert "<" not in _inserts(world, "Captured Email")[0][2]["subject"]
	assert html_utils.calls and all(always for _, always in html_utils.calls)


def test_plain_text_keeps_words_and_drops_tags(rules):
	assert rules.plain_text("Re: <b>Pump</b> &amp; valves", 140) == "Re: Pump &amp; valves"
	assert rules.plain_text("a <b", 140) == "a b"
	assert rules.plain_text("x" * 300, 140) == "x" * 140
	assert rules.plain_text(None, 10) == ""


def test_a_captured_email_never_sets_a_first_response(env):
	env.frappe.get_meta = lambda doctype: _Meta(
		{"first_response_time"} if doctype == "Opportunity" else set()
	)
	stored = {"first_response_time": None, "modified": "M0", "modified_by": "test-pm@sapphirefountains.com"}

	def get_value(doctype, name, fields=None, as_dict=False, **k):
		return _Dict(stored) if as_dict else stored.get(fields)

	env.frappe.db.get_value = get_value
	written = []
	env.frappe.db.set_value = lambda *a, **k: written.append((a, k))
	snapshot = env.capture._first_response_snapshot(("Opportunity", "CRM-OPP-1"))
	# What Frappe's Communication.on_update does for the first Sent email on the record.
	stored.update(first_response_time=1209600.0, modified="M1", modified_by=STAFF)
	env.capture._restore_first_response(snapshot)
	assert written == [
		(
			(
				"Opportunity",
				"CRM-OPP-1",
				{
					"first_response_time": None,
					"modified": "M0",
					"modified_by": "test-pm@sapphirefountains.com",
				},
			),
			{"update_modified": False},
		)
	]
	# A record that already had one is left alone, and so is one without the field.
	assert env.capture._first_response_snapshot(("Opportunity", "CRM-OPP-1")) is None
	assert env.capture._first_response_snapshot(("Project", "PRJ-00001")) is None


def test_only_a_sent_email_is_checked_for_a_first_response(env, world, monkeypatch):
	seen, restored = [], []
	monkeypatch.setattr(env.capture, "_first_response_snapshot", lambda ref: seen.append(ref) or "snapshot")
	monkeypatch.setattr(env.capture, "_restore_first_response", lambda snap: restored.append(snap))
	env.capture.log_thread(
		STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": "Project", "name": "PRJ-00001"}
	)
	assert seen == [("Project", "PRJ-00001")]
	assert restored == ["snapshot", None]


@pytest.mark.parametrize("target", ["[1]", "not json", [1], 7, '"Project"'])
def test_a_malformed_target_is_a_bad_request(env, world, target):
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread(), "ACME", target)
	assert caught.value.reason == "bad_request"
	assert world.log == []


@pytest.mark.parametrize("messages", ["not json", '{"a": 1}', 7, [1], "[]", ""])
def test_malformed_messages_are_a_bad_request(env, world, messages):
	for call in (
		lambda: env.capture.log_thread(STAFF, _settings_cfg(env), "t1", messages, "ACME"),
		lambda: env.capture.describe(STAFF, _settings_cfg(env), "t1", messages),
	):
		with pytest.raises(env.capture.CaptureRefused) as caught:
			call()
		assert caught.value.reason == "bad_request"
	assert world.log == []


@pytest.mark.parametrize("ids", ["nope", [1], {"a": 1}, 7, ["m@x.example"] * 101])
def test_malformed_message_ids_are_a_bad_request(env, ids):
	env.frappe.get_all = lambda *a, **k: pytest.fail("looked up rows for a malformed request")
	for call in (lambda: env.capture.undo(STAFF, ids), lambda: env.capture.move(STAFF, ids, None)):
		with pytest.raises(env.capture.CaptureRefused) as caught:
			call()
		assert caught.value.reason == "bad_request"


@pytest.mark.parametrize(
	"row, allowed",
	[
		(None, True),
		({"enabled": 1, "turned_off_by": None}, True),
		({"enabled": 0, "turned_off_by": STAFF}, True),
		({"enabled": 0, "turned_off_by": "test-admin@sapphirefountains.com"}, False),
		({"enabled": 0, "turned_off_by": None}, False),
	],
)
def test_only_the_person_who_turned_capture_off_may_turn_it_back_on(env, row, allowed):
	env.frappe.db.get_value = lambda *a, **k: _Dict(row) if row else None
	assert env.capture.can_turn_on(STAFF) is allowed


def test_a_system_managers_untick_sticks(env):
	log = []
	row = FakeDoc(
		{
			"doctype": "Email Capture User",
			"name": STAFF,
			"user": STAFF,
			"enabled": 0,
			"turned_off_by": "test-admin@sapphirefountains.com",
		},
		log,
		new=False,
	)
	env.frappe.db.get_value = lambda *a, **k: _Dict(enabled=row.enabled, turned_off_by=row.turned_off_by)
	env.frappe.db.exists = lambda *a, **k: True
	env.frappe.db.set_value = lambda *a, **k: pytest.fail("the switch must be saved as a document")
	env.frappe.get_doc = lambda *a, **k: row
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.set_opt_in(STAFF, 1)
	assert caught.value.reason == "turned_off"
	assert log == []
	assert env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["can_opt_in"] is False
	# Turned off by themself: back on is theirs to choose, saved so the controller clears the record.
	row.turned_off_by = STAFF
	assert env.capture.set_opt_in(STAFF, 1) == {"ok": True, "opted_in": True}
	assert [(e[0], e[2]["enabled"]) for e in log] == [("save", 1)]


def test_the_row_records_who_turned_capture_off(env):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.email_capture_user.email_capture_user"
	)
	env.frappe.session.user = "test-admin@sapphirefountains.com"
	doc = module.EmailCaptureUser(user=STAFF, enabled=0, turned_off_by=None, turned_off_on=None)
	doc.is_new = lambda: False
	doc.has_value_changed = lambda field: field == "enabled"
	doc.validate()
	assert doc.turned_off_by == "test-admin@sapphirefountains.com"
	assert doc.turned_off_on == datetime.datetime(2026, 12, 14, 12, 0)
	doc.enabled = 1
	doc.validate()
	assert doc.turned_off_by is None and doc.turned_off_on is None
	# A save that leaves the switch alone keeps what is there: a System Manager may set it by hand.
	doc.enabled, doc.turned_off_by = 0, STAFF
	doc.has_value_changed = lambda field: False
	doc.validate()
	assert doc.turned_off_by == STAFF


def test_moving_an_email_resets_who_owns_its_reference(env, monkeypatch):
	log = []
	row = FakeDoc(
		{
			"doctype": "Captured Email",
			"name": "CE-1",
			"captured_by": STAFF,
			"account": "ACME",
			"communication": "COMM-1",
		},
		log,
		new=False,
	)
	comm = _comm(
		log,
		reference_doctype="Project",
		reference_name="PRJ-00001",
		reference_owner="test-owner@sapphirefountains.com",
	)
	comm.set("timeline_links", [_Dict(link_doctype="Contact", link_name="CONT-1")])
	env.frappe.get_doc = lambda doctype, *a, **k: row if doctype == "Captured Email" else comm
	monkeypatch.setattr(env.capture, "can_read", lambda *a: True)
	env.capture.move_one(STAFF, "CE-1", None)
	saved = [e for e in log if e[0] == "save"]
	assert len(saved) == 1
	data, flags = saved[0][2], saved[0][3]
	assert (data["reference_doctype"], data["reference_name"]) == ("Customer", "ACME")
	assert data["reference_owner"] is None
	assert flags.email_capture_links == [("Customer", "ACME"), ("Contact", "CONT-1")]


def test_undo_finds_only_the_persons_own_rows_and_deletes_for_good(env):
	seen = {}
	deleted = []

	def get_all(doctype, filters=None, fields=None, **k):
		seen.update(filters)
		return [_Dict(name="CE-1", account="ACME", communication="COMM-1")]

	env.frappe.get_all = get_all
	env.frappe.delete_doc = lambda *a, **k: deleted.append((a, k))
	out = env.capture.undo(STAFF, ["<m2@acme.example>"])
	assert out == {"ok": True, "removed": 1, "stopped_watching": 0, "remaining_watches": None}
	assert seen["captured_by"] == STAFF
	assert seen["message_id"] == ["in", ["m2@acme.example"]]
	(args, kwargs) = deleted[0]
	assert args == ("Captured Email", "CE-1")
	assert kwargs["delete_permanently"] is True and kwargs["flags"] == {"delete_permanently": True}
	# A System Manager's "Undo mine" is still only theirs: the add-on sends every Message-ID of the
	# open thread, and a colleague may have logged the earlier messages.
	seen.clear()
	env.frappe.get_roles = lambda user=None: ["System Manager"]
	env.capture.undo("test-admin@sapphirefountains.com", ["m2@acme.example"])
	assert seen["captured_by"] == "test-admin@sapphirefountains.com"
	seen.clear()
	env.capture.move_one = lambda *a, **k: None
	env.capture.move("test-admin@sapphirefountains.com", ["m2@acme.example"], None)
	assert seen["captured_by"] == "test-admin@sapphirefountains.com"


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
	env.capture.on_communication_before_validate(doc)
	assert "email_capture_kept_links" not in doc.flags
	env.capture.on_communication_validate(doc)
	# Through Frappe's add_link, so each link carries its record's title like any other.
	assert [(link.link_doctype, link.link_name, link.link_title) for link in doc.timeline_links] == [
		("Customer", "ACME", "title of ACME"),
		("Contact", "CONT-1", "title of CONT-1"),
	]


def test_a_later_save_keeps_hand_added_links_and_drops_frappes(env):
	env.frappe.db.exists = lambda doctype, filters: True
	env.frappe.db.sql = lambda *a, **k: pytest.fail("links come from the form, not the table")
	doc = _comm([])
	doc.set(
		"timeline_links",
		[
			_Dict(link_doctype="Customer", link_name="ACME", link_title="Acme"),
			_Dict(link_doctype="Project", link_name="PRJ-00001", link_title="Fountain"),
			# Added by hand on the Communication form.
			_Dict(link_doctype="Issue", link_name="ISS-0001", link_title="Pump noise"),
		],
	)
	env.capture.on_communication_before_validate(doc)
	# Frappe's own validate then links every Contact whose address matches, staff included.
	doc.timeline_links.append(_Dict(link_doctype="Contact", link_name="Staff Contact", link_title="Staff"))
	env.capture.on_communication_validate(doc)
	assert [(link.link_doctype, link.link_name, link.link_title) for link in doc.timeline_links] == [
		("Customer", "ACME", "Acme"),
		("Project", "PRJ-00001", "Fountain"),
		("Issue", "ISS-0001", "Pump noise"),
	]


def test_validate_leaves_every_other_email_alone(env):
	env.frappe.db.exists = lambda doctype, filters: False
	env.frappe.db.sql = lambda *a, **k: pytest.fail("read links of an email that is not captured")
	doc = _comm([])
	links = [_Dict(link_doctype="Contact", link_name="CONT-9")]
	doc.set("timeline_links", links)
	env.capture.on_communication_before_validate(doc)
	env.capture.on_communication_validate(doc)
	assert doc.timeline_links is links
	sms = _comm([], communication_medium="SMS")
	sms.set("timeline_links", links)
	env.capture.on_communication_before_validate(sms)
	env.capture.on_communication_validate(sms)
	assert sms.timeline_links is links


def test_deleting_a_captured_communication_deletes_its_row(env):
	deleted = []
	env.frappe.db.delete = lambda doctype, filters: deleted.append((doctype, filters))
	env.capture.on_communication_trash(_comm([]))
	assert deleted == [("Captured Email", {"communication": "COMM-1"})]
	deleted.clear()
	env.capture.on_communication_trash(_comm([], communication_medium="Phone"))
	env.frappe.db.table_exists = lambda *a, **k: False
	env.capture.on_communication_trash(_comm([]))
	assert deleted == []


def test_a_captured_row_never_blocks_a_delete():
	names = []
	for node in ast.parse(HOOKS.read_text(encoding="utf-8")).body:
		target = None
		if isinstance(node, ast.Assign) and len(node.targets) == 1:
			target = node.targets[0]
		elif isinstance(node, ast.AugAssign):
			target = node.target
		if isinstance(target, ast.Name) and target.id == "ignore_links_on_delete":
			names.extend(ast.literal_eval(node.value))
	assert "Captured Email" in names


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


def test_the_endpoint_never_shows_a_validation_message_or_a_traceback(env, monkeypatch):
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	order = []
	env.frappe.db.rollback = lambda *a, **k: order.append("rollback")
	env.frappe.log_error = lambda *a, **k: order.append(k.get("title"))

	def leak(*a, **k):
		raise env.frappe.ValidationError("Opportunity CRM-OPP-9 of GLOBEX is closed")

	monkeypatch.setattr(env.capture, "log_thread", leak)
	out = env.api.addon("log", "tok", {})
	assert out["ok"] is False and out["error"] == "invalid"
	assert "GLOBEX" not in out["message"] and "CRM-OPP-9" not in out["message"]
	# Logged after the rollback, so the Error Log itself is kept.
	assert order == ["rollback", "Email capture: refused by a validation"]

	def crash(*a, **k):
		raise AttributeError("'list' object has no attribute 'get'")

	order.clear()
	monkeypatch.setattr(env.capture, "log_thread", crash)
	out = env.api.addon("log", "tok", {})
	assert out["ok"] is False and out["error"] == "failed" and "attribute" not in out["message"]
	assert order == ["rollback", "Email capture: the add-on's request failed"]


def test_the_error_log_never_gets_the_requests_email_text(env, monkeypatch):
	"""frappe's log_error, given no message, logs get_traceback(with_context=True): every frame's
	variables in developer mode (16.63.2), and this request's are the emails themselves."""
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	asked, logged = [], []
	env.frappe.get_traceback = lambda with_context=False: (
		asked.append(with_context) or "Traceback: AttributeError"
	)
	env.frappe.log_error = lambda *a, **k: logged.append(k)

	def crash(*a, **k):
		raise AttributeError("'list' object has no attribute 'get'")

	monkeypatch.setattr(env.capture, "log_thread", crash)
	env.api.addon("log", "tok", {"messages": [{"subject": "Payroll", "body_text": "salary details"}]})
	assert asked == [False], "the traceback is asked for without its frames' variables"
	assert logged == [
		{"title": "Email capture: the add-on's request failed", "message": "Traceback: AttributeError"}
	]
	# A message, given, is what log_error stores; without one it would fetch the traceback itself.
	env.frappe.get_traceback = lambda with_context=False: ""
	logged.clear()
	env.api.addon("log", "tok", {})
	assert logged[0]["message"] == "Email capture: the add-on's request failed"


def test_a_message_that_fails_to_land_logs_no_email_text(env, world, monkeypatch):
	"""The likelier failure than a refused request, and in the hourly check it runs unattended: an
	email that raises while landing. Its frames hold ``m`` and ``messages``, the emails themselves."""
	asked, logged = [], []
	env.frappe.get_traceback = lambda with_context=False: asked.append(with_context) or "Traceback: KeyError"
	env.frappe.log_error = lambda *a, **k: logged.append(k)

	def crash(*a, **k):
		raise KeyError("subject")

	monkeypatch.setattr(env.capture, "_land_message", crash)
	out = env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread()[1:], "ACME")
	assert out["results"][0]["state"] == "error"
	assert asked == [False], "the traceback is asked for without its frames' variables"
	assert logged == [
		{"title": "Email capture: a message could not be logged", "message": "Traceback: KeyError"}
	]
	# And the disabled-user hook, which holds the User.
	asked.clear()
	logged.clear()
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: crash())
	env.capture.on_user_update(_Dict(name=STAFF, enabled=0))
	assert asked == [False] and logged[0]["message"] == "Traceback: KeyError"


def test_every_error_log_of_email_capture_goes_through_log_failure():
	"""A ``log_error`` with no message logs every frame's variables in developer mode, and on the
	capture path they are emails. So no capture file calls it but ``log_failure``."""
	files = [
		API_PY,
		APP / "crm_enhancements" / "email_capture.py",
		APP / "crm_enhancements" / "email_capture_rules.py",
	]
	files += sorted(
		path
		for name in (
			"captured_email",
			"email_capture_settings",
			"email_capture_user",
			"watched_email_thread",
			"withdrawn_email",
		)
		for path in (APP / "crm_enhancements" / "doctype" / name).glob("*.py")
	)
	assert len(files) > 5
	callers = []
	for path in files:
		tree = ast.parse(path.read_text(encoding="utf-8"))
		for fn in ast.walk(tree):
			if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
				continue
			for node in ast.walk(fn):
				if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "log_error":
					callers.append((path.name, fn.name))
	assert callers == [("email_capture.py", "log_failure")]
	body = (APP / "crm_enhancements" / "email_capture.py").read_text(encoding="utf-8")
	assert "frappe.log_error(title=title, message=frappe.get_traceback(with_context=False) or title)" in body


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
	module = "erpnext_enhancements.crm_enhancements.email_capture."
	assert f'"before_validate": "{module}on_communication_before_validate"' in text
	assert f'"validate": "{module}on_communication_validate"' in text
	assert f'"on_trash": "{module}on_communication_trash"' in text
	assert "erpnext_enhancements.api.communication.after_insert_communication" in text
	assert "erpnext_enhancements.accounting_intake.channels.email_from_communication" in text


def test_the_add_on_asks_only_for_the_open_thread():
	manifest = json.loads((ADDON / "appsscript.json").read_text(encoding="utf-8"))
	assert sorted(manifest["oauthScopes"]) == sorted(
		[
			"https://www.googleapis.com/auth/gmail.addons.execute",
			"https://www.googleapis.com/auth/gmail.addons.current.message.readonly",
			# v1.924.0, Email Templates: the compose window's recipients, and writing into a draft.
			"https://www.googleapis.com/auth/gmail.addons.current.message.metadata",
			"https://www.googleapis.com/auth/gmail.addons.current.action.compose",
			"https://www.googleapis.com/auth/script.external_request",
			"https://www.googleapis.com/auth/userinfo.email",
			"openid",
			# v1.929.0, the hourly check of kept-logged threads: read a thread with Gmail closed, and
			# keep the one trigger that does it. Google-side gmail.readonly reads the whole mailbox;
			# the code reads only threads on the person's own list (pinned below).
			"https://www.googleapis.com/auth/gmail.readonly",
			"https://www.googleapis.com/auth/script.scriptapp",
		]
	)
	assert manifest["dependencies"] == {
		"enabledAdvancedServices": [{"userSymbol": "Gmail", "serviceId": "gmail", "version": "v1"}]
	}
	assert manifest["urlFetchWhitelist"] == [
		"https://erp.sapphirefountains.com/",
		"https://beta.erp.sapphirefountains.com/",
	]
	gmail = manifest["addOns"]["gmail"]
	assert gmail["contextualTriggers"][0]["onTriggerFunction"] == "onGmailMessageOpen"
	# The compose window shares the draft's recipients and nothing else: never its body (ALL would).
	assert gmail["composeTrigger"]["draftAccess"] == "METADATA"
	assert gmail["composeTrigger"]["selectActions"] == [
		{"text": "Insert a template", "runFunction": "onComposeTemplates"}
	]
	# No scope that could send, change or delete mail.
	for scope in manifest["oauthScopes"]:
		assert "gmail.send" not in scope and "gmail.modify" not in scope and "mail.google.com" not in scope
		assert "gmail.compose" not in scope and "gmail.insert" not in scope and "gmail.labels" not in scope


def test_the_add_on_holds_no_secret_and_sends_the_token_in_the_body():
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	# Absence checks read the code without its comments, which explain these very words.
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	assert "ScriptApp.getIdentityToken()" in bare
	assert "id_token: token" in bare
	# No request carries a header. (The hourly check reads a Gmail message's own ``payload.headers``,
	# v1.929.0, so the word alone is no longer the test: a ``headers:`` option on a fetch would be.)
	assert "Authorization" not in bare and not re.search(r"\bheaders\s*:", bare)
	assert not re.search(r"api[_-]?(key|secret)|password|client_secret|\bsid\b", bare, re.IGNORECASE)
	assert "erpnext_enhancements.api.email_capture.addon" in code
	# ERPNext answers with Message-IDs as it stores them; the add-on must key its messages the same way.
	assert "message_id: cleanId_(" in bare
	# A person a System Manager turned off is told so, and offered no button that would be refused.
	assert bare.count("r.can_opt_in !== false") == 2 and "r.can_opt_in === false" in bare
	assert "TURNED_OFF" in bare
	for name in [
		"onHomepage",
		"onGmailMessageOpen",
		"onComposeTemplates",
		"onLog",
		"onUndoThread",
		"onUndoOne",
		"onMove",
		"onOptIn",
		"onTemplatesForThread",
		"onTemplatesPickAccount",
		"onDraftReply",
		"onDraftReplyAll",
		"onInsertTemplate",
		"onFindRecords",
	]:
		assert f"function {name}(" in code


def test_the_add_on_never_sends_an_email():
	"""Templates go into a draft the person is writing; the person sends it from Gmail, or does not."""
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	assert "sendEmail" not in bare and ".send(" not in bare and "MailApp" not in bare.replace("GmailApp", "")
	# A reply draft is made only by a compose action, which Gmail opens for the person to edit.
	assert bare.count("ComposedEmailType.REPLY_AS_DRAFT") == 1
	assert "createDraftReply(" in bare and "createDraftReplyAll(" in bare
	assert "setGmailDraft(draft)" in bare
	# Insert puts the text at the cursor of the open draft; it never replaces what is already written.
	assert "UpdateDraftBodyType.IN_PLACE_INSERT" in bare
	assert "UpdateDraftBodyType.INSERT_AT_START" not in bare and "INSERT_AT_END" not in bare
	# Templates log nothing, so every thread card offers them, the opt-in card included.
	assert bare.count("templateSection_(") == 6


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
	# v1.929.0: off until the hourly check is proven on TEST. A site with no row for it reads 0 too.
	assert fields["watch_hourly"]["fieldtype"] == "Check" and fields["watch_hourly"]["default"] == "0"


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
	user_fields = {f["fieldname"]: f for f in _doctype("email_capture_user")["fields"]}
	assert (
		user_fields["turned_off_by"]["fieldtype"] == "Link"
		and user_fields["turned_off_by"]["options"] == "User"
	)
	assert user_fields["turned_off_on"]["read_only"] == 1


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


# ------------------------------------------------------------------------ templates in Gmail

TEMPLATE_ROWS = [
	{"name": "Sales - Thanks for reaching out", "reference_doctype": None, "use_html": 0},
	{"name": "Sales - Your quote", "reference_doctype": "Quotation", "use_html": 0},
	{"name": "Billing - Friendly payment reminder", "reference_doctype": "Sales Invoice", "use_html": 0},
	# Never offered: ERPNext's stock templates, and the HTML ones code sends from.
	{"name": "Leave Approval Notification", "reference_doctype": "Leave Application", "use_html": 0},
	{"name": "Purchasing - Supplier return request", "reference_doctype": "Purchase Receipt", "use_html": 1},
]


class _TitleMeta:
	def __init__(self, title_field):
		self.title_field = title_field

	def get_title_field(self):
		return self.title_field


class _Template:
	"""Enough of an Email Template: the read check and frappe's own ``get_formatted_email``."""

	def __init__(self, name, reference_doctype=None, use_html=0, readable=True, calls=None, response=""):
		self.name, self.reference_doctype, self.use_html = name, reference_doctype, use_html
		self.readable, self.calls = readable, calls if calls is not None else []
		self.subject, self.response, self.response_html = "", response, ""

	def get(self, field, default=None):
		return getattr(self, field, default)

	def check_permission(self, ptype="read"):
		self.calls.append(("check_permission", self.name, ptype))
		if not self.readable:
			raise PermissionError_("not permitted")

	def get_formatted_email(self, context):
		self.calls.append(("render", self.name, dict(context)))
		who = context.get("customer_name") or context.get("first_name") or "there"
		return {
			"subject": f"About {context.get('name') or 'your fountain'}",
			"message": f'<div class="ql-editor read-mode"><p>Hi {who},</p><ul><li>One &amp; two</li></ul><p>Thanks,</p></div>',
		}


class _Row:
	"""A child row: its fields are attributes, as on a Document."""

	def __init__(self, **values):
		self.__dict__.update(values)


class _Record:
	"""Enough of a Document for a merge, with its fields as attributes as on a Document.
	``apply_fieldlevel_read_permissions`` deletes the hidden ones from the record and its child rows, as
	frappe's does for the session's roles, and ``as_dict`` reads a deleted money field back as 0.0, as
	frappe's ``get_valid_dict`` does for every float-like field."""

	MONEY = ("grand_total", "rate")

	def __init__(self, doctype, name, hidden, calls):
		self.doctype, self.name = doctype, name
		self.customer_name, self.grand_total = "Acme Water", "permlevel-total"
		self.items = [_Row(item_name="Pump", rate="permlevel-rate")]
		self._hidden, self._calls = hidden, calls
		self.meta = types.SimpleNamespace(
			get_table_fields=lambda include_computed=False: [types.SimpleNamespace(fieldname="items")]
		)

	def get(self, fieldname, default=None):
		return self.__dict__.get(fieldname, default)

	def apply_fieldlevel_read_permissions(self):
		self._calls.append("filter")
		for doc in [self, *self.items]:
			for fieldname in self._hidden:
				doc.__dict__.pop(fieldname, None)

	def as_dict(self):
		self._calls.append("as_dict")

		def valid(doc, fields):
			return _Dict({f: doc.__dict__.get(f, 0.0 if f in self.MONEY else None) for f in fields})

		out = valid(self, ("name", "customer_name", "grand_total"))
		out.update(
			doctype=self.doctype, items=[valid(r, ("item_name", "rate")) for r in self.get("items") or []]
		)
		return out


@pytest.fixture()
def templates_world(env, world, monkeypatch):
	"""``world`` (BUYER is CONT-1 at ACME) plus the template library and ACME's records."""
	t = importlib.import_module("erpnext_enhancements.crm_enhancements.addon_templates")
	world.templates = list(TEMPLATE_ROWS)
	world.records = {
		"Quotation": [
			{"name": "SAL-QTN-0001", "title": "Fountain"},
			{"name": "SAL-QTN-0002", "title": "SAL-QTN-0002"},
		],
		"Sales Invoice": [],
	}
	world.list_calls = []
	world.loaded = []
	world.template_calls = []
	world.unreadable_templates = set()
	world.hidden = set()
	world.record_calls = []

	def get_list(doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		world.list_calls.append((doctype, filters, tuple(fields or ())))
		if doctype == "Email Template":
			return [_Dict(r) for r in world.templates if r["name"] not in world.unreadable_templates]
		assert filters == t.ACCOUNT_FILTERS[doctype]("ACME")
		return [_Dict(r) for r in world.records.get(doctype, [])][:limit_page_length]

	def get_doc(doctype, name=None, *a, **k):
		if isinstance(doctype, dict):
			return FakeDoc(doctype, world.log)
		if doctype == "Email Template":
			row = next(r for r in world.templates if r["name"] == name)
			return _Template(
				row["name"],
				row["reference_doctype"],
				row["use_html"],
				readable=name not in world.unreadable_templates,
				calls=world.template_calls,
				response=row.get("response", ""),
			)
		world.loaded.append((doctype, name))
		return _Record(doctype, name, world.hidden, world.record_calls)

	env.frappe.get_list = get_list
	env.frappe.get_doc = get_doc
	env.frappe.get_meta = lambda doctype: _TitleMeta("title")
	env.frappe.db.exists = lambda doctype, name=None, *a, **k: (
		doctype == "DocType"
		or (doctype == "Email Template" and any(r["name"] == name for r in world.templates))
	)
	monkeypatch.setattr(env.capture, "is_opted_in", lambda user: pytest.fail("templates asked about opt-in"))
	monkeypatch.setattr(
		env.capture, "accounts_of_contacts", lambda contacts: {c: ["ACME"] for c in contacts if c == "CONT-1"}
	)
	world.t = t
	return world


def _values(out):
	return [c["value"] for c in out["choices"]]


@pytest.mark.parametrize(
	"row, shown",
	[
		({"name": "Sales - Your quote", "use_html": 0}, True),
		({"name": "PM - Before we arrive", "use_html": None}, True),
		({"name": "Sales - Your quote", "use_html": 1}, False),
		({"name": "Leave Approval Notification", "use_html": 0}, False),
		({"name": "sales - lower case team", "use_html": 0}, False),
		({"name": "Sales-No spaces", "use_html": 0}, False),
		({"name": "Sales - a::b", "use_html": 0}, False),
		({"name": "", "use_html": 0}, False),
	],
)
def test_only_team_named_plain_templates_are_offered_in_gmail(env, row, shown):
	t = importlib.import_module("erpnext_enhancements.crm_enhancements.addon_templates")
	assert t.offered(row) is shown


def test_templates_are_offered_once_per_readable_record(env, templates_world):
	out = templates_world.t.templates(STAFF, _settings_cfg(env), messages=_thread())
	assert out["ok"] is True
	assert out["account"] == {"name": "ACME", "title": "ACME"}
	assert _values(out) == [
		# No DocType: the thread's Contact, then the Account.
		"Sales - Thanks for reaching out::Contact::CONT-1",
		"Sales - Thanks for reaching out::Customer::ACME",
		"Sales - Your quote::Quotation::SAL-QTN-0001",
		"Sales - Your quote::Quotation::SAL-QTN-0002",
	]
	labels = [c["label"] for c in out["choices"]]
	assert labels[2] == "Sales - Your quote · SAL-QTN-0001: Fountain"
	assert labels[3] == "Sales - Your quote · SAL-QTN-0002"
	# ACME has no unpaid invoice, so the reminder is named as absent rather than silently missing.
	assert out["missing"] == ["Billing - Friendly payment reminder"]
	# Records are read through get_list, which applies the person's permissions, and only once per DocType.
	asked = [c[0] for c in templates_world.list_calls]
	assert asked.count("Quotation") == 1 and asked.count("Sales Invoice") == 1
	assert "Leave Application" not in asked and "Purchase Receipt" not in asked


def test_templates_never_offer_an_account_or_contact_the_person_cannot_read(env, templates_world):
	templates_world.denied = {("Customer", "ACME")}
	out = templates_world.t.templates(STAFF, _settings_cfg(env), messages=_thread())
	assert out["account"] is None and out["account_choices"] == []
	assert _values(out) == ["Sales - Thanks for reaching out::Contact::CONT-1"]
	assert sorted(out["missing"]) == ["Billing - Friendly payment reminder", "Sales - Your quote"]
	assert not [c for c in templates_world.list_calls if c[0] != "Email Template"]

	templates_world.denied = {("Contact", "CONT-1")}
	out = templates_world.t.templates(STAFF, _settings_cfg(env), messages=_thread())
	assert "Sales - Thanks for reaching out::Contact::CONT-1" not in _values(out)

	templates_world.denied = {("Customer", "SECRET")}
	with pytest.raises(env.capture.CaptureRefused) as caught:
		templates_world.t.templates(STAFF, _settings_cfg(env), messages=_thread(), account="SECRET")
	assert caught.value.reason == "permission"


def test_a_doctype_the_person_cannot_read_offers_nothing(env, templates_world):
	env.frappe.has_permission = lambda doctype, *a, **k: doctype != "Quotation"
	out = templates_world.t.templates(STAFF, _settings_cfg(env), messages=_thread())
	assert not [v for v in _values(out) if "::Quotation::" in v]
	assert "Sales - Your quote" in out["missing"]
	assert "Quotation" not in [c[0] for c in templates_world.list_calls]


def test_templates_read_a_drafts_recipients_and_skip_staff(env, templates_world):
	out = templates_world.t.templates(STAFF, _settings_cfg(env), recipients=[STAFF, f"Pat <{BUYER}>"])
	assert out["account"]["name"] == "ACME"
	# Nobody outside: a template with no DocType still works, greeting "there", and nothing else is offered.
	out = templates_world.t.templates(STAFF, _settings_cfg(env), recipients=[STAFF])
	assert out["account"] is None
	assert _values(out) == ["Sales - Thanks for reaching out::::"]
	for bad in ["not json", {"a": 1}, 7]:
		with pytest.raises(env.capture.CaptureRefused) as caught:
			templates_world.t.templates(STAFF, _settings_cfg(env), recipients=bad)
		assert caught.value.reason == "bad_request"
	with pytest.raises(env.capture.CaptureRefused):
		templates_world.t.templates(STAFF, _settings_cfg(env))


def test_render_template_checks_everything_before_loading_the_record(env, templates_world):
	t = templates_world.t

	def refused(choice):
		with pytest.raises((env.capture.CaptureRefused, PermissionError_)) as caught:
			t.render_template(STAFF, choice=choice)
		return getattr(caught.value, "reason", "permission")

	assert refused("no separators") == "bad_request"
	assert refused("Sales - Gone::Quotation::SAL-QTN-0001") == "not_found"
	assert refused("Leave Approval Notification::Leave Application::HR-LAP-1") == "bad_request"
	assert refused("Purchasing - Supplier return request::Purchase Receipt::PR-1") == "bad_request"
	# The record must be of the template's DocType, or a Contact or Account for one with none.
	assert refused("Sales - Your quote::Project::PRJ-00001") == "bad_request"
	assert refused("Sales - Thanks for reaching out::Project::PRJ-00001") == "bad_request"
	# A template written for a record cannot be rendered without one.
	assert refused("Sales - Your quote::::") == "bad_request"
	templates_world.denied = {("Quotation", "SAL-QTN-0009")}
	assert refused("Sales - Your quote::Quotation::SAL-QTN-0009") == "permission"
	templates_world.unreadable_templates = {"Sales - Your quote"}
	templates_world.templates = list(TEMPLATE_ROWS)
	assert refused("Sales - Your quote::Quotation::SAL-QTN-0001") == "permission"
	assert templates_world.loaded == []
	assert not [c for c in templates_world.template_calls if c[0] == "render"]


def test_render_template_renders_as_frappe_does_and_adds_plain_text(env, templates_world):
	out = templates_world.t.render_template(STAFF, choice="Sales - Your quote::Quotation::SAL-QTN-0001")
	assert out["ok"] is True
	assert out["subject"] == "About SAL-QTN-0001"
	assert out["html"].startswith('<div class="ql-editor read-mode"><p>Hi Acme Water,</p>')
	assert out["text"] == "Hi Acme Water,\n\n- One & two\n\nThanks,"
	assert templates_world.loaded == [("Quotation", "SAL-QTN-0001")]
	render = next(c for c in templates_world.template_calls if c[0] == "render")
	assert render[2]["doctype"] == "Quotation" and render[2]["name"] == "SAL-QTN-0001"
	assert ("check_permission", "Sales - Your quote", "read") in templates_world.template_calls

	out = templates_world.t.render_template(STAFF, choice="Sales - Thanks for reaching out::::")
	assert out["subject"] == "About your fountain" and "Hi there," in out["text"]
	assert templates_world.loaded == [("Quotation", "SAL-QTN-0001")]
	# Nothing is written.
	assert not [e for e in templates_world.log if e[0] in ("insert", "save", "db_set")]


def test_render_template_drops_fields_the_person_cannot_read(env, templates_world):
	# Field-level permissions apply to a merge as they do on the form: a Project's money totals sit at
	# permlevel 3 on purpose, and a template that names one must not carry it into a draft.
	choice = "Sales - Your quote::Quotation::SAL-QTN-0001"
	templates_world.hidden = {"grand_total", "rate"}
	templates_world.t.render_template(STAFF, choice=choice)
	context = next(c for c in templates_world.template_calls if c[0] == "render")[2]
	assert "permlevel-" not in repr(context)
	# Blank, not frappe's 0.0 (which a template would print as the figure) and not missing (which
	# frappe's DebugUndefined would print back as the placeholder).
	assert context["grand_total"] == "" and context["items"][0]["rate"] == ""
	assert context["customer_name"] == "Acme Water" and context["items"][0]["item_name"] == "Pump"
	# The filter runs on the record before it becomes the context, never after.
	assert templates_world.record_calls == ["filter", "as_dict"]

	# Nothing hidden: the same values do reach the template, so the check above is not passing by the
	# accident of a fixture that never had them.
	templates_world.hidden.clear()
	templates_world.template_calls.clear()
	templates_world.t.render_template(STAFF, choice=choice)
	context = next(c for c in templates_world.template_calls if c[0] == "render")[2]
	assert context["grand_total"] == "permlevel-total" and context["items"][0]["rate"] == "permlevel-rate"


def test_render_template_sets_the_sign_off_for_that_render_only(env, templates_world, monkeypatch):
	# frappe.flags lasts the whole request, so a sign-off left behind would sign the next render too.
	seen = []

	def render(self, context):
		seen.append(env.frappe.flags.get("ee_sign_off"))
		if context.get("boom"):
			raise RuntimeError("render failed")
		return {"subject": "s", "message": "<p>x</p>"}

	monkeypatch.setattr(_Template, "get_formatted_email", render)
	choice = "Sales - Thanks for reaching out::::"
	for asked, expected in (("name", "name"), ("full", "full"), ("anything", None), (None, None)):
		templates_world.t.render_template(STAFF, choice=choice, sign_off=asked)
		assert seen[-1] == expected and env.frappe.flags.get("ee_sign_off") is None
	monkeypatch.setattr(templates_world.t, "merge_fields", lambda record: {"boom": 1})
	with pytest.raises(RuntimeError):
		templates_world.t.render_template(
			STAFF, choice="Sales - Your quote::Quotation::SAL-QTN-0001", sign_off="name"
		)
	assert env.frappe.flags.get("ee_sign_off") is None, "a failed render left the sign-off set"


def test_render_template_says_whether_the_template_signs(env, templates_world):
	# A personal template calls ee_sign_off(), so the add-on's tick matters for it and is worth
	# remembering; a team template does not, so the answer says so and the tick is left alone.
	t = templates_world.t
	answer = t.render_template(STAFF, choice="Sales - Thanks for reaching out::::", sign_off="name")
	assert answer["ok"] and answer["signs"] is False
	templates_world.templates.append(
		{
			"name": "Personal - After our visit or call",
			"reference_doctype": None,
			"use_html": 0,
			"response": "<p>Talk soon,<br>{{ ee_sign_off() }}</p>",
		}
	)
	answer = t.render_template(STAFF, choice="Personal - After our visit or call::::", sign_off="name")
	assert answer["ok"] and answer["signs"] is True


def test_the_add_on_asks_for_a_full_sign_off_on_a_reply_and_the_ticked_one_on_insert(env, monkeypatch):
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	reply = bare.split("function draftReply_(", 1)[1].split("\nfunction ", 1)[0]
	insert = bare.split("function onInsertTemplate(", 1)[1].split("\nfunction ", 1)[0]
	assert 'sign_off: "full"' in reply
	assert 'input_(e, "full_sign_off") === "1" ? "full" : "name"' in insert and "sign_off: signOff" in insert
	assert '.setFieldName("full_sign_off")' in bare and 'rememberedSignOff_() === "full"' in bare
	# The tick is remembered only from a template that signs, and only after a render that worked: a
	# team template ignores it, so inserting one must not overwrite the person's choice.
	assert "if (r.signs) rememberSignOff_(signOff);" in insert
	assert insert.index("call_(") < insert.index("rememberSignOff_(")
	assert insert.count("rememberSignOff_(") == 1 and reply.count("rememberSignOff_(") == 0
	# The endpoint hands it on.
	asked = []
	monkeypatch.setattr(
		env.api.addon_templates, "render_template", lambda user, **k: asked.append(k) or {"ok": True}
	)
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	env.api.addon("render_template", "tok", {"choice": "x", "sign_off": "name"})
	assert asked == [{"choice": "x", "sign_off": "name"}]


def test_plain_text_of_a_template_keeps_its_paragraphs_and_list(env):
	t = importlib.import_module("erpnext_enhancements.crm_enhancements.addon_templates")
	html = (
		'<div class="ql-editor read-mode"><p>Hi Pat,</p><p>We will:</p><ul><li>arrive at 8</li>'
		"<li>park by &quot;the gate&quot;</li></ul><p>Line one<br>line two</p><p></p><p>Thanks,</p></div>"
	)
	assert t.plain_text(html) == (
		'Hi Pat,\n\nWe will:\n\n- arrive at 8\n- park by "the gate"\n\nLine one\nline two\n\nThanks,'
	)
	assert t.plain_text("") == "" and t.plain_text(None) == ""


def test_the_endpoint_routes_templates_without_asking_about_opt_in(env, templates_world, monkeypatch):
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	out = env.api.addon("templates", "tok", {"messages": _thread()})
	assert out["ok"] is True and out["account"]["name"] == "ACME"
	assert env.frappe.session.user == STAFF
	out = env.api.addon("render_template", "tok", {"choice": "Sales - Your quote::Quotation::SAL-QTN-0001"})
	assert out["ok"] is True and out["subject"] == "About SAL-QTN-0001"
	# A refusal comes back in the add-on's one shape, its message naming nothing the person cannot open.
	templates_world.denied = {("Quotation", "SAL-QTN-0009")}
	out = env.api.addon("render_template", "tok", {"choice": "Sales - Your quote::Quotation::SAL-QTN-0009"})
	assert out == {"ok": False, "error": "permission", "message": "You cannot open that record."}
	templates_world.unreadable_templates = {"Sales - Your quote"}
	out = env.api.addon("render_template", "tok", {"choice": "Sales - Your quote::Quotation::SAL-QTN-0001"})
	assert out["ok"] is False and out["error"] == "permission"
	assert env.api.addon("templates", "tok", {})["error"] == "bad_request"


# ------------------------------------------------------------------- the record picker (v1.927.0)
#
# Once an Account is set, the add-on lists that Account's Opportunities, Projects, Service jobs or
# Events, open first, closed on request, with a search. Pinned: the kinds follow the Project Type,
# not the number's prefix; a Project made from one of the Account's Opportunities is the Account's;
# the list is read with get_list as the person and each listed record checked again; nothing is
# read for an Account the person cannot open; the size is capped; Log still refuses a record of
# another Account; a closed proposal comes back with its title.


@pytest.mark.parametrize(
	"doctype, project_type, kind",
	[
		("Opportunity", None, "opportunity"),
		("Project", "Service", "service"),
		("Project", " Events ", "event"),
		("Project", "Build", "project"),
		("Project", None, "project"),
		("Customer", None, None),
	],
)
def test_record_kinds_follow_the_project_type(rules, doctype, project_type, kind):
	assert rules.record_kind(doctype, project_type) == kind


def test_the_search_is_tidied_and_capped(rules):
	assert rules.clean_search("  Lobby   FOUNTAIN ") == "lobby fountain"
	assert rules.clean_search(None) == ""
	assert len(rules.clean_search("x" * 500)) == rules.SEARCH_LIMIT


def _rec(doctype, name, status, title="", modified="2026-01-01", **extra):
	return dict(doctype=doctype, name=name, status=status, title=title or name, modified=modified, **extra)


def test_picker_lists_open_first_and_closed_only_when_asked(rules):
	records = [
		_rec("Opportunity", "CRM-OPP-2026-00001", "Lost", "Old lobby", "2026-12-01"),
		_rec("Opportunity", "CRM-OPP-2026-00002", "On Hold", "Lobby fountain", "2026-06-01"),
		_rec("Project", "SRV-00101", "Active", "Spring start-up", "2026-11-01", project_type="Service"),
		_rec("Project", "PRJ-00020", "Completed", "Plaza", "2026-12-10", project_type="Build"),
		_rec("Project", "PRJ-00030", "Active", "Wall", "2026-02-01", project_type=None),
		_rec("Project", "EVT-00001", "Completed", "Gala", "2026-03-01", project_type="Events"),
	]
	out = rules.picker_listing(records, "all")
	assert [r["name"] for r in out["items"]] == ["SRV-00101", "CRM-OPP-2026-00002", "PRJ-00030"]
	assert (out["open_count"], out["closed_count"], out["more"]) == (3, 3, False)
	out = rules.picker_listing(records, "all", include_closed=True)
	# Open ones first (newest first), then closed ones (newest first).
	assert [r["name"] for r in out["items"]][3:] == ["PRJ-00020", "CRM-OPP-2026-00001", "EVT-00001"]
	assert [r["name"] for r in rules.picker_listing(records, "project", include_closed=True)["items"]] == [
		"PRJ-00030",
		"PRJ-00020",
	]
	assert [r["name"] for r in rules.picker_listing(records, "service")["items"]] == ["SRV-00101"]
	assert rules.picker_listing(records, "event")["items"] == []
	assert rules.picker_listing(records, "event")["closed_count"] == 1
	out = rules.picker_listing(records, "opportunity", "lobby", include_closed=True)
	assert [r["name"] for r in out["items"]] == ["CRM-OPP-2026-00002", "CRM-OPP-2026-00001"]


def test_picker_search_reads_number_title_former_number_and_opportunity(rules):
	records = [
		_rec("Project", "SRV-00566", "Active", "Courtyard", project_type="Service", former_name="PRJ-00566"),
		_rec("Project", "PRJ-00030", "Active", "Wall", via="CRM-OPP-2026-00007"),
	]
	find = lambda q: [r["name"] for r in rules.picker_listing(records, "all", rules.clean_search(q))["items"]]  # noqa: E731
	assert find("prj-00566") == ["SRV-00566"]
	assert find("courtyard") == ["SRV-00566"]
	assert find("opp-2026-00007") == ["PRJ-00030"]
	# Every word must be there, in any order; a LIKE wildcard is just a character.
	assert find("wall prj") == ["PRJ-00030"]
	assert find("wall courtyard") == []
	assert find("%") == []


def test_picker_caps_a_page_and_says_there_are_more(rules):
	records = [
		_rec("Opportunity", f"CRM-OPP-2026-{i:05d}", "Qualification", modified=f"2026-01-{i:02d}")
		for i in range(1, 31)
	]
	out = rules.picker_listing(records, "opportunity", limit=25)
	assert len(out["items"]) == 25 and out["more"] is True and out["open_count"] == 30
	assert out["items"][0]["name"] == "CRM-OPP-2026-00030"


class _Rows:
	"""``frappe.get_all`` / ``get_list`` over a little table of rows, recording each call."""

	def __init__(self, tables):
		self.tables = tables
		self.calls = []

	@staticmethod
	def _match(row, filters):
		for key, want in (filters or {}).items():
			have = row.get(key)
			if isinstance(want, list):
				op, value = want
				if op == "in" and have not in value:
					return False
				if op == "not in" and have in value:
					return False
			elif have != want:
				return False
		return True

	def query(self, kind):
		def run(
			doctype, filters=None, fields=None, pluck=None, limit=None, limit_page_length=None, order_by=None
		):
			self.calls.append((kind, doctype, filters, limit or limit_page_length))
			rows = [_Dict(r) for r in self.tables.get(doctype, []) if self._match(r, filters)]
			if pluck:
				return [r.get(pluck) for r in rows]
			return rows

		return run


@pytest.fixture()
def picker(env, monkeypatch):
	"""ACME has an open and a closed Opportunity, a Project of its own, a Service job, and a Project
	billed to a contractor (GLOBEX) that was made from one of ACME's Opportunities."""
	tables = {
		"Opportunity": [
			{
				"name": "CRM-OPP-2026-00001",
				"opportunity_from": "Customer",
				"party_name": "ACME",
				"status": "Qualification",
				"title": "Lobby",
				"modified": "2026-12-01",
				"custom_created_project": None,
			},
			{
				"name": "CRM-OPP-2026-00002",
				"opportunity_from": "Customer",
				"party_name": "ACME",
				"status": "Closed Won",
				"title": "Plaza",
				"modified": "2026-05-01",
				"custom_created_project": "PRJ-00040",
			},
			{
				"name": "CRM-OPP-2026-00009",
				"opportunity_from": "Customer",
				"party_name": "GLOBEX",
				"status": "Qualification",
				"title": "Other",
				"modified": "2026-12-02",
				"custom_created_project": None,
			},
		],
		"Project": [
			{
				"name": "PRJ-00010",
				"customer": "ACME",
				"status": "Active",
				"project_name": "Wall",
				"project_type": "Build",
				"modified": "2026-11-01",
				"custom_opportunity": None,
				"custom_former_name": None,
			},
			{
				"name": "SRV-00101",
				"customer": "ACME",
				"status": "Completed",
				"project_name": "Start-up",
				"project_type": "Service",
				"modified": "2026-10-01",
				"custom_opportunity": None,
				"custom_former_name": "PRJ-00101",
			},
			{
				"name": "PRJ-00040",
				"customer": "GLOBEX",
				"status": "Active",
				"project_name": "Plaza",
				"project_type": "Build",
				"modified": "2026-09-01",
				"custom_opportunity": "CRM-OPP-2026-00002",
				"custom_former_name": None,
			},
			{
				"name": "PRJ-00050",
				"customer": "GLOBEX",
				"status": "Active",
				"project_name": "Theirs",
				"project_type": "Build",
				"modified": "2026-12-05",
				"custom_opportunity": None,
				"custom_former_name": None,
			},
		],
	}
	rows = _Rows(tables)
	env.frappe.get_all = rows.query("get_all")
	env.frappe.get_list = rows.query("get_list")

	def get_value(doctype, name, fields=None, as_dict=False):
		row = next((r for r in tables.get(doctype, []) if r["name"] == name), None)
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		return _Dict({f: row.get(f) for f in fields})

	env.frappe.db.get_value = get_value
	state = types.SimpleNamespace(rows=rows, tables=tables, denied=set(), opted_in=True, no_doctype=set())
	monkeypatch.setattr(env.capture, "is_opted_in", lambda user: state.opted_in)
	monkeypatch.setattr(
		env.capture, "can_read", lambda doctype, name, user: (doctype, name) not in state.denied
	)
	env.frappe.has_permission = lambda doctype, ptype="read", doc=None, user=None: (
		doctype not in state.no_doctype
	)
	return state


def test_a_project_made_from_the_accounts_opportunity_is_the_accounts(env, picker):
	c = env.capture
	assert c.account_projects("ACME") == {
		"PRJ-00010": None,
		"SRV-00101": None,
		"PRJ-00040": "CRM-OPP-2026-00002",
	}
	assert c.target_belongs("Project", "PRJ-00040", "ACME") is True
	assert c.target_belongs("Project", "PRJ-00040", "GLOBEX") is True, "its own customer still owns it"
	assert c.target_belongs("Project", "PRJ-00050", "ACME") is False
	assert c.target_belongs("Opportunity", "CRM-OPP-2026-00009", "ACME") is False
	assert c.target_belongs("Opportunity", "CRM-OPP-2026-00002", "ACME") is True, (
		"closed is still the Account's"
	)
	assert c.target_belongs("Project", "", "ACME") is False
	# The ownership read is capped.
	assert all(call[3] == c.ACCOUNT_RECORD_CAP for call in picker.rows.calls)


def _project(name, customer, opportunity=None):
	return {
		"name": name,
		"customer": customer,
		"status": "Active",
		"project_name": name,
		"project_type": "Build",
		"modified": "2026-08-01",
		"custom_opportunity": opportunity,
		"custom_former_name": None,
	}


def _acme_opportunity(name, project=None):
	return {
		"name": name,
		"opportunity_from": "Customer",
		"party_name": "ACME",
		"status": "Qualification",
		"title": name,
		"modified": "2026-08-01",
		"custom_created_project": project,
	}


def test_a_project_with_its_own_customer_counts_through_an_opportunity_only_when_both_links_agree(
	env, picker
):
	"""Both links are plain editable Link fields. Whoever can write one of ACME's Opportunities must
	not be able to make another Account's Project count as ACME's by pointing a link at it."""
	t = picker.tables
	# ACME's Opportunity names GLOBEX's PRJ-00050, which names no Opportunity back: one side only.
	t["Opportunity"].append(_acme_opportunity("CRM-OPP-2026-00003", "PRJ-00050"))
	# GLOBEX's PRJ-00060 names ACME's Opportunity, which does not name it: one side only.
	t["Project"].append(_project("PRJ-00060", "GLOBEX", "CRM-OPP-2026-00001"))
	# Projects with no customer count through either link.
	t["Project"].append(_project("PRJ-00070", None, "CRM-OPP-2026-00001"))
	t["Opportunity"].append(_acme_opportunity("CRM-OPP-2026-00004", "PRJ-00080"))
	t["Project"].append(_project("PRJ-00080", ""))
	c = env.capture
	assert c.account_projects("ACME") == {
		"PRJ-00010": None,
		"SRV-00101": None,
		"PRJ-00040": "CRM-OPP-2026-00002",
		"PRJ-00070": "CRM-OPP-2026-00001",
		"PRJ-00080": "CRM-OPP-2026-00004",
	}
	for name in ("PRJ-00050", "PRJ-00060"):
		assert c.target_belongs("Project", name, "ACME") is False, name
		assert c.target_belongs("Project", name, "GLOBEX") is True, name
	assert c.target_belongs("Project", "PRJ-00070", "ACME") is True
	# A Project whose customer is the Account counts however its links point.
	t["Project"].append(_project("PRJ-00090", "ACME", "CRM-OPP-2026-00009"))
	assert c.account_projects("ACME")["PRJ-00090"] is None


def test_the_opportunity_a_project_was_reached_through_is_named_only_to_who_may_read_it(env, picker):
	out = env.capture.list_records(STAFF, "ACME", "project", None, False)
	assert {r["name"]: r["via"] for r in out["items"]}["PRJ-00040"] == "CRM-OPP-2026-00002"
	picker.denied.add(("Opportunity", "CRM-OPP-2026-00002"))
	out = env.capture.list_records(STAFF, "ACME", "project", None, False)
	assert {r["name"]: r["via"] for r in out["items"]} == {"PRJ-00010": None, "PRJ-00040": None}
	records = [{"via": "A"}, {"via": "A"}, {"via": None}, {"via": "B"}]
	asked = []
	env.capture.can_read = lambda doctype, name, user: asked.append((doctype, name)) or name == "B"
	assert env.capture._readable_via(records, STAFF) == [
		{"via": None},
		{"via": None},
		{"via": None},
		{"via": "B"},
	]
	assert asked == [("Opportunity", "A"), ("Opportunity", "B")], "each Opportunity checked once"


def test_without_the_opportunity_link_fields_only_the_accounts_own_projects_count(env, picker):
	env.frappe.db.has_column = lambda doctype, column: False
	assert env.capture.account_projects("ACME") == {"PRJ-00010": None, "SRV-00101": None}


def test_the_open_records_include_a_project_reached_through_an_opportunity(env, picker):
	names = {(r["doctype"], r["name"]): r.get("via") for r in env.capture.account_records("ACME")}
	assert names == {
		("Opportunity", "CRM-OPP-2026-00001"): None,
		("Project", "PRJ-00010"): None,
		("Project", "PRJ-00040"): "CRM-OPP-2026-00002",
	}


def test_list_records_reads_as_the_person_and_lists_open_ones_first(env, picker):
	out = env.capture.list_records(STAFF, "ACME", "all", None, False)
	assert out["ok"] is True
	assert [(r["name"], r["open"]) for r in out["items"]] == [
		("CRM-OPP-2026-00001", True),
		("PRJ-00010", True),
		("PRJ-00040", True),
	]
	assert out["items"][2]["via"] == "CRM-OPP-2026-00002"
	assert (out["open_count"], out["closed_count"]) == (3, 2)
	# The records are read through get_list, which applies the person's permissions; get_all is
	# only the ownership question.
	listed = [call[1] for call in picker.rows.calls if call[0] == "get_list"]
	assert listed == ["Opportunity", "Project"]
	assert all(call[3] == env.capture.ACCOUNT_RECORD_CAP for call in picker.rows.calls)
	out = env.capture.list_records(STAFF, "ACME", "all", None, 1)
	assert [r["name"] for r in out["items"]][3:] == ["SRV-00101", "CRM-OPP-2026-00002"]
	out = env.capture.list_records(STAFF, "ACME", "service", "prj-00101", True)
	assert [r["name"] for r in out["items"]] == ["SRV-00101"]


def test_list_records_checks_each_listed_record_again(env, picker):
	picker.denied.add(("Project", "PRJ-00040"))
	out = env.capture.list_records(STAFF, "ACME", "project", None, False)
	assert [r["name"] for r in out["items"]] == ["PRJ-00010"]


def test_list_records_skips_a_doctype_the_person_cannot_read(env, picker):
	picker.no_doctype.add("Opportunity")
	out = env.capture.list_records(STAFF, "ACME", "all", None, True)
	assert {r["doctype"] for r in out["items"]} == {"Project"}
	assert not any(call[0] == "get_list" and call[1] == "Opportunity" for call in picker.rows.calls)
	assert env.capture.list_records(STAFF, "ACME", "opportunity", None, True)["items"] == []


def test_list_records_reads_nothing_for_an_account_the_person_cannot_open(env, picker):
	picker.denied.add(("Customer", "ACME"))
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.list_records(STAFF, "ACME", "all", None, True)
	assert caught.value.reason == "permission"
	assert picker.rows.calls == []


@pytest.mark.parametrize(
	"account, kind, reason",
	[
		("", "all", "bad_request"),
		(["ACME"], "all", "bad_request"),
		("ACME", "Quotation", "bad_request"),
		("ACME", None, "bad_request"),
		("ACME", ["project"], "bad_request"),
	],
)
def test_list_records_refuses_a_malformed_request(env, picker, account, kind, reason):
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.list_records(STAFF, account, kind, None, False)
	assert caught.value.reason == reason
	assert picker.rows.calls == []


def test_list_records_needs_capture_turned_on(env, picker):
	picker.opted_in = False
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.list_records(STAFF, "ACME", "all", None, False)
	assert caught.value.reason == "opt_in"
	assert picker.rows.calls == []


def test_list_records_caps_one_page(env, picker):
	picker.tables["Opportunity"] = [
		{
			"name": f"CRM-OPP-2026-{i:05d}",
			"opportunity_from": "Customer",
			"party_name": "ACME",
			"status": "Qualification",
			"title": "x",
			"modified": f"2026-01-{i:02d}",
		}
		for i in range(1, 31)
	]
	out = env.capture.list_records(STAFF, "ACME", "opportunity", None, False)
	assert len(out["items"]) == env.capture.PICKER_LIMIT and out["more"] is True


def test_list_records_writes_nothing(env, picker):
	env.frappe.get_doc = lambda *a, **k: pytest.fail("the record picker loaded or made a document")
	env.frappe.db.set_value = lambda *a, **k: pytest.fail("the record picker wrote")
	env.capture.list_records(STAFF, "ACME", "all", "plaza", True)


def test_log_lands_on_a_closed_record_or_one_reached_through_an_opportunity_and_refuses_another(
	env, request, monkeypatch
):
	"""Log runs the real ownership check: the picker may offer a closed record and a Project made from
	the Account's Opportunity, and nothing else of another Account."""
	real_belongs = env.capture.target_belongs
	state = request.getfixturevalue("world")
	monkeypatch.setattr(env.capture, "target_belongs", real_belongs)
	monkeypatch.setattr(
		env.capture,
		"account_projects",
		lambda account: {"PRJ-00040": "CRM-OPP-2026-00002"} if account == "ACME" else {},
	)
	customers = {"PRJ-00040": "GLOBEX", "PRJ-00050": "GLOBEX", "PRJ-00009": "ACME"}
	env.frappe.db.get_value = lambda doctype, name, fields=None, as_dict=False: (
		customers.get(name) if doctype == "Project" and fields == "customer" else None
	)
	for name in ("PRJ-00040", "PRJ-00009"):
		state.log.clear()
		out = env.capture.log_thread(
			STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": "Project", "name": name}
		)
		assert out["landed_on"] == {"doctype": "Project", "name": name}
	state.log.clear()
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_thread(
			STAFF, _settings_cfg(env), "t1", _thread(), "ACME", {"doctype": "Project", "name": "PRJ-00050"}
		)
	assert caught.value.reason == "wrong_account"
	assert state.log == []


def test_a_closed_record_named_in_the_subject_is_proposed_with_its_title(env, world):
	world.belongs["PRJ-00009"] = "ACME"
	env.frappe.db.get_value = lambda doctype, name, fields=None, as_dict=False: (
		_Dict(status="Completed", project_name="Old plaza")
		if (doctype, name) == ("Project", "PRJ-00009")
		else None
	)
	thread = _thread()
	thread[1]["subject"] = "Re: Pump quote [PRJ-00009]"
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", thread)
	assert out["proposed"] == {
		"doctype": "Project",
		"name": "PRJ-00009",
		"how": "explicit",
		"title": "Old plaza",
		"status": "Completed",
	}
	# It is not an open record, so it is not among the targets; the add-on lists it anyway.
	assert [t["name"] for t in out["targets"]] == ["PRJ-00001"]


def test_the_endpoint_routes_the_record_picker(env, monkeypatch):
	asked = []
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	monkeypatch.setattr(
		env.capture,
		"list_records",
		lambda user, account, kind, query, include_closed: (
			asked.append((user, account, kind, query, include_closed)) or {"ok": True}
		),
	)
	assert "records" in env.api.ACTIONS
	env.api.addon(
		"records", "tok", {"account": "ACME", "kind": "project", "query": "plaza", "include_closed": True}
	)
	assert asked == [(STAFF, "ACME", "project", "plaza", True)]
	# A refusal comes back in the add-on's one shape.
	monkeypatch.setattr(
		env.capture,
		"list_records",
		lambda *a: (_ for _ in ()).throw(
			env.capture.CaptureRefused("permission", "You cannot open that Account.")
		),
	)
	assert env.api.addon("records", "tok", {"account": "ACME", "kind": "all"}) == {
		"ok": False,
		"error": "permission",
		"message": "You cannot open that Account.",
	}


def test_the_add_on_offers_exactly_the_kinds_erpnext_lists(rules):
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	block = code.split("var KINDS = [", 1)[1].split("];", 1)[0]
	assert tuple(re.findall(r'\[\s*"([a-z]+)"\s*,', block)) == rules.RECORD_KINDS
	# The finder redraws through one handler, and the Account rides along on it.
	assert 'action_("onFindRecords", { account: account })' in code
	assert code.count("setOnChangeAction(find)") == 2


# ------------------------------------------------------------- keeping a thread logged (v1.928.0)

COLLEAGUE = "test-service@sapphirefountains.com"


def _matches(row, filters):
	for field, wanted in (filters or {}).items():
		if isinstance(wanted, list) and wanted and wanted[0] == "in":
			if row.get(field) not in wanted[1]:
				return False
		elif row.get(field) != wanted:
			return False
	return True


@pytest.fixture()
def kept(env, world, monkeypatch):
	"""The world, plus this person's capture on Gmail thread t1 and an in-memory Watched Email Thread
	table. Captures are listed newest first, as ``order_by="creation desc"`` reads them."""
	rules = env.rules
	state = world
	state.watches = {}
	state.captures = [
		_Dict(
			name="CE-1",
			message_id="m1@sapphirefountains.com",
			communication="COMM-1",
			captured_by=STAFF,
			gmail_thread_id="t1",
			account="ACME",
			target_doctype="Project",
			target_name="PRJ-00001",
		)
	]
	state.deleted = []
	state.withdrawn = {}  # Withdrawn Email rows, by Message-ID
	state.statuses = {}  # a destination record's status, Active unless named here
	frappe = env.frappe

	def add_watch(user, thread_id, **over):
		row = _Dict(
			name=rules.watch_name(user, thread_id),
			user=user,
			gmail_thread_id=thread_id,
			subject="Pump quote",
			logged_count=0,
			last_logged=None,
			last_checked=None,
			last_hourly_check=None,
		)
		row.update(over)
		state.watches[row.name] = row
		return row

	state.add_watch = add_watch

	def get_all(doctype, filters=None, fields=None, pluck=None, limit=None, order_by=None, **k):
		if doctype == "Captured Email":
			rows = [r for r in state.captures if _matches(r, filters)]
		elif doctype == "Watched Email Thread":
			rows = [r for r in state.watches.values() if _matches(r, filters)]
		elif doctype == "Withdrawn Email":
			rows = [r for r in state.withdrawn.values() if _matches(r, filters)]
		else:
			return []
		if order_by:
			# As MariaDB sorts: a NULL comes first ascending. Rows without the field keep their order.
			field, _, direction = order_by.partition(" ")
			rows = sorted(
				rows,
				key=lambda r: (r.get(field) is not None, r.get(field) or 0),
				reverse=direction.strip().lower() == "desc",
			)
		rows = rows[:limit] if limit else rows
		return [r[pluck] for r in rows] if pluck else rows

	def get_value(doctype, filters=None, fields=None, as_dict=False, **k):
		if doctype in ("Project", "Opportunity") and isinstance(filters, str):
			return _Dict(status=state.statuses.get(filters, "Active"), project_name=filters, title=filters)
		if doctype != "Watched Email Thread":
			return None
		found = [r for r in state.watches.values() if _matches(r, filters)]
		return _Dict(found[0]) if found else None

	def delete(doctype, filters):
		if doctype == "Withdrawn Email":
			for row in [r for r in state.withdrawn.values() if _matches(r, filters)]:
				del state.withdrawn[row.message_id]
			return
		assert doctype == "Watched Email Thread"
		for row in [r for r in state.watches.values() if _matches(r, filters)]:
			del state.watches[row.name]

	def set_value(doctype, name, field, value=None, update_modified=True):
		assert doctype == "Watched Email Thread" and update_modified is False
		state.watches[name].update(field if isinstance(field, dict) else {field: value})

	frappe.get_all = get_all
	frappe.db.get_value = get_value
	frappe.db.delete = delete
	frappe.db.set_value = set_value
	frappe.db.count = lambda doctype, filters: len(get_all(doctype, filters))
	frappe.delete_doc = lambda *a, **k: state.deleted.append((a, k))

	class WatchDoc(FakeDoc):
		def insert(self, ignore_permissions=False):
			name = rules.watch_name(self.data["user"], self.data["gmail_thread_id"])
			if name in state.watches:
				raise DuplicateEntryError(name)
			state.log.append(("insert", "Watched Email Thread", dict(self.data), None, ignore_permissions))
			add_watch(self.data["user"], self.data["gmail_thread_id"], subject=self.data.get("subject"))
			return self

	class WithdrawnDoc(FakeDoc):
		def insert(self, ignore_permissions=False):
			if self.data["message_id"] in state.withdrawn:
				raise DuplicateEntryError(self.data["message_id"])
			state.log.append(("insert", "Withdrawn Email", dict(self.data), None, ignore_permissions))
			state.withdrawn[self.data["message_id"]] = _Dict(self.data)
			return self

	docs = {"Watched Email Thread": WatchDoc, "Withdrawn Email": WithdrawnDoc}
	frappe.get_doc = lambda data, *a, **k: docs.get(data.get("doctype"), FakeDoc)(data, state.log)
	return state


def test_a_watch_is_one_row_per_person_and_thread(rules):
	name = rules.watch_name(STAFF, "18c2f0a1b2")
	assert name.startswith("WET-") and len(name) == 24
	assert name == rules.watch_name(STAFF.upper(), " 18c2f0a1b2 ")
	assert name != rules.watch_name(COLLEAGUE, "18c2f0a1b2")
	assert name != rules.watch_name(STAFF, "18c2f0a1b3")
	assert rules.MAX_WATCHES == 50


def test_the_controller_names_a_watch_by_person_and_thread(env):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.watched_email_thread.watched_email_thread"
	)
	doc = module.WatchedEmailThread(user=STAFF, gmail_thread_id="t1")
	doc.autoname()
	assert doc.name == env.rules.watch_name(STAFF, "t1")


def test_watched_email_thread_is_made_by_code_and_read_by_its_owner():
	meta = _doctype("watched_email_thread")
	assert meta["module"] == "CRM Enhancements"
	assert meta["in_create"] == 1 and meta["naming_rule"] == "By script"
	fields = {f["fieldname"]: f for f in meta["fields"]}
	assert fields["user"]["fieldtype"] == "Link" and fields["user"]["options"] == "User"
	assert fields["user"]["reqd"] == 1 and fields["gmail_thread_id"]["reqd"] == 1
	# It names no Account or record: where new emails go is read from the person's captures.
	assert not {"account", "target_doctype", "target_name"} & set(fields)
	perms = {p["role"]: p for p in meta["permissions"]}
	assert set(perms) == {"System Manager", "Desk User"}
	assert perms["Desk User"]["if_owner"] == 1 and perms["Desk User"]["delete"] == 1
	for p in perms.values():
		assert not p.get("create") and not p.get("write")


def test_watch_needs_capture_on_a_thread_and_one_of_its_emails_logged_by_the_person(env, kept):
	kept.opted_in = False
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.watch(STAFF, "t1")
	assert caught.value.reason == "opt_in"
	kept.opted_in = True
	for thread_id in ("", None, 42):
		with pytest.raises(env.capture.CaptureRefused) as caught:
			env.capture.watch(STAFF, thread_id)
		assert caught.value.reason == "bad_request"
	# A colleague's capture on "the same" thread is in another mailbox: it says nothing about this one.
	kept.captures[0].captured_by = COLLEAGUE
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.watch(STAFF, "t1")
	assert caught.value.reason == "not_logged"
	assert kept.watches == {} and _inserts(kept) == []


def test_watch_makes_one_row_per_thread_and_asking_again_changes_nothing(env, kept):
	assert env.capture.watch(STAFF, "t1", "<b>Pump</b> quote<script>x()</script>") == {
		"ok": True,
		"watching": True,
	}
	(entry,) = _inserts(kept, "Watched Email Thread")
	assert entry[2]["user"] == STAFF and entry[2]["gmail_thread_id"] == "t1"
	assert entry[2]["subject"] == "Pump quote", "a sender wrote the subject: it is stored as plain text"
	assert entry[4] is True, "inserted past permissions, after the checks above"
	assert list(kept.watches) == [env.rules.watch_name(STAFF, "t1")]
	assert env.capture.watch(STAFF, "t1", "Pump quote") == {"ok": True, "watching": True}
	assert len(_inserts(kept, "Watched Email Thread")) == 1


def test_watch_caps_the_threads_one_person_keeps_logged(env, kept):
	for i in range(env.rules.MAX_WATCHES - 2):
		kept.add_watch(STAFF, f"other-{i}")
	for i in range(5):
		kept.add_watch(COLLEAGUE, f"theirs-{i}")  # a colleague's count is not this person's
	for thread_id in ("t2", "t3"):
		kept.captures.append(_Dict(kept.captures[0], gmail_thread_id=thread_id))
	env.capture.watch(STAFF, "t1")
	env.capture.watch(STAFF, "t2")  # the fiftieth
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.watch(STAFF, "t3")
	assert caught.value.reason == "too_many"


def test_unwatch_finds_only_the_persons_own_rows(env, kept):
	mine = kept.add_watch(STAFF, "t1")
	theirs = kept.add_watch(COLLEAGUE, "t1")
	# The add-on deletes its hourly trigger when the person has none left (v1.929.0).
	assert env.capture.unwatch(STAFF, name=theirs.name) == {"ok": True, "stopped": 0, "remaining_watches": 1}
	assert env.capture.unwatch(STAFF, thread_id="t1") == {"ok": True, "stopped": 1, "remaining_watches": 0}
	assert list(kept.watches) == [theirs.name]
	kept.add_watch(STAFF, "t1")
	kept.add_watch(STAFF, "t2")
	assert env.capture.unwatch(STAFF, name=mine.name) == {"ok": True, "stopped": 1, "remaining_watches": 1}
	for bad in ({}, {"thread_id": ""}, {"name": ["x"]}):
		with pytest.raises(env.capture.CaptureRefused) as caught:
			env.capture.unwatch(STAFF, **bad)
		assert caught.value.reason == "bad_request"


def test_a_watched_log_goes_where_the_persons_newest_capture_went(env, kept):
	kept.add_watch(STAFF, "t1", logged_count=3)
	# An older capture went elsewhere; the newest one, first in the list, decides.
	kept.captures.append(_Dict(kept.captures[0], target_doctype=None, target_name=None))
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["landed_on"] == {"doctype": "Project", "name": "PRJ-00001"}
	comms = [e[2] for e in _inserts(kept, "Communication")]
	assert len(comms) == 2
	assert {(c["reference_doctype"], c["reference_name"]) for c in comms} == {("Project", "PRJ-00001")}
	row = kept.watches[env.rules.watch_name(STAFF, "t1")]
	assert row.logged_count == 5
	assert row.last_logged == row.last_checked == datetime.datetime(2026, 12, 14, 12, 0)
	# Nothing new: checked, nothing counted.
	kept.existing = {m: {"captured_by": STAFF} for m in ("m1@sapphirefountains.com", "m2@acme.example")}
	row.last_checked = None
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["logged"] == 0 and row.logged_count == 5 and row.last_checked is not None


def test_a_watched_log_follows_a_move_to_the_account_alone(env, kept):
	kept.add_watch(STAFF, "t1")
	kept.captures[0].update(target_doctype=None, target_name=None)
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["landed_on"] == {"doctype": "Customer", "name": "ACME"}


def test_a_watched_log_without_a_watch_is_refused(env, kept):
	kept.add_watch(COLLEAGUE, "t1")
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert caught.value.reason == "not_watching"
	assert _inserts(kept) == []


def _refuse_blocked(env, kept, thread):
	thread[1]["cc"] = "payroll@notification.intuit.com"


def _refuse_record(env, kept, thread):
	kept.denied.add(("Project", "PRJ-00001"))


def _refuse_account(env, kept, thread):
	kept.denied.add(("Customer", "ACME"))


def _record_moved(env, kept, thread):
	kept.belongs["PRJ-00001"] = "GLOBEX"


def _nothing_left(env, kept, thread):
	kept.captures.clear()


@pytest.mark.parametrize(
	"change, reason",
	[
		(_refuse_blocked, "blocked"),
		(_refuse_record, "permission"),
		(_refuse_account, "permission"),
		(_record_moved, "wrong_account"),
		(_nothing_left, "not_logged"),
	],
)
def test_a_watched_log_ends_the_watch_when_the_thread_or_its_record_refuses(env, kept, change, reason):
	kept.add_watch(STAFF, "t1")
	kept.add_watch(STAFF, "t9")
	thread = _thread()
	change(env, kept, thread)
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", thread)
	# An ok, so the request is not rolled back, and the watch's delete with it.
	assert out["ok"] is True and out["stopped"] == reason and out["logged"] == 0
	assert out["message"].startswith("Stopped keeping this thread logged. ")
	assert list(kept.watches) == [env.rules.watch_name(STAFF, "t9")], "only that thread's watch ends"
	assert _inserts(kept) == []


def test_a_malformed_request_or_capture_off_leaves_the_watch_alone(env, kept):
	kept.add_watch(STAFF, "t1")
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_watched(STAFF, _settings_cfg(env), "t1", "not a list")
	assert caught.value.reason == "bad_request"
	kept.opted_in = False  # the off switch ends watches itself (Email Capture User.on_update)
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert caught.value.reason == "opt_in"
	assert len(kept.watches) == 1


def test_lookup_shows_the_watch_and_where_its_new_emails_go(env, kept, monkeypatch):
	assert env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["watch"] is None
	row = kept.add_watch(STAFF, "t1", logged_count=2, last_logged=datetime.datetime(2026, 12, 15, 9, 0))
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["watch"] == {
		"name": row.name,
		"logged_count": 2,
		"last_logged": "2026-12-15 09:00:00",
		"account": {"name": "ACME", "title": "ACME"},
		"target": {"doctype": "Project", "name": "PRJ-00001", "status": "Active", "open": True},
		"reachable": True,
	}
	# A closed destination still takes new emails; the card is told it is closed.
	kept.statuses["PRJ-00001"] = "Completed"
	target = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["watch"]["target"]
	assert target == {"doctype": "Project", "name": "PRJ-00001", "status": "Completed", "open": False}
	del kept.statuses["PRJ-00001"]
	# The addresses match nothing today: the card is drawn for where the thread is kept logged.
	monkeypatch.setattr(env.capture, "find_contacts", lambda addresses: {})
	monkeypatch.setattr(env.capture, "accounts_of_contacts", lambda contacts: {})
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["status"] == "ready" and out["account"]["name"] == "ACME"
	assert env.capture.describe(STAFF, _settings_cfg(env), "t2", _thread())["status"] == "unknown"
	# A record now another Account's is not where a new email can go: log_thread would refuse it.
	kept.belongs["PRJ-00001"] = "GLOBEX"
	watch = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["watch"]
	assert watch["target"] is None and watch["reachable"] is False
	assert watch["account"]["name"] == "ACME", "the Account is still shown"
	kept.belongs["PRJ-00001"] = "ACME"
	# What the person can no longer open is not shown, and the watch can still be stopped.
	kept.denied.add(("Project", "PRJ-00001"))
	watch = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["watch"]
	assert watch["target"] is None and watch["reachable"] is False
	kept.denied.add(("Customer", "ACME"))
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["watch"]["account"] is None and out["watch"]["name"] == row.name
	assert out["watch"]["reachable"] is False
	assert out["status"] == "unknown"
	# Kept logged to the Account alone: reachable while the Account can be opened.
	kept.denied.clear()
	kept.captures[0].update(target_doctype=None, target_name=None)
	watch = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["watch"]
	assert watch["target"] is None and watch["reachable"] is True


def test_undo_ends_the_watch_on_each_thread_it_undoes(env, kept):
	kept.captures[0].message_id = "m2@acme.example"
	kept.add_watch(STAFF, "t1")
	kept.add_watch(COLLEAGUE, "t1")
	kept.add_watch(STAFF, "t9")
	out = env.capture.undo(STAFF, ["<m2@acme.example>"])
	assert out == {"ok": True, "removed": 1, "stopped_watching": 1, "remaining_watches": 1}
	assert sorted(r.gmail_thread_id + r.user for r in kept.watches.values()) == sorted(
		["t1" + COLLEAGUE, "t9" + STAFF]
	)
	out = env.capture.undo(STAFF, ["nothing@acme.example"])
	assert out == {"ok": True, "removed": 0, "stopped_watching": 0, "remaining_watches": None}


def test_deleting_a_captured_email_ends_its_loggers_watch(env, monkeypatch):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.captured_email.captured_email"
	)
	stopped = []
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: stopped.append(filters) or 1)
	env.frappe.db.exists = lambda doctype, name: False
	module.CapturedEmail(communication="COMM-1", captured_by=STAFF, gmail_thread_id="t1").after_delete()
	assert stopped == [{"user": STAFF, "gmail_thread_id": "t1"}]
	module.CapturedEmail(communication="COMM-1").after_delete()
	assert len(stopped) == 1


def test_deleting_a_captured_communication_ends_the_watch_on_its_thread(env, monkeypatch):
	stopped = []
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: stopped.append(filters) or 1)
	env.frappe.get_all = lambda doctype, filters=None, fields=None, **k: (
		[_Dict(captured_by=STAFF, gmail_thread_id="t1"), _Dict(captured_by=STAFF, gmail_thread_id="")]
		if doctype == "Captured Email" and filters == {"communication": "COMM-1"}
		else []
	)
	env.capture.on_communication_trash(_comm([]))
	assert stopped == [{"user": STAFF, "gmail_thread_id": "t1"}]


def test_turning_capture_off_ends_every_watch_of_the_person(env, monkeypatch):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.email_capture_user.email_capture_user"
	)
	stopped = []
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: stopped.append(filters) or 1)
	module.EmailCaptureUser(user=STAFF, name=STAFF, enabled=1).on_update()
	assert stopped == []
	module.EmailCaptureUser(user=STAFF, name=STAFF, enabled=0).on_update()
	module.EmailCaptureUser(user=STAFF, name=STAFF, enabled=1).on_trash()
	assert stopped == [{"user": STAFF}, {"user": STAFF}]


def test_stop_watching_is_safe_before_the_table_exists(env):
	env.frappe.get_all = lambda *a, **k: pytest.fail("read a table that is not there")
	env.frappe.db.table_exists = lambda doctype: False
	assert env.capture.stop_watching({"user": STAFF}) == 0

	def boom(doctype):
		raise RuntimeError("no database yet")

	env.frappe.db.table_exists = boom
	assert env.capture.stop_watching({"user": STAFF}) == 0


def test_the_home_card_lists_the_threads_kept_logged(env, kept):
	kept.add_watch(STAFF, "t1", logged_count="3", last_logged=datetime.datetime(2026, 12, 15, 9, 0))
	kept.add_watch(COLLEAGUE, "t2")
	assert env.capture.mine(STAFF)["watching"] == [
		{
			"name": env.rules.watch_name(STAFF, "t1"),
			"thread_id": "t1",
			"subject": "Pump quote",
			"last_logged": "2026-12-15 09:00:00",
			"logged_count": 3,
		}
	]


def test_the_endpoint_routes_keep_logging(env, monkeypatch):
	asked = []
	monkeypatch.setattr(env.capture, "load_config", lambda: _settings_cfg(env))
	monkeypatch.setattr(env.capture, "identify", lambda token, cfg: STAFF)
	monkeypatch.setattr(env.capture, "watch", lambda *a: asked.append(("watch", *a)) or {"ok": True})
	monkeypatch.setattr(env.capture, "unwatch", lambda *a: asked.append(("unwatch", *a)) or {"ok": True})
	monkeypatch.setattr(
		env.capture,
		"log_watched",
		lambda user, cfg, t, m, hourly: asked.append(("log_watched", user, t, m, hourly)) or {},
	)
	monkeypatch.setattr(env.capture, "log_thread", lambda *a: asked.append(("log_thread", *a[2:])) or {})
	assert {"watch", "unwatch"} <= set(env.api.ACTIONS)
	env.api.addon("watch", "tok", {"thread_id": "t1", "subject": "Pump quote"})
	env.api.addon("unwatch", "tok", {"name": "WET-1"})
	# A watched log never reads the Account or the record the add-on sent.
	env.api.addon(
		"log",
		"tok",
		{"watched": 1, "thread_id": "t1", "messages": ["m"], "account": "GLOBEX", "target": {"name": "X"}},
	)
	env.api.addon("log", "tok", {"watched": 0, "thread_id": "t1", "messages": ["m"], "account": "ACME"})
	assert asked == [
		("watch", STAFF, "t1", "Pump quote"),
		("unwatch", STAFF, None, "WET-1"),
		("log_watched", STAFF, "t1", ["m"], False),
		("log_thread", "t1", ["m"], "ACME", None),
	]


def test_the_add_on_catches_up_only_where_it_should():
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	for name in ("onWatch", "onUnwatch"):
		assert f"function {name}(" in code
	# The open trigger and Refresh catch up; nothing else passes the flag.
	assert code.count(", null, true)") == 2
	assert "var payload = { thread_id: thread.id, messages: thread.messages, watched: 1 };" in code
	assert "if (opts.hourly) payload.hourly = 1;" in code


# ------------------------------------------- what review asked of keep logging (v1.928.0, review)


def test_withdrawn_email_keeps_only_the_message_id_and_is_made_by_code():
	meta = _doctype("withdrawn_email")
	assert meta["module"] == "CRM Enhancements" and meta["in_create"] == 1
	fields = {f["fieldname"]: f for f in meta["fields"]}
	assert fields["message_id"]["unique"] == 1 and fields["message_id"]["length"] == 255
	assert {"message_id", "withdrawn_by", "withdrawn_on"} <= set(fields)
	assert not {"subject", "sender", "content", "account"} & set(fields), "the Message-ID, nothing more"
	(perm,) = meta["permissions"]
	assert perm["role"] == "System Manager" and perm["delete"] == 1
	assert not perm.get("create") and not perm.get("write")


def test_an_email_taken_out_of_erpnext_is_recorded_once_by_message_id(env, kept):
	env.frappe.session.user = STAFF
	assert env.capture.withdraw(["m2@acme.example", "m2@acme.example", "", None]) == 1
	assert env.capture.withdraw(["m2@acme.example"]) == 0, "a second removal adds nothing"
	(entry,) = _inserts(kept, "Withdrawn Email")
	assert entry[2]["message_id"] == "m2@acme.example" and entry[2]["withdrawn_by"] == STAFF
	assert entry[4] is True
	assert env.capture.withdrawn_ids(["m2@acme.example", "m1@sapphirefountains.com", ""]) == {
		"m2@acme.example"
	}


def test_withdrawn_emails_are_safe_before_the_table_exists(env):
	env.frappe.db.table_exists = lambda doctype: False
	env.frappe.get_all = lambda *a, **k: pytest.fail("read a table that is not there")
	env.frappe.db.delete = lambda *a, **k: pytest.fail("wrote a table that is not there")
	assert env.capture.withdraw(["m2@acme.example"]) == 0
	assert env.capture.withdrawn_ids(["m2@acme.example"]) == set()
	env.capture._unwithdraw(["m2@acme.example"])


def test_a_colleagues_watch_never_brings_back_an_email_someone_took_out(env, kept):
	"""One person logged m2 and undid it. Another keeps the same conversation logged from their own
	mailbox, so their Gmail thread ID differs and their undo-time watch check never saw them. To
	their watch m2 is simply new; the Withdrawn Email keeps it out. Only a person's Log brings it
	back, and that clears the record."""
	kept.add_watch(STAFF, "t1")
	kept.withdrawn["m2@acme.example"] = _Dict(message_id="m2@acme.example")
	kept.existing = {"m1@sapphirefountains.com": {"captured_by": STAFF}}
	out = env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())
	assert (out["new_count"], out["withdrawn_count"]) == (1, 1)
	assert [s.get("withdrawn") for s in out["messages"]] == [None, True]
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["logged"] == 0
	assert out["results"][1] == {
		"message_id": "m2@acme.example",
		"state": "skip",
		"reason": "withdrawn",
		"withdrawn": True,
	}
	assert _inserts(kept, "Communication") == [] and "m2@acme.example" in kept.withdrawn
	assert len(kept.watches) == 1, "the watch carries on for the emails after it"
	target = {"doctype": "Project", "name": "PRJ-00001"}
	out = env.capture.log_thread(STAFF, _settings_cfg(env), "t1", _thread(), "ACME", target)
	assert out["logged"] == 1 and kept.withdrawn == {}


def test_every_way_a_captured_email_leaves_erpnext_records_it_withdrawn(env, monkeypatch):
	module = importlib.import_module(
		"erpnext_enhancements.crm_enhancements.doctype.captured_email.captured_email"
	)
	withdrawn = []
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: 1)
	monkeypatch.setattr(env.capture, "withdraw", lambda ids: withdrawn.append(list(ids)) or 1)
	env.frappe.db.exists = lambda doctype, name: False
	# Undo and a Desk delete both delete the Captured Email row.
	module.CapturedEmail(
		communication="COMM-1", message_id="m2@acme.example", captured_by=STAFF
	).after_delete()
	# Deleting the Communication deletes its rows directly, without their hooks.
	env.frappe.get_all = lambda doctype, filters=None, fields=None, **k: (
		[_Dict(captured_by=STAFF, gmail_thread_id="t1", message_id="m3@acme.example")]
		if doctype == "Captured Email" and filters == {"communication": "COMM-2"}
		else []
	)
	env.capture.on_communication_trash(_comm([], name="COMM-2"))
	assert withdrawn == [["m2@acme.example"], ["m3@acme.example"]]


def test_an_email_that_fails_to_land_ends_the_watch_and_keeps_what_landed(env, kept, monkeypatch):
	kept.add_watch(STAFF, "t1")
	kept.add_watch(STAFF, "t9")
	real = env.capture._land_message

	def land(user, cfg, thread_id, m, *rest):
		if m["message_id"] == "m2@acme.example":
			raise RuntimeError("the database said no")
		return real(user, cfg, thread_id, m, *rest)

	monkeypatch.setattr(env.capture, "_land_message", land)
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["ok"] is True and out["stopped"] == "failed" and out["logged"] == 1
	assert out["message"].startswith("Stopped keeping this thread logged. An email of it could not")
	assert [r["state"] for r in out["results"]] == ["landed", "error"]
	assert list(kept.watches) == [env.rules.watch_name(STAFF, "t9")], "only that thread's watch ends"


def test_disabling_a_user_ends_their_kept_logged_threads(env, monkeypatch):
	stopped = []
	monkeypatch.setattr(env.capture, "stop_watching", lambda filters: stopped.append(filters) or 1)
	env.capture.on_user_update(_Dict(name=STAFF, enabled=1))
	assert stopped == []
	env.capture.on_user_update(_Dict(name=STAFF, enabled=0))
	assert stopped == [{"user": STAFF}]

	def boom(filters):
		raise RuntimeError("no database")

	monkeypatch.setattr(env.capture, "stop_watching", boom)
	logged = []
	env.frappe.log_error = lambda *a, **k: logged.append(k.get("title"))
	env.capture.on_user_update(_Dict(name=STAFF, enabled=0))  # never raises: it runs on every User save
	assert logged == ["Email capture: ending a disabled user's watches failed"]
	assert '"erpnext_enhancements.crm_enhancements.email_capture.on_user_update"' in HOOKS.read_text(
		encoding="utf-8"
	)


def test_the_catch_up_sends_bodies_only_for_what_erpnext_marks_new():
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	body = code.split("function catchUp_(", 1)[1].split("\nfunction ", 1)[0]
	assert "readThread_(e, true)" not in body, "never every body of the thread"
	assert "addBodies_(thread.messages, thread.gmail, fresh)" in body
	assert 'r.status === "skip"' in body and 'call_("unwatch"' in body
	assert 's.state === "new" && !s.withdrawn' in code


# ---------------------------------------------- the hourly check of kept-logged threads (v1.929.0)


def test_load_config_reads_the_hourly_switch_off_unless_ticked(env):
	for stored, expected in ((None, False), (0, False), ("0", False), ("", False), (1, True), ("1", True)):
		env.frappe.get_cached_doc = lambda doctype, stored=stored: _Dict(watch_hourly=stored)
		assert env.capture.load_config().watch_hourly is expected, stored


def test_watched_email_thread_records_when_the_hourly_check_last_asked():
	fields = {f["fieldname"]: f for f in _doctype("watched_email_thread")["fields"]}
	assert fields["last_hourly_check"]["fieldtype"] == "Datetime"
	assert fields["last_hourly_check"]["read_only"] == 1


def _hex(i):
	"""A Gmail thread ID: sixteen hex digits."""
	return f"18c2f0a1b2c3{i:04x}"


def test_the_hourly_list_keeps_only_gmail_thread_ids(rules):
	a, b = _hex(1), _hex(2)
	assert rules.hourly_thread_ids([a, b, a, "t1", "../me", a.upper(), 7, None, a + "0"]) == [a, b]
	# The whole string, not a prefix: a regex "$" also matches before a final newline.
	assert rules.hourly_thread_ids([a + "\n", "\n" + a, a + " "]) == []
	assert rules.hourly_thread_ids(None) == [] and rules.hourly_thread_ids(a) == [], "a list or nothing"
	assert len(rules.hourly_thread_ids([_hex(i) for i in range(80)])) == rules.MAX_WATCHES


def test_watched_threads_hands_out_nothing_while_the_hourly_check_is_off(env, kept):
	kept.add_watch(STAFF, _hex(1))
	for cfg in (_settings_cfg(env), _settings_cfg(env, watch_hourly=False)):
		assert env.capture.watched_threads(STAFF, cfg, [_hex(1)]) == {
			"ok": True,
			"hourly": False,
			"opted_in": None,
			"threads": [],
			"total": 0,
			"unknown": [],
		}


def test_watched_threads_hands_out_nothing_to_a_person_with_capture_off(env, kept):
	kept.add_watch(STAFF, _hex(1))
	kept.opted_in = False
	out = env.capture.watched_threads(STAFF, _settings_cfg(env, watch_hourly=True), [_hex(1)])
	assert out == {"ok": True, "hourly": True, "opted_in": False, "threads": [], "total": 0, "unknown": []}


def test_watched_threads_hands_out_only_threads_on_the_persons_own_list(env, kept):
	"""ERPNext can only narrow the add-on's list: a watch the person never allowed hourly, a
	colleague's thread, or anything that is not a Gmail thread ID is never handed out."""
	on = _settings_cfg(env, watch_hourly=True)
	for i in range(1, 5):
		kept.add_watch(STAFF, _hex(i))
	kept.add_watch(COLLEAGUE, _hex(9))
	out = env.capture.watched_threads(STAFF, on, [_hex(1), _hex(3), _hex(9), _hex(7), "t1"])
	assert sorted(t["thread_id"] for t in out["threads"]) == [_hex(1), _hex(3)]
	assert out["total"] == 2
	assert out["unknown"] == [_hex(9), _hex(7)], "a colleague's thread is not this person's watch"
	for t in out["threads"]:
		assert t["name"] == env.rules.watch_name(STAFF, t["thread_id"])
	empty = {"ok": True, "hourly": True, "opted_in": True, "threads": [], "total": 0, "unknown": []}
	assert env.capture.watched_threads(STAFF, on, []) == empty
	assert env.capture.watched_threads(STAFF, on, None) == empty, "no list, nothing to read"
	assert env.capture.watched_threads(STAFF, on, ["t1", "../me"]) == empty


def test_watched_threads_hands_out_the_least_recently_checked_and_stamps_nothing(env, kept):
	"""The hand-out stamps nothing: the trigger's lookup of each thread does, so a run cut short by
	its time budget does not cost the threads it never reached their turn."""
	cap = env.rules.WATCH_RUN_CAP
	assert cap == 20
	day = datetime.datetime(2026, 12, 14, 8, 0)
	ids = []
	for i in range(cap + 5):
		# Five never checked, then the rest checked from oldest to newest, entered newest first.
		checked = None if i < 5 else day - datetime.timedelta(minutes=i)
		kept.add_watch(STAFF, _hex(i), last_hourly_check=checked)
		ids.append(_hex(i))
	env.frappe.db.set_value = lambda *a, **k: pytest.fail("stamped a thread at hand-out")
	out = env.capture.watched_threads(STAFF, _settings_cfg(env, watch_hourly=True), ids)
	assert out["ok"] is True and out["hourly"] is True and out["opted_in"] is True
	assert out["total"] == cap + 5, "the run cap limits the hand-out, not the count"
	handed = [t["thread_id"] for t in out["threads"]]
	assert len(handed) == cap
	assert handed[:5] == ids[:5], "never checked comes first"
	assert handed[5:] == [_hex(i) for i in range(cap + 4, 9, -1)], "then the oldest check"


def test_the_hourly_lookup_stamps_the_thread_it_checks(env, kept):
	kept.add_watch(STAFF, _hex(1))
	kept.add_watch(COLLEAGUE, _hex(1))
	env.capture.mark_hourly_check(STAFF, _settings_cfg(env), _hex(1))
	assert all(r.last_hourly_check is None for r in kept.watches.values()), "the switch is off"
	env.capture.mark_hourly_check(STAFF, _settings_cfg(env, watch_hourly=True), _hex(1))
	now = datetime.datetime(2026, 12, 14, 12, 0)
	stamped = {(r.user, r.gmail_thread_id) for r in kept.watches.values() if r.last_hourly_check == now}
	assert stamped == {(STAFF, _hex(1))}, "the person's own watch, and only that"
	env.capture.mark_hourly_check(STAFF, _settings_cfg(env, watch_hourly=True), _hex(2))  # none: no error


def test_an_hourly_log_is_refused_while_the_switch_is_off_and_the_watch_stays(env, kept):
	kept.add_watch(STAFF, "t1")
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread(), hourly=True)
	assert caught.value.reason == "hourly_off"
	assert len(kept.watches) == 1 and _inserts(kept) == []
	# A catch-up on open is not the hourly check: the switch does not touch it.
	out = env.capture.log_watched(STAFF, _settings_cfg(env), "t1", _thread())
	assert out["landed_on"] == {"doctype": "Project", "name": "PRJ-00001"}


def test_an_hourly_log_with_the_switch_on_is_a_watched_log_like_any_other(env, kept):
	kept.add_watch(STAFF, "t1")
	cfg = _settings_cfg(env, watch_hourly=True)
	out = env.capture.log_watched(STAFF, cfg, "t1", _thread(), hourly=True)
	assert out["landed_on"] == {"doctype": "Project", "name": "PRJ-00001"}
	assert len(_inserts(kept, "Communication")) == 2
	# The same skip rules: a thread that now touches a blocked domain ends the watch.
	thread = _thread()
	thread[1]["cc"] = "payroll@notification.intuit.com"
	out = env.capture.log_watched(STAFF, cfg, "t1", thread, hourly=True)
	assert out["stopped"] == "blocked" and kept.watches == {}
	with pytest.raises(env.capture.CaptureRefused) as caught:
		env.capture.log_watched(STAFF, cfg, "t1", _thread(), hourly=True)
	assert caught.value.reason == "not_watching"


def test_an_hourly_log_skips_a_closed_record_and_the_watch_stays(env, kept):
	"""The hourly run never logs to a closed record (the operations manager, 2026-12-15): nobody is
	looking. Nothing lands and nothing is marked logged; the watch stays, in an ``ok`` answer, because
	the add-on counts a refusal as a failed thread. A record that reopens is logged hourly again."""
	row = kept.add_watch(STAFF, "t1")
	cfg = _settings_cfg(env, watch_hourly=True)
	for status in ("Completed", "Cancelled"):
		kept.statuses["PRJ-00001"] = status
		out = env.capture.log_watched(STAFF, cfg, "t1", _thread(), hourly=True)
		assert out == {"ok": True, "skipped": "closed", "results": [], "logged": 0, "landed_on": None}, status
	assert _inserts(kept, "Communication") == []
	assert list(kept.watches) == [row.name]
	assert kept.watches[row.name].logged_count == 0 and kept.watches[row.name].last_logged is None
	# Reopened: the next hourly log lands there.
	kept.statuses["PRJ-00001"] = "Active"
	out = env.capture.log_watched(STAFF, cfg, "t1", _thread(), hourly=True)
	assert out["landed_on"] == {"doctype": "Project", "name": "PRJ-00001"}
	assert len(_inserts(kept, "Communication")) == 2


def test_opening_a_thread_still_logs_to_a_closed_record(env, kept):
	"""Only the unattended hourly run skips a closed record. On open the card says it is closed and
	the person decides (W1, unchanged)."""
	kept.add_watch(STAFF, "t1")
	kept.statuses["PRJ-00001"] = "Completed"
	out = env.capture.log_watched(STAFF, _settings_cfg(env, watch_hourly=True), "t1", _thread())
	assert out["landed_on"] == {"doctype": "Project", "name": "PRJ-00001"}
	assert len(_inserts(kept, "Communication")) == 2


def test_a_closed_record_the_person_cannot_open_is_refused_hourly_as_on_open(env, kept):
	"""The closed test runs only on a record the person may read, so the answer says nothing about one
	they cannot: log_thread refuses it and the watch ends, as a catch-up on open would."""
	kept.add_watch(STAFF, "t1")
	kept.statuses["PRJ-00001"] = "Completed"
	kept.denied.add(("Project", "PRJ-00001"))
	out = env.capture.log_watched(STAFF, _settings_cfg(env, watch_hourly=True), "t1", _thread(), hourly=True)
	assert "skipped" not in out and out["stopped"] and kept.watches == {}
	assert _inserts(kept, "Communication") == []


def test_a_closed_record_now_another_accounts_is_refused_hourly_as_on_open(env, kept):
	"""Ownership is checked before closed: a closed record that moved to another Account is not a
	quiet skip that keeps the watch for ever, but the refusal a catch-up on open gives, and the watch
	ends (third review of #1636)."""
	kept.add_watch(STAFF, "t1")
	kept.statuses["PRJ-00001"] = "Completed"
	kept.belongs["PRJ-00001"] = "GLOBEX"
	out = env.capture.log_watched(STAFF, _settings_cfg(env, watch_hourly=True), "t1", _thread(), hourly=True)
	assert "skipped" not in out and out["stopped"] == "wrong_account" and kept.watches == {}
	assert _inserts(kept, "Communication") == []


def test_the_cards_say_whether_the_hourly_check_is_on(env, kept):
	kept.add_watch(STAFF, "t1")
	assert env.capture.describe(STAFF, _settings_cfg(env), "t1", _thread())["hourly"] is False
	on = _settings_cfg(env, watch_hourly=True)
	assert env.capture.describe(STAFF, on, "t1", _thread())["hourly"] is True
	assert env.capture.mine(STAFF)["hourly"] is False
	assert env.capture.mine(STAFF, 25, _settings_cfg(env))["hourly"] is False
	assert env.capture.mine(STAFF, 25, on)["hourly"] is True


def test_the_endpoint_routes_the_hourly_check(env, monkeypatch):
	asked = []
	cfg = _settings_cfg(env, watch_hourly=True)
	monkeypatch.setattr(env.capture, "load_config", lambda: cfg)
	monkeypatch.setattr(env.capture, "identify", lambda token, c: STAFF)
	monkeypatch.setattr(
		env.capture,
		"watched_threads",
		lambda user, c, ids: asked.append(("watched", user, c is cfg, ids)) or {},
	)
	monkeypatch.setattr(env.capture, "describe", lambda user, c, t, m, a: asked.append(("lookup", t)) or {})
	monkeypatch.setattr(
		env.capture, "mark_hourly_check", lambda user, c, t: asked.append(("stamp", user, t)) or None
	)
	monkeypatch.setattr(
		env.capture,
		"log_watched",
		lambda user, c, t, m, hourly: asked.append(("log_watched", t, hourly)) or {},
	)
	monkeypatch.setattr(env.capture, "mine", lambda user, limit, c: asked.append(("mine", c is cfg)) or {})
	assert "watched" in env.api.ACTIONS
	env.api.addon("watched", "tok", {"thread_ids": ["18c2f0a1b2c3d4e5"]})
	env.api.addon("lookup", "tok", {"thread_id": "t1", "messages": [], "hourly": 1})
	env.api.addon("lookup", "tok", {"thread_id": "t2", "messages": []})
	env.api.addon("log", "tok", {"watched": 1, "hourly": 1, "thread_id": "t1", "messages": []})
	env.api.addon("log", "tok", {"watched": "1", "hourly": "0", "thread_id": "t1", "messages": []})
	env.api.addon("mine", "tok", {})
	assert asked == [
		("watched", STAFF, True, ["18c2f0a1b2c3d4e5"]),
		("lookup", "t1"),
		("stamp", STAFF, "t1"),
		("lookup", "t2"),
		("log_watched", "t1", True),
		("log_watched", "t1", False),
		("mine", True),
	]


def test_a_refused_or_failed_hourly_lookup_still_stamps_its_thread(env, monkeypatch):
	"""A thread ERPNext refuses every hour (more than 100 emails, say) or fails on would keep its old
	stamp and hold the first place of every run. The stamp is written after the rollback, so it stays;
	and a stamp that fails changes nothing about the answer."""
	cfg = _settings_cfg(env, watch_hourly=True)
	monkeypatch.setattr(env.capture, "load_config", lambda: cfg)
	monkeypatch.setattr(env.capture, "identify", lambda token, c: STAFF)
	order = []
	env.frappe.db.rollback = lambda *a, **k: order.append("rollback")
	env.frappe.log_error = lambda *a, **k: order.append("log")
	monkeypatch.setattr(
		env.capture, "mark_hourly_check", lambda user, c, t: order.append(("stamp", user, c is cfg, t))
	)
	hourly = {"thread_id": _hex(1), "messages": [], "hourly": 1}
	for exc, code, before in [
		(env.capture.CaptureRefused("too_many", "This thread has more than 100 emails."), "too_many", []),
		(KeyError("subject"), "failed", ["log"]),
		(env.frappe.ValidationError("bad"), "invalid", ["log"]),
	]:

		def boom(*a, _exc=exc, **k):
			raise _exc

		monkeypatch.setattr(env.capture, "describe", boom)
		order.clear()
		assert env.api.addon("lookup", "tok", hourly)["error"] == code
		assert order == ["rollback", *before, ("stamp", STAFF, True, _hex(1))], code
	# Not the hourly trigger's lookup: nothing is stamped.
	order.clear()
	env.api.addon("lookup", "tok", {"thread_id": _hex(1), "messages": []})
	assert order == ["rollback", "log"]

	# Nobody signed in, or over the person's rate: nothing is stamped either.
	def unverified(*a, **k):
		raise env.rules.IdentityRefused("unverified", "Your Google sign-in could not be checked.")

	def too_fast(*a, **k):
		raise env.frappe.RateLimitExceededError("slow down")

	for target, name, refuse in [
		(env.capture, "identify", unverified),
		(env.api, "enforce_user_rate", too_fast),
	]:
		with monkeypatch.context() as m:
			m.setattr(target, name, refuse)
			order.clear()
			assert env.api.addon("lookup", "tok", hourly)["ok"] is False
			assert order == ["rollback"], name
	# A stamp that fails is swallowed: the lookup's own answer goes back.
	monkeypatch.setattr(env.capture, "describe", lambda *a, **k: {"ok": True, "new_count": 0})

	def stamp_fails(*a, **k):
		raise env.frappe.ValidationError("row gone")

	monkeypatch.setattr(env.capture, "mark_hourly_check", stamp_fails)
	assert env.api.addon("lookup", "tok", hourly) == {"ok": True, "new_count": 0}


def test_the_add_on_without_the_hourly_check_is_the_same_manifest_minus_its_scopes():
	"""``appsscript.before-hourly.json`` is what the Apps Script project runs until the admin has
	accepted the two new scopes (docs section 7): deploying the full manifest before that would ask
	every person for gmail.readonly. It must stay the full manifest minus exactly those."""
	full = json.loads((ADDON / "appsscript.json").read_text(encoding="utf-8"))
	before = json.loads((ADDON / "appsscript.before-hourly.json").read_text(encoding="utf-8"))
	hourly = {
		"https://www.googleapis.com/auth/gmail.readonly",
		"https://www.googleapis.com/auth/script.scriptapp",
	}
	assert hourly <= set(full["oauthScopes"]) and not hourly & set(before["oauthScopes"])
	assert "dependencies" not in before
	expected = dict(full, oauthScopes=[s for s in full["oauthScopes"] if s not in hourly])
	del expected["dependencies"]
	assert before == expected


def test_the_hourly_list_is_the_persons_own():
	"""Only the person's own clicks put a thread on the list the hourly check may read: Keep logging
	(by Log or on its own) and Check it every hour too, each on the thread open in Gmail. A run reads
	only IDs on that list, whatever ERPNext answers."""
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	callers = set()
	for fn, body in re.findall(r"\nfunction (\w+)\([^)]*\) \{(.*?)\n\}", bare, flags=re.DOTALL):
		if "allowHourly_(" in body:
			callers.add(fn)
	assert callers == {"onLog", "onWatch", "onHourly"}
	assert re.findall(r"(?<!function )allowHourly_\(([^)]*)\)", bare) == ["thread.id"] * 3
	assert bare.count("setHourlyThreads_(") == 3, "the definition, allowHourly_ and forgetHourly_"
	assert "var HOURLY_THREAD_ID = /^[0-9a-f]{16}$/;" in bare
	tick = bare.split("function watchTick_(", 1)[1].split("\nfunction ", 1)[0]
	assert 'call_("watched", { thread_ids: allowed })' in tick
	assert "allowed.indexOf(x.thread_id) >= 0" in tick and "HOURLY_THREAD_ID.test(" in tick
	fatal = bare.split("var TICK_FATAL", 1)[1].split("\n", 1)[0]
	assert '"unverified"' in fatal
	# A token Google's certificates or a deploy's cache flush refused once is one strike, not the end.
	assert '"invalid_token"' not in fatal
	# Spam is never read into a log: a spoofed reply must not land on a record.
	api_thread = bare.split("function apiThread_(", 1)[1].split("\nfunction ", 1)[0]
	assert "!m.isDraft() && !m.isInTrash() && !m.isSpam()" in api_thread


def test_the_hourly_check_reads_only_threads_on_the_persons_list():
	"""Google-side, gmail.readonly reads the whole mailbox. The code reads one thread at a time, by
	an ID on the person's own list, and the attachments of its messages: no list, search or history."""
	code = (ADDON / "Code.gs").read_text(encoding="utf-8")
	bare = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
	bare = re.sub(r"^\s*//.*$", "", bare, flags=re.MULTILINE)
	assert set(re.findall(r"\bGmail\.Users\.[A-Za-z.]+\(", bare)) == {
		"Gmail.Users.Threads.get(",
		"Gmail.Users.Messages.Attachments.get(",
	}
	assert bare.count("Gmail.Users.Threads.get(") == 1
	assert 'Gmail.Users.Threads.get("me", threadId, { format: "full" })' in bare
	# GmailApp still reads only the message Gmail opened, through the add-on's own access token.
	assert re.findall(r"GmailApp\.getMessageById\(([^)]*)\)", bare) == ["e.gmail.messageId"] * 2
	for reach in ("getThreadById", "GmailApp.search", "getInboxThreads", "getUserLabel", "getDraft"):
		assert reach not in bare, reach
	# One trigger, hourly, for one handler; it is removed by the person's own Stop, Undo and opt-out.
	assert bare.count("ScriptApp.newTrigger(") == 1
	assert 'ScriptApp.newTrigger("onWatchTick").timeBased().everyHours(1).create()' in bare
	assert "function onWatchTick(" in code
	assert bare.count("remaining_watches === 0") == 3
