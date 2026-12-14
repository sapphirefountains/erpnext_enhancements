# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Claude Chat Settings, read; and the settings page's **Test connection** and **Load tools** buttons.

The Single is read here and never written by code: a one-field write to a Single that was never saved
makes every other field load blank (see the repository CLAUDE.md). Every field reads safely before the
first save: ``enabled`` 0 keeps the whole module off.
"""

import frappe
from frappe import _
from frappe.utils import cint

from erpnext_enhancements.claude_chat import constants as c


def get():
	"""The settings as a plain dict, with defaults for blanks. Passwords are not included."""
	doc = frappe.get_cached_doc("Claude Chat Settings")
	return frappe._dict(
		enabled=cint(doc.get("enabled")),
		google_project_number=(doc.get("google_project_number") or "").strip(),
		audience_type=doc.get("audience_type") or c.AUDIENCE_URL,
		endpoint_url=(doc.get("endpoint_url") or "").strip(),
		allowed_domain=(doc.get("allowed_domain") or "").strip().lower().lstrip("@"),
		model=(doc.get("model") or c.DEFAULT_MODEL).strip(),
		effort=doc.get("effort") or "medium",
		max_tool_rounds=max(1, min(cint(doc.get("max_tool_rounds")) or c.DEFAULT_TOOL_ROUNDS, 30)),
		questions_per_hour=max(
			1, min(cint(doc.get("max_questions_per_hour")) or c.DEFAULT_QUESTIONS_PER_HOUR, 500)
		),
		retention_days=max(7, min(cint(doc.get("retention_days")) or c.DEFAULT_RETENTION_DAYS, 3650)),
		allow_changes=cint(doc.get("allow_changes")),
		disabled_tools=disabled_tools(doc.get("tools")),
	)


def disabled_tools(rows):
	"""The tools the table switches off: every row whose Enabled box is unticked. A tool with no row is
	on, so a tool added to the code later is offered without anyone touching the table. Pure."""
	off = set()
	for row in rows or []:
		name = (row.get("tool") or "").strip()
		if name and not cint(row.get("enabled")):
			off.add(name)
	return frozenset(off)


def tool_kind(name):
	"""What a tool table row's tool is to Claude in Chat: "Read", "Change" or "Not offered". Pure."""
	name = (name or "").strip()
	if name in c.READ_TOOLS:
		return "Read"
	if name in c.WRITE_TOOLS:
		return "Change"
	return "Not offered"


def api_key():
	"""The Anthropic API key, or an empty string. Never logged, never returned to a browser."""
	from frappe.utils.password import get_decrypted_password

	return (
		get_decrypted_password(
			"Claude Chat Settings", "Claude Chat Settings", "anthropic_api_key", raise_exception=False
		)
		or ""
	)


@frappe.whitelist(methods=["POST"])
def test_connection():
	"""Check each moving part and say which ones work. System Managers only; posts nothing to Chat."""
	frappe.only_for("System Manager")
	settings = get()
	results = []

	def add(check, ok, detail):
		results.append({"check": check, "ok": bool(ok), "detail": detail})

	from erpnext_enhancements.claude_chat.auth import gateway_problem

	gateway = frappe.db.get_value("User", c.GATEWAY_USER, "enabled")
	problem = gateway_problem()
	if gateway is None:
		detail = _(
			"Missing. Run bench --site {0} execute erpnext_enhancements.claude_chat.gateway.ensure "
			"(bench migrate will not retry the patch that creates it)."
		).format(getattr(frappe.local, "site", None) or "<site>")
	elif not gateway:
		detail = _(
			"Disabled, so every Google Chat event is refused. Enable the user to switch Claude back on."
		)
	elif problem:
		detail = _(
			"Every Google Chat event is refused: {0}. It must be a Website User with no roles; remove "
			"what was added to it."
		).format(problem)
	else:
		detail = _("Present, enabled, a Website User with no roles.")
	add("Gateway account", not problem, detail)

	try:
		import anthropic

		add("Claude library", True, _("Installed."))
		library = True
	except ImportError:
		add(
			"Claude library",
			False,
			_("The anthropic package is not on this bench yet: see step 1 of claude_chat/README.md."),
		)
		library = False

	key = api_key()
	if not key:
		add("Claude API key", False, _("Not set."))
	elif library:
		try:
			import anthropic

			client = anthropic.Anthropic(api_key=key, timeout=15, max_retries=0)
			client.models.retrieve(settings.model)
			add("Claude API key", True, _("Accepted; {0} is available.").format(settings.model))
		except Exception as e:
			add("Claude API key", False, _("Refused: {0}").format(_short(e)))

	try:
		from erpnext_enhancements.claude_chat import chat_api

		_token, source = chat_api.access_token(force=True)
		chat_api.list_spaces(page_size=1)
		add(
			"Posting to Google Chat",
			True,
			_("Works, keyless as the VM's service account.")
			if source == "keyless"
			else _("Works, with the pasted service account key."),
		)
	except Exception as e:
		add("Posting to Google Chat", False, _short(e))

	try:
		from erpnext_enhancements.claude_chat import agent

		tools, _registry, writes, why = agent.available_tools(frappe.session.user, settings)
		changes = len([t for t in tools if t["name"] in c.WRITE_TOOLS])
		add(
			"ERPNext tools",
			bool(tools),
			_("{0} read tools and {1} change tools available to you.").format(len(tools) - changes, changes),
		)
		add("Changes", writes or not settings.allow_changes, why)
	except Exception as e:
		add("ERPNext tools", False, _short(e))

	add(
		"Event check",
		bool(settings.google_project_number)
		and (settings.audience_type == c.AUDIENCE_PROJECT or bool(settings.endpoint_url)),
		_("Configured for {0}.").format(settings.audience_type)
		if settings.google_project_number
		else _("Set the Google Cloud project number."),
	)
	return results


@frappe.whitelist(methods=["POST"])
def tool_catalog():
	"""Every tool Claude can be given in Chat, for the settings page's tool table: name, kind and
	Frappe Assistant Core's description. System Managers only; reads nothing else and changes nothing."""
	frappe.only_for("System Manager")
	descriptions = {}
	try:
		from erpnext_enhancements.claude_chat import agent

		descriptions = agent.tool_descriptions(frappe.session.user)
	except Exception:
		pass
	return [
		{"tool": name, "kind": tool_kind(name), "description": descriptions.get(name, "")}
		for name in (*c.READ_TOOLS, *c.WRITE_TOOLS)
	]


def _short(error):
	text = str(error) or type(error).__name__
	return text[:300]


@frappe.whitelist(methods=["POST"])
def set_service_account_key(key_json=None):
	"""Store the optional service account key after checking it is one. System Managers only.

	A dialog and this endpoint, as for the Drive key (``google_drive/drive_utils.py``): a Password field
	is a one-line masked input, which mangles a pasted multi-line JSON and hides the damage."""
	import json

	frappe.only_for("System Manager")
	raw = (key_json or "").strip()
	if not raw:
		frappe.throw(_("Paste the service account key first."))
	try:
		info = json.loads(raw)
	except ValueError:
		frappe.throw(_("That is not valid JSON. Paste the whole key file, braces included."))
	if not isinstance(info, dict) or info.get("type") != "service_account":
		frappe.throw(_("That JSON is not a service account key."))
	missing = [f for f in ("project_id", "private_key", "client_email") if not info.get(f)]
	if missing:
		frappe.throw(
			_("The key is missing: {0}. The paste was probably cut short.").format(", ".join(missing))
		)
	if "BEGIN PRIVATE KEY" not in (info.get("private_key") or ""):
		frappe.throw(_("The private_key in that file looks incomplete."))

	doc = frappe.get_single("Claude Chat Settings")
	doc.set("service_account_key", raw)
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	frappe.cache.delete_value("claude_chat_app_token")
	return {"client_email": info.get("client_email")}
