# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The campaign layer on the Newsletter form (v1.923.0).

Mixed into the newsletter app's controller through ``hooks.extend_doctype_class``, not
``override_doctype_class``: an extension sits in front of the class in its MRO and calls it with
``super()``, so this file never imports the newsletter app, and a site without that app is never
asked to load it.

What changes on a Newsletter:

* **Send now and Schedule** no longer queue the whole list. They start a paced send
  (``sending.start``) and only once a Marketing Manager has approved the campaign, and only while
  Marketing Email Settings has sending turned on. The newsletter app's hourly scheduled send lands
  in ``queue_all`` too; until the campaign is approved it waits quietly instead of logging an
  error every hour.
* **Send a test** goes to the person pressing it, and nobody else, whatever address the dialog was
  given.
* **Approve** and **Stop** are new (``public/js/email_campaigns/newsletter_campaign.js`` draws them).
  Approval follows the Social Post rule: a Marketing Manager, from a signed-in browser, never the
  author or the last editor, for the version they opened. Any change to what was approved takes the
  approval back.
* Status, approval and stop fields change only through these actions (``rules.edit_problem``), and
  a campaign's content is fixed once it starts sending.
"""

import frappe
from frappe import _

from erpnext_enhancements.marketing.email_campaigns import audiences, recipients, rules, sending


def _refuse(problems, title):
	if problems:
		frappe.throw("<br>".join(frappe.utils.escape_html(p) for p in problems), title=title)


def _saved(doc):
	"""The campaign as saved. ``frm.call`` posts the whole form and frappe builds the controller from
	what the browser sent, so an action that trusted ``self`` would approve or send whatever the
	request carried rather than what was saved and reviewed."""
	if doc.is_new():
		frappe.throw(_("Save the Newsletter first."), title=_("Not saved yet"))
	return frappe.get_doc(doc.doctype, doc.name)


class CampaignNewsletter:
	"""Extension of the newsletter app's ``Newsletter`` controller."""

	def validate(self):
		super().validate()
		before = None if self.is_new() else self.get_doc_before_save()
		problem = rules.edit_problem(before.as_dict() if before else None, self.as_dict())
		if problem:
			frappe.throw(_(problem), title=_("Not saved"))
		if rules.approval_stale(self.as_dict()):
			# An edit to approved content takes the approval back; it goes for review again.
			self.custom_campaign_status = rules.DRAFT
			self.custom_approved_by = None
			self.custom_approved_on = None
			self.custom_approval_hash = None
			frappe.msgprint(
				_("This campaign changed after it was approved, so it needs approving again."), alert=True
			)

	def before_insert(self):
		# A copied Newsletter (Duplicate) starts again as a Draft, with nothing of its original's life.
		super_before_insert = getattr(super(), "before_insert", None)
		if super_before_insert:
			super_before_insert()
		for field in rules.CAMPAIGN_FIELDS:
			self.set(field, None)
		self.custom_campaign_status = rules.DRAFT

	@frappe.whitelist(methods=["POST"])
	def send_emails(self):
		"""Send now: start the paced send."""
		doc = _saved(self)
		doc.check_permission("write")
		sending.start(doc)

	def queue_all(self):
		"""The newsletter app's own entry to sending, used by its hourly scheduled send.

		Under the scheduler it never raises: the app's job answers a raise by rolling back, resetting
		``email_sent`` and logging an error, then tries again the next hour, for ever. So a campaign
		not yet approved waits quietly, and one that nobody can receive has its schedule cleared,
		with a note on the timeline saying why."""
		if getattr(frappe.flags, "is_scheduler_running", False):
			if rules.send_problems(self.as_dict(), sending.settings()["enabled"]):
				return
			# Filled here rather than in ``start``, so "nobody can receive it" is judged on today's list.
			# A refill that fails (a lock wait, Redis down) must not raise here either. The groups as last
			# filled are still safe to send to: consent is checked again for each address as it is queued.
			try:
				audiences.refill_for(self)
			except Exception:
				frappe.db.rollback()
				frappe.log_error(
					title="Campaign audiences not refilled",
					reference_doctype=self.doctype,
					reference_name=self.name,
				)
				self.add_comment(
					"Info",
					frappe.utils.escape_html(
						"Its audiences could not be filled again before the scheduled send, so it goes to its "
						"Email Groups as they were last filled. The reason is in the Error Log."
					),
				)
			todo, _consents = sending.outstanding(self)
			if not todo:
				self.db_set("schedule_sending", 0)
				self.add_comment(
					"Info",
					frappe.utils.escape_html(
						"The scheduled send did not start: nobody on its Email Groups can receive it."
					),
				)
				return
			sending.start(self, refill=False)
			return
		sending.start(self)

	@frappe.whitelist(methods=["POST"])
	def send_test_email(self, email=None):
		"""Send the saved campaign to the person pressing the button, at once. ``email`` is ignored."""
		doc = _saved(self)
		doc.check_permission("write")
		address = sending.send_test(doc, frappe.session.user)
		frappe.msgprint(_("Test sent to {0}.").format(frappe.utils.escape_html(address)), alert=True)

	@frappe.whitelist(methods=["POST"])
	def approve_campaign(self, modified=None):
		"""Approve the campaign as it stood when the approver opened it."""
		from erpnext_enhancements.marketing.publish import approval

		doc = _saved(self)
		# An approver reviews; they need not be able to edit. The rule checks below decide.
		doc.check_permission("read")
		user = frappe.session.user
		unchanged = bool(modified) and str(frappe.utils.get_datetime(modified)) == str(
			frappe.utils.get_datetime(doc.modified)
		)
		problems = rules.approval_problems(
			doc.as_dict(), user, frappe.get_roles(user), approval.browser_request(), unchanged
		)
		_refuse(problems, _("Not approved"))
		doc.db_set(
			{
				"custom_campaign_status": rules.APPROVED,
				"custom_approved_by": user,
				"custom_approved_on": frappe.utils.now(),
				"custom_approval_hash": rules.approval_hash(doc.as_dict()),
			}
		)
		doc.add_comment("Info", frappe.utils.escape_html(f"Approved for sending by {user}."))
		return {"status": rules.APPROVED}

	@frappe.whitelist(methods=["POST"])
	def stop_campaign(self, reason=None):
		"""Stop a sending campaign. What is queued and not yet sent is deleted."""
		doc = _saved(self)
		doc.check_permission("write")
		if rules.status_of(doc.as_dict()) != rules.SENDING:
			frappe.throw(_("Only a campaign that is sending can be stopped."), title=_("Not stopped"))
		reason = " ".join(str(reason or "").split())[:500] or "stopped by hand"
		deleted = sending.stop(doc, f"{reason} ({frappe.session.user})")
		return {"status": rules.STOPPED, "deleted": deleted}


@frappe.whitelist(methods=["GET"])
def campaign_status(name):
	"""Where a saved campaign stands, for the form's top line.

	A module function rather than a method on the document: ``run_doc_method`` sends the document
	back with its answer, and the form would take that copy in on every refresh."""
	frappe.has_permission("Newsletter", "read", throw=True)
	doc = frappe.get_doc("Newsletter", name)
	doc.check_permission("read")
	counts = recipients.counts(doc.name)
	return {
		"status": rules.status_of(doc.as_dict()),
		"approved_by": doc.get("custom_approved_by"),
		"approved_on": doc.get("custom_approved_on"),
		"stale": rules.approval_stale(doc.as_dict()),
		"stopped_reason": doc.get("custom_stopped_reason"),
		"recipients": doc.get("total_recipients") or 0,
		"queued": counts["queued"],
		"sent": counts["sent"],
		"failed": counts["failed"],
		"stopped": counts["stopped"],
		"opened": counts["opened"],
		"unsubscribed": counts["unsubscribed"],
		"enabled": sending.settings()["enabled"],
	}
