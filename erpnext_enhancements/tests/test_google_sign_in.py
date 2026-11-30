"""``google_sign_in.py``: a Google sign-in callback without a ``code`` goes to ``/login`` (v1.849.1).

frappe's ``login_via_google(code, state)`` has no defaults, so a GET to it without them crashed
with "missing 2 required positional arguments" and wrote an Error Log row: 15 on prod from
2026-10-23 to 2026-11-30, every one a guest GET with no query string and no referrer. The
``before_request`` hook answers such a request with a 302 to ``/login`` instead.

Covers: the bare callback on every method-path spelling and through ``cmd``, GET and HEAD; a
cancelled consent (``error`` and ``state``, no ``code``); a blank ``code``. That every real
sign-in (any request with a ``code``) and every other request passes untouched: other methods,
other handlers, longer names, other paths. That it fails open (no request, an exploding request,
no werkzeug). That ``hooks.py`` registers it. And, when werkzeug is installed, that the raised
exception's response really is the 302 frappe sends.

A stand-in ``frappe`` goes into ``sys.modules`` in ``setUpModule`` and comes out in
``tearDownModule``. werkzeug is not installed in CI, so most tests give the module a small
stand-in for it.

Run: python -m unittest erpnext_enhancements.tests.test_google_sign_in
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

HOOKS = REPO_ROOT / "erpnext_enhancements" / "hooks.py"
HOOK_PATH = "erpnext_enhancements.google_sign_in.redirect_bare_callback"

CALLBACK = "/api/method/frappe.integrations.oauth2_logins.login_via_google"
DOTTED = "frappe.integrations.oauth2_logins.login_via_google"

STATE = {}
_saved_modules = {}
guard = None


class _Request:
	def __init__(self, method="GET", path=CALLBACK):
		self.method = method
		self.path = path


class _ExplodingRequest:
	"""A request whose every attribute raises: the hook must still not raise."""

	def __getattr__(self, name):
		raise RuntimeError(name)


def _install_frappe_stub():
	frappe = types.ModuleType("frappe")
	frappe.local = types.SimpleNamespace(request=None, form_dict={})
	STATE["frappe"] = frappe
	sys.modules["frappe"] = frappe


def setUpModule():
	global guard
	for name in ("frappe", "erpnext_enhancements.google_sign_in"):
		_saved_modules[name] = sys.modules.pop(name, None)
	_install_frappe_stub()
	guard = importlib.import_module("erpnext_enhancements.google_sign_in")


def tearDownModule():
	for name, module in _saved_modules.items():
		sys.modules.pop(name, None)
		if module is not None:
			sys.modules[name] = module


def _werkzeug_stub():
	"""Just enough of werkzeug for ``redirect_exception``: HTTPException and redirect."""

	class HTTPException(Exception):
		def __init__(self, description=None, response=None):
			super().__init__(description)
			self.response = response

	def redirect(location, code=302):
		return types.SimpleNamespace(status_code=code, headers={"Location": location})

	package = types.ModuleType("werkzeug")
	exceptions = types.ModuleType("werkzeug.exceptions")
	exceptions.HTTPException = HTTPException
	utils = types.ModuleType("werkzeug.utils")
	utils.redirect = redirect
	package.exceptions = exceptions
	package.utils = utils
	return {"werkzeug": package, "werkzeug.exceptions": exceptions, "werkzeug.utils": utils}


class _Base(unittest.TestCase):
	def setUp(self):
		self.frappe = STATE["frappe"]
		self.frappe.local.request = None
		self.frappe.local.form_dict = {}
		patcher = mock.patch.dict(sys.modules, _werkzeug_stub())
		patcher.start()
		self.addCleanup(patcher.stop)

	def call(self, method="GET", path=CALLBACK, **form):
		self.frappe.local.request = _Request(method, path)
		self.frappe.local.form_dict = dict(form)
		guard.redirect_bare_callback()

	def assertRedirects(self, method="GET", path=CALLBACK, **form):
		with self.assertRaises(Exception) as caught:
			self.call(method, path, **form)
		response = caught.exception.response
		self.assertEqual(response.status_code, 302)
		self.assertEqual(response.headers["Location"], "/login")

	def assertPasses(self, method="GET", path=CALLBACK, **form):
		self.call(method, path, **form)  # returns, raises nothing


class TestBareCallbackRedirects(_Base):
	def test_the_prod_request_goes_to_login(self):
		"""What every one of the 15 rows was: a GET to the bare path, nothing attached."""
		self.assertRedirects()

	def test_head_goes_to_login(self):
		self.assertRedirects("HEAD")

	def test_lower_case_method_is_still_a_get(self):
		self.assertRedirects("get")

	def test_every_method_path_spelling(self):
		for path in (
			CALLBACK,
			"/api/v1/method/frappe.integrations.oauth2_logins.login_via_google",
			"/api/v2/method/frappe.integrations.oauth2_logins.login_via_google",
			"/api/method/login_via_google",
			"/api/method/frappe.integrations.oauth2_logins.login_via_google/",
		):
			with self.subTest(path=path):
				self.assertRedirects(path=path)

	def test_through_cmd(self):
		self.assertRedirects(path="/", cmd=DOTTED)

	def test_a_cancelled_consent_goes_to_login(self):
		"""Google's answer when somebody cancels: error and state, no code."""
		self.assertRedirects(error="access_denied", state="abc")

	def test_a_blank_code_counts_as_none(self):
		self.assertRedirects(code="  ", state="abc")
		self.assertRedirects(code="", state="abc")
		self.assertRedirects(code=None, state="abc")


class TestEverythingElsePasses(_Base):
	def test_a_real_sign_in_passes(self):
		self.assertPasses(code="4/0Aexample", state="abc")

	def test_a_code_without_state_is_frappes_to_judge(self):
		self.assertPasses(code="4/0Aexample")

	def test_a_real_sign_in_through_cmd_passes(self):
		self.assertPasses(path="/", cmd=DOTTED, code="4/0Aexample", state="abc")

	def test_other_methods_pass(self):
		for method in ("POST", "PUT", "DELETE", "OPTIONS"):
			with self.subTest(method=method):
				self.assertPasses(method)

	def test_other_handlers_and_longer_names_pass(self):
		for path in (
			"/api/method/frappe.integrations.oauth2_logins.login_via_github",
			"/api/method/frappe.integrations.oauth2_logins.login_via_google_workspace",
			"/api/method/x.my_login_via_google",
			"/api/method/frappe.integrations.oauth2_logins",
			"/api/resource/User",
			"/login",
			"/",
			"/app/login_via_google",
			"/api/login_via_google",
		):
			with self.subTest(path=path):
				self.assertPasses(path=path)

	def test_another_cmd_passes(self):
		self.assertPasses(path="/", cmd="frappe.integrations.oauth2_logins.login_via_github")


class TestFailsOpen(_Base):
	def test_no_request(self):
		self.frappe.local.request = None
		self.frappe.local.form_dict = {}
		guard.redirect_bare_callback()

	def test_an_exploding_request(self):
		self.frappe.local.request = _ExplodingRequest()
		self.frappe.local.form_dict = {}
		guard.redirect_bare_callback()

	def test_no_form_dict(self):
		self.frappe.local.request = _Request()
		self.frappe.local.form_dict = None
		# No arguments at all is still a bare callback.
		with self.assertRaises(Exception):
			guard.redirect_bare_callback()

	def test_without_werkzeug_frappe_handles_it_as_before(self):
		with mock.patch.dict(sys.modules, {"werkzeug.exceptions": None, "werkzeug.utils": None}):
			self.assertPasses()

	def test_non_string_paths_and_names(self):
		self.assertFalse(guard.is_callback_path(None))
		self.assertFalse(guard.is_callback_path(42))
		self.assertFalse(guard.is_callback_method(None))
		self.assertFalse(guard.is_callback_method(""))


class TestHooks(unittest.TestCase):
	def test_registered_as_before_request(self):
		tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
		for node in tree.body:
			if isinstance(node, ast.Assign) and any(
				isinstance(t, ast.Name) and t.id == "before_request" for t in node.targets
			):
				values = [elt.value for elt in node.value.elts if isinstance(elt, ast.Constant)]
				self.assertIn(HOOK_PATH, values)
				return
		self.fail("hooks.py has no before_request list")


class TestRealWerkzeug(unittest.TestCase):
	"""The response frappe would send, built by the real library."""

	def setUp(self):
		try:
			importlib.import_module("werkzeug.exceptions")
			importlib.import_module("werkzeug.utils")
		except ImportError:
			self.skipTest("werkzeug is not installed")
		STATE["frappe"].local.request = _Request()
		STATE["frappe"].local.form_dict = {}

	def test_frappe_sends_a_302_to_login(self):
		from werkzeug.exceptions import HTTPException

		with self.assertRaises(HTTPException) as caught:
			guard.redirect_bare_callback()
		# What frappe's application() does with it: e.get_response(request.environ).
		response = caught.exception.get_response({})
		self.assertEqual(response.status_code, 302)
		self.assertEqual(response.headers["Location"], "/login")


if __name__ == "__main__":
	unittest.main()
