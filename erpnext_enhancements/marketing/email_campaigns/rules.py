# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email campaigns: every rule that needs no database (v1.931.0).

Pure: no frappe import, so the bench-free suite (``tests/test_email_campaigns.py``) reaches every
rule here. ``consent.py``, ``sending.py`` and ``newsletter.py`` hold the parts that read and write.

The design is option M1 of ``docs/email-templates-plan.md``, part 1, picked by the operations
manager on 2026-12-15 with audience (a): people the company already does business with, opt-out.
"""

import datetime
import hashlib
import hmac
import json
import math

# --- consent ------------------------------------------------------------------------------------

NOT_ASKED = "Not asked"
SUBSCRIBED = "Subscribed"
UNSUBSCRIBED = "Unsubscribed"
#: The Select's options, default first (a Select with no default takes its first option).
CONSENT_VALUES = (NOT_ASKED, SUBSCRIBED, UNSUBSCRIBED)

#: Where a change of consent came from, stored beside it with the time.
SOURCE_STAFF = "Staff edit"
SOURCE_BOX = "Unsubscribed box"
SOURCE_LINK = "Unsubscribe page"
SOURCE_ONE_CLICK = "One-click unsubscribe"
SOURCE_IMPORT = "Data Import"
#: An unsubscribe the person made themselves, from a campaign email. Only they can take it back.
SELF_SOURCES = (SOURCE_LINK, SOURCE_ONE_CLICK)


def reconcile(before_value, before_box, value, box):
	"""``(value, box)`` after keeping the stock ``unsubscribed`` box in step with the consent field.

	Unsubscribed and a ticked box are the same fact, stated twice: Lead and Contact had the box
	before this field existed, and ERPNext's Email Campaign reads it. A change to the field wins
	and sets the box. A change to the box alone moves the field: ticked is Unsubscribed, unticked
	takes an Unsubscribed field back to Not asked (unticking records no consent).

	When neither moved but they disagree (a box ticked before the field existed: the new column
	reads Not asked on every existing row), the refusal wins."""
	before_value = before_value or NOT_ASKED
	value = value if value in CONSENT_VALUES else NOT_ASKED
	box = 1 if box else 0
	if value != before_value:
		return value, 1 if value == UNSUBSCRIBED else 0
	if box != (1 if before_box else 0):
		if box:
			return UNSUBSCRIBED, 1
		return (NOT_ASKED if value == UNSUBSCRIBED else value), 0
	if box or value == UNSUBSCRIBED:
		return UNSUBSCRIBED, 1
	return value, box


def consent_edit(before, asked_value, asked_box, importing=False):
	"""What a staff save or a Data Import may do to one Contact's or Lead's consent:
	``(value, box, source, problem)``.

	``before`` is the stored record as ``{"value", "box", "source"}``, or None for a new one.
	``source`` is what to stamp beside a change (with the time, and no IP), or None when the consent
	did not change; the stored date, source and IP then stand, whatever the request carried, because
	those three are written by a change of consent and never by a form or a sheet.

	Two changes are refused, because each speaks for the person without asking them:

	* taking back an unsubscribe the person made themselves (the unsubscribe page or their mail
	  provider's one-click button, ``SELF_SOURCES``): unticking the box, or setting the field to
	  anything else, in the form or through an import with an old column;
	* setting Subscribed. An opt-in is the person's own act, and it is what drops the advertisement
	  line from a campaign's footer (``ad_notice``), so nobody may record one on their behalf.

	A refusal by staff (the field or the box) can still be undone by staff: it records nobody's
	request but their own."""
	before = before or {}
	before_value = before.get("value") or NOT_ASKED
	value, box = reconcile(before_value, before.get("box"), asked_value, asked_box)
	if value == before_value:
		return value, box, None, None
	if before_value == UNSUBSCRIBED and before.get("source") in SELF_SOURCES:
		return (
			before_value,
			1,
			None,
			f"This person unsubscribed from marketing emails themselves ({before.get('source')}), so it "
			"stays Unsubscribed: only they can take that back.",
		)
	if value == SUBSCRIBED:
		return (
			before_value,
			1 if before_value == UNSUBSCRIBED else 0,
			None,
			"Only the person can subscribe to marketing emails. Leave it at Not asked: campaigns still "
			"reach them, with the line that says the email is an advertisement.",
		)
	if importing:
		source = SOURCE_IMPORT
	else:
		source = SOURCE_STAFF if (asked_value or NOT_ASKED) != before_value else SOURCE_BOX
	return value, box, source, None


def may_receive(records, group_unsubscribed=False, globally_unsubscribed=False):
	"""Whether a campaign may go to an address, under audience (a): opt-out.

	``records`` are the address's Contacts and Leads as ``{"value", "box"}``. One that says
	Unsubscribed, or has the box ticked, refuses the address for all of them: the person asked once,
	and which record the campaign found them through is our business, not theirs. An Email Group
	Member's own unsubscribe and frappe's global Email Unsubscribe refuse it too."""
	if group_unsubscribed or globally_unsubscribed:
		return False
	return not any(r.get("value") == UNSUBSCRIBED or r.get("box") for r in records)


def consent_of(records):
	"""One answer for an address from all its records: a refusal anywhere wins, then a yes anywhere."""
	if not may_receive(records):
		return UNSUBSCRIBED
	if any(r.get("value") == SUBSCRIBED for r in records):
		return SUBSCRIBED
	return NOT_ASKED


def ad_notice(notice, consent):
	"""The footer's advertisement line for one recipient.

	CAN-SPAM asks a commercial email to say it is an advertisement unless the person opted in, so a
	Subscribed recipient gets no line and everyone else gets the settings' wording."""
	if consent == SUBSCRIBED:
		return ""
	return (notice or "").strip()


def normalize_email(value):
	"""An address as campaigns key it: trimmed and lower case. Empty for anything else."""
	if not isinstance(value, str):
		return ""
	value = value.strip().lower()
	if not value or len(value) > 254 or "@" not in value or any(c.isspace() for c in value):
		return ""
	return value


# --- the campaign's life ------------------------------------------------------------------------

DRAFT = "Draft"
APPROVED = "Approved"
SENDING = "Sending"
#: A campaign that had started sending when its approval was taken back (v1.932.0): it sends to nobody
#: else until a Marketing Manager approves it again, and then *Resume sending* carries on.
PAUSED = "Paused"
SENT = "Sent"
STOPPED = "Stopped"
CAMPAIGN_STATUSES = (DRAFT, APPROVED, SENDING, PAUSED, SENT, STOPPED)

#: Written only by the campaign's actions (approve, send, stop) and the sending job.
CAMPAIGN_FIELDS = (
	"custom_campaign_status",
	"custom_approved_by",
	"custom_approved_on",
	"custom_approval_hash",
	"custom_stopped_reason",
	# v1.932.0: who the approval covers, and why the last one was taken back.
	"custom_approved_people",
	"custom_reapproval_reason",
)
#: What an approver reviews. A change to any of them after approval takes the approval back.
REVIEWED_FIELDS = (
	"subject",
	"content_type",
	"message",
	"message_md",
	"message_html",
	"sender_name",
	"sender_email",
	"send_from",
	"custom_reply_to",
	"custom_pillar",
	# The UTM Campaign the website links are tagged with (``tracking.campaign_tag``, v1.932.0).
	"campaign",
)
#: Same rule for the Newsletter's two tables: the audience and the attachments.
REVIEWED_TABLES = {"email_group": "email_group", "attachments": "attachment"}
#: What the campaign's actions, the sending job and frappe write on their own, blanked in the sample email
#: the approval fingerprints (``sending.render_fingerprint``). Content that printed one of them, through
#: ``{{ doc.<field> }}``, would otherwise never match its own approval.
VOLATILE_FIELDS = (
	*CAMPAIGN_FIELDS,
	"creation",
	"modified",
	"modified_by",
	"email_sent",
	"email_sent_at",
	"total_recipients",
	"total_views",
	"schedule_sending",
	"schedule_send",
)

#: Where ``approval_hash`` finds the recipes of the campaign's audiences (``audiences.reviewed``).
AUDIENCE_RECIPES = "_audience_recipes"
#: Where it finds the digest of how the campaign's email is put together (``sending.render_fingerprint``).
RENDERED = "_rendered"

APPROVER_ROLE = "Marketing Manager"

#: Hex digits kept of each part's sha256. Change detection, not a secret: 80 bits is plenty, and the three
#: parts fit the 140 characters of the fingerprint's Data field.
DIGEST_LENGTH = 20

#: The parts of an approval fingerprint, in the order it writes them, each with the reason a campaign
#: needs approving again gives when that part has changed (``reapproval_reasons``).
APPROVAL_PARTS = {
	"content": (
		"its subject, content, sender, reply-to, pillar, UTM campaign, Email Groups or attachments changed "
		"after the approval"
	),
	"audiences": (
		"an audience that fills one of its Email Groups was added, deleted or given another recipe after "
		"the approval"
	),
	"render": (
		"how its email is put together changed after the approval: the email design, the advertisement "
		"notice in Marketing Email Settings, the sending Email Account's address, sender settings, "
		"reply-to or footer, or something its content reads as it is rendered"
	),
}


def digest(value):
	"""A short sha256 of ``value`` as JSON, for the approval fingerprint's parts."""
	blob = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
	return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:DIGEST_LENGTH]


def approval_parts(doc):
	"""``{part: digest}`` of everything an approver reviewed on ``doc`` (a dict), by ``APPROVAL_PARTS``."""
	reviewed = {f: doc.get(f) or "" for f in REVIEWED_FIELDS}
	for table, field in REVIEWED_TABLES.items():
		reviewed[table] = sorted(str((row or {}).get(field) or "") for row in (doc.get(table) or []))
	parts = {"content": digest(reviewed)}
	# Who the audiences find is part of what was approved: Start sending fills their groups again
	# from the recipes as they stand then. Added only when there are any, so a campaign without an
	# audience keeps the fingerprint it had.
	if doc.get(AUDIENCE_RECIPES):
		parts["audiences"] = digest(doc.get(AUDIENCE_RECIPES))
	if doc.get(RENDERED):
		parts["render"] = str(doc.get(RENDERED))[:DIGEST_LENGTH]
	return parts


def approval_hash(doc):
	"""A fingerprint of everything an approver reviewed on ``doc`` (a dict): ``part=digest`` for each part,
	so that when it no longer matches, ``changed_parts`` can say what moved."""
	return " ".join(f"{part}={value}" for part, value in approval_parts(doc).items())


def _parts_of(fingerprint):
	parts = {}
	for token in str(fingerprint or "").split():
		part, _, value = token.partition("=")
		if part and value:
			parts[part] = value
	return parts


def changed_parts(stored, current):
	"""The parts (``APPROVAL_PARTS``) in which two approval fingerprints differ, in their order. A part
	present in one and not the other has changed: an audience added or deleted, for one."""
	before, now = _parts_of(stored), _parts_of(current)
	return [part for part in APPROVAL_PARTS if before.get(part) != now.get(part)]


# --- who an approval covers (v1.932.0) ----------------------------------------------------------

#: How many of the people an approval did not cover a reason names before it says "and N more".
SHOWN_PEOPLE = 10


def people_text(addresses):
	"""``addresses`` as an approval records them: normalized, one to a line, sorted, no duplicates."""
	return "\n".join(sorted({normalize_email(a) for a in addresses or ()} - {""}))


def people_of(text):
	"""The addresses an approval recorded (``people_text``)."""
	return {normalize_email(line) for line in str(text or "").splitlines()} - {""}


def joined_since_approval(todo, approved_text):
	"""Who the campaign would send to now (``todo``) whom its approval did not cover, sorted.

	An approval covers the people the campaign would have gone to when it was given. Anyone else has
	joined since: added to one of its Email Groups by a refill, a fill, an import or by hand, given a
	member's address, or agreed to campaigns after refusing. Leaving, unsubscribing and refusing only
	take people off, and are never a reason to approve again."""
	approved = people_of(approved_text)
	return sorted({normalize_email(a) for a in todo or ()} - approved - {""})


def joined_reason(joined):
	shown = ", ".join(joined[:SHOWN_PEOPLE])
	more = len(joined) - SHOWN_PEOPLE
	who = "1 person" if len(joined) == 1 else f"{len(joined)} people"
	return f"{who} would now receive it whom the approval did not cover: {shown}" + (
		f" and {more} more" if more > 0 else ""
	)


def view_fingerprint(fingerprint, addresses):
	"""What the form is given to send back with *Approve*: the approval fingerprint, and who the campaign
	would go to as the approver sees it. So an approval never covers someone added while they read."""
	return f"{fingerprint} people={digest(people_text(addresses))}"


def reapproval_reasons(doc, joined=(), conflicts=()):
	"""Why the approval of ``doc`` (as ``audiences.reviewed`` gives it) no longer covers what it would send;
	empty means it does. ``joined`` is ``joined_since_approval``; ``conflicts`` is ``approver_problems``."""
	reasons = []
	stored = doc.get("custom_approval_hash")
	if not stored:
		reasons.append("it has no approval on record")
	else:
		changed = changed_parts(stored, approval_hash(doc))
		if "content" in changed and "render" in changed:
			# The sample email is rendered from the content, so an edit to the content moves it too: the
			# edit is the reason, and the approver reviews the whole email again in any case.
			changed.remove("render")
		reasons += [APPROVAL_PARTS[part] for part in changed]
	if joined:
		reasons.append(joined_reason(list(joined)))
	reasons.extend(conflicts or ())
	return reasons


#: The endings frappe 16.63.2 takes for a template file's name (``frappe.utils.jinja.guess_is_path``).
FILE_ENDINGS = ("html", "css", "scss", "py", "md", "json", "js", "xml", "txt")


def looks_like_a_file_name(text):
	"""Whether frappe would take ``text`` for the name of a template file rather than a template.

	``frappe.render_template`` asks ``guess_is_path`` first, whatever its ``is_path`` argument says:
	one line, with a dot, whose last part is one of ``FILE_ENDINGS``. Such text is not rendered as
	written. frappe's own function decides when frappe can be imported; the copy serves the
	bench-free tests."""
	text = str(text or "")
	try:
		from frappe.utils.jinja import guess_is_path
	except Exception:
		return "\n" not in text and "." in text and text.rsplit(".")[-1] in FILE_ENDINGS
	return bool(guess_is_path(text))


FILE_NAME_PROBLEM = (
	"The {0} looks like a file name (it ends in “.{1}”), and ERPNext would not send it as written. "
	"Change the ending, or add a word after it."
)


def file_name_problems(doc):
	"""Why the campaign's subject or content would not be rendered as written, as messages.

	The content is the field its ``content_type`` sends as it stands (``sending._content``);
	Markdown is converted to HTML first, which wraps it in a tag, so it is never taken for a file."""
	content = {"HTML": "message_html", "Markdown": None}.get(doc.get("content_type"), "message")
	problems = []
	for field, label in (("subject", "subject"), (content, "content")):
		value = doc.get(field) if field else ""
		if looks_like_a_file_name(value):
			problems.append(FILE_NAME_PROBLEM.format(label, str(value).rsplit(".")[-1]))
	return problems


def status_of(doc):
	return doc.get("custom_campaign_status") or DRAFT


def started(doc):
	"""Whether the campaign has begun sending. It has once *Start sending* marked it, and still has while it
	is paused for a new approval, or approved again and waiting for *Resume sending*."""
	status = status_of(doc)
	return status in (SENDING, PAUSED, SENT, STOPPED) or (status == APPROVED and bool(doc.get("email_sent")))


def stoppable(doc):
	"""Whether *Stop sending* may end the campaign: it has started and is neither sent nor stopped."""
	status = status_of(doc)
	return status in (SENDING, PAUSED) or (status == APPROVED and bool(doc.get("email_sent")))


def taken_back_status(doc):
	"""Where a campaign goes when its approval is taken back: Draft if it never started, Paused once it has."""
	return PAUSED if doc.get("email_sent") else DRAFT


def _person(value):
	"""A user id as the rules compare it: case and surrounding spaces are not a different person."""
	return str(value or "").strip().lower()


def owner_change_problem(before_owner, after_owner):
	"""Why a save may not go through because it changes who created the campaign, or None.

	``owner`` decides who may approve: never the author (``approval_problems``). Frappe sets it only
	on insert; on an update it writes whatever the request carried (``PUT /api/resource``,
	``frappe.client.save``, ``savedocs``), so an author could hand their campaign to someone else
	and approve it themselves. Refused for everyone, as the Knowledge Base refuses it
	(``knowledge_base/workflow.owner_change_problem``). Case and surrounding spaces alone are not
	a change, and ``approval_problems`` compares the same way."""
	if _person(before_owner) == _person(after_owner):
		return None
	return (
		f"This campaign was created by {before_owner or 'nobody recorded'}, and who created a campaign "
		"cannot be changed: it decides who may approve it."
	)


def member_owner_problem(before_owner, after_owner):
	"""Why a save of an Email Group Member may not go through because it changes who added the member, or
	None.

	``owner`` and ``modified_by`` of a campaign's members decide who may approve it, and who may keep it
	approved while it sends (``approval_problems``, ``approver_problems``). frappe writes ``owner`` from
	the request on an update, as it does for a campaign (``owner_change_problem``), so whoever added
	someone could hand the row to a colleague, let anyone else save it once, and be gone from it."""
	if _person(before_owner) == _person(after_owner):
		return None
	return (
		f"This member was added by {before_owner or 'nobody recorded'}, and who added a member cannot be "
		"changed: it decides who may approve a campaign that sends to its Email Group."
	)


def audience_owner_problem(before_owner, after_owner):
	"""The same for a Campaign Audience: who wrote a recipe keeps them from approving a campaign that sends
	to it (``approval_problems``)."""
	if _person(before_owner) == _person(after_owner):
		return None
	return (
		f"This audience was created by {before_owner or 'nobody recorded'}, and who created an audience "
		"cannot be changed: it decides who may approve a campaign that sends to it."
	)


SCHEDULE_PROBLEM = (
	"Campaigns are not scheduled: one starts only when someone presses Start sending, after a Marketing "
	"Manager has approved it. Untick Schedule sending."
)

# Why a campaign does not start, or stops, while its Email Account copies every email elsewhere.
# Lower case: it is one item of ``send_problems``' list and the reason in "Stopped: ...".
COPIED_PROBLEM = (
	"its Email Account copies every email to another address (Always BCC), and each copy would carry "
	"the person's own Unsubscribe link: clear Always BCC on the account, or send from another one"
)


def content_unapproved(doc):
	"""True when a campaign's content is not what was approved: no fingerprint, or another one.

	The sending job asks this of every Sending campaign on every run, because the status alone does
	not prove the content: Sending was written by ``start`` after an approval it checked, and nothing
	that came later may change what goes out."""
	return not doc.get("custom_approval_hash") or doc.get("custom_approval_hash") != approval_hash(doc)


def approval_problems(
	doc, user, roles, browser, unchanged, audience_editors=(), member_editors=(), people=None
):
	"""Why ``user`` cannot approve the campaign ``doc``; empty means they can.

	The Social Post rule (``marketing/publish/workflow.py``), applied to email: a Marketing Manager,
	from a signed-in browser, never the author or the last editor, and only the version they opened.

	``audience_editors`` holds ``{"audience", "owner", "modified_by"}`` for each audience whose recipe
	the campaign sends to (``audiences.editors_of``). The recipe decides who receives the campaign and
	the approval covers it, so the person who wrote it, or saved it last, is an author of the campaign
	too: a Newsletter Manager may edit an audience, and an approver who widened one would otherwise be
	the only person to have seen the wider list.

	``member_editors`` holds ``{"email_group", "people"}`` for each Email Group the campaign sends to
	(``audiences.member_editors``): everyone who added or last changed one of its members. Each run sends
	to the members as they stand, and a group outlives a deleted audience, so filling a group, or adding
	people to it, decides who receives the campaign as much as writing a recipe does.

	A Paused campaign is approved again the same way (v1.932.0). ``people`` is how many it would go to
	now; a Draft that would go to nobody is not approved, because the approval covers exactly them
	(``joined_since_approval``) and the fill it is waiting for would take it back at once.
	"""
	problems = []
	if APPROVER_ROLE not in roles:
		problems.append("only a Marketing Manager can approve a campaign")
	if not browser:
		problems.append(
			"approvals are made from a signed-in browser; API keys, tokens and background jobs cannot approve"
		)
	status = status_of(doc)
	if status not in (DRAFT, PAUSED):
		problems.append(f"it is {status}, not Draft or Paused")
	elif status == DRAFT and doc.get("email_sent"):
		problems.append("it has already been sent")
	elif status == DRAFT and people is not None and not people:
		problems.append(
			"nobody on its Email Groups can receive it yet: fill its audience, or add people to its Email "
			"Groups, then approve it"
		)
	# Compared as ``owner_change_problem`` compares: a save may store the owner re-spelled (case,
	# spaces), and an exact match would then take the author for someone else.
	if _person(user) == _person(doc.get("owner")):
		problems.append("you wrote it, so someone else must approve it")
	elif _person(user) == _person(doc.get("modified_by")):
		problems.append("you made the latest change to it, so someone else must approve it")
	for decided, name in _decided_by(user, audience_editors, member_editors):
		problems.append(f"you {decided} {name}, so someone else must approve it")
	if not unchanged:
		problems.append("it changed after you opened it; reload it and review it again")
	return problems


def _decided_by(person, audience_editors=(), member_editors=()):
	"""``[(what, name)]``: each part of who receives a campaign that ``person`` decided, as the approval
	rule counts it. Nothing for an empty ``person``: no row's blank owner is anybody."""
	me = _person(person)
	if not me:
		return []
	found = []
	for editor in audience_editors or ():
		audience = editor.get("audience")
		if me == _person(editor.get("owner")):
			found.append(("wrote its audience", audience))
		elif me == _person(editor.get("modified_by")):
			found.append(("made the latest change to its audience", audience))
	for group in member_editors or ():
		if me in {_person(other) for other in group.get("people") or ()}:
			found.append(("added or changed people in its Email Group", group.get("email_group")))
	return found


def approver_problems(approver, audience_editors=(), member_editors=()):
	"""Why the approval a campaign rests on no longer holds for who receives it; empty means it holds.

	The approval rule's audience and Email Group half, asked again of the person who approved, when
	*Start sending* is pressed and on every sending run. Approving checks them once; nothing stops an
	approver from adding people to the campaign's Email Group afterwards, by hand, by an import or
	through a group no audience fills, and each run sends to the members as they stand then. Their
	approval would then cover a list only they had seen."""
	return [
		f"its approver, {approver}, {decided} {name}"
		for decided, name in _decided_by(approver, audience_editors, member_editors)
	]


def send_problems(doc, enabled):
	"""Why the campaign ``doc`` cannot start sending; empty means it can."""
	problems = []
	if not enabled:
		problems.append("campaign sending is turned off in Marketing Email Settings")
	status = status_of(doc)
	if status != APPROVED:
		problems.append(
			"it needs a Marketing Manager's approval first" if status == DRAFT else f"it is {status}"
		)
	elif doc.get("custom_approval_hash") != approval_hash(doc):
		problems.append("it changed after it was approved; it needs approving again")
	# Approved with email_sent is a campaign paused and approved again: Start sending resumes it.
	if doc.get("email_sent") and status != APPROVED:
		problems.append("it has already been sent")
	return problems


def _plain(value):
	"""A stored value and the form's copy of it, made comparable.

	The database hands back a datetime where the form posts the same moment as text."""
	if value is None or value == "":
		return ""
	if isinstance(value, datetime.datetime):
		return value.isoformat(sep=" ")
	text = str(value).strip()
	try:
		return datetime.datetime.fromisoformat(text).isoformat(sep=" ")
	except ValueError:
		return text


def edit_problem(before, after):
	"""Why an ordinary save of a campaign is refused, or None.

	Campaign fields change only through the actions. The reviewed content cannot change once the
	campaign has started sending (``started``), paused included: some people already have it, and a
	stopped campaign stays a record of what went out."""
	if before is None:
		return None
	for field in CAMPAIGN_FIELDS:
		if _plain(before.get(field)) != _plain(after.get(field)):
			return "The campaign's status and approval change only through Approve, Send and Stop."
	if started(before) and approval_hash(before) != approval_hash(after):
		status = status_of(before)
		said = "has started sending" if status == APPROVED else f"is {status}"
		return (
			f"This campaign {said}, so its content, sender and audience are fixed. "
			"Copy it to a new Newsletter to send something different."
		)
	return None


def approval_stale(doc):
	"""True when an Approved campaign no longer matches what was approved."""
	return status_of(doc) == APPROVED and doc.get("custom_approval_hash") != approval_hash(doc)


# --- pacing and the failure stop ----------------------------------------------------------------

#: The sending job runs this often (hooks.py, the "*/10 * * * *" cron).
TICK_MINUTES = 10


def batch_size(hourly_rate, minutes=TICK_MINUTES):
	"""How many emails one run of the job queues: an even share of the hourly rate."""
	try:
		rate = int(hourly_rate or 0)
	except (TypeError, ValueError):
		rate = 0
	if rate <= 0:
		return 0
	return max(1, math.ceil(rate * minutes / 60))


def in_window(hour, start, end):
	"""Whether ``hour`` (0-23, site time) is inside the sending window [start, end)."""
	try:
		hour, start, end = int(hour), int(start), int(end)
	except (TypeError, ValueError):
		return False
	return start <= hour < end


def stop_reason(counts, max_percent, check_after):
	"""Why a campaign must stop now, or None.

	``counts`` is the campaign's Email Queue rows by status. Only finished rows count (Sent and
	Error): frappe marks a row Error after its retries, when the relay refused it. A share of
	refusals above ``max_percent`` means the list or the sending account is wrong, and the rest of
	the list should not pay for it. Bounces come back to the From mailbox, not here (the relay
	accepts the email first), so this sees only what the relay refuses."""
	sent = int(counts.get("Sent") or 0) + int(counts.get("Partially Sent") or 0)
	failed = int(counts.get("Error") or 0)
	finished = sent + failed
	try:
		limit = float(max_percent)
	except (TypeError, ValueError):
		limit = 5.0
	if finished < max(int(check_after or 0), 1) or failed * 100 <= limit * finished:
		return None
	return (
		f"{failed} of the first {finished} emails were refused by the mail server "
		f"({round(failed * 100 / finished)}%, over the {limit:g}% limit in Marketing Email Settings)"
	)


# --- what the recipient sees --------------------------------------------------------------------

#: The shell's pillars (email_style.wrap), as the Newsletter's Pillar field names them.
PILLARS = {"Service": "service", "Build": "build", "Design": "design", "Rent": "rent"}


def pillar_key(label):
	return PILLARS.get((label or "").strip())


def person_context(person, email):
	"""Merge fields for one recipient, from their Contact or Lead (``person``, a dict or None).

	Plain text; the caller escapes them for the HTML body. A missing first name is empty, so a
	template writes ``Hi {{ first_name or "there" }}``."""
	person = person or {}
	first = (person.get("first_name") or "").strip()
	last = (person.get("last_name") or "").strip()
	full = (person.get("full_name") or " ".join(p for p in (first, last) if p)).strip()
	return {
		"first_name": first,
		"last_name": last,
		"full_name": full,
		"account_name": (person.get("account_name") or "").strip(),
		"email": email,
	}


def test_subject(subject):
	"""A test send's subject, marked so nobody mistakes it for the real thing."""
	subject = (subject or "").strip()
	return subject if subject.startswith("[Test]") else f"[Test] {subject}"


# --- the unsubscribe link ------------------------------------------------------------------------

#: Mixed into every signature, so a signature made for anything else in frappe never passes here.
UNSUBSCRIBE_PURPOSE = "marketing-email-unsubscribe"


def sign(secret, email, campaign):
	"""The link signature for one address and one campaign: HMAC-SHA256 under the site's secret.

	It has no expiry on purpose. CAN-SPAM wants an unsubscribe link to keep working for at least 30
	days after the send, and an old email's link that still works costs nothing."""
	message = "\n".join((UNSUBSCRIBE_PURPOSE, normalize_email(email), str(campaign or "")))
	return hmac.new(str(secret).encode(), message.encode(), hashlib.sha256).hexdigest()


def signature_ok(secret, email, campaign, sig):
	if not secret or not normalize_email(email) or not isinstance(sig, str) or not sig:
		return False
	return hmac.compare_digest(sign(secret, email, campaign), sig.strip().lower())


def header_value_ok(value):
	"""A header value written out unfolded must be one line of plain ASCII."""
	return isinstance(value, str) and value.isascii() and "\r" not in value and "\n" not in value


# --- settings -------------------------------------------------------------------------------------

DEFAULT_NOTICE = (
	"This email is an advertisement from Sapphire Fountains. You are getting it because you have "
	"done business with us."
)
#: Marketing Email Settings: (default, lowest, highest) for every number on the page.
SETTINGS_RANGES = {
	"hourly_rate": (200, 1, 2000),
	"send_window_start": (8, 0, 23),
	"send_window_end": (18, 1, 24),
	"max_failure_percent": (5, 1, 50),
	"failure_check_after": (50, 10, 10000),
}


def _number(value):
	try:
		number = float(value)
	except (TypeError, ValueError):
		return None
	return number if math.isfinite(number) else None


def settings_values(raw):
	"""Marketing Email Settings as the sending job uses them (``raw`` a dict, or None).

	A blank number takes its default and one outside its range is held to it (the page refuses
	both, but a value stored before that rule must not set the pace). A blank notice takes the
	default wording too, so the footer never goes out without saying what the email is."""
	raw = raw or {}
	values = {"enabled": 1 if raw.get("enabled") else 0}
	for field, (default, low, high) in SETTINGS_RANGES.items():
		number = _number(raw.get(field))
		if number is None or (number == 0 and low > 0):
			number = default
		values[field] = min(max(number, low), high)
	for field in ("hourly_rate", "send_window_start", "send_window_end", "failure_check_after"):
		values[field] = int(values[field])
	if values["send_window_start"] >= values["send_window_end"]:
		values["send_window_start"] = SETTINGS_RANGES["send_window_start"][0]
		values["send_window_end"] = SETTINGS_RANGES["send_window_end"][0]
	values["advertisement_notice"] = (raw.get("advertisement_notice") or "").strip() or DEFAULT_NOTICE
	return values


def settings_problems(raw):
	"""Why the settings page cannot be saved as it stands; empty means it can."""
	problems = []
	for field, (_default, low, high) in SETTINGS_RANGES.items():
		number = _number(raw.get(field))
		if number is None:
			continue
		if not low <= number <= high:
			label = field.replace("_", " ").capitalize()
			problems.append(f"{label} must be between {low} and {high}.")
	start, end = _number(raw.get("send_window_start")), _number(raw.get("send_window_end"))
	if start is not None and end is not None and start >= end:
		problems.append("The sending window must start before it ends.")
	return problems


# --- who is still to get it ----------------------------------------------------------------------


def pending(recipients, queued, refused):
	"""The campaign's addresses still to queue, normalized, without duplicates, in a stable order.

	``recipients`` are the Email Groups' members (the Newsletter's own list, which already leaves out
	a member's own unsubscribe and frappe's global one); ``queued`` already have an Email Queue row
	for this campaign; ``refused`` have said no on a Contact or Lead."""
	done = {normalize_email(e) for e in queued} | {normalize_email(e) for e in refused}
	keep = {normalize_email(e) for e in recipients} - done
	keep.discard("")
	return sorted(keep)


def finished(pending_count, counts):
	"""True when nothing is left to queue and nothing queued is still waiting to go."""
	waiting = int(counts.get("Not Sent") or 0) + int(counts.get("Sending") or 0)
	return not pending_count and not waiting
