# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Let a verified Google Chat event reach its endpoint (an ``auth_hooks`` entry).

Google Chat sends every event with ``Authorization: Bearer <a Google-signed JWT>``. frappe v16's
``validate_auth`` (``frappe/auth.py``, read at v16.61.0) treats any two-part ``Authorization`` header
as a credential: it tries OAuth, then API keys, then every ``auth_hooks`` entry, and if the session is
still Guest after all of them it raises ``AuthenticationError``, a 401, before any endpoint runs. So
an ``allow_guest`` endpoint can never receive a Chat event; the memory of v1.501.0 and v1.502.2,
which moved two webhooks' secrets to ``X-`` headers for this reason, is in the CHANGELOG. Chat's
header cannot be changed, so this hook is the only door.

:func:`accept_google_chat_event` acts on one request shape and leaves every other request exactly
as it found it:

* the session is still Guest (OAuth and API keys found nothing), and
* it is a ``POST`` to exactly :data:`constants.EVENT_PATH`, with no ``cmd`` anywhere in the form
  (frappe dispatches ``cmd`` before it looks at the path), and
* the module is switched on, and the bearer token verifies as an event from this site's Chat app
  (:mod:`claude_chat.google_token`), and
* the gateway account exists, is enabled, is a Website User and has no role (:func:`gateway_problem`).

Then it signs the request in as :data:`constants.GATEWAY_USER`, a Website User with no roles, and
marks the request verified. The endpoint refuses anything that is not marked. The person who asked
is never signed in here: the background job switches to them, after looking up their account link.

frappe's own ``set_user`` empties ``form_dict``; the API-key path saves and restores it
(``auth.py`` ``validate_api_key_secret``), and so does this hook. ``validate_auth`` then runs
``validate_ip_address`` for the gateway account, which has no IP restriction.

**How it fails:** closed. Any doubt, any exception, a gateway account that is missing, disabled, not a
Website User or holding a role: it returns without signing anyone in, and frappe answers 401.
Disabling the gateway account is therefore a hard off switch that does not depend on the settings
page. A refusal is written to the Error Log at most once every ten minutes, with the reason and never
the token, so a stranger posting junk cannot fill the log.

``tests/test_claude_chat.py`` drives it over a frappe stub, and ``tests/test_hooks_integrity.py`` pins
it to ``auth_hooks``.
"""

import frappe

from erpnext_enhancements.claude_chat import constants as c
from erpnext_enhancements.claude_chat import google_token
from erpnext_enhancements.claude_chat import settings as chat_settings
from erpnext_enhancements.claude_chat.logs import log_failure

#: Set on ``frappe.local.flags`` for a request this hook verified. frappe builds new flags for every
#: request, so it cannot leak from one request into the next.
VERIFIED_FLAG = "claude_chat_event_verified"
#: The Error Log is written at most this often for refused events.
REFUSAL_LOG_SECONDS = 600
#: Roles every account has without being given them. Any other role on the gateway account refuses it.
IMPLICIT_ROLES = ("All", "Guest")


def accept_google_chat_event():
	"""``auth_hooks``: sign a verified Chat event in as the gateway account. Never raises."""
	try:
		if not _is_event_request():
			return
		token = _bearer_token()
		if not token:
			return
		settings = chat_settings.get()
		if not settings.enabled:
			return
		expect = google_token.expectation(
			settings.audience_type, settings.endpoint_url, settings.google_project_number
		)
		google_token.verify(token, expect)
		problem = gateway_problem()
		if problem:
			_log_refusal(f"{problem} (see claude_chat/gateway.py)")
			return
	except google_token.TokenRejected as e:
		_log_refusal(str(e))
		return
	except Exception as e:
		_log_refusal(f"could not check the event ({type(e).__name__})")
		return

	form_dict = frappe.local.form_dict
	frappe.set_user(c.GATEWAY_USER)
	frappe.local.form_dict = form_dict
	frappe.local.flags[VERIFIED_FLAG] = True


def gateway_problem():
	"""Why the gateway account may not be signed in, or None when it may.

	It must exist, be enabled, be a Website User and hold no role but the implicit ones (All, Guest).
	frappe's ``set_user`` checks none of this itself, so these lines are the only check. Disabling the
	account is the hard off switch. A role added to it by mistake would hand every Chat event that
	role's permissions, so that also switches the module off rather than being trusted. The roles are
	read from ``tabHas Role``, not ``frappe.get_roles``, whose cache a role written straight to the
	database never clears."""
	row = frappe.db.get_value("User", c.GATEWAY_USER, ["enabled", "user_type"], as_dict=True)
	if not row or not row.get("enabled"):
		return "the gateway account is missing or disabled"
	if row.get("user_type") != "Website User":
		return "the gateway account is not a Website User"
	roles = frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "parent": c.GATEWAY_USER, "role": ["not in", list(IMPLICIT_ROLES)]},
		pluck="role",
		limit=1,
	)
	if roles:
		return "the gateway account has a role, and it must have none"
	return None


def is_verified():
	"""Whether this request is a Chat event the hook verified."""
	return (
		bool(getattr(frappe.local, "flags", {}).get(VERIFIED_FLAG)) and frappe.session.user == c.GATEWAY_USER
	)


def _is_event_request():
	if frappe.session.user not in ("", None, "Guest"):
		return False
	request = getattr(frappe.local, "request", None)
	if request is None or request.method != "POST" or request.path != c.EVENT_PATH:
		return False
	form = frappe.local.form_dict
	if isinstance(form, dict) and "cmd" in form:
		return False
	return True


def _bearer_token():
	header = frappe.get_request_header("Authorization", "") or ""
	scheme, _, token = header.strip().partition(" ")
	if scheme.lower() != "bearer":
		return ""
	return token.strip()


def _log_refusal(reason):
	try:
		if frappe.cache.get_value("claude_chat_refusal_logged"):
			return
		frappe.cache.set_value("claude_chat_refusal_logged", 1, expires_in_sec=REFUSAL_LOG_SECONDS)
	except Exception:
		return
	log_failure(
		"Claude Chat: event refused",
		f"A request to {c.EVENT_PATH} was refused: {reason}.\n"
		f"Further refusals are not logged for {REFUSAL_LOG_SECONDS // 60} minutes.",
		commit=True,
	)
