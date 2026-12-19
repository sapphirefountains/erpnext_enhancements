"""
Server-side proxy between the embedded ERPNext Triton widget and the Triton API.

The browser widget only ever calls these whitelisted methods on its own origin,
so there is no CORS to open and no Triton credential in the browser. This module:

  1. Mints a short-lived, per-user Triton JWT by exchanging the logged-in
     ERPNext user's email at Triton's identity bridge, authenticating with the
     shared Gateway Secret (held only here, server-side). Tokens are cached per
     user until shortly before they expire.
  2. Forwards chat/session calls to Triton with that per-user token, so every
     conversation is attributed to the right person and reuses the same Triton
     ChatSession store as the Triton web app (shared history).
  3. Relays Triton's Server-Sent Events stream back to the browser via a
     streaming werkzeug Response, so the live token-by-token UX is preserved --
     passing every complete frame through the URL boundary below on the way.

Configuration lives in the "Triton Settings" single DocType.

URL-VALUED FIELDS ARE SCRUBBED HERE, WHICH IS THE ONLY PLACE THAT CAN
----------------------------------------------------------------------
Everything this module returns is authored by a model or by a tool, and several
of those values land in an `href`: `sources[].url` and `citations[].url` on the
stream, `ui_metadata.sources[].url` on the `done` frame, and all of it again
from `get_messages` when a chat is reopened.

The widget has checked those with `isSafeUrl` since v1.282.3, and that check
stays -- but it is a *rendering* decision, not a boundary: it protects the one
DOM that calls it and nothing else. This proxy is the single point every
consumer shares, so the refusal belongs here and the client's copy becomes
defence in depth.

The rule is `erpnext_enhancements.utils.url_safety.is_safe_url`, which is
deliberately STRICTER than the browser rather than equivalent to it -- see that
module for why equivalence is not reachable in Python, and why trying produced a
check that failed open on the exact input the original fix existed to close.
"""
from __future__ import annotations

import json
import re

import frappe
import requests
from frappe import _
from frappe.utils import cint
from werkzeug.wrappers import Response

from erpnext_enhancements.utils.sse_filter import filter_sse_stream, iter_sse_events, scrub_sse_frame
from erpnext_enhancements.utils.user_rate_limit import user_rate_limit
from erpnext_enhancements.utils.url_safety import scrub_urls

# Re-mint a little before the token actually expires so an in-flight request
# never races the expiry.
_TOKEN_REFRESH_MARGIN_SEC = 120

# Default model new chats open with when nothing is configured.
#
# Empty means Auto, and Auto stays the default on purpose rather than a pinned
# id. Three reasons, in order of weight:
#
#   1. It is the one value that cannot go stale. Google retires models on its
#      own schedule and Triton's catalog follows; a pinned id here is wrong
#      again at the next retirement, and Auto never is.
#   2. It already resolves to the model Triton's owner chose as the default. An
#      Auto turn is answered by Triton's default chat model (`gemini-4-neon` at
#      medium reasoning since Triton 0.93.0, `gemini-4-argon` from 0.83.0;
#      `DEFAULT_CHAT_MODEL_ID` in its `core/model_catalog.py`), with a trivial
#      one-line lookup still going to the lite tier. Pinning that same id here
#      would buy nothing, and Auto followed the move to Neon with no change here.
#   3. Pinning costs something. An explicit model on a request is what moves a
#      Triton turn off its deployed agent and onto the in-process path, so a
#      pinned default would do that to every turn of every user.
_DEFAULT_MODEL = ""

# The fallback model list: what the widget's picker offers when the live list
# cannot be fetched from Triton (`list_models` below), and what it paints first
# on every page load before that fetch returns.
#
# These are the Gemini ids of Triton's catalog, in the catalog's order. The
# truth lives in the Triton repository, `backend/app/core/model_catalog.py`
# (`MODELS`, the Google provider) -- which is exactly what
# `GET /api/v1/assistant/models` returns. This copy is only as good as the day
# it was made (2026-11-23, Triton 0.93.0), so
# `tests/test_triton_widget_defaults.py` holds a pinned copy of the catalog
# and fails the build when an id here is not in it.
#
# It went stale once already. Until v1.801.1 it offered `gemini-3.1-pro-preview`
# as "Pro", an id Triton dropped in 0.83.0 (2026-11-11) along with
# `gemini-3.5-flash`, and it had no entry for the model Triton now answers with.
#
# Triton 0.93.0 made Gemini 4 Neon the default, kept Argon as its 12-month
# fallback, and added Gemini 4 Hydrogen as a pick. Offering Neon or Hydrogen
# to a Triton older than 0.93.0 is harmless: Triton reads a Gemini id it does
# not list as Auto rather than refusing the turn.
#
# Reordered 2026-12-17 to follow the Triton change that makes Hydrogen its fast
# tier's default with 3.8 Flash behind it (branch claude/fast-tier-hydrogen).
# Before that change lands the live list still has 3.8 Flash first; the picker
# reorders once the fetch returns, and nothing else depends on the order.
TRITON_FALLBACK_MODEL_IDS = (
    "gemini-4-neon",
    "gemini-4-argon",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
)


def _pretty_model_label(model_id: str) -> str:
    """Turn a raw model id into a short picker label.

    "gemini-4-neon" -> "4 Neon", "gemini-3.8-flash" -> "3.8 Flash",
    "gemini-3.5-flash-lite" -> "3.5 Flash Lite".

    The ONE labeling rule for this widget: the live list and the fallback list
    both go through it (`_models_from_ids`), so a label cannot change under the
    user when the live list replaces the fallback a moment after the panel
    paints.

    Version first, then the tier, because that is how the Triton site names the
    same models (its catalog's `short_label`: "4 Argon", "3.8 Flash",
    "3.5 Flash Lite"). Until v1.802.2 this put the tier first ("Argon 4"), so
    one model had two names depending on where it was picked. The site's label
    is served only by `/assistant/models/catalog`, which this widget does not
    read; `tests/test_triton_widget_defaults.py` holds the catalog's labels and
    fails when this rule and they disagree.
    """
    s = (model_id or "").replace("gemini-", "")
    parts = [p for p in s.split("-") if p]
    if not parts:
        return model_id or "Model"
    version = parts[0]
    tier_words = [w for w in parts[1:] if w.lower() != "preview"]
    tier = " ".join(w.capitalize() for w in tier_words)
    return f"{version} {tier}".strip() if tier else version


def _models_from_ids(ids) -> list:
    """Build the widget's {value,label} option list, with Auto first.

    Anything that is not a list of strings yields Auto alone. A dict in
    particular must not be iterated: its keys are strings, and an error body
    that came back with a 200 would otherwise be offered as models.
    """
    models = [{"value": "", "label": "Auto"}]
    if not isinstance(ids, (list, tuple)):
        return models
    for mid in ids:
        if isinstance(mid, str) and mid:
            models.append({"value": mid, "label": _pretty_model_label(mid)})
    return models


# The fallback as the picker takes it. Built by the same function as the live
# list, never written out by hand: hand-written labels ("Flash", "Pro", "Lite")
# are what this list carried before, and they disagreed with the live labels
# ("Flash 3.8" then, "3.8 Flash" now) the widget swapped in a moment later.
TRITON_MODELS = _models_from_ids(TRITON_FALLBACK_MODEL_IDS)


# ---------------------------------------------------------------------------
# Settings + auth
# ---------------------------------------------------------------------------
def get_settings() -> dict:
    """Resolved config as a plain dict.

    The Triton *connection* (Gateway URL + Admin Webhook Secret) is owned by the
    shared "Triton Settings" single DocType (from the erpnext_enhancements app,
    also used by the telephony gateway) — we reuse it so the secret lives in one
    place. Widget *behavior* lives in our own "Triton Assistant Settings".
    """
    behavior = frappe.get_cached_doc("Triton Assistant Settings")

    base_url, secret = "", None
    try:
        conn = frappe.get_cached_doc("Triton Settings")
        base_url = (conn.get("gateway_url") or "").strip().rstrip("/")
        secret = conn.get_password("admin_webhook_secret") if conn.get("admin_webhook_secret") else None
    except Exception:
        # erpnext_enhancements / Triton Settings not present — assistant stays off.
        pass

    return {
        "enabled": bool(behavior.enabled),
        "base_url": base_url,
        "gateway_secret": secret,
        # Auto unless this widget is deliberately pinned.
        #
        # `Triton Settings.chat_model_id` used to sit in this chain, which made
        # Auto impossible to reach: it is set on every real site, and an empty
        # `default_model` — which is exactly how Auto is spelled — is falsy, so
        # it fell straight through to the pinned id. `chat_model_id` still
        # serves `get_gateway_config()`; it just no longer decides what the
        # widget's picker opens on.
        "default_model": (behavior.default_model or _DEFAULT_MODEL),
        "timeout": int(behavior.request_timeout or 120),
        "enable_page_context": bool(behavior.enable_page_context),
        "enable_write_actions": bool(behavior.enable_write_actions),
        "debug": bool(behavior.debug_logging),
        "restrict_to_whitelist": bool(behavior.restrict_to_whitelist),
        # Attachments (v1.375.0). Read RAW here and defaulted at the point of use, not with
        # an `or` chain: `enable_attachments` is a Check whose declared default is 1, and a
        # deliberate 0 must survive -- `cint(x or 1)` is the exact bug
        # test_triton_widget_defaults.py exists to catch on `default_model`. The two Int
        # dials get their "0 means unset" treatment in `triton_attachments`, which is the
        # module that has to answer with a real ceiling.
        #
        # NOTE ON THE FIRST DEPLOY: a `default` on a NEW field of a Single never reaches the
        # row that already exists, so on every live site these read None until
        # `backfill_triton_assistant_settings_defaults` runs. `bool(None)` is False, so
        # attachments ship OFF and come on when the patch lands in the same migrate. That
        # direction is deliberate -- fail closed, then switch on.
        "attachments_enabled": bool(behavior.get("enable_attachments")),
        "max_upload_mb": cint(behavior.get("triton_max_upload_mb")),
        "attachment_retention_days": cint(behavior.get("triton_attachment_retention_days")),
        # Browser-visible by design, and both are Data rather than Password: a Password field
        # on a Single is stored in `tabSingles` as `"*" * len(value)` (`_save_passwords` runs
        # before `update_single`), so `get_single_value` would hand the widget a string of
        # asterisks and the picker would fail with no error. Restrict the API key by HTTP
        # referrer in the Google console -- that is the control, and it lives outside any
        # deploy.
        "drive_picker_api_key": (behavior.get("triton_drive_picker_api_key") or "").strip(),
        "drive_picker_client_id": (behavior.get("triton_drive_picker_client_id") or "").strip(),
        # The GCP project NUMBER, passed to the Picker as setAppId. Not cosmetic: a
        # `drive.file` grant only attaches to the picked file when the picker names the same
        # project the OAuth client lives in, so a missing app id makes the pick *appear* to
        # succeed and Triton's later download 404. Kept as Data, not Int -- it is an
        # identifier that happens to be digits, and Int would drop a leading zero.
        "drive_picker_app_id": (behavior.get("triton_drive_picker_app_id") or "").strip(),
        # Set of User names (emails) explicitly allowed when the whitelist is on.
        "allowed_users": {
            (row.user or "").strip()
            for row in (behavior.allowed_users or [])
            if (row.user or "").strip()
        },
    }


def user_has_widget_access(settings: dict | None = None) -> bool:
    """Whether the current user may see/use the Triton widget.

    Independent of the master ``enabled`` switch. Only a System User qualifies
    (a Website User never does). When the whitelist is off, every System User is
    allowed. When it is on, only the Administrator and the users listed in
    "Allowed Users" are allowed — this is the gate used to roll the assistant
    out to trusted testers before releasing it to everyone.
    """
    if settings is None:
        settings = get_settings()
    user = frappe.session.user
    if not user or user == "Guest":
        return False
    if frappe.get_cached_value("User", user, "user_type") != "System User":
        return False
    if not settings.get("restrict_to_whitelist"):
        return True
    if user == "Administrator":
        return True
    return user in settings.get("allowed_users", set())


def _user_email() -> str:
    user = frappe.session.user
    return frappe.db.get_value("User", user, "email") or user


def mint_user_token(force_refresh: bool = False) -> str:
    """Return a Triton JWT for the current ERPNext user, cached per user."""
    user = frappe.session.user
    if user in ("Guest", None):
        frappe.throw(_("You must be logged in to use Triton."), frappe.PermissionError)

    # Whitelist gate (server-side enforcement). Every Triton API call mints a
    # token through here, so a non-whitelisted user cannot reach Triton even by
    # calling the whitelisted methods directly.
    if not user_has_widget_access():
        frappe.throw(_("You do not have access to the Triton assistant."), frappe.PermissionError)

    cache_key = f"triton_user_token::{user}"
    if not force_refresh:
        cached = frappe.cache().get_value(cache_key)
        if cached:
            return cached

    settings = get_settings()
    if not settings["base_url"]:
        frappe.throw(_("Gateway URL is not set in Triton Settings."))
    if not settings["gateway_secret"]:
        frappe.throw(_("Admin Webhook Secret is not set in Triton Settings."))

    try:
        resp = requests.post(
            f"{settings['base_url']}/api/v1/auth/erpnext-bridge/token",
            json={"email": _user_email(), "full_name": frappe.utils.get_fullname(user)},
            headers={"Authorization": f"Bearer {settings['gateway_secret']}"},
            timeout=15,
        )
    except Exception as e:
        frappe.throw(_("Could not reach Triton: {0}").format(e))

    if resp.status_code != 200:
        if settings["debug"]:
            frappe.log_error(
                title="Triton Chat", message=f"Bridge token failed: {resp.status_code} {resp.text[:500]}"
            )
        frappe.throw(_("Triton authentication failed ({0}).").format(resp.status_code))

    data = resp.json()
    token = data["access_token"]
    ttl = int(data.get("expires_in", 1800))
    frappe.cache().set_value(cache_key, token, expires_in_sec=max(ttl - _TOKEN_REFRESH_MARGIN_SEC, 60))
    return token


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {mint_user_token()}"}


class TritonHTTPError(Exception):
    """Triton answered with an HTTP error status (v1.937.0).

    Raised by :func:`call_triton` and :func:`stream_events` for a caller that acts on the status:
    the Kremio app's chat (``kremio_actions/assistant.py``) tells "that conversation is gone"
    (404) from "already decided" (400) from "approve this in Triton itself" (403). The widget's
    endpoints go through :func:`_request`, which turns it into the message they always showed.
    ``detail`` is Triton's own ``detail`` string when it sent one; ``body`` is the start of the
    response, for the debug log only.
    """

    def __init__(self, status_code: int, detail: str | None = None, body: str = ""):
        super().__init__(f"Triton returned {status_code}.")
        self.status_code = status_code
        self.detail = detail
        self.body = body


def _http_error(resp) -> TritonHTTPError:
    detail = None
    try:
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("detail"), str):
            detail = data["detail"]
    except Exception:
        pass
    return TritonHTTPError(resp.status_code, detail, (resp.text or "")[:500])


def call_triton(method: str, path: str, payload: dict | None = None):
    """Make an authed JSON call to Triton, retrying once on 401 (stale token).

    Returns the response's JSON, URL values scrubbed, or ``{}`` for an empty body. An HTTP error
    raises :class:`TritonHTTPError`; a disabled assistant, a missing setting, a refused token or
    an unreachable Triton raise as :func:`_request` always has (``frappe.throw``).
    """
    settings = get_settings()
    if not settings["enabled"]:
        frappe.throw(_("Triton Assistant is disabled."))
    url = f"{settings['base_url']}{path}"

    for attempt in range(2):
        headers = _auth_headers()
        headers["Content-Type"] = "application/json"
        try:
            resp = requests.request(method, url, json=payload, headers=headers, timeout=settings["timeout"])
        except Exception as e:
            frappe.throw(_("Could not reach Triton: {0}").format(e))

        if resp.status_code == 401 and attempt == 0:
            mint_user_token(force_refresh=True)
            continue

        if resp.status_code >= 400:
            raise _http_error(resp)

        if not resp.content:
            return {}

        # Scrubbed HERE rather than in each caller, because the callers are the part that
        # changes. `get_messages` replays the entire stream surface -- citations, sources and
        # ui_metadata -- every time a chat is reopened, so a boundary that covered only
        # `stream_query` would be bypassed by closing the widget and opening it again. Doing it
        # at the single seam every non-streaming Triton response passes through also means the
        # next endpoint someone adds is covered on the day it is written rather than the day
        # somebody remembers.
        #
        # `scrub_urls` walks by key name and touches nothing else, so a payload with no
        # URL-valued field comes back identical.
        scrubbed, _blanked = scrub_urls(resp.json())
        return scrubbed


def _request(method: str, path: str, payload: dict | None = None):
    """Make an authed JSON call to Triton, retrying once on 401 (stale token).

    :func:`call_triton`, with an HTTP error turned into the message the widget has always shown.
    """
    try:
        return call_triton(method, path, payload)
    except TritonHTTPError as e:
        if get_settings()["debug"]:
            frappe.log_error(title="Triton Chat", message=f"{method} {path} -> {e.status_code}: {e.body}")
        frappe.throw(_("Triton error ({0}).").format(e.status_code))


# ---------------------------------------------------------------------------
# Context preamble
# ---------------------------------------------------------------------------
def _build_prompt(prompt: str | None, context: str | None, session_id=None) -> str:
    """Prepend a compact ERPNext-context preamble describing what the user has
    pinned. We send *references* only — Triton fetches live data itself via its
    ERPNext tools — except for unsaved edits, which we pass inline so Triton
    sees what the user is changing right now.

    Attachments ride in on this same `context` string as `{"type": "file"}` refs, which is
    why nothing changed in `stream_query`'s signature or in the widget's six-field POST
    body: Frappe filters unknown POST keys against the Python signature and drops them
    silently, so a new `attachments` field would have looked correct on the client and
    arrived nowhere. `session_id` is new and optional — it is only used to stamp which
    Triton conversation consumed an attachment.
    """
    prompt = prompt or ""
    if not context:
        return prompt

    try:
        refs = json.loads(context)
    except Exception:
        return prompt
    if not refs:
        return prompt

    # Attachments get their own block, resolved against the database rather than read off
    # the wire — a `file` ref carries a name and nothing else, and everything the model is
    # told about it is looked up here under the caller's own ownership filter. Deferred
    # import because `triton_attachments` imports this module at its top.
    from erpnext_enhancements import triton_attachments

    attachments = triton_attachments.describe_attachments_for_prompt(refs, session_id)

    lines = []
    for ref in refs:
        # A non-dict entry used to reach `.get` and raise AttributeError out of a whitelisted
        # method. Skipped now: the widget cannot produce one, but this string is client-
        # supplied and a 500 is a poor answer to malformed JSON.
        if not isinstance(ref, dict):
            continue
        rtype = ref.get("type")
        if rtype == "file":
            # Handled above. Without this the `else` branch below would render an attachment
            # as a nonsense page line — "- quote.pdf ()" — on every turn.
            continue
        if rtype == "document":
            line = f"- Document: {ref.get('doctype')} / {ref.get('name')}"
            dirty = ref.get("dirty_fields")
            if dirty:
                line += f" (UNSAVED edits in progress: {json.dumps(dirty, default=str)})"
            lines.append(line)
        elif rtype == "list":
            filt = ref.get("filters")
            extra = f" filtered by {json.dumps(filt)}" if filt else ""
            lines.append(f"- List view: {ref.get('doctype')}{extra}")
        elif rtype == "report":
            filt = ref.get("filters")
            extra = f" with filters {json.dumps(filt)}" if filt else ""
            lines.append(f"- Report: {ref.get('report_name') or ref.get('name')}{extra}")
        else:
            lines.append(f"- {ref.get('title') or ref.get('name') or 'page'} ({ref.get('route') or ''})")

    if not lines:
        # Attachments only, no pinned page. The page-context preamble must not appear with
        # an empty list under it.
        return attachments + prompt

    # UNCHANGED, byte for byte. Every turn without an attachment produces exactly the string
    # it produced before this feature existed, because `attachments` is "" in that case.
    preamble = (
        "[ERPNEXT PAGE CONTEXT] The user is currently viewing the following in "
        "ERPNext. Use your ERPNext tools to fetch live details as needed when "
        "they are relevant to the question; do not assume values you have not "
        "fetched:\n" + "\n".join(lines) + "\n\n"
    )
    # Attachments last, closest to the question: it is the block the model most needs to act
    # on before answering, and recency is the cheapest way to say so.
    return preamble + attachments + prompt


# ---------------------------------------------------------------------------
# Whitelisted API (called by the widget)
# ---------------------------------------------------------------------------
@frappe.whitelist()
def get_config() -> dict:
    """Browser-safe config for the widget. Never returns the gateway secret."""
    try:
        s = get_settings()
    except Exception:
        return {"enabled": False}
    # The widget only builds when `enabled` is truthy, so fold the per-user
    # whitelist gate into it: a non-whitelisted user gets enabled=False and
    # never sees the floating button.
    #
    # The gate is computed ONCE into a local from here on, because it now decides more than
    # one key. Every other key in this dict is returned unconditionally to any logged-in
    # non-Guest user, whitelisted or not -- which was harmless while they were all booleans
    # and a model list, and stops being harmless the moment a browser credential is in the
    # dict. Anything that costs something to hand out goes inside the `if allowed` below.
    allowed = s["enabled"] and user_has_widget_access(s)
    cfg = {
        "enabled": allowed,
        "enable_page_context": s["enable_page_context"],
        "enable_write_actions": s["enable_write_actions"],
        "default_model": s["default_model"],
        # Fallback model list for instant first paint; the widget refreshes this
        # from Triton's live model endpoint via list_models() once it loads.
        "models": TRITON_MODELS,
        "user": frappe.session.user,
        "full_name": frappe.utils.get_fullname(frappe.session.user),
    }

    if allowed and s.get("attachments_enabled"):
        # Deferred import: triton_attachments imports this module at its top.
        from erpnext_enhancements import triton_attachments

        # The EFFECTIVE ceiling, not the raw setting. The widget uses it to refuse an
        # oversized file before spending the upload, and a raw 0 (which is what an
        # un-backfilled Single field reads) would refuse everything.
        cfg["attachments"] = {
            "enabled": True,
            "max_upload_bytes": triton_attachments.effective_max_upload_bytes(s),
            "max_pending": triton_attachments.MAX_PENDING_PER_USER,
            "max_per_turn": triton_attachments.MAX_ATTACHMENTS_PER_TURN,
            "allowed_extensions": sorted(triton_attachments.ALLOWED_EXTENSIONS),
        }
        # Only when BOTH are configured: a picker with one half of its credentials opens and
        # then fails inside Google's iframe, which is indistinguishable from a broken
        # feature. Absent means the widget shows no Drive button at all.
        if (
            s.get("drive_picker_api_key")
            and s.get("drive_picker_client_id")
            and s.get("drive_picker_app_id")
        ):
            cfg["attachments"]["drive_picker"] = {
                "api_key": s["drive_picker_api_key"],
                "client_id": s["drive_picker_client_id"],
                "app_id": s["drive_picker_app_id"],
            }

    return cfg


@frappe.whitelist(methods=["POST"])
def start_session(
    title: str | None = None,
    model: str | None = None,
    persona_key: str | None = None,
) -> dict:
    """Create a new Triton chat session for the current user.

    An empty `persona_key` means the plain Triton voice; omitting it entirely
    lets Triton fall back to the user's account-level default persona.
    """
    settings = get_settings()
    payload = {
        "title": title or "ERPNext Chat",
        # Either an id Triton lists right now, or Auto -- see the helper.
        "model_name": _listed_model_or_auto(model or settings["default_model"], settings),
    }
    if persona_key is not None:
        payload["persona_key"] = persona_key
    return _request("POST", "/api/v1/assistant/sessions", payload)


def _listed_model_or_auto(model_id: str | None, settings: dict | None = None) -> str:
    """`model_id` when Triton offers it right now, otherwise "" (Auto).

    This is what makes a stale *Default Model* harmless. That field is free text
    on a Single, and an id typed there outlives the model it names. Before this
    check the stored id went to Triton on every new chat -- by two routes, since
    the widget's `ensureSession` falls back to `config.default_model` whenever
    the picker sits on Auto, and `start_session` does the same -- and Triton
    answered in one of two ways (its `schemas/chat.py::_known_model_or_auto`):

      * a `gemini-*` id it no longer lists: read as Auto, with a warning in
        Triton's log for every new chat;
      * any other id it does not list (a typo, an id from another family): a
        422, which `_request` turns into "Triton error (422)". No session, so no
        new chat for anyone whose picker is on Auto, until somebody corrects a
        settings field that gives no hint it is the cause.

    "Offered right now" is `list_models()`: Triton's live list, cached five
    minutes, or the fallback when Triton cannot be reached. Measuring against
    the live list rather than the fallback means a model Triton adds tomorrow
    can be pinned the day it appears, without a release of this app.

    One consequence to know about. The live list is Gemini-only (Triton keeps
    Claude out of `/assistant/models`), so a Claude id in *Default Model* is
    Auto here as well. That changes what is stored on the Triton session and
    not what answers: the picker never offered such an id, a turn from this
    widget on Auto names no model, and Triton's router ignores a session
    default that is not one of its own Auto tiers (`model_router.select_model`).

    An empty id costs nothing: no cache read and no request.
    """
    model_id = (model_id or "").strip()
    if not model_id:
        return ""
    try:
        offered = {m.get("value") for m in list_models() if isinstance(m, dict)}
    except Exception:
        # `list_models` already swallows a Triton failure; this is the cache
        # being unreachable. The fallback is still a better judge than none.
        offered = {m["value"] for m in TRITON_MODELS}
    if model_id in offered:
        return model_id
    if (settings or {}).get("debug"):
        frappe.log_error(
            title="Triton Chat",
            message=f"Model {model_id!r} is not one Triton lists; the chat was started on Auto.",
        )
    return ""


@frappe.whitelist()
def list_sessions() -> list:
    """Return the current user's Triton chat sessions (history list)."""
    return _request("GET", "/api/v1/assistant/sessions")


@frappe.whitelist()
def list_models() -> list:
    """Live model choices for the widget picker, sourced from Triton so the
    list reflects backend changes globally without manual upkeep here.

    Cached briefly (per-site) to avoid hitting Triton on every page load; falls
    back to the curated TRITON_MODELS when Triton is unreachable. The two lists
    are built by the same `_models_from_ids`, defined beside the fallback ids at
    the top of this module.
    """
    cache = frappe.cache()
    ckey = "triton_models_list"
    cached = cache.get_value(ckey)
    if cached:
        return cached
    try:
        ids = _request("GET", "/api/v1/assistant/models")
        models = _models_from_ids(ids)
    except Exception:
        models = None
    if not models or len(models) <= 1:
        # Triton unreachable or returned nothing usable — use the curated list.
        return TRITON_MODELS
    cache.set_value(ckey, models, expires_in_sec=300)
    return models


# ---------------------------------------------------------------------------
# Personas
# ---------------------------------------------------------------------------
# Personas live in Triton, keyed on the Triton user the identity bridge resolves
# this ERPNext user to — so a persona created here shows up in the Triton web app
# and vice versa. Nothing about a persona is stored in Frappe.
def _persona_cache_key() -> str:
    """Per-USER cache key.

    Deliberately unlike `triton_models_list`, which is a single site-wide key.
    The model list is identical for everyone; a persona list is not — it holds
    the caller's own private personas. A shared key here would serve one user's
    personas to the whole site.
    """
    return f"triton_personas::{frappe.session.user}"


def _invalidate_personas() -> None:
    """Drop this user's cached persona list after any mutation.

    Without this a persona created in the widget stays invisible for up to the
    cache TTL, and a deleted one keeps appearing in the picker.
    """
    try:
        frappe.cache().delete_value(_persona_cache_key())
    except Exception:
        pass


def _custom_persona_path(persona_id) -> str:
    """Validate and build the mutation path.

    Only user-authored personas are mutable, and they are addressed by integer
    id (Triton keeps the colon-bearing key out of URLs for exactly this reason),
    so anything non-numeric is rejected rather than interpolated into a path.
    """
    try:
        pid = int(str(persona_id).strip())
    except (TypeError, ValueError):
        frappe.throw(_("Invalid persona id."))
    if pid <= 0:
        frappe.throw(_("Invalid persona id."))
    return f"/api/v1/personas/custom/{pid}"


@frappe.whitelist()
def list_personas() -> list:
    """Personas visible to the current user: Triton's built-ins, their own, and
    anything shared company-wide.

    Cached briefly per user. The TTL is short (60s, versus 300s for models)
    because a user who just created a persona in this widget must see it in the
    picker straight away. On error we return an empty list rather than a curated
    fallback — the widget then just offers "Default", which is always valid.
    """
    cache = frappe.cache()
    ckey = _persona_cache_key()
    cached = cache.get_value(ckey)
    if cached is not None:
        return cached
    try:
        personas = _request("GET", "/api/v1/personas")
    except Exception:
        return []
    if not isinstance(personas, list):
        return []
    cache.set_value(ckey, personas, expires_in_sec=60)
    return personas


@frappe.whitelist(methods=["POST"])
def create_persona(
    name: str,
    system_prompt: str,
    description: str | None = None,
    emoji: str | None = None,
    visibility: str | None = None,
) -> dict:
    """Create a persona owned by the current user."""
    result = _request("POST", "/api/v1/personas", {
        "name": name,
        "system_prompt": system_prompt,
        "description": description or "",
        "emoji": emoji or "",
        "visibility": visibility if visibility in ("private", "company") else "private",
    })
    _invalidate_personas()
    return result


@frappe.whitelist(methods=["POST"])
def update_persona(
    persona_id: str,
    name: str | None = None,
    system_prompt: str | None = None,
    description: str | None = None,
    emoji: str | None = None,
    visibility: str | None = None,
) -> dict:
    """Update one of the current user's own personas."""
    payload = {}
    if name is not None:
        payload["name"] = name
    if system_prompt is not None:
        payload["system_prompt"] = system_prompt
    if description is not None:
        payload["description"] = description
    if emoji is not None:
        payload["emoji"] = emoji
    if visibility in ("private", "company"):
        payload["visibility"] = visibility

    result = _request("PUT", _custom_persona_path(persona_id), payload)
    _invalidate_personas()
    return result


@frappe.whitelist(methods=["POST"])
def delete_persona(persona_id: str) -> dict:
    """Delete one of the current user's own personas."""
    result = _request("DELETE", _custom_persona_path(persona_id))
    _invalidate_personas()
    return result


@frappe.whitelist(methods=["POST"])
def duplicate_persona(persona_key: str) -> dict:
    """Fork any visible persona into an editable copy owned by this user.

    This is how a built-in gets customized — built-ins themselves are frozen
    constants in Triton and cannot be edited.
    """
    result = _request("POST", "/api/v1/personas/duplicate", {"key": persona_key})
    _invalidate_personas()
    return result


@frappe.whitelist(methods=["POST"])
def set_default_persona(persona_key: str | None = None) -> dict:
    """Set the persona the current user's new chats start on (both surfaces)."""
    result = _request("PUT", "/api/v1/personas/selection", {
        "default_persona_key": (persona_key or "").strip() or None,
    })
    _invalidate_personas()
    return result


@frappe.whitelist()
@user_rate_limit(limit=30, seconds=3600)
def morning_briefing(force: int | str = 0, cached_only: int | str = 0) -> dict:
    """Proxy to Triton's Morning Briefing for the current user.

    Served from Triton's per-user/day cache (warmed by Triton's 06:30 MT
    scheduled job) when available; generates on demand otherwise unless
    cached_only is set.
    """
    path = (
        "/api/v1/assistant/morning-briefing"
        f"?force={1 if cint(force) else 0}&cached_only={1 if cint(cached_only) else 0}"
    )
    return _request("GET", path)


@frappe.whitelist()
def get_messages(session_id: str, limit: int | None = 50) -> list:
    """Return the most recent messages for a session (for reopening a chat)."""
    path = f"/api/v1/assistant/sessions/{cint(session_id)}/messages"
    if limit:
        path += f"?limit={cint(limit)}"
    return _request("GET", path)


@frappe.whitelist(methods=["POST"])
def delete_session(session_id: str) -> dict:
    """Delete a Triton chat session and its history."""
    return _request("DELETE", f"/api/v1/assistant/sessions/{cint(session_id)}")


#: A Triton pending-action id (a UUID today): letters, digits, `-` and `_`, at most 64.
_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _action_path(action_id, verb: str) -> str:
    """Validate ``action_id`` and build its confirm/cancel path.

    Anything outside ``_ACTION_ID_RE`` is refused rather than placed in the URL
    path, like ``_custom_persona_path`` does for persona ids.
    """
    aid = str(action_id or "").strip()
    if not _ACTION_ID_RE.match(aid):
        frappe.throw(_("Invalid action id."))
    return f"/api/v1/integrations/actions/{aid}/{verb}"


@frappe.whitelist(methods=["POST"])
def confirm_action(action_id: str, session_id: str | None = None) -> dict:
    """Approve a Triton-proposed write action (human-in-the-loop confirm)."""
    return _request("POST", _action_path(action_id, "confirm"), {
        "session_id": cint(session_id) or None,
    })


@frappe.whitelist(methods=["POST"])
def cancel_action(action_id: str, session_id: str | None = None) -> dict:
    """Reject a Triton-proposed write action."""
    return _request("POST", _action_path(action_id, "cancel"), {
        "session_id": cint(session_id) or None,
    })


def _stream_payload(session_id, prompt: str | None, context: str | None, hidden=0, model: str | None = None,
                    persona_key: str | None = None, use_search=0) -> dict:
    """The body of one streamed turn, shared by the widget's relay and the Kremio app's chat, so
    both ask Triton the same way. Hidden is the "please proceed" sent after an approved action."""
    payload: dict = {
        "prompt": _build_prompt(prompt, context, cint(session_id)),
        "hidden": cint(hidden) == 1,
    }
    if model:
        payload["model_name"] = model
    # Sent even when empty: "" explicitly means the plain Triton voice for this
    # turn, which Triton distinguishes from omitting the field (inherit the
    # session's sticky persona, then the account default).
    if persona_key is not None:
        payload["persona_key"] = persona_key
    # Google Search grounding for this turn. Sent only when on — Triton's
    # `ChatQuery.use_search` defaults to False, so an omitted field and an
    # explicit False are the same turn — and never on a hidden continuation
    # (the "please proceed" the widget sends after an approved action), which
    # mirrors the Triton SPA. On Triton's side a grounded turn runs in-process
    # rather than on the deployed agent, whose tool set is frozen at deploy;
    # that is Triton's routing rule, not something this relay decides.
    if cint(use_search) == 1 and cint(hidden) != 1:
        payload["use_search"] = True
    return payload


def _stream_url(base_url: str, session_id) -> str:
    return f"{base_url}/api/v1/assistant/sessions/{cint(session_id)}/query/stream"


def stream_events(session_id, prompt: str, context: str | None = None, hidden: bool = False):
    """One turn of a Triton chat, read here rather than relayed (v1.937.0).

    For a caller that is not a browser: the Kremio app's chat, whose answers are read in a
    background job (``kremio_actions/assistant.py``). Sends what :func:`stream_query` sends for
    the same turn (Auto model, the session's persona, no web search) and yields Triton's events
    one at a time as dicts, URL values scrubbed (``utils/sse_filter.iter_sse_events``).

    Runs as the session user, like every call here: the token is theirs, and
    :func:`mint_user_token` refuses anyone the widget would refuse. A 401 before anything was
    read re-mints the token and tries once more; any other error status raises
    :class:`TritonHTTPError`. A network failure raises ``requests``' own exception.
    """
    settings = get_settings()
    if not settings["enabled"]:
        frappe.throw(_("Triton Assistant is disabled."))
    payload = _stream_payload(session_id, prompt, context, hidden=1 if hidden else 0)
    url = _stream_url(settings["base_url"], session_id)

    for attempt in range(2):
        with requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {mint_user_token(force_refresh=attempt > 0)}",
                "Accept": "text/event-stream",
                "Content-Type": "application/json",
            },
            stream=True,
            timeout=(15, settings["timeout"]),
        ) as r:
            if r.status_code == 401 and attempt == 0:
                continue
            if r.status_code != 200:
                raise _http_error(r)
            yield from iter_sse_events(chunk for chunk in r.iter_content(chunk_size=None) if chunk)
            return


def _sse_error(message: str) -> bytes:
    return f"data: {json.dumps({'type': 'error', 'content': message})}\n\n".encode()


# `scrub_sse_frame` deliberately lives in utils/sse_filter.py rather than here: it is the piece
# where a mistake is SILENT (a frame rewritten when it did not need to be is a corrupted answer),
# so it is the piece that most needs to be testable with no bench and no frappe stub. This module
# imports frappe at the top and would drag that into every test of it.


@frappe.whitelist(methods=["POST"])
@user_rate_limit(limit=300, seconds=3600)
def stream_query(session_id: str, prompt: str | None = None, context: str | None = None,
                 hidden: int | str = 0, model: str | None = None,
                 persona_key: str | None = None, use_search: int | str = 0):
    """Relay Triton's SSE chat stream back to the browser.

    Returns a streaming werkzeug Response (text/event-stream). Everything the
    generator needs is captured before we hand the Response back, so the lazy
    body never touches Frappe's request/DB context after teardown.

    The argument list is a closed contract with `triton_widget.js::runStream`:
    Frappe filters unknown POST keys against this signature, so a key the widget
    sends and this function does not name is dropped silently. `use_search` is
    the widget's web-search toggle — Google Search grounding for the turn.
    """
    settings = get_settings()
    if not settings["enabled"]:
        frappe.throw(_("Triton Assistant is disabled."))

    token = mint_user_token()
    base_url = settings["base_url"]
    timeout = settings["timeout"]
    debug = settings["debug"]

    # `_build_prompt` (inside `_stream_payload`) also resolves and STAMPS any attachments this
    # turn carries, so it must run here, in the request half — before the `Response` below. The
    # generator underneath runs after Frappe's request teardown and has no site context to read
    # or write with.
    payload = _stream_payload(session_id, prompt, context, hidden, model, persona_key, use_search)

    url = _stream_url(base_url, session_id)

    def generate():
        try:
            with requests.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                },
                stream=True,
                timeout=(15, timeout),
            ) as r:
                if r.status_code != 200:
                    body = r.text[:500]
                    yield _sse_error(_("Triton returned {0}.").format(r.status_code))
                    if debug:
                        try:
                            frappe.log_error(title="Triton Chat", message=f"stream {r.status_code}: {body}")
                        except Exception:
                            pass
                    return
                # Frame-aware, not byte-for-byte: every complete frame goes through the URL
                # boundary. `filter_sse_stream` yields once per input chunk and holds nothing
                # back beyond an incomplete frame, so streaming latency is unchanged.
                yield from filter_sse_stream(
                    (chunk for chunk in r.iter_content(chunk_size=None) if chunk),
                    scrub_sse_frame,
                )
        except Exception as e:
            yield _sse_error(_("Connection error: {0}").format(e))

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
