"""Claude in Google Chat (claude_chat, v1.898.0; spaces and changes v1.915.0), bench-free.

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
* :class:`TestEvents` — both event shapes read the same way; replies go back in the event's shape; with
  a domain set, no email means no; an unlinked person gets the link button, a person with Assistant
  Access off a plain refusal; one question in flight per person and an hourly cap; a retried delivery
  is answered once. In a space: an @mention is queued like a direct message, and nobody gets a link
  token or a refusal that names their account, only "message me directly".
* :class:`TestRoom` — the room rule: which records each tool call drew on (an app tool it cannot list
  makes the answer private), who is in the space (a group, an unlinked person, a list without the
  asker: private), and whether each person may read each record (Frappe's permission, the asker's field
  levels as the bar, unrestricted read for a whole doctype).
* :class:`TestChanges` — a card's outcome note: only for this app's cards when their status ends,
  queued after the commit, never raising; the summary only where the answer was not public.
* :class:`TestFormatting` — Chat markup, splitting under the limit, and checklist labels built from
  doctype and record names only.
* :class:`TestLinkRules` and :class:`TestLinkCheck` — who may be linked to whom (email only, never by
  display name; Assistant Access required), what every event checks again, and a dead link going back
  to Pending so its person can link again.
* :class:`TestAgent` — the tool loop (thinking blocks passed back unchanged, prompt caching, tools
  sorted and limited to the list the person may use, minus the settings table's), the time budget, the
  answer recorded before it is posted, error sentences, cost. Changes are offered only while Allow
  changes, AI write gating and the attached gate all hold; cards are traced to the request and linked
  under the answer; a space's answer goes privately when the room rule says so.
* :class:`TestSweep` — what the restart sweep does with each kind of stuck request; a request whose job
  RQ still holds is left alone; an interrupt loses to a job that moved the request on; the purge.
* :class:`TestWiring` — hooks, the read-only tool list against the AI gate's write lists and without
  the tools that spend money, every change tool one the gate counts as a write, lazy imports of optional packages, DocType defaults and permissions, the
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
	"room",
	"changes",
	"doctype.claude_chat_link.claude_chat_link",
	"doctype.claude_chat_settings.claude_chat_settings",
	"doctype.claude_chat_tool.claude_chat_tool",
	"doctype.claude_chat_space.claude_chat_space",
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
	"frappe_assistant_core.core.base_tool",
	# Imported for real by agent.writes_ready, so bound to the stub here; dropped again afterwards.
	"erpnext_enhancements.feature_flags",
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
	frappe.single_values = {}  # ERPNext Enhancements Settings, for feature_flags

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

		def get_single_value(self, doctype, field):
			return frappe.single_values.get(field)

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
	base_tool_module = types.ModuleType("frappe_assistant_core.core.base_tool")

	class BaseTool:
		def _safe_execute(self, arguments):
			return {}

	base_tool_module.BaseTool = BaseTool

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
		("frappe_assistant_core.core.base_tool", base_tool_module),
	):
		sys.modules[name] = module
	return frappe, anthropic, registry_module


def setUpModule():
	global frappe_stub, anthropic_stub, registry_stub, m
	frappe_stub, anthropic_stub, registry_stub = _install_stubs()
	m = types.SimpleNamespace(
		**{name.split(".")[-1]: importlib.import_module(f"{PKG}.{name}") for name in MODULES}
	)
	baseline_tables()


def baseline_tables():
	"""What most tests assume a System Manager has ticked: every read tool, and the one test space. Every
	tool and every space is off until ticked, so without these rows Claude would have nothing."""
	frappe_stub.settings["tools"] = [_Dict(tool=t, enabled=1) for t in m.constants.READ_TOOLS]
	frappe_stub.settings["spaces"] = [_Dict(space="spaces/AAA", enabled=1)]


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
	if space_type == "DIRECT_MESSAGE":
		inner["space"]["singleUserBotDm"] = True  # how Chat marks a direct message with the app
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
		"space": {"name": "spaces/AAA", "type": space_type, "singleUserBotDm": space_type == "DM"},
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

	def test_being_added_to_a_space_explains_the_room_rule(self):
		reply = self._handle(_addon("addedToSpacePayload", space_type="SPACE"), linked="pat@example.com")
		self.assertIn("privately", reply["text"])
		self.assertIn("message me directly", reply["text"])
		self.assertEqual(self.tokens, [])

	def test_in_a_space_nobody_gets_a_link_token_or_a_refusal_that_names_their_account(self):
		"""A link button in a space could be pressed by someone else, and a refusal would tell the room
		about one person's account."""
		for linked, refusal in ((None, None), (None, "Assistant Access is turned off for your ERPNext account.")):
			with self.subTest(refusal=refusal):
				reply = self._handle(_addon(space_type="SPACE"), linked=linked, refusal=refusal)
				self.assertEqual(reply, {"text": m.events.SPACE_NOT_READY})
		self.assertEqual(self.tokens, [])
		self.assertEqual(frappe_stub.inserted, [])
		reply = self._handle(_addon(text="unlink", space_type="SPACE"), linked="pat@example.com")
		self.assertIn("Message me directly", reply["text"])
		self.assertEqual(frappe_stub.db.sets, [])

	def test_a_bare_mention_in_a_space_gets_the_help(self):
		reply = self._handle(_addon(text="", space_type="SPACE"), linked="pat@example.com")
		self.assertEqual(reply, {"text": m.events.SPACE_HELP})

	def test_a_mention_in_a_space_is_queued_like_a_direct_message(self):
		self.assertIsNone(self._queue(_addon(space_type="SPACE")))
		self.assertEqual(len(frappe_stub.inserted), 1)
		row = frappe_stub.inserted[0]
		self.assertEqual((row["space_kind"], row["thread_name"]), ("Space", "spaces/AAA/threads/T1"))
		self.assertEqual(frappe_stub.enqueued[0][0], "erpnext_enhancements.claude_chat.agent.run")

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

	def test_with_no_tool_ticked_claude_is_not_asked(self):
		frappe_stub.settings["tools"] = []
		try:
			with self.assertRaises(m.agent.NotReady) as raised:
				m.agent.converse(self.doc, self.reply)
		finally:
			baseline_tables()
		self.assertIn("no ERPNext tools", str(raised.exception))
		self.assertEqual(anthropic_stub.calls, [])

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

	def test_a_space_is_steered_but_offered_every_tool_a_direct_message_is(self):
		# Guidance only: the space's prompt names the tools the room rule can check, from the tools
		# actually offered, and no tool is withheld from a space.
		answers = []
		for doc in (self.doc, _Dict(self.doc, space_kind="Space", thread_name="spaces/AAA/threads/T1")):
			anthropic_stub.script[:] = [_response("end_turn", _block(type="text", text="Done."))]
			m.agent.converse(doc, self.reply)
			answers.append(anthropic_stub.calls[-1])
		direct, space = answers
		self.assertEqual([t["name"] for t in space["tools"]], [t["name"] for t in direct["tools"]])
		self.assertIn("It can check get_document, search_documents, whose records it can list.", space["system"][0]["text"])
		self.assertNotIn("room rule", direct["system"][0]["text"])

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

			def final(self, text, steps, visibility=None):
				order.append(("posted", text, visibility))
				return self.ok

		saved = {
			k: getattr(m.agent, k) for k in ("_claim", "_linked_asker", "converse", "_finish", "LiveReply")
		}
		m.agent._claim = lambda request: _Dict(name=request, space_kind="Direct message")
		m.agent._linked_asker = lambda doc: "pat@example.com"
		m.agent.converse = lambda doc, reply, trail: ("PRJ-1 is Open.", None, [])
		m.agent._finish = lambda doc, status, **kw: order.append(("recorded", status, kw.get("visibility")))
		m.agent.LiveReply = Reply
		frappe_stub.db.sets.clear()
		try:
			Reply.ok = True
			m.agent.run("R1")
			self.assertEqual(
				order,
				[
					("recorded", "Answered", "Direct message"),
					("posted", "PRJ-1 is Open.", "Direct message"),
				],
			)
			self.assertEqual(frappe_stub.db.sets, [])
			Reply.ok = False  # Chat could not be reached: the record says so
			m.agent.run("R2")
			self.assertEqual(frappe_stub.db.sets[-1][:3], ("Claude Chat Request", "R2", "error"))
		finally:
			for k, v in saved.items():
				setattr(m.agent, k, v)
			frappe_stub.session.user = "pat@example.com"

	def test_a_refusal_about_the_askers_account_goes_privately_in_a_space(self):
		posted = []

		class Reply:
			def __init__(self, doc):
				pass

			def final(self, text, steps, visibility=None):
				posted.append((text, visibility))
				return True

		saved = {k: getattr(m.agent, k) for k in ("_claim", "_linked_asker", "_finish", "LiveReply")}
		m.agent._finish = lambda doc, status, **kw: None
		m.agent.LiveReply = Reply

		def refuse(doc):
			raise m.agent.NotReady("Assistant Access is turned off for your ERPNext account.")

		m.agent._linked_asker = refuse
		try:
			for kind, where in (("Space", m.constants.PRIVATELY), ("Direct message", m.constants.IN_DIRECT_MESSAGE)):
				m.agent._claim = lambda request, kind=kind: _Dict(name=request, space_kind=kind, space="spaces/AAA")
				m.agent.run("R1")
				self.assertEqual(posted[-1], ("Assistant Access is turned off for your ERPNext account.", where))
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


class TestRoom(unittest.TestCase):
	"""The room rule (claude_chat/room.py): an answer goes in a space's thread only if everyone there may
	read what it came from, and anything the rule cannot check answers privately."""

	def records(self, name, arguments=None, result=None):
		return m.room.records_from_call(name, arguments or {}, result)

	def test_the_tools_a_space_prompt_names_are_the_tools_the_rule_can_check(self):
		# agent.room_rule names room.CHECKABLE_READ_TOOLS as the tools that keep an answer in the thread.
		# The rule must decide by exactly that set: every read tool outside it makes the answer private,
		# and none inside it does merely for being called.
		arguments = {"doctype": "Project", "name": "PRJ-1", "id": "Project/PRJ-1"}
		for name in m.constants.READ_TOOLS:
			_records, unknown = self.records(name, arguments, json.dumps({"results": []}))
			cannot_list = unknown == f"{name} reads records the room rule cannot list"
			self.assertEqual(cannot_list, name not in m.room.CHECKABLE_READ_TOOLS, name)
		self.assertLessEqual(m.room.CHECKABLE_READ_TOOLS, set(m.constants.READ_TOOLS))

	def test_a_named_record_and_the_records_in_its_result_but_not_its_child_rows(self):
		result = json.dumps(
			{
				"doctype": "Project",
				"name": "PRJ-1",
				"customer": "Acme",
				"users": [{"doctype": "Project User", "name": "row1", "parent": "PRJ-1", "user": "a@x.com"}],
			}
		)
		records, unknown = self.records("get_document", {"doctype": "Project", "name": "PRJ-1"}, result)
		self.assertEqual((records, unknown), ({("Project", "PRJ-1")}, None))

	def test_search_and_fetch_name_records_by_their_ids(self):
		self.assertEqual(
			self.records("fetch", {"id": "Customer/Acme Ltd"})[0], {("Customer", "Acme Ltd")}
		)
		result = {"results": [{"id": "Project/PRJ-1", "title": "x"}, {"id": "Task/TASK-9", "title": "y"}]}
		self.assertEqual(self.records("search", {"query": "x"}, result)[0], {("Project", "PRJ-1"), ("Task", "TASK-9")})
		hits = {"results": [{"doctype": "Item", "name": "PUMP-1"}, {"name": "PUMP-2"}]}
		self.assertEqual(
			self.records("search_documents", {"doctype": "Item", "query": "pump"}, hits)[0],
			{("Item", "PUMP-1"), ("Item", "PUMP-2")},
		)

	def test_a_list_counts_as_the_whole_doctype(self):
		rows = [{"name": "PRJ-1"}, {"name": "PRJ-2"}]
		self.assertEqual(self.records("list_documents", {"doctype": "Project"}, rows), ({("Project", None)}, None))
		self.assertIsNotNone(self.records("list_documents", {}, rows)[1])

	def test_tools_that_read_no_record_and_tools_it_cannot_list(self):
		self.assertEqual(self.records("get_doctype_info", {"doctype": "Project"}, {"name": "x"}), (set(), None))
		self.assertEqual(self.records("water_calc", {}, {"name": "x"}), (set(), None))
		for name in ("maintenance_day_board", "project_status_overview", "check_ai_pending_action"):
			with self.subTest(name=name):
				_records, unknown = self.records(name, {}, {"doctype": "Project", "name": "PRJ-1"})
				self.assertIn(name, unknown)

	def test_a_change_names_its_target_and_a_card_adds_no_record(self):
		envelope = json.dumps({"status": "awaiting_user_confirmation", "action_id": "AI-PA-1", "summary": "s"})
		self.assertEqual(
			self.records("update_document", {"doctype": "Project", "name": "PRJ-1", "data": {}}, envelope),
			({("Project", "PRJ-1")}, None),
		)
		self.assertEqual(
			self.records(
				"create_followup_task", {"reference_doctype": "Project", "reference_name": "PRJ-1"}, envelope
			),
			({("Project", "PRJ-1")}, None),
		)
		self.assertEqual(self.records("create_document", {"doctype": "Task", "data": {}}, envelope), (set(), None))
		# A comment or a to-do names the record it is about inside the values it sends.
		about = {"reference_doctype": "Project", "reference_name": "PRJ-1", "content": "x"}
		for args in (
			{"doctype": "Comment", "data": about},
			{"doctype": "Comment", "data": json.dumps(about)},
			{"doctype": "ToDo", "records": [{"description": "y"}, about]},
			{"documents": [{"doctype": "Comment", "data": about}]},
		):
			with self.subTest(args=args):
				self.assertEqual(self.records("create_document", args, envelope), ({("Project", "PRJ-1")}, None))

	def test_a_result_it_cannot_parse_is_private(self):
		self.assertIn("cannot read", self.records("get_document", {"doctype": "Project", "name": "P"}, "PRJ-1: Open")[1])
		# A call that failed returned only its error, which may quote anything: private, and its named
		# record still counts.
		records, unknown = self.records("get_document", {"doctype": "Project", "name": "P"}, None)
		self.assertEqual(records, {("Project", "P")})
		self.assertIn("failed", unknown)
		failed = {"success": False, "error": "Customer Acme Ltd is not linked to PRJ-9"}
		self.assertIn("error", self.records("get_document", {"doctype": "Project", "name": "P"}, failed)[1])

	def test_every_search_mode_names_its_hits_or_answers_privately(self):
		link = {"search_mode": "link_value", "doctype": "Customer", "results": [{"value": "C-1", "description": "Acme, Utah"}]}
		self.assertEqual(self.records("search_documents", {"doctype": "Customer", "purpose": "link_value"}, link), ({("Customer", "C-1")}, None))
		link["results"].append({"description": "a row with no value"})
		self.assertIn("cannot name", self.records("search_documents", {"purpose": "link_value"}, link)[1])
		rows = {"search_mode": "doctype", "doctype": "Item", "results": [{"name": "PUMP-1", "item_name": "Pump"}]}
		self.assertEqual(self.records("search_documents", {"doctype": "Item"}, rows), ({("Item", "PUMP-1")}, None))
		self.assertIn("cannot read", self.records("search_documents", {}, [{"name": "PUMP-1"}])[1])
		self.assertIn("cannot name", self.records("search", {}, {"results": [{"title": "no id"}]})[1])
		# A search result in a shape the rule does not know names no records, so it cannot pass unchecked.
		for shape in ([{"id": "Project/PRJ-1"}], {"hits": [{"id": "Project/PRJ-1"}]}, {"results": "PRJ-1"}):
			with self.subTest(shape=shape):
				self.assertIn("cannot read", self.records("search", {"query": "x"}, shape)[1])
		self.assertEqual(self.records("search", {"query": "x"}, {"results": []}), (set(), None))

	def test_a_list_that_suggests_other_records_is_private(self):
		unresolved = {"data": [], "unresolved_filters": {"customer": {"target_doctype": "Customer", "suggestions": ["Acme Ltd"]}}}
		self.assertIn("suggests", self.records("list_documents", {"doctype": "Project"}, unresolved)[1])

	def test_too_many_records_is_private(self):
		rows = {"results": [{"id": f"Task/T-{i}"} for i in range(m.constants.MAX_ROOM_RECORDS + 1)]}
		self.assertIn("more than", self.records("search", {}, rows)[1])

	def test_members(self):
		pat = {"member": {"name": "users/42", "type": "HUMAN"}}
		sam = {"member": {"name": "users/7", "type": "HUMAN"}}
		bot = {"member": {"name": "users/app", "type": "BOT"}}
		classify = m.room.classify_members
		self.assertEqual(classify([pat, sam, bot, sam], "users/42"), (["users/7"], None))
		self.assertEqual(classify([pat], "users/42"), ([], None))
		for memberships, words in (
			([], "empty"),
			([pat, {"groupMember": {"name": "groups/all"}}], "Google Group"),
			([pat, {"member": {"name": "users/9"}}], "cannot read"),
			([sam], "does not include the person who asked"),
			([pat] + [{"member": {"name": f"users/{i}", "type": "HUMAN"}} for i in range(200, 300)], "more than"),
		):
			with self.subTest(words=words):
				people, problem = classify(memberships, "users/42")
				self.assertEqual(people, [])
				self.assertIn(words, problem)

	def test_decide(self):
		records = {("Project", "PRJ-1"), ("Task", None)}
		allowed = {("sam@example.com", "Project", "PRJ-1"), ("sam@example.com", "Task", None)}
		can_read = lambda user, doctype, name: (user, doctype, name) in allowed  # noqa: E731
		self.assertEqual(
			m.room.decide(records, [], None, ["sam@example.com"], can_read), (m.constants.IN_THREAD, "")
		)
		where, why = m.room.decide(records, [], None, ["sam@example.com", "lee@example.com"], can_read)
		self.assertEqual(where, m.constants.PRIVATELY)
		self.assertIn("Project PRJ-1", why)
		self.assertEqual(m.room.decide(records, ["x"], None, [], can_read), (m.constants.PRIVATELY, "x"))
		self.assertEqual(m.room.decide(set(), [], "y", [], can_read), (m.constants.PRIVATELY, "y"))
		# No records at all (general knowledge, a calculation): fine for the thread.
		self.assertEqual(m.room.decide(set(), [], None, ["lee@example.com"], can_read)[0], m.constants.IN_THREAD)

	def _space_doc(self):
		return _Dict(name="R1", asker="pat@example.com", chat_user="users/42", space="spaces/AAA")

	def test_check_answers_privately_when_anything_fails(self):
		original = m.chat_api.list_members
		try:
			m.chat_api.list_members = lambda space: (_ for _ in ()).throw(ConnectionError("down"))
			where, why = m.room.check(self._space_doc(), {("Project", "PRJ-1")}, [])
			self.assertEqual(where, m.constants.PRIVATELY)
			self.assertIn("could not be checked", why)
		finally:
			m.chat_api.list_members = original

	def test_everyone_in_the_space_must_be_linked_and_enabled(self):
		people = [
			{"member": {"name": "users/42", "type": "HUMAN"}},
			{"member": {"name": "users/7", "type": "HUMAN"}},
			{"member": {"name": "users/8", "type": "HUMAN"}},
		]
		links = [_Dict(chat_user="users/7", user="sam@example.com"), _Dict(chat_user="users/8", user="lee@example.com")]
		enabled = [_Dict(name="sam@example.com"), _Dict(name="lee@example.com")]
		calls = []

		def get_all(doctype, **kw):
			calls.append(doctype)
			return {"Claude Chat Link": links, "User": enabled}[doctype]

		# What chat.bot reads (no accessSettings, ever), then what chat.app.spaces reads, which decides.
		space = {"name": "spaces/AAA", "accessSettings": {"accessState": "PRIVATE"}}
		saved = m.chat_api.list_members, m.chat_api.get_space, m.chat_api.get_space_access, frappe_stub.get_all
		m.chat_api.list_members = lambda space: people
		m.chat_api.get_space = lambda name: {"name": "spaces/AAA", "spaceType": "SPACE"}
		m.chat_api.get_space_access = lambda name: space
		frappe_stub.get_all = get_all
		try:
			self.assertEqual(
				m.room.space_members(self._space_doc()), (["lee@example.com", "sam@example.com"], None)
			)
			space["accessSettings"]["accessState"] = "DISCOVERABLE"
			self.assertIn("outside the space", m.room.space_members(self._space_doc())[1])
			space["accessSettings"]["accessState"] = "PRIVATE"
			del enabled[1]
			self.assertIn("disabled", m.room.space_members(self._space_doc())[1])
			del links[1]
			self.assertIn("1 people", m.room.space_members(self._space_doc())[1])
		finally:
			m.chat_api.list_members, m.chat_api.get_space, m.chat_api.get_space_access, frappe_stub.get_all = saved
		# A group chat has no access settings, and only its members read it.
		self.assertIsNone(m.room.space_problem({"name": "spaces/AAA", "spaceType": "GROUP_CHAT"}))
		# A space must say PRIVATE: one that says nothing is answered privately.
		for space in ({"name": "spaces/AAA", "spaceType": "SPACE"}, {"name": "spaces/AAA"}):
			with self.subTest(space=space):
				self.assertIn("did not say", m.room.space_problem(space))
		self.assertIn("could not be read", m.room.space_problem({}))

	def _two_reads(self, bot_read, access_read):
		"""The space read twice, as the rule reads it: ``bot_read`` from chat.bot, then ``access_read`` from
		chat.app.spaces (an exception is raised), with everyone in it linked. Returns the reads made."""
		reads = []

		def get_space(name):
			reads.append(("chat.bot", name))
			return bot_read

		def get_space_access(name):
			reads.append(("chat.app.spaces", name))
			if isinstance(access_read, BaseException):
				raise access_read
			return access_read

		def get_all(doctype, **kw):
			return {
				"Claude Chat Link": [_Dict(chat_user="users/7", user="sam@example.com")],
				"User": [_Dict(name="sam@example.com")],
			}[doctype]

		saved = m.chat_api.get_space, m.chat_api.get_space_access, m.chat_api.list_members, frappe_stub.get_all

		def restore():
			m.chat_api.get_space, m.chat_api.get_space_access, m.chat_api.list_members, frappe_stub.get_all = saved

		self.addCleanup(restore)
		m.chat_api.get_space, m.chat_api.get_space_access = get_space, get_space_access
		m.chat_api.list_members = lambda space: [
			{"member": {"name": "users/42", "type": "HUMAN"}},
			{"member": {"name": "users/7", "type": "HUMAN"}},
		]
		frappe_stub.get_all = get_all
		return reads

	def test_a_named_space_google_calls_private_under_chat_app_spaces_is_answered_in_the_thread(self):
		# spaces.get: accessSettings "is only populated when using the chat.app.spaces scope", so the chat.bot
		# read (the app's own) never says, and production answered every named space privately until v1.919.0.
		bot = {"name": "spaces/AAA", "spaceType": "SPACE"}
		access = {"name": "spaces/AAA", "spaceType": "SPACE", "accessSettings": {"accessState": "PRIVATE"}}
		reads = self._two_reads(bot, access)
		self.assertEqual(m.room.space_members(self._space_doc()), (["sam@example.com"], None))
		self.assertEqual(reads, [("chat.bot", "spaces/AAA"), ("chat.app.spaces", "spaces/AAA")])
		# End to end: an answer that drew on no record goes in the thread.
		self.assertEqual(m.room.check(self._space_doc(), set(), []), (m.constants.IN_THREAD, ""))

	def test_a_named_space_that_is_discoverable_or_says_nothing_under_chat_app_spaces_is_private(self):
		# The chat.bot read says PRIVATE here, which Google never sends; it must not decide anything.
		bot = {"name": "spaces/AAA", "spaceType": "SPACE", "accessSettings": {"accessState": "PRIVATE"}}
		for access, words in (
			({"name": "spaces/AAA", "spaceType": "SPACE", "accessSettings": {"accessState": "DISCOVERABLE"}}, "outside the space"),
			({"name": "spaces/AAA", "spaceType": "SPACE"}, "did not say"),
			({"name": "spaces/AAA", "accessSettings": {"accessState": "ACCESS_STATE_UNSPECIFIED"}}, "did not say"),
			({}, "could not be read"),
		):
			with self.subTest(access=access):
				self._two_reads(bot, access)
				people, problem = m.room.space_members(self._space_doc())
				self.assertEqual(people, [])
				self.assertIn(words, problem)
				self.assertEqual(m.room.check(self._space_doc(), set(), []), (m.constants.PRIVATELY, problem))

	def test_when_the_chat_app_spaces_read_fails_the_answer_is_private_and_says_why(self):
		bot = {"name": "spaces/AAA", "spaceType": "SPACE"}
		error = m.chat_api.ChatAPIError
		refused = "PERMISSION_DENIED The administrator must grant the app the required OAuth authorization scope for this action."
		for raised, words in (
			(error(403, refused), "admin has not approved the chat.app.spaces scope"),
			(error(403, "PERMISSION_DENIED something else"), "has a Google Workspace admin approved the scope"),
			(error(m.constants.SPACES_TOKEN_REFUSED, "x"), "issued no chat.app.spaces token"),
			(error(m.constants.NO_SERVICE_KEY, "x"), "no service account key is stored"),
			(error("settings", "the pasted key is not a service account key"), "could not be used"),
			(error(500, "INTERNAL"), "failed (500)"),
			(ConnectionError("down"), "failed (ConnectionError)"),
		):
			with self.subTest(raised=raised):
				self._two_reads(bot, raised)
				people, problem = m.room.space_members(self._space_doc())
				self.assertEqual(people, [])
				self.assertIn(words, problem)
				self.assertIn("did not say whether the space is private", problem)
				self.assertLessEqual(len(problem), 500)  # what the request's room_reason keeps
				self.assertEqual(m.room.check(self._space_doc(), set(), []), (m.constants.PRIVATELY, problem))

	def test_a_group_chat_or_direct_message_needs_no_chat_app_spaces_read(self):
		for kind in ("GROUP_CHAT", "DIRECT_MESSAGE"):
			with self.subTest(kind=kind):
				reads = self._two_reads({"name": "spaces/AAA", "spaceType": kind}, AssertionError("never read"))
				self.assertEqual(m.room.space_members(self._space_doc()), (["sam@example.com"], None))
				self.assertEqual(reads, [("chat.bot", "spaces/AAA")])

	def test_each_person_is_checked_signed_in_as_themselves(self):
		"""A permission hook that reads the session instead of the user it is handed, as the KPI Snapshot
		hook did, must see the person being checked, never the job's Administrator, who reads everything.
		And the job is signed back in as Administrator afterwards."""
		seen = []
		allowed = {("sam@example.com", "KPI-Sales")}
		meta = types.SimpleNamespace(name="KPI Snapshot", fields=[], get_permlevel_access=lambda ptype, user=None: [0])
		permissions = types.ModuleType("frappe.permissions")

		def has_permission(doctype, ptype="read", doc=None, user=None, *, print_logs=True, **kw):
			session = frappe_stub.session.user
			seen.append(session)
			return session == "Administrator" or (session, doc.name) in allowed

		permissions.has_permission = has_permission
		saved = {k: getattr(frappe_stub, k, None) for k in ("get_meta", "is_table", "get_lazy_doc", "get_doc")}
		saved_members, saved_user = m.room.space_members, frappe_stub.session.user
		frappe_stub.get_meta = lambda doctype: meta
		frappe_stub.is_table = lambda doctype: False
		frappe_stub.get_lazy_doc = lambda doctype, name: _Dict(doctype=doctype, name=name)
		frappe_stub.get_doc = lambda doctype, name: _Record(doctype, name, department="Sales")
		sys.modules["frappe.permissions"] = permissions
		m.room.space_members = lambda doc: (["sam@example.com", "lee@example.com"], None)
		frappe_stub.session.user = "Administrator"
		try:
			where, why = m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Finance")}, [])
			self.assertEqual(where, m.constants.PRIVATELY)
			self.assertIn("KPI-Finance", why)
			self.assertEqual(seen, ["sam@example.com"])
			self.assertEqual(frappe_stub.session.user, "Administrator")
			seen.clear()
			where, _why = m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales")}, [])
			self.assertEqual((where, seen), (m.constants.PRIVATELY, ["sam@example.com", "lee@example.com"]))
			m.room.space_members = lambda doc: (["sam@example.com"], None)
			self.assertEqual(m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales")}, []), (m.constants.IN_THREAD, ""))
			self.assertEqual(frappe_stub.session.user, "Administrator")
		finally:
			for k, v in saved.items():
				if v is None:
					frappe_stub.__dict__.pop(k, None)
				else:
					setattr(frappe_stub, k, v)
			m.room.space_members = saved_members
			frappe_stub.session.user = saved_user
			sys.modules.pop("frappe.permissions", None)

	def test_the_check_has_a_budget_and_a_total(self):
		records = {("Project", f"P-{i}") for i in range(m.constants.MAX_ROOM_RECORDS + 1)}
		self.assertIn("more than", m.room.decide(records, [], None, ["sam@example.com"], lambda *a: True)[1])
		where, why = m.room.decide({("Project", "P-1")}, [], None, ["sam@example.com"], lambda *a: True, out_of_time=lambda: True)
		self.assertEqual((where, "too long" in why), (m.constants.PRIVATELY, True))

	def test_reading_follows_frappe_with_the_askers_field_levels_as_the_bar(self):
		levels = {"pat@example.com": [0, 1], "sam@example.com": [0, 1], "lee@example.com": [0]}
		meta = types.SimpleNamespace(name="Project", get_permlevel_access=lambda ptype, user=None: levels[user])
		allowed = {("sam@example.com", "PRJ-1"), ("lee@example.com", "PRJ-1")}
		role_perms = {"sam@example.com": {"read": 1, "if_owner": {}}, "lee@example.com": {"read": 1, "if_owner": {}}}
		user_perms = {}
		hooks = {}
		conditions = {}  # what each hook method returns for a user
		scripts = {}
		loaded = []
		permissions = types.ModuleType("frappe.permissions")
		permissions.get_role_permissions = lambda meta, user=None: role_perms[user]
		permissions.get_user_permissions = lambda user: user_perms.get(user, {})

		# frappe.permissions.has_permission as at frappe 16.63.2; frappe.has_permission, which takes no
		# print_logs, is left to raise if the rule ever calls it.
		def has_permission(doctype, ptype="read", doc=None, user=None, *, parent_doctype=None, print_logs=True, debug=False, ignore_share_permissions=False):
			return (user, doc.name) in allowed

		permissions.has_permission = has_permission
		fac = types.ModuleType("frappe_assistant_core.utils.permissions")
		fac.readable_doc_dict = lambda doc, role: {}
		saved = {k: getattr(frappe_stub, k, None) for k in ("get_meta", "is_table", "has_permission", "get_hooks", "get_lazy_doc", "call", "get_attr", "get_doc")}
		saved_script = m.room.permission_query_script
		frappe_stub.get_doc = lambda doctype, name: _Record(doctype, name, project_name="Plaza")
		frappe_stub.get_meta = lambda doctype: meta
		frappe_stub.is_table = lambda doctype: doctype == "Project User"
		frappe_stub.has_permission = lambda *a, **k: (_ for _ in ()).throw(TypeError("frappe.has_permission takes no print_logs"))
		frappe_stub.get_lazy_doc = lambda doctype, name: loaded.append(name) or _Dict(doctype=doctype, name=name)
		frappe_stub.get_hooks = lambda name: hooks.get(name, {})
		frappe_stub.get_attr = lambda method: (lambda user, doctype=None: conditions.get((method, user)))
		frappe_stub.call = lambda fn, *a, **k: fn(*a, **k)
		m.room.permission_query_script = lambda doctype: scripts.get(doctype)
		sys.modules["frappe.permissions"] = permissions
		sys.modules["frappe_assistant_core.utils.permissions"] = fac
		try:
			reader = m.room.Reader("pat@example.com")
			self.assertTrue(reader.can_read("sam@example.com", "Project", "PRJ-1"))
			self.assertFalse(reader.can_read("sam@example.com", "Project", "PRJ-2"))
			# Frappe lets lee read the record, but not the level-1 fields the asker saw.
			self.assertFalse(reader.can_read("lee@example.com", "Project", "PRJ-1"))
			self.assertFalse(reader.can_read("sam@example.com", "Project User", "row1"))
			# Each record is loaded once, however many people are checked against it.
			reader.can_read("lee@example.com", "Project", "PRJ-2")
			self.assertEqual(loaded, ["PRJ-1", "PRJ-2"])
			# Without FAC's field filter (before 3.4.0) the bar is every level the doctype uses.
			sys.modules.pop("frappe_assistant_core.utils.permissions")
			meta.fields = [_Dict(fieldname="a", permlevel=0, fieldtype="Data"), _Dict(fieldname="b", permlevel=3, fieldtype="Currency")]
			self.assertFalse(m.room.Reader("pat@example.com").can_read("sam@example.com", "Project", "PRJ-1"))
			levels["sam@example.com"] = [0, 1, 3]
			self.assertTrue(m.room.Reader("pat@example.com").can_read("sam@example.com", "Project", "PRJ-1"))
			levels["sam@example.com"] = [0, 1]
			sys.modules["frappe_assistant_core.utils.permissions"] = fac
			# A whole doctype: unrestricted read only. A list hook that returns nothing for the person, as
			# ERPNext's "*" company restriction does when no company is restricted, narrows nothing.
			hooks.update(permission_query_conditions={"*": ["erpnext.restrict"]})
			self.assertTrue(m.room.Reader("pat@example.com").can_read("sam@example.com", "Project", None))
			for change in (
				lambda: role_perms["sam@example.com"]["if_owner"].update(read=1),
				lambda: user_perms.update({"sam@example.com": {"Customer": [{"doc": "Acme"}]}}),
				lambda: conditions.update({("erpnext.restrict", "sam@example.com"): "`company` = 'A'"}),
				lambda: hooks.update(permission_query_conditions={"Project": ["x.y"], "*": []})
				or conditions.update({("x.y", "sam@example.com"): "owner = 'sam'"}),
				lambda: scripts.update(Project="Only my projects"),
			):
				role_perms["sam@example.com"] = {"read": 1, "if_owner": {}}
				user_perms.clear()
				hooks.clear()
				hooks.update(permission_query_conditions={"*": ["erpnext.restrict"]})
				conditions.clear()
				scripts.clear()
				change()
				with self.subTest(change=change):
					self.assertFalse(m.room.Reader("pat@example.com").can_read("sam@example.com", "Project", None))
			permissions.has_permission = lambda *a, **k: (_ for _ in ()).throw(KeyError("gone"))
			self.assertFalse(m.room.Reader("pat@example.com").can_read("sam@example.com", "Project", "PRJ-1"))
		finally:
			for k, v in saved.items():
				if v is None:
					frappe_stub.__dict__.pop(k, None)
				else:
					setattr(frappe_stub, k, v)
			m.room.permission_query_script = saved_script
			sys.modules.pop("frappe_assistant_core.utils.permissions", None)
			sys.modules.pop("frappe.permissions", None)

	def test_a_record_must_read_for_each_person_as_it_read_for_claude(self):
		"""KPI Snapshot's controller drops the revenue and margin rows for a reader without Accounts
		Manager or System Manager, after its department hook and the field levels have let a Sales member
		through. So an Accounts Manager's answer from a Sales snapshot holding a revenue row goes private
		in a space with a Sales member in it, and the same snapshot without one is answered in the thread.
		The rule here is the controller's own, on the real ``kpi_dashboards/money.py``."""
		money = _load_kpi_money()
		roles = {"pat@example.com": ["Sales Manager", "Accounts Manager"], "sam@example.com": ["Sales Manager"]}
		self.assertTrue(money.is_restricted_kpi("revenue_30"))
		self.assertFalse(money.is_restricted_kpi("pipeline_value"))
		snapshots = {}

		def snapshot(name, *keys):
			rows = [_Record("KPI Snapshot Value", f"{name}-{i}", kpi_key=key, value=1000.0 + i) for i, key in enumerate(keys)]

			def rule(doc):  # KPISnapshot.apply_fieldlevel_read_permissions, after Document's own
				if not money.can_see_revenue():
					doc.values = money.without_revenue(doc.values)

			snapshots[name] = lambda: _Record("KPI Snapshot", name, rule=rule, department="Sales", values=list(rows))

		snapshot("KPI-Sales-1", "pipeline_value", "revenue_30")
		snapshot("KPI-Sales-2", "pipeline_value", "won_value_30")
		meta = types.SimpleNamespace(name="KPI Snapshot", fields=[], get_permlevel_access=lambda ptype, user=None: [0])
		permissions = types.ModuleType("frappe.permissions")
		# kpi_dashboards.permissions.has_permission judges the department alone: Sales passes both.
		permissions.has_permission = lambda doctype, ptype="read", doc=None, user=None, **kw: True
		fac = types.ModuleType("frappe_assistant_core.utils.permissions")
		fac.readable_doc_dict = lambda doc, role: {}
		names = ("get_meta", "is_table", "get_lazy_doc", "get_doc", "get_roles")
		saved = {k: getattr(frappe_stub, k, None) for k in names}
		saved_members, saved_user = m.room.space_members, frappe_stub.session.user
		frappe_stub.get_meta = lambda doctype: meta
		frappe_stub.is_table = lambda doctype: False
		frappe_stub.get_lazy_doc = lambda doctype, name: _Dict(doctype=doctype, name=name)
		frappe_stub.get_doc = lambda doctype, name: snapshots[name]()
		frappe_stub.get_roles = lambda user=None: roles.get(user or frappe_stub.session.user, ["System Manager"])
		sys.modules["frappe.permissions"] = permissions
		sys.modules["frappe_assistant_core.utils.permissions"] = fac
		m.room.space_members = lambda doc: (["sam@example.com"], None)
		frappe_stub.session.user = "Administrator"
		try:
			where, why = m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales-1")}, [])
			self.assertEqual(where, m.constants.PRIVATELY)
			self.assertIn("KPI-Sales-1", why)
			self.assertEqual(frappe_stub.session.user, "Administrator")
			self.assertEqual(m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales-2")}, []), (m.constants.IN_THREAD, ""))
			# A member who may see the revenue row too reads all the asker read: in the thread.
			roles["sam@example.com"] = ["Sales Manager", "Accounts Manager"]
			self.assertEqual(m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales-1")}, []), (m.constants.IN_THREAD, ""))
			# The other way round, a member reading more than the asker leaks nothing: in the thread.
			roles["sam@example.com"], roles["pat@example.com"] = ["Sales Manager", "Accounts Manager"], ["Sales Manager"]
			self.assertEqual(m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales-1")}, []), (m.constants.IN_THREAD, ""))
			# A record that cannot be read back is not readable.
			roles["pat@example.com"] = ["Sales Manager", "Accounts Manager"]
			frappe_stub.get_doc = lambda doctype, name: (_ for _ in ()).throw(KeyError(name))
			self.assertEqual(m.room.check(self._space_doc(), {("KPI Snapshot", "KPI-Sales-2")}, [])[0], m.constants.PRIVATELY)
			self.assertEqual(frappe_stub.session.user, "Administrator")
		finally:
			for k, v in saved.items():
				if v is None:
					frappe_stub.__dict__.pop(k, None)
				else:
					setattr(frappe_stub, k, v)
			m.room.space_members = saved_members
			frappe_stub.session.user = saved_user
			sys.modules.pop("frappe_assistant_core.utils.permissions", None)
			sys.modules.pop("frappe.permissions", None)

	def test_a_view_holds_only_what_its_reader_was_given(self):
		"""Frappe's as_dict reads a field apply_fieldlevel_read_permissions removed as missing and casts
		it, so a hidden number comes back 0. The view leaves it out instead, or a member who may see more
		than the asker would seem to read a different value, and every answer would go private whenever a
		manager is in the space. A masked field is left out too, and so are the two timestamps."""

		def hide(*fields):
			def rule(doc):
				for field in fields:
					doc.__dict__.pop(field, None)

			return rule

		def view(rule=None, masked=()):
			doc = _Record("Project", "PRJ-1", rule=rule, project_name="Plaza", total=5000.0, note="call first")
			doc.flags.masked_fieldnames = set(masked)
			doc.apply_fieldlevel_read_permissions()
			return m.room.readable(doc)

		whole, hidden, masked = view(), view(hide("total")), view(masked=("note",))
		self.assertEqual(whole["total"], 5000.0)
		self.assertNotIn("total", hidden)
		self.assertNotIn("note", masked)
		self.assertFalse({"creation", "modified"} & set(whole))
		self.assertTrue(m.room.covers(whole, hidden))
		self.assertFalse(m.room.covers(hidden, whole))
		self.assertFalse(m.room.covers(masked, whole))
		self.assertTrue(m.room.covers(whole, masked))
		self.assertTrue(m.room.covers(whole, whole))
		rows = [{"name": "r1", "kpi_key": "pipeline_value"}, {"name": "r2", "kpi_key": "revenue_30"}]
		self.assertTrue(m.room.covers({"values": rows}, {"values": rows[:1]}))
		self.assertFalse(m.room.covers({"values": rows[:1]}, {"values": rows}))
		self.assertFalse(m.room.covers({"values": [dict(rows[0], kpi_key="x")]}, {"values": rows[:1]}))
		self.assertFalse(m.room.covers({"values": "r1"}, {"values": rows[:1]}))


def _load_kpi_money():
	"""``kpi_dashboards/money.py`` by its path: it is pure, and the package's own imports are not."""
	import importlib.util

	path = Path(__file__).resolve().parents[1] / "kpi_dashboards" / "money.py"
	spec = importlib.util.spec_from_file_location("_claude_chat_test_kpi_money", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class _Record:
	"""A Document as far as the room rule reads one: its fields held as attributes, and ``as_dict``
	reading a field that is no longer held as frappe does, cast to 0. ``rule`` stands for what the
	controller's apply_fieldlevel_read_permissions takes away for the signed-in reader."""

	def __init__(self, doctype, name, rule=None, **fields):
		self.__dict__.update(fields, doctype=doctype, name=name, creation="2026-12-14 08:00:00", modified="2026-12-14 08:00:00")
		self._fieldnames = ["doctype", "name", "creation", "modified", *fields]
		self._rule = rule
		self.flags = _Dict()

	def apply_fieldlevel_read_permissions(self):
		if self._rule:
			self._rule(self)

	def as_dict(self, convert_dates_to_str=False):
		out = {}
		for field in self._fieldnames:
			value = self.__dict__.get(field, 0)
			if isinstance(value, list):
				value = [row.as_dict(convert_dates_to_str) for row in value]
			out[field] = value
		return out


class _Card(_Dict):
	def has_value_changed(self, field):
		return self.get("_changed", True)


class TestSpaceSwitch(unittest.TestCase):
	"""A space is on only while its row in Claude Chat Settings is ticked. In a space that is off, nothing
	is posted: not the intro when someone adds the app, not a refusal, not an answer, not a note."""

	def setUp(self):
		frappe_stub.records = {}
		frappe_stub.links = {"L1": {"chat_user": "users/42", "status": "Linked", "user": "pat@example.com"}}
		frappe_stub.inserted.clear()
		frappe_stub.enqueued.clear()
		self.posted = []

	def tearDown(self):
		baseline_tables()
		frappe_stub.records = {}
		frappe_stub.links = {}
		for name in ("sql", "commit", "exists"):
			frappe_stub.db.__dict__.pop(name, None)

	def _handle(self, payload, linked="pat@example.com"):
		original = m.link.check, m.link.issue_token, m.chat_api.create_message, m.chat_api.client_message_id
		m.link.check = lambda chat_user: (linked, None)
		m.link.issue_token = lambda event: "T" * 43
		m.chat_api.create_message = lambda *a, **k: self.posted.append(a) or {"name": "spaces/AAA/messages/W1"}
		m.chat_api.client_message_id = lambda name: "client-" + name.lower()
		try:
			return m.events.handle(m.events.normalize(payload))
		finally:
			m.link.check, m.link.issue_token, m.chat_api.create_message, m.chat_api.client_message_id = original

	def test_a_space_that_is_off_gets_nothing_at_all(self):
		for rows in ([], [_Dict(space="spaces/AAA", enabled=0)], [_Dict(space="spaces/BBB", enabled=1)]):
			frappe_stub.settings["spaces"] = rows
			for payload in (
				_addon("addedToSpacePayload", space_type="SPACE"),
				_addon(space_type="SPACE"),
				_addon(text="", space_type="SPACE"),
				_addon(text="unlink", space_type="SPACE"),
				_addon(space_type="SPACE", email="x@other.com"),
			):
				for linked in ("pat@example.com", None):
					with self.subTest(rows=rows, payload=payload, linked=linked):
						self.assertIsNone(self._handle(payload, linked=linked))
		self.assertEqual((frappe_stub.inserted, frappe_stub.enqueued, self.posted), ([], [], []))

	def test_a_ticked_space_is_answered_and_direct_messages_need_no_row(self):
		self.assertIsNone(self._handle(_addon(space_type="SPACE")))
		self.assertEqual(len(frappe_stub.inserted), 1)
		frappe_stub.settings["spaces"] = []
		self.assertEqual(self._handle(_addon(text="help")), {"text": m.events.HELP})

	def test_a_direct_message_with_someone_else_in_it_is_a_space(self):
		unmarked = _addon(text="help")
		del unmarked["chat"]["messagePayload"]["space"]["singleUserBotDm"]
		frappe_stub.settings["spaces"] = []
		alone = [{"member": {"name": "users/42", "type": "HUMAN"}}, {"member": {"name": "users/app", "type": "BOT"}}]
		saved = m.chat_api.list_members
		try:
			m.chat_api.list_members = lambda space: alone
			self.assertEqual(self._handle(unmarked), {"text": m.events.HELP})
			m.chat_api.list_members = lambda space: [*alone, {"member": {"name": "users/7", "type": "HUMAN"}}]
			self.assertIsNone(self._handle(unmarked))
			m.chat_api.list_members = lambda space: (_ for _ in ()).throw(RuntimeError("no list"))
			self.assertIsNone(self._handle(unmarked))
		finally:
			m.chat_api.list_members = saved
		self.assertEqual(self.posted, [])

	def test_a_pasted_address_is_turned_into_the_space(self):
		for text in (
			"spaces/AAA",
			" spaces/AAA/ ",
			"https://chat.google.com/room/AAA?cls=7",
			"https://chat.google.com/room/AAA/T1?cls=10",
			"https://mail.google.com/chat/u/0/#chat/space/AAA",
		):
			with self.subTest(text=text):
				self.assertEqual(m.settings.space_name(text), "spaces/AAA")
		self.assertEqual(m.settings.space_name("AAA"), "AAA")  # matches no event, so the space stays off
		frappe_stub.settings["spaces"] = [_Dict(space="https://chat.google.com/room/AAA?cls=7", enabled=1)]
		self.assertEqual(m.settings.get().spaces, {"spaces/AAA"})
		self.assertTrue(m.settings.space_on("Direct message", "spaces/ZZZ"))
		self.assertFalse(m.settings.space_on("Space", "spaces/ZZZ"))
		doc = m.claude_chat_settings.ClaudeChatSettings()
		doc.__dict__.update(
			google_project_number="", endpoint_url="", allowed_domain="", effort="medium", max_tool_rounds=8,
			enabled=0, tools=[], spaces=[_Dict(space=" https://chat.google.com/room/AAA?cls=7 ")],
		)
		doc.validate()
		self.assertEqual(doc.spaces[0].space, "spaces/AAA")

	def test_the_job_posts_nothing_in_a_space_switched_off_since(self):
		finished, made = [], []
		saved = {k: getattr(m.agent, k) for k in ("_claim", "_finish", "LiveReply")}
		m.agent._claim = lambda request: _Dict(name=request, space_kind="Space", space="spaces/AAA")
		m.agent._finish = lambda doc, status, **kw: finished.append((status, kw.get("error")))
		# Only the "Working on it" message the event posted changes, to say this went unanswered.
		m.agent.LiveReply = lambda doc: types.SimpleNamespace(withdraw=lambda: made.append(doc.name))
		frappe_stub.settings["spaces"] = [_Dict(space="spaces/AAA", enabled=0)]
		try:
			m.agent.run("R1")
		finally:
			for k, v in saved.items():
				setattr(m.agent, k, v)
		self.assertEqual(made, ["R1"])
		self.assertEqual(finished, [("Failed", "Claude was switched off in this space before it answered.")])

	def test_an_answer_is_not_posted_once_its_space_is_switched_off(self):
		finished, withdrawn, posted = [], [], []

		class Reply:
			def __init__(self, doc):
				pass

			def withdraw(self):
				withdrawn.append(True)

			def final(self, *a):
				posted.append(a)
				return True

		def converse(doc, reply, trail):
			frappe_stub.settings["spaces"] = [_Dict(space="spaces/AAA", enabled=0)]  # switched off meanwhile
			return "PRJ-1 is Open.", None, []

		names = ("_claim", "_finish", "LiveReply", "converse", "where_to_answer", "_linked_asker", "_mark_cards", "_unmark_cards")
		saved = {k: getattr(m.agent, k) for k in names}
		m.agent._claim = lambda request: _Dict(name=request, space_kind="Space", space="spaces/AAA")
		m.agent._finish = lambda doc, status, **kw: finished.append((status, kw.get("answer"), kw.get("error")))
		m.agent.LiveReply = Reply
		m.agent.converse = converse
		m.agent.where_to_answer = lambda doc, trail: (m.constants.IN_THREAD, "")
		m.agent._linked_asker = lambda doc: "pat@example.com"
		m.agent._mark_cards = lambda doc: None
		m.agent._unmark_cards = lambda: None
		try:
			m.agent.run("R1")
		finally:
			for k, v in saved.items():
				setattr(m.agent, k, v)
		self.assertEqual((posted, withdrawn), ([], [True]))
		(status, answer, error), = finished
		self.assertEqual(status, "Failed")
		self.assertIn("PRJ-1", answer)  # kept on the record
		self.assertIn("while it worked", error)

	def test_load_spaces_lists_spaces_and_group_chats_not_direct_messages(self):
		original = m.chat_api.all_spaces
		m.chat_api.all_spaces = lambda: [
			{"name": "spaces/AAA", "displayName": "Ops", "spaceType": "SPACE"},
			{"name": "spaces/DM1", "spaceType": "DIRECT_MESSAGE"},
			{"name": "spaces/GC1", "spaceType": "GROUP_CHAT"},
		]
		asked = []
		frappe_stub.only_for = lambda roles, *a, **k: asked.append(roles)
		try:
			rows = m.settings.space_catalog()
		finally:
			m.chat_api.all_spaces = original
			del frappe_stub.only_for
		self.assertEqual(asked, ["System Manager"])
		self.assertEqual(
			rows, [{"space": "spaces/AAA", "space_label": "Ops"}, {"space": "spaces/GC1", "space_label": ""}]
		)


class TestChanges(unittest.TestCase):
	"""A change Claude proposed in Chat: the note when its card is decided (claude_chat/changes.py)."""

	def setUp(self):
		frappe_stub.enqueued.clear()

	def card(self, **kw):
		return _Card(
			dict(
				name="AI-PA-1",
				client_id="claude-chat",
				status="Executed",
				session_id="R1",
				summary="Update Project PRJ-1: status → Completed",
				requested_by="pat@example.com",
				error="",
			),
			**kw,
		)

	def test_only_this_apps_cards_and_only_when_they_end(self):
		m.changes.on_action_update(self.card())
		method, kw = frappe_stub.enqueued[0]
		self.assertEqual(method, m.constants.NOTE_JOB_METHOD)
		self.assertEqual((kw["action"], kw["request"], kw["queue"]), ("AI-PA-1", "R1", "short"))
		self.assertTrue(kw["enqueue_after_commit"])
		self.assertEqual(kw["job_id"], "claude_chat_note::AI-PA-1::Executed")
		frappe_stub.enqueued.clear()
		for card in (
			self.card(client_id="claude-desktop"),
			self.card(client_id=None),
			self.card(status="Pending"),
			self.card(status="Confirmed"),
			self.card(_changed=False),
			self.card(session_id=""),
		):
			m.changes.on_action_update(card)
		self.assertEqual(frappe_stub.enqueued, [])

	def test_the_hook_never_raises(self):
		class Broken(_Card):
			def has_value_changed(self, field):
				raise RuntimeError("boom")

		m.changes.on_action_update(Broken(self.card()))  # logged, not raised

	def test_where_and_what(self):
		place = m.changes.note_place
		self.assertEqual(place(_Dict(space_kind="Direct message")), m.constants.IN_DIRECT_MESSAGE)
		self.assertEqual(place(_Dict(space_kind="Space", visibility="Thread")), m.constants.IN_THREAD)
		# Still running when the card was decided: no visibility yet, so privately.
		for visibility in ("Private", None, ""):
			self.assertEqual(place(_Dict(space_kind="Space", visibility=visibility)), m.constants.PRIVATELY)
		for status in m.constants.DONE_STATUSES:
			with self.subTest(status=status):
				public = m.changes.note_text(self.card(status=status, error="Boom <users/all>"), public=True)
				self.assertTrue(public)
				self.assertNotIn("PRJ-1", public)
				self.assertNotIn("Boom", public)
				private = m.changes.note_text(self.card(status=status, error="Boom <users/all>"))
				self.assertIn("PRJ-1", private)
				self.assertNotIn("<users/all>", private)
		self.assertIn("Boom", m.changes.note_text(self.card(status="Failed", error="Boom")))

	def _post(self, card, request):
		posted = []
		values = {"AI Pending Action": card, "Claude Chat Request": request}
		frappe_stub.db.get_value = lambda doctype, name, fields=None, as_dict=False, **k: values.get(doctype)
		original = m.chat_api.create_message
		m.chat_api.create_message = lambda space, body, **kw: posted.append((space, body["text"], kw))
		try:
			m.changes.post_note("AI-PA-1", "R1")
		finally:
			m.chat_api.create_message = original
			frappe_stub.db.__dict__.pop("get_value", None)
		return posted

	def test_post_note_goes_where_the_answer_went_and_only_for_its_own_request(self):
		request = _Dict(
			asker="pat@example.com",
			space="spaces/AAA",
			space_kind="Space",
			thread_name="spaces/AAA/threads/T1",
			chat_user="users/42",
			visibility="Private",
		)
		(space, text, kw), = self._post(self.card(), request)
		self.assertEqual((space, kw["private_viewer"], kw["thread_name"]), ("spaces/AAA", "users/42", "spaces/AAA/threads/T1"))
		self.assertIn("PRJ-1", text)
		(space, text, kw), = self._post(self.card(), _Dict(request, visibility="Thread"))
		self.assertIsNone(kw["private_viewer"])
		self.assertNotIn("PRJ-1", text)
		for card in (self.card(session_id="R2"), self.card(requested_by="sam@example.com"), self.card(status="Pending")):
			self.assertEqual(self._post(card, request), [])

	def test_a_private_note_with_no_one_to_show_it_to_is_not_posted(self):
		request = _Dict(
			asker="pat@example.com",
			space="spaces/AAA",
			space_kind="Space",
			thread_name="spaces/AAA/threads/T1",
			chat_user="",
			visibility="Private",
		)
		self.assertEqual(self._post(self.card(), request), [])

	def test_no_note_in_a_space_switched_off_since(self):
		request = _Dict(
			asker="pat@example.com",
			space="spaces/AAA",
			space_kind="Space",
			thread_name="spaces/AAA/threads/T1",
			chat_user="users/42",
			visibility="Thread",
		)
		frappe_stub.settings["spaces"] = [_Dict(space="spaces/AAA", enabled=0)]
		try:
			self.assertEqual(self._post(self.card(), request), [])
			self.assertEqual(len(self._post(self.card(), _Dict(request, space_kind="Direct message"))), 1)
			# Claude Chat switched off altogether: no note anywhere, a direct message included.
			frappe_stub.settings["enabled"] = 0
			self.assertEqual(self._post(self.card(), _Dict(request, space_kind="Direct message")), [])
		finally:
			frappe_stub.settings["enabled"] = 1
			baseline_tables()


class TestWrites(unittest.TestCase):
	"""Changes are offered only while all three hold, and each becomes a card traced to the request."""

	def setUp(self):
		frappe_stub.session.user = "pat@example.com"
		anthropic_stub.calls.clear()
		registry_stub.Registry.executed.clear()
		self.base = sys.modules["frappe_assistant_core.core.base_tool"].BaseTool
		self.original_execute = self.base._safe_execute

	def tearDown(self):
		baseline_tables()
		frappe_stub.single_values.clear()
		self.base._safe_execute = self.original_execute

	def _tick(self, *tools):
		frappe_stub.settings["tools"] = [*frappe_stub.settings["tools"], *(_Dict(tool=t, enabled=1) for t in tools)]

	def _all_on(self):
		self._tick("create_document")
		frappe_stub.single_values["ai_write_gating_enabled"] = 1

		def gated(self, arguments):
			return {}

		setattr(gated, m.constants.GATE_MARKER, True)
		self.base._safe_execute = gated

	def _names(self):
		return [t["name"] for t in m.agent.available_tools("pat@example.com")[0]]

	def test_fail_closed(self):
		self.assertEqual(self._names(), ["get_document", "search_documents"])
		self.assertIn("no change tool is ticked", m.agent.writes_ready(m.settings.get())[1])
		self._tick("create_document")
		self.assertNotIn("create_document", self._names())  # gating off: a write would run at once
		self.assertIn("write gating is off", m.agent.writes_ready(m.settings.get())[1])
		frappe_stub.single_values["ai_write_gating_enabled"] = 1
		self.assertNotIn("create_document", self._names())  # the gate is not attached here
		self.assertIn("not attached", m.agent.writes_ready(m.settings.get())[1])
		self._all_on()
		self.assertEqual(self._names(), ["create_document", "get_document", "search_documents"])
		self.assertNotIn("run_database_query", self._names())
		self.assertTrue(m.agent.writes_ready(m.settings.get())[0])

	def test_every_tool_is_off_until_its_row_is_ticked(self):
		self._all_on()
		frappe_stub.settings["tools"] = [
			_Dict(tool="create_document", enabled=0),
			_Dict(tool="search_documents", enabled=1),
			_Dict(tool="run_database_query", enabled=1),
		]
		# get_document has no row, create_document is unticked, and no row can add a tool Chat never offers
		self.assertEqual(self._names(), ["search_documents"])
		self.assertEqual(m.settings.enabled_tools(frappe_stub.settings["tools"]), {"search_documents", "run_database_query"})
		frappe_stub.settings["tools"] = []
		self.assertEqual(self._names(), [])
		self.assertFalse(m.agent.writes_ready(m.settings.get())[0])
		tool = json.loads(_read("claude_chat/doctype/claude_chat_tool/claude_chat_tool.json"))
		self.assertEqual({f["fieldname"]: f for f in tool["fields"]}["enabled"]["default"], "0")
		self.assertEqual(
			[m.settings.tool_kind(n) for n in ("get_document", "update_document", "run_database_query")],
			["Read", "Change", "Not offered"],
		)

	def test_the_settings_page_labels_rows_and_never_refuses_one(self):
		doc = m.claude_chat_settings.ClaudeChatSettings()
		doc.__dict__.update(
			google_project_number="", endpoint_url="", allowed_domain="", effort="medium", max_tool_rounds=8,
			enabled=0, tools=[_Dict(tool=" create_document "), _Dict(tool="a_tool_that_left")],
		)
		doc.validate()
		self.assertEqual([(r.tool, r.kind) for r in doc.tools], [("create_document", "Change"), ("a_tool_that_left", "Not offered")])

	def test_the_prompt_says_what_changes_mean(self):
		doc = _Dict(asker="pat@example.com", space_kind="Space", question_truncated=0)
		read_only = m.agent.system_blocks(doc, "https://erp.example.com")[0]["text"]
		changes = m.agent.system_blocks(doc, "https://erp.example.com", writes=True)[0]["text"]
		self.assertIn("You can only read", read_only)
		self.assertIn("confirms in ERPNext", changes)
		self.assertNotIn("CHANGES", read_only + changes)
		self.assertNotIn("ROOM", read_only + changes)

	def test_a_space_prompt_names_the_tools_the_room_rule_can_check(self):
		# In a space Claude is steered toward the tools the rule can clear for the thread, named from the
		# set the rule decides by (room.CHECKABLE_READ_TOOLS). A direct message's prompt names none.
		url = "https://erp.example.com"
		space = _Dict(asker="pat@example.com", space_kind="Space", question_truncated=0)
		direct = _Dict(asker="pat@example.com", space_kind="Direct message", question_truncated=0)
		offered = list(m.constants.READ_TOOLS)
		checkable = set(offered) & m.room.CHECKABLE_READ_TOOLS
		self.assertTrue({"get_document", "list_documents", "search_documents"} <= checkable)
		in_space = m.agent.system_blocks(space, url, tool_names=offered)[0]["text"]
		in_dm = m.agent.system_blocks(direct, url, tool_names=offered)[0]["text"]
		for name in checkable:
			self.assertRegex(in_space, rf"\b{name}\b")
			self.assertNotRegex(in_dm, rf"\b{name}\b")
		for name in set(offered) - checkable:
			self.assertNotRegex(in_space, rf"\b{name}\b", "an app tool is never named, so never suggested")
		self.assertIn("room rule can check", in_space)
		self.assertIn("goes to the person privately", in_space)  # an app tool may still be used
		self.assertNotIn("room rule", in_dm)
		self.assertNotIn("ROOM", in_space + in_dm)
		# It names only what this person was given, and a space with nothing checkable gets no line.
		some = m.agent.system_blocks(space, url, tool_names=["project_status_overview", "get_document", "water_calc"])[0]["text"]
		self.assertIn("get_document, whose records it can list; and water_calc, which read no record", some)
		self.assertNotRegex(some, r"\bsearch_documents\b|\bproject_status_overview\b")
		bare = m.agent.system_blocks(space, url, tool_names=["project_status_overview"])[0]["text"]
		self.assertEqual(bare, m.agent.system_blocks(direct, url, tool_names=["project_status_overview"])[0]["text"])

	def test_a_change_is_not_proposed_once_changes_are_switched_off(self):
		class Registry:
			calls = []

			def execute_tool(self, name, arguments):
				self.calls.append(name)
				return "{}"

		self._all_on()
		frappe_stub.single_values["ai_write_gating_enabled"] = 0  # switched off while Claude worked
		text, failed = m.agent.run_tool(Registry(), "create_document", {"doctype": "Task"}, {"create_document"})
		self.assertTrue(failed)
		self.assertIn("switched off", text)
		self.assertEqual(Registry.calls, [])

	def test_cards_are_traced_to_the_request_and_collected(self):
		self._all_on()
		doc = _Dict(name="R1")
		m.agent._mark_cards(doc)
		self.assertEqual(
			(frappe_stub.local.assistant_client_id, frappe_stub.local.assistant_session_id), ("claude-chat", "R1")
		)
		m.agent._unmark_cards()
		self.assertIsNone(frappe_stub.local.assistant_client_id)
		envelope = json.dumps(
			{
				"status": "awaiting_user_confirmation",
				"action_id": "AI-PA-1",
				"summary": "Create Task <users/all>",
				"approval_url": "https://erp.example.com/desk/ai-pending-action/AI-PA-1",
				"expires_in": "about 3 hours",
			}
		)

		class Registry:
			def execute_tool(self, name, arguments):
				return envelope

		trail = m.agent.Trail()
		_text, failed = m.agent.run_tool(Registry(), "create_document", {"doctype": "Task"}, {"create_document"}, trail)
		m.agent.run_tool(Registry(), "create_document", {"doctype": "Task"}, {"create_document"}, trail)
		self.assertFalse(failed)
		self.assertEqual([c["action_id"] for c in trail.cards], ["AI-PA-1"])  # a retried proposal, once
		lines = m.formatting.card_lines(trail.cards, "Here it is.")
		self.assertIn("<https://erp.example.com/desk/ai-pending-action/AI-PA-1|Create Task ‹users/all›>", lines)
		self.assertIn("about 3 hours", lines)
		self.assertEqual(m.formatting.card_lines(trail.cards, "Confirm it: https://erp.example.com/desk/ai-pending-action/AI-PA-1"), "")

	def test_a_failed_or_unknown_call_still_counts(self):
		class Registry:
			def execute_tool(self, name, arguments):
				raise PermissionError("no")

		trail = m.agent.Trail()
		m.agent.run_tool(Registry(), "get_document", {"doctype": "Project", "name": "PRJ-1"}, {"get_document"}, trail)
		self.assertEqual(trail.records, {("Project", "PRJ-1")})
		self.assertIn("failed", trail.unknown[0])  # its error text may quote anything
		m.agent.run_tool(registry_stub.Registry(), "maintenance_day_board", {}, {"maintenance_day_board"}, trail)
		self.assertEqual(len(trail.unknown), 2)

	@staticmethod
	def _earlier(name, minutes_ago, visibility, thread="spaces/AAA/threads/T1", asker="pat@example.com", space="spaces/AAA"):
		return _Dict(
			name=name,
			asker=asker,
			space=space,
			thread_name=thread,
			status="Answered",
			creation=NOW - datetime.timedelta(minutes=minutes_ago),
			question=f"q {name}",
			answer=f"a {name}",
			visibility=visibility,
		)

	def _history(self, doc, rows):
		"""``agent.history(doc)`` over ``rows`` through a ``get_all`` that applies the filters it is given,
		so a filter left out shows. Returns the turns, the trail and the filters asked for (None: no query)."""
		asked = {}

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, **_kw):
			self.assertEqual((doctype, order_by), ("Claude Chat Request", "creation desc"))
			asked["filters"] = dict(filters or {})
			kept = []
			for row in rows:
				keep = True
				for key, want in asked["filters"].items():
					if not isinstance(want, list):
						keep = keep and row.get(key) == want
					elif want[0] == "!=":
						keep = keep and row.get(key) != want[1]
					elif want[0] == ">":
						keep = keep and row.get(key) > want[1]
					else:
						raise AssertionError(f"a filter this fake does not apply: {key} {want}")
				if keep:
					kept.append(row)
			kept.sort(key=lambda r: r["creation"], reverse=True)
			return kept[:limit] if limit else kept

		saved = frappe_stub.get_all
		frappe_stub.get_all = get_all
		try:
			trail = m.agent.Trail()
			return m.agent.history(doc, trail), trail, asked.get("filters")
		finally:
			frappe_stub.get_all = saved

	def _space_rows(self):
		"""The asker's last hour in one space, as seen on prod: a dashboard answer that went privately in
		thread T1, then a one-record answer in the thread in T2."""
		return [
			self._earlier("R1", 30, "Private", thread="spaces/AAA/threads/T1"),
			self._earlier("R2", 20, "Thread", thread="spaces/AAA/threads/T2"),
			self._earlier("R0", 180, "Private", thread="spaces/AAA/threads/T3"),  # over two hours ago
			self._earlier("S1", 10, "Private", thread="spaces/AAA/threads/T4", asker="sam@example.com"),
			self._earlier("X1", 10, "Private", thread="spaces/BBB/threads/T5", space="spaces/BBB"),
		]

	def test_a_private_earlier_answer_keeps_its_own_thread_private(self):
		# A follow-up in the thread whose answer went privately: that answer goes back to Claude, so this
		# one may draw on it, and it goes privately too.
		rows = [*self._space_rows(), self._earlier("R3", 15, "Thread", thread="spaces/AAA/threads/T1")]
		doc = _Dict(name="R9", asker="pat@example.com", space="spaces/AAA", space_kind="Space", thread_name="spaces/AAA/threads/T1")
		turns, trail, asked = self._history(doc, rows)
		self.assertEqual(asked["thread_name"], "spaces/AAA/threads/T1")
		self.assertEqual([t["content"] for t in turns], ["q R1", "a R1", "q R3", "a R3"])  # oldest first
		self.assertEqual(trail.unknown, ["an earlier answer in this conversation was private"])
		self.assertEqual(m.agent.where_to_answer(_Dict(space_kind="Space"), trail)[0], m.constants.PRIVATELY)

	def test_a_new_thread_starts_clean(self):
		# A fresh mention is a thread of its own: the private answer in T1 is not sent to Claude with it,
		# so it does not make this answer private (requests l1g4pltjtl and lfkm4uct9f on 2026-12-14).
		doc = _Dict(name="R9", asker="pat@example.com", space="spaces/AAA", space_kind="Space", thread_name="spaces/AAA/threads/T6")
		turns, trail, asked = self._history(doc, self._space_rows())
		self.assertEqual(asked["thread_name"], "spaces/AAA/threads/T6")
		self.assertEqual((turns, trail.unknown), ([], []))
		# A follow-up in T2, whose answer went in the thread, keeps that answer as context and stays clean.
		doc.thread_name = "spaces/AAA/threads/T2"
		turns, trail, _asked = self._history(doc, self._space_rows())
		self.assertEqual([t["content"] for t in turns], ["q R2", "a R2"])
		self.assertEqual(trail.unknown, [])

	def test_a_space_question_with_no_thread_has_no_earlier_turns(self):
		doc = _Dict(name="R9", asker="pat@example.com", space="spaces/AAA", space_kind="Space", thread_name="")
		turns, trail, asked = self._history(doc, self._space_rows())
		self.assertIsNone(asked)  # never asked: "any thread" would be the whole space again
		self.assertEqual((turns, trail.unknown), ([], []))

	def test_a_direct_message_keeps_the_whole_conversation(self):
		# Unchanged: a direct message's turns come from the conversation, whatever thread Chat gave each.
		rows = [
			self._earlier("D1", 40, "Direct message", thread="spaces/DM1/threads/A", space="spaces/DM1"),
			self._earlier("D2", 20, "Direct message", thread="spaces/DM1/threads/B", space="spaces/DM1"),
		]
		doc = _Dict(name="D9", asker="pat@example.com", space="spaces/DM1", space_kind="Direct message", thread_name="spaces/DM1/threads/C")
		turns, trail, asked = self._history(doc, rows)
		self.assertNotIn("thread_name", asked)
		self.assertEqual([t["content"] for t in turns], ["q D1", "a D1", "q D2", "a D2"])
		self.assertEqual(trail.unknown, [])

	def test_where_to_answer(self):
		trail = m.agent.Trail()
		self.assertEqual(
			m.agent.where_to_answer(_Dict(space_kind="Direct message"), trail), (m.constants.IN_DIRECT_MESSAGE, "")
		)
		trail.cannot_tell("maintenance_day_board reads records the room rule cannot list")
		self.assertEqual(m.agent.where_to_answer(_Dict(space_kind="Space"), trail)[0], m.constants.PRIVATELY)


class TestLiveReplyInASpace(unittest.TestCase):
	def setUp(self):
		self.calls = []
		self.saved = m.chat_api.create_message, m.chat_api.update_message
		m.chat_api.create_message = lambda space, body, **kw: self.calls.append(("create", body["text"], kw)) or {"name": "spaces/AAA/messages/P1"}
		m.chat_api.update_message = lambda name, body, **kw: self.calls.append(("update", name, body["text"]))
		self.doc = _Dict(
			name="R1", space="spaces/AAA", space_kind="Space", thread_name="spaces/AAA/threads/T1",
			reply_message="spaces/AAA/messages/W1", chat_user="users/42",
		)

	def tearDown(self):
		m.chat_api.create_message, m.chat_api.update_message = self.saved

	def test_progress_in_a_space_names_no_record(self):
		reply = m.agent.LiveReply(self.doc)
		reply.progress([["done", "Opened Project PRJ-1"], ["running", "Listed Task"]])
		(_kind, _name, text), = self.calls
		self.assertNotIn("PRJ-1", text)
		self.assertIn("2 steps so far", text)

	def test_a_private_answer_goes_to_the_asker_alone(self):
		reply = m.agent.LiveReply(self.doc)
		self.assertTrue(reply.final("PRJ-1 is *Open*.", [["done", "Opened Project PRJ-1"]], m.constants.PRIVATELY))
		created, updated = self.calls
		self.assertEqual(created[0], "create")
		self.assertIn("PRJ-1 is *Open*.", created[1])
		self.assertEqual((created[2]["private_viewer"], created[2]["thread_name"]), ("users/42", "spaces/AAA/threads/T1"))
		self.assertEqual(updated, ("update", "spaces/AAA/messages/W1", m.agent.LiveReply.PRIVATE_NOTE))
		self.assertNotIn("PRJ-1", updated[2])

	def test_a_private_answer_that_cannot_be_sent_is_never_posted_publicly(self):
		def refuse(space, body, **kw):
			raise RuntimeError("403")

		m.chat_api.create_message = refuse
		reply = m.agent.LiveReply(self.doc)
		self.assertFalse(reply.final("PRJ-1 is *Open*.", [], m.constants.PRIVATELY))
		self.assertEqual(self.calls, [("update", "spaces/AAA/messages/W1", m.agent.LiveReply.PRIVATE_FAILED)])

	def test_a_space_switched_off_gets_a_plain_note_in_place_of_the_working_message(self):
		m.agent.LiveReply(self.doc).withdraw()
		self.assertEqual(self.calls, [("update", "spaces/AAA/messages/W1", m.agent.LiveReply.SWITCHED_OFF)])
		self.calls.clear()
		m.agent.LiveReply(_Dict(self.doc, reply_message="")).withdraw()
		self.assertEqual(self.calls, [])  # nothing was posted, so nothing is posted now

	def test_a_thread_answer_replaces_the_working_message(self):
		reply = m.agent.LiveReply(self.doc)
		self.assertTrue(reply.final("PRJ-1 is *Open*.", [], m.constants.IN_THREAD))
		self.assertEqual(self.calls, [("update", "spaces/AAA/messages/W1", "PRJ-1 is *Open*.")])


class TestChatApiPrivately(unittest.TestCase):
	def test_a_private_message_names_its_viewer_and_falls_back_from_a_thread_once(self):
		calls = []
		original = m.chat_api._call

		def call(method, path, params=None, body=None, retried=False):
			calls.append((dict(params or {}), dict(body or {})))
			if len(calls) == 1:
				raise m.chat_api.ChatAPIError(400, "INVALID_ARGUMENT")
			return {"name": "spaces/AAA/messages/P1"}

		m.chat_api._call = call
		try:
			m.chat_api.create_message("spaces/AAA", {"text": "hi"}, thread_name="spaces/AAA/threads/T1", private_viewer="users/42")
		finally:
			m.chat_api._call = original
		first, second = calls
		self.assertEqual(first[1]["privateMessageViewer"], {"name": "users/42"})
		self.assertIn("thread", first[1])
		self.assertNotIn("thread", second[1])
		self.assertEqual(second[1]["privateMessageViewer"], {"name": "users/42"})

	def test_members_are_read_page_by_page_with_groups_shown(self):
		pages = [{"memberships": [{"a": 1}], "nextPageToken": "p2"}, {"memberships": [{"b": 2}]}]
		seen = []
		original = m.chat_api._call
		m.chat_api._call = lambda method, path, params=None, body=None: seen.append(params) or pages[len(seen) - 1]
		try:
			self.assertEqual(m.chat_api.list_members("spaces/AAA"), [{"a": 1}, {"b": 2}])
		finally:
			m.chat_api._call = original
		self.assertEqual(seen[0]["showGroups"], "true")
		self.assertEqual(seen[1]["pageToken"], "p2")

	def test_answers_mention_nobody(self):
		self.assertEqual(m.formatting.to_chat_text("Hi <users/all> and <users/123|Sam>"), "Hi @someone and @someone")
		self.assertEqual(m.formatting.checklist([], public=True), "_Working on it…_")


class TestSpacePrivacyScope(unittest.TestCase):
	"""The chat.app.spaces token (v1.919.0): Google gives a named space's accessSettings only to that
	scope, app authentication with a Workspace admin's approval. It comes from the stored key alone, is
	cached apart from the chat.bot token, is used for the space read only, and Test connection says
	whether Google accepts it, posting nothing."""

	# A fake key: _token_from_key is replaced in setUp, so no test needs anything shaped like a real one.
	KEY_INFO = {
		"type": "service_account",
		"project_id": "example-project",
		"private_key": "FAKE-DO-NOT-USE",
		"client_email": "chat-poster@example-project.iam.gserviceaccount.com",
	}
	KEY = json.dumps(KEY_INFO)
	BOT, SPACES = "token-for-chat.bot", "token-for-chat.app.spaces"

	def setUp(self):
		requests = sys.modules["requests"]
		saved = (m.chat_api._token_from_key, m.chat_api._token_keyless, getattr(requests, "request", None))
		self.scopes = []

		def token_from_key(info, scope=m.constants.CHAT_BOT_SCOPE):
			self.scopes.append(scope)
			return "token-for-" + scope.rsplit("/", 1)[-1], 3600

		def keyless():
			raise m.chat_api.ChatAPIError("keyless", "the metadata server refused the chat.bot scope (403)")

		m.chat_api._token_from_key, m.chat_api._token_keyless = token_from_key, keyless
		frappe_stub.passwords["service_account_key"] = self.KEY
		self.calls, self.every_call = [], []
		self.answer = lambda method, path, token: (200, {})

		def request(method, url, params=None, json=None, headers=None, timeout=None):
			token = headers["Authorization"].split(" ", 1)[1]
			path = url[len(m.constants.CHAT_API) :]
			self.calls.append((method, path, token))
			self.every_call.append(method)
			status, body = self.answer(method, path, token)
			return types.SimpleNamespace(status_code=status, json=lambda: body, text="")

		requests.request = request

		def restore():
			m.chat_api._token_from_key, m.chat_api._token_keyless, requests.request = saved
			frappe_stub.passwords.pop("service_account_key", None)
			for key in (m.chat_api.TOKEN_CACHE_KEY, m.chat_api.SPACES_TOKEN_CACHE_KEY):
				frappe_stub.cache.delete_value(key)
			baseline_tables()

		self.addCleanup(restore)

	def test_the_space_read_uses_chat_app_spaces_and_a_cache_of_its_own(self):
		space = {"name": "spaces/AAA", "spaceType": "SPACE", "accessSettings": {"accessState": "PRIVATE"}}
		self.answer = lambda method, path, token: (200, space if token == self.SPACES else {"name": path})
		self.assertEqual(m.chat_api.get_space_access("spaces/AAA"), space)
		self.assertEqual(self.calls, [("GET", "spaces/AAA", self.SPACES)])
		self.assertEqual(self.scopes, [m.constants.CHAT_APP_SPACES_SCOPE])
		self.assertEqual(frappe_stub.cache.get_value(m.chat_api.SPACES_TOKEN_CACHE_KEY), self.SPACES)
		self.assertIsNone(frappe_stub.cache.get_value(m.chat_api.TOKEN_CACHE_KEY))
		# Everything else stays on chat.bot, from its own cache; the space token is not asked for again.
		m.chat_api.get_space("spaces/AAA")
		m.chat_api.get_space_access("spaces/AAA")
		self.assertEqual([c[2] for c in self.calls], [self.SPACES, self.BOT, self.SPACES])
		self.assertEqual(self.scopes, [m.constants.CHAT_APP_SPACES_SCOPE, m.constants.CHAT_BOT_SCOPE])
		self.assertNotEqual(m.chat_api.SPACES_TOKEN_CACHE_KEY, m.chat_api.TOKEN_CACHE_KEY)

	def test_a_401_drops_only_the_token_that_was_refused(self):
		frappe_stub.cache.set_value(m.chat_api.TOKEN_CACHE_KEY, json.dumps({"token": "bot-old", "source": "key"}))
		frappe_stub.cache.set_value(m.chat_api.SPACES_TOKEN_CACHE_KEY, "spaces-old")
		self.answer = lambda method, path, token: (401, {}) if token == "spaces-old" else (200, {"name": path})
		m.chat_api.get_space_access("spaces/AAA")
		self.assertEqual([c[2] for c in self.calls], ["spaces-old", self.SPACES])
		self.assertIn("bot-old", frappe_stub.cache.get_value(m.chat_api.TOKEN_CACHE_KEY))

	def test_no_key_means_no_space_read_and_no_keyless_try(self):
		frappe_stub.passwords.pop("service_account_key")
		with self.assertRaises(m.chat_api.ChatAPIError) as caught:
			m.chat_api.get_space_access("spaces/AAA")
		self.assertEqual(caught.exception.status, m.constants.NO_SERVICE_KEY)
		self.assertEqual((self.calls, self.scopes), ([], []))

	def test_a_token_google_will_not_issue_is_refused_with_its_own_status(self):
		def refuse(info, scope=None):
			raise RuntimeError("unauthorized_client")

		m.chat_api._token_from_key = refuse
		with self.assertRaises(m.chat_api.ChatAPIError) as caught:
			m.chat_api.get_space_access("spaces/AAA")
		self.assertEqual(caught.exception.status, m.constants.SPACES_TOKEN_REFUSED)
		self.assertEqual(self.calls, [])
		self.assertIsNone(frappe_stub.cache.get_value(m.chat_api.SPACES_TOKEN_CACHE_KEY))

	def test_storing_a_key_forgets_both_tokens(self):
		frappe_stub.cache.set_value(m.chat_api.TOKEN_CACHE_KEY, json.dumps({"token": "bot-old", "source": "key"}))
		frappe_stub.cache.set_value(m.chat_api.SPACES_TOKEN_CACHE_KEY, "spaces-old")
		saved = frappe_stub.db.commit
		stored = {}
		frappe_stub.only_for = lambda roles, *a, **k: None
		frappe_stub.get_single = lambda doctype: types.SimpleNamespace(
			set=lambda field, value: stored.__setitem__(field, value), save=lambda **kw: None
		)
		# set_service_account_key refuses a key with no PEM header, so this fake gets one at run time, from
		# fragments, as scripts/check_no_committed_secrets.py asks of PEM-shaped test data.
		pem = "-----BEGIN " + "PRIVATE KEY-----\nFAKE-DO-NOT-USE\n-----END " + "PRIVATE KEY-----\n"
		key = json.dumps(dict(self.KEY_INFO, private_key=pem))
		try:
			result = m.settings.set_service_account_key(key)
		finally:
			del frappe_stub.only_for, frappe_stub.get_single
			frappe_stub.db.commit = saved
		self.assertEqual(result, {"client_email": "chat-poster@example-project.iam.gserviceaccount.com"})
		self.assertEqual(stored, {"service_account_key": key})
		self.assertIsNone(frappe_stub.cache.get_value(m.chat_api.TOKEN_CACHE_KEY))
		self.assertIsNone(frappe_stub.cache.get_value(m.chat_api.SPACES_TOKEN_CACHE_KEY))

	def _test_connection(self):
		saved = m.auth.gateway_problem
		m.auth.gateway_problem = lambda: None
		frappe_stub.only_for = lambda roles, *a, **k: None
		try:
			return {row["check"]: row for row in m.settings.test_connection()}
		finally:
			m.auth.gateway_problem = saved
			del frappe_stub.only_for

	def test_test_connection_says_whether_the_space_privacy_check_can_run_and_posts_nothing(self):
		private = {"name": "spaces/AAA", "spaceType": "SPACE", "accessSettings": {"accessState": "PRIVATE"}}
		refused = {
			"error": {
				"status": "PERMISSION_DENIED",
				"message": "The administrator must grant the app the required OAuth authorization scope for this action.",
			}
		}

		def google(approved):
			def answer(method, path, token):
				if path == "spaces":
					return 200, {"spaces": []}
				if token == self.SPACES:
					return (200, private) if approved else (403, refused)
				return 200, {"name": path, "spaceType": "SPACE"}

			return answer

		self.answer = google(approved=True)
		line = self._test_connection()["Space privacy check"]
		self.assertTrue(line["ok"])
		self.assertIn("spaces/AAA is private", line["detail"])
		self.assertIn(("GET", "spaces/AAA", self.SPACES), self.calls)

		self.calls.clear()
		self.answer = google(approved=False)
		lines = self._test_connection()
		line = lines["Space privacy check"]
		self.assertFalse(line["ok"])
		self.assertIn("has not approved the chat.app.spaces scope", line["detail"])
		self.assertIn("setup step 11", line["detail"])
		self.assertTrue(lines["Posting to Google Chat"]["ok"])  # chat.bot is not affected

		# With no space ticked, the first named space the app is in (never a direct message).
		self.calls.clear()
		frappe_stub.settings["spaces"] = []
		listed = [{"name": "spaces/DM", "spaceType": "DIRECT_MESSAGE"}, {"name": "spaces/BBB", "spaceType": "SPACE"}]
		self.answer = lambda method, path, token: (
			(200, {"spaces": listed}) if path == "spaces" else (200, dict(private, name=path))
		)
		self.assertIn("spaces/BBB is private", self._test_connection()["Space privacy check"]["detail"])
		self.assertIn(("GET", "spaces/BBB", self.SPACES), self.calls)
		self.assertNotIn("spaces/DM", [c[1] for c in self.calls])

		# Without a key it cannot run at all, and says so.
		self.calls.clear()
		frappe_stub.passwords.pop("service_account_key")
		line = self._test_connection()["Space privacy check"]
		self.assertFalse(line["ok"])
		self.assertIn("No service account key is stored", line["detail"])

		# Every call Test connection made, in every case above, was a read.
		self.assertEqual(set(self.every_call), {"GET"})
		self.assertIn("11. **Approve the space privacy check", _read("claude_chat/README.md"))

	def test_test_connection_posts_nothing_in_any_case(self):
		self.answer = lambda method, path, token: (200, {"spaces": [], "name": path})
		self._test_connection()
		self.assertTrue(self.calls)
		self.assertEqual({c[0] for c in self.calls}, {"GET"})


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

	def test_every_change_tool_is_one_the_gate_counts_as_a_write(self):
		"""Each change becomes a card only because the gate calls its tool a write. A name here the gate
		read as read-only would run at once, with no card."""
		gate = _read("assistant_tools/_gate.py")
		writes = _string_set(gate, "EXPLICIT_MUTATING") | _string_set(gate, "APP_MUTATING")
		self.assertEqual(set(m.constants.WRITE_TOOLS) - writes, set())
		self.assertEqual(set(m.constants.WRITE_TOOLS) & set(m.constants.READ_TOOLS), set())
		for name in ("delete_document", "cancel_document", "submit_document", "run_python_code", "send_email"):
			self.assertNotIn(name, m.constants.WRITE_TOOLS)
		marker = ast.literal_eval(gate.split("GATE_MARKER = ", 1)[1].splitlines()[0])
		self.assertEqual(m.constants.GATE_MARKER, marker)
		# The gate names this job's cards by these two attributes (_client_id, _session_id).
		self.assertIn('getattr(local, "assistant_client_id", None)', gate)
		self.assertIn('getattr(local, "assistant_session_id", None)', gate)
		# Every change is a card: the gate makes no exception for this client (its own suite tests how).
		self.assertIn(m.constants.CLIENT_ID, _string_set(gate, "ALWAYS_CARD_CLIENTS"))
		# Only the asker may decide a card from a shared space: the confirm endpoints know this client by
		# their own copy of its id, and read where it was asked from the request's space_kind.
		api = _read("assistant_tools/gating_api.py")
		copy = ast.literal_eval(api.split("CLAUDE_CHAT_CLIENT_ID = ", 1)[1].splitlines()[0])
		self.assertEqual(copy, m.constants.CLIENT_ID)
		self.assertIn('frappe.db.get_value("Claude Chat Request", request, "space_kind")', api)
		request = json.loads(_read("claude_chat/doctype/claude_chat_request/claude_chat_request.json"))
		(space_kind,) = [f for f in request["fields"] if f["fieldname"] == "space_kind"]
		self.assertIn("Direct message", space_kind["options"].split("\n"))

	def test_changes_are_off_until_ticked_and_the_note_hook_is_wired(self):
		doc = json.loads(_read("claude_chat/doctype/claude_chat_settings/claude_chat_settings.json"))
		fields = {f["fieldname"]: f for f in doc["fields"]}
		self.assertNotIn("allow_changes", fields)  # the tool table is the one switch
		self.assertEqual((fields["tools"]["fieldtype"], fields["tools"]["options"]), ("Table", "Claude Chat Tool"))
		self.assertEqual((fields["spaces"]["fieldtype"], fields["spaces"]["options"]), ("Table", "Claude Chat Space"))
		self.assertEqual(set(doc["field_order"]), set(fields))
		for child in ("Claude Chat Tool", "Claude Chat Space"):
			slug = child.lower().replace(" ", "_")
			table = json.loads(_read(f"claude_chat/doctype/{slug}/{slug}.json"))
			self.assertEqual((table["istable"], table["module"], table["name"]), (1, "Claude Chat", child))
			self.assertEqual({f["fieldname"]: f for f in table["fields"]}["enabled"]["default"], "0", child)
		script = _read("claude_chat/doctype/claude_chat_settings/claude_chat_settings.js")
		self.assertNotIn("enabled: 1", script)  # neither Load button switches anything on
		self.assertEqual(script.count("enabled: 0"), 2)
		request = json.loads(_read("claude_chat/doctype/claude_chat_request/claude_chat_request.json"))
		fields = {f["fieldname"]: f for f in request["fields"]}
		self.assertEqual(
			fields["visibility"]["options"].split("\n")[1:],
			[m.constants.IN_DIRECT_MESSAGE, m.constants.IN_THREAD, m.constants.PRIVATELY],
		)
		self.assertEqual(set(request["field_order"]), set(fields))
		hooks = _read("hooks.py")
		self.assertIn(
			'"AI Pending Action": {\n\t\t"on_update": "erpnext_enhancements.claude_chat.changes.on_action_update",',
			hooks,
		)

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
