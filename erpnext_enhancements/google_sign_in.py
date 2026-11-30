# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Google sign-in callbacks that arrive without a ``code`` go to the sign-in page (v1.849.1).

Staff sign in with Google. Google sends the browser back to
``/api/method/frappe.integrations.oauth2_logins.login_via_google`` with ``code`` and ``state``
attached, and frappe's handler finishes the sign-in with them. That handler is declared
``login_via_google(code: str, state: str)`` with no defaults (frappe v16.61.0,
``frappe/integrations/oauth2_logins.py``), so a request without them never reaches it: frappe's
whitelist dispatch raises ``TypeError: login_via_google() missing 2 required positional arguments``,
answers 500, and writes an Error Log row with the full traceback.

**Who sends such requests.** On prod, 15 rows from 2026-10-23 to 2026-11-30, every one a guest GET
to the bare path: no query string at all, no referrer (the Error Log's ``metadata``). Google never
sends anybody back like that, so these are not failed sign-ins. Most likely bots: the address is in
the "Sign in with Google" link on ``/login``, URL-encoded inside Google's own URL, where a crawler
or scanner can find it. Real sign-ins were unaffected (11 that day, none failed). The second way to
arrive without a ``code`` is a person cancelling Google's consent screen: Google then sends
``error=access_denied`` and ``state`` but no ``code``, and frappe crashes the same way.

**What this does.** :func:`redirect_bare_callback` (``before_request``) answers a GET or HEAD to that
handler without a ``code`` with a 302 to ``/login``. A person sees the sign-in page; a bot gets a
redirect; nothing is logged. A request that carries a ``code`` (every real sign-in) passes untouched,
whatever else it carries, and so does anything that is not a GET or HEAD to this one handler.

**How a ``before_request`` hook answers.** frappe v16's ``application`` sends a raised werkzeug
``HTTPException`` as its own response (``e.get_response``) without passing it to
``handle_exception``, so no Error Log row is written; ``oauth_registration.guard_registration``
answers its refusals the same way.

**It fails open.** Anything unexpected while deciding returns without raising, and frappe handles
the request exactly as it did before this hook existed. The worst case is the Error Log row this
module exists to avoid, never a refused sign-in.

The handler is matched by the last part of its dotted name, on any method path
(``/api/method/...``, ``/api/v1/method/...``, ``/api/v2/method/...``) or ``cmd``, like
``oauth_registration``. Only Google: it is the only Social Login Key on prod, and frappe's other
``login_via_*`` handlers share the bug but have never been reached here. The proper fix is upstream
in frappe; this hook can go once a release that handles a missing ``code`` reaches prod.
"""

import frappe

METHOD_NAME = "login_via_google"
LOGIN_PATH = "/login"
METHODS = ("GET", "HEAD")


def is_callback_method(dotted):
	"""True when a dotted method name ends in ``login_via_google``."""
	if not isinstance(dotted, str) or not dotted:
		return False
	return dotted.strip().rsplit(".", 1)[-1] == METHOD_NAME


def is_callback_path(path):
	"""True for a method-call path (``/api/[v1/|v2/]method/...``) naming ``login_via_google``."""
	if not isinstance(path, str) or not path.startswith("/api/"):
		return False
	segments = [s for s in path.split("/") if s]
	if len(segments) < 3 or "method" not in segments[1:-1]:
		return False
	return is_callback_method(segments[-1])


def is_bare_callback(request, form_dict):
	"""True for a GET or HEAD to ``login_via_google`` that carries no ``code``.

	A blank ``code`` counts as none. ``state`` is not looked at: every real sign-in carries a
	``code``, and a callback without one cannot sign anybody in whatever else it carries.
	"""
	if request is None or str(getattr(request, "method", "") or "").upper() not in METHODS:
		return False
	form_dict = form_dict or {}
	if not (is_callback_path(getattr(request, "path", None)) or is_callback_method(form_dict.get("cmd"))):
		return False
	code = form_dict.get("code")
	if isinstance(code, str):
		code = code.strip()
	return not code


def redirect_exception():
	"""A werkzeug ``HTTPException`` whose response is a 302 to the sign-in page."""
	from werkzeug.exceptions import HTTPException
	from werkzeug.utils import redirect

	return HTTPException(response=redirect(LOGIN_PATH, code=302))


def redirect_bare_callback():
	"""``before_request``: send a Google callback without a ``code`` to ``/login``.

	Every other request returns after a method check and a string test, and nothing on the way can
	raise; only a matching request raises, with the redirect frappe then sends.
	"""
	try:
		if not is_bare_callback(
			getattr(frappe.local, "request", None), getattr(frappe.local, "form_dict", None)
		):
			return
		exc = redirect_exception()
	except Exception:
		return
	raise exc
