"""``kremio_actions/mcp_guard.py``: Kremio Connect's MCP server stays off on this site.

Covers the request guard (every refused spelling of a call into ``kremio_connect.mcp``, the names
merely like it that pass, ``cmd`` and ``query`` in the form, the kill switch on and off, and that
every other request passes without raising), the Kremio Settings refusal (each switch, all off,
install and migrate storing them off, the kill switch), the save frappe's ``init_singles`` makes
on install under ``ignore_validate`` (caught on ``before_validate``), and the inert case: the module imports
without Kremio Connect, and Frappe's doc_event lookup never reaches the handler for another
DocType.

A stand-in ``frappe`` is put in ``sys.modules`` in ``setUpModule`` and taken out again in
``tearDownModule``. werkzeug is not installed in CI, so the refusal tests give the module a small
stand-in for it; one test runs against the real werkzeug when it is importable.

Run: python -m unittest erpnext_enhancements.tests.test_kremio_mcp_guard
"""

import ast
import contextlib
import importlib
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

HOOKS = REPO_ROOT / "erpnext_enhancements" / "hooks.py"
MODULE = "erpnext_enhancements.kremio_actions.mcp_guard"
MODULE_FILE = REPO_ROOT / "erpnext_enhancements" / "kremio_actions" / "mcp_guard.py"
REQUEST_HOOK = f"{MODULE}.refuse_mcp_requests"
SETTINGS_HOOK = f"{MODULE}.refuse_mcp_settings"

#: The four switches, by their names in Kremio Settings at kremio-connect 924e14e (v0.12.0).
FIELDS = ("enable_mcp", "mcp_allow_commit", "mcp_allow_admin_tools", "mcp_allow_method_tools")

STATE = {}
_saved_modules = {}
guard = None


class _Flags(dict):
	"""frappe._dict's shape: a missing flag reads None."""

	def __getattr__(self, name):
		return self.get(name)


class _Request:
	def __init__(self, path="/", method="POST"):
		self.path = path
		self.method = method


class _ExplodingRequest:
	"""A request whose every attribute raises: the hook must still not raise."""

	def __getattr__(self, name):
		raise RuntimeError(name)


class _ExplodingConf:
	def get(self, key, default=None):
		raise RuntimeError("conf unavailable")


class _ValidationError(Exception):
	pass


class _DoesNotExistError(Exception):
	pass


class _Doc:
	def __init__(self, **values):
		self.values = dict(values)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, value):
		self.values[key] = value


def _throw(message, exc=_ValidationError, title=None):
	raise exc(message)


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")
	frappe.local = types.SimpleNamespace(request=None, form_dict={})
	frappe.conf = {}
	frappe.flags = _Flags()
	frappe.throw = _throw
	frappe.ValidationError = _ValidationError
	frappe.DoesNotExistError = _DoesNotExistError
	STATE["frappe"] = frappe
	sys.modules["frappe"] = frappe


def setUpModule():
	global guard
	for name in ("frappe", MODULE, "kremio_connect"):
		_saved_modules[name] = sys.modules.pop(name, None)
	_install_frappe_stub()
	guard = importlib.import_module(MODULE)


def tearDownModule():
	for name, module in _saved_modules.items():
		sys.modules.pop(name, None)
		if module is not None:
			sys.modules[name] = module


def _werkzeug_stub():
	"""Just enough of werkzeug for ``refusal_exception``: a Response and NotFound."""

	class Response:
		def __init__(self, body, status=200, mimetype=None):
			self.data = body
			self.status_code = status
			self.mimetype = mimetype

	class HTTPException(Exception):
		def __init__(self, description=None, response=None):
			super().__init__(description)
			self.response = response

	class NotFound(HTTPException):
		code = 404

	package = types.ModuleType("werkzeug")
	exceptions = types.ModuleType("werkzeug.exceptions")
	exceptions.HTTPException = HTTPException
	exceptions.NotFound = NotFound
	wrappers = types.ModuleType("werkzeug.wrappers")
	wrappers.Response = Response
	package.exceptions = exceptions
	package.wrappers = wrappers
	return {"werkzeug": package, "werkzeug.exceptions": exceptions, "werkzeug.wrappers": wrappers}


def _top_level(name):
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(t, ast.Name) and t.id == name for t in node.targets
		):
			return ast.literal_eval(node.value)
	raise AssertionError(f"hooks.py has no top-level {name}")


class _Base(unittest.TestCase):
	def setUp(self):
		frappe = STATE["frappe"]
		frappe.local.request = None
		frappe.local.form_dict = {}
		frappe.conf = {}
		frappe.flags = _Flags()
		self.frappe = frappe
		patcher = mock.patch.dict(sys.modules, _werkzeug_stub())
		patcher.start()
		self.addCleanup(patcher.stop)

	def request(self, path="/", method="POST", **form):
		self.frappe.local.request = _Request(path, method)
		self.frappe.local.form_dict = dict(form)

	def assertRefused(self):
		with self.assertRaises(Exception) as caught:
			guard.refuse_mcp_requests()
		exc = caught.exception
		self.assertEqual(getattr(exc, "code", None), 404, repr(exc))
		self.assertEqual(exc.response.status_code, 404)
		self.assertIn("Not found", exc.response.data)

	def assertPasses(self):
		self.assertIsNone(guard.refuse_mcp_requests())


# ---------------------------------------------------------------- names and paths

REFUSED_NAMES = (
	"kremio_connect.mcp.handle",
	"kremio_connect.mcp.endpoint.handle",
	"kremio_connect.mcp.oauth_compat.register_client",
	"kremio_connect.mcp",
	"kremio_connect.mcp.",
	" kremio_connect.mcp.handle ",
	"kremio_connect.mcp.handle\n",
	"KREMIO_CONNECT.MCP.HANDLE",
	"Kremio_Connect.Mcp.Handle",
	"kremio_connect%2Emcp.handle",
	"kremio_connect%2emcp%2ehandle",
	"kremio_connect..mcp.handle",
	".kremio_connect.mcp.handle",
	"kremio_connect. mcp .handle",
	"kremio_connect.mcp.handle/anything",
	"kremio_connect.ｍcp.handle",  # FULLWIDTH m, NFKC folds it to m
)

PASSED_NAMES = (
	"kremio_connect.mcpx",
	"kremio_connect.mcpx.handle",
	"kremio_connect.mcp_tools.handle",
	"kremio_connect.api.handle",
	"kremio_connect.actions.mcp.handle",
	"kremio_connectx.mcp.handle",
	"frappe.integrations.oauth2.register_client",
	"frappe_assistant_core.api.oauth_registration.register_client",
	"erpnext_enhancements.api.time_kiosk.log_time",
	"frappe.auth.get_logged_user",
	"mcp.handle",
	"",
	None,
	5,
	["kremio_connect.mcp.handle"],
)


class TestNames(unittest.TestCase):
	def test_refused(self):
		for name in REFUSED_NAMES:
			with self.subTest(name=name):
				self.assertTrue(guard.names_kremio_mcp(name))

	def test_passed(self):
		for name in PASSED_NAMES:
			with self.subTest(name=name):
				self.assertFalse(guard.names_kremio_mcp(name))


REFUSED_PATHS = (
	"/api/method/kremio_connect.mcp.handle",
	"/api/v1/method/kremio_connect.mcp.handle",
	"/api/v2/method/kremio_connect.mcp.handle",
	"/api/method/kremio_connect.mcp.handle/",
	"/api/v2/method/kremio_connect.mcp.handle/",
	"/api/method/kremio_connect.mcp.endpoint.handle",
	"/api/method/kremio_connect.mcp.oauth_compat.register_client",
	# v1 keeps the part before the first slash
	"/api/method/kremio_connect.mcp.handle/tools/call",
	# v2's /method/<doctype>/<method>
	"/api/v2/method/Kremio Settings/kremio_connect.mcp.handle",
	"/api/method/kremio_connect%2Emcp.handle",
	"/api/method/kremio_connect%252Emcp.handle",
	"/API/Method/KREMIO_CONNECT.MCP.HANDLE",
	"/api/V2/method/kremio_connect.mcp.handle",
	"//api//method//kremio_connect.mcp.handle",
	"/api/method/%20kremio_connect.mcp.handle",
)

PASSED_PATHS = (
	"/api/method/kremio_connect.mcpx.handle",
	"/api/method/kremio_connect.api.session",
	"/api/method/frappe.integrations.oauth2.register_client",
	"/api/method/frappe_assistant_core.api.fac_endpoint.handle_mcp",
	"/api/v2/method/frappe.auth.get_logged_user",
	"/api/v2/mcp",
	# not a method route: a document that happens to carry the name
	"/api/resource/Note/kremio_connect.mcp.handle",
	"/api/v2/document/Kremio Settings/Kremio Settings",
	"/app/kremio-settings",
	"/kremio_connect.mcp.handle",
	"/api/method",
	"/api/kremio_connect.mcp.handle",
	"/",
	"",
	None,
)


class TestPaths(unittest.TestCase):
	def test_refused(self):
		for path in REFUSED_PATHS:
			with self.subTest(path=path):
				self.assertTrue(guard.is_kremio_mcp_path(path))

	def test_passed(self):
		for path in PASSED_PATHS:
			with self.subTest(path=path):
				self.assertFalse(guard.is_kremio_mcp_path(path))


# ---------------------------------------------------------------- the request guard


class TestRequestGuard(_Base):
	def test_every_refused_path_is_a_404_for_every_method(self):
		for path in REFUSED_PATHS:
			for method in ("GET", "HEAD", "POST", "DELETE", "OPTIONS"):
				with self.subTest(path=path, method=method):
					self.request(path, method)
					self.assertRefused()

	def test_cmd_naming_the_package_is_refused_on_any_path(self):
		for path in ("/", "/app", "/api/method/frappe.ping", "/api/method/login"):
			for name in REFUSED_NAMES:
				with self.subTest(path=path, name=name):
					self.request(path, cmd=name)
					self.assertRefused()

	def test_a_search_query_naming_the_package_is_refused(self):
		self.request(
			"/api/method/frappe.desk.search.search_link",
			"GET",
			doctype="User",
			txt="a",
			query="kremio_connect.mcp.handle",
		)
		self.assertRefused()

	def test_other_requests_pass(self):
		for path in PASSED_PATHS:
			with self.subTest(path=path):
				self.request(path)
				self.assertPasses()

	def test_other_cmds_and_queries_pass(self):
		for name in PASSED_NAMES:
			with self.subTest(name=name):
				self.request("/", cmd=name, query=name)
				self.assertPasses()

	def test_no_request_passes(self):
		self.frappe.local.request = None
		self.assertPasses()

	def test_an_exploding_request_never_raises(self):
		self.frappe.local.request = _ExplodingRequest()
		self.assertPasses()

	def test_kill_switch_on_lets_it_through(self):
		for value in (1, True, "1", "yes", "true"):
			with self.subTest(value=value):
				self.frappe.conf = {"allow_kremio_mcp": value}
				self.request("/api/method/kremio_connect.mcp.handle")
				self.assertPasses()
				self.request("/", cmd="kremio_connect.mcp.handle")
				self.assertPasses()

	def test_kill_switch_off_still_refuses(self):
		for value in (None, 0, False, "", "0", " 0 ", "false", "False", "no", "off"):
			with self.subTest(value=value):
				self.frappe.conf = {"allow_kremio_mcp": value}
				self.request("/api/method/kremio_connect.mcp.handle")
				self.assertRefused()

	def test_an_unreadable_kill_switch_refuses(self):
		self.frappe.conf = _ExplodingConf()
		self.request("/api/method/kremio_connect.mcp.handle")
		self.assertRefused()

	def test_other_requests_never_read_the_kill_switch(self):
		self.frappe.conf = _ExplodingConf()
		self.request("/api/method/frappe.auth.get_logged_user")
		self.assertPasses()

	def test_without_werkzeug_it_raises_does_not_exist(self):
		self.request("/api/method/kremio_connect.mcp.handle")
		with mock.patch.dict(sys.modules, {"werkzeug.exceptions": None}):
			with self.assertRaises(_DoesNotExistError):
				guard.refuse_mcp_requests()


class TestRealWerkzeug(unittest.TestCase):
	def test_the_response_frappe_sends_is_a_json_404(self):
		try:
			importlib.import_module("werkzeug.exceptions")
		except ImportError:
			self.skipTest("werkzeug is not installed")
		exc = guard.refusal_exception()
		response = exc.get_response({})
		self.assertEqual(response.status_code, 404)
		self.assertEqual(response.mimetype, "application/json")
		self.assertIn(b"Not found", response.get_data())


# ---------------------------------------------------------------- the settings refusal


class TestSettingsRefusal(_Base):
	def test_each_switch_on_is_refused(self):
		for field in FIELDS:
			for value in (1, "1", True):
				with self.subTest(field=field, value=value):
					doc = _Doc(**{f: 0 for f in FIELDS})
					doc.set(field, value)
					with self.assertRaises(_ValidationError) as caught:
						guard.refuse_mcp_settings(doc, "validate")
					message = str(caught.exception)
					self.assertIn(field, message)
					self.assertIn("allow_kremio_mcp", message)
					self.assertIn("Frappe Assistant Core", message)
					self.assertIn("AI Pending Action", message)
					self.assertEqual(doc.get(field), value, "a refusal changes nothing")

	def test_all_off_saves(self):
		doc = _Doc(**{f: 0 for f in FIELDS}, enable_mobile=1, enable_push=1)
		self.assertIsNone(guard.refuse_mcp_settings(doc, "validate"))

	def test_unset_switches_save(self):
		for value in (None, "", "0", 0.0):
			with self.subTest(value=value):
				doc = _Doc(**{f: value for f in FIELDS})
				self.assertIsNone(guard.refuse_mcp_settings(doc, "validate"))

	def test_the_message_names_every_switch_that_is_on(self):
		doc = _Doc(**{f: 1 for f in FIELDS})
		with self.assertRaises(_ValidationError) as caught:
			guard.refuse_mcp_settings(doc, "validate")
		for field in FIELDS:
			self.assertIn(field, str(caught.exception))

	def test_kill_switch_on_lifts_it(self):
		self.frappe.conf = {"allow_kremio_mcp": 1}
		doc = _Doc(**{f: 1 for f in FIELDS})
		self.assertIsNone(guard.refuse_mcp_settings(doc, "validate"))
		self.assertEqual([doc.get(f) for f in FIELDS], [1, 1, 1, 1])

	def test_kill_switch_stored_as_the_string_zero_does_not(self):
		self.frappe.conf = {"allow_kremio_mcp": "0"}
		with self.assertRaises(_ValidationError):
			guard.refuse_mcp_settings(_Doc(enable_mcp=1), "validate")

	def test_install_migrate_and_patch_store_the_switches_off(self):
		"""An install saves the settings with enable_mcp defaulting to 1 (frappe's init_singles)."""
		for flag in ("in_install", "in_migrate", "in_patch"):
			with self.subTest(flag=flag):
				self.frappe.flags = _Flags({flag: "kremio_connect" if flag == "in_install" else True})
				doc = _Doc(enable_mcp=1, mcp_allow_commit=0, mcp_allow_admin_tools=1, enable_mobile=1)
				with contextlib.redirect_stdout(io.StringIO()):
					self.assertIsNone(guard.refuse_mcp_settings(doc, "validate"))
				self.assertEqual(doc.get("enable_mcp"), 0)
				self.assertEqual(doc.get("mcp_allow_admin_tools"), 0)
				self.assertEqual(doc.get("mcp_allow_commit"), 0)
				self.assertEqual(doc.get("enable_mobile"), 1, "other fields are left alone")

	def test_the_fields_are_kremio_connects(self):
		self.assertEqual(tuple(guard.MCP_FIELDS), FIELDS)


# ---------------------------------------------------------------- the save frappe makes on install


def _flat(entry):
	return list(entry) if isinstance(entry, list | tuple) else [entry]


def _save_kremio_settings(doc, *, ignore_validate, doc_events=None):
	"""The doc_event half of a save in frappe v16.63.2 ``Document.run_before_save_methods``:
	``before_validate`` always, then nothing more when ``flags.ignore_validate`` is set, else
	``validate`` and ``before_save``. The handlers are the ones hooks.py registers."""
	if doc_events is None:
		doc_events = _top_level("doc_events")
	entry = doc_events.get("Kremio Settings", {})

	def run(method):
		for path in _flat(entry.get(method, [])):
			module, _, name = path.rpartition(".")
			assert module == MODULE, path
			getattr(guard, name)(doc, method)

	run("before_validate")
	if ignore_validate:
		return
	run("validate")
	run("before_save")


class TestTheInstallTimeSave(_Base):
	"""frappe's ``install_app`` runs ``init_singles`` (through ``add_to_installed_apps`` and
	``post_install``) before the app's ``after_install``. It saves ``new_doc()`` of every Single
	with no ``tabSingles`` rows, so Kremio Settings with ``enable_mcp`` 1, under
	``flags.ignore_validate``. On TEST on 2026-12-15, with the guard hooked on validate alone, that
	install stored ``enable_mcp`` 1."""

	def defaults(self):
		return _Doc(**{f: 0 for f in FIELDS[1:]}, enable_mcp=1, enable_mobile=1, enable_push=1)

	def test_init_singles_save_during_install_is_stored_off(self):
		self.frappe.flags = _Flags({"in_install": "kremio_connect"})
		doc = self.defaults()
		with contextlib.redirect_stdout(io.StringIO()) as out:
			_save_kremio_settings(doc, ignore_validate=True)
		self.assertEqual(doc.get("enable_mcp"), 0)
		self.assertEqual(doc.get("enable_mobile"), 1, "other fields are left alone")
		self.assertEqual(doc.get("enable_push"), 1, "other fields are left alone")
		self.assertIn("stored enable_mcp off", out.getvalue())

	def test_with_validate_alone_that_save_kept_the_1(self):
		"""The regression this release fixes: drop the before_validate entry and the 1 survives."""
		self.frappe.flags = _Flags({"in_install": "kremio_connect"})
		doc = self.defaults()
		only_validate = {"Kremio Settings": {"validate": SETTINGS_HOOK}}
		_save_kremio_settings(doc, ignore_validate=True, doc_events=only_validate)
		self.assertEqual(doc.get("enable_mcp"), 1)

	def test_an_ignore_validate_save_outside_setup_is_refused(self):
		with self.assertRaises(_ValidationError):
			_save_kremio_settings(self.defaults(), ignore_validate=True)

	def test_an_ordinary_setup_save_is_stored_off_once(self):
		self.frappe.flags = _Flags({"in_migrate": True})
		doc = self.defaults()
		with contextlib.redirect_stdout(io.StringIO()) as out:
			_save_kremio_settings(doc, ignore_validate=False)
		self.assertEqual(doc.get("enable_mcp"), 0)
		self.assertEqual(out.getvalue().count("Kremio Settings: stored"), 1, out.getvalue())

	def test_an_ordinary_save_turning_a_switch_on_is_still_refused(self):
		doc = _Doc(**{f: 0 for f in FIELDS})
		doc.set("mcp_allow_commit", 1)
		with self.assertRaises(_ValidationError):
			_save_kremio_settings(doc, ignore_validate=False)
		self.assertEqual(doc.get("mcp_allow_commit"), 1, "a refusal changes nothing")

	def test_the_kill_switch_lifts_both_events(self):
		self.frappe.conf = {"allow_kremio_mcp": 1}
		doc = self.defaults()
		_save_kremio_settings(doc, ignore_validate=True)
		_save_kremio_settings(doc, ignore_validate=False)
		self.assertEqual(doc.get("enable_mcp"), 1)


# ---------------------------------------------------------------- wiring and the inert case


class TestWiringAndInert(unittest.TestCase):
	def test_hooks_register_both_halves(self):
		self.assertIn(REQUEST_HOOK, _top_level("before_request"))
		self.assertEqual(
			_top_level("doc_events")["Kremio Settings"],
			{"before_validate": SETTINGS_HOOK, "validate": SETTINGS_HOOK},
		)

	def test_the_hook_functions_have_the_signatures_frappe_calls(self):
		tree = ast.parse(MODULE_FILE.read_text(encoding="utf-8"))
		functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
		request_args = functions["refuse_mcp_requests"].args
		self.assertFalse(request_args.args or request_args.vararg or request_args.kwarg)
		self.assertEqual([a.arg for a in functions["refuse_mcp_settings"].args.args], ["doc", "method"])

	def test_the_module_never_imports_kremio_connect(self):
		self.assertNotIn("kremio_connect", sys.modules)
		tree = ast.parse(MODULE_FILE.read_text(encoding="utf-8"))
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				names = [alias.name for alias in node.names]
			elif isinstance(node, ast.ImportFrom):
				names = [node.module or ""]
			else:
				continue
			for name in names:
				self.assertFalse(name.split(".")[0] == "kremio_connect", name)

	def test_frappes_doc_event_lookup_never_reaches_it_for_another_doctype(self):
		"""Without a Kremio Settings DocType nothing saves under that name. frappe v16.63.2
		``Document.run_method`` takes handlers from ``doc_events.get(self.doctype, {})`` and
		``doc_events.get("*", {})``, so the entry is only an unused key."""
		doc_events = _top_level("doc_events")

		def handlers(doctype, method):
			return _flat(doc_events.get(doctype, {}).get(method, [])) + _flat(
				doc_events.get("*", {}).get(method, [])
			)

		for doctype in ("User", "System Settings", "Note", "FAC Tool Configuration"):
			for method in ("before_validate", "validate", "before_save", "on_update"):
				with self.subTest(doctype=doctype, method=method):
					self.assertNotIn(SETTINGS_HOOK, handlers(doctype, method))
		self.assertIn(SETTINGS_HOOK, handlers("Kremio Settings", "before_validate"))
		self.assertIn(SETTINGS_HOOK, handlers("Kremio Settings", "validate"))


if __name__ == "__main__":
	unittest.main()
