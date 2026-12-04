# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The three buttons on a Platform Update record: Approve, Retry and Skip.

Each one is a decision about production, so each is POST only and System Manager only, and each
writes a line in the record's log naming who pressed it. Nothing here installs anything: the
next scheduled run of the automatic update (infra/upstream_auto.py) reads the new status.
"""

from __future__ import annotations

import frappe
from frappe import _

from erpnext_enhancements.platform_updates import rules

DOCTYPE = "Platform Update"


def _load(name: str):
	frappe.only_for("System Manager")
	return frappe.get_doc(DOCTYPE, name)


def _move(doc, status: str, line: str, **fields) -> dict:
	doc.status = status
	doc.update(fields)
	doc.log = rules.append_log(doc.get("log"), frappe.utils.now()[:19], f"{line} ({frappe.session.user})")
	doc.save()
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def approve(name: str) -> dict:
	"""Install this pair at the next scheduled run, even if it is flagged, and even without the
	test site when the test VM is not running (the operations manager, 2026-11-30). It cannot override a refusal: a
	Frappe outside the range ERPNext declares is never installed."""
	doc = _load(name)
	if doc.status not in rules.APPROVABLE:
		frappe.throw(
			_(
				"Only a release that is waiting, queued or from a dry run can be approved; this one is {0}."
			).format(_(doc.status))
		)
	return _move(
		doc,
		rules.APPROVED,
		"Approved: it installs at the next scheduled run, without the test site if the test VM is down",
		approved_by=frappe.session.user,
		approved_on=frappe.utils.now(),
		without_test=1,
	)


@frappe.whitelist(methods=["POST"])
def retry(name: str) -> dict:
	"""After a failure, or a run that never finished: try this pair again at the next scheduled
	run. Read the build log and fix the cause first. Unlike Approve it does not send the release to
	prod without the test site: when the test VM is down, the run holds it for Approve again. The
	exception is an update that stopped on prod after it switched the code: the retry runs
	`upstream` again there with the same tags, without the test stage, which ran when the update
	started and cannot reproduce prod's half-finished state."""
	doc = _load(name)
	if doc.status not in rules.RETRYABLE:
		frappe.throw(
			_("Only a failed or unfinished run can be retried; this one is {0}.").format(_(doc.status))
		)
	return _move(
		doc,
		rules.APPROVED,
		f"Retry: it was {doc.status}; it installs again at the next scheduled run",
		approved_by=frappe.session.user,
		approved_on=frappe.utils.now(),
		without_test=0,
	)


@frappe.whitelist(methods=["POST"])
def skip(name: str) -> dict:
	"""Never install this pair automatically. A newer release gets its own record. Skipping a
	failed or unfinished run also lets the automation go on."""
	doc = _load(name)
	if doc.status in (rules.SUCCEEDED, rules.SKIPPED):
		frappe.throw(_("This release is already {0}.").format(_(doc.status)))
	return _move(doc, rules.SKIPPED, f"Skipped by hand (it was {doc.status})")
