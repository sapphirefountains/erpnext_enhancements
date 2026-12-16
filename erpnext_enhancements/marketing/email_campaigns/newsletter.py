# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The campaign layer on the Newsletter form (v1.931.0).

Mixed into the newsletter app's controller through ``hooks.extend_doctype_class``, not
``override_doctype_class``: an extension sits in front of the class in its MRO and calls it with
``super()``, so this file never imports the newsletter app, and a site without that app is never
asked to load it.

What changes on a Newsletter:

* **Send now** no longer queues the whole list. It starts a paced send (``sending.start``), only
  once a Marketing Manager has approved the campaign, and only while Marketing Email Settings has
  sending turned on.
* **Schedule sending is refused.** A campaign starts only when someone presses Start sending: an
  approved, scheduled campaign would otherwise start itself at the newsletter app's next hourly
  run, with nobody there to press anything. The form hides the button, ``validate`` refuses the
  box, and the hourly run (``queue_all``) clears any schedule it still finds instead of sending.
* **Send a test** goes to the person pressing it, and nobody else, whatever address the dialog was
  given.
* **Approve** and **Stop** are new (``public/js/email_campaigns/newsletter_campaign.js`` draws them).
  Approval follows the Social Post rule: a Marketing Manager, from a signed-in browser, never the
  author or the last editor, for the version they opened. Any change to what was approved takes the
  approval back.
* **An approval covers what the approver saw** (v1.932.0): the campaign, its audiences' recipes, how its
  email is put together, and the people it would go to as they opened it (``custom_approved_people``).
  Anything that changes after takes the approval back, before the start or while it sends
  (``sending``), and the form says what changed. A campaign that had started is **Paused** rather than
  sent back to Draft, and is approved again like a Draft.
* Status, approval and stop fields change only through these actions (``rules.edit_problem``), and
  a campaign's content is fixed once it starts sending.
* **Who created a campaign cannot change** (``rules.owner_change_problem``): it decides who may
  approve it, and frappe writes ``owner`` from the request on an update.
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
		if not self.is_new():
			stored_owner = (
				before.get("owner") if before else frappe.db.get_value(self.doctype, self.name, "owner")
			)
			problem = rules.owner_change_problem(stored_owner, self.get("owner"))
			if problem:
				frappe.throw(_(problem), title=_("The creator cannot change"))
		if self.get("schedule_sending"):
			frappe.throw(_(rules.SCHEDULE_PROBLEM), title=_("Not saved"))
		_refuse(rules.file_name_problems(self), _("Not saved"))
		problem = rules.edit_problem(before.as_dict() if before else None, self.as_dict())
		if problem:
			frappe.throw(_(problem), title=_("Not saved"))
		reviewed = audiences.reviewed(self)
		if rules.approval_stale(reviewed):
			# An edit to approved content takes the approval back; it goes for review again. One that
			# was waiting to resume after a pause is Paused again, since some people already have it.
			self.custom_campaign_status = rules.taken_back_status(self.as_dict())
			self.custom_approved_by = None
			self.custom_approved_on = None
			self.custom_approval_hash = None
			self.custom_approved_people = None
			self.custom_reapproval_reason = "; ".join(rules.reapproval_reasons(reviewed))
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

		Under the scheduler it never sends: a campaign starts only when someone presses Start
		sending. ``validate`` refuses a schedule, so one found here was set before that rule or
		around it; it is cleared, with a note on the timeline saying why. Nor does it raise: the
		app's job answers a raise by rolling back, resetting ``email_sent`` and logging an error,
		then tries again the next hour, for ever."""
		if getattr(frappe.flags, "is_scheduler_running", False):
			self.db_set({"schedule_sending": 0, "schedule_send": None})
			self.add_comment(
				"Info",
				frappe.utils.escape_html(
					"The scheduled send did not start, and its schedule was cleared: campaigns are not "
					"scheduled. Once a Marketing Manager has approved it, press Start sending."
				),
			)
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
	def approve_campaign(self, modified=None, fingerprint=None):
		"""Approve the campaign as it stood when the approver opened it, for the people it would go to then.

		``modified`` is the saved version the form showed, and ``fingerprint`` what ``campaign_status``
		gave the form at the same time (``rules.view_fingerprint``). Both must still hold. The fingerprint
		also covers the recipe of each audience that fills one of the campaign's Email Groups and how its
		email is put together (``audiences.reviewed``), neither of which is saved on the Newsletter, so
		``modified`` alone would approve an audience widened while the approver was reading. And it covers
		who the campaign would go to (``sending.outstanding``): the approval records exactly them
		(``custom_approved_people``), so someone added to a group while the approver read is refused
		rather than approved unseen. A form that sends no fingerprint is refused the same way.

		A Paused campaign is approved again the same way, for the people still to get it; *Resume
		sending* then carries on (``sending.start``)."""
		from erpnext_enhancements.marketing.publish import approval

		doc = _saved(self)
		# An approver reviews; they need not be able to edit. The rule checks below decide.
		doc.check_permission("read")
		user = frappe.session.user
		current = rules.approval_hash(audiences.reviewed(doc))
		todo, _consents = sending.outstanding(doc)
		unchanged = (
			bool(modified)
			and str(frappe.utils.get_datetime(modified)) == str(frappe.utils.get_datetime(doc.modified))
			and bool(fingerprint)
			and str(fingerprint) == rules.view_fingerprint(current, todo)
		)
		resuming = rules.status_of(doc.as_dict()) == rules.PAUSED
		problems = rules.approval_problems(
			doc.as_dict(),
			user,
			frappe.get_roles(user),
			approval.browser_request(),
			unchanged,
			audience_editors=audiences.editors_of(doc),
			member_editors=audiences.member_editors(doc),
			people=len(todo),
		)
		_refuse(problems, _("Not approved"))
		doc.db_set(
			{
				"custom_campaign_status": rules.APPROVED,
				"custom_approved_by": user,
				"custom_approved_on": frappe.utils.now(),
				# What was checked against the form's copy, not a second read: an audience saved in
				# between then makes the campaign stale rather than approved.
				"custom_approval_hash": current,
				"custom_approved_people": rules.people_text(todo),
				"custom_reapproval_reason": None,
			}
		)
		if resuming:
			text = (
				f"Approved again by {user}, for the {len(todo)} people still to get it. "
				"Resume sending carries on."
			)
		else:
			text = f"Approved for sending by {user}, to the {len(todo)} people it would go to now."
		doc.add_comment("Info", frappe.utils.escape_html(text))
		return {"status": rules.APPROVED, "people": len(todo)}

	@frappe.whitelist(methods=["POST"])
	def stop_campaign(self, reason=None):
		"""Stop a campaign that has started: sending, paused, or approved again and not yet resumed. What
		is queued and not yet sent is deleted."""
		doc = _saved(self)
		doc.check_permission("write")
		if not rules.stoppable(doc.as_dict()):
			frappe.throw(_(sending.STOP_PROBLEM), title=_("Not stopped"))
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
	reviewed = audiences.reviewed(doc)
	status = rules.status_of(doc.as_dict())
	fingerprint = rules.approval_hash(reviewed)
	would_send = None
	if status in (rules.DRAFT, rules.PAUSED):
		# Who an approval made from this view would cover: the form says how many, and sends back a
		# fingerprint that holds them, so Approve refuses a list that moved while the approver read.
		todo, _consents = sending.outstanding(doc)
		would_send = len(todo)
		fingerprint = rules.view_fingerprint(fingerprint, todo)
	return {
		"status": status,
		"approved_by": doc.get("custom_approved_by"),
		"approved_on": doc.get("custom_approved_on"),
		"stale": rules.approval_stale(reviewed),
		# What an approval made from this view covers; the form sends it back with Approve.
		"fingerprint": fingerprint,
		"would_send": would_send,
		"approved_for": len(rules.people_of(doc.get("custom_approved_people"))),
		# Approved again after a pause: Start sending resumes it.
		"resume": status == rules.APPROVED and bool(doc.get("email_sent")),
		# Why its last approval was taken back, for a Draft or Paused campaign to show its next approver.
		"reapproval_reason": doc.get("custom_reapproval_reason"),
		"audiences": sorted(reviewed.get(rules.AUDIENCE_RECIPES) or {}),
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
