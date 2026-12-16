# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""How a campaign goes out: one email per person, paced, stoppable (v1.927.0).

Sending a Newsletter here never queues the whole list. ``start`` checks the approval and marks
the campaign Sending. ``queue_due_batches`` then runs every ten minutes (hooks.py, the
``"*/10 * * * *"`` cron) and queues one even share of the hourly rate per campaign, inside the
sending window, in Marketing Email Settings. Each run works out who is still to get it from the
database (the Email Groups' members, less anyone the campaign has already tried, as its Campaign
Recipient rows record, less anyone a Contact or Lead says no for), so:

* consent is checked at send time: someone who unsubscribes after the campaign starts is skipped;
* nothing lives in a background queue, so a deploy that empties Redis loses no part of a send;
* a run that fails is logged and the next run picks up where it left off;
* nobody is sent to twice, even after frappe clears the campaign's Email Queue rows
  (``recipients``).

A run and a Stop never overlap: each locks the campaign's row first (``lock_status``).

Each email is rendered for its one recipient (first name, account, their own unsubscribe link),
wrapped in the shell with the campaign footer (the advertisement line, the postal address and the
unsubscribe link), and carries ``List-Unsubscribe`` and ``List-Unsubscribe-Post`` headers for
one-click unsubscribe.

From v1.928.0 the links in the content to the company's website carry the campaign's UTM tags
(``tracking.tag_campaign_links``), each email carries its own signed open pixel
(``tracking.open_url``, naming its Campaign Recipient row, which is why the row is written before
the email is rendered), and ``start`` fills every Campaign Audience the campaign sends to again
before it counts who is left (``audiences.refill_for``).

A campaign stops itself when the mail server refuses too many of its emails
(``rules.stop_reason``), deleting what is still queued. Stopping by hand does the same.

From v1.928.0 *Start sending* and every run also ask the approval rule's audience and Email Group half
again of the person who approved (``approver_conflicts``): an approver who has since added or changed
people in one of its Email Groups takes the approval back.

**Re-approval (v1.928.0).** An approval covers what the approver saw and nothing else: the campaign's
fields, its audiences' recipes, how its email is put together (``render_fingerprint``), and the people
it would have gone to at that moment (``custom_approved_people``). Any change to one of them that came
after takes the approval back (``rules.reapproval_reasons``). Before the campaign starts, it goes back
to Draft (``_take_back_approval``); once it has started, it is Paused (``_pause``). Either way it sends
to nobody else until a Marketing Manager approves it again, and the form and the timeline say what
changed, and who joined, by address. A paused campaign approved again carries on with *Resume sending*
(``start``), without a refill. The safety stops (failures, Always BCC) and *Stop sending* stay final.
"""

import frappe
from frappe import _

from erpnext_enhancements import email_style
from erpnext_enhancements.marketing.email_campaigns import (
	audiences,
	consent,
	links,
	recipients,
	rules,
	tracking,
)

SETTINGS = "Marketing Email Settings"
CAMPAIGN = "Newsletter"


def settings():
	"""Marketing Email Settings, with every blank or out-of-range value held to its default."""
	try:
		raw = frappe.get_cached_doc(SETTINGS).as_dict()
	except Exception:
		raw = None
	return rules.settings_values(raw)


# --- reading the queue ----------------------------------------------------------------------------


def queue_counts(name):
	"""The campaign's Email Queue rows by status."""
	rows = frappe.db.sql(
		"select status, count(*) as n from `tabEmail Queue` "
		"where reference_doctype = %s and reference_name = %s group by status",
		(CAMPAIGN, name),
		as_dict=True,
	)
	return {row.status: int(row.n or 0) for row in rows}


def queued_addresses(name):
	return frappe.db.sql(
		"select r.recipient from `tabEmail Queue Recipient` r "
		"join `tabEmail Queue` q on q.name = r.parent "
		"where q.reference_doctype = %s and q.reference_name = %s",
		(CAMPAIGN, name),
		pluck=True,
	)


def tried(name):
	"""Everyone the campaign has already tried, normalized.

	Its own log, plus its Email Queue rows for a campaign started before the log existed. The queue
	alone is not enough: frappe deletes its rows after 30 days and queues nothing at all for some
	addresses (``recipients``)."""
	found = {rules.normalize_email(a) for a in recipients.logged(name)}
	found |= {rules.normalize_email(a) for a in queued_addresses(name)}
	found.discard("")
	return found


def outstanding(doc):
	"""``(still to queue, {address: consent})``: who the campaign has yet to reach, consent checked now.

	"Already tried" is ``tried``."""
	todo = rules.pending(doc.get_recipients(), tried(doc.name), ())
	records = consent.records_for(todo)
	elsewhere = consent.refusals_elsewhere(todo)
	keep = [
		address
		for address in todo
		if rules.may_receive(
			records.get(address, []),
			group_unsubscribed=elsewhere.get(address) == consent.MEMBER_REFUSAL,
			globally_unsubscribed=elsewhere.get(address) == consent.LIST_REFUSAL,
		)
	]
	return keep, {address: rules.consent_of(records.get(address, [])) for address in keep}


# --- one email ------------------------------------------------------------------------------------


def _content(doc):
	if doc.get("content_type") == "Markdown":
		return frappe.utils.md_to_html(doc.get("message_md") or "")
	if doc.get("content_type") == "HTML":
		return doc.get("message_html") or ""
	return doc.get("message") or ""


def _as_dict(doc):
	return doc.as_dict() if hasattr(doc, "as_dict") else dict(doc)


def _render(text, context):
	"""``text`` rendered as a template, never read as the name of a file.

	``frappe.render_template`` takes one line ending in .html, .txt and the like for a file name
	whatever ``is_path`` says (``rules.looks_like_a_file_name``), and a campaign subject such as
	"Our new menu.txt" would then fail every sending run. Save refuses such text
	(``rules.file_name_problems``); one stored by a path that skipped it gets a line break first, which
	the subject loses again and the HTML does not show."""
	text = text or ""
	if rules.looks_like_a_file_name(text):
		text += "\n"
	return frappe.render_template(text, context, is_path=False)


def _compose(doc, email, person, consent_value, values, unsubscribe_url, row=None, context_doc=None):
	"""``(subject, html)`` of the campaign ``doc`` (a Document or a dict) for ``email``; ``render_for``
	without its check of the unsubscribe link. ``context_doc`` is what ``{{ doc.<field> }}`` reads, the
	campaign's own fields when not given."""
	context = rules.person_context(person, email)
	subject = _render(doc.get("subject"), dict(context))
	subject = " ".join(str(subject).split())
	escaped = {key: frappe.utils.escape_html(value) for key, value in context.items()}
	body = _render(_content(doc), {**escaped, "doc": _as_dict(doc) if context_doc is None else context_doc})
	# Not the newsletter app's add_source: it tags only links to this ERPNext site, which GA4 never
	# sees, with a source of its own. The website's links are the ones worth counting.
	body = tracking.tag_campaign_links(body, doc)
	campaign = {
		"notice": rules.ad_notice(values["advertisement_notice"], consent_value),
		"unsubscribe_url": unsubscribe_url,
	}
	if row:
		campaign["open_url"] = tracking.open_url(row)
	html = email_style.wrap(
		body,
		tagline=True,
		pillar=rules.pillar_key(doc.get("custom_pillar")),
		campaign=campaign,
	)
	return subject, html


def render_for(doc, email, person, consent_value, values, row=None):
	"""``(subject, html)`` of the campaign as ``email`` receives it.

	Merge fields (``rules.person_context``) are escaped for the body and plain in the subject.
	``row`` is the email's Campaign Recipient row, for its open pixel; a test send has none.
	Raises when the wrapped email does not carry its unsubscribe link, because an email without
	one must not go out at all: ``email_style.wrap`` returns the bare body rather than raise."""
	unsubscribe_url = links.page_url(email, doc.get("name"))
	subject, html = _compose(doc, email, person, consent_value, values, unsubscribe_url, row=row)
	if unsubscribe_url.replace("&", "&amp;") not in html:
		frappe.throw(
			_("The campaign email could not be built with its unsubscribe link, so it was not sent.")
		)
	return subject, html


# --- what an approval covers of the email itself (v1.928.0) --------------------------------------

#: The placeholder person the approval's sample email is rendered for. Nothing is sent to it.
SAMPLE_EMAIL = "recipient@example.com"
#: The sample's unsubscribe link. Each real one is signed for its recipient, so it is no part of the email
#: an approver reviews, and a rotated signing key must not take every approval back.
SAMPLE_UNSUBSCRIBE = "https://unsubscribe.example.com/"

#: What of the sending Email Account changes the email a person gets (frappe 16.63.2, ``EMail.validate``
#: and ``get_footer`` in ``frappe/email/email_body.py``): the From address and name, Reply-To, and the
#: footer frappe adds under every email. Always BCC has its own stop (``copied_to``).
ACCOUNT_FIELDS = (
	"name",
	"email_id",
	"always_use_account_email_id_as_sender",
	"always_use_account_name_as_sender_name",
	"add_reply_to_header",
	"footer",
)
#: The two system defaults ``get_footer`` prints under every email.
FOOTER_DEFAULTS = ("email_footer_address", "disable_standard_email_footer")


def _outgoing_account(doc):
	"""The Email Account frappe picks to send the campaign, or None when the lookup fails. The account
	is the one frappe itself picks for the campaign's sender; a lookup that fails here fails frappe's own
	send the same way, before anything goes out."""
	try:
		from frappe.email.doctype.email_account.email_account import EmailAccount

		return EmailAccount.find_outgoing(
			match_by_email=doc.get("send_from") or None, match_by_doctype=CAMPAIGN
		)
	except Exception:
		return None


def _sender_settings(doc):
	account = _outgoing_account(doc)
	found = {}
	if account:
		found = {field: account.get(field) for field in ACCOUNT_FIELDS}
		found["reply_to_addresses"] = [
			(row.get("_name") or "", row.get("email") or "")
			for row in account.get("reply_to_addresses") or []
		]
	return {"account": found, "defaults": {key: frappe.db.get_default(key) for key in FOOTER_DEFAULTS}}


def render_fingerprint(doc):
	"""A digest of the campaign's email as one placeholder person would get it, and of what frappe adds
	to it from the sending Email Account, for the approval fingerprint (``audiences.reviewed``).

	The campaign's own fields are fingerprinted already; this covers what changes the email from
	outside them: the shell this app ships (``templates/emails/_shell.html``), the advertisement notice
	in Marketing Email Settings, which Email Account sends it and that account's sender settings,
	Reply-To addresses and footer, and anything the content reads at render time. An edit to any of
	them after the approval takes it back.

	Left out on purpose: the logo's cache-busting token, which every deploy of this app changes
	(``email_style.logo_url``); each recipient's own unsubscribe link and open pixel; and the fields the
	campaign's actions write (``rules.VOLATILE_FIELDS``). Never raises: content that cannot be rendered
	fingerprints as that, and whatever message the failed render queued for the browser is taken back
	out, or it would open over every save and status read."""
	values = _as_dict(doc)
	context_doc = {
		key: "" if key in rules.VOLATILE_FIELDS or key.startswith("_") else value
		for key, value in values.items()
	}
	log = getattr(getattr(frappe, "local", None), "message_log", None)
	queued = len(log) if isinstance(log, list) else None
	try:
		subject, html = _compose(
			values,
			SAMPLE_EMAIL,
			None,
			rules.NOT_ASKED,
			settings(),
			SAMPLE_UNSUBSCRIBE,
			context_doc=context_doc,
		)
	except Exception as error:
		if queued is not None:
			del log[queued:]
		subject, html = "", f"cannot be rendered: {type(error).__name__}"
	logo = email_style.logo_url()
	if logo:
		html = html.replace(logo, "{logo}")
	return rules.digest({"subject": subject, "html": html, "sender": _sender_settings(values)})


def _send(doc, email, subject, html, test):
	"""Queue (or, for a test, send) one email. Returns what ``frappe.sendmail`` returned: the Email
	Queue document, or an empty list when frappe would not queue the address."""
	frappe.flags.ee_list_unsubscribe = {"recipient": email, "url": links.one_click_url(email, doc.name)}
	try:
		return frappe.sendmail(
			recipients=[email],
			sender=doc.send_from or None,
			reply_to=doc.get("custom_reply_to") or None,
			subject=subject,
			message=html,
			attachments=doc.get_newsletter_attachments(),
			# A test is not part of the campaign: it must not count as queued, or as a failure.
			reference_doctype=None if test else CAMPAIGN,
			reference_name=None if test else doc.name,
			add_unsubscribe_link=0,
			queue_separately=False,
			delayed=not test,
			now=test,
			send_priority=0,
		)
	finally:
		frappe.flags.ee_list_unsubscribe = None


def send_test(doc, user):
	"""The campaign as the person pressing the button would get it, sent to them alone, at once."""
	email = rules.normalize_email(frappe.db.get_value("User", user, "email") or "")
	if not email:
		frappe.throw(_("Your user has no email address to send the test to."))
	person = consent.people([email]).get(email)
	consent_value = rules.consent_of(consent.records_for([email]).get(email, []))
	subject, html = render_for(doc, email, person, consent_value, settings())
	_send(doc, email, rules.test_subject(subject), html, test=True)
	return email


# --- the hook that adds the one-click headers ----------------------------------------------------


class _Unfolded(str):
	"""A header value written out exactly as given. Python's SMTP policy may fold or encode a long
	unbroken value, and an encoded ``List-Unsubscribe`` is one no mail provider can read."""

	def __new__(cls, name, value):
		obj = super().__new__(cls, value)
		obj.name = name
		return obj

	def fold(self, *, policy):
		return f"{self.name}: {self}{policy.linesep}"


def add_list_unsubscribe(email):
	"""``make_email_body_message`` hook: one-click unsubscribe headers on a campaign email.

	frappe's ``email_headers`` cannot set these: it puts ``X-`` in front of every name. So the
	campaign sets ``frappe.flags.ee_list_unsubscribe`` around its own ``sendmail`` call, and this
	acts only when that flag is set and the email has exactly that one recipient and no Cc.

	A Bcc does not stop it: frappe adds the Email Account's "always Bcc" address before this runs.
	A campaign never sends through such an account (``copied_to``), so only *Send a test to me* can
	arrive here with one, and that copy carries the tester's own link."""
	wanted = getattr(frappe.flags, "ee_list_unsubscribe", None)
	if not wanted:
		return
	to = [rules.normalize_email(r) for r in (getattr(email, "recipients", None) or [])]
	if to != [wanted.get("recipient")] or getattr(email, "cc", None):
		return
	url = wanted.get("url") or ""
	if not rules.header_value_ok(url):
		return
	for name, value in (
		("List-Unsubscribe", f"<{url}>"),
		("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
	):
		if name in email.msg_root:
			del email.msg_root[name]
		email.msg_root[name] = _Unfolded(name, value)


# --- the campaign's life --------------------------------------------------------------------------


def copied_to(doc):
	"""The address the campaign's Email Account copies every email to (its *Always BCC*), or "".

	frappe adds that address to every email the account sends (``QueueBuilder.prepare_email_content``,
	frappe 16.63.2), as a copy of the very message the person gets: their own signed Unsubscribe
	link and one-click headers included. Anyone pressing Unsubscribe in that mailbox, or a mail
	client that does it for them, would unsubscribe the customer. So a campaign does not start, and
	a sending one stops, while it is set. The account is the one frappe itself picks for the
	campaign's sender. A lookup that fails reads as no copy: frappe's own send would then fail on
	the same lookup before anything went out."""
	account = _outgoing_account(doc)
	return str((account.get("always_bcc") if account else "") or "").strip()


def _note(doc, text):
	doc.add_comment("Info", frappe.utils.escape_html(text))


def approver_conflicts(doc):
	"""Why the campaign's approval no longer holds for who receives it; empty means it holds.

	``approve_campaign`` refuses an approver who wrote or last saved one of its audiences, or added or
	changed people in one of its Email Groups. Nothing stops them doing either after approving, and
	each run sends to the groups' members as they stand then, so the same question is asked again of
	``custom_approved_by`` at *Start sending* and on every run (``rules.approver_problems``)."""
	return rules.approver_problems(
		doc.get("custom_approved_by"), audiences.editors_of(doc), audiences.member_editors(doc)
	)


def _refill_note(refill):
	if not refill:
		return ""
	return (
		f" Refilled from its audiences: {refill.get('added', 0)} added and {refill.get('removed', 0)} removed "
		"since their last fill."
	)


def _withdraw(doc, status, reasons):
	"""Take the campaign's approval back, leaving it ``status`` with ``reasons`` for the form to show.

	``modified`` and ``modified_by`` are left alone: whoever made the latest change may not approve, and
	neither pressing *Start sending* nor a sending run is a change to the campaign. Written as the press,
	a third Marketing Manager who happened to press it could no longer approve the campaign it sent back."""
	reason = "; ".join(reasons)
	doc.db_set(
		{
			"custom_campaign_status": status,
			"custom_approved_by": None,
			"custom_approved_on": None,
			"custom_approval_hash": None,
			"custom_approved_people": None,
			"custom_reapproval_reason": reason,
		},
		update_modified=False,
	)
	return reason


def _take_back_approval(doc, reasons, refill=None):
	"""Return an approved campaign to Draft, or to Paused if it had started and was waiting to resume,
	because ``reasons`` hold (``rules.reapproval_reasons``), saying so on its timeline and to the person
	pressing *Start sending*. Not a raise: that would roll the change of status back too, and the
	campaign would stay approved for something nobody approved, with no way to ask for another approval.
	The refill it did is kept, so the next approval sees the list as the recipes now find it."""
	resuming = bool(doc.get("email_sent"))
	reason = _withdraw(doc, rules.taken_back_status(doc.as_dict()), reasons)
	text = (
		f"{'Not resumed' if resuming else 'Not started'}, and the approval was taken back: {reason}."
		f"{_refill_note(refill)} It needs approving again before it can "
		f"{'carry on' if resuming else 'start'}."
	)
	_note(doc, text)
	frappe.msgprint(
		frappe.utils.escape_html(text), title=_("Not resumed" if resuming else "Not sent"), indicator="red"
	)


def _pause(doc, reasons):
	"""A sending run found the approval no longer covers what the campaign would send: it sends nothing
	more until a Marketing Manager approves it again. What earlier runs queued still goes out: those
	emails are what was approved, to people it covered."""
	reason = _withdraw(doc, rules.PAUSED, reasons)
	_note(
		doc,
		f"Paused, and the approval was taken back: {reason}. Nobody else gets it until a Marketing Manager "
		"approves it again; then Resume sending carries on, or Stop sending ends it.",
	)


def start(doc):
	"""Mark an approved campaign Sending, and return it as it was read under the lock. The cron job
	does the queueing.

	The campaign is locked and read again before anything is checked. ``doc`` is the caller's copy,
	and a save can land between that read and this write: an edit to the approved content, which
	takes the approval back to Draft. Writing Sending over it would have the job send the edited,
	unapproved content. Under the lock, a save that comes later waits for it, then finds a Sending
	campaign and is refused (``rules.edit_problem``); one that came first is what this reads.
	``run_one`` checks the approval again on every run.

	A campaign changed since its approval in a way no save shows (an audience's recipe, how its email
	is put together) has the approval taken back here, before anything else (``_take_back_approval``).

	It does not start while the campaign's Email Account copies every email elsewhere
	(``copied_to``).

	The campaign's audiences are filled again under the same lock, so it goes to who each recipe
	finds today. That holds the row for as long as the fill takes (its address checks stop at
	``audiences.REFILL_MX_DEADLINE``); a sending run on the same campaign waits for it.

	Then the approval is asked whether it covers everyone the campaign would now go to, after the
	refill: anyone it does not cover (``rules.joined_since_approval``), or an approver who has since
	decided who receives it (``approver_conflicts``), takes it back, with the refill kept and the
	timeline saying who joined. The next approval covers them, and *Start sending* then finds nothing
	new unless the records moved again.

	A campaign paused and approved again (Approved, ``email_sent``) resumes here: the same checks,
	without a refill, and without starting the count again."""
	lock_status(doc.name)
	doc = frappe.get_doc(CAMPAIGN, doc.name)
	resuming = bool(doc.get("email_sent"))
	reviewed = audiences.reviewed(doc)
	if rules.status_of(reviewed) == rules.APPROVED and rules.content_unapproved(reviewed):
		# Before the refill: a campaign that needs approving again never pays for a fill.
		_take_back_approval(doc, rules.reapproval_reasons(reviewed))
		return doc
	problems = rules.send_problems(reviewed, settings()["enabled"])
	if copied_to(doc):
		problems.append(rules.COPIED_PROBLEM)
	if problems:
		frappe.throw("<br>".join(frappe.utils.escape_html(p) for p in problems), title=_("Not sent"))
	refill = {}
	if not resuming:
		audiences.refill_for(doc, tally=refill)
	todo, _consents = outstanding(doc)
	joined = rules.joined_since_approval(todo, doc.get("custom_approved_people"))
	reasons = rules.reapproval_reasons(reviewed, joined, approver_conflicts(doc))
	if reasons:
		_take_back_approval(doc, reasons, refill)
		return doc
	if not todo:
		frappe.throw(_("Nobody on this campaign's Email Groups can receive it."), title=_("Not sent"))
	if resuming:
		doc.db_set(
			{
				"custom_campaign_status": rules.SENDING,
				"total_recipients": len(tried(doc.name) | set(todo)),
				"schedule_sending": 0,
			}
		)
		_note(
			doc, f"Sending resumed for the {len(todo)} recipients still to get it, by {frappe.session.user}."
		)
		return doc
	doc.db_set(
		{
			"custom_campaign_status": rules.SENDING,
			"email_sent": 1,
			"email_sent_at": frappe.utils.now(),
			"total_recipients": len(todo),
			"schedule_sending": 0,
		}
	)
	# The approval covered the recipes, and the people they found then; the timeline says how far the
	# list moved between the last fill and the start.
	_note(doc, f"Sending started for {len(todo)} recipients by {frappe.session.user}.{_refill_note(refill)}")
	return doc


def lock_status(name):
	"""Lock the campaign's row and return its status as committed right now.

	A run and a Stop must not overlap: a run that read Sending before a Stop committed would queue
	the rest of its batch for a campaign that is now stopped. MariaDB keeps a transaction's snapshot
	from its first plain read, and a read taken before waiting on the lock would miss what the other
	side committed meanwhile; so the transaction is committed first, the lock is the very next
	statement, and ``for update`` reads the latest committed row."""
	frappe.db.commit()
	rows = frappe.db.sql(
		"select custom_campaign_status from `tabNewsletter` where name = %s for update", (name,)
	)
	return rows[0][0] if rows else None


def _delete_unsent(name):
	"""Delete the campaign's queued, unsent emails; returns their Email Queue names."""
	unsent = frappe.db.sql(
		"select name from `tabEmail Queue` where reference_doctype = %s and reference_name = %s "
		"and status = 'Not Sent' for update",
		(CAMPAIGN, name),
		pluck=True,
	)
	if unsent:
		frappe.db.delete("Email Queue Recipient", {"parent": ("in", unsent)})
		frappe.db.delete("Email Queue", {"name": ("in", unsent), "status": "Not Sent"})
	return list(unsent)


STOP_PROBLEM = "Only a campaign that is sending, or paused for a new approval, can be stopped."


def stop(doc, reason, locked=False):
	"""Stop a campaign for good: nothing more is queued, and what is queued and unsent is deleted.

	``locked`` when the caller already holds the campaign's row lock (the sending run). A paused
	campaign, or one approved again and not yet resumed, can be stopped too (``rules.stoppable``)."""
	if not locked:
		status = lock_status(doc.name)
		if not rules.stoppable({"custom_campaign_status": status, "email_sent": doc.get("email_sent")}):
			frappe.throw(_(STOP_PROBLEM), title=_("Not stopped"))
	deleted = _delete_unsent(doc.name)
	recipients.stopped(deleted)
	doc.db_set({"custom_campaign_status": rules.STOPPED, "custom_stopped_reason": reason})
	_note(doc, f"Stopped: {reason}. {len(deleted)} queued emails were deleted before they went out.")
	return len(deleted)


def _finish(doc):
	doc.db_set("custom_campaign_status", rules.SENT)
	_note(doc, "Sent to everyone on the campaign who can receive it.")


def run_one(name, values, budget):
	"""One run for one Sending campaign, holding its row lock. Returns how many emails it queued.

	The safety stops come first (Always BCC, too many failures): they are final, and delete what is
	queued. Then the approval is asked whether it still covers what the run would send: the campaign's
	fields, recipes and email (``rules.content_unapproved``), who it would go to now
	(``rules.joined_since_approval``), and its approver (``approver_conflicts``). If not, it pauses
	(``_pause``) before queueing anything."""
	if lock_status(name) != rules.SENDING:
		return 0
	doc = frappe.get_doc(CAMPAIGN, name)
	if copied_to(doc):
		# Set on the account after the campaign started: nothing more goes out through it.
		stop(doc, rules.COPIED_PROBLEM, locked=True)
		return 0
	recipients.sync(name)
	counts = queue_counts(name)
	reason = rules.stop_reason(counts, values["max_failure_percent"], values["failure_check_after"])
	if reason:
		stop(doc, reason, locked=True)
		return 0
	todo, consents = outstanding(doc)
	# Sending says an approval was checked once; this asks whether it still covers this run. A fill by
	# hand after a recipe change, an edited shell or footer, or someone added to a group would otherwise
	# go out to people, or in a form, nobody approved.
	reasons = rules.reapproval_reasons(
		audiences.reviewed(doc),
		rules.joined_since_approval(todo, doc.get("custom_approved_people")),
		approver_conflicts(doc),
	)
	if reasons:
		_pause(doc, reasons)
		return 0
	if rules.finished(len(todo), counts):
		_finish(doc)
		return 0
	batch = todo[: max(budget, 0)]
	if not batch:
		return 0
	people = consent.people(batch)
	for email in batch:
		# The row first: whatever frappe does with the email, the address is not tried again, and the
		# open pixel names it. A render that raises rolls the whole run back, row included.
		row = recipients.start_row(doc, email, people.get(email))
		subject, html = render_for(doc, email, people.get(email), consents.get(email), values, row=row)
		recipients.queued_as(row, _send(doc, email, subject, html, test=False))
	return len(batch)


def _sending_campaigns():
	try:
		if not frappe.db.has_column(CAMPAIGN, "custom_campaign_status"):
			return []
	except Exception:
		# No Newsletter table: the newsletter app is not installed on this site.
		return []
	return frappe.get_all(
		CAMPAIGN,
		filters={"custom_campaign_status": rules.SENDING},
		order_by="custom_approved_on asc",
		pluck="name",
	)


def queue_due_batches():
	"""The ten-minute job. Outside the window, or while sending is off, it still stops a campaign
	that is failing and closes one that has finished; it only queues nothing."""
	names = _sending_campaigns()
	if not names:
		return
	values = settings()
	now = frappe.utils.now_datetime()
	open_now = values["enabled"] and rules.in_window(
		now.hour, values["send_window_start"], values["send_window_end"]
	)
	budget = rules.batch_size(values["hourly_rate"]) if open_now else 0
	for name in names:
		try:
			budget -= run_one(name, values, budget)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Email campaigns: a sending run failed", reference_doctype=CAMPAIGN, reference_name=name
			)
