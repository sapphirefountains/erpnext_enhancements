"""Claude in Google Chat, first version (claude_chat, v1.898.0), bench-free.

The module's code is EXECUTED against a small ``frappe`` stub installed in ``setUpModule`` and removed in
``tearDownModule`` (own CI step, so it cannot cross-talk with another suite's stub). ``anthropic``,
``requests``, ``werkzeug`` and Frappe Assistant Core are stubbed too: none is installed in CI.

Run: python -m unittest erpnext_enhancements.tests.test_claude_chat -v

* :class:`TestGoogleToken` — an event is accepted only when its token is bound to this site's own
  Google Cloud project: a Chat-signed JWT with the project number as audience, or an add-on OIDC
  token whose email is the project's add-on service agent. Chat's own account under a URL audience is
  refused (any project's Chat app could produce one). One certificate refresh on key rotation, and a
  forced refresh at most once a minute; a refusal never quotes the token.
* :class:`TestAuthHook` — the ``auth_hooks`` entry signs in the gateway account only for a still-Guest
  POST to the exact event path, no ``cmd``, module on, token verified, account present and enabled;
  it restores ``form_dict`` (frappe's ``set_user`` empties it) and marks the request; anything else
  is untouched, and refusals are logged at most once per window.
* :class:`TestEvents` — both event shapes read the same way; replies go back in the event's shape; a
  space gets the "direct messages only" note; with a domain set, no email means no; an unlinked
  person gets the link button, a person with Assistant Access off a plain refusal; one question in
  flight per person and an hourly cap; a retried delivery is answered once.
* :class:`TestFormatting` — Chat markup, splitting under the limit, and checklist labels built from
  doctype and record names only.
* :class:`TestLinkRules` and :class:`TestLinkCheck` — who may be linked to whom (email only, never by
  display name; Assistant Access required), what every event checks again, and a dead link going back
  to Pending so its person can link again.
* :class:`TestAgent` — the tool loop (thinking blocks passed back unchanged, prompt caching, tools
  sorted and limited to the read-only list the person may use), the time budget, the answer recorded
  before it is posted, error sentences, cost.
* :class:`TestSweep` — what the restart sweep does with each kind of stuck request; a request whose job
  RQ still holds is left alone; an interrupt loses to a job that moved the request on; the purge.
* :class:`TestWiring` — hooks, the read-only tool list against the AI gate's write lists and without
  the tools that spend money, lazy imports of optional packages, DocType defaults and permissions, the
  patches and the re-runnable gateway, the gateway's address (never ``.invalid``, which frappe 16.63
  refuses outside its own tests) and its move from v1.898.0's, the owner's email.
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
	"gateway",
	"doctype.claude_chat_link.claude_chat_link",
	"doctype.claude_chat_settings.claude_chat_settings",
)
STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.utils.password",
	"frappe.utils.background_jobs",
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
	frappe.records = {}  # Claude Chat Request rows by name
	frappe.links = {}  # Claude Chat Link rows by name
	frappe.enqueued = []
	frappe.inserted = []
	frappe.sent = []
	frappe.live_jobs = set()
	frappe.user_fields = {"assistant_enabled"}  # Custom Fields on User (FAC installed)
	frappe.get_meta = lambda doctype: types.SimpleNamespace(has_field=lambda f: f in frappe.user_fields)
	frappe.sendmail = lambda **kw: frappe.sent.append(kw)

	def _matches(row, filters):
		for key, want in filters.items():
			have = row.get(key)
			if isinstance(want, list) and want[0] == "in":
				if have not in want[1]:
					return False
			elif isinstance(want, list) and want[0] == ">":
				if not have or have <= want[1]:
					return False
			elif have != want:
				return False
		return True

	frappe._matches = _matches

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
			self.deletes = []
			self.commits = 0

		def exists(self, doctype, name=None):
			if doctype == "User":
				return name in frappe.users
			if doctype == "Claude Chat Request" and isinstance(name, dict):
				return any(_matches(r, name) for r in frappe.records.values())
			return False

		def count(self, doctype, filters=None):
			rows = frappe.records.values() if doctype == "Claude Chat Request" else ()
			return sum(1 for r in rows if _matches(r, filters or {}))

		def get_value(self, doctype, filters, fields=None, as_dict=False, for_update=False):
			if doctype == "User":
				row = frappe.users.get(filters)
				if row is None:
					return None
				return _Dict(row) if as_dict else row.get(fields)
			table = {"Claude Chat Link": frappe.links, "Claude Chat Request": frappe.records}.get(doctype)
			if table is None:
				return None
			if isinstance(filters, dict):
				found = [dict(r, name=n) for n, r in table.items() if _matches(r, filters)]
				row = found[0] if found else None
			else:
				row = dict(table[filters], name=filters) if filters in table else None
			if row is None:
				return None
			if as_dict or isinstance(fields, list):
				return _Dict({f: row.get(f) for f in fields}) if as_dict else [row.get(f) for f in fields]
			return row.get(fields)

		def set_value(self, *args, **kwargs):
			self.sets.append(args)

		def sql(self, query, values=(), as_dict=False):
			# Only events.lock_asker's locking read goes through here.
			assert "`tabClaude Chat Link`" in query and query.endswith("for update"), query
			rows = [r for r in frappe.links.values() if r.get("chat_user") == values[0]]
			return [_Dict(user=r.get("user"), status=r.get("status")) for r in rows]

		def delete(self, doctype, filters=None):
			self.deletes.append((doctype, filters))

		def commit(self):
			self.commits += 1

		def rollback(self, **_kw):
			pass

	frappe.db = DB()
	frappe.get_all = lambda *a, **k: []

	class Doc(_Dict):
		def insert(self):
			if self.doctype == "Error Log":
				frappe.errors.append(self.get("method"))
				return
			self.setdefault("name", f"NEW-{len(frappe.inserted) + 1}")
			frappe.inserted.append(self)

		def save(self):
			frappe.inserted.append(self)

		def db_set(self, key, value):
			self[key] = value

	def new_doc(doctype):
		return Doc(doctype=doctype, flags=_Dict())

	def get_doc(doctype, name):
		if doctype == "Claude Chat Link":
			doc = Doc(frappe.links[name], doctype=doctype, name=name, flags=_Dict())
			return doc
		raise KeyError(name)

	frappe.new_doc = new_doc
	frappe.get_doc = get_doc
	frappe.enqueue = lambda method, **kw: frappe.enqueued.append((method, kw))

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v: int(float(v)) if str(v or "").strip() not in ("", "None") else 0
	utils.now_datetime = lambda: NOW
	utils.get_datetime = (
		lambda v: v if isinstance(v, datetime.datetime) else datetime.datetime.fromisoformat(str(v))
	)
	utils.add_to_date = lambda d, minutes=0, hours=0, days=0: d + datetime.timedelta(
		minutes=minutes, hours=hours, days=days
	)
	utils.format_datetime = lambda v: str(v)
	utils.get_url = lambda path="": "https://erp.example.com" + (path or "")
	utils.getdate = lambda v=None: datetime.date(2026, 12, 9)
	utils.nowdate = lambda: "2026-12-09"
	utils.get_fullname = lambda user: "Pat Example"
	password = types.ModuleType("frappe.utils.password")
	password.get_decrypted_password = lambda doctype, name, field, raise_exception=True: frappe.passwords.get(
		field
	)
	utils.password = password
	background_jobs = types.ModuleType("frappe.utils.background_jobs")

	def is_job_enqueued(job_id):
		if job_id == "raise":
			raise ConnectionError("redis down")
		return job_id in frappe.live_jobs

	background_jobs.is_job_enqueued = is_job_enqueued
	utils.background_jobs = background_jobs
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
		("frappe.utils.background_jobs", background_jobs),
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
	m = types.SimpleNamespace(
		**{name.split(".")[-1]: importlib.import_module(f"{PKG}.{name}") for name in MODULES}
	)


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

	def test_a_forced_refresh_happens_at_most_once_a_minute(self):
		"""A token naming a made-up key id must not make every request fetch Google's certificates."""
		fetched = []

		class Response:
			def raise_for_status(self):
				pass

			def json(self):
				return {"k1": "PEM"}

		requests = sys.modules["requests"]
		requests.get = lambda url, timeout=None: fetched.append(url) or Response()
		frappe_stub.cache.data.clear()
		try:
			url = m.constants.CHAT_CERTS_URL
			m.google_token.fetch_certs(url)
			m.google_token.fetch_certs(url)
			self.assertEqual(len(fetched), 1)  # cached
			m.google_token.fetch_certs(url, refresh=True)
			self.assertEqual(len(fetched), 2)  # a real rotation is still picked up
			for _ in range(5):
				self.assertEqual(m.google_token.fetch_certs(url, refresh=True), {"k1": "PEM"})
			self.assertEqual(len(fetched), 2)  # within the minute: the cached copy
			frappe_stub.cache.delete_value("claude_chat_certs_refreshed|" + url)  # a minute later
			m.google_token.fetch_certs(url, refresh=True)
			self.assertEqual(len(fetched), 3)
		finally:
			del requests.get
			frappe_stub.cache.data.clear()

	def test_a_failed_fetch_is_remembered_briefly_and_still_refuses(self):
		"""A Google outage must not cost every event the 5-second timeout. Fails closed throughout."""
		fetched, down = [], [True]

		class Response:
			def raise_for_status(self):
				if down[0]:
					raise ConnectionError("503")

			def json(self):
				return {"k1": "PEM"}

		requests = sys.modules["requests"]
		requests.get = lambda url, timeout=None: fetched.append(url) or Response()
		frappe_stub.cache.data.clear()
		url = m.constants.CHAT_CERTS_URL
		expect = m.google_token.expectation("Project number", "", "123456789")
		try:
			for _ in range(5):
				with self.assertRaises(m.google_token.TokenRejected):
					m.google_token.fetch_certs(url)
			self.assertEqual(len(fetched), 1)  # one try, then refusals without a fetch
			# verify() passes the reason through, so the Error Log says what happened.
			with self.assertRaises(m.google_token.TokenRejected) as raised:
				m.google_token.verify("a.b.c", expect, decode=lambda *a, **k: {})
			self.assertIn("could not be fetched", str(raised.exception))
			self.assertEqual(len(fetched), 1)
			# 30 seconds later, Google is back: the next event fetches and succeeds.
			frappe_stub.cache.delete_value("claude_chat_certs_failed|" + url)
			down[0] = False
			self.assertEqual(m.google_token.fetch_certs(url), {"k1": "PEM"})
			self.assertEqual(len(fetched), 2)
			# A refresh that fails keeps the copy already held, and the next refresh waits too.
			down[0] = True
			frappe_stub.cache.delete_value("claude_chat_certs_refreshed|" + url)
			with self.assertRaises(m.google_token.TokenRejected):
				m.google_token.fetch_certs(url, refresh=True)
			frappe_stub.cache.delete_value("claude_chat_certs_refreshed|" + url)
			self.assertEqual(m.google_token.fetch_certs(url, refresh=True), {"k1": "PEM"})
			self.assertEqual(len(fetched), 3)
		finally:
			del requests.get
			frappe_stub.cache.data.clear()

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
		frappe_stub.users = {m.constants.GATEWAY_USER: {"enabled": 1, "user_type": "Website User"}}
		frappe_stub.cache.data.clear()
		frappe_stub.errors.clear()
		self.verified = []
		self._verify = m.google_token.verify
		m.google_token.verify = lambda token, expect, **k: self.verified.append((token, expect)) or {"ok": 1}
		self.roles = []  # the gateway's tabHas Role rows
		self._get_all = frappe_stub.get_all

		def get_all(doctype, filters=None, pluck=None, limit=None, **_kw):
			if doctype != "Has Role":
				return []
			self.assertEqual((filters["parenttype"], filters["parent"]), ("User", m.constants.GATEWAY_USER))
			found = [r for r in self.roles if r not in filters["role"][1]]
			return found[:limit] if limit else found

		frappe_stub.get_all = get_all

	def tearDown(self):
		m.google_token.verify = self._verify
		frappe_stub.get_all = self._get_all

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

	def test_a_disabled_gateway_switches_the_module_off(self):
		frappe_stub.users = {m.constants.GATEWAY_USER: {"enabled": 0}}
		reasons, original = [], m.auth._log_refusal
		m.auth._log_refusal = reasons.append
		try:
			self._assert_untouched()
		finally:
			m.auth._log_refusal = original
		self.assertEqual(len(self.verified), 1)  # the token was good; the account decided it
		self.assertIn("missing or disabled", reasons[0])

	def test_the_retired_address_is_never_signed_in(self):
		"""The v1.898.0 account is not the gateway, even enabled and roleless: the hook wants exactly one name."""
		frappe_stub.users = {m.constants.RETIRED_GATEWAY_USER: {"enabled": 1, "user_type": "Website User"}}
		reasons, original = [], m.auth._log_refusal
		m.auth._log_refusal = reasons.append
		try:
			self._assert_untouched()
		finally:
			m.auth._log_refusal = original
		self.assertIn("missing or disabled", reasons[0])
		self.assertIn(m.constants.RETIRED_GATEWAY_USER, m.constants.NEVER_LINKED)

	def test_the_gateway_must_stay_a_roleless_website_user(self):
		"""Fails closed if anyone ever gives the gateway account a role or makes it a System User."""
		reasons, original = [], m.auth._log_refusal
		m.auth._log_refusal = reasons.append
		try:
			for change, roles, reason in (
				({"user_type": "System User"}, [], "not a Website User"),
				({}, ["Customer"], "has a role"),
				({}, ["All", "Guest", "Supplier"], "has a role"),
			):
				with self.subTest(change=change, roles=roles):
					frappe_stub.session.user = "Guest"
					frappe_stub.users = {
						m.constants.GATEWAY_USER: dict({"enabled": 1, "user_type": "Website User"}, **change)
					}
					self.roles = roles
					self._assert_untouched()
					self.assertIn(reason, reasons[-1])
			# The implicit roles are not roles anyone gave it.
			frappe_stub.users = {m.constants.GATEWAY_USER: {"enabled": 1, "user_type": "Website User"}}
			self.roles = ["All", "Guest"]
			m.auth.accept_google_chat_event()
			self.assertEqual(frappe_stub.session.user, m.constants.GATEWAY_USER)
			self.assertIsNone(m.auth.gateway_problem())
		finally:
			m.auth._log_refusal = original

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
		self.assertFalse(m.events.outside_domain({"email": "X@Example.com"}, "example.com"))
		# With a domain set, an event that names no email is refused, not trusted.
		self.assertTrue(m.events.outside_domain({"email": ""}, "example.com"))
		self.assertTrue(m.events.outside_domain({}, "example.com"))
		self.assertFalse(m.events.outside_domain({"email": ""}, ""))

	def setUp(self):
		frappe_stub.records = {}
		# The row queue_question locks: the asker's link (link.check itself is replaced in _handle).
		frappe_stub.links = {"L1": {"chat_user": "users/42", "status": "Linked", "user": "pat@example.com"}}
		frappe_stub.inserted.clear()
		frappe_stub.enqueued.clear()
		frappe_stub.db.sets.clear()
		self.tokens = []

	def tearDown(self):
		frappe_stub.records = {}
		frappe_stub.links = {}
		frappe_stub.settings.pop("max_questions_per_hour", None)
		for name in ("sql", "commit", "exists"):
			frappe_stub.db.__dict__.pop(name, None)  # a test's wrapper over the stub's own method

	def _handle(self, payload, linked=None, refusal=None):
		original = m.link.check, m.link.issue_token
		m.link.check = lambda chat_user: (linked, refusal)
		m.link.issue_token = lambda event: self.tokens.append(event) or "T" * 43
		try:
			return m.events.handle(m.events.normalize(payload))
		finally:
			m.link.check, m.link.issue_token = original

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

	def test_no_email_with_a_domain_set_is_refused(self):
		# Linked (in the Desk, say) makes no difference: no email, no answer.
		reply = self._handle(_addon(email=""), linked="pat@example.com")
		self.assertIn("only help accounts in this organization", reply["text"])
		self.assertEqual(frappe_stub.inserted, [])

	def test_a_retried_delivery_is_answered_once(self):
		frappe_stub.records = {"r1": {"message_name": "spaces/AAA/messages/M1"}}
		self.assertIsNone(self._handle(_addon(), linked="pat@example.com"))
		self.assertEqual(frappe_stub.enqueued, [])

	def test_assistant_access_off_gets_a_plain_refusal_and_no_link(self):
		for payload in (_addon(), _addon("addedToSpacePayload")):
			with self.subTest(kind=payload["chat"].keys()):
				reply = self._handle(
					payload, refusal="Assistant Access is turned off for your ERPNext account."
				)
				self.assertEqual(reply, {"text": "Assistant Access is turned off for your ERPNext account."})
		self.assertEqual(self.tokens, [])  # no link button, no token
		self.assertEqual(frappe_stub.inserted, [])

	def test_unlink_still_works_with_access_off(self):
		reply = self._handle(_addon(text="unlink"), refusal="Assistant Access is turned off.")
		self.assertIn("no longer linked", reply["text"])
		self.assertEqual(frappe_stub.db.sets[-1][-1], "Revoked")

	def _queue(self, payload=None, post=None):
		original = m.chat_api.create_message, m.chat_api.client_message_id
		m.chat_api.create_message = post or (lambda *a, **k: {"name": "spaces/AAA/messages/W1"})
		m.chat_api.client_message_id = lambda name: "client-" + name.lower()
		try:
			return self._handle(payload or _addon(), linked="pat@example.com")
		finally:
			m.chat_api.create_message, m.chat_api.client_message_id = original

	def test_a_question_is_recorded_and_queued_within_the_job_limits(self):
		self.assertIsNone(self._queue())
		self.assertEqual(len(frappe_stub.inserted), 1)
		method, kw = frappe_stub.enqueued[0]
		self.assertEqual(method, "erpnext_enhancements.claude_chat.agent.run")
		self.assertEqual(
			(kw["queue"], kw["timeout"], kw["job_id"], kw["deduplicate"]),
			("long", 600, "claude_chat::NEW-1", True),
		)
		self.assertGreater(
			m.constants.JOB_TIMEOUT_SECONDS, m.constants.ANSWER_SECONDS + m.constants.CALL_TIMEOUT_SECONDS
		)

	def test_one_question_in_flight_per_person(self):
		for status in ("Queued", "Running"):
			with self.subTest(status=status):
				frappe_stub.records = {"r1": {"asker": "pat@example.com", "status": status, "creation": NOW}}
				reply = self._queue()
				self.assertIn("still working on your last question", reply["text"])
		self.assertEqual((frappe_stub.inserted, frappe_stub.enqueued), ([], []))
		# Somebody else's question does not hold this person up.
		frappe_stub.records = {"r1": {"asker": "sam@example.com", "status": "Running", "creation": NOW}}
		self.assertIsNone(self._queue())

	def test_the_hourly_cap(self):
		frappe_stub.settings["max_questions_per_hour"] = 2
		recent = NOW - datetime.timedelta(minutes=30)
		old = NOW - datetime.timedelta(minutes=90)
		frappe_stub.records = {
			"r1": {"asker": "pat@example.com", "status": "Answered", "creation": recent},
			"r2": {"asker": "pat@example.com", "status": "Failed", "creation": old},
		}
		self.assertIsNone(self._queue())  # one in the last hour
		frappe_stub.records["r3"] = {"asker": "pat@example.com", "status": "Answered", "creation": recent}
		frappe_stub.inserted.clear()
		frappe_stub.enqueued.clear()
		reply = self._queue(_addon(text="and another"))
		self.assertIn("2 questions in the last hour", reply["text"])
		self.assertEqual((frappe_stub.inserted, frappe_stub.enqueued), ([], []))

	def test_a_blank_hourly_setting_means_the_default(self):
		self.assertEqual(m.settings.get().questions_per_hour, m.constants.DEFAULT_QUESTIONS_PER_HOUR)

	def test_the_limits_are_checked_under_a_lock_per_asker(self):
		"""Two messages a second apart: the second waits for the asker's lock, and only then reads, so it
		sees the request the first one recorded and committed while it waited."""
		db, order = frappe_stub.db, []
		sql, commit, exists = db.sql, db.commit, db.exists

		def locking_sql(query, values=(), as_dict=False):
			order.append(("lock", values))
			# The first message's request, committed while this one waited for the lock.
			frappe_stub.records["r1"] = {"asker": "pat@example.com", "status": "Queued", "creation": NOW}
			return sql(query, values, as_dict)

		db.sql = locking_sql
		db.commit = lambda: order.append("commit") or commit()
		db.exists = lambda doctype, name=None: order.append("read") or exists(doctype, name)
		reply = self._queue()
		self.assertIn("still working on your last question", reply["text"])
		# A commit, then the lock as the very next statement, then the reads: their REPEATABLE READ
		# snapshot is taken once the lock is held.
		self.assertEqual(order[:3], ["commit", ("lock", ("users/42",)), "read"])
		self.assertEqual((frappe_stub.inserted, frappe_stub.enqueued), ([], []))

	def test_the_lock_is_held_through_the_insert_and_released_before_the_chat_post(self):
		db, order = frappe_stub.db, []
		commit = db.commit
		db.commit = lambda: order.append(f"commit after {len(frappe_stub.inserted)} insert(s)") or commit()

		def post(*a, **k):
			order.append("post")
			return {"name": "spaces/AAA/messages/W1"}

		self.assertIsNone(self._queue(post=post))
		self.assertEqual(order, ["commit after 0 insert(s)", "commit after 1 insert(s)", "post"])
		self.assertEqual(len(frappe_stub.enqueued), 1)

	def test_unlinked_while_waiting_for_the_lock(self):
		for row in ({"status": "Revoked"}, {"user": "sam@example.com"}):
			with self.subTest(**row):
				self.setUp()
				frappe_stub.links["L1"].update(row)
				reply = self._queue()
				self.assertIn("just unlinked", reply["text"])
				self.assertEqual(frappe_stub.inserted, [])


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
			user="pat@example.com",
			user_email="pat@example.com",
			enabled=1,
			user_type="System User",
			allowed_domain="example.com",
			assistant_enabled=1,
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
			{"assistant_enabled": 0},
			{"assistant_enabled": None},
		):
			with self.subTest(**kw):
				self.assertIsNotNone(self.problem(**kw))

	def test_without_a_chat_email_the_page_never_links(self):
		"""No match by display name: anyone can set theirs to a colleague's."""
		self.assertIsNotNone(self.problem(chat_email=""))
		# Nor is a System Manager a way round it: an event with no email is refused before the link is
		# read (TestEvents.test_no_email_with_a_domain_set_is_refused), so a Desk link cannot serve them.
		self.assertNotIn("System Manager", self.problem(chat_email=""))
		import inspect

		self.assertNotIn("chat_display_name", inspect.signature(m.link.link_problem).parameters)
		self.assertNotIn("_normal", vars(m.link))

	def test_the_module_cannot_be_enabled_without_an_allowed_domain(self):
		"""What makes "no email, no answer" hold for everyone: while Claude Chat is on, a domain is set."""
		doc = m.claude_chat_settings.ClaudeChatSettings()
		doc.__dict__.update(
			enabled=1,
			google_project_number="123456789",
			audience_type="Project number",
			endpoint_url="",
			allowed_domain="",
			anthropic_api_key="not-a-real-key",
			effort="medium",
			max_tool_rounds=8,
		)
		with self.assertRaises(Thrown) as raised:
			doc.validate()
		self.assertIn("the allowed email domain", str(raised.exception))
		doc.allowed_domain = "@Example.com"
		doc.validate()
		self.assertEqual(doc.allowed_domain, "example.com")

	def test_a_system_manager_link_needs_no_chat_email_but_does_need_assistant_access(self):
		ok = ("pat@example.com", "pat@example.com", 1, "System User", "example.com")
		self.assertIsNone(m.link.account_problem(*ok, "", 1))
		self.assertIsNotNone(m.link.account_problem(*ok, "x@example.com", 1))
		self.assertIn("Assistant Access", m.link.account_problem(*ok, "", 0))

	def test_the_token_is_stored_hashed(self):
		self.assertEqual(len(m.link.token_hash("abc")), 64)
		self.assertNotEqual(m.link.token_hash("abc"), "abc")


class TestLinkCheck(unittest.TestCase):
	"""``link.check``, which every event and the job apply: who may use Claude right now."""

	def setUp(self):
		frappe_stub.user_fields = {"assistant_enabled"}
		frappe_stub.users = {
			"pat@example.com": {
				"name": "pat@example.com",
				"email": "pat@example.com",
				"enabled": 1,
				"user_type": "System User",
				"assistant_enabled": 1,
			}
		}
		frappe_stub.links = {
			"L1": {
				"chat_user": "users/42",
				"status": "Linked",
				"user": "pat@example.com",
				"chat_email": "pat@example.com",
			}
		}
		frappe_stub.inserted.clear()

	def tearDown(self):
		frappe_stub.links = {}
		frappe_stub.users = {}
		frappe_stub.user_fields = {"assistant_enabled"}

	def test_a_qualifying_link(self):
		self.assertEqual(m.link.check("users/42"), ("pat@example.com", None))

	def test_assistant_access_off_is_a_refusal_not_a_link(self):
		frappe_stub.users["pat@example.com"]["assistant_enabled"] = 0
		user, refusal = m.link.check("users/42")
		self.assertIsNone(user)
		self.assertIn("Assistant Access", refusal)

	def test_without_frappe_assistant_core_nobody_qualifies(self):
		frappe_stub.user_fields = set()
		self.assertIsNone(m.link.check("users/42")[0])

	def test_an_account_that_stopped_qualifying_is_offered_a_new_link(self):
		for change in ({"enabled": 0}, {"user_type": "Website User"}, {"email": "pat@other.com"}):
			with self.subTest(**change):
				self.setUp()
				frappe_stub.users["pat@example.com"].update(change)
				self.assertEqual(m.link.check("users/42"), (None, None))
		self.assertEqual(m.link.check("users/99"), (None, None))  # never linked

	def test_a_new_token_puts_a_dead_link_back_to_pending(self):
		frappe_stub.users["pat@example.com"]["enabled"] = 0
		token = m.link.issue_token(
			{
				"user_name": "users/42",
				"display_name": "Pat",
				"email": "pat@example.com",
				"space_name": "spaces/AAA",
			}
		)
		saved = frappe_stub.inserted[-1]
		self.assertEqual((saved.status, saved.user, saved.linked_on), ("Pending", None, None))
		self.assertEqual(saved.token_hash, m.link.token_hash(token))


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

	def test_the_answer_budget(self):
		"""Each call is given at most what is left; near the end Claude is told to answer; then it stops."""
		ticks = iter([0, 0, 250, 300, 330, 345])
		original = m.agent._clock
		m.agent._clock = lambda: next(ticks)
		call = _block(type="tool_use", id="t", name="search_documents", input={"doctype": "Task"})
		anthropic_stub.script[:] = [_response("tool_use", call) for _ in range(3)]
		try:
			answer, _usage, steps = m.agent.converse(self.doc, self.reply)
		finally:
			m.agent._clock = original
		self.assertIn("took longer", answer)
		self.assertEqual([c["timeout"] for c in anthropic_stub.calls], [90, 60])
		nudge = anthropic_stub.calls[1]["messages"][-1]["content"][-1]
		self.assertIn("nearly up", nudge["text"])
		self.assertEqual(len(steps), 2)

	def test_the_job_checks_the_link_again_with_its_own_sentence_for_access_off(self):
		"""The question may wait in the queue while the account changes. Access turned off gets its own
		sentence: "no longer linked ... link it" would send the person to relink, which cannot help."""
		doc = _Dict(self.doc, chat_user="users/42")
		original = m.link.check
		try:
			m.link.check = lambda chat_user: (None, m.link.assistant_off_text())
			with self.assertRaises(m.agent.NotReady) as raised:
				m.agent._linked_asker(doc)
			self.assertIn("Assistant Access is turned off", str(raised.exception))
			self.assertNotIn("link", str(raised.exception))
			for found in ((None, None), ("sam@example.com", None)):
				m.link.check = lambda chat_user, found=found: found
				with self.assertRaises(m.agent.NotReady) as raised:
					m.agent._linked_asker(doc)
				self.assertIn("no longer linked", str(raised.exception))
			m.link.check = lambda chat_user: ("pat@example.com", None)
			self.assertEqual(m.agent._linked_asker(doc), "pat@example.com")
		finally:
			m.link.check = original

	def test_the_answer_is_recorded_before_it_is_posted(self):
		order = []

		class Reply:
			def __init__(self, doc):
				pass

			def final(self, text, steps):
				order.append(("posted", text))
				return self.ok

		saved = {
			k: getattr(m.agent, k) for k in ("_claim", "_linked_asker", "converse", "_finish", "LiveReply")
		}
		m.agent._claim = lambda request: _Dict(name=request)
		m.agent._linked_asker = lambda doc: "pat@example.com"
		m.agent.converse = lambda doc, reply: ("PRJ-1 is Open.", None, [])
		m.agent._finish = lambda doc, status, **kw: order.append(("recorded", status))
		m.agent.LiveReply = Reply
		frappe_stub.db.sets.clear()
		try:
			Reply.ok = True
			m.agent.run("R1")
			self.assertEqual(order, [("recorded", "Answered"), ("posted", "PRJ-1 is Open.")])
			self.assertEqual(frappe_stub.db.sets, [])
			Reply.ok = False  # Chat could not be reached: the record says so
			m.agent.run("R2")
			self.assertEqual(frappe_stub.db.sets[-1][:3], ("Claude Chat Request", "R2", "error"))
		finally:
			for k, v in saved.items():
				setattr(m.agent, k, v)
			frappe_stub.session.user = "pat@example.com"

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

	def setUp(self):
		frappe_stub.records = {}
		frappe_stub.live_jobs = set()
		frappe_stub.db.sets.clear()
		frappe_stub.db.deletes.clear()
		self.told = []
		self._chat = m.chat_api.update_message, m.chat_api.create_message
		m.chat_api.update_message = lambda name, body: self.told.append(name)
		m.chat_api.create_message = lambda space, body, **k: self.told.append(space)
		self._get_all = frappe_stub.get_all

	def tearDown(self):
		m.chat_api.update_message, m.chat_api.create_message = self._chat
		frappe_stub.get_all = self._get_all
		frappe_stub.records = {}
		frappe_stub.live_jobs = set()

	def _sweep(self, *rows):
		frappe_stub.get_all = lambda *a, **k: [_Dict(r) for r in rows]
		m.sweep.sweep()

	def test_a_request_whose_job_rq_still_holds_is_left_alone(self):
		"""With one worker a question can wait a long time; old is not the same as dead."""
		frappe_stub.live_jobs = {"claude_chat::R1", "claude_chat::R2"}
		frappe_stub.records = {"R1": {"status": "Queued"}, "R2": {"status": "Running"}}
		self._sweep(
			dict(self.row("Queued", 60, attempts=1), name="R1", reply_message="spaces/AAA/messages/W1"),
			dict(
				self.row("Running", 60, started_minutes_ago=30),
				name="R2",
				reply_message="spaces/AAA/messages/W2",
			),
		)
		self.assertEqual((frappe_stub.db.sets, self.told), ([], []))

	def test_rq_that_cannot_be_asked_counts_as_alive(self):
		self.assertFalse(m.sweep.job_alive("R9"))
		original = m.events.job_id
		m.events.job_id = lambda request: "raise"
		try:
			self.assertTrue(m.sweep.job_alive("R1"))
		finally:
			m.events.job_id = original

	def test_an_interrupt_loses_to_a_job_that_moved_the_request_on(self):
		frappe_stub.records = {"R1": {"status": "Running"}}  # claimed after the sweep read it
		self._sweep(
			dict(self.row("Queued", 11, attempts=1), name="R1", reply_message="spaces/AAA/messages/W1")
		)
		self.assertEqual((frappe_stub.db.sets, self.told), ([], []))
		frappe_stub.records = {"R1": {"status": "Answered"}}  # finished: its answer stays
		self._sweep(
			dict(
				self.row("Running", 30, started_minutes_ago=20),
				name="R1",
				reply_message="spaces/AAA/messages/W1",
			)
		)
		self.assertEqual((frappe_stub.db.sets, self.told), ([], []))

	def test_a_dead_request_is_interrupted_and_the_person_told(self):
		frappe_stub.records = {"R1": {"status": "Queued"}}
		self._sweep(
			dict(self.row("Queued", 11, attempts=1), name="R1", reply_message="spaces/AAA/messages/W1")
		)
		self.assertEqual(frappe_stub.db.sets[-1][1], "R1")
		self.assertEqual(frappe_stub.db.sets[-1][2]["status"], "Interrupted")
		self.assertEqual(self.told, ["spaces/AAA/messages/W1"])

	def test_purge_deletes_only_finished_requests_past_the_retention(self):
		m.sweep.purge()
		doctype, filters = frappe_stub.db.deletes[-1]
		self.assertEqual(doctype, "Claude Chat Request")
		self.assertEqual(filters["status"], ["in", ["Answered", "Failed", "Interrupted"]])
		self.assertEqual(filters["creation"], ["<", NOW - datetime.timedelta(days=90)])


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
		daily = hooks[hooks.index('"daily": [') :]
		self.assertIn('"erpnext_enhancements.claude_chat.sweep.purge",', daily[: daily.index("]")])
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

	def test_read_tools_that_spend_money_or_queue_work_are_left_out(self):
		for name in (
			"generate_report",  # can queue a Prepared Report
			"supplier_search",  # Gemini
			"item_naming_suggest",  # Gemini
			"crew_day_route",  # Google Routes
			"crew_schedule_suggestions",  # Google Routes
		):
			self.assertNotIn(name, m.constants.READ_TOOLS)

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
		# A blank field on a Single is the normal state of a page nobody saved: the code's default is
		# what applies, so the JSON must not promise anything else.
		self.assertEqual(fields["max_tool_rounds"]["default"], str(m.constants.DEFAULT_TOOL_ROUNDS))
		self.assertEqual(
			fields["max_questions_per_hour"]["default"], str(m.constants.DEFAULT_QUESTIONS_PER_HOUR)
		)
		self.assertEqual(fields["retention_days"]["default"], str(m.constants.DEFAULT_RETENTION_DAYS))
		blank = m.settings.get()
		frappe_stub.settings["max_tool_rounds"], saved = None, frappe_stub.settings["max_tool_rounds"]
		try:
			blank = m.settings.get()
		finally:
			frappe_stub.settings["max_tool_rounds"] = saved
		self.assertEqual(
			(blank.max_tool_rounds, blank.questions_per_hour, blank.retention_days),
			(
				m.constants.DEFAULT_TOOL_ROUNDS,
				m.constants.DEFAULT_QUESTIONS_PER_HOUR,
				m.constants.DEFAULT_RETENTION_DAYS,
			),
		)

	def test_requests_cannot_be_shared_emailed_exported_or_printed(self):
		doc = json.loads(_read("claude_chat/doctype/claude_chat_request/claude_chat_request.json"))
		for perm in doc["permissions"]:
			for right in ("share", "email", "export", "print"):
				self.assertFalse(perm.get(right), (perm["role"], right))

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
		move = _read("patches/move_claude_chat_gateway_to_test_address.py")
		gateway = _read("claude_chat/gateway.py")
		self.assertIn("from erpnext_enhancements.claude_chat.gateway import ensure", source)
		self.assertIn("from erpnext_enhancements.claude_chat.gateway import ensure, retire_old_address", move)
		body = move[move.index("def execute") :]
		self.assertLess(body.index("ensure()"), body.index("retire_old_address()"))  # new account first
		for name, code in (("patch", source), ("move patch", move), ("gateway.py", gateway)):
			with self.subTest(name=name):
				self.assertFalse(
					[n for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Raise)],
					"a patch that raises aborts the deploy; bench execute re-runs a method that raises",
				)
		# No roles, so frappe makes it a Website User itself; it never writes user_type (portals' rule).
		written = {n.attr for n in ast.walk(ast.parse(gateway)) if isinstance(n, ast.Attribute)}
		self.assertFalse(written & {"user_type", "roles", "add_roles", "append"}, written)
		self.assertIn("bench --site <site> execute erpnext_enhancements.claude_chat.gateway.ensure", source)
		patches = _read("patches.txt").splitlines()
		self.assertLess(
			patches.index("erpnext_enhancements.patches.create_claude_chat_gateway_user"),
			patches.index("erpnext_enhancements.patches.move_claude_chat_gateway_to_test_address"),
		)
		for command in ("gateway.ensure", "gateway.retire_old_address"):
			self.assertIn(f"bench --site <site> execute erpnext_enhancements.claude_chat.{command}", move)

	def test_ensure_creates_the_gateway_once_and_never_changes_it(self):
		frappe_stub.users = {}
		frappe_stub.inserted.clear()
		self.assertIn("created", m.gateway.ensure())
		user = frappe_stub.inserted[-1]
		self.assertEqual((user.email, user.enabled, user.get("roles")), (m.constants.GATEWAY_USER, 1, None))
		# Website User by frappe's own rule (no desk role), never written here: only portals/access.py
		# may (tests/test_customer_account_portal.py). The auth hook refuses anything but a Website User.
		self.assertNotIn("user_type", user)
		frappe_stub.users = {m.constants.GATEWAY_USER: {"enabled": 0}}  # disabled: the hard off switch
		frappe_stub.inserted.clear()
		self.assertIn("left as it is", m.gateway.ensure())
		self.assertEqual(frappe_stub.inserted, [])
		frappe_stub.users = {}

	def test_the_gateway_address_is_one_frappe_accepts(self):
		"""frappe 16.63 refuses an email on ``.invalid`` for anyone but Administrator and Guest, and skips
		that check under ``frappe.in_test``: a bench test run creates the account happily and a real site
		refuses it. Nothing but this test sees the rule."""
		address = m.constants.GATEWAY_USER
		self.assertFalse(address.endswith(".invalid"), address)
		self.assertTrue(address.endswith(".test"), address)  # RFC 2606: never resolves, so no mail
		self.assertEqual(address, address.strip().lower())  # frappe names a User by its email, lowercased
		self.assertNotEqual(address, m.constants.RETIRED_GATEWAY_USER)
		# Code reads the constants; only the move patch's docstring spells an address out.
		allowed = {
			APP / "claude_chat" / "constants.py",
			APP / "patches" / "move_claude_chat_gateway_to_test_address.py",
		}
		needle = address.split("@")[0] + "@"  # built, so this file does not match itself
		spelled = [
			str(path.relative_to(APP))
			for path in APP.rglob("*.py")
			if path not in allowed and needle in path.read_text(encoding="utf-8")
		]
		self.assertEqual(spelled, [])

	def test_ensure_keeps_the_off_switch_of_the_account_it_replaces(self):
		old = m.constants.RETIRED_GATEWAY_USER
		try:
			for enabled, want in ((0, 0), (1, 1), (None, 1)):
				with self.subTest(old_enabled=enabled):
					frappe_stub.users = {} if enabled is None else {old: {"enabled": enabled}}
					frappe_stub.inserted.clear()
					message = m.gateway.ensure()
					user = frappe_stub.inserted[-1]
					self.assertEqual((user.email, user.enabled), (m.constants.GATEWAY_USER, want))
					self.assertEqual("disabled like" in message, want == 0)
		finally:
			frappe_stub.users = {}
			frappe_stub.inserted.clear()

	def test_ensure_gives_the_old_contact_the_new_address_first(self):
		"""frappe's create_contact (enqueued by User.on_update) makes a Contact unless a Contact Email row has
		the account's address. Moving v1.898.0's row first leaves one gateway Contact, not two."""
		old, new = m.constants.RETIRED_GATEWAY_USER, m.constants.GATEWAY_USER
		rows = {}  # Contact Email address -> Contact names
		writes = []  # (set_value args, accounts inserted by then)

		def get_all(doctype, filters=None, pluck=None, limit=None, **_kw):
			self.assertEqual((doctype, filters["parenttype"], pluck), ("Contact Email", "Contact", "parent"))
			return rows.get(filters["email_id"], [])

		db = frappe_stub.db
		db.set_value = lambda *args, **kw: writes.append((args, len(frappe_stub.inserted)))
		frappe_stub.get_all = get_all
		try:
			# The usual case on production: the old Contact is moved, before the account exists.
			rows.update({old: ["Claude Chat Gateway"]})
			frappe_stub.users = {old: {"enabled": 1}}
			frappe_stub.inserted.clear()
			message = m.gateway.ensure()
			self.assertIn(f"moved Contact Claude Chat Gateway to {new}", message)
			self.assertEqual(
				writes,
				[
					(("Contact Email", {"parenttype": "Contact", "email_id": old}, "email_id", new), 0),
					(("Contact", {"email_id": old}, "email_id", new), 0),
				],
			)
			self.assertEqual(frappe_stub.inserted[-1].email, new)
			# A Contact already has the new address: nothing is moved, and the message says what was left.
			writes.clear()
			rows.update({new: ["Claude Chat Gateway-1"]})
			frappe_stub.inserted.clear()
			self.assertIn("left Contact Claude Chat Gateway", m.gateway.ensure())
			self.assertEqual(writes, [])
			# No Contact on the old address (TEST, a fresh site): nothing to move.
			rows.clear()
			frappe_stub.users = {}
			frappe_stub.inserted.clear()
			self.assertNotIn("Contact", m.gateway.ensure())
			self.assertEqual(writes, [])
			# The account already exists: ensure touches nothing, Contacts included.
			rows.update({old: ["Claude Chat Gateway"]})
			frappe_stub.users = {new: {"enabled": 1}}
			self.assertIn("left as it is", m.gateway.ensure())
			self.assertEqual(writes, [])
			# A failure anywhere is a sentence, never an exception, and the insert does not happen.
			db.set_value = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lock wait timeout"))
			frappe_stub.users = {old: {"enabled": 1}}
			frappe_stub.inserted.clear()
			self.assertIn("could not create the account (RuntimeError", m.gateway.ensure())
			self.assertEqual(frappe_stub.inserted, [])
		finally:
			db.__dict__.pop("set_value", None)
			frappe_stub.get_all = lambda *a, **k: []
			frappe_stub.users = {}
			frappe_stub.inserted.clear()

	def test_retire_old_address(self):
		old, new = m.constants.RETIRED_GATEWAY_USER, m.constants.GATEWAY_USER
		db = frappe_stub.db
		calls = []
		db.savepoint = lambda name: calls.append(("savepoint", name))
		db.rollback = lambda save_point=None: calls.append(("rollback", save_point))

		def delete_doc(doctype, name, ignore_permissions=False):
			calls.append(("delete", doctype, name, ignore_permissions))
			if frappe_stub.refuse_delete:
				raise frappe_stub.LinkExistsError("linked from Claude Chat Request CCR-1")
			frappe_stub.users.pop(name)

		frappe_stub.delete_doc = delete_doc
		frappe_stub.LinkExistsError = type("LinkExistsError", (Exception,), {})
		frappe_stub.refuse_delete = False
		try:
			# Nothing at the old address: nothing to do.
			frappe_stub.users = {new: {"enabled": 1}}
			self.assertIn("nothing to do", m.gateway.retire_old_address())
			# The new account is missing: the old one stays, so ensure can still carry its off switch.
			frappe_stub.users = {old: {"enabled": 0}}
			self.assertIn("does not exist yet", m.gateway.retire_old_address())
			self.assertEqual(calls, [])
			# Both: the old one is deleted, inside a savepoint, and committed.
			frappe_stub.users = {old: {"enabled": 1}, new: {"enabled": 1}}
			commits = db.commits
			self.assertEqual(m.gateway.retire_old_address(), f"deleted {old}")
			self.assertEqual(
				calls, [("savepoint", "claude_chat_retire_gateway"), ("delete", "User", old, True)]
			)
			self.assertEqual((list(frappe_stub.users), db.commits), ([new], commits + 1))
			# frappe will not delete it: back to the savepoint, then disabled.
			calls.clear()
			db.sets.clear()
			frappe_stub.users = {old: {"enabled": 1}, new: {"enabled": 1}}
			frappe_stub.refuse_delete = True
			message = m.gateway.retire_old_address()
			self.assertIn(f"disabled {old}", message)
			self.assertIn("LinkExistsError", message)
			self.assertEqual(calls[-1], ("rollback", "claude_chat_retire_gateway"))
			self.assertEqual(db.sets, [("User", old, "enabled", 0)])
			# Anything else going wrong is a sentence, never an exception (the patch runs inside migrate).
			db.savepoint = lambda name: (_ for _ in ()).throw(RuntimeError("no database"))
			self.assertIn("could not retire", m.gateway.retire_old_address())
		finally:
			for name in ("savepoint", "rollback"):
				db.__dict__.pop(name, None)
			for name in ("delete_doc", "LinkExistsError", "refuse_delete"):
				delattr(frappe_stub, name)
			frappe_stub.users = {}
			db.sets.clear()

	def test_test_connection_names_the_rerun_command(self):
		self.assertIn("erpnext_enhancements.claude_chat.gateway.ensure", _read("claude_chat/settings.py"))
		self.assertNotIn("run bench migrate", _read("claude_chat/settings.py"))

	def test_the_owner_is_emailed_when_a_link_is_made(self):
		controller = m.claude_chat_link
		style = types.ModuleType("erpnext_enhancements.email_style")
		style.p = lambda text: f"<p>{text}</p>"
		style.kv = lambda rows: "".join(f"<kv>{k}={v}</kv>" for k, v in rows)
		style.wrap = lambda body, **kw: f"<shell>{body}</shell>"
		saved = sys.modules.get("erpnext_enhancements.email_style")
		sys.modules["erpnext_enhancements.email_style"] = style
		frappe_stub.users = {"pat@example.com": {"email": "pat@example.com"}}
		frappe_stub.sent.clear()
		frappe_stub.get_all = lambda *a, **k: []
		doc = controller.ClaudeChatLink()
		doc.__dict__.update(
			doctype="Claude Chat Link",
			name="CCL-1",
			status="Linked",
			user="pat@example.com",
			chat_user="users/42",
			chat_display_name="Pat Example",
			chat_email="pat@example.com",
			linked_on=NOW,
		)
		try:
			doc.has_value_changed = lambda field: False  # saved again, nothing about the link changed
			doc.on_update()
			self.assertEqual(frappe_stub.sent, [])
			doc.has_value_changed = lambda field: field == "status"  # Pending -> Linked
			doc.on_update()
			(mail,) = frappe_stub.sent
			self.assertEqual(mail["recipients"], ["pat@example.com"])
			self.assertIn("linked", mail["subject"])
			for text in ("Pat Example (pat@example.com)", str(NOW), "unlink", "System Manager", "CCL-1"):
				self.assertIn(text, mail["message"])
			self.assertTrue(mail["message"].startswith("<shell>"))  # the email design system's shell
		finally:
			if saved is None:
				sys.modules.pop("erpnext_enhancements.email_style", None)
			else:
				sys.modules["erpnext_enhancements.email_style"] = saved
			frappe_stub.users = {}
			frappe_stub.get_all = lambda *a, **k: []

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
