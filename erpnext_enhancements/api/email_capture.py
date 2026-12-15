# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""HTTP entry points for customer email capture.

``addon`` is the one URL the Gmail add-on (``gmail_addon/``) calls. Gmail add-ons cannot hold an
ERPNext session, so the endpoint is ``allow_guest`` and the request proves who is clicking:

1. The add-on asks Apps Script for the person's **Google ID token** (``ScriptApp.getIdentityToken``)
   and sends it in the JSON body as ``id_token``. Not in an ``Authorization`` header: frappe 16
   treats any two-part ``Authorization`` header as an ERPNext credential and answers 401 before a
   guest endpoint runs.
2. :func:`crm_enhancements.email_capture.identify` checks the token's signature against Google's
   published certificates, its expiry, that its audience is one of the add-on client IDs in Email
   Capture Settings, that Google issued it, that the address is verified and belongs to this
   Workspace, and that the address is an **enabled ERPNext staff account** (System User; never
   Administrator or Guest). Any doubt refuses, and nothing has been read or written yet.
3. Only then does the request run as that person (``frappe.set_user``), so every read check that
   follows is theirs.

There is no API key, password or shared secret anywhere: not in the add-on, not in this
repository, not in the settings. A client ID is public by design.

The request's form_dict is emptied before anything else, because frappe copies the whole form_dict
into every Error Log written during a request, and this one carries customer email.

``list_move_targets`` and ``move_captured`` serve the Desk "Move" button on a Captured Email, as the
signed-in user.

Indentation is tabs, as for every new file (``api/README.md`` lists which files here use spaces).
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from erpnext_enhancements.crm_enhancements import addon_templates
from erpnext_enhancements.crm_enhancements import email_capture as capture
from erpnext_enhancements.crm_enhancements import email_capture_rules as rules
from erpnext_enhancements.utils.user_rate_limit import enforce_user_rate

#: Calls one person may make in an hour. One log of a thread is two calls plus one per attachment.
PER_USER_HOURLY = 600

ACTIONS = (
	"lookup",
	"log",
	"attach_file",
	"undo",
	"move",
	"mine",
	"set_opt_in",
	"search_accounts",
	# v1.927.0: the record picker. Read-only, like lookup: one Account's records of one type.
	"records",
	# v1.928.0: keep a thread logged. "log" with ``watched`` logs a kept-logged thread's new emails.
	"watch",
	"unwatch",
	# v1.929.0: the add-on's hourly trigger asks which kept-logged threads to check.
	"watched",
	# v1.924.0: Email Templates in Gmail (crm_enhancements/addon_templates.py). Read-only: they
	# render a template as the person and store nothing, so they need no capture opt-in.
	"templates",
	"render_template",
)


def _refused(reason, message, log_title=None):
	"""Undo the request's writes and answer in the add-on's one shape.

	With ``log_title`` the current exception goes to the Error Log, after the rollback so the log
	itself is kept. Its text never goes to the add-on: a ValidationError can name a record the person
	cannot open. The traceback is logged without its frames' variables: ``log_error`` adds them in
	developer mode (frappe 16.63.2, ``get_traceback(with_context=True)``), and here they hold the
	request's ``payload``, every email's subject, addresses and body."""
	frappe.db.rollback()
	frappe.clear_messages()
	if log_title:
		frappe.log_error(title=log_title, message=frappe.get_traceback(with_context=False) or log_title)
	return {"ok": False, "error": reason, "message": message}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5000, seconds=3600, methods=["POST"])
def addon(action=None, id_token=None, payload=None):
	"""Every call the Gmail add-on makes. ``payload`` holds the action's own arguments.

	Answers ``{"ok": False, "error": <code>, "message": <sentence>}`` for every refusal, so the
	add-on can show the sentence. The per-IP limit is loose on purpose: every add-on call reaches
	ERPNext from Google's shared address pool."""
	frappe.local.form_dict = frappe._dict()
	if action not in ACTIONS:
		return _refused("bad_request", _("Unknown action."))
	if isinstance(payload, str):
		try:
			payload = frappe.parse_json(payload) if payload else {}
		except Exception:
			payload = None
	if not isinstance(payload, dict):
		payload = {}
	if not isinstance(id_token, str) or not id_token:
		return _refused("invalid_token", _("Your Google sign-in was not sent. Reopen the add-on."))
	stamp = []
	try:
		cfg = capture.load_config()
		if not cfg.enabled:
			return _refused("disabled", _("Email capture is not turned on in ERPNext yet."))
		user = capture.identify(id_token, cfg)
		frappe.set_user(user)
		enforce_user_rate("email_capture_addon", PER_USER_HOURLY, 3600, user=user)
		if action == "lookup" and payload.get("hourly") in (1, True, "1"):
			stamp.append((user, cfg, payload.get("thread_id")))
		return _dispatch(action, user, cfg, payload)
	except (rules.IdentityRefused, capture.CaptureRefused) as e:
		return _refused(e.reason, e.message)
	except frappe.RateLimitExceededError:
		return _refused("rate_limited", _("Too many requests in a short time. Wait a little and try again."))
	except frappe.PermissionError:
		return _refused("permission", _("You do not have permission for that."))
	except frappe.ValidationError:
		return _refused(
			"invalid",
			_("ERPNext could not do that. The details are in the Error Log."),
			"Email capture: refused by a validation",
		)
	except Exception:
		return _refused(
			"failed",
			_("Something went wrong in ERPNext. The details are in the Error Log."),
			"Email capture: the add-on's request failed",
		)
	finally:
		if stamp:
			_stamp_hourly_check(*stamp[0])


def _stamp_hourly_check(user, cfg, thread_id):
	"""The hourly trigger's lookup of one kept-logged thread (v1.929.0) stamps it as checked, whatever
	the lookup answered. It runs in ``addon``'s ``finally``, after ``_refused`` rolled the request
	back, so a thread ERPNext refuses (more than 100 emails, say) or fails on still gives up its turn,
	rather than holding the first place of every run. Never raises: the answer is already decided."""
	try:
		capture.mark_hourly_check(user, cfg, thread_id)
	except Exception:
		pass  # a stamp that fails only leaves the thread's turn where it was


def _dispatch(action, user, cfg, p):
	if action == "lookup":
		return capture.describe(user, cfg, p.get("thread_id"), p.get("messages"), p.get("account"))
	if action == "log":
		if p.get("watched") in (1, True, "1"):
			# Where they go is ERPNext's to say (the person's newest capture on the thread), so the
			# add-on's Account and record are not even read.
			return capture.log_watched(
				user, cfg, p.get("thread_id"), p.get("messages"), hourly=p.get("hourly") in (1, True, "1")
			)
		return capture.log_thread(
			user, cfg, p.get("thread_id"), p.get("messages"), p.get("account"), p.get("target")
		)
	if action == "attach_file":
		return capture.add_attachment(user, cfg, p.get("message_id"), p.get("file_name"), p.get("content"))
	if action == "undo":
		return capture.undo(user, p.get("message_ids"))
	if action == "move":
		return capture.move(user, p.get("message_ids"), p.get("target"))
	if action == "mine":
		return capture.mine(user, p.get("limit"), cfg)
	if action == "watch":
		return capture.watch(user, p.get("thread_id"), p.get("subject"))
	if action == "unwatch":
		return capture.unwatch(user, p.get("thread_id"), p.get("name"))
	if action == "watched":
		return capture.watched_threads(user, cfg, p.get("thread_ids"))
	if action == "set_opt_in":
		return capture.set_opt_in(user, p.get("enabled"))
	if action == "search_accounts":
		return capture.search_accounts(user, p.get("query"))
	if action == "records":
		return capture.list_records(
			user, p.get("account"), p.get("kind"), p.get("query"), p.get("include_closed")
		)
	if action == "templates":
		return addon_templates.templates(
			user, cfg, messages=p.get("messages"), recipients=p.get("recipients"), account=p.get("account")
		)
	if action == "render_template":
		return addon_templates.render_template(user, choice=p.get("choice"), sign_off=p.get("sign_off"))
	raise capture.CaptureRefused("bad_request", _("Unknown action."))


@frappe.whitelist(methods=["GET"])
def list_move_targets(captured_email):
	"""The open Opportunities and Projects a Captured Email may move to, for the Desk dialog."""
	try:
		return capture.move_choices(frappe.session.user, captured_email)
	except capture.CaptureRefused as e:
		frappe.throw(e.message, frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def move_captured(captured_email, target_doctype=None, target_name=None):
	"""Re-attach a Captured Email to another of its Account's open records, or to the Account alone
	when no target is given."""
	target = {"doctype": target_doctype, "name": target_name} if target_doctype or target_name else None
	try:
		return capture.move_one(frappe.session.user, captured_email, target)
	except capture.CaptureRefused as e:
		frappe.throw(
			e.message, frappe.PermissionError if e.reason == "permission" else frappe.ValidationError
		)
