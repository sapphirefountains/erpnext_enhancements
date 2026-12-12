# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The Estimate's buttons: issue or preview the Quotation, revisions, and the cost-code list.

The Estimate issues a native draft **Quotation** (the operations manager, 2026-11-04: "Quotation is used"; the proposal
print lives on it and the sales pipeline stays native). One Quotation line per phase, at the phase's
price; never a cost, a markup or a margin.

Things this is careful about, including the ones that look like bugs:

* **The deal is linked by ``custom_source_opportunity``, never ERPNext's ``opportunity`` field.**
  That field drives the Opportunity's own status (Quotation, Converted, Lost) and freezes its stage;
  the product configurator made the same choice for the same reason, and
  ``crm_enhancements.product_sale.mirror_deal_link`` reads the custom field.
* **No sales tax on a build quotation.** In Utah a contractor improving real property pays the tax
  on its materials as a cost (concept card 14), so it is inside the line prices already. Only a
  Product job takes the company's default tax template, the way a product sale does elsewhere.
* **A draft Quotation is refreshed in place; a submitted or cancelled one is never touched.** Once a
  quotation has gone to the customer its numbers are a record, so issuing again from a changed
  estimate makes a new draft, and the estimate links the newest.
* **A line priced at nothing stops the issue.** A line with no cost and no sheet price would print
  as part of a phase at a price that silently leaves it out. "By others" lines are the exception:
  they are worth nothing on purpose and print as exclusions.
* **Rates are set after ``set_missing_values`` too.** ERPNext fills item details from the price list
  there; the estimate's price is the price.
* **EST-SCOPE keeps a 0 list price on the quotation's price list.** Prod auto-inserts a missing Item
  Price from the first transaction's rate, so without one the first phase price ever issued would
  become EST-SCOPE's list price (``estimating.seed.hold_zero_price``). The seed patch puts one on the
  default list; a customer with their own price list gets one here, on first issue.
"""

import frappe
from frappe import _
from frappe.utils import escape_html, flt, getdate, now_datetime, nowdate

from erpnext_enhancements.estimating import rules, seed, sov_changes
from erpnext_enhancements.estimating.rules import DECIDED_STATUSES

#: The one non-stock Item every estimate line on a Quotation uses (``patches/seed_estimate_scope_item``).
SCOPE_ITEM = seed.SCOPE_ITEM


def _party(estimate):
	if estimate.customer:
		return "Customer", estimate.customer
	if estimate.opportunity:
		opp = frappe.db.get_value(
			"Opportunity", estimate.opportunity, ["opportunity_from", "party_name"], as_dict=True
		)
		if opp and opp.opportunity_from and opp.party_name:
			return opp.opportunity_from, opp.party_name
	if estimate.project:
		# A change-order estimate names only its project since 2026-12-09: the project's account gets it.
		customer = frappe.db.get_value("Project", estimate.project, "customer")
		if customer:
			return "Customer", customer
	frappe.throw(
		_(
			"Pick an account first: the quotation needs someone to go to. A new job's estimate can take it from "
			"its opportunity, a change order from its project's account."
		)
	)


def _line_dicts(estimate):
	return [line.as_dict() for line in estimate.lines]


def _phase_dicts(estimate):
	return [phase.as_dict() for phase in estimate.phases]


def _still_valid(date):
	return date if date and getdate(date) >= getdate(nowdate()) else None


def _default_taxes(quotation):
	try:
		from erpnext.controllers.accounts_controller import _get_default_taxes_and_charges

		taxes = _get_default_taxes_and_charges("Sales Taxes and Charges Template", company=quotation.company)
	except Exception:
		return
	if taxes and taxes.get("taxes"):
		quotation.update(taxes)


def _hold_zero_price(price_list):
	# Before the insert, whose validate is where ERPNext would auto-insert a price. Never blocks the
	# issue: the worst case without it is the stray list price the seed is there to prevent.
	try:
		seed.hold_zero_price(price_list)
	except Exception:
		frappe.log_error(title="Estimating: EST-SCOPE zero price", message=frappe.get_traceback())


@frappe.whitelist(methods=["POST"])
def issue_quotation(estimate):
	"""Make or refresh the Estimate's draft Quotation. Returns its name."""
	doc = frappe.get_doc("Estimate", estimate)
	doc.check_permission("write")
	if not frappe.has_permission("Quotation", "create"):
		# The Estimator role grants nothing on Quotation; issuing needs a selling role as well.
		frappe.throw(
			_("Issuing a quotation needs permission to create Quotations (Sales User or Sales Manager)."),
			frappe.PermissionError,
		)
	if doc.status == "Superseded":
		frappe.throw(_("This revision is superseded. Issue the quotation from the newer revision."))
	if doc.status in DECIDED_STATUSES:
		frappe.throw(
			_(
				"This change order request was already marked {0}. Start a new revision to quote it again."
			).format(_(doc.status))
		)
	if not frappe.db.exists("Item", SCOPE_ITEM):
		frappe.throw(
			_(
				"The Item {0} that quotation lines use is missing. Create it as a non-stock, sales-only Item "
				"(the seed patch logged why it could not)."
			).format(SCOPE_ITEM)
		)

	doc.save()  # price it again, exactly as stored
	lines = _line_dicts(doc)
	if not [line for line in lines if not line.get("by_others")]:
		frappe.throw(_("Add a line before issuing a quotation."))
	unpriced = _unpriced_names(lines)
	if unpriced:
		frappe.throw(
			_("These lines have no cost and no sheet price, so they would be quoted at nothing: {0}").format(
				unpriced
			),
			title=_("Lines without a price"),
		)

	quotation = None
	if doc.quotation and frappe.db.get_value("Quotation", doc.quotation, "docstatus") == 0:
		quotation = frappe.get_doc("Quotation", doc.quotation)
		quotation.check_permission("write")
	if quotation is None:
		quotation = frappe.new_doc("Quotation")

	_build_quotation(doc, quotation, lines)
	if quotation.is_new():
		quotation.insert()
	else:
		quotation.save()

	doc.db_set({"quotation": quotation.name, "status": "Issued"})
	doc.add_comment(
		"Info", _("Issued quotation {0} at {1}.").format(quotation.name, rules.money(doc.total_amount))
	)
	return quotation.name


def _unpriced_names(lines):
	"""The lines that would be quoted at nothing, as one escaped string, or "" when every line is priced."""
	unpriced = rules.unpriced_lines(lines, lines)
	return ", ".join(escape_html(f"{line.get('idx')} {line.get('description')}") for line in unpriced[:8])


def _build_quotation(doc, quotation, lines, hold_price=True):
	"""Fill ``quotation`` from the Estimate in memory: party, one line per phase, terms, rates, totals.

	Writes nothing itself. ``hold_price`` puts EST-SCOPE's 0 price on the quotation's price list first
	(``_hold_zero_price``), which issuing needs and the preview must skip: the preview writes nothing.
	"""
	rows, exclusions = rules.quotation_rows(_phase_dicts(doc), lines, lines)
	quotation_to, party_name = _party(doc)
	item = frappe.db.get_value("Item", SCOPE_ITEM, ["item_name", "stock_uom"], as_dict=True)
	quotation.update(
		{
			"quotation_to": quotation_to,
			"party_name": party_name,
			"company": doc.company,
			"transaction_date": nowdate(),
			# ERPNext refuses a quotation valid until a day before it is dated; an old revision's date is dropped.
			"valid_till": _still_valid(doc.valid_till) or _still_valid(quotation.get("valid_till")),
			"order_type": "Sales",
		}
	)
	if quotation.meta.has_field("custom_source_opportunity") and doc.opportunity:
		quotation.custom_source_opportunity = doc.opportunity
	if quotation.meta.has_field("custom_estimate"):
		quotation.custom_estimate = doc.name

	quotation.set("items", [])
	for row in rows:
		quotation.append(
			"items",
			{
				"item_code": SCOPE_ITEM,
				"item_name": row["item_name"],
				# Quotation Item description is HTML; the scope and line text in it were typed.
				"description": escape_html(row["description"]).replace("\n", "<br>"),
				"qty": 1,
				"uom": item.stock_uom,
				"stock_uom": item.stock_uom,
				"conversion_factor": 1,
				# No "rate" yet, on purpose: set_missing_values passes each row to ERPNext's
				# insert_item_price, which (auto-insert on, as on prod) makes an Item Price at the row's
				# rate on any list without one, and skips only when the rate is empty. The rate is set
				# below, after _hold_zero_price has put a 0 price on the quotation's list.
			},
		)
	quotation.set("taxes", [])
	quotation.taxes_and_charges = None
	if doc.job_kind == "Product":
		_default_taxes(quotation)
	quotation.terms = (doc.terms or "") + rules.exclusions_html(exclusions)

	# The estimate's price is the price: a selling Pricing Rule added later (a blanket discount) would
	# otherwise reprice these lines in validate, after the rates below are set.
	quotation.ignore_pricing_rule = 1
	quotation.run_method("set_missing_values")
	if hold_price:
		_hold_zero_price(quotation.get("selling_price_list"))
	if doc.job_kind != "Product":
		# set_missing_values copies the customer's tax template in (update_if_missing) and, outside
		# validate, appends its rows. A build price already carries its use tax as a cost.
		quotation.set("taxes", [])
		quotation.taxes_and_charges = None
		quotation.flags.dont_auto_add_taxes = True
	for qi, row in zip(quotation.items, rows):
		qi.rate = row["amount"]
		qi.price_list_rate = row["amount"]
		qi.discount_percentage = 0
		qi.margin_rate_or_amount = 0
		qi.item_name = row["item_name"]
	quotation.run_method("calculate_taxes_and_totals")
	return quotation


#: The customer-facing quotation print (``enhancements_core.setup_sales_print_formats``).
QUOTATION_FORMAT = "Quotation - Sapphire"


@frappe.whitelist(methods=["POST"])
def preview_quotation(estimate):
	"""The customer-facing quotation for this Estimate as it stands, before it is issued.

	Built exactly as ``issue_quotation`` builds it, in memory, and rendered through the "Quotation -
	Sapphire" print format; nothing is inserted (Frappe's printview takes an unsaved document). Like
	issuing, it starts from the estimate's draft Quotation when there is one the user can read, so the
	number, preparer, address, contact and terms are the ones issuing will keep; otherwise a new one,
	whose number reads "Not issued". The EST-SCOPE price hold is skipped, and the build runs inside a
	savepoint that is rolled back, which undoes its database writes (an auto-inserted Item Price, say).
	Two things outlive the rollback at v16.61: printview's Access Log row, a deferred insert through
	Redis, and any ``after_commit`` callback queued on the way, which a savepoint does not reset.
	POST, not GET: it runs ERPNext's whole ``set_missing_values``, which no cross-site link should trigger.

	Returns ``{"html", "warnings"}``. A line that would be quoted at nothing is a warning here, where
	issuing refuses it: the preview is how the estimator finds it.
	"""
	doc = frappe.get_doc("Estimate", estimate)
	doc.check_permission("read")
	if not frappe.has_permission("Quotation", "read"):
		frappe.throw(
			_("Previewing the quotation needs permission to read Quotations (Sales User or Sales Manager)."),
			frappe.PermissionError,
		)
	if not frappe.db.exists("Item", SCOPE_ITEM):
		frappe.throw(_("The Item {0} that quotation lines use is missing.").format(SCOPE_ITEM))
	lines = _line_dicts(doc)
	if not [line for line in lines if not line.get("by_others")]:
		frappe.throw(_("Add a line before previewing the quotation."))
	warnings = []
	unpriced = _unpriced_names(lines)
	if unpriced:
		warnings.append(
			_("These lines have no cost and no sheet price, so they show at nothing: {0}").format(unpriced)
		)

	frappe.db.savepoint("estimate_quotation_preview")
	try:
		quotation = None
		if (
			doc.quotation
			and frappe.db.get_value("Quotation", doc.quotation, "docstatus") == 0
			and frappe.has_permission("Quotation", "read", doc=doc.quotation)
		):
			quotation = frappe.get_doc("Quotation", doc.quotation)  # changed in memory only
		quotation = _build_quotation(doc, quotation or frappe.new_doc("Quotation"), lines, hold_price=False)
		if quotation.is_new():
			# The print's header shows the number; a new document has none, which would print "None".
			quotation.name = _("Not issued")
		print_format = QUOTATION_FORMAT if frappe.db.exists("Print Format", QUOTATION_FORMAT) else None
		html = frappe.get_print("Quotation", quotation.name, print_format, doc=quotation)
	finally:
		frappe.db.rollback(save_point="estimate_quotation_preview")
	return {"html": html, "warnings": warnings}


#: Enough for any real estimate; the walk stops here if a previous_revision ever loops.
MAX_REVISIONS = 100


@frappe.whitelist(methods=["GET"])
def revisions(estimate):
	"""Every revision of this Estimate's chain, oldest first, with the newest named.

	The chain is ``previous_revision`` walked back to the first revision, then forward. ``new_revision``
	refuses a superseded estimate, so the chain never forks; if two rows ever name the same previous
	revision the newer one is followed. Only revisions the user can read are listed, and ``latest`` is
	null when the newest is one they cannot read.

	Returns ``{"latest", "revisions": [{"name", "revision", "status", "transaction_date"}]}``.
	"""
	frappe.has_permission("Estimate", "read", doc=estimate, throw=True)
	return rules.revision_chain(
		estimate,
		lambda name: frappe.db.get_value("Estimate", name, "previous_revision"),
		lambda name: (
			frappe.get_all(
				"Estimate",
				filters={"previous_revision": name},
				pluck="name",
				order_by="creation desc",
				limit=1,
			)
			or [None]
		)[0],
		lambda names: frappe.get_list(
			"Estimate",
			filters={"name": ["in", names]},
			fields=["name", "revision", "status", "transaction_date"],
		),
		MAX_REVISIONS,
	)


@frappe.whitelist(methods=["POST"])
def new_revision(estimate):
	"""Copy the Estimate as its next revision; the old one becomes Superseded and read-only.

	A change order request marked Not Approved keeps that status instead, so the revision list shows it
	was turned down and revised (the 2026-12-10 meeting); one marked Approved made its Change Order and
	is not revised at all. Either way the chain never forks: a revision that already has a newer one is
	refused. The custom-line review of every line carries over (``flags.review_copied``)."""
	old = frappe.get_doc("Estimate", estimate)
	old.check_permission("write")
	frappe.has_permission("Estimate", "create", throw=True)
	if old.status == "Superseded":
		frappe.throw(_("This revision is already superseded. Open the newest revision."))
	if old.status == "Approved":
		frappe.throw(
			_(
				"This change order request was approved and made change order {0}. A further change is a new "
				"change order request on the project."
			).format(escape_html(old.change_order or ""))
		)
	newer = _newer_revision(old.name)
	if newer:
		frappe.throw(
			_("This revision already has a newer one, {0}. Open it to make the next revision.").format(
				_estimate_link(newer)
			)
		)

	new = frappe.copy_doc(old)
	new.revision = (old.revision or 1) + 1
	new.previous_revision = old.name
	new.status = "Draft"
	new.transaction_date = nowdate()
	new.valid_till = None
	new.prepared_by = frappe.session.user
	# An older estimate may name both an opportunity and a project; its revision keeps the two as they are
	# (Estimate.check_links), and clearing one is a change made on the revision.
	new.flags.links_copied = True
	new.flags.review_copied = True
	# A quotation still in draft follows the newest revision, so issuing refreshes it rather than
	# leaving a second draft pointing at the superseded one.
	new.quotation = (
		old.quotation
		if old.quotation and frappe.db.get_value("Quotation", old.quotation, "docstatus") == 0
		else None
	)
	new.insert()

	old.flags.from_revision = True
	if old.status == "Not Approved":
		old.add_comment(
			"Info", _("Revised after it was not approved: revision {0}, {1}.").format(new.revision, new.name)
		)
	else:
		old.db_set("status", "Superseded")
		old.add_comment("Info", _("Superseded by revision {0}, {1}.").format(new.revision, new.name))
	return new.name


def _newer_revision(name):
	"""The revision made from this one, or None. The chain never forks, so there is at most one."""
	return frappe.db.get_value("Estimate", {"previous_revision": name}, "name")


def _estimate_link(name):
	"""A link to an Estimate's form, for a refusal that sends the user to it."""
	from frappe.utils import get_link_to_form

	return get_link_to_form("Estimate", name)


@frappe.whitelist(methods=["GET"])
def cost_codes():
	"""The cost code catalog a line may use, for the lines editor's picker. Public in the repo anyway."""
	return rules.code_options()


#: How many distinct used descriptions stream_setup counts, most used first: each description in a phase with
#: its type, code and unit is one, however many activity codes its lines carry. A revision that has a newer
#: one (superseded, or a change order request revised after it was not approved) is left out: it copies its
#: lines into the next one and would count them twice.
MAX_USED_DESCRIPTIONS = 5000


@frappe.whitelist(methods=["GET"])
def stream_setup():
	"""What the lines editor needs for value streams and line suggestions (the owner's review, 2026-12-08).

	``templates``: each enabled template that carries a value stream, with its phases, which ticking
	that stream on an estimate adds. ``suggestions``: per phase, the descriptions to offer as someone
	types a line's description (:func:`rules.line_suggestions`), from those templates' lines and from the
	lines of estimates already made. Descriptions only, with their cost type, code and unit: no cost, no
	price. Each also carries its Fountain Cost Codes ``activity_code``, so a pick fills it with the rest.
	Needs read on Estimate and on Estimate Template, the four estimating roles. A shared
	Estimate does not count: at v16.61 the doctype-level check passes for anyone one Estimate is shared
	with, and the counts below read every estimate's lines.

	Each line carries the label of the phase it sits in, the template's or the estimate's own, so the
	editor offers a description under a phase of the same name rather than the same number (the
	2026-12-10 meeting: an estimate that renamed 500 to "Electrical and controls" was offered the
	template's "500 Mechanical room" lines). ``review``: whether Estimating Settings flags custom lines,
	and whether this user may review one (:data:`rules.REVIEW_ROLES`).
	"""
	frappe.has_permission("Estimate", "read", throw=True, ignore_share_permissions=True)
	frappe.has_permission("Estimate Template", "read", throw=True, ignore_share_permissions=True)
	names = frappe.get_list(
		"Estimate Template",
		filters={"disabled": 0, "value_stream": ("is", "set")},
		fields=["name", "value_stream"],
		order_by="name asc",
	)
	templates = []
	template_lines = []
	for row in names:
		tpl = frappe.get_doc("Estimate Template", row.name)
		labels = {p.phase_number: p.label for p in tpl.phases}
		templates.append(
			{
				"name": tpl.name,
				"value_stream": tpl.value_stream,
				"phases": [
					{"phase_number": p.phase_number, "label": p.label, "scope_text": p.scope_text}
					for p in tpl.phases
				],
			}
		)
		template_lines.extend(
			{
				"phase_number": l.phase_number,
				"phase_label": labels.get(l.phase_number) or "",
				"description": l.description,
				"cost_type": l.cost_type,
				"cost_code": l.cost_code,
				"activity_code": l.get("activity_code") or "",
				"uom": l.uom,
				"value_stream": tpl.value_stream,
			}
			for l in tpl.lines
		)
	# Counted per activity code too, so rules.line_suggestions can pick the activity used most with the type and
	# code that won; but the limit is on the descriptions with their type, code and unit, as it was before the
	# activity existed. A plain `limit` on the rows would split one description into a row per activity and
	# count fewer descriptions as coding spreads (review of #1598). variant_n is a variant's uses over all its
	# activities; variant_rank numbers the variants, most used first, the rest of the key breaking ties.
	used = frappe.db.sql(
		"""
		select phase_number, phase_label, description, cost_type, cost_code, activity_code, uom, n
		from (
			select v.*, dense_rank() over (
				order by v.variant_n desc, v.phase_number, v.phase_label, v.description, v.cost_type, v.cost_code,
					v.uom
			) as variant_rank
			from (
				select g.*, sum(g.n) over (
					partition by g.phase_number, g.phase_label, g.description, g.cost_type, g.cost_code, g.uom
				) as variant_n
				from (
					select line.phase_number, coalesce(ph.label, '') as phase_label, line.description,
						line.cost_type, line.cost_code, line.activity_code, line.uom, count(*) as n
					from `tabEstimate Line` line
					join `tabEstimate` est on est.name = line.parent
					left join `tabEstimate Phase` ph
						on ph.parent = line.parent and ph.parenttype = 'Estimate'
						and ph.phase_number = line.phase_number
					where line.parenttype = 'Estimate' and coalesce(line.description, '') != ''
						and coalesce(est.status, '') != 'Superseded'
						and not exists (select 1 from `tabEstimate` nx where nx.previous_revision = est.name)
					group by line.phase_number, phase_label, line.description, line.cost_type, line.cost_code,
						line.activity_code, line.uom
				) g
			) v
		) ranked
		where variant_rank <= %(limit)s
		order by variant_rank, n desc
		""",
		{"limit": MAX_USED_DESCRIPTIONS},
		as_dict=True,
	)
	return {
		"templates": templates,
		"suggestions": rules.line_suggestions(template_lines, used),
		"review": {"enabled": _review_on(), "can_review": _can_review()},
	}


# ---------------------------------------------------------------- custom-line review (2026-12-10)


def _review_on():
	"""Whether Estimating Settings flags custom lines for review (off unless switched on)."""
	from erpnext_enhancements.estimating.doctype.estimating_settings import estimating_settings

	return estimating_settings.review_switches()[0]


def _can_review():
	return bool(set(frappe.get_roles()) & set(rules.REVIEW_ROLES))


@frappe.whitelist(methods=["POST"])
def review_custom_line(estimate, line, decision, template=None):
	"""Settle a custom line's review: ``decision`` is ``one_off`` or ``catalog`` (the 2026-12-10 meeting).

	``one_off`` approves the description for this estimate only. ``catalog`` adds it to ``template``, under
	the template phase whose name matches the line's phase (:func:`rules.catalog_phase`), so the editor
	suggests it next time; then it is a catalog line on every estimate. Finance and project management
	review (:data:`rules.REVIEW_ROLES`), and need read on the estimate; adding to a template needs write
	on it. Only the line's three review fields are written, on the row itself, so a decided or open
	estimate is not saved over (the next save of the form keeps them: the controller reads the stored
	row, never the browser's). Only a line marked Needs Review is reviewed, whatever the switch says now: one
	flagged before the review was switched off can still be settled. Returns the line's new
	``{"review_status", "reviewed_by", "reviewed_on"}``.
	"""
	doc = frappe.get_doc("Estimate", estimate)
	doc.check_permission("read")
	if not _can_review():
		frappe.throw(
			_("Reviewing a custom line is for Finance or a project manager ({0}).").format(
				", ".join(rules.REVIEW_ROLES)
			),
			frappe.PermissionError,
		)
	if doc.status == "Superseded":
		frappe.throw(_("This revision is superseded. Review the line on the newest revision."))
	# Not the Estimating Settings switch: it decides whether a save flags a custom line, and a line flagged
	# while it was on keeps its flag after it is turned off (rules.review_status). Refusing here would leave
	# that flag on the line with nobody able to clear it. The line's own Needs Review is the gate below.
	row = next((l for l in doc.lines if l.name == line), None)
	if row is None:
		frappe.throw(
			_("That line is not on {0}. Save the estimate and try again.").format(escape_html(doc.name))
		)
	if (row.get("review_status") or "") != rules.REVIEW_NEEDED:
		frappe.throw(_("Line {0} is not waiting for review.").format(row.idx))
	from erpnext_enhancements.estimating.doctype.estimate.estimate import catalog_keys

	known = catalog_keys()
	if decision == "one_off":
		if not rules.custom_line(row.description, known):
			frappe.throw(
				_("{0} is already in a template, so it needs no review.").format(escape_html(row.description))
			)
		status = rules.REVIEW_ONE_OFF
		message = _("Line {0} ({1}) approved as a one-off.").format(row.idx, escape_html(row.description))
	elif decision == "catalog":
		phase = _add_to_template(doc, row, template, known)
		status = rules.REVIEW_CATALOG
		message = _("Line {0} ({1}) added to template {2}, phase {3}.").format(
			row.idx, escape_html(row.description), escape_html(template), phase
		)
	else:
		frappe.throw(_("Decision must be one_off or catalog."))
	values = {"review_status": status, "reviewed_by": frappe.session.user, "reviewed_on": nowdate()}
	# The row only: update_modified=False keeps the estimate's own timestamp, so a form open on it still saves.
	frappe.db.set_value("Estimate Line", row.name, values, update_modified=False)
	doc.add_comment("Info", message)
	return values


def _add_to_template(doc, row, template, known):
	"""Append ``row``'s description to ``template`` under its matching phase; returns that phase's number."""
	if not template:
		frappe.throw(_("Pick the template to add the line to."))
	tpl = frappe.get_doc("Estimate Template", template)
	tpl.check_permission("write")
	if tpl.disabled:
		frappe.throw(_("Template {0} is disabled. Pick one in use.").format(escape_html(template)))
	label = next((p.label for p in doc.phases if p.phase_number == row.phase_number), "") or ""
	phase = rules.catalog_phase(
		label, row.phase_number, [{"phase_number": p.phase_number, "label": p.label} for p in tpl.phases]
	)
	if phase is None:
		frappe.throw(
			_(
				"Template {0} has no phase like {1}. Add that phase to the template first, or approve the line "
				"as a one-off."
			).format(escape_html(template), escape_html(label or str(row.phase_number))),
			title=_("No matching phase"),
		)
	key = rules.catalog_key(row.description)
	if not any(rules.catalog_key(l.description) == key for l in tpl.lines if l.phase_number == phase):
		# The name of the thing, its type, code and unit; never this job's quantity or cost.
		tpl.append(
			"lines",
			{
				"phase_number": phase,
				"include": 1,
				"description": row.description,
				"cost_type": row.cost_type,
				"cost_code": row.cost_code,
				"activity_code": row.get("activity_code") or "",
				"uom": row.uom,
			},
		)
		tpl.save()
	known.add(key)
	return phase


# ---------------------------------------------------------------- change order request (2026-12-10)


@frappe.whitelist(methods=["POST"])
def decide_change_order_request(estimate, decision, how=None, cause=None, note=None):
	"""Mark a change order request Approved or Not Approved (the 2026-12-10 meeting).

	An estimate on a project is a change order request: a draft proposal, revised with New Revision (each
	revision frozen as it was quoted) and sent as its Quotation. ``decision`` is ``approved`` or
	``not_approved``, for the newest revision only, while it is undecided (Draft, Issued or Accepted:
	:data:`rules.UNDECIDED_STATUSES`).

	* ``approved`` makes the final **Change Order** on the project: its price is the estimate's total, its
	  description the estimate's phases, its cause ``cause`` (Customer Request unless given). The
	  customer's approval is recorded on it with ``how``, through ``api/change_order.record_customer_approval``,
	  so the change order's own rules apply: it needs permission to create and submit Change Orders, and the
	  project manager still approves it and locks it there. The estimate is then Approved, links the change
	  order, and is frozen.
	* ``not_approved`` marks it Not Approved, with ``note`` as the reason; New Revision makes the next try.

	One request, one transaction: a refusal anywhere leaves nothing made. Returns ``{"status",
	"change_order"}``.
	"""
	from erpnext_enhancements.quality.change_orders import CAUSES

	doc = frappe.get_doc("Estimate", estimate)
	doc.check_permission("write")
	if not doc.project:
		frappe.throw(
			_(
				"Only an estimate on a project is a change order request. A new job's estimate is won through its "
				"quotation."
			)
		)
	newer = _newer_revision(doc.name)
	if newer:
		frappe.throw(
			_("This revision has a newer one, {0}. Decide the newest revision.").format(_estimate_link(newer))
		)
	# Two tabs or two calls can both have read the estimate undecided. The row lock makes the second wait for
	# the first to commit, and a locking read returns the latest committed row, not this request's snapshot,
	# so the second then sees the first's decision and stops before it makes a second change order.
	status = frappe.db.get_value("Estimate", doc.name, "status", for_update=True) or doc.status
	if status == "Superseded":
		frappe.throw(_("This revision is superseded. Decide the newest revision."))
	if status in DECIDED_STATUSES:
		frappe.throw(_("This change order request was already marked {0}.").format(_(status)))
	if status not in rules.UNDECIDED_STATUSES:
		frappe.throw(_("An estimate marked {0} is not a change order request to decide.").format(_(status)))
	note = (note or "").strip()
	if decision == "not_approved":
		doc.db_set("status", "Not Approved")
		doc.add_comment(
			"Info",
			_("Change order request not approved.") + (" " + escape_html(note) if note else ""),
		)
		return {"status": "Not Approved", "change_order": None}
	if decision != "approved":
		frappe.throw(_("Decision must be approved or not_approved."))

	how = (how or "").strip()
	if not how:
		frappe.throw(
			_("Say how the customer approved: a signature, an email, or the meeting it was agreed in."),
			title=_("How did they approve?"),
		)
	cause = cause or "Customer Request"
	if cause not in CAUSES:
		frappe.throw(_("Cause must be one of {0}.").format(", ".join(CAUSES)))
	frappe.has_permission("Change Order", "create", throw=True)
	frappe.has_permission("Change Order", "submit", throw=True)
	lines = _line_dicts(doc)
	if not [line for line in lines if not line.get("by_others")]:
		frappe.throw(_("Add a line before approving: a change order needs a price."))
	unpriced = _unpriced_names(lines)
	if unpriced:
		frappe.throw(
			_(
				"These lines have no cost and no sheet price, so the change order would leave them out: {0}"
			).format(unpriced),
			title=_("Lines without a price"),
		)

	co = frappe.new_doc("Change Order")
	co.update(
		{
			"project": doc.project,
			"transaction_date": nowdate(),
			"cause": cause,
			"client_request_description": _cor_description(doc),
			"scope_addendum": _cor_scope(doc),
			"cost_impact": flt(doc.total_amount),
			"cost_basis": _("Priced on estimate {0}, revision {1}{2}.").format(
				doc.name,
				doc.revision or 1,
				_(", quotation {0}").format(doc.quotation) if doc.quotation else "",
			),
			"notes": note or None,
		}
	)
	co.insert()
	from erpnext_enhancements.api.change_order import record_customer_approval

	record_customer_approval(co.name, how)
	doc.db_set({"status": "Approved", "change_order": co.name})
	doc.add_comment(
		"Info",
		_("Approved by the customer ({0}). Made change order {1} at {2}.").format(
			escape_html(how), co.name, rules.money(doc.total_amount)
		),
	)
	return {"status": "Approved", "change_order": co.name}


def _cor_description(doc):
	"""The change order's "what was asked for": the estimate's title, as typed, escaped for a Text Editor."""
	return "<p>{0}</p>".format(escape_html(doc.title or doc.name))


def _cor_scope(doc):
	"""The change order's scope addendum: each priced phase's label and scope text, in phase order."""
	parts = []
	for phase in sorted(doc.phases, key=lambda p: p.phase_number or 0):
		if not flt(phase.amount):
			continue
		head = f"<p><b>{escape_html(phase.label or str(phase.phase_number))}</b></p>"
		text = escape_html(phase.scope_text or "").replace("\n", "<br>")
		parts.append(head + (f"<p>{text}</p>" if text else ""))
	return "".join(parts) or None


# ---------------------------------------------------------------- schedule of values (milestone 2)


def _billed_project(doc):
	"""The project a schedule of values from this estimate bills.

	A change-order estimate names its project. A new job's estimate names only its opportunity (an estimate
	links one or the other since the 2026-12-09 meeting), so it bills the project made from that deal, found
	the way the quotes overview finds it; none yet, or more than one, is a refusal that says which."""
	if doc.project:
		return doc.project
	if not doc.opportunity:
		frappe.throw(
			_(
				"Link the estimate to its opportunity first: a schedule of values bills the project made from it."
			)
		)
	from erpnext_enhancements.estimating.quotes_overview import _projects_of_opportunity

	projects = _projects_of_opportunity(doc.opportunity)
	if not projects:
		frappe.throw(
			_(
				"Opportunity {0} has no project yet. Make the project from the won deal first: a schedule of values bills a project."
			).format(escape_html(doc.opportunity))
		)
	if len(projects) > 1:
		frappe.throw(
			_(
				"Opportunity {0} has more than one project ({1}), so which one this schedule bills is not clear. Make it from a change-order estimate on the right project, or ask Finance."
			).format(escape_html(doc.opportunity), escape_html(", ".join(projects)))
		)
	return projects[0]


@frappe.whitelist(methods=["POST"])
def make_schedule_of_values(estimate, rule="phase_cost_type"):
	"""A draft Schedule of Values filled from the Estimate's priced lines. Returns its name.

	Rows group the estimate's lines by phase and cost type (the 2026-11-04 rule) or one per line, and
	sum to the estimate exactly (``pay_app_math.sov_rows`` asserts the partition). The contract sum
	starts at the estimate's total; the rows stay editable until the schedule is locked.
	"""
	from erpnext_enhancements.estimating import pay_app_math as pm

	doc = frappe.get_doc("Estimate", estimate)
	doc.check_permission("read")
	frappe.has_permission("Schedule of Values", "create", throw=True)
	why = rules.schedule_refusal(doc.status, getattr(doc, "change_order", None))
	if why == "superseded":
		frappe.throw(_("This revision is superseded. Make the schedule from the newest revision."))
	if why == "not_approved":
		frappe.throw(
			_(
				"This change order request was not approved, so there is nothing to bill. If the customer wants "
				"a revised proposal, make a new revision."
			)
		)
	if why == "change_order":
		frappe.throw(
			_(
				"This estimate became Change Order {0}. Add it to the project's schedule of values with Add "
				"Approved Change Orders, so it is billed once."
			).format(doc.change_order)
		)
	project = _billed_project(doc)
	if rule not in ("phase_cost_type", "line"):
		rule = "phase_cost_type"
	rows, check = pm.sov_rows(_phase_dicts(doc), _line_dicts(doc), rule=rule, total=doc.total_amount)
	sov = frappe.new_doc("Schedule of Values")
	sov.update(
		{
			"title": doc.title,
			"project": project,
			# Blank when the deal came from a Lead and no account was picked: the project's account, then.
			"customer": doc.customer or frappe.db.get_value("Project", project, "customer"),
			"basis": "Estimate",
			"estimate": doc.name,
			"estimate_revision": doc.revision,
			"contract_sum": check["total"],
			"company": doc.company,
		}
	)
	for row in rows:
		sov.append(
			"lines",
			{
				k: row[k]
				for k in (
					"item_no",
					"phase_number",
					"phase_label",
					"description",
					"cost_type",
					"scheduled_value",
					"by_others",
					"source_lines",
				)
			},
		)
	sov.insert()
	return sov.name


def _schedule(schedule, ptype="write"):
	sov = frappe.get_doc("Schedule of Values", schedule)
	sov.check_permission(ptype)
	return sov


def _co_description(co):
	"""What the change order adds, in the customer's words: the first line of its scope addendum."""
	from frappe.utils import strip_html

	text = " ".join(strip_html(co.scope_addendum or "").split())
	label = _("Change order {0}").format(co.co_number or co.name)
	return (f"{label}: {text}" if text else label)[:140]


@frappe.whitelist(methods=["POST"])
def add_change_orders(schedule):
	"""Add a row for every approved lump-sum change order of the project not yet on the schedule.

	Approved means submitted and approved by the customer; the row carries the change order's price
	(its signed ``cost_impact``, a credit negative) and the date the customer approved it, which is
	the date that decides the first application it bills on. Returns how many rows were added.

	From v1.909.0 a change order reaches a locked schedule by itself when it is submitted
	(``estimating/links.apply_approved_change_order``), so this is for the ones approved before the
	schedule was locked. A change order with lines changes the schedule's own rows and is skipped here.
	"""
	sov = _schedule(schedule)
	if sov.status == "Closed":
		frappe.throw(_("This schedule is closed: its final pay application has been certified."))
	have = {r.change_order for r in sov.lines if r.change_order}
	# get_list, not get_all: a change order's price and scope go only to people who may read it.
	orders = frappe.get_list(
		"Change Order",
		filters={"project": sov.project, "docstatus": 1, "customer_approved": 1},
		fields=[
			"name",
			"co_number",
			"cost_impact",
			"customer_approved_on",
			"scope_addendum",
			"cause",
			"schedule_of_values",
		],
		order_by="co_number asc",
	)
	added = 0
	for co in orders:
		if co.name in have or co.get("schedule_of_values"):
			continue
		sov.append(
			"lines",
			{
				"item_no": sov_changes.lump_item_no(co.co_number, co.name, [r.item_no for r in sov.lines]),
				"description": _co_description(co),
				"scheduled_value": flt(co.cost_impact),
				"change_order": co.name,
				"approved_on": getdate(co.customer_approved_on) if co.customer_approved_on else None,
			},
		)
		added += 1
	if added:
		sov.save()
	return added


@frappe.whitelist(methods=["POST"])
def lock_schedule(schedule):
	"""Lock the schedule: its lines become the contract breakdown that pay applications bill against."""
	sov = _schedule(schedule)
	if sov.status in ("Locked", "Closed"):
		return sov.name
	sov.save()  # total it up exactly as stored
	problems = sov.lock_problems()
	if problems:
		frappe.throw(
			"<ul>" + "".join(f"<li>{escape_html(p)}</li>" for p in problems) + "</ul>",
			title=_("Not ready to lock"),
		)
	sov.db_set({"status": "Locked", "locked_on": now_datetime(), "locked_by": frappe.session.user})
	sov.add_comment("Info", _("Locked at a contract sum of {0}.").format(rules.money(sov.contract_sum)))
	return sov.name


@frappe.whitelist(methods=["POST"])
def unlock_schedule(schedule):
	"""Unlock a schedule nothing has been certified against, and no change order has changed, yet."""
	sov = _schedule(schedule)
	if frappe.db.exists("Pay Application", {"schedule_of_values": sov.name, "docstatus": 1}):
		frappe.throw(
			_(
				"A pay application has been certified against this schedule, so its lines stay as they are. A change in scope is a change order."
			)
		)
	# A changed line's value is what it was signed at plus its change orders; unlocked, its value could be
	# retyped and the change orders would no longer explain it. Cancel them first, if that is really meant.
	changed_by = frappe.get_all(
		"Change Order",
		filters={"schedule_of_values": sov.name, "docstatus": 1},
		pluck="name",
		order_by="co_number asc",
	)
	if changed_by:
		frappe.throw(
			_(
				"Change orders have changed this schedule's lines, so it stays locked: {0}. A further change "
				"in scope is another change order."
			).format(", ".join(changed_by))
		)
	sov.db_set({"status": "Draft", "locked_on": None, "locked_by": None})
	sov.add_comment("Info", _("Unlocked."))
	return sov.name


@frappe.whitelist(methods=["POST"])
def start_pay_application(schedule, period_to=None, application_type=None):
	"""The next pay application of a locked schedule, as a draft. Returns its name.

	``application_type`` is Progress (the default), Retainage Release or Final (B9).
	"""
	from erpnext_enhancements.estimating import pay_app_math as pm

	sov = _schedule(schedule, "read")
	frappe.has_permission("Pay Application", "create", throw=True)
	kind = application_type or pm.PROGRESS
	if kind not in pm.APPLICATION_TYPES:
		frappe.throw(_("Unknown application type: {0}").format(escape_html(kind)))
	pa = frappe.new_doc("Pay Application")
	pa.schedule_of_values = sov.name
	pa.application_type = kind
	pa.period_to = getdate(period_to) if period_to else getdate(nowdate())
	pa.insert()
	return pa.name


@frappe.whitelist(methods=["GET"])
def pay_application_export(pay_application, format=None):
	"""The portal-ready spreadsheet of a pay application, as an ``.xlsx`` download, or ``.csv`` with
	``format=csv`` (B6, concept card 04; CSV from the 2026-12-10 meeting: some portals take only CSV).

	GET because it reads and writes nothing; read permission on the application is checked. The
	sheet is :func:`erpnext_enhancements.estimating.pay_app_export.rows`: one row per line in portal
	column order, the change orders, the totals and the G702 lines, every figure as stored. Only
	permlevel 0 fields are in it (the amount certified, accounting's, is not), and frappe's
	``make_xlsx`` writes a typed value that starts like a formula as literal text. The CSV is the same rows
	through frappe's ``build_csv_response``, whose writer puts a ``'`` before any text that starts like a
	formula (``=``, ``+``, ``-``, ``@``), for the same reason; numbers stay numbers.
	"""
	from erpnext_enhancements.estimating import pay_app_export

	pa = frappe.get_doc("Pay Application", pay_application)
	pa.check_permission("read")
	rows = pay_app_export.rows(pa.as_dict(), [r.as_dict() for r in pa.lines])
	name = pay_app_export.filename(pa.as_dict())
	if (format or "").strip().lower() == "csv":
		from frappe.utils.csvutils import build_csv_response

		build_csv_response(rows, name)
		return
	from frappe.utils.xlsxutils import build_xlsx_response

	build_xlsx_response(rows, name)


def _pay_application(name):
	pa = frappe.get_doc("Pay Application", name)
	pa.check_permission("write")
	if pa.docstatus != 0:
		frappe.throw(_("This application is already certified."))
	return pa


@frappe.whitelist(methods=["POST"])
def send_for_review(pay_application):
	"""The project manager's "send to accounting": saves the percents and marks it To Review."""
	pa = _pay_application(pay_application)
	pa.status = "To Review"
	pa.sent_for_review_by = frappe.session.user
	pa.sent_for_review_on = now_datetime()
	pa.save()
	return pa.name


@frappe.whitelist(methods=["POST"])
def back_to_progress(pay_application):
	"""Accounting sends it back to the project manager."""
	pa = _pay_application(pay_application)
	pa.status = "Draft"
	pa.save()
	return pa.name
