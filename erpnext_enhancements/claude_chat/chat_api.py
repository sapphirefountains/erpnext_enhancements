# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Post and edit messages in Google Chat as the Chat app (app authentication, ``chat.bot`` scope).

Sapphire's Chat app is configured in the Google Cloud project that owns the ERPNext VM, and Chat
accepts a ``chat.bot`` token from any service account of that project as the app. Two ways to get one:

* **Keyless (tried first):** the VM's own service account, from the Compute Engine metadata server,
  asking for the ``chat.bot`` scope by name. Whether this VM grants it is not documented anywhere we
  could find; Claude Chat Settings' **Test connection** button tells.
* **A service account key**, pasted into Claude Chat Settings by the operations manager, when the
  keyless way is refused. Read only through ``get_password``, never logged.

The token is cached until a minute before it expires. Chat allows one write a second per space; the
callers space their edits (``constants.SECONDS_BETWEEN_EDITS``) and a 429 is retried once here.

**One read uses another scope.** Google fills in a space's ``accessSettings`` (is it PRIVATE, or can
people outside find it?) only for ``chat.app.spaces``, app authentication with a Google Workspace
administrator's approval, and never for ``chat.bot``. The room rule needs that answer, so
:func:`get_space_access` reads the space with a ``chat.app.spaces`` token (:func:`spaces_token`), cached
under its own key. That token comes only from the stored service account key: the VM's metadata server
issues no Chat scopes. Until the admin has approved the scope, Google refuses the read, and an answer in a
named space goes to the asker privately, as it did before. Everything else stays on ``chat.bot``.

Message ids: a message this module creates gets ``client-<request name>``, so it can be edited later
by name (``spaces/<space>/messages/client-<request name>``) without storing Chat's own id, and a
retried create of the same id is refused by Chat instead of posting twice.
"""

import json
import time

import frappe
import requests

from erpnext_enhancements.claude_chat import constants as c

TOKEN_CACHE_KEY = "claude_chat_app_token"
#: The ``chat.app.spaces`` token, cached apart from the ``chat.bot`` one: another scope, from the key
#: only, and Google may refuse one while it accepts the other.
SPACES_TOKEN_CACHE_KEY = "claude_chat_app_spaces_token"


class ChatAPIError(Exception):
	def __init__(self, status, detail):
		super().__init__(f"Google Chat API {status}: {detail}")
		self.status = status
		self.detail = detail


def client_message_id(request_name):
	"""A Chat ``messageId`` for a request: ``client-`` and at most 63 lowercase letters, digits, hyphens."""
	safe = "".join(ch if ch.isalnum() else "-" for ch in (request_name or "").lower())
	return ("client-" + safe)[:63].rstrip("-")


def access_token(force=False):
	"""A ``chat.bot`` access token and how it was obtained ("key" or "keyless")."""
	if not force:
		cached = frappe.cache.get_value(TOKEN_CACHE_KEY)
		if cached:
			data = json.loads(cached)
			return data["token"], data["source"]
	info = _service_account_info()
	if info:
		token, expires_in = _token_from_key(info)
		source = "key"
	else:
		token, expires_in = _token_keyless()
		source = "keyless"
	frappe.cache.set_value(
		TOKEN_CACHE_KEY,
		json.dumps({"token": token, "source": source}),
		expires_in_sec=max(60, int(expires_in) - 60),
	)
	return token, source


def spaces_token(force=False):
	"""A ``chat.app.spaces`` access token, from the service account key stored in Claude Chat Settings,
	for :func:`get_space_access` only.

	Raises :class:`ChatAPIError` with ``constants.NO_SERVICE_KEY`` when no key is stored (there is no
	keyless way: the metadata server's token carries no Chat scopes), and with
	``constants.SPACES_TOKEN_REFUSED`` when Google issues no token. Google's documentation shows an
	unapproved scope refused when the token is used (a 403), and does not say whether the token itself is
	refused first; either way the room rule answers privately."""
	if not force:
		cached = frappe.cache.get_value(SPACES_TOKEN_CACHE_KEY)
		if cached:
			return cached
	info = _service_account_info()
	if not info:
		raise ChatAPIError(c.NO_SERVICE_KEY, "no service account key is stored in Claude Chat Settings")
	try:
		token, expires_in = _token_from_key(info, scope=c.CHAT_APP_SPACES_SCOPE)
	except Exception as e:
		raise ChatAPIError(
			c.SPACES_TOKEN_REFUSED, f"Google issued no chat.app.spaces token ({type(e).__name__})"
		) from None
	frappe.cache.set_value(SPACES_TOKEN_CACHE_KEY, token, expires_in_sec=max(60, int(expires_in) - 60))
	return token


def forget_tokens():
	"""Drop both cached tokens, so the next call uses the key just stored, for posting and for the
	space privacy read alike."""
	frappe.cache.delete_value(TOKEN_CACHE_KEY)
	frappe.cache.delete_value(SPACES_TOKEN_CACHE_KEY)


def create_message(space, body, message_id=None, thread_name=None, private_viewer=None):
	"""Post ``body`` (a Chat Message: ``text``, ``cardsV2``) in ``space``, in ``thread_name`` if given.

	With ``private_viewer`` (a ``users/{id}``), only that person sees the message ("Only visible to you"
	in Chat). Only an app can post one, and only with app authentication, which is the only kind this
	module uses. Google's documentation does not say whether a private message may be a thread reply, so
	a refusal of one in a thread is tried once more without the thread."""
	params = {}
	body = dict(body)
	if message_id:
		params["messageId"] = message_id
	if private_viewer:
		body["privateMessageViewer"] = {"name": private_viewer}
	if thread_name:
		body["thread"] = {"name": thread_name}
		params["messageReplyOption"] = "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
	try:
		return _call("POST", f"{space}/messages", params=params, body=body)
	except ChatAPIError as e:
		if not (private_viewer and thread_name and e.status == 400):
			raise
	body.pop("thread", None)
	params.pop("messageReplyOption", None)
	return _call("POST", f"{space}/messages", params=params, body=body)


def update_message(message_name, body, update_mask="text"):
	"""Replace the fields named in ``update_mask`` of an existing message."""
	return _call("PATCH", message_name, params={"updateMask": update_mask}, body=body)


def list_members(space, max_pages=5):
	"""Everyone in ``space``, as the Chat API lists them to the app: ``spaces.members.list`` with Google
	Groups shown (a group's people cannot be listed, and the room rule needs to know one is there). Chat
	apps, this one included, are never in the list. Raises on any failure: the room rule then answers
	privately."""
	memberships, token = [], None
	for _page in range(max_pages):
		params = {"pageSize": 1000, "showGroups": "true"}
		if token:
			params["pageToken"] = token
		page = _call("GET", f"{space}/members", params=params)
		memberships.extend(page.get("memberships") or [])
		token = page.get("nextPageToken")
		if not token:
			return memberships
	raise ChatAPIError("members", "the space has more members than the room rule reads")


def get_space(space):
	"""The space as the Chat API gives it to the app with ``chat.bot`` (``spaces.get``): what kind of space
	it is, but never its ``accessSettings``. Raises on any failure: the room rule then answers privately."""
	return _call("GET", space)


def get_space_access(space):
	"""The space read with ``chat.app.spaces`` (``spaces.get``), the one read Google fills
	``accessSettings`` in for: the room rule's check that no one outside a named space can find and read
	it. Posts nothing. Raises on any failure, a scope the admin has not approved included (a 403); the room
	rule then answers privately."""
	return _call("GET", space, app_spaces=True)


def list_spaces(page_size=1):
	"""The spaces the app is a member of. Used by the settings' connection test only."""
	return _call("GET", "spaces", params={"pageSize": page_size})


def all_spaces(max_pages=5):
	"""Every space the app is a member of, direct messages included, for the settings page's **Load
	spaces** button. Raises rather than return part of the list."""
	spaces, token = [], None
	for _page in range(max_pages):
		params = {"pageSize": 1000}
		if token:
			params["pageToken"] = token
		page = _call("GET", "spaces", params=params)
		spaces.extend(page.get("spaces") or [])
		token = page.get("nextPageToken")
		if not token:
			return spaces
	raise ChatAPIError("spaces", "the app is in more spaces than the settings page lists")


def _call(method, path, params=None, body=None, retried=False, app_spaces=False):
	"""One Chat API call as the app: with the ``chat.bot`` token, or with ``app_spaces`` the
	``chat.app.spaces`` one (:func:`get_space_access` only)."""
	token = spaces_token() if app_spaces else access_token()[0]
	response = requests.request(
		method,
		c.CHAT_API + path,
		params=params or None,
		json=body if body is not None else None,
		headers={"Authorization": f"Bearer {token}"},
		timeout=15,
	)
	if response.status_code == 401 and not retried:
		frappe.cache.delete_value(SPACES_TOKEN_CACHE_KEY if app_spaces else TOKEN_CACHE_KEY)
		return _call(method, path, params, body, retried=True, app_spaces=app_spaces)
	if response.status_code == 429 and not retried:
		time.sleep(2)
		return _call(method, path, params, body, retried=True, app_spaces=app_spaces)
	if response.status_code >= 400:
		raise ChatAPIError(response.status_code, _error_detail(response))
	try:
		return response.json()
	except ValueError:
		return {}


def _error_detail(response):
	try:
		error = response.json().get("error") or {}
		return (error.get("status") or "") + " " + (error.get("message") or "")[:300]
	except Exception:
		return (response.text or "")[:300]


def _service_account_info():
	from frappe.utils.password import get_decrypted_password

	raw = get_decrypted_password(
		"Claude Chat Settings", "Claude Chat Settings", "service_account_key", raise_exception=False
	)
	if not raw:
		return None
	try:
		info = json.loads(raw)
	except ValueError:
		raise ChatAPIError(
			"settings", "the service account key in Claude Chat Settings is not valid JSON"
		) from None
	if not isinstance(info, dict) or info.get("type") != "service_account":
		raise ChatAPIError("settings", "the pasted key is not a service account key")
	return info


def _token_from_key(info, scope=c.CHAT_BOT_SCOPE):
	"""A token for one ``scope`` from the key itself: no subject, no domain-wide delegation, which the
	``chat.app.*`` scopes do not allow anyway."""
	from google.auth.transport.requests import Request
	from google.oauth2 import service_account

	credentials = service_account.Credentials.from_service_account_info(info, scopes=[scope])
	credentials.refresh(Request())
	expires_in = 3000
	if credentials.expiry:
		from datetime import datetime, timezone

		expiry = credentials.expiry
		if expiry.tzinfo is None:
			expiry = expiry.replace(tzinfo=timezone.utc)
		expires_in = (expiry - datetime.now(timezone.utc)).total_seconds()
	return credentials.token, expires_in


def _token_keyless():
	try:
		response = requests.get(
			c.METADATA_TOKEN_URL,
			params={"scopes": c.CHAT_BOT_SCOPE},
			headers={"Metadata-Flavor": "Google"},
			timeout=3,
		)
	except requests.RequestException as e:
		raise ChatAPIError(
			"keyless", f"the metadata server could not be reached ({type(e).__name__})"
		) from None
	if response.status_code != 200:
		raise ChatAPIError(
			"keyless", f"the metadata server refused the chat.bot scope ({response.status_code})"
		)
	data = response.json()
	return data["access_token"], data.get("expires_in", 300)
