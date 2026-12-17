"""Thin Gemini Enterprise Agent Platform (formerly Vertex AI) client for the AI drafting features.

Not whitelisted — internal helper imported by ``api/briefing.py`` (the morning
briefing narrative), ``api/communication.py`` (email/SMS drafts),
``api/training_ai.py``, ``api/planner_ai_draft.py``, ``api/item_suggest.py`` (the
only caller that sends a photo) and ``assistant_tools/draft_course_spec.py``. Posts a
single ``generateContent`` request for ``MODEL_ID`` on the platform's **global**
endpoint in the ``sapphire-fountains-poseidon`` GCP project (and a second, to the
model's 12-month fallback, only when the first is a 404) and splits the response
into final answer text vs. the model's "thoughts".

Google renamed Vertex AI to the Gemini Enterprise Agent Platform at Cloud Next
2026. The host (``aiplatform.googleapis.com``), the REST shape and the IAM role
are unchanged; what moved is the name, which is why ``generate_content_with_vertex_ai``
keeps its name too — five callers and a test double import it.

--------------------------------------------------------------------------
Auth is an OAuth2 bearer token, because the platform accepts nothing else
--------------------------------------------------------------------------

This used to send the ``Triton Settings.maps_api_key`` GCP API key as the
``x-goog-api-key`` header, and **that call could never have worked.** The
platform refuses API keys at the front door, with a 401 raised before any
quota or IAM check::

    "API keys are not supported by this API. Expected OAuth2 access token or
     other authentication credentials that assert a principal."

Google's own guidance for the platform is "an API key for testing and
application default credentials for production". **A wrong auth mechanism
reads exactly like a missing grant**, so that 401 invites a hunt through IAM
for a permission that was never the problem.

The token is minted from the **Drive service account** — the same key
``google_drive`` and ``google_calendar`` already authenticate with, read through
``drive_utils.get_service_account_info`` because the field is a ``Password``.
That service account lives in a *different* GCP project from the one these
calls run in, so it needs ``roles/aiplatform.user`` granted on ``PROJECT_ID``.
Until that is done the call 403s — the failure direction is safe, every caller
falls back — and ``_platform_error`` appends the exact grant to the message.

--------------------------------------------------------------------------
The endpoint is global, because the model is only served there
--------------------------------------------------------------------------

Fixing the auth (v1.466.2) got the request past the door and into a second
failure that had been hiding behind the first. From 2026-09-16 every weekday
briefing recorded::

    404 ... Publisher model `projects/sapphire-fountains-poseidon/locations/
    us-central1/publishers/google/models/gemini-3.1-pro-preview` was not found
    or your project does not have access to it.

Gemini 3.1 Pro's model page lists exactly one location, ``global``, and this
client posted to the ``us-central1`` regional host. Note how that message
reads: "not found *or your project does not have access*" is one more status
code pointing at IAM. Every current Gemini model is served on ``global``
(Triton opens every catalogue model there), so the URL uses the location-less
host with ``locations/global`` in the path — ``build_endpoint`` is a function
so that shape is testable without a network; the regional literal that failed
for a week was one nobody could exercise.

--------------------------------------------------------------------------
The model, and when its id will need changing
--------------------------------------------------------------------------

``MODEL_ID`` is **Gemini 4 Hydrogen** (GA 2026-11-12, served on ``global``),
Google's current fast model and its named replacement for 3.6 and 3.7 Flash.
Every caller here is a short draft — a briefing paragraph, an email, a quiz
question, an item name, a list of search terms — and several have a person
waiting on them (the item suggester, supplier search, the planner's task
draft), so the fast model is the right one. Read 2026-12-17 from Google's
lifecycle table and model page (docs.cloud.google.com/gemini/platform):

* Google says Hydrogen "runs 2.5x faster than 3.8 Flash" (Google Cloud
  newsletter, December 2026). It takes LOW, MEDIUM, HIGH (its default) and
  XHIGH thinking; ``MINIMAL`` and ``thinking_budget`` are a 400. It is not
  gated to verified enterprise customers, unlike Neon and Carbon.
* Price per million tokens in / out: Hydrogen $1.50 / $7.50. 3.8 Flash was
  half that through 2026-12-31 and costs the same from 2027-01-01, which is
  why 3.8 Flash was kept here until now.
* Hydrogen is a **short-term** model: it stays until Google ships a
  replacement and posts a retirement date at least 45 days ahead. No date is
  announced.

So a short-term model is never used here without a 12-month model one step
behind it: ``FALLBACK_MODEL_IDS`` maps Hydrogen to **Gemini 3.8 Flash**
(12-month lifecycle, retires 2027-09-02 or later), and a 404 for the model
asked for — retired, or not enabled on ``PROJECT_ID`` — is retried once on its
fallback with the same request. That is the rule Triton keeps for its own
short-term defaults. A fallback is visible, not silent: the AI Model Usage row
names the model that actually answered, so a list filtered to
``gemini-3.8-flash`` is the sign that ``MODEL_ID`` needs changing. Only a 404
falls back; a 401/403 is the service account's grant, which is the same for
every model, and anything else is a real failure for the caller to handle.

Not used here, on purpose:

* ``gemini-4-neon`` (the strongest model, Triton's chat default) is gated to
  "verified enterprise customers in select regions" and was checked on
  Triton's project, not on ``PROJECT_ID``. Reasoning-heavy work — the
  enhancement-request work breakdown — goes to Triton, which runs Neon.
* ``gemini-4-argon`` is the 12-month Gemini 4 model, $4 / $20.
* ``gemini-3.1-pro-preview`` is still a preview, and Google's migration guide
  points it at Gemini 4 Neon.

Any caller can pin a different id per call with ``model_id``; a pinned id that
has an entry in ``FALLBACK_MODEL_IDS`` falls back the same way.

Errors raise plain ``Exception`` so callers can fall back gracefully, and are
**not** logged here: all five callers already log, so every failure was
writing two Error Log rows carrying the same text.
"""

import frappe
import requests

MODEL_ID = "gemini-4-hydrogen"
#: Short-term model -> the 12-month model a 404 for it is retried on, once.
#: Every short-term id this module can send must have an entry (the tests hold it to that).
FALLBACK_MODEL_IDS = {
    "gemini-4-hydrogen": "gemini-3.8-flash",
}
PROJECT_ID = "sapphire-fountains-poseidon"
# The global endpoint: no region prefix on the host, ``global`` in the path.
LOCATION = "global"
# The one scope the platform's REST surface takes; there is no narrower
# aiplatform-specific scope to ask for.
TOKEN_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
REQUEST_TIMEOUT = 120
# Hydrogen takes LOW, MEDIUM, HIGH (its default) and XHIGH; its fallback, 3.8
# Flash, takes LOW, MEDIUM and HIGH. MINIMAL is a 400 on both, and so is XHIGH
# on 3.8 Flash, so a level a fallback cannot take is never sent. HIGH, as
# before, for the drafts nobody is waiting on; a caller with a person waiting
# passes LOW or MEDIUM.
THINKING_LEVEL = "HIGH"
#: The levels every model in this module (MODEL_ID and each fallback) accepts.
THINKING_LEVELS = ("LOW", "MEDIUM", "HIGH")

IAM_HINT = (
    f"Grant roles/aiplatform.user on GCP project {PROJECT_ID} to the service account in "
    "Project Folder Google Drive Settings (it belongs to a different project)."
)
MODEL_HINT = (
    "The model was not found on the global endpoint. Google retires models on the dates in "
    "its lifecycle table (short-term models 45 days after a replacement ships): check that "
    "table and update MODEL_ID / FALLBACK_MODEL_IDS in erpnext_enhancements/api/gemini.py."
)


def build_endpoint(model_id=MODEL_ID, project_id=PROJECT_ID, location=LOCATION):
    """The ``generateContent`` URL for ``model_id``.

    ``global`` has no regional host prefix; a region does. The two forms are
    not interchangeable: a model served only globally (3.1 Pro, and every
    current Gemini model in practice) is a 404 on a regional host.
    """
    if location == "global":
        host = "aiplatform.googleapis.com"
    else:
        host = f"{location}-aiplatform.googleapis.com"
    return (
        f"https://{host}/v1/projects/{project_id}/locations/{location}"
        f"/publishers/google/models/{model_id}:generateContent"
    )


def _access_token():
    """Mint a short-lived bearer token from the Drive service account.

    Through ``get_service_account_info``, never the raw field: it is a
    ``Password``, so plain attribute access returns Frappe's asterisk
    placeholder — perfectly truthy, and failing only later inside the JSON parse.
    """
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    from erpnext_enhancements.google_drive.drive_utils import get_service_account_info

    info = get_service_account_info()
    if not info:
        raise Exception(
            "The Gemini Enterprise Agent Platform needs the Google service account: set "
            "Service Account JSON in Project Folder Google Drive Settings. " + IAM_HINT
        )
    credentials = service_account.Credentials.from_service_account_info(info, scopes=TOKEN_SCOPES)
    credentials.refresh(Request())
    return credentials.token


def _post(url, payload, timeout=REQUEST_TIMEOUT):
    """POST to the platform, keeping the bearer token out of every traceback.

    ``headers`` is cleared before anything raises, and that is the point of the
    function. Frappe renders "Traceback with variables", so an exception leaving
    a frame that still holds an ``Authorization`` header writes that header into
    the Error Log, where anyone who can open the list can read it. This app has
    published a credential into a log that way before, which is why re-raises
    around secrets here are deliberate rather than incidental.
    """
    headers = None
    try:
        headers = {
            "Authorization": f"Bearer {_access_token()}",
            "Content-Type": "application/json",
        }
        return requests.post(url, headers=headers, json=payload, timeout=timeout)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        headers = None
        raise Exception(f"Gemini Enterprise Agent Platform request failed: {detail}") from None


def _platform_error(response, exc):
    """Message for a non-2xx, naming the fix when the refusal is about identity or the model."""
    message = f"Gemini Enterprise Agent Platform request failed: {exc}\nResponse: {response.text}"
    if response.status_code in (401, 403):
        message = f"{message}\n{IAM_HINT}"
    elif response.status_code == 404:
        message = f"{message}\n{MODEL_HINT}"
    return message


#: What ``images`` may carry: the image types the platform takes as inline data.
IMAGE_MIME_TYPES = ("image/jpeg", "image/png", "image/webp", "image/heic", "image/heif")


def generate_content_with_vertex_ai(
    prompt,
    system_instruction,
    settings,
    feature="unknown",
    model_id=None,
    *,
    images=None,
    response_mime_type=None,
    thinking_level=None,
    timeout=None,
):
    """Call ``generateContent`` on the platform and return ``(text, thoughts)``.

    Args:
        prompt (str): The user-role prompt content.
        system_instruction (str): System instruction / persona text.
        settings: A loaded ``Triton Settings`` doc. **Not read.** It held the
            GCP API key this used to authenticate with; the parameter stays
            because five call sites and a test double pass it positionally, and
            because a dead parameter left in place is cheaper than five edits.
            Do not reach a credential back through it — see the module docstring.
        feature (str): Which app feature is calling (``email_draft``,
            ``sms_draft``, ``morning_briefing``, ...) — recorded on the
            AI Model Usage token-accounting row.
        model_id (str): Override ``MODEL_ID`` for this one call. Recorded on the
            usage row as the model that answered; falls back like ``MODEL_ID``
            when it has an entry in ``FALLBACK_MODEL_IDS``.

    Keyword-only, all optional, added for the item suggester (``api/item_suggest.py``,
    v1.694.0); a call without them sends exactly the request it always did:

        images (list[dict]): ``{"mime_type", "data"}`` with ``data`` base64, one of
            ``IMAGE_MIME_TYPES``. Sent as ``inlineData`` parts before the prompt's
            text part, the order Google recommends for one image and a question.
            The caller checks the type and the size; this refuses an unknown type.
        response_mime_type (str): ``"application/json"`` asks the model for JSON
            only (``generationConfig.responseMimeType``). The caller still parses
            and validates it: the model's answer is untrusted input.
        thinking_level (str): ``LOW``, ``MEDIUM`` or ``HIGH`` for this call, for a
            caller with a person waiting. ``THINKING_LEVEL`` otherwise. Anything
            else is refused before a request: ``MINIMAL`` and ``XHIGH`` are each a
            400 on at least one of the models a call can end up on.
        timeout (int): seconds, for this call. ``REQUEST_TIMEOUT`` otherwise.

    Returns:
        tuple[str, str]: ``(final_text, final_thoughts)`` — the generated answer
        and any reasoning text the model emitted (thinking is enabled at HIGH
        level). Both are stripped; ``final_thoughts`` may be empty.

    Raises:
        Exception: if the service account is missing or cannot mint a token, the
        HTTP request fails (non-2xx; full response body included, plus the IAM
        grant on 401/403 and the lifecycle note on 404 — after the one retry on
        the fallback model, when there is one), or no candidates are returned.
        Callers log and fall back.

    Side effects: outbound HTTPS POST to the platform (120s timeout); a second
    one, to the fallback model, only after a 404.
    """
    model = model_id or MODEL_ID
    level = thinking_level or THINKING_LEVEL
    if level not in THINKING_LEVELS:
        raise Exception(
            f"Thinking level {level!r} is not one every Gemini model here accepts: use "
            + ", ".join(THINKING_LEVELS) + "."
        )

    parts = []
    for image in images or ():
        mime_type = (image or {}).get("mime_type")
        if mime_type not in IMAGE_MIME_TYPES or not (image or {}).get("data"):
            raise Exception("An image for the Gemini Enterprise Agent Platform must be JPEG, PNG, WebP or HEIC data.")
        parts.append({"inlineData": {"mimeType": mime_type, "data": image["data"]}})
    parts.append({"text": prompt})

    payload = {
        "contents": [{
            "role": "user",
            "parts": parts
        }],
        "systemInstruction": {
            "parts": [{"text": system_instruction}]
        },
        "generationConfig": {
            "thinkingConfig": {
                "includeThoughts": True,
                "thinkingLevel": level
            }
        }
    }
    if response_mime_type:
        payload["generationConfig"]["responseMimeType"] = response_mime_type

    response = _post(build_endpoint(model), payload, timeout or REQUEST_TIMEOUT)

    # A short-term model that is retired, or not enabled on this project, is a 404
    # for the model id. Retry once, unchanged, on its 12-month fallback; the usage
    # row below then names the model that answered. See the module docstring.
    fallback = FALLBACK_MODEL_IDS.get(model)
    if response.status_code == 404 and fallback:
        model = fallback
        response = _post(build_endpoint(model), payload, timeout or REQUEST_TIMEOUT)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        raise Exception(_platform_error(response, e)) from None

    data = response.json()

    _record_usage(data, feature, model)

    if not data.get("candidates") or len(data["candidates"]) == 0:
        raise Exception(f"The Gemini Enterprise Agent Platform returned no candidates: {data}")

    candidate = data["candidates"][0]
    content_parts = candidate.get("content", {}).get("parts", [])

    final_text = ""
    final_thoughts = ""

    for part in content_parts:
        if "thought" in part:
            if isinstance(part.get("thought"), str):
                final_thoughts += part["thought"] + "\n"
            elif part.get("thought") is True and "text" in part:
                final_thoughts += part["text"] + "\n"
        elif "text" in part:
            final_text += part["text"] + "\n"

    return final_text.strip(), final_thoughts.strip()


def _record_usage(data, feature, model=MODEL_ID):
    """Best-effort AI Model Usage row from the response's ``usageMetadata``.

    Token accounting must never fail (or slow) the draft that triggered it —
    everything is wrapped, and the insert is skipped when the
    ``ai_usage_tracking_enabled`` switch (ERPNext Enhancements Settings → AI
    Governance) is off or the doctype isn't migrated yet. ``model`` is the id
    that actually answered, so a per-call override is attributed correctly.
    """
    try:
        from frappe.utils import cint

        enabled = frappe.db.get_single_value(
            "ERPNext Enhancements Settings", "ai_usage_tracking_enabled"
        )
        if enabled is not None and not cint(enabled):
            return

        usage = data.get("usageMetadata") or {}
        if not usage:
            return

        frappe.get_doc(
            {
                "doctype": "AI Model Usage",
                "model": model or MODEL_ID,
                "feature": feature or "unknown",
                "user": frappe.session.user,
                "prompt_tokens": cint(usage.get("promptTokenCount")),
                "candidates_tokens": cint(usage.get("candidatesTokenCount")),
                "thoughts_tokens": cint(usage.get("thoughtsTokenCount")),
                "total_tokens": cint(usage.get("totalTokenCount")),
                "timestamp": frappe.utils.now_datetime(),
            }
        ).insert(ignore_permissions=True)
    except Exception:
        try:
            frappe.log_error(
                f"AI Model Usage insert failed\n{frappe.get_traceback()}", "AI Governance"
            )
        except Exception:
            pass
