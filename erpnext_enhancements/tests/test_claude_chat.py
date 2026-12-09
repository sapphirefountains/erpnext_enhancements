"""Claude in Google Chat, first version (claude_chat, v1.895.0), bench-free.

The module's code is EXECUTED against a small ``frappe`` stub installed in ``setUpModule`` and removed in
``tearDownModule`` (own CI step, so it cannot cross-talk with another suite's stub). ``anthropic``,
``requests``, ``werkzeug`` and Frappe Assistant Core are stubbed too: none is installed in CI.

Run: python -m unittest erpnext_enhancements.tests.test_claude_chat -v

* :class:`TestGoogleToken` — an event is accepted only when its token is bound to this site's own
  Google Cloud project: a Chat-signed JWT with the project number as audience, or an add-on OIDC
  token whose email is the project's add-on service agent. Chat's own account under a URL audience is
  refused (any project's Chat app could produce one). One certificate refresh on key rotation; a
  refusal never quotes the token.
* :class:`TestAuthHook` — the ``auth_hooks`` entry signs in the gateway account only for a still-Guest
  POST to the exact event path, no ``cmd``, module on, token verified, account present; it restores
  ``form_dict`` (frappe's ``set_user`` empties it) and marks the request; anything else is untouched,
  and refusals are logged at most once per window.
* :class:`TestEvents` — both event shapes read the same way; replies go back in the event's shape; a
  space gets the "direct messages only" note; an unlinked person gets the link button; a retried
  delivery is answered once.
* :class:`TestFormatting` — Chat markup, splitting under the limit, and checklist labels built from
  doctype and record names only.
* :class:`TestLinkRules` — who may be linked to whom.
* :class:`TestAgent` — the tool loop (thinking blocks passed back unchanged, prompt caching, tools
  sorted and limited to the read-only list the person may use), error sentences, cost.
* :class:`TestSweep` — what the restart sweep does with each kind of stuck request.
* :class:`TestWiring` — hooks, the read-only tool list against the AI gate's write lists, lazy
  imports of optional packages, DocType defaults, the patch.
"""

import ast
import datetime
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

PKG = "erpnext_enhancements.claude_chat"
MODULES = (
	"constants",
	"google_token",
	"logs",
	"settings",
	"auth",
	"formatting",
	"link",
	"events",
	"agent",
	"sweep",
	"chat_api",
)
STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.utils.password",
	"frappe.model",
	"frappe.model.document",
	"requests",
	"werkzeug",
	"werkzeug.wrappers",
	"anthropic",
	"frappe_assistant_core",
	"frappe_assistant_core.core",
	"frappe_assistant_core.core.tool_registry",
)
_SAVED = {}
NOW = datetime.datetime(2026, 12, 9, 12, 0, 0)


class _Dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			return None

	def __setattr__(self, key, value):
		self[key] = value


class Thrown(Exception):
	pass


def _install_stubs():
	for name in STUBBED + tuple(f"{PKG}.{m}" for m in MODULES):
		_SAVED[name] = sys.modules.get(name)
		sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a: text
	frappe._dict = _Dict
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
	frappe.Redirect = type("Redirect", (Exception,), {})

	def whitelist(**_kw):
		return lambda fn: fn

	frappe.whitelist = whitelist

	def throw(message, exc=None):
		raise (exc or Thrown)(message)

	frappe.throw = throw
	frappe.session = _Dict(user="Guest")
	frappe.local = types.SimpleNamespace(flags=_Dict(), request=None, form_dict=_Dict(), response=_Dict())
	frappe.headers = {}
	frappe.get_request_header = lambda name, default=None: frappe.headers.get(name, default)

	def set_user(user):
		frappe.session.user = user
		frappe.local.form_dict = _Dict()  # what frappe's own set_user does

	frappe.set_user = set_user
	frappe.settings = _Dict(
		enabled=1,
		google_project_number="123456789",
		audience_type="Project number",
		allowed_domain="example.com",
		model="claude-opus-5-5",
		effort="medium",
		max_tool_rounds=3,
	)
	frappe.get_cached_doc = lambda doctype, *a: _Dict(frappe.settings)
	frappe.passwords = {"anthropic_api_key": "test-key-not-real"}
	frappe.errors = []
	frappe.users = {}
	frappe.records = {}
	frappe.enqueued = []

	class Cache:
		def __init__(self):
			self.data = {}

		def get_value(self, key):
			return self.data.get(key)

		def set_value(self, key, value, expires_in_sec=None):
			self.data[key] = value

		def delete_value(self, key):
			self.data.pop(key, None)

	frappe.cache = Cache()

	class DB:
		def __init__(self):
			self.sets = []
			self.commits = 0

		def exists(self, doctype, name=None):
			if doctype == "User":
				return name in frappe.users
			if doctype == "Claude Chat Request" and isinstance(name, dict):
				return any(r.get("message_name") == name["message_name"] for r in frappe.records.values())
			return False

		def get_value(self, doctype, filters, fields=None, as_dict=False, for_update=False):
			if doctype == "User":
				row = frappe.users.get(filters)
				if row is None:
					return None
				return _Dict(row) if as_dict else row.get(fields)
			return None

		def set_value(self, *args, **kwargs):
			self.sets.append(args)

		def commit(self):
			self.commits += 1

		def rollback(self, **_kw):
			pass

	frappe.db = DB()
	frappe.get_all = lambda *a, **k: []

	class ErrorLog(_Dict):
		def insert(self):
			frappe.errors.append(self.get("method"))

	def new_doc(doctype):
		doc = ErrorLog(doctype=doctype, flags=_Dict())
		return doc

	frappe.new_doc = new_doc
	frappe.enqueue = lambda method, **kw: frappe.enqueued.append((method, kw))

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(float(v)) if str(v or "").strip() not in ("", "None") else 0
	utils.now_datetime = lambda: NOW
	utils.get_datetime = (
		lambda v: v if isinstance(v, datetime.datetime) else datetime.datetime.fromisoformat(str(v))
	)
	utils.add_to_date = lambda d, minutes=0, hours=0: d + datetime.timedelta(minutes=minutes, hours=hours)
	utils.get_url = lambda path="": "https://erp.example.com" + (path or "")
	utils.getdate = lambda v=None: datetime.date(2026, 12, 9)
	utils.nowdate = lambda: "2026-12-09"
	utils.get_fullname = lambda user: "Pat Example"
	password = types.ModuleType("frappe.utils.password")
	password.get_decrypted_password = lambda doctype, name, field, raise_exception=True: frappe.passwords.get(
		field
	)
	utils.password = password
	frappe.utils = utils
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = type("Document", (), {})
	model.document = document

	requests = types.ModuleType("requests")
	requests.RequestException = Exception
	werkzeug = types.ModuleType("werkzeug")
	wrappers = types.ModuleType("werkzeug.wrappers")

	class Response:
		def __init__(self, data, status=200, mimetype=None):
			self.data, self.status, self.mimetype = data, status, mimetype

	wrappers.Response = Response
	werkzeug.wrappers = wrappers

	anthropic = types.ModuleType("anthropic")
	anthropic.calls = []
	anthropic.script = []

	class Messages:
		def create(self, **kwargs):
			anthropic.calls.append(json.loads(json.dumps(kwargs, default=lambda o: o.__dict__)))
			return anthropic.script.pop(0)

	class Anthropic:
		def __init__(self, **kwargs):
			self.messages = Messages()

	anthropic.Anthropic = Anthropic

	fac = types.ModuleType("frappe_assistant_core")
	fac_core = types.ModuleType("frappe_assistant_core.core")
	registry_module = types.ModuleType("frappe_assistant_core.core.tool_registry")

	class Tool:
		def __init__(self, name):
			self.name = name

		def to_mcp_format(self):
			return {
				"name": self.name,
				"description": f"{self.name} tool",
				"inputSchema": {"type": "object", "properties": {}},
			}

	class Registry:
		executed = []

		def get_available_tool_instances(self, user=None):
			return {
				n: Tool(n)
				for n in ("search_documents", "get_document", "create_document", "run_database_query")
			}

		def execute_tool(self, name, arguments):
			Registry.executed.append((frappe.session.user, name, arguments))
			return {"name": "PRJ-1", "status": "Open"}

	registry_module.get_tool_registry = lambda: Registry()
	registry_module.Registry = Registry

	for name, module in (
		("frappe", frappe),
		("frappe.utils", utils),
		("frappe.utils.password", password),
		("frappe.model", model),
		("frappe.model.document", document),
		("requests", requests),
		("werkzeug", werkzeug),
		("werkzeug.wrappers", wrappers),
		("anthropic", anthropic),
		("frappe_assistant_core", fac),
		("frappe_assistant_core.core", fac_core),
		("frappe_assistant_core.core.tool_registry", registry_module),
	):
		sys.modules[name] = module
	return frappe, anthropic, registry_module


def setUpModule():
	global frappe_stub, anthropic_stub, registry_stub, m
	frappe_stub, anthropic_stub, registry_stub = _install_stubs()
	m = types.SimpleNamespace(**{name: importlib.import_module(f"{PKG}.{name}") for name in MODULES})


def tearDownModule():
	for name in STUBBED + tuple(f"{PKG}.{x}" for x in MODULES):
		sys.modules.pop(name, None)
		if _SAVED.get(name) is not None:
			sys.modules[name] = _SAVED[name]


ADDON = "service-123456789@gcp-sa-gsuiteaddons.iam.gserviceaccount.com"


class TestGoogleToken(unittest.TestCase):
	def test_project_number_mode_expects_chats_own_signature(self):
		e = m.google_token.expectation("Project number", "", " 123456789 ")
		self.assertEqual(e["audience"], "123456789")
		self.assertEqual(e["issuers"], ("chat@system.gserviceaccount.com",))
		self.assertTrue(e["certs_url"].endswith("/chat@system.gserviceaccount.com"))
		self.assertIsNone(e["emails"])

	def test_url_mode_accepts_only_this_projects_addon_agent(self):
		e = m.google_token.expectation("HTTP endpoint URL", "https://erp.example.com/x", "123456789")
		self.assertEqual(e["emails"], frozenset({ADDON}))
		self.assertEqual(e["certs_url"], "https://www.googleapis.com/oauth2/v1/certs")

	def test_incomplete_settings_refuse(self):
		with self.assertRaises(m.google_token.TokenRejected):
			m.google_token.expectation("Project number", "", "")
		with self.assertRaises(m.google_token.TokenRejected):
			m.google_token.expectation("HTTP endpoint URL", "", "123456789")

	def test_claims(self):
		url = m.google_token.expectation("HTTP endpoint URL", "https://erp.example.com/x", "123456789")
		good = {
			"iss": "https://accounts.google.com",
			"aud": "https://erp.example.com/x",
			"email": ADDON,
			"email_verified": True,
		}
		self.assertIsNone(m.google_token.claim_problem(good, url))
		self.assertIsNotNone(
			m.google_token.claim_problem(dict(good, email="chat@system.gserviceaccount.com"), url)
		)
		self.assertIsNotNone(
			m.google_token.claim_problem(
				dict(good, email="service-999@gcp-sa-gsuiteaddons.iam.gserviceaccount.com"), url
			)
		)
		self.assertIsNotNone(m.google_token.claim_problem(dict(good, aud="https://other.example.com/x"), url))
		self.assertIsNotNone(m.google_token.claim_problem(dict(good, iss="https://evil.example.com"), url))
		self.assertIsNotNone(m.google_token.claim_problem(dict(good, email_verified=False), url))
		project = m.google_token.expectation("Project number", "", "123456789")
		self.assertIsNone(
			m.google_token.claim_problem(
				{"iss": "chat@system.gserviceaccount.com", "aud": "123456789"}, project
			)
		)
		self.assertIsNotNone(
			m.google_token.claim_problem(
				{"iss": "chat@system.gserviceaccount.com", "aud": "987654321"}, project
			)
		)
		self.assertIsNotNone(
			m.google_token.claim_problem({"iss": "accounts.google.com", "aud": "123456789"}, project)
		)

	def test_verify_passes_certs_and_audience_and_refreshes_once(self):
		project = m.google_token.expectation("Project number", "", "123456789")
		fetches, decodes = [], []

		def certs_for(url, refresh=False):
			fetches.append(refresh)
			return {"k2": "PEM"} if refresh else {"k1": "PEM"}

		def decode(token, certs, audience, clock_skew_in_seconds):
			decodes.append((dict(certs), audience))
			if "k2" not in certs:
				raise ValueError("Certificate for key id k2 not found.")
			return {"iss": "chat@system.gserviceaccount.com", "aud": audience}

		claims = m.google_token.verify("a.b.c", project, certs_for=certs_for, decode=decode)
		self.assertEqual(claims["aud"], "123456789")
		self.assertEqual(fetches, [False, True])
		self.assertEqual(decodes[-1], ({"k2": "PEM"}, "123456789"))

	def test_a_refusal_never_quotes_the_token(self):
		project = m.google_token.expectation("Project number", "", "123456789")

		def decode(token, **_kw):
			raise ValueError(f"bad token {token}")

		secret = "eyJhbGciOi.SECRETPAYLOAD.SIGNATURE"
		with self.assertRaises(m.google_token.TokenRejected) as ctx:
			m.google_token.verify(secret, project, certs_for=lambda url, refresh=False: {}, decode=decode)
		self.assertNotIn("SECRETPAYLOAD", str(ctx.exception))
		with self.assertRaises(m.google_token.TokenRejected):
			m.google_token.verify("not-a-jwt", project, certs_for=lambda *a, **k: {}, decode=decode)


class _Request:
	def __init__(self, method="POST", path="/api/method/erpnext_enhancements.claude_chat.events.receive"):
		self.method, self.path = method, path


class TestAuthHook(unittest.TestCase):
	def setUp(self):
		frappe_stub.session.user = "Guest"
		frappe_stub.local.flags = _Dict()
		frappe_stub.local.request = _Request()
		frappe_stub.local.form_dict = _Dict(type="MESSAGE")
		frappe_stub.headers = {"Authorization": "Bearer a.b.c"}
		frappe_stub.settings["enabled"] = 1
		frappe_stub.users = {m.constants.GATEWAY_USER: {"enabled": 1}}
		frappe_stub.cache.data.clear()
		frappe_stub.errors.clear()
		self.verified = []
		self._verify = m.google_token.verify
		m.google_token.verify = lambda token, expect, **k: self.verified.append((token, expect)) or {"ok": 1}

	def tearDown(self):
		m.google_token.verify = self._verify

	def test_a_verified_event_runs_as_the_gateway_with_its_form_kept(self):
		m.auth.accept_google_chat_event()
		self.assertEqual(frappe_stub.session.user, m.constants.GATEWAY_USER)
		self.assertEqual(frappe_stub.local.form_dict, {"type": "MESSAGE"})
		self.assertTrue(m.auth.is_verified())
		self.assertEqual(self.verified[0][0], "a.b.c")

	def _assert_untouched(self, user="Guest"):
		m.auth.accept_google_chat_event()
		self.assertEqual(frappe_stub.session.user, user)
		self.assertFalse(m.auth.is_verified())

	def test_other_paths_methods_and_cmd_are_untouched(self):
		frappe_stub.local.request = _Request(path="/api/method/frappe.auth.get_logged_user")
		self._assert_untouched()
		frappe_stub.local.request = _Request(
			path="/api/method/erpnext_enhancements.claude_chat.events.receive/"
		)
		self._assert_untouched()
		frappe_stub.local.request = _Request(method="GET")
		self._assert_untouched()
		frappe_stub.local.request = _Request()
		frappe_stub.local.form_dict = _Dict(cmd="frappe.client.get_list")
		self._assert_untouched()
		self.assertEqual(self.verified, [])

	def test_a_signed_in_request_is_untouched(self):
		frappe_stub.session.user = "someone@example.com"
		self._assert_untouched("someone@example.com")

	def test_no_bearer_or_module_off_is_untouched(self):
		frappe_stub.headers = {"Authorization": "token abc:def"}
		self._assert_untouched()
		frappe_stub.headers = {"Authorization": "Bearer a.b.c"}
		frappe_stub.settings["enabled"] = 0
		self._assert_untouched()
		self.assertEqual(self.verified, [])

	def test_a_rejected_token_or_missing_gateway_is_refused_and_logged_once(self):
		def reject(token, expect, **k):
			raise m.google_token.TokenRejected("unexpected audience")

		m.google_token.verify = reject
		self._assert_untouched()
		self._assert_untouched()
		self.assertEqual(frappe_stub.errors, ["Claude Chat: event refused"])
		m.google_token.verify = lambda *a, **k: {}
		frappe_stub.users = {}
		frappe_stub.cache.data.clear()
		self._assert_untouched()

	def test_the_flag_alone_is_not_enough(self):
		frappe_stub.local.flags[m.auth.VERIFIED_FLAG] = True
		frappe_stub.session.user = "someone@example.com"
		self.assertFalse(m.auth.is_verified())


def _addon(
	kind="messagePayload", text="what's on today?", space_type="DIRECT_MESSAGE", email="pat@example.com"
):
	message = {
		"name": "spaces/AAA/messages/M1",
		"text": "@Claude " + text,
		"argumentText": " " + text,
		"thread": {"name": "spaces/AAA/threads/T1"},
	}
	inner = {"space": {"name": "spaces/AAA", "spaceType": space_type}}
	if kind == "messagePayload":
		inner["message"] = message
	return {
		"chat": {
			"user": {"name": "users/42", "displayName": "Pat Example", "email": email, "type": "HUMAN"},
			kind: inner,
		}
	}


def _classic(type_="MESSAGE", text="what's on today?", space_type="DM"):
	return {
		"type": type_,
		"user": {
			"name": "users/42",
			"displayName": "Pat Example",
			"email": "Pat@Example.com",
			"type": "HUMAN",
		},
		"space": {"name": "spaces/AAA", "type": space_type},
		"message": {
			"name": "spaces/AAA/messages/M1",
			"text": text,
			"thread": {"name": "spaces/AAA/threads/T1"},
		},
	}


class TestEvents(unittest.TestCase):
	def test_both_shapes_read_the_same(self):
		a = m.events.normalize(_addon())
		c = m.events.normalize(_classic())
		for key in (
			"kind",
			"user_name",
			"display_name",
			"email",
			"space_name",
			"is_dm",
			"message_name",
			"thread_name",
			"text",
		):
			self.assertEqual(a[key], c[key], key)
		self.assertEqual((a["shape"], c["shape"]), ("addon", "classic"))
		self.assertEqual(a["text"], "what's on today?")  # argumentText, without the mention
		self.assertEqual(a["email"], "pat@example.com")

	def test_kinds_and_spaces(self):
		self.assertEqual(m.events.normalize(_addon("addedToSpacePayload"))["kind"], "added")
		self.assertEqual(m.events.normalize(_addon("removedFromSpacePayload"))["kind"], "removed")
		self.assertEqual(m.events.normalize(_classic("ADDED_TO_SPACE"))["kind"], "added")
		self.assertEqual(m.events.normalize({"type": "SOMETHING"})["kind"], "other")
		self.assertFalse(m.events.normalize(_addon(space_type="SPACE"))["is_dm"])
		self.assertFalse(m.events.normalize(_classic(space_type="ROOM"))["is_dm"])

	def test_replies_go_back_in_the_events_shape(self):
		reply = {"text": "hi"}
		addon = json.loads(m.events.respond(reply, {"shape": "addon"}).data)
		self.assertEqual(
			addon, {"hostAppDataAction": {"chatDataAction": {"createMessageAction": {"message": reply}}}}
		)
		self.assertEqual(json.loads(m.events.respond(reply, {"shape": "classic"}).data), reply)
		self.assertEqual(json.loads(m.events.respond(None, {"shape": "addon"}).data), {})

	def test_outside_domain(self):
		self.assertTrue(m.events.outside_domain({"email": "x@other.com"}, "example.com"))
		self.assertFalse(m.events.outside_domain({"email": "x@example.com"}, "example.com"))
		self.assertFalse(m.events.outside_domain({"email": ""}, "example.com"))  # Chat did not say

	def _handle(self, payload, linked=None):
		original = m.link.linked_user, m.link.issue_token
		m.link.linked_user = lambda chat_user: linked
		m.link.issue_token = lambda event: "T" * 43
		try:
			return m.events.handle(m.events.normalize(payload))
		finally:
			m.link.linked_user, m.link.issue_token = original

	def test_spaces_get_the_direct_messages_only_note(self):
		reply = self._handle(_addon(space_type="SPACE"), linked="pat@example.com")
		self.assertIn("direct messages only", reply["text"])

	def test_an_unlinked_person_gets_the_link_button(self):
		reply = self._handle(_addon(), linked=None)
		url = reply["cardsV2"][0]["card"]["sections"][0]["widgets"][0]["buttonList"]["buttons"][0]["onClick"][
			"openLink"
		]["url"]
		self.assertEqual(url, "https://erp.example.com/claude-chat-link?t=" + "T" * 43)

	def test_outside_the_domain_is_refused_before_anything_else(self):
		reply = self._handle(_addon(email="x@other.com"), linked="pat@example.com")
		self.assertIn("only help accounts in this organization", reply["text"])

	def test_a_retried_delivery_is_answered_once(self):
		frappe_stub.records = {"r1": {"message_name": "spaces/AAA/messages/M1"}}
		try:
			self.assertIsNone(self._handle(_addon(), linked="pat@example.com"))
			self.assertEqual(frappe_stub.enqueued, [])
		finally:
			frappe_stub.records = {}


class TestFormatting(unittest.TestCase):
	def test_markdown_becomes_chat_markup(self):
		text = "## Today\n**Two** visits:\n- [PRJ-1](https://erp.example.com/app/project/PRJ-1)\n* second\n```\n**keep**\n```"
		out = m.formatting.to_chat_text(text)
		self.assertIn("*Today*", out)
		self.assertIn("*Two* visits", out)
		self.assertIn("• <https://erp.example.com/app/project/PRJ-1|PRJ-1>", out)
		self.assertIn("• second", out)
		self.assertIn("```\n**keep**\n```", out)

	def test_split_keeps_every_piece_under_the_limit(self):
		text = ("para " * 50 + "\n\n") * 40
		pieces = m.formatting.split_message(text, limit=500)
		self.assertTrue(all(len(p) <= 500 for p in pieces))
		self.assertEqual(
			"".join(pieces).replace(" ", "").replace("\n", ""), text.replace(" ", "").replace("\n", "")
		)
		self.assertEqual(m.formatting.split_message("short"), ["short"])

	def test_labels_use_doctype_and_name_only(self):
		self.assertEqual(
			m.formatting.tool_label("get_document", {"doctype": "Project", "name": "PRJ-1"}),
			"Opened Project PRJ-1",
		)
		label = m.formatting.tool_label(
			"search_documents", {"doctype": "Customer", "query": "the secret thing I typed"}
		)
		self.assertEqual(label, "Searched Customer")
		self.assertEqual(
			m.formatting.tool_label("crew_who_is_free", {"date": "2026-12-09"}), "Crew who is free"
		)

	def test_checklist_and_footer(self):
		steps = [["done", "Opened Project PRJ-1"], ["running", "Listed Task"]]
		self.assertEqual(
			m.formatting.checklist(steps), "_Working on it…_\n✓ Opened Project PRJ-1\n◌ Listed Task"
		)
		self.assertEqual(m.formatting.footer(steps), "_Checked: Opened Project PRJ-1_")
		self.assertEqual(m.formatting.footer([]), "")


class TestLinkRules(unittest.TestCase):
	def problem(self, **kw):
		args = dict(
			chat_email="pat@example.com",
			chat_display_name="Pat Example",
			user="pat@example.com",
			user_email="pat@example.com",
			user_full_name="Pat Example",
			enabled=1,
			user_type="System User",
			allowed_domain="example.com",
		)
		args.update(kw)
		return m.link.link_problem(**args)

	def test_matching_email_links(self):
		self.assertIsNone(self.problem())
		self.assertIsNone(self.problem(chat_email="PAT@example.com "))

	def test_refusals(self):
		for kw in (
			{"user": "Administrator"},
			{"user": "Guest"},
			{"user": m.constants.GATEWAY_USER},
			{"enabled": 0},
			{"user_type": "Website User"},
			{"user": "pat@other.com", "user_email": "pat@other.com", "chat_email": "pat@other.com"},
			{"chat_email": "someone.else@example.com"},
		):
			with self.subTest(**kw):
				self.assertIsNotNone(self.problem(**kw))

	def test_without_a_chat_email_the_names_must_match(self):
		self.assertIsNone(self.problem(chat_email="", chat_display_name="  pat   EXAMPLE "))
		self.assertIsNotNone(self.problem(chat_email="", chat_display_name="Somebody Else"))
		self.assertIsNotNone(self.problem(chat_email="", chat_display_name=""))

	def test_a_system_manager_link_skips_only_the_name_check(self):
		self.assertIsNone(
			m.link.account_problem("pat@example.com", "pat@example.com", 1, "System User", "example.com", "")
		)
		self.assertIsNotNone(
			m.link.account_problem(
				"pat@example.com", "pat@example.com", 1, "System User", "example.com", "x@example.com"
			)
		)

	def test_the_token_is_stored_hashed(self):
		self.assertEqual(len(m.link.token_hash("abc")), 64)
		self.assertNotEqual(m.link.token_hash("abc"), "abc")


def _block(**kw):
	return types.SimpleNamespace(**kw)


def _response(stop_reason, *blocks):
	usage = types.SimpleNamespace(
		input_tokens=100, output_tokens=50, cache_read_input_tokens=1000, cache_creation_input_tokens=10
	)
	return types.SimpleNamespace(stop_reason=stop_reason, content=list(blocks), usage=usage)


class TestAgent(unittest.TestCase):
	def setUp(self):
		anthropic_stub.calls.clear()
		registry_stub.Registry.executed.clear()
		frappe_stub.session.user = "pat@example.com"
		self.progress = []
		self.reply = types.SimpleNamespace(
			progress=lambda steps: self.progress.append([list(s) for s in steps])
		)
		self.doc = _Dict(
			name="abc123",
			asker="pat@example.com",
			space="spaces/AAA",
			space_kind="Direct message",
			question="What is PRJ-1's status?",
			question_truncated=0,
		)

	def test_the_tool_loop(self):
		thinking = _block(type="thinking", thinking="", signature="sig")
		anthropic_stub.script[:] = [
			_response(
				"tool_use",
				thinking,
				_block(
					type="tool_use",
					id="t1",
					name="get_document",
					input={"doctype": "Project", "name": "PRJ-1"},
				),
			),
			_response("end_turn", _block(type="text", text="PRJ-1 is *Open*.")),
		]
		answer, usage, steps = m.agent.converse(self.doc, self.reply)
		self.assertEqual(answer, "PRJ-1 is *Open*.")
		self.assertEqual(steps, [["done", "Opened Project PRJ-1"]])
		self.assertEqual(
			registry_stub.Registry.executed,
			[("pat@example.com", "get_document", {"doctype": "Project", "name": "PRJ-1"})],
		)
		first, second = anthropic_stub.calls
		self.assertEqual(
			[t["name"] for t in first["tools"]], ["get_document", "search_documents"]
		)  # read-only, sorted
		self.assertEqual(first["model"], "claude-opus-5-5")
		self.assertEqual(first["output_config"], {"effort": "medium"})
		self.assertEqual(first["cache_control"], {"type": "ephemeral"})
		self.assertEqual(first["system"][0]["cache_control"], {"type": "ephemeral"})
		self.assertNotIn(
			"Pat Example", first["system"][0]["text"]
		)  # the cached block is the same for everyone
		self.assertIn("Pat Example", first["system"][1]["text"])
		self.assertNotIn("thinking", first)  # always on for Opus 5.5; a budget is a 400
		assistant = second["messages"][1]
		self.assertEqual(assistant["role"], "assistant")
		self.assertEqual(assistant["content"][0], {"type": "thinking", "thinking": "", "signature": "sig"})
		result = second["messages"][2]["content"][0]
		self.assertEqual(
			(result["type"], result["tool_use_id"], result["is_error"]), ("tool_result", "t1", False)
		)
		self.assertEqual(usage["cache_read_tokens"], 2000)

	def test_a_tool_outside_the_list_is_refused(self):
		text, failed = m.agent.run_tool(registry_stub.Registry(), "create_document", {}, {"get_document"})
		self.assertTrue(failed)
		self.assertEqual(registry_stub.Registry.executed, [])

	def test_long_results_are_cut(self):
		class Big:
			def execute_tool(self, name, arguments):
				return "x" * (m.constants.TOOL_RESULT_LIMIT + 10)

		text, failed = m.agent.run_tool(Big(), "get_document", {}, {"get_document"})
		self.assertFalse(failed)
		self.assertLess(len(text), m.constants.TOOL_RESULT_LIMIT + 200)

	def test_running_out_of_rounds_says_so(self):
		call = _block(type="tool_use", id="t", name="search_documents", input={"doctype": "Task"})
		anthropic_stub.script[:] = [_response("tool_use", call) for _ in range(4)]
		answer, _usage, steps = m.agent.converse(self.doc, self.reply)
		self.assertIn("couldn't finish", answer)
		self.assertEqual(len(anthropic_stub.calls), 4)  # max_tool_rounds 3, plus the last word
		nudge = anthropic_stub.calls[3]["messages"][-1]["content"][-1]
		self.assertEqual(nudge["type"], "text")

	def test_error_sentences(self):
		def err(status, **kw):
			return types.SimpleNamespace(status_code=status, **kw)

		self.assertIn(
			"spend limit",
			m.agent.friendly_error(
				err(
					429,
					body={
						"error": {
							"type": "rate_limit_error",
							"details": {"error_code": "enforced_spend_limit_reached"},
						}
					},
				)
			),
		)
		self.assertIn("busy", m.agent.friendly_error(err(429)))
		self.assertIn("billing", m.agent.friendly_error(err(402)))
		self.assertIn("refused", m.agent.friendly_error(err(401)))
		self.assertIn("trouble", m.agent.friendly_error(err(529)))
		self.assertIsNone(m.agent.friendly_error(err(400)))
		self.assertIsNone(m.agent.friendly_error(ValueError("x")))

	def test_cost(self):
		usage = {
			"model": "claude-opus-5-5",
			"input_tokens": 1_000_000,
			"output_tokens": 0,
			"cache_read_tokens": 0,
			"cache_write_tokens": 0,
		}
		self.assertEqual(m.agent.estimate_cost(usage), 4.0)
		self.assertEqual(m.agent.estimate_cost(dict(usage, model="unknown")), 0)

	def test_answer_text_notes(self):
		self.assertIn(
			"cut short", m.agent.answer_text(_response("max_tokens", _block(type="text", text="Half")))
		)
		self.assertTrue(m.agent.answer_text(_response("refusal")))


class TestSweep(unittest.TestCase):
	def row(self, status, minutes_ago, attempts=0, started_minutes_ago=None):
		row = _Dict(status=status, creation=NOW - datetime.timedelta(minutes=minutes_ago), attempts=attempts)
		if started_minutes_ago is not None:
			row.started_at = NOW - datetime.timedelta(minutes=started_minutes_ago)
		return row

	def test_decisions(self):
		self.assertIsNone(m.sweep.decide(self.row("Queued", 2), NOW))
		self.assertEqual(m.sweep.decide(self.row("Queued", 6), NOW), "requeue")
		self.assertIsNone(m.sweep.decide(self.row("Queued", 6, attempts=1), NOW))
		self.assertEqual(m.sweep.decide(self.row("Queued", 11, attempts=1), NOW), "interrupt")
		self.assertIsNone(m.sweep.decide(self.row("Running", 20, started_minutes_ago=5), NOW))
		self.assertEqual(m.sweep.decide(self.row("Running", 20, started_minutes_ago=16), NOW), "interrupt")


def _read(path):
	return (APP / path).read_text(encoding="utf-8")


def _string_set(source, name):
	tree = ast.parse(source)
	for node in tree.body:
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == name:
			value = node.value
			if isinstance(value, ast.Call):  # frozenset({...})
				value = value.args[0]
			return set(ast.literal_eval(value))
	raise AssertionError(f"{name} not found")


class TestWiring(unittest.TestCase):
	def test_hooks(self):
		hooks = _read("hooks.py")
		self.assertIn('"erpnext_enhancements.claude_chat.auth.accept_google_chat_event"', hooks)
		self.assertIn('"1-59/5 * * * *": ["erpnext_enhancements.claude_chat.sweep.sweep"]', hooks)
		self.assertIn("Claude Chat", _read("modules.txt").splitlines())

	def test_read_tools_hold_no_write(self):
		gate = _read("assistant_tools/_gate.py")
		writes = (
			_string_set(gate, "EXPLICIT_MUTATING")
			| _string_set(gate, "APP_MUTATING")
			| _string_set(gate, "DEVICE_ACTION_TOOLS")
		)
		self.assertEqual(set(m.constants.READ_TOOLS) & writes, set())
		self.assertNotIn("run_database_query", m.constants.READ_TOOLS)
		self.assertNotIn("run_python_code", m.constants.READ_TOOLS)
		readonly = _string_set(gate, "EXPLICIT_READONLY")
		fac_core = {
			"fetch",
			"generate_report",
			"get_doctype_info",
			"get_document",
			"list_documents",
			"report_list",
			"report_requirements",
			"search",
			"search_documents",
		}
		self.assertEqual(
			set(m.constants.READ_TOOLS) - readonly - fac_core,
			set(),
			"every app tool here is one the gate calls read-only",
		)
		self.assertEqual(len(set(m.constants.READ_TOOLS)), len(m.constants.READ_TOOLS))

	def test_optional_packages_are_imported_lazily(self):
		"""anthropic and Frappe Assistant Core may be missing; nothing imports assistant_tools."""
		for path in sorted((APP / "claude_chat").rglob("*.py")):
			tree = ast.parse(path.read_text(encoding="utf-8"))
			top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
			names = [a.name for n in top if isinstance(n, ast.Import) for a in n.names] + [
				n.module or "" for n in top if isinstance(n, ast.ImportFrom)
			]
			with self.subTest(path=path.name):
				self.assertFalse(
					[n for n in names if n.split(".")[0] in ("anthropic", "frappe_assistant_core", "google")]
				)
				self.assertNotIn("erpnext_enhancements.assistant_tools", path.read_text(encoding="utf-8"))

	def test_endpoints_are_post_only_and_none_is_guest(self):
		for name in ("events.py", "link.py", "settings.py"):
			source = _read(f"claude_chat/{name}")
			with self.subTest(name=name):
				self.assertNotIn("allow_guest", source)
				self.assertEqual(
					source.count("@frappe.whitelist("), source.count('@frappe.whitelist(methods=["POST"])')
				)

	def test_settings_defaults_match_the_code(self):
		doc = json.loads(_read("claude_chat/doctype/claude_chat_settings/claude_chat_settings.json"))
		fields = {f["fieldname"]: f for f in doc["fields"]}
		self.assertEqual(doc["issingle"], 1)
		self.assertEqual(fields["enabled"]["default"], "0")
		self.assertEqual(fields["model"]["default"], m.constants.DEFAULT_MODEL)
		self.assertEqual(fields["audience_type"]["default"], m.constants.AUDIENCE_URL)
		self.assertEqual(
			fields["audience_type"]["options"].split("\n"),
			[m.constants.AUDIENCE_URL, m.constants.AUDIENCE_PROJECT],
		)
		self.assertEqual(fields["effort"]["default"], "medium")
		self.assertEqual(fields["anthropic_api_key"]["fieldtype"], "Password")
		self.assertEqual(fields["service_account_key"]["fieldtype"], "Password")

	def test_one_request_per_message_and_one_row_per_chat_user(self):
		request = {
			f["fieldname"]: f
			for f in json.loads(_read("claude_chat/doctype/claude_chat_request/claude_chat_request.json"))[
				"fields"
			]
		}
		link = {
			f["fieldname"]: f
			for f in json.loads(_read("claude_chat/doctype/claude_chat_link/claude_chat_link.json"))["fields"]
		}
		self.assertEqual(request["message_name"].get("unique"), 1)
		self.assertEqual(link["chat_user"].get("unique"), 1)
		self.assertEqual(link["token_hash"].get("hidden"), 1)

	def test_the_patch(self):
		source = _read("patches/create_claude_chat_gateway_user.py")
		self.assertIn(f'GATEWAY_USER = "{m.constants.GATEWAY_USER}"', source)
		self.assertFalse(
			[n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Raise)],
			"a patch that raises aborts the deploy",
		)
		self.assertIn('"Website User"', source)
		self.assertNotIn("add_roles", source)
		self.assertIn(
			"erpnext_enhancements.patches.create_claude_chat_gateway_user", _read("patches.txt").splitlines()
		)

	def test_the_link_page_never_links_on_open(self):
		page = _read("www/claude_chat_link.py")
		self.assertNotIn("confirm(", page)
		self.assertNotIn(".save(", page)
		template = _read("www/claude-chat-link.html")
		self.assertIn('method="post"', template)
		self.assertIn('name="csrf_token"', template)
		self.assertIn('content="no-referrer"', template)


if __name__ == "__main__":
	unittest.main()
