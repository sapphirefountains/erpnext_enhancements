# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Campaign audiences: saved recipes that fill an Email Group (v1.932.0).

A Campaign Audience says who a campaign is for in ticks and choices: Account types, business size,
the relationship (an active maintenance contract, a finished Project, an open Opportunity), and
Leads. ``build`` turns the recipe into addresses and runs the list check; ``fill`` makes the
audience's own Email Group hold exactly those addresses. A campaign sends to Email Groups, so it
picks the audience by its group, and the group is filled again when the campaign starts
(``refill_for``), so it goes to the people the recipe finds on the day.

**Addresses come from every field that holds one.** Most customer Contacts keep theirs in
``custom_email``, not the Contact Email table, which is why the Email Group's own "Import from" (it
reads ``email_id``) misses them. ``consent.ADDRESS_FIELDS`` lists them all, and the table is read too.

**Always left out**, whatever the recipe: staff (every enabled System User, and the internal
domains in Email Capture Settings), the block list there, supplier Contacts, disabled Contacts
(``custom_disabled``), anyone who refused campaigns (on a Contact or Lead, as an unsubscribed member
of any Email Group, or on frappe's Email Unsubscribe list), any address an earlier campaign email
failed to (``recipients.failed``), and anyone marked unsubscribed in the audience's own Email Group
(that row is kept, never deleted, so a later fill cannot put them back).
Then the list check: broken addresses, domains with no mail server (``mx``), and, unless the
audience says otherwise, role addresses such as ``accounts@``.
"""

import time

import frappe
from frappe import _

from erpnext_enhancements.marketing.email_campaigns import audience_rules as ar
from erpnext_enhancements.marketing.email_campaigns import consent, mx, recipients, rules

DOCTYPE = "Campaign Audience"
GROUP = "Email Group"
MEMBER = "Email Group Member"
SAMPLE = 10
MX_DEADLINE = 20.0
# Starting a campaign refills every audience it sends to inside a web request, so the mail-server
# lookups of all of them share this budget; past it a domain is answered from the cache or not checked.
REFILL_MX_DEADLINE = 8.0

#: The choices that decide who an audience finds. A campaign's approval covers them (``reviewed``).
RECIPE_FIELDS = (
	"include_accounts",
	"relationship",
	"finished_within_years",
	"business_size",
	"commercial",
	"residential",
	"partnership",
	"include_leads",
	"lead_scope",
	"leave_out_role_addresses",
)


def available():
	try:
		return bool(frappe.db.has_column(DOCTYPE, "email_group"))
	except Exception:
		return False


def _add(found, address, owner):
	address = ar.normalize(address)
	if address:
		found.setdefault(address, set()).add(owner)


def _contacts_of_accounts(recipe, today):
	built = ar.account_conditions(
		recipe, today, size_column=consent._has_column("Customer", "custom_business_size")
	)
	if built is None:
		return set()
	conditions, params = built
	return set(
		frappe.db.sql(
			"select distinct dl.parent from `tabDynamic Link` dl "
			"join `tabCustomer` c on c.name = dl.link_name "
			"where dl.parenttype = 'Contact' and dl.link_doctype = 'Customer' and "
			+ " and ".join(conditions),
			params,
			pluck=True,
		)
	)


def contact_addresses(names):
	"""``{address: {contact}}`` for the Contacts named, from every address field and the Contact Email table."""
	found = {}
	columns = consent._address_columns("Contact")
	for chunk in consent._chunks(names or ()):
		if columns:
			select = ", ".join(f"`{c}`" for c in ("name", *columns))
			for row in frappe.db.sql(
				f"select {select} from `tabContact` where name in %(names)s", {"names": chunk}, as_dict=True
			):
				for column in columns:
					_add(found, row.get(column), row.name)
		for row in frappe.db.sql(
			"select parent, email_id from `tabContact Email` where parenttype = 'Contact' and parent in %(names)s",
			{"names": chunk},
			as_dict=True,
		):
			_add(found, row.email_id, row.parent)
	return found


def _lead_addresses(recipe):
	built = ar.lead_conditions(recipe, type_column=consent._has_column("Lead", "custom_account_type"))
	columns = consent._address_columns("Lead")
	if built is None or not columns:
		return {}
	conditions, params = built
	found = {}
	select = ", ".join(f"l.`{c}`" for c in ("name", *columns))
	for row in frappe.db.sql(
		f"select {select} from `tabLead` l where " + " and ".join(conditions), params, as_dict=True
	):
		for column in columns:
			_add(found, row.get(column), row.name)
	return found


def _supplier_addresses():
	names = frappe.db.sql(
		"select distinct parent from `tabDynamic Link` where parenttype = 'Contact' and link_doctype = 'Supplier'",
		pluck=True,
	)
	return set(contact_addresses(names))


def _disabled_addresses():
	if not consent._has_column("Contact", "custom_disabled"):
		return set()
	names = frappe.db.sql("select name from `tabContact` where custom_disabled = 1", pluck=True)
	return set(contact_addresses(names))


def _staff():
	from erpnext_enhancements.crm_enhancements import email_capture

	config = email_capture.load_config()
	return email_capture.internal_users(), config.internal_domains, config.blocked_domains


def build(recipe, check_mail=True, deadline=MX_DEADLINE, unsubscribed=()):
	"""``{"keep", "left_out", "not_checked"}`` for a recipe: who it reaches after every check.
	``unsubscribed`` are the addresses marked so in the audience's Email Group."""
	today = frappe.utils.getdate()
	candidates = set(contact_addresses(_contacts_of_accounts(recipe, today))) | set(_lead_addresses(recipe))
	staff, internal_domains, blocked_domains = _staff()
	unsubscribed = {ar.normalize(a) for a in unsubscribed}
	# consent.refused covers frappe's Email Unsubscribe list and unsubscribed members of every group.
	refused = consent.refused(candidates) | (unsubscribed & candidates)
	mail = {}
	if check_mail and candidates:
		domains = {ar.domain_of(a) for a in candidates if ar.syntax_ok(a)}
		mail = mx.has_mail(domains, deadline=deadline, cache=frappe.cache)
	keep, left_out = ar.screen(
		candidates,
		staff=staff,
		internal_domains=internal_domains,
		blocked_domains=blocked_domains,
		supplier=_supplier_addresses() & candidates,
		disabled=_disabled_addresses() & candidates,
		refused=refused,
		failed=recipients.failed(candidates),
		mail=mail,
		leave_out_roles=bool(frappe.utils.cint(recipe.get("leave_out_role_addresses", 1))),
	)
	not_checked = sum(1 for value in mail.values() if value is None)
	return {"keep": keep, "left_out": left_out, "not_checked": not_checked}


def _answer(result):
	people = consent.people(result["keep"][:SAMPLE])
	return {
		"count": len(result["keep"]),
		"summary": ar.summary(result["keep"], result["left_out"], result["not_checked"]),
		"sample": [
			{
				"email": address,
				"name": (people.get(address) or {}).get("full_name") or "",
				"account": (people.get(address) or {}).get("account_name") or "",
			}
			for address in result["keep"][:SAMPLE]
		],
	}


def _record(doc, result, filled=False):
	now = frappe.utils.now()
	values = {
		"last_count": len(result["keep"]),
		"last_checked_on": now,
		"check_summary": "\n".join(ar.summary(result["keep"], result["left_out"], result["not_checked"])),
	}
	if filled:
		values["last_filled_on"] = now
	# Counts, not a change to the recipe: ``modified_by`` stays the person who last saved the audience,
	# whom the approval rule keeps from approving a campaign that sends to it (``editors_of``).
	doc.db_set(values, update_modified=False)


def _group_for(doc):
	"""The audience's own Email Group, made on first fill and named after the audience.

	Only that one: a fill deletes every member the recipe does not find, so an ``email_group`` pointed
	elsewhere (frappe lets an API update or a Data Import write a read-only field) would empty a group
	something else fills, such as a website sign-up list. Audiences cannot be renamed."""
	group = doc.get("email_group")
	if group and group != doc.name:
		frappe.throw(
			_("This audience fills only its own Email Group, {0}, not {1}.").format(
				frappe.utils.escape_html(doc.name), frappe.utils.escape_html(group)
			),
			title=_("Not filled"),
		)
	if group and frappe.db.exists(GROUP, group):
		return group
	title = doc.name
	if frappe.db.exists(GROUP, title):
		frappe.throw(
			_(
				"An Email Group called {0} already exists and does not belong to this audience. Rename the audience."
			).format(frappe.utils.escape_html(title)),
			title=_("Not filled"),
		)
	group = frappe.get_doc({"doctype": GROUP, "title": title}).insert(ignore_permissions=True).name
	# Made by the first Fill, not by a save: like the counts, it leaves ``modified_by`` alone.
	doc.db_set("email_group", group, update_modified=False)
	return group


def _unsubscribed_members(doc):
	"""Addresses marked unsubscribed in the audience's Email Group, by any route."""
	group = doc.get("email_group")
	if not group:
		return set()
	rows = frappe.get_all(MEMBER, filters={"email_group": group, "unsubscribed": 1}, pluck="email")
	return {ar.normalize(a) for a in rows}


def _build_for(doc, deadline=MX_DEADLINE):
	# Refused on save too; this catches an audience saved before a rule, so a fill, a check and the
	# refill at Start sending stop with the reason rather than an error from deep inside.
	problems = ar.recipe_problems(doc.as_dict())
	if problems:
		frappe.throw("<br>".join(frappe.utils.escape_html(_(p)) for p in problems), title=_("Not filled"))
	return build(doc.as_dict(), deadline=deadline, unsubscribed=_unsubscribed_members(doc))


def sync_group(doc, keep, by=None):
	"""Make the audience's Email Group hold exactly ``keep``, plus the members marked unsubscribed,
	which are never deleted: their row is what keeps the next fill from adding them back. Returns
	``(added, removed)``.

	``by`` is ``(owner, modified_by)`` for the members it adds; the person pressing the button when not
	given (``fill``). Those two decide who may approve a campaign that sends to the group
	(``member_editors``)."""
	group = _group_for(doc)
	wanted = set(keep)
	existing = {}
	fields = ["name", "email", "unsubscribed"]
	for row in frappe.get_all(MEMBER, filters={"email_group": group}, fields=fields):
		if frappe.utils.cint(row.get("unsubscribed")):
			wanted.discard(ar.normalize(row.email))
			existing.setdefault(ar.normalize(row.email), [])
			continue
		existing.setdefault(ar.normalize(row.email), []).append(row.name)
	stale = [name for address, names in existing.items() if address not in wanted for name in names]
	for start in range(0, len(stale), 500):
		frappe.db.delete(MEMBER, {"name": ("in", stale[start : start + 500])})
	new = sorted(wanted - set(existing))
	if new:
		now = frappe.utils.now()
		owner, modified_by = by or (frappe.session.user, frappe.session.user)
		frappe.db.bulk_insert(
			MEMBER,
			["name", "email_group", "email", "unsubscribed", "creation", "modified", "owner", "modified_by"],
			[
				(frappe.generate_hash(length=12), group, address, 0, now, now, owner, modified_by)
				for address in new
			],
			ignore_duplicates=True,
		)
	frappe.get_doc(GROUP, group).update_total_subscribers()
	return len(new), len(stale)


def _editable(name):
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("write")
	return doc


@frappe.whitelist(methods=["POST"])
def check(name):
	"""Run the recipe and the list check; record the counts, change no Email Group."""
	doc = _editable(name)
	result = _build_for(doc)
	_record(doc, result)
	return _answer(result)


@frappe.whitelist(methods=["POST"])
def fill(name):
	"""Run the recipe and the list check, and make the audience's Email Group hold the result.

	Refused while a campaign is sending to the group: anyone a fill adds is someone its approval does
	not cover, so the next run would pause the campaign for a new approval (``sending.run_one``), and
	they carry whoever pressed Fill (``sync_group``), who could then not approve it. A paused campaign
	does not refuse it: filling before approving again is how its next approval covers the list as the
	recipe finds it now. The refill at *Start sending* is not a hand fill and is not refused."""
	doc = _editable(name)
	sending = sending_campaigns(doc.get("email_group"))
	if sending:
		frappe.throw(
			_(
				"{0} is sending to this audience's Email Group now. Fill it again once that campaign has been "
				"sent or stopped; Check list shows who the recipe finds meanwhile."
			).format(", ".join(frappe.utils.escape_html(c) for c in sending)),
			title=_("Not filled"),
		)
	result = _build_for(doc)
	added, removed = sync_group(doc, result["keep"])
	_record(doc, result, filled=True)
	return {**_answer(result), "added": added, "removed": removed, "email_group": doc.get("email_group")}


def _audiences_of(newsletter):
	"""The audiences that fill an Email Group the campaign sends to, by name."""
	groups = [row.get("email_group") for row in (newsletter.get("email_group") or [])]
	groups = [g for g in groups if g]
	if not groups or not available():
		return []
	return sorted(frappe.get_all(DOCTYPE, filters={"email_group": ("in", groups)}, pluck="name"))


def recipes_for(newsletter):
	"""The recipe of every audience the campaign's refill would use, read as ``refill_for`` reads it."""
	recipes = {}
	for name in _audiences_of(newsletter):
		doc = frappe.get_doc(DOCTYPE, name)
		recipes[name] = {field: doc.get(field) for field in RECIPE_FIELDS}
	return recipes


def editors_of(newsletter):
	"""Who created, and who last saved, each audience the campaign's refill would use, for the
	approval rule (``rules.approval_problems``). Check and Fill write their counts without touching
	``modified_by`` (``_record``), so pressing them to see an audience's size does not count as a
	change."""
	editors = []
	for name in _audiences_of(newsletter):
		doc = frappe.get_doc(DOCTYPE, name)
		editors.append({"audience": name, "owner": doc.get("owner"), "modified_by": doc.get("modified_by")})
	return editors


def member_editors(newsletter):
	"""Who added, and who last changed, the members of each Email Group the campaign sends to, for the
	approval rule (``rules.approval_problems``) and the check of its approver at *Start sending* and on
	every run (``sending.approver_conflicts``): ``[{"email_group", "people"}]``.

	The recipes are only part of who receives a campaign: each run sends to the groups' members as they
	stand (``sending.outstanding``). A fill stamps the person who pressed it on every member it adds
	(``sync_group``), and a group outlives a deleted audience, so whoever filled a group by hand, or
	added people to it, has decided who receives the campaign whether or not their audience still
	exists. ``owner`` cannot be handed to someone else (``keep_member_owner``).

	Only members who would receive it count. Marking someone unsubscribed takes them off the list, and
	an approver who records a "please take me off" by hand must not pause the campaign for it; a row
	that is subscribed again counts once more, its ``owner`` unchanged."""
	groups = sorted(
		{row.get("email_group") for row in (newsletter.get("email_group") or []) if row.get("email_group")}
	)
	if not groups:
		return []
	rows = frappe.db.sql(
		"select distinct email_group, owner, modified_by from `tabEmail Group Member` "
		"where email_group in %(groups)s and ifnull(unsubscribed, 0) = 0",
		{"groups": groups},
		as_dict=True,
	)
	people = {}
	for row in rows:
		found = people.setdefault(row.get("email_group"), set())
		found.update(person for person in (row.get("owner"), row.get("modified_by")) if person)
	return [{"email_group": group, "people": sorted(people[group])} for group in sorted(people)]


def unsent_campaigns(group):
	"""The campaigns not yet sent, or still sending, that send to the Email Group ``group``.

	A campaign is marked ``email_sent`` as it starts (``sending.start``), so Sending and Paused count
	whatever that box says, and so does Approved: one that had started is approved again to resume.
	Draft counts only while unsent; a sent Draft is a newsletter the newsletter app sent before
	campaigns existed."""
	if not group:
		return []
	return frappe.db.sql(
		"select distinct n.name from `tabNewsletter` n join `tabNewsletter Email Group` g "
		"on g.parent = n.name and g.parenttype = 'Newsletter' "
		"where g.email_group = %(group)s "
		"and (coalesce(n.custom_campaign_status, '') in (%(sending)s, %(paused)s, %(approved)s) "
		"or (ifnull(n.email_sent, 0) = 0 and coalesce(n.custom_campaign_status, '') in ('', %(draft)s))) "
		"order by n.name",
		{
			"group": group,
			"draft": rules.DRAFT,
			"approved": rules.APPROVED,
			"sending": rules.SENDING,
			"paused": rules.PAUSED,
		},
		pluck=True,
	)


def sending_campaigns(group):
	"""The campaigns sending to the Email Group ``group`` right now."""
	if not group:
		return []
	return frappe.db.sql(
		"select distinct n.name from `tabNewsletter` n join `tabNewsletter Email Group` g "
		"on g.parent = n.name and g.parenttype = 'Newsletter' "
		"where g.email_group = %(group)s and n.custom_campaign_status = %(sending)s "
		"order by n.name",
		{"group": group, "sending": rules.SENDING},
		pluck=True,
	)


def keep_campaign_groups(doc, method=None, old=None, new=None, merge=False):
	"""``before_rename`` of every Email Group (hooks.py): a group that a campaign not yet finished sends to,
	or that an audience fills, keeps its name and is never merged.

	A merge moves every member of one group into the other with ``frappe.db.set_value`` and no
	validate (frappe 16.63.2 ``rename_doc``), keeping each row's ``owner`` and ``modified_by``. So a
	website sign-up list merged into a sending campaign's group would go out with its next run, with
	nothing in the approval, the fingerprint or ``member_editors`` to show it. A plain rename moves the
	campaign's own link and the audience's ``email_group`` with it, and a fill then refuses a group
	not named after its audience (``_group_for``). Both names are checked: the group renamed or merged
	away, and the one it becomes or joins."""
	names = [name for name in dict.fromkeys((old or doc.name, new)) if name]
	campaigns = sorted({campaign for name in names for campaign in unsent_campaigns(name)})
	filled_by = (
		sorted(frappe.get_all(DOCTYPE, filters={"email_group": ("in", names)}, pluck="name"))
		if available()
		else []
	)
	problems = []
	if campaigns:
		problems.append(
			_("{0} has not finished sending to it.").format(
				", ".join(frappe.utils.escape_html(c) for c in campaigns)
			)
		)
	if filled_by:
		problems.append(
			_("The audience {0} fills it, and an audience's group keeps the audience's name.").format(
				", ".join(frappe.utils.escape_html(a) for a in filled_by)
			)
		)
	if problems:
		frappe.throw(
			_("This Email Group cannot be renamed or merged.") + " " + " ".join(problems),
			title=_("Not renamed"),
		)


def reviewed(newsletter):
	"""The campaign as its approval covers it, for ``rules.approval_hash``: its own fields, the recipe
	of each audience that fills one of its Email Groups, and how its email is put together.

	*Start sending* fills those groups again from the recipes as they stand then (``refill_for``).
	Without the recipes in the fingerprint, an author could widen an approved campaign's audience
	(Any Account, all Leads, role addresses back in) and start it with no new approval. With them,
	a changed, added or deleted audience makes the campaign need approving again, as changed
	content does. The same goes, from v1.932.0, for the email around the content: the shell, the
	advertisement notice, and the sending Email Account (``sending.render_fingerprint``)."""
	# Here, not at the top: sending imports this module.
	from erpnext_enhancements.marketing.email_campaigns import sending

	values = newsletter.as_dict() if hasattr(newsletter, "as_dict") else dict(newsletter)
	values[rules.RENDERED] = sending.render_fingerprint(values)
	values[rules.AUDIENCE_RECIPES] = recipes_for(values)
	return values


def refill_for(newsletter, tally=None):
	"""Before a campaign starts: fill again every audience whose Email Group it sends to.

	The members this adds carry the audience's creator and last editor, not the person who pressed
	*Start sending*: the approved recipe chose them (the fingerprint was checked before this runs), and
	the approver is usually the one who presses it. Stamped with the presser, every campaign they
	started would pause at its first run (``sending.approver_conflicts``), and they could never approve
	another campaign to the same group.

	``tally``, when given, collects how many people the refill added and removed, for the note
	*Start sending* leaves on the campaign's timeline."""
	names = _audiences_of(newsletter)
	if not names:
		return []
	end = time.monotonic() + REFILL_MX_DEADLINE
	user = frappe.session.user
	for name in names:
		doc = frappe.get_doc(DOCTYPE, name)
		result = _build_for(doc, deadline=max(0.0, end - time.monotonic()))
		added, removed = sync_group(
			doc, result["keep"], by=(doc.get("owner") or user, doc.get("modified_by") or user)
		)
		if tally is not None:
			tally["added"] = tally.get("added", 0) + added
			tally["removed"] = tally.get("removed", 0) + removed
		_record(doc, result, filled=True)
	return names


def keep_member_owner(doc, method=None):
	"""``validate`` of every Email Group Member (hooks.py): who added a member cannot change.

	frappe sets ``owner`` on insert and writes whatever the request carries on an update, so whoever
	added someone to a campaign's group could hand the row to a colleague, have anyone save it once
	more, and be gone from it: neither the approval nor the sending runs would see them
	(``member_editors``). Refused for everyone, as for a campaign (``rules.owner_change_problem``)."""
	if doc.is_new():
		return
	before = doc.get_doc_before_save()
	stored = before.get("owner") if before else frappe.db.get_value(MEMBER, doc.name, "owner")
	problem = rules.member_owner_problem(stored, doc.get("owner"))
	if problem:
		frappe.throw(frappe.utils.escape_html(_(problem)), title=_("Not saved"))
