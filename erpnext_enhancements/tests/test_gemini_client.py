"""The one request this app sends to the Gemini Enterprise Agent Platform, pinned.

``api/gemini.py`` failed silently for its whole life and then loudly for a week,
and both failures were in a string literal no test exercised:

* it authenticated with an API key the platform refuses outright (a 401 that
  reads like a missing IAM grant), until v1.466.2 minted an OAuth2 token;
* it then posted to the ``us-central1`` regional host for a model Google serves
  only on ``global`` (a 404 that reads like a missing IAM grant), every weekday
  from 2026-09-16 until v1.476.0.

So this module asserts the shape of the request rather than the behaviour of
the model: the global host with ``locations/global`` in the path, a bearer
token and **no** ``x-goog-api-key``, the lifecycle note on a 404 and the IAM
grant on a 401/403, the usage row stamped with the model that answered, and —
the one security property — the ``Authorization`` header cleared from the
frame before anything raises, so it cannot reach an Error Log rendered with
"Traceback with variables".

Pure Python. ``frappe``, ``requests``, ``google.auth`` / ``google.oauth2`` and
``drive_utils`` are stubbed at module scope, so this runs with no bench and no
network; it has its own CI step for the same reason the other bench-free
suites do — each installs its own frappe stub, and two in one process would
let one suite's stub decide another's outcome.
"""
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

#: What the stubs record, reset per test.
STATE = {}

TOKEN = "ya29.this-token-must-never-reach-a-log"


def _reset():
	STATE.clear()
	STATE.update(
		{
			"posts": [],
			"inserted": [],
			"logged": [],
			"service_account": {"client_email": "drive@other-project.iam.gserviceaccount.com"},
			"response": None,
			# When set, each POST takes the next one of these instead of "response".
			"responses": [],
			"post_raises": None,
			"usage_tracking": 1,
		}
	)


# ------------------------------------------------------------------ stubs


class _Response:
	def __init__(self, status_code=200, body=None, text=""):
		self.status_code = status_code
		self._body = body or {}
		self.text = text or ""

	def raise_for_status(self):
		if self.status_code >= 400:
			raise _requests.exceptions.HTTPError(f"{self.status_code} Client Error")

	def json(self):
		return self._body


class _InsertingDoc:
	def __init__(self, data):
		self.data = data

	def insert(self, **kwargs):
		STATE["inserted"].append(self.data)
		return self


def _post(url, headers=None, json=None, timeout=None):
	STATE["posts"].append({"url": url, "headers": dict(headers or {}), "json": json, "timeout": timeout})
	if STATE["post_raises"]:
		raise STATE["post_raises"]
	if STATE["responses"]:
		return STATE["responses"].pop(0)
	return STATE["response"]


_requests = types.ModuleType("requests")
_requests.post = _post
_requests.exceptions = types.SimpleNamespace(HTTPError=type("HTTPError", (Exception,), {}))
sys.modules["requests"] = _requests

_frappe = types.ModuleType("frappe")
_frappe_utils = types.ModuleType("frappe.utils")
_frappe_utils.cint = lambda value=0, *a, **k: int(float(value or 0))
_frappe_utils.now_datetime = lambda: "2026-09-17 06:30:00"
_frappe.utils = _frappe_utils
_frappe.session = types.SimpleNamespace(user="blake.moore@sapphirefountains.com")
_frappe.db = types.SimpleNamespace(get_single_value=lambda doctype, field: STATE["usage_tracking"])
_frappe.get_doc = lambda data: _InsertingDoc(data)
_frappe.log_error = lambda *a, **k: STATE["logged"].append((a, k))
_frappe.get_traceback = lambda: "traceback"
sys.modules["frappe"] = _frappe
sys.modules["frappe.utils"] = _frappe_utils


class _Credentials:
	def __init__(self):
		self.token = None

	@classmethod
	def from_service_account_info(cls, info, scopes=None):
		STATE["scopes"] = list(scopes or [])
		return cls()

	def refresh(self, request):
		self.token = TOKEN


_google = types.ModuleType("google")
_google_auth = types.ModuleType("google.auth")
_google_auth_transport = types.ModuleType("google.auth.transport")
_google_auth_transport_requests = types.ModuleType("google.auth.transport.requests")
_google_auth_transport_requests.Request = lambda: object()
_google_oauth2 = types.ModuleType("google.oauth2")
_google_oauth2_sa = types.ModuleType("google.oauth2.service_account")
_google_oauth2_sa.Credentials = _Credentials
for name, mod in (
	("google", _google),
	("google.auth", _google_auth),
	("google.auth.transport", _google_auth_transport),
	("google.auth.transport.requests", _google_auth_transport_requests),
	("google.oauth2", _google_oauth2),
	("google.oauth2.service_account", _google_oauth2_sa),
):
	sys.modules[name] = mod

_drive_utils = types.ModuleType("erpnext_enhancements.google_drive.drive_utils")
_drive_utils.get_service_account_info = lambda: STATE["service_account"]
_google_drive_pkg = types.ModuleType("erpnext_enhancements.google_drive")
_google_drive_pkg.drive_utils = _drive_utils
sys.modules["erpnext_enhancements.google_drive"] = _google_drive_pkg
sys.modules["erpnext_enhancements.google_drive.drive_utils"] = _drive_utils

sys.modules.pop("erpnext_enhancements.api.gemini", None)
from erpnext_enhancements.api import gemini


def _ok_response(text="Good morning.", thought="Plan the day.", usage=None):
	return _Response(
		200,
		{
			"candidates": [
				{
					"content": {
						"parts": [
							{"thought": True, "text": thought},
							{"text": text},
						]
					}
				}
			],
			"usageMetadata": usage
			or {"promptTokenCount": 120, "candidatesTokenCount": 80, "thoughtsTokenCount": 40, "totalTokenCount": 240},
		},
	)


class EndpointTests(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_default_endpoint_is_the_global_host(self):
		"""The regional form 404'd every weekday briefing for a week."""
		self.assertEqual(
			gemini.build_endpoint(),
			"https://aiplatform.googleapis.com/v1/projects/sapphire-fountains-poseidon"
			"/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent",
		)

	def test_global_has_no_region_prefix_on_the_host(self):
		self.assertEqual(gemini.LOCATION, "global")
		self.assertNotIn("global-aiplatform", gemini.build_endpoint())

	def test_a_region_still_builds_the_regional_host(self):
		url = gemini.build_endpoint("gemini-3.5-flash", location="us-central1")
		self.assertTrue(url.startswith("https://us-central1-aiplatform.googleapis.com/"))
		self.assertIn("/locations/us-central1/", url)

	def test_the_model_is_a_current_generation_id(self):
		"""The 2.5 family retired on 2026-10-20 and MINIMAL/thinking rules differ
		by generation. A downgrade here should be a deliberate edit of this test."""
		self.assertTrue(gemini.MODEL_ID.startswith("gemini-4-"), gemini.MODEL_ID)
		self.assertIn(gemini.THINKING_LEVEL, gemini.THINKING_LEVELS)


class FallbackModelTests(unittest.TestCase):
	"""Hydrogen is a short-term model (it stays only until Google names a replacement
	and posts a date 45 days out), so it is never sent without a 12-month model one
	step behind it — the rule Triton keeps for its own short-term defaults."""

	#: Google's 12-month models, from the lifecycle table read 2026-12-17.
	TWELVE_MONTH = ("gemini-4-argon", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash")

	def setUp(self):
		_reset()

	def test_the_default_model_has_a_12_month_fallback(self):
		self.assertEqual(gemini.MODEL_ID, "gemini-4-hydrogen")
		self.assertEqual(gemini.FALLBACK_MODEL_IDS[gemini.MODEL_ID], "gemini-3.8-flash")

	def test_every_fallback_is_a_12_month_model_with_no_fallback_of_its_own(self):
		"""One retry, never a chain: a fallback that could itself fall back would
		hide two retirements behind one green tile."""
		for model, fallback in gemini.FALLBACK_MODEL_IDS.items():
			with self.subTest(model=model):
				self.assertIn(fallback, self.TWELVE_MONTH)
				self.assertNotIn(fallback, gemini.FALLBACK_MODEL_IDS)

	def test_a_404_is_retried_once_on_the_fallback_with_the_same_request(self):
		STATE["responses"] = [
			_Response(404, text='{"error": {"code": 404, "message": "Publisher model ... was not found"}}'),
			_ok_response(text="From the fallback."),
		]
		text, _thoughts = gemini.generate_content_with_vertex_ai(
			"p", "s", None, feature="morning_briefing", thinking_level="MEDIUM"
		)
		self.assertEqual(text, "From the fallback.")
		self.assertEqual(len(STATE["posts"]), 2)
		first, second = STATE["posts"]
		self.assertIn("/models/gemini-4-hydrogen:generateContent", first["url"])
		self.assertIn("/models/gemini-3.8-flash:generateContent", second["url"])
		self.assertEqual(first["json"], second["json"])
		self.assertEqual(first["timeout"], second["timeout"])

	def test_the_usage_row_names_the_model_that_answered(self):
		"""The only trace of a fallback: an AI Model Usage list filtered to the
		fallback id is the sign MODEL_ID needs changing."""
		STATE["responses"] = [_Response(404, text="not found"), _ok_response()]
		gemini.generate_content_with_vertex_ai("p", "s", None, feature="morning_briefing")
		self.assertEqual(len(STATE["inserted"]), 1)
		self.assertEqual(STATE["inserted"][0]["model"], "gemini-3.8-flash")

	def test_a_404_on_the_fallback_too_raises_with_the_lifecycle_note(self):
		STATE["response"] = _Response(404, text='{"error": {"message": "was not found"}}')
		with self.assertRaises(Exception) as ctx:
			gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertEqual(len(STATE["posts"]), 2)
		self.assertIn("lifecycle", str(ctx.exception))
		self.assertEqual(STATE["inserted"], [])

	def test_only_a_404_falls_back(self):
		"""A 401/403 is the service account's grant, the same for every model; a
		429 or 5xx is a real failure the caller already handles."""
		for status in (400, 401, 403, 429, 500, 503):
			with self.subTest(status=status):
				STATE["posts"].clear()
				STATE["response"] = _Response(status, text='{"error": {"message": "no"}}')
				with self.assertRaises(Exception):
					gemini.generate_content_with_vertex_ai("p", "s", None)
				self.assertEqual(len(STATE["posts"]), 1)

	def test_a_pinned_model_without_a_fallback_is_not_retried(self):
		STATE["response"] = _Response(404, text="not found")
		with self.assertRaises(Exception):
			gemini.generate_content_with_vertex_ai("p", "s", None, model_id="gemini-3.1-pro-preview")
		self.assertEqual(len(STATE["posts"]), 1)

	def test_a_pinned_short_term_model_falls_back_too(self):
		STATE["responses"] = [_Response(404, text="not found"), _ok_response()]
		gemini.generate_content_with_vertex_ai("p", "s", None, model_id="gemini-4-hydrogen")
		self.assertIn("/models/gemini-3.8-flash:generateContent", STATE["posts"][1]["url"])

	def test_a_thinking_level_a_fallback_cannot_take_is_refused_before_any_request(self):
		"""MINIMAL is a 400 on Hydrogen and 3.8 Flash; XHIGH is a 400 on 3.8 Flash."""
		for level in ("MINIMAL", "XHIGH", "low", "max"):
			with self.subTest(level=level):
				with self.assertRaises(Exception) as ctx:
					gemini.generate_content_with_vertex_ai("p", "s", None, thinking_level=level)
				self.assertIn("LOW, MEDIUM, HIGH", str(ctx.exception))
		self.assertEqual(STATE["posts"], [])

	def test_every_caller_s_thinking_level_is_one_every_model_accepts(self):
		"""The callers that pass a level pin it in a module constant or a literal;
		read them from source so a new caller with XHIGH fails here, not at Google."""
		import re

		pkg = REPO_ROOT / "erpnext_enhancements"
		found = {}
		for path in pkg.rglob("*.py"):
			if "tests" in path.parts:
				continue
			source = path.read_text(encoding="utf-8")
			if "generate_content_with_vertex_ai" not in source:
				continue
			for level in re.findall(r'THINKING_LEVEL\s*=\s*"([A-Z]+)"', source):
				found.setdefault(level, []).append(path.name)
			for level in re.findall(r'thinking_level\s*=\s*"([A-Za-z]+)"', source):
				found.setdefault(level, []).append(path.name)
		self.assertTrue(found, "expected at least one caller that sets a thinking level")
		for level, files in found.items():
			with self.subTest(level=level):
				self.assertIn(level, gemini.THINKING_LEVELS, files)

	def test_a_hydrogen_thought_summary_is_kept_out_of_the_answer(self):
		"""Neon and Hydrogen return thought-summary parts on non-streaming calls
		where 3.8 Flash returned none; joining every text part would put the
		model's reasoning into a briefing or an email."""
		STATE["response"] = _Response(
			200,
			{
				"candidates": [
					{
						"content": {
							"parts": [
								{"thought": True, "text": "**Weighing the schedule** I should list the visits first."},
								{"text": "You have three visits today."},
							]
						}
					}
				],
				"usageMetadata": {"totalTokenCount": 10},
			},
		)
		text, thoughts = gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertEqual(text, "You have three visits today.")
		self.assertNotIn("Weighing", text)
		self.assertIn("Weighing the schedule", thoughts)


class RequestShapeTests(unittest.TestCase):
	def setUp(self):
		_reset()
		STATE["response"] = _ok_response()

	def test_bearer_token_and_no_api_key(self):
		gemini.generate_content_with_vertex_ai("prompt", "system", None, feature="morning_briefing")
		post = STATE["posts"][0]
		self.assertEqual(post["headers"]["Authorization"], f"Bearer {TOKEN}")
		self.assertNotIn("x-goog-api-key", {k.lower() for k in post["headers"]})
		self.assertEqual(STATE["scopes"], ["https://www.googleapis.com/auth/cloud-platform"])

	def test_the_request_goes_to_the_global_endpoint_for_the_default_model(self):
		gemini.generate_content_with_vertex_ai("prompt", "system", None)
		self.assertEqual(STATE["posts"][0]["url"], gemini.build_endpoint())
		self.assertEqual(STATE["posts"][0]["timeout"], gemini.REQUEST_TIMEOUT)

	def test_payload_carries_system_instruction_and_thinking_level(self):
		gemini.generate_content_with_vertex_ai("the prompt", "the persona", None)
		body = STATE["posts"][0]["json"]
		self.assertEqual(body["contents"][0]["parts"][0]["text"], "the prompt")
		self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "the persona")
		self.assertEqual(body["generationConfig"]["thinkingConfig"]["thinkingLevel"], gemini.THINKING_LEVEL)
		self.assertIs(body["generationConfig"]["thinkingConfig"]["includeThoughts"], True)

	def test_a_per_call_model_override_changes_the_url_and_the_usage_row(self):
		gemini.generate_content_with_vertex_ai("p", "s", None, feature="email_draft", model_id="gemini-3.1-pro-preview")
		self.assertIn("/models/gemini-3.1-pro-preview:generateContent", STATE["posts"][0]["url"])
		self.assertEqual(STATE["inserted"][0]["model"], "gemini-3.1-pro-preview")

	def test_text_and_thoughts_are_split(self):
		text, thoughts = gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertEqual(text, "Good morning.")
		self.assertEqual(thoughts, "Plan the day.")

	def test_the_usage_row_names_feature_model_and_tokens(self):
		gemini.generate_content_with_vertex_ai("p", "s", None, feature="morning_briefing")
		row = STATE["inserted"][0]
		self.assertEqual(row["doctype"], "AI Model Usage")
		self.assertEqual(row["feature"], "morning_briefing")
		self.assertEqual(row["model"], gemini.MODEL_ID)
		self.assertEqual(row["total_tokens"], 240)
		self.assertEqual(row["thoughts_tokens"], 40)

	def test_usage_tracking_off_records_nothing(self):
		STATE["usage_tracking"] = 0
		gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertEqual(STATE["inserted"], [])


class OptionsTests(unittest.TestCase):
	"""The keyword-only options the item suggester added (v1.694.0). Absent, the request is the
	one every other caller has always sent."""

	def setUp(self):
		_reset()
		STATE["response"] = _ok_response()

	def test_a_call_without_them_sends_what_it_always_sent(self):
		gemini.generate_content_with_vertex_ai("p", "s", None)
		post = STATE["posts"][0]
		self.assertEqual(post["json"]["contents"][0]["parts"], [{"text": "p"}])
		self.assertEqual(set(post["json"]["generationConfig"]), {"thinkingConfig"})
		self.assertEqual(post["timeout"], gemini.REQUEST_TIMEOUT)

	def test_a_photo_goes_before_the_text_as_inline_data(self):
		gemini.generate_content_with_vertex_ai(
			"p",
			"s",
			None,
			feature="item_naming_suggest",
			images=[{"mime_type": "image/png", "data": "QUJD"}],
			response_mime_type="application/json",
			thinking_level="MEDIUM",
			timeout=60,
		)
		post = STATE["posts"][0]
		self.assertEqual(
			post["json"]["contents"][0]["parts"],
			[{"inlineData": {"mimeType": "image/png", "data": "QUJD"}}, {"text": "p"}],
		)
		self.assertEqual(post["json"]["generationConfig"]["responseMimeType"], "application/json")
		self.assertEqual(post["json"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MEDIUM")
		self.assertEqual(post["timeout"], 60)
		self.assertEqual(STATE["inserted"][0]["feature"], "item_naming_suggest")

	def test_an_image_of_another_type_is_refused_before_any_request(self):
		for image in ({"mime_type": "application/pdf", "data": "QUJD"}, {"mime_type": "image/png", "data": ""}, None):
			with self.subTest(image=image):
				with self.assertRaises(Exception):
					gemini.generate_content_with_vertex_ai("p", "s", None, images=[image])
		self.assertEqual(STATE["posts"], [])


class FailureTests(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_missing_service_account_raises_before_any_request(self):
		STATE["service_account"] = None
		with self.assertRaises(Exception) as ctx:
			gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertIn("Project Folder Google Drive Settings", str(ctx.exception))
		self.assertIn("roles/aiplatform.user", str(ctx.exception))
		self.assertEqual(STATE["posts"], [])

	def test_a_404_names_the_lifecycle_not_iam(self):
		"""The platform's own 404 text says "or your project does not have access
		to it", which is one more status code pointing at IAM. The hint says
		where to actually look."""
		STATE["response"] = _Response(404, text='{"error": {"code": 404, "message": "Publisher model ... was not found"}}')
		with self.assertRaises(Exception) as ctx:
			gemini.generate_content_with_vertex_ai("p", "s", None)
		message = str(ctx.exception)
		self.assertIn("was not found", message)
		self.assertIn("lifecycle", message)
		self.assertIn("MODEL_ID", message)
		self.assertNotIn("roles/aiplatform.user", message)

	def test_401_and_403_name_the_iam_grant(self):
		for status in (401, 403):
			with self.subTest(status=status):
				STATE["posts"].clear()
				STATE["response"] = _Response(status, text='{"error": {"message": "denied"}}')
				with self.assertRaises(Exception) as ctx:
					gemini.generate_content_with_vertex_ai("p", "s", None)
				self.assertIn("roles/aiplatform.user", str(ctx.exception))
				self.assertIn(gemini.PROJECT_ID, str(ctx.exception))

	def test_no_candidates_raises(self):
		STATE["response"] = _Response(200, {"candidates": [], "usageMetadata": {"totalTokenCount": 1}})
		with self.assertRaises(Exception) as ctx:
			gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertIn("no candidates", str(ctx.exception))

	def test_nothing_is_logged_here(self):
		"""Every caller logs what it catches; a second row here is a duplicate."""
		STATE["response"] = _Response(500, text="boom")
		with self.assertRaises(Exception):
			gemini.generate_content_with_vertex_ai("p", "s", None)
		self.assertEqual(STATE["logged"], [])

	def test_the_bearer_is_cleared_from_the_frame_before_the_error_escapes(self):
		"""Frappe renders "Traceback with variables". If `_post` raised with its
		`headers` local still populated, the token would be written into the
		Error Log. Walk the traceback to the `_post` frame and read the local."""
		STATE["post_raises"] = RuntimeError("connection reset")
		try:
			gemini.generate_content_with_vertex_ai("p", "s", None)
		except Exception as exc:
			self.assertNotIn(TOKEN, str(exc))
			self.assertIn("connection reset", str(exc))
			tb = exc.__traceback__
			post_frames = []
			while tb is not None:
				if tb.tb_frame.f_code.co_name == "_post":
					post_frames.append(tb.tb_frame)
				tb = tb.tb_next
			self.assertTrue(post_frames, "expected the _post frame on the traceback")
			for frame in post_frames:
				self.assertIsNone(frame.f_locals.get("headers"))
			self.assertIsNone(exc.__cause__)
		else:
			self.fail("expected the request failure to raise")


if __name__ == "__main__":
	unittest.main()
