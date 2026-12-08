# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""What the pay application's cover letter says about the job and who to call (estimating B6).

The letter goes to a customer's accounting clerk, who has never heard of Sapphire Fountains and
has to match the bill to one of their own jobs. So it names **our project number** (the Project's
name), **their job number** (``Schedule of Values.customer_job_number``, copied onto the
application while it is a draft), **the project's name**, **the site address**, and a **phone and
an email** to ask.

Everything is read here, in Python, because the print sandbox cannot do it well: the address has
four possible homes, the contact has two, and every value has to be escaped. The Jinja format calls
``ee_pay_app_letter(doc)`` and prints the strings it gets back, which are **already HTML-escaped**
(``""`` when there is nothing to print, so the template just skips the row).

Where each value comes from, and why:

* **Site address**: ``Project.custom_project_address`` (free text, the field people actually fill:
  79 of 674 projects on prod, 2026-12-08), then the rendered ``custom_address_display``, then the
  ``site_address`` of the schedule's Project Contract, then the project's newest contract that has
  one. Nothing is invented: a project with no address prints no address row, never a blank one.
* **Phone**: ``Company.phone_no`` when somebody fills it in, else the number the letterhead prints
  (``company_contact.COMPANY_PHONE``, the only copy of it). A person's own number is not used:
  3 of 20 staff users have one on file.
* **Email**: ``Company.email`` when filled in (the billing mailbox, one place to change), else the
  signer's own email. ``Company.email`` is empty on prod today, so until the operations manager fills
  it in the letter prints the signer's, and prints no email rather than a wrong one when neither
  exists.

**A global is reachable from any template**, so this never trusts the document it is handed: it
loads the saved Pay Application by name after a read check (the maintenance visit report's rule),
and it never raises, because a print that throws prints nothing. After that one read check the
Project, Project Contract, Company and User are read without a permission check of their own, which
is deliberate: the letter prints those facts to the customer for whoever may read the application.
"""

import re
from html import unescape

import frappe

from erpnext_enhancements import print_style as ps
from erpnext_enhancements.enhancements_core.company_contact import COMPANY_PHONE

DOCTYPE = "Pay Application"

_BREAKS = re.compile(r"<\s*(?:br\s*/?|/p|/div)\s*>", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]*>")


def address_lines(*candidates):
	"""The first candidate that has any text, as a list of plain lines.

	A candidate may be free text (newlines) or rendered Address Template markup (``<br>``). Tags
	are dropped, entities decoded, blank lines removed; nothing is escaped here.
	"""
	for raw in candidates:
		text = _TAGS.sub("", _BREAKS.sub("\n", str(raw or "")))
		lines = [re.sub(r"[ \t]+", " ", line).strip() for line in unescape(text).splitlines()]
		lines = [line for line in lines if line]
		if lines:
			return lines
	return []


def compose(
	*,
	project_no="",
	project_name="",
	job_no="",
	address=(),
	company_phone="",
	company_email="",
	sender_email="",
):
	"""The letter's strings, each HTML-escaped and ``""`` when absent. Pure: no database."""
	lines = address_lines(*address)
	phone = ps.format_phone(company_phone or COMPANY_PHONE)
	email = str(company_email or "").strip() or str(sender_email or "").strip()
	return {
		"project_no": ps.escape_html(str(project_no or "").strip()) if project_no else "",
		"project_name": ps.escape_html(str(project_name or "").strip()) if project_name else "",
		"job_no": ps.escape_html(str(job_no or "").strip()) if job_no else "",
		"site_address": "<br>".join(ps.escape_html(line) for line in lines),
		"phone": ps.escape_html(phone) if phone else "",
		"email": ps.escape_html(email) if email else "",
	}


def _empty():
	return compose()


def ee_pay_app_letter(doc):
	"""Jinja global for the Pay Application cover letter: ``{% set pl = ee_pay_app_letter(doc) %}``."""
	try:
		name = doc.get("name") if doc else None
		if not name or not frappe.db.exists(DOCTYPE, name):
			return _empty()
		saved = frappe.get_doc(DOCTYPE, name)
		if not frappe.has_permission(DOCTYPE, "read", doc=saved):
			return _empty()
		return _for_application(saved)
	except Exception:
		frappe.log_error(title="Pay application cover letter: contact lookup", message=frappe.get_traceback())
		return _empty()


def _for_application(app):
	sov = (
		frappe.db.get_value(
			"Schedule of Values",
			app.schedule_of_values,
			["customer_job_number", "project_contract", "company"],
			as_dict=True,
		)
		if app.schedule_of_values
		else None
	) or frappe._dict()
	project = (
		frappe.db.get_value(
			"Project",
			app.project,
			["project_name", "custom_project_address", "custom_address_display"],
			as_dict=True,
		)
		if app.project
		else None
	) or frappe._dict()
	contract_address = ""
	if sov.get("project_contract"):
		contract_address = frappe.db.get_value("Project Contract", sov.project_contract, "site_address")
	newest_address = ""
	if app.project and not (project.get("custom_project_address") or contract_address):
		rows = frappe.get_all(
			"Project Contract",
			filters={"project": app.project, "site_address": ["is", "set"]},
			fields=["site_address"],
			order_by="modified desc",
			limit=1,
		)
		newest_address = rows[0].site_address if rows else ""
	company = sov.get("company") or frappe.db.get_single_value("Global Defaults", "default_company")
	company_row = (
		frappe.db.get_value("Company", company, ["phone_no", "email"], as_dict=True) if company else None
	) or frappe._dict()
	signer = app.get("sent_for_review_by") or app.get("owner")
	# A draft prints the schedule's number as it stands (the copy on the application is only as fresh
	# as the last save, and Print saves a clean form no further). A certified application prints the
	# copy it was sent with; one certified before the copy existed has none and reads the schedule.
	if app.get("docstatus"):
		job_no = app.get("customer_job_number") or sov.get("customer_job_number")
	else:
		job_no = sov.get("customer_job_number") or app.get("customer_job_number")
	return compose(
		project_no=app.project,
		project_name=project.get("project_name"),
		job_no=job_no,
		address=(
			project.get("custom_project_address"),
			project.get("custom_address_display"),
			contract_address,
			newest_address,
		),
		company_phone=company_row.get("phone_no"),
		company_email=company_row.get("email"),
		sender_email=_signer_email(signer),
	)


def _signer_email(signer):
	"""The signer's own email, or ``""`` for a user that is not a person to write to.

	Administrator and Guest carry a placeholder address, and a disabled user is not somebody the
	customer should be told to email, so none of them is offered: no email rather than a wrong one.
	"""
	if not signer or signer in ("Administrator", "Guest"):
		return ""
	row = frappe.db.get_value("User", signer, ["email", "enabled"], as_dict=True)
	if not row or not row.get("enabled"):
		return ""
	return row.get("email") or ""
