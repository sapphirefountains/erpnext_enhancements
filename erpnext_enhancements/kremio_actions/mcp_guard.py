# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Kremio Connect's MCP server stays off on this site (v1.914.0).

The operations manager's standing rule: Frappe Assistant Core (FAC) is this site's MCP server, and
every change an assistant makes through it waits for approval as an AI Pending Action. Kremio
Connect ships an MCP server of its own (``/api/method/kremio_connect.mcp.handle``), and an
assistant connected to it would act without that approval. So it stays off here.

Kremio Connect is installed on the TEST site (0.14.0, 2026-12-15) and not yet on production. Both
halves below are inert on a site without it, and live from the moment it is installed. Nothing here
imports ``kremio_connect``.

**1. The settings refusal** (:func:`refuse_mcp_settings`, ``doc_events["Kremio Settings"]`` on
``before_validate`` and ``validate``). A save of Kremio Settings that sets any of
:data:`MCP_FIELDS` to 1 is refused with a message that says why and names the site-config key that
lifts it. Frappe looks a doc_event up by the saving document's DocType (``doc_events.get(self.doctype, {})``,
``frappe/model/document.py`` at v16.63.2), so on a site without the DocType the entry is never
consulted and this module is never imported for it.

*Install and migrate store the switches off instead of refusing.* ``enable_mcp`` defaults to
**1**, and Kremio Settings is saved with its defaults during ``bench install-app`` and on every
migrate that adds a field (Kremio's ``install.ensure_settings``). A refusal there would abort the
install and, on a later migrate, the deploy. So while ``frappe.flags.in_install``, ``in_migrate``
or ``in_patch`` is set, the switches that are on are set to 0 on the document being saved and the
save goes on.

*Why ``before_validate`` too (v1.920.3).* The first save on install is frappe's, not Kremio's.
frappe v16.63.2 ``installer.install_app`` calls ``add_to_installed_apps``, which during an install
runs ``post_install`` → ``init_singles`` **before** the app's ``after_install``. ``init_singles``
saves ``frappe.new_doc()`` (every JSON default) for each Single with no ``tabSingles`` rows, with
``flags.ignore_validate``. ``Document.run_before_save_methods`` runs ``before_validate`` and then
returns on ``ignore_validate``, so a ``validate`` hook never sees that save. On TEST on 2026-12-15,
with only ``validate`` hooked, the install stored ``enable_mcp`` 1. Kremio's own "off beside Frappe
Assistant Core" rule never ran either, because by ``after_install`` every field was stored. The
request guard below held, and the switch was set to 0 by hand. Hooked on both events, the handler
runs twice on an ordinary save: the first call refuses, or zeroes during setup, and the second
finds nothing on. So the first stored value of ``enable_mcp`` on a site is 0.

**2. The request guard** (:func:`refuse_mcp_requests`, ``before_request``). A save is not the
only way to a stored 1: ``frappe.db.set_single_value`` skips validate, and Kremio reads a switch
that has no ``tabSingles`` row as **on** (``kremio_connect/settings.is_channel_enabled``). So any
request that would run a whitelisted function under ``kremio_connect.mcp`` gets a 404 before
Frappe dispatches it, whatever the settings say. The package holds two:
``endpoint.handle`` (the MCP endpoint, also importable as ``kremio_connect.mcp.handle``) and
``oauth_compat.register_client``. It judges:

* the path, for ``/api/method/<m>``, ``/api/v1/method/<m>`` and ``/api/v2/method/<m>``, and
  every segment after ``method``, which covers v1's ``<m>/anything`` (v1 keeps only the part
  before the first slash) and v2's ``/method/<doctype>/<m>``;
* the form values Frappe resolves as a dotted function name: ``cmd`` (from the query string, a
  form body or a JSON body; Frappe v16 dispatches it before it looks at the path, on any path)
  and ``query`` (``frappe.desk.search.search_link`` and ``search_widget`` call a whitelisted
  "custom query" by that name).

A dotted name matches when, after percent-decoding, NFKC normalisation, case-folding and dropping
empty or blank parts, its first two parts are ``kremio_connect`` and ``mcp``. So
``kremio_connect.mcpx`` passes and ``kremio_connect.mcp.handle`` does not. Most of those
spellings would not resolve in Frappe anyway; matching them costs nothing and fails closed.

Every other request returns after a string test and never raises. A matching request is refused
with a JSON 404 through a raised werkzeug ``HTTPException``, which frappe v16's ``application``
turns into the response as it is (``app.py``, ``e.get_response``), the same shape as
``oauth_registration.guard_registration``. It does not depend on Kremio being installed: on a site
without it such a request already failed (``AppNotInstalledError``), and now it is a 404.

*Deliberately not refused:* ``frappe.integrations.oauth2.register_client``, which Kremio's
``override_whitelisted_methods`` points at ``oauth_compat.register_client``. That is OAuth client
registration, not the MCP server; refusing it would take frappe's registration endpoint away once
Kremio is installed. ``oauth_registration.guard_registration`` still judges it.

**Kill switch.** Site config ``allow_kremio_mcp`` (read with ``frappe.conf.get``), when truthy,
lifts both halves, for a deliberate future change. The strings ``"0"``, ``"false"``, ``"no"``,
``"off"`` and an empty string count as off, because ``bench set-config`` without ``-p`` stores
the value as a string and a stored ``"0"`` must not turn the guard off. If the key cannot be read
on a matching request, the request is refused.
"""

import unicodedata
from urllib.parse import unquote

import frappe

#: Site config key that lifts both refusals when truthy.
KILL_SWITCH_KEY = "allow_kremio_mcp"

SETTINGS_DOCTYPE = "Kremio Settings"

#: Kremio Settings' MCP switches, with their labels, as at kremio-connect 924e14e (v0.12.0).
MCP_FIELDS = {
	"enable_mcp": "Enable MCP Endpoint",
	"mcp_allow_commit": "Allow Commit Tools over MCP",
	"mcp_allow_admin_tools": "Allow System Manager Tools over MCP",
	"mcp_allow_method_tools": "Allow Method Tools over MCP",
}

#: The package whose whitelisted functions no request may reach.
PACKAGE = ("kremio_connect", "mcp")

#: Form values Frappe resolves as a dotted function name.
METHOD_KEYS = ("cmd", "query")

#: Flags under which a save is part of an install, a migrate or a patch.
SETUP_FLAGS = ("in_install", "in_migrate", "in_patch")

_OFF_STRINGS = frozenset(("", "0", "false", "no", "off", "none", "null"))


# ---------------------------------------------------------------- the kill switch


def _truthy(value):
	if isinstance(value, str):
		return value.strip().casefold() not in _OFF_STRINGS
	return bool(value)


def mcp_allowed():
	"""True when site config ``allow_kremio_mcp`` is truthy."""
	return _truthy(frappe.conf.get(KILL_SWITCH_KEY))


# ---------------------------------------------------------------- which requests


def names_kremio_mcp(dotted):
	"""True when a dotted name points into ``kremio_connect.mcp``."""
	if not isinstance(dotted, str) or not dotted:
		return False
	text = unicodedata.normalize("NFKC", unquote(dotted)).casefold()
	# v1 keeps only the part before the first slash; checking that part is enough.
	text = text.split("/", 1)[0]
	parts = [part.strip() for part in text.split(".") if part.strip()]
	return tuple(parts[: len(PACKAGE)]) == PACKAGE


def is_kremio_mcp_path(path):
	"""True for a method-call path (``/api/[v1/|v2/]method/...``) naming ``kremio_connect.mcp``."""
	if not isinstance(path, str) or "/" not in path:
		return False
	segments = [s for s in unquote(path).split("/") if s.strip()]
	if len(segments) < 3 or segments[0].strip().casefold() != "api":
		return False
	rest = segments[1:]
	if rest[0].strip().casefold() in ("v1", "v2"):
		rest = rest[1:]
	if not rest or rest[0].strip().casefold() != "method":
		return False
	return any(names_kremio_mcp(segment) for segment in rest[1:])


def _is_kremio_mcp_request():
	request = getattr(frappe.local, "request", None)
	if request is None:
		return False
	if is_kremio_mcp_path(getattr(request, "path", None)):
		return True
	form_dict = getattr(frappe.local, "form_dict", None) or {}
	return any(names_kremio_mcp(form_dict.get(key)) for key in METHOD_KEYS)


# ---------------------------------------------------------------- the request guard


def refusal_exception():
	"""A werkzeug ``NotFound`` carrying the JSON 404 frappe will send as it is."""
	import json

	from werkzeug.exceptions import NotFound
	from werkzeug.wrappers import Response

	response = Response(
		json.dumps({"exc_type": "DoesNotExistError", "message": "Not found"}),
		status=404,
		mimetype="application/json",
	)
	return NotFound(response=response)


def refuse_mcp_requests():
	"""``before_request``: a 404 for any request that would run a function under ``kremio_connect.mcp``.

	Every other request returns after a string test and never raises.
	"""
	try:
		if not _is_kremio_mcp_request():
			return
	except Exception:
		return
	try:
		if mcp_allowed():
			return
	except Exception:
		pass  # fail closed: refuse below
	try:
		exc = refusal_exception()
	except Exception:
		exc = frappe.DoesNotExistError("Not found")
	raise exc


# ---------------------------------------------------------------- the settings refusal


def _on(value):
	if value is None or value == "":
		return False
	try:
		return int(float(value)) != 0
	except (TypeError, ValueError):
		return _truthy(value)


def _in_setup():
	flags = getattr(frappe, "flags", None) or {}
	return any(flags.get(name) for name in SETUP_FLAGS)


def refusal_message(fields):
	labels = ", ".join(f"{MCP_FIELDS[f]} ({f})" for f in fields)
	return (
		"Kremio's MCP server stays off on this site. Frappe Assistant Core is this site's MCP "
		"server, and every change an assistant makes through it waits for approval as an AI "
		"Pending Action; an assistant connected to Kremio's MCP would act without that approval. "
		f"Untick {labels} and save again. To turn it on deliberately, a System Manager first sets "
		f"the site config key {KILL_SWITCH_KEY} to 1 "
		f"(bench --site <site> set-config -p {KILL_SWITCH_KEY} 1)."
	)


def refuse_mcp_settings(doc, method=None):
	"""``doc_events["Kremio Settings"]``, on ``before_validate`` and ``validate``: refuse a save that
	turns an MCP switch on.

	During an install, a migrate or a patch the switches are stored off instead (see the module
	docstring). ``before_validate`` is the event that also runs under ``ignore_validate``, which is
	how frappe's ``init_singles`` saves the settings on install. The kill switch lifts it.
	"""
	if mcp_allowed():
		return
	switched_on = [field for field in MCP_FIELDS if _on(doc.get(field))]
	if not switched_on:
		return
	if _in_setup():
		for field in switched_on:
			doc.set(field, 0)
		print(
			f"Kremio Settings: stored {', '.join(switched_on)} off; Kremio's MCP stays off on this "
			f"site ({KILL_SWITCH_KEY} is not set)."
		)
		return
	frappe.throw(refusal_message(switched_on), title="Kremio MCP stays off")
