# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""What the automatic Frappe/ERPNext update asks the site, through ``bench execute``.

``infra/upstream_auto.py`` runs in Cloud Build and reaches a VM over ssh; ``infra/bench_update.sh``
``state``, ``record`` and ``health`` call the three functions here. Each prints one
``UPSTREAM-AUTO-JSON {...}`` line and returns None.

**None of them ever raises.** ``bench execute`` (frappe/commands/utils.py at v16.61.0) answers an
exception from the method by ``eval``-ing the method string and calling it a second time, so a
``record`` that raised after its save would write, and email, twice. Every failure is caught and
printed as ``{"error": ...}`` instead, and the caller reads that.

These run as Administrator from the command line, never over HTTP: nothing here is whitelisted.
The buttons on the form are in ``api.py``.
"""

from __future__ import annotations

import json

import frappe

from erpnext_enhancements.platform_updates import rules

SETTINGS = "Platform Update Settings"
DOCTYPE = "Platform Update"
#: How far back the Error Log is read for the kinds of error that already happen, so that a
#: recurring one is not mistaken for something the update broke.
BASELINE_DAYS = 7


def _emit(kind: str, data: dict) -> None:
	print(rules.MARKER + json.dumps({"kind": kind, **data}, default=str), flush=True)


def _error(exc: BaseException) -> str:
	return f"{type(exc).__name__}: {str(exc)[:500]}"


# --------------------------------------------------------------------------------------------- state


def state():
	"""The settings, the recent records, the versions the database was last migrated to, whether
	the offsite backup is running, and the clock. The run compares those versions with the code on
	disk: an update that switched the code and did not finish its migrate shows as a disagreement."""
	try:
		_emit(
			"site",
			{
				"now": frappe.utils.now(),
				"policy": policy(),
				"installed": installed_versions(),
				"runs": frappe.get_all(
					DOCTYPE,
					fields=[
						"name",
						"status",
						"frappe_from",
						"frappe_to",
						"erpnext_from",
						"erpnext_to",
						"started_on",
						"first_started_on",
						"approved_on",
						"without_test",
					],
					order_by="creation desc",
					limit=50,
				),
				"offsite_backup_running": _offsite_backup_running(),
			},
		)
	except Exception as exc:
		_emit("site", {"error": _error(exc)})


def installed_versions() -> dict:
	"""``tabInstalled Application``: the version of each app the last migrate that got far enough
	stamped (frappe/migrate.py rewrites it after patches, model sync and fixtures)."""
	return {
		row.app_name: row.app_version
		for row in frappe.get_all("Installed Application", fields=["app_name", "app_version"])
	}


def policy() -> dict:
	"""Platform Update Settings as the automation reads it. Read only: this app never writes one
	field of a Single (see CLAUDE.md), so a page nobody has saved keeps every JSON default."""
	settings = frappe.get_single(SETTINGS)
	out = {field: settings.get(field) for field in rules.POLICY_FIELDS}
	for field in rules.CHECK_FIELDS:
		out[field] = bool(frappe.utils.cint(out[field]))
	out["soak_days"] = frappe.utils.cint(out["soak_days"])
	out["window_start"] = rules.hms(out["window_start"]) or "02:30:00"
	out["window_end"] = rules.hms(out["window_end"]) or "05:00:00"
	out["test_policy"] = out["test_policy"] or rules.TEST_HOLD
	out["pin_frappe"] = (out["pin_frappe"] or "").strip()
	out["pin_erpnext"] = (out["pin_erpnext"] or "").strip()
	return out


def _offsite_backup_running() -> bool:
	"""A nightly offsite backup still uploading (started in the last six hours and not finished).
	A restart in the middle of it kills the worker it runs in."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-6)
	return bool(frappe.db.exists("Offsite Backup Log", {"status": "Running", "started_at": [">", cutoff]}))


# -------------------------------------------------------------------------------------------- record


def record(path: str):
	"""Write the record a run describes (the JSON file at ``path``), then email when the run moved
	into a state a person should hear about."""
	try:
		with open(path, encoding="utf-8") as handle:
			payload = json.load(handle)
		_emit("record", _record(payload))
	except Exception as exc:
		frappe.db.rollback()
		_emit("record", {"error": _error(exc)})


def _record(payload: dict) -> dict:
	pair = rules.clean_pair(payload.get("pair"))
	dry_run = bool(payload.get("dry_run"))
	name = rules.record_name(pair)
	if frappe.db.exists(DOCTYPE, name):
		doc = frappe.get_doc(DOCTYPE, name)
	else:
		doc = frappe.new_doc(DOCTYPE)  # named from its pair by the controller's autoname
	old = doc.get("status") or ""
	new = rules.next_status(old, payload.get("status"), dry_run)
	fields = rules.clean_fields(payload.get("fields"))
	started, finished = fields.pop("started", False), fields.pop("finished", False)
	if doc.is_new():
		doc.update(pair)
		doc.title = rules.title(pair)
	if rules.run_may_write(old, dry_run):
		doc.update(pair)
		_keep_the_way_back(doc, fields)
		doc.update(fields)
	doc.status = new
	stamp = frappe.utils.now()
	if started and not dry_run:
		doc.started_on = stamp
		doc.finished_on = None
		if not doc.get("first_started_on"):
			doc.first_started_on = stamp
	if finished and not dry_run:
		doc.finished_on = stamp
	doc.log = rules.append_log(doc.get("log"), stamp[:19], payload.get("log"), dry_run)
	doc.flags.ignore_permissions = True
	if doc.is_new():
		doc.insert()
	else:
		doc.save()
	if new == rules.SUCCEEDED and old != rules.SUCCEEDED:
		_close_superseded(doc, pair, stamp[:19])
	frappe.db.commit()
	emailed = False
	if rules.should_email(old, new, dry_run):
		emailed = _email(doc, new, pair, dry_run)
	return {"name": doc.name, "status": new, "emailed": emailed}


def _keep_the_way_back(doc, fields: dict) -> None:
	"""A run again over the same pair must not hide the first attempt's way back. Its backup is
	the only copy of the database from before the update (bench_update.sh keeps it from being
	pruned), so it stays, and the new one is added beside it. The commits stay the first
	attempt's: a re-run over a half-finished update starts from the switched commits, which are
	no way back."""
	old_dir, new_dir = (doc.get("backup_dir") or "").strip(), (fields.get("backup_dir") or "").strip()
	if old_dir and new_dir and new_dir not in old_dir:
		first = old_dir.split("\n", 1)[0].removesuffix(" (first attempt)")
		fields["backup_dir"] = f"{first} (first attempt)\n{new_dir} (latest attempt)"
	elif old_dir and new_dir:
		fields.pop("backup_dir")
	if (doc.get("previous_commits") or "").strip() and fields.get("previous_commits"):
		fields.pop("previous_commits")


def _close_superseded(installed, pair: dict, stamp: str) -> None:
	"""Older open records the install has overtaken become Skipped, with a line saying why."""
	for row in frappe.get_all(
		DOCTYPE,
		filters={"status": ["in", list(rules.OPEN)], "name": ["!=", installed.name]},
		fields=["name", "frappe_to", "erpnext_to"],
	):
		if not rules.superseded(pair, row):
			continue
		doc = frappe.get_doc(DOCTYPE, row.name)
		doc.status = rules.SKIPPED
		doc.log = rules.append_log(
			doc.get("log"), stamp, f"Skipped: {installed.name} installed a release at or above this one."
		)
		doc.flags.ignore_permissions = True
		doc.save()


def _email(doc, status: str, pair: dict, dry_run: bool) -> bool:
	"""ERPNext's own email, sent now rather than queued: a message about an update should not wait
	on the scheduler of the bench it describes. A failure to send is logged and dropped."""
	try:
		to = rules.recipients(frappe.get_single(SETTINGS).get("notify"))
		if not to:
			return False
		from erpnext_enhancements import email_style

		facts = [
			("Frappe", f"{pair['frappe_from'][1:]} -> {pair['frappe_to'][1:]}"),
			("ERPNext", f"{pair['erpnext_from'][1:]} -> {pair['erpnext_to'][1:]}"),
			("Status", status),
		]
		for label, field in (
			("Why it waits", "hold_reason"),
			("Result", "result"),
			("Test site", "test_result"),
			("Production", "prod_result"),
			("Backup taken before", "backup_dir"),
			("Commits before", "previous_commits"),
		):
			if doc.get(field):
				facts.append((label, doc.get(field)))
		headline = {
			rules.WAITING: "This release is held until you press Approve on its record.",
			rules.SUCCEEDED: "Installed on prod and checked: the site answers, the versions match, no new kind of error.",
			rules.FAILED: "The update stopped. Nothing else installs until you press Retry or Skip on the record.",
		}.get(status, "A dry run: nothing was installed.")
		body = email_style.callout(headline, rules.tone(status)) + email_style.kv(facts)
		body += email_style.button(frappe.utils.get_url_to_form(DOCTYPE, doc.name), "Open the record")
		if status == rules.FAILED:
			body += email_style.p(
				'To go back, follow "Restoring a pre-migrate backup" in infra/README.md, section 13, '
				"with the backup and the commits above."
			)
		if doc.get("build_url"):
			body += email_style.links([(doc.build_url, "The Cloud Build log")])
		if doc.get("preflight_report"):
			body += email_style.h("Pre-flight report") + email_style.code(doc.preflight_report)
		subject = rules.subject(status, pair, dry_run)
		frappe.sendmail(
			recipients=to,
			subject=subject,
			message=email_style.wrap(body, title=subject, eyebrow="Platform update"),
			reference_doctype=DOCTYPE,
			reference_name=doc.name,
			now=True,
		)
		return True
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Platform Update: email not sent")
		return False


# -------------------------------------------------------------------------------------------- health


def health(since: str, baseline_until: str = ""):
	"""After an update: the installed versions, the kinds of Error Log new since ``since`` (the
	site's clock when the update began), and the DocTypes deleted since then.

	A kind is new when it did not appear in the ``BASELINE_DAYS`` before ``baseline_until`` (or
	``since``). A retry passes its first attempt's start there, so the errors that attempt caused
	are not counted as old ones and waved through."""
	try:
		start = frappe.utils.get_datetime(since.replace("T", " "))
		baseline_end = start
		if baseline_until:
			baseline_end = min(start, frappe.utils.get_datetime(baseline_until.replace("T", " ")))
		baseline_from = frappe.utils.add_days(baseline_end, -BASELINE_DAYS)
		versions = installed_versions()
		since_rows = frappe.db.sql(
			"select method, count(*) as n from `tabError Log` where creation >= %s group by method",
			(start,),
			as_dict=True,
		)
		known = {
			row[0]
			for row in frappe.db.sql(
				"select distinct method from `tabError Log` where creation >= %s and creation < %s",
				(baseline_from, baseline_end),
			)
		}
		new_kinds = [
			{"method": (row.method or "")[:140], "count": row.n}
			for row in since_rows
			if row.method not in known
		]
		recurring = [
			{"method": (row.method or "")[:140], "count": row.n} for row in since_rows if row.method in known
		]
		deleted = frappe.get_all(
			"Deleted Document",
			filters={"deleted_doctype": "DocType", "creation": [">=", start]},
			pluck="deleted_name",
		)
		_emit(
			"health",
			{
				"versions": versions,
				"new_error_kinds": new_kinds,
				"recurring_errors": recurring,
				"deleted_doctypes": deleted,
			},
		)
	except Exception as exc:
		_emit("health", {"error": _error(exc)})
