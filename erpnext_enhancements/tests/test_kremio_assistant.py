"""Triton in the Kremio app's chat (v1.936.0): ``kremio_actions/assistant.py`` over ``triton_chat.py``.

What must hold, and why each is worth a test:

1. **The widget's rule, not a new one.** Who may use it is ``user_has_widget_access``; the phone's
   turn is the widget's turn (``_stream_payload``: Auto, the conversation's persona, no web search);
   Approve and Decline are the widget's confirm and cancel; after an approval the widget's own
   hidden "please proceed" goes, word for word (checked against ``triton_widget.js``).
2. **One budget.** Each answer and each "please proceed" counts in ``stream_query``'s own bucket,
   from inside a job, where the widget's decorator counts nothing.
3. **What reaches the phone.** Text as it streams, Triton's tool status as the note, a proposed
   action's summary and description and never its arguments, Triton's states as Kremio's. A
   reopened conversation without hidden turns or decision notes, and the person's message without
   the page-context preamble. URL values scrubbed on the way, as for the widget.
4. **Failures as Kremio's.** A conversation that isn't the person's is ``not_found``; Triton
   unreachable, misconfigured or failing is ``unreachable`` and says nothing about Triton; an
   already decided action is ``approval_closed``; one Triton won't let ERPNext approve is a
   permission refusal with a sentence the person can act on. A stale token is re-minted once.
5. **Kremio Connect is optional.** The module imports without it; nothing else in the app imports
   it; the hook names the class.
6. **The widget is unchanged.** ``_request`` still answers an HTTP error with the same message.

Bench-free: the real ``triton_chat.py``, ``utils/sse_filter.py`` and ``utils/user_rate_limit.py``
run over a stand-in ``frappe``, a fake ``kremio_connect`` and a fake Triton that serves real SSE
bytes, split at awkward offsets.

Run: python -m pytest erpnext_enhancements/tests/test_kremio_assistant.py -q
"""

import ast
import importlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
BASE = "https://triton.test"
USER = "tech@example.com"
SID = 7
ACTION = "3f2b8c1e-9a4d-4e7b-8c2a-1d0e5f6a7b8c"
STREAM = f"/api/v1/assistant/sessions/{SID}/query/stream"
MESSAGES = f"/api/v1/assistant/sessions/{SID}/messages?limit=100"

SETTINGS = {
	"enabled": True,
	"base_url": BASE,
	"gateway_secret": "gateway-secret",
	"default_model": "",
	"timeout": 30,
	"debug": False,
	"restrict_to_whitelist": False,
	"allowed_users": set(),
}

APPROVAL_STATES = {"pending", "approved", "declined", "expired", "failed"}


# --------------------------------------------------------------------------- stand-ins


class ValidationError(Exception):
	"""``frappe.ValidationError``."""


class FrappePermissionError(Exception):
	"""``frappe.PermissionError``."""


class RateLimitExceededError(ValidationError):
	"""``frappe.RateLimitExceededError``."""


class KremioError(Exception):
	code = "server_error"

	def __init__(self, message="", details=None):
		super().__init__(message)
		self.details = details or {}


class NotFound(KremioError):
	code = "not_found"


class Conflict(KremioError):
	code = "conflict"


class Cache:
	"""``frappe.cache``, both as an object and called (``frappe.cache()``), as the app uses both."""

	def __init__(self):
		self.store, self.ttls = {}, {}

	def __call__(self):
		return self

	def get_value(self, key):
		return self.store.get(key)

	def set_value(self, key, value, expires_in_sec=None):
		self.store[key] = value

	def delete_value(self, key):
		self.store.pop(key, None)

	def make_key(self, key):
		return f"site|{key}"

	def incrby(self, key, by):
		self.store[key] = int(self.store.get(key) or 0) + by
		return self.store[key]

	def ttl(self, key):
		return self.ttls.get(key, -1)

	def expire(self, key, seconds):
		self.ttls[key] = seconds


class Response:
	def __init__(self, status=200, data=None, chunks=None):
		self.status_code = status
		self._data = data
		self._chunks = list(chunks or [])
		self.content = b"" if data is None else json.dumps(data).encode()
		self.text = self.content.decode()

	def json(self):
		if self._data is None:
			raise ValueError("no JSON")
		return self._data

	def iter_content(self, chunk_size=None):
		return iter(self._chunks)

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False


def sse(*events, split=7, raw_tail=b""):
	"""Triton's stream for ``events``, cut every ``split`` bytes as a proxy might cut it."""
	raw = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + raw_tail
	return [raw[i : i + split] for i in range(0, len(raw), split)]


class FakeTriton:
	"""Answers the routes ``triton_chat`` calls; each route is a response or a list used in turn."""

	def __init__(self):
		self.routes = {}
		self.calls = []
		self.tokens = 0

	def route(self, method, path, *responses):
		self.routes[(method, path)] = list(responses)

	def _answer(self, method, path):
		queue = self.routes.get((method, path))
		if not queue:
			return Response(404, {"detail": "Not Found"})
		answer = queue.pop(0) if len(queue) > 1 else queue[0]
		if isinstance(answer, Exception):
			raise answer
		return answer

	def request(self, method, url, json=None, headers=None, timeout=None, **kwargs):
		path = url[len(BASE) :]
		self.calls.append((method, path, json, (headers or {}).get("Authorization")))
		return self._answer(method, path)

	def post(self, url, json=None, headers=None, timeout=None, stream=None, **kwargs):
		path = url[len(BASE) :]
		if path == "/api/v1/auth/erpnext-bridge/token":
			self.tokens += 1
			return Response(200, {"access_token": f"tok{self.tokens}", "expires_in": 1800})
		self.calls.append(("POST", path, json, (headers or {}).get("Authorization")))
		return self._answer("POST", path)

	def made(self, method, path):
		return [c for c in self.calls if c[0] == method and c[1] == path]


class Progress:
	def __init__(self):
		self.texts, self.notes = [], []

	def __call__(self, text=None, note=None):
		if text is not None:
			self.texts.append(text)
		if note is not None:
			self.notes.append(note)


def _frappe(cache, user_types):
	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")

	def cint(value=0, *args, **kwargs):
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return 0

	utils.cint = cint
	utils.get_fullname = lambda user=None: "Test User"
	frappe.utils = utils

	def throw(message=None, exc=ValidationError, *args, **kwargs):
		raise exc(message)

	frappe.throw = throw
	frappe._ = lambda text, *args, **kwargs: text
	frappe.whitelist = lambda *args, **kwargs: lambda fn: fn
	frappe.session = types.SimpleNamespace(user=USER)
	frappe.local = types.SimpleNamespace()  # no request: a background job
	frappe.cache = cache
	frappe.logged = []
	frappe.log_error = lambda *args, **kwargs: frappe.logged.append((args, kwargs))
	frappe.get_cached_value = lambda doctype, name, field, *args, **kwargs: (
		user_types.get(name, "System User") if field == "user_type" else None
	)
	frappe.get_cached_doc = lambda *args, **kwargs: (_ for _ in ()).throw(
		AssertionError("settings are faked")
	)
	frappe.db = types.SimpleNamespace(get_value=lambda *args, **kwargs: None)
	frappe.ValidationError = ValidationError
	frappe.PermissionError = FrappePermissionError
	frappe.RateLimitExceededError = RateLimitExceededError
	return frappe, utils


def _kremio():
	package = types.ModuleType("kremio_connect")
	package.__path__ = []
	assistant = types.ModuleType("kremio_connect.assistant")

	class AssistantProvider:
		protocol = "1"
		name = ""
		title = ""
		features = frozenset()
		max_message_length = 8000
		turn_timeout_s = 300

	assistant.AssistantProvider = AssistantProvider
	assistant.not_found = lambda message="That conversation is no longer available.": NotFound(
		message, {"reason": "assistant_not_found"}
	)
	assistant.unreachable = lambda message="The assistant could not be reached.": KremioError(
		message, {"reason": "assistant_unreachable"}
	)
	assistant.approval_closed = lambda message="That request was already decided.": Conflict(
		message, {"reason": "assistant_approval_closed"}
	)
	package.assistant = assistant
	return package, assistant


MODULES = (
	"erpnext_enhancements.triton_chat",
	"erpnext_enhancements.kremio_actions.assistant",
	"erpnext_enhancements.utils.user_rate_limit",
	"erpnext_enhancements.utils.sse_filter",
	"erpnext_enhancements.utils.url_safety",
)


class Env(types.SimpleNamespace):
	pass


@pytest.fixture
def env(monkeypatch):
	cache, user_types = Cache(), {}
	frappe, utils = _frappe(cache, user_types)
	monkeypatch.setitem(sys.modules, "frappe", frappe)
	monkeypatch.setitem(sys.modules, "frappe.utils", utils)

	werkzeug = types.ModuleType("werkzeug")
	wrappers = types.ModuleType("werkzeug.wrappers")
	wrappers.Response = lambda *args, **kwargs: types.SimpleNamespace(args=args, kwargs=kwargs)
	werkzeug.wrappers = wrappers
	monkeypatch.setitem(sys.modules, "werkzeug", werkzeug)
	monkeypatch.setitem(sys.modules, "werkzeug.wrappers", wrappers)

	requests = types.ModuleType("requests")

	class RequestException(Exception):
		pass

	requests.RequestException = RequestException
	monkeypatch.setitem(sys.modules, "requests", requests)

	attachments = types.ModuleType("erpnext_enhancements.triton_attachments")
	attachments.describe_attachments_for_prompt = lambda refs, session_id=None: ""
	monkeypatch.setitem(sys.modules, "erpnext_enhancements.triton_attachments", attachments)

	package, assistant_api = _kremio()
	monkeypatch.setitem(sys.modules, "kremio_connect", package)
	monkeypatch.setitem(sys.modules, "kremio_connect.assistant", assistant_api)

	for name in MODULES:
		monkeypatch.delitem(sys.modules, name, raising=False)
	triton_chat = importlib.import_module("erpnext_enhancements.triton_chat")
	assistant = importlib.import_module("erpnext_enhancements.kremio_actions.assistant")

	settings = dict(SETTINGS)
	monkeypatch.setattr(triton_chat, "get_settings", lambda: settings)
	triton = FakeTriton()
	requests.request = triton.request
	requests.post = triton.post

	yield Env(
		frappe=frappe,
		cache=cache,
		user_types=user_types,
		settings=settings,
		triton=triton,
		triton_chat=triton_chat,
		assistant=assistant,
		provider=assistant.SapphireTriton(),
		requests=requests,
	)
	for name in MODULES:
		sys.modules.pop(name, None)


def assert_reply(reply):
	assert set(reply) == {"ok", "text", "model", "notices", "errors", "approvals"}
	assert isinstance(reply["ok"], bool) and isinstance(reply["text"], str)
	for approval in reply["approvals"]:
		assert_approval(approval)


def assert_approval(approval):
	assert set(approval) == {"id", "title", "summary", "status"}
	assert re.match(r"^[A-Za-z0-9_.:-]{1,64}$", approval["id"])
	assert 1 <= len(approval["title"]) <= 140 and len(approval["summary"]) <= 2000
	assert approval["status"] in APPROVAL_STATES


PENDING = {
	"action_id": ACTION,
	"tool_name": "erpnext_update_document",
	"integration": "erpnext",
	"summary": "Set ToDo TD-1 to Closed",
	"description": "Marks the reminder about the pump as done.",
	"risk": "low",
	"args": {"doctype": "ToDo", "name": "TD-1", "status": "Closed", "secret_note": "do-not-ship-args"},
	"changes": None,
}


# --------------------------------------------------------------------------- who may use it


def test_usable_only_where_the_widget_is(env):
	p = env.provider
	assert p.status(USER) == {"usable": True, "reason": None}
	assert p.status("someone-else@example.com") == {"usable": False, "reason": "no_access"}

	env.settings["enabled"] = False
	assert p.status(USER)["reason"] == "disabled"
	env.settings["enabled"] = True

	env.settings["gateway_secret"] = None
	assert p.status(USER)["reason"] == "not_configured"
	env.settings["gateway_secret"] = "gateway-secret"

	env.settings["restrict_to_whitelist"] = True
	assert p.status(USER)["reason"] == "no_access"
	env.settings["allowed_users"] = {USER}
	assert p.status(USER)["usable"] is True
	env.settings["restrict_to_whitelist"] = False

	env.user_types[USER] = "Website User"
	assert p.status(USER)["reason"] == "no_access"


def test_settings_that_cannot_be_read_are_not_configured(env, monkeypatch):
	monkeypatch.setattr(env.triton_chat, "get_settings", lambda: (_ for _ in ()).throw(RuntimeError("x")))
	assert env.provider.status(USER) == {"usable": False, "reason": "not_configured"}


def test_the_provider_declares_the_contract_it_implements(env):
	cls = env.assistant.SapphireTriton
	assert cls.name == "Triton"
	assert cls.features == frozenset({"threads", "context", "progress", "approvals"})
	# Kremio Connect's FEATURE_METHODS: a feature is offered only when its methods are the
	# provider's own, so each must be defined on the class itself.
	for method in ("status", "new_thread", "answer", "threads", "history", "decide", "resume"):
		assert method in vars(cls), method
	assert 1 <= cls.max_message_length <= 32000
	assert 10 <= cls.turn_timeout_s <= 1800


# --------------------------------------------------------------------------- conversations


def test_a_new_conversation_is_a_triton_session(env):
	env.triton.route("POST", "/api/v1/assistant/sessions", Response(200, {"id": 42, "title": "Pump quote"}))
	thread = env.provider.new_thread(USER, "Pump quote")
	assert thread == {"thread_id": "42", "title": "Pump quote"}
	(call,) = env.triton.made("POST", "/api/v1/assistant/sessions")
	assert call[2]["title"] == "Pump quote" and call[2]["model_name"] == ""
	assert call[3] == "Bearer tok1"


def test_a_session_triton_cannot_make_is_unreachable(env):
	env.triton.route("POST", "/api/v1/assistant/sessions", Response(500, {"detail": "boom"}))
	with pytest.raises(KremioError) as caught:
		env.provider.new_thread(USER, "x")
	assert caught.value.details["reason"] == "assistant_unreachable"
	assert "boom" not in str(caught.value) and BASE not in str(caught.value)


def test_the_conversation_list(env):
	env.triton.route(
		"GET",
		"/api/v1/assistant/sessions",
		Response(200, [{"id": 9, "title": "Newest"}, {"id": "x"}, "junk", {"id": 3, "title": None}]),
	)
	assert env.provider.threads(USER) == [
		{"thread_id": "9", "title": "Newest"},
		{"thread_id": "3", "title": ""},
	]


def test_a_reopened_conversation_reads_as_the_widget_shows_it(env):
	preamble = env.triton_chat._build_prompt(
		"What is left on it?", json.dumps([{"type": "document", "doctype": "Project", "name": "PRJ-1"}])
	)
	env.triton.route(
		"GET",
		MESSAGES,
		Response(
			200,
			[
				{"id": 1, "role": "user", "content": preamble, "created_at": "2026-12-17T15:00:00"},
				{
					"id": 2,
					"role": "assistant",
					"content": "Two tasks. Shall I close the first?",
					"created_at": "2026-12-17T15:00:05+00:00",
					"ui_metadata": {
						"pending_actions": [
							{**PENDING, "live_status": "executed"},
							{**PENDING, "action_id": "a-2", "live_status": "cancelled"},
							{**PENDING, "action_id": "a-3"},
							{**PENDING, "action_id": "bad id!"},
						]
					},
				},
				{
					"id": 3,
					"role": "user",
					"content": "The proposed action was approved. Please proceed.",
					"ui_metadata": {"system_note": True},
				},
				{"id": 4, "role": "system", "content": "decision note"},
				{"id": 5, "role": "assistant", "content": "Done."},
			],
		),
	)
	history = env.provider.history(USER, str(SID))
	assert history["thread_id"] == "7" and history["truncated"] is False
	assert [m["id"] for m in history["messages"]] == ["1", "2", "5"]
	first, second, _last = history["messages"]
	assert first["content"] == "What is left on it?"
	assert first["created_ms"] == 1797519600000
	assert [(a["id"], a["status"]) for a in second["approvals"]] == [
		(ACTION, "approved"),
		("a-2", "declined"),
		("a-3", "expired"),
	]
	for approval in second["approvals"]:
		assert_approval(approval)
	assert "do-not-ship-args" not in json.dumps(history)


def test_a_full_page_says_there_is_more(env):
	env.triton.route(
		"GET", MESSAGES, Response(200, [{"id": i, "role": "user", "content": "x"} for i in range(100)])
	)
	assert env.provider.history(USER, "7")["truncated"] is True


def test_a_conversation_that_is_not_theirs_is_not_found(env):
	with pytest.raises(NotFound):
		env.provider.history(USER, "8")  # Triton answers 404 for another person's session
	for bad in ("", "abc", "-1", "0", "7; DROP", "../7"):
		with pytest.raises(NotFound):
			env.provider.history(USER, bad)
	assert [c[1] for c in env.triton.calls] == ["/api/v1/assistant/sessions/8/messages?limit=100"]


# --------------------------------------------------------------------------- answering


def test_an_answer_streams_text_and_status_and_ends_with_the_model(env):
	env.triton.route(
		"POST",
		STREAM,
		Response(
			200,
			chunks=sse(
				{"type": "tool_status", "content": "Searching ERPNext…"},
				{"type": "text", "content": "Two open "},
				{"type": "thought", "content": "private reasoning"},
				{"type": "text", "content": "tasks. ✓"},
				{"type": "sources", "content": [{"title": "x", "url": "javascript:alert(1)"}]},
				{"type": "done", "ui_metadata": {"usage": {"model_name": "gemini-4-neon"}}},
				{"type": "text", "content": "after done"},
			),
		),
	)
	progress = Progress()
	reply = env.provider.answer(USER, "7", "What is open?", None, progress)
	assert_reply(reply)
	assert reply == {
		"ok": True,
		"text": "Two open tasks. ✓",
		"model": "gemini-4-neon",
		"notices": [],
		"errors": [],
		"approvals": [],
	}
	assert progress.notes[0] == "Searching ERPNext…" and progress.notes[-1] == ""
	assert progress.texts == ["Two open ", "Two open tasks. ✓"]
	(call,) = env.triton.made("POST", STREAM)
	# The widget's turn, as stream_query sends it with nothing chosen: no model, persona or search.
	assert call[2] == {"prompt": "What is open?", "hidden": False}


def test_a_document_goes_as_the_widgets_page_context(env):
	env.triton.route("POST", STREAM, Response(200, chunks=sse({"type": "done", "content": "ok"})))
	context = types.SimpleNamespace(doctype="ToDo", docname="TD-1")
	assert env.provider.answer(USER, "7", "And this?", context, Progress())["text"] == "ok"
	prompt = env.triton.made("POST", STREAM)[0][2]["prompt"]
	assert prompt.startswith(env.assistant.CONTEXT_PREAMBLE)
	assert "- Document: ToDo / TD-1" in prompt and prompt.endswith("\n\nAnd this?")

	env.provider.answer(USER, "7", "All of them?", {"doctype": "ToDo"}, Progress())
	assert "- List view: ToDo" in env.triton.made("POST", STREAM)[1][2]["prompt"]


def test_a_proposed_action_becomes_an_approval_without_its_arguments(env):
	env.triton.route(
		"POST",
		STREAM,
		Response(
			200,
			chunks=sse(
				{"type": "text", "content": "I can close it."},
				{"type": "pending_action", "params": PENDING},
				{"type": "pending_action", "params": PENDING},
				{"type": "pending_action", "params": {**PENDING, "action_id": "has space"}},
				{"type": "pending_action", "params": {"action_id": "x-1", "summary": "", "tool_name": ""}},
				{"type": "done"},
				split=3,
			),
		),
	)
	reply = env.provider.answer(USER, "7", "close TD-1", None, Progress())
	assert_reply(reply)
	assert reply["approvals"] == [
		{
			"id": ACTION,
			"title": "Set ToDo TD-1 to Closed",
			"summary": "Marks the reminder about the pump as done.",
			"status": "pending",
		},
		{"id": "x-1", "title": "Proposed action", "summary": "", "status": "pending"},
	]
	assert "do-not-ship-args" not in json.dumps(reply)


def test_whole_text_on_done_when_no_piece_came(env):
	env.triton.route("POST", STREAM, Response(200, chunks=sse({"type": "done", "content": "Only this."})))
	assert env.provider.answer(USER, "7", "hi", None, Progress())["text"] == "Only this."


def test_an_answer_that_stops_or_reports_an_error_is_not_ok(env):
	env.triton.route("POST", STREAM, Response(200, chunks=sse({"type": "text", "content": "Half"})))
	reply = env.provider.answer(USER, "7", "hi", None, Progress())
	assert (reply["ok"], reply["text"]) == (False, "Half") and len(reply["errors"]) == 1

	env.triton.route(
		"POST",
		STREAM,
		Response(200, chunks=sse({"type": "error", "content": "The model is overloaded."}, {"type": "done"})),
	)
	reply = env.provider.answer(USER, "7", "hi", None, Progress())
	assert (reply["ok"], reply["errors"]) == (False, ["The model is overloaded."])


def test_a_stale_token_is_reminted_once(env):
	env.triton.route(
		"POST", STREAM, Response(401), Response(200, chunks=sse({"type": "done", "content": "fine"}))
	)
	assert env.provider.answer(USER, "7", "hi", None, Progress())["text"] == "fine"
	assert [c[3] for c in env.triton.made("POST", STREAM)] == ["Bearer tok1", "Bearer tok2"]


def test_triton_failures_reach_the_phone_as_kremios(env):
	env.triton.route("POST", STREAM, Response(401), Response(401))
	with pytest.raises(KremioError) as caught:
		env.provider.answer(USER, "7", "hi", None, Progress())
	assert caught.value.details["reason"] == "assistant_unreachable"

	with pytest.raises(NotFound):
		env.provider.answer(USER, "8", "hi", None, Progress())  # not this person's session: 404

	for failure in (Response(500, {"detail": f"stack at {BASE}"}), env.requests.RequestException(BASE)):
		env.triton.route("POST", STREAM, failure)
		with pytest.raises(KremioError) as caught:
			env.provider.answer(USER, "7", "hi", None, Progress())
		assert caught.value.details["reason"] == "assistant_unreachable"
		assert BASE not in str(caught.value)

	env.settings["enabled"] = False
	with pytest.raises(KremioError) as caught:
		env.provider.answer(USER, "7", "hi", None, Progress())
	assert caught.value.details["reason"] == "assistant_unreachable"


def test_no_access_is_a_permission_refusal(env):
	env.user_types[USER] = "Website User"
	with pytest.raises(FrappePermissionError):
		env.provider.answer(USER, "7", "hi", None, Progress())
	assert env.triton.calls == []


# --------------------------------------------------------------------------- one budget


def test_answers_share_the_widgets_hourly_budget(env, monkeypatch):
	env.triton.route("POST", STREAM, Response(200, chunks=sse({"type": "done", "content": "ok"})))
	monkeypatch.setattr(env.assistant, "RATE_LIMIT", 2)
	env.provider.answer(USER, "7", "one", None, Progress())
	env.provider.resume(USER, "7", ACTION, Progress())
	with pytest.raises(RateLimitExceededError):
		env.provider.answer(USER, "7", "three", None, Progress())
	key = f"site|ee_user_rate:erpnext_enhancements.triton_chat.stream_query:{USER}"
	assert env.cache.store[key] == 3 and env.cache.ttls[key] == 3600
	assert len(env.triton.made("POST", STREAM)) == 2


def test_the_bucket_is_stream_querys_own(env):
	assert env.assistant.RATE_BUCKET == "erpnext_enhancements.triton_chat.stream_query"
	assert env.assistant.RATE_LIMIT == 300 and env.assistant.RATE_WINDOW_S == 3600
	source = (APP / "triton_chat.py").read_text(encoding="utf-8")
	assert "@user_rate_limit(limit=300, seconds=3600)\ndef stream_query(" in source


def test_the_decorator_still_counts_nothing_outside_a_request(env):
	rate = sys.modules["erpnext_enhancements.utils.user_rate_limit"]
	for _ in range(5):
		rate.enforce_user_rate("b", 1, 60)
	assert env.cache.store == {}
	with pytest.raises(RateLimitExceededError):
		for _ in range(2):
			rate.count_user_rate("b", 1, 60)


# --------------------------------------------------------------------------- approvals


def test_approve_and_decline_are_the_widgets_buttons(env):
	confirm = f"/api/v1/integrations/actions/{ACTION}/confirm"
	cancel = f"/api/v1/integrations/actions/{ACTION}/cancel"
	env.triton.route("POST", confirm, Response(200, {"action_id": ACTION, "status": "executed"}))
	env.triton.route("POST", cancel, Response(200, {"action_id": ACTION, "status": "cancelled"}))
	assert env.provider.decide(USER, "7", ACTION, True) == {"status": "approved", "resume": True}
	assert env.provider.decide(USER, "7", ACTION, False) == {"status": "declined", "resume": False}
	assert [(c[1], c[2]) for c in env.triton.calls] == [
		(confirm, {"session_id": 7}),
		(cancel, {"session_id": 7}),
	]


def test_a_decided_or_unknown_action_is_closed(env):
	confirm = f"/api/v1/integrations/actions/{ACTION}/confirm"
	for status in (400, 404):
		env.triton.route(
			"POST", confirm, Response(status, {"detail": f"Action {ACTION} is already executed"})
		)
		with pytest.raises(Conflict):
			env.provider.decide(USER, "7", ACTION, True)
	calls = len(env.triton.calls)
	for bad in ("", "has space", "a/b", "x" * 65):
		with pytest.raises(Conflict):
			env.provider.decide(USER, "7", bad, True)
	assert len(env.triton.calls) == calls


def test_an_action_outside_erpnext_is_approved_in_triton(env):
	confirm = f"/api/v1/integrations/actions/{ACTION}/confirm"
	env.triton.route(
		"POST",
		confirm,
		Response(
			403, {"detail": "Open Triton itself to approve this; it cannot be approved from inside ERPNext."}
		),
	)
	with pytest.raises(FrappePermissionError) as caught:
		env.provider.decide(USER, "7", ACTION, True)
	assert "Open Triton itself" in str(caught.value)

	env.triton.route("POST", confirm, Response(500, {"detail": "dispatch failed: secret detail"}))
	with pytest.raises(KremioError) as caught:
		env.provider.decide(USER, "7", ACTION, True)
	assert caught.value.details["reason"] == "assistant_unreachable"
	assert "secret detail" not in str(caught.value)


def test_after_an_approval_the_widgets_hidden_continuation_goes(env):
	env.triton.route(
		"POST",
		STREAM,
		Response(200, chunks=sse({"type": "text", "content": "Closed TD-1."}, {"type": "done"})),
	)
	reply = env.provider.resume(USER, "7", ACTION, Progress())
	assert reply["text"] == "Closed TD-1."
	(call,) = env.triton.made("POST", STREAM)
	assert call[2] == {"prompt": env.assistant.CONTINUE, "hidden": True}
	widget = (APP / "public" / "js" / "global_enhancements" / "triton_widget.js").read_text(encoding="utf-8")
	assert f'send(__("{env.assistant.CONTINUE}"), {{ hidden: true }})' in widget


# --------------------------------------------------------------------------- the widget's paths


def test_request_still_answers_an_http_error_with_the_same_message(env):
	env.triton.route("GET", "/api/v1/assistant/sessions", Response(502, {"detail": "bad gateway"}))
	with pytest.raises(ValidationError) as caught:
		env.triton_chat._request("GET", "/api/v1/assistant/sessions")
	assert str(caught.value) == "Triton error (502)."
	with pytest.raises(env.triton_chat.TritonHTTPError) as caught:
		env.triton_chat.call_triton("GET", "/api/v1/assistant/sessions")
	assert (caught.value.status_code, caught.value.detail) == (502, "bad gateway")


def test_call_triton_scrubs_url_values(env):
	env.triton.route(
		"GET",
		"/api/v1/assistant/sessions",
		Response(200, [{"id": 1, "title": "t", "url": "javascript:alert(1)"}]),
	)
	(row,) = env.triton_chat.call_triton("GET", "/api/v1/assistant/sessions")
	assert row["url"] != "javascript:alert(1)"


def test_the_stream_payload_is_shared_with_the_widget(env):
	source = (APP / "triton_chat.py").read_text(encoding="utf-8")
	tree = ast.parse(source)
	called = {
		node.func.id
		for fn in tree.body
		if isinstance(fn, ast.FunctionDef) and fn.name in ("stream_query", "stream_events")
		for node in ast.walk(fn)
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
	}
	assert {"_stream_payload", "_stream_url"} <= called


# --------------------------------------------------------------------------- reading the stream


def test_events_are_read_whole_at_any_cut(env):
	sse_filter = sys.modules["erpnext_enhancements.utils.sse_filter"]
	events = [
		{"type": "text", "content": "naïve ✓ 🌊"},
		{"type": "sources", "content": [{"url": "javascript:alert(1)", "title": "x"}]},
		{"type": "done"},
	]
	raw = b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in events)
	raw = b": ping\n\nevent: x\n\n" + raw + b"data: not json\n\n"
	for cut in range(1, len(raw)):
		got = list(sse_filter.iter_sse_events([raw[:cut], raw[cut:]]))
		assert [g["type"] for g in got] == ["text", "sources", "done"], cut
		assert got[0]["content"] == "naïve ✓ 🌊"
		assert got[1]["content"][0]["url"] != "javascript:alert(1)"


def test_several_data_lines_join_and_an_unterminated_last_frame_counts(env):
	sse_filter = sys.modules["erpnext_enhancements.utils.sse_filter"]
	raw = b'data: {"type":\ndata: "text", "content": "a"}\n\ndata: {"type": "done"}'
	assert [e["type"] for e in sse_filter.iter_sse_events([raw])] == ["text", "done"]


def test_a_stream_with_no_frames_stops_at_the_buffer_limit(env):
	sse_filter = sys.modules["erpnext_enhancements.utils.sse_filter"]
	chunks = [b"x" * 10] * 5 + [b"\n\ndata: {}\n\n"]
	assert list(sse_filter.iter_sse_events(chunks, max_buffer=25)) == []


# --------------------------------------------------------------------------- Kremio Connect optional


def test_the_module_imports_without_kremio_connect(monkeypatch):
	for name in (
		"kremio_connect",
		"kremio_connect.assistant",
		"erpnext_enhancements.kremio_actions.assistant",
	):
		monkeypatch.delitem(sys.modules, name, raising=False)
	monkeypatch.setitem(sys.modules, "kremio_connect", None)  # import fails
	cache = Cache()
	frappe, utils = _frappe(cache, {})
	monkeypatch.setitem(sys.modules, "frappe", frappe)
	monkeypatch.setitem(sys.modules, "frappe.utils", utils)
	monkeypatch.setitem(sys.modules, "requests", types.ModuleType("requests"))
	wrappers = types.ModuleType("werkzeug.wrappers")
	wrappers.Response = object
	monkeypatch.setitem(sys.modules, "werkzeug", types.ModuleType("werkzeug"))
	monkeypatch.setitem(sys.modules, "werkzeug.wrappers", wrappers)
	for name in MODULES:
		monkeypatch.delitem(sys.modules, name, raising=False)
	module = importlib.import_module("erpnext_enhancements.kremio_actions.assistant")
	try:
		assert module.KREMIO_CONNECT is False
		assert module.SapphireTriton.__mro__[1] is object
	finally:
		for name in MODULES:
			sys.modules.pop(name, None)


def test_the_hook_names_the_class_and_nothing_else_imports_it():
	tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
	hooks = {
		target.id: node.value
		for node in tree.body
		if isinstance(node, ast.Assign)
		for target in node.targets
		if isinstance(target, ast.Name)
	}
	assert ast.literal_eval(hooks["kremio_assistant"]) == [
		"erpnext_enhancements.kremio_actions.assistant.SapphireTriton"
	]
	assert "SapphireTriton" in (APP / "kremio_actions" / "assistant.py").read_text(encoding="utf-8")
	importers = [
		path.relative_to(APP).as_posix()
		for path in APP.rglob("*.py")
		if "tests" not in path.parts
		and path.name != "assistant.py"
		and re.search(
			r"kremio_actions(\.| import )assistant|kremio_actions\.assistant",
			path.read_text(encoding="utf-8"),
		)
	]
	assert importers == ["hooks.py"]


def test_kremio_connect_stays_out_of_required_apps():
	tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			getattr(t, "id", None) == "required_apps" for t in node.targets
		):
			assert "kremio_connect" not in ast.literal_eval(node.value)


def test_this_suite_runs_in_ci():
	ci = (REPO / ".github" / "workflows" / "ci-suites.yml").read_text(encoding="utf-8")
	assert "python -m pytest erpnext_enhancements/tests/test_kremio_assistant.py" in ci
