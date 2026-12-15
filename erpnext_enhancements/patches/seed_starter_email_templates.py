"""Seed the starter Email Templates of the personal email library (v1.921.0).

Option P1 of ``docs/email-templates-plan.md``, picked by the operations manager on 2026-12-15: a
shared library of short emails a person sends a customer themselves (a quote follow-up, a visit
confirmation, a payment reminder), offered by the Desk composer's **Email Template** picker on the
record they fit and, once the Gmail add-on carries them, from Gmail. The wording and the merge
fields are ``email_library.STARTER_TEMPLATES``; why they are written the way they are is that
module's docstring.

Each template is created **only when no template of that name exists**: once it is there it
belongs to whoever edits it, and a later migrate must never put the starter wording back over
theirs. Deleting one is safe and final (a later migrate would seed it again only if the patch ran
again, and a patch runs once). A template whose ``reference_doctype`` this site does not have is
skipped and named, rather than created unscoped where the picker would offer it everywhere.

**Nothing is sent by seeding them.** A template does nothing until a person picks it in a draft and
presses Send. Cannot raise (a failure is logged and the rest still go in), safe twice, and it prints
what it did.
"""

import frappe

from erpnext_enhancements.email_library import STARTER_TEMPLATES


def execute():
	if not frappe.db.exists("DocType", "Email Template"):
		print("seed_starter_email_templates: no Email Template doctype, nothing done")
		return
	created, kept, skipped, failed = [], [], [], []
	for template in STARTER_TEMPLATES:
		name = template["name"]
		try:
			if frappe.db.exists("Email Template", name):
				kept.append(name)
				continue
			reference = template.get("reference_doctype")
			if reference and not frappe.db.exists("DocType", reference):
				skipped.append(name)
				continue
			frappe.get_doc(
				{
					"doctype": "Email Template",
					"subject": template["subject"],
					"reference_doctype": reference,
					"use_html": 0,
					"response": template["response"],
				}
			).insert(ignore_permissions=True, set_name=name)
			created.append(name)
		except Exception:
			failed.append(name)
			frappe.log_error(
				title="Seed starter Email Templates",
				message=(
					f"Could not create the Email Template {name!r}. The other starter templates are "
					"unaffected; this one can be added by hand from email_library.STARTER_TEMPLATES.\n\n"
					+ frappe.get_traceback()
				),
			)
	print(
		f"seed_starter_email_templates: created {len(created)}, already there {len(kept)}, "
		f"skipped (no such doctype) {skipped or 0}, failed {failed or 0}"
	)
