# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Suppliers answer Requests for Quotation on ``/supplier`` (portals step S1, TASK-2026-03340).

A supplier's contact signs in with an emailed link, sees the submitted Requests for Quotation
sent to their supplier, and answers each line with a price, a lead time and a note. The answer
becomes one **draft** Supplier Quotation for purchasing to review. That draft is the only thing a
supplier can write anywhere in the portal.

**Whose requests.** The same rule as every customer page, with Supplier in place of Customer: the
Suppliers the user holds a Portal Access Grant for (``parties.parties_for_user(user, "Supplier")``:
the grant names the Supplier, and its staff-made Contact is bound to the user and still links to it;
:func:`portal_suppliers`, the twin of ``stripe_payments.core.api.get_portal_customers``). A
request shows when it is submitted (``docstatus = 1``) and its supplier table names one of those
Suppliers. ERPNext's own supplier pages use ``Supplier.portal_users`` instead; we never fill those
rows. The other suppliers on a request are never read into the page.

**"Not yours" reads exactly like "not there".** A request that is a draft, canceled, sent only to
other suppliers or missing gets the same answer, on the page and from the endpoint, so a typed
name tells nobody anything.

**What the answer may set** (:func:`parse_answer`, :func:`build_quotation`). From the supplier: a
rate on **every** line, an optional lead time in days and note per line, and an optional quote
reference and "prices good until" date. Nothing else they send is read. The item, quantity and
unit come from the request's own row, as ERPNext's ``create_supplier_quotation`` does, and the
company and currency from the request and the supplier.

**Only the supplier's own price.** ERPNext can fill a quotation row's ``price_list_rate`` from
figures that are not this supplier's, and then stores the typed rate as a discount against it
(erpnext v16.61.0, ``stock/get_item_details.py`` and ``controllers/taxes_and_totals.py``). On a
quotation the supplier wrote, only their own figure belongs. So every row is written with
``price_list_rate`` and the discount and margin fields at 0, pricing rules off, and the saved
document is checked afterwards (:func:`borrowed_prices`): if any of those fields came back
non-zero, the save is undone and logged rather than kept. A price-list rate of 0 is also what makes
ERPNext keep the typed rate as it is.

**One answer per supplier per request**, drafts included, the same rule ERPNext applies; the
request row is locked while the answer is checked and saved, so two clicks make one draft. To
change an answer, the supplier asks purchasing, who edit the draft.

**The "new request" email** (:func:`notify_new_request`, ``on_submit`` of a Request for
Quotation) replaces ERPNext's own RFQ email, which makes a password-welcome account. It goes only
while Portal Access Settings > Invitations Open is ticked, only to the enabled portal accounts
granted that supplier (``parties.granted_users(supplier, "Supplier")``), and carries no sign-in key: it links to the page, which asks for
the email address and sends a ten-minute link. ERPNext's own RFQ email is refused outright
(``stock_endpoints.refuse_erpnext_supplier_emails``), so this is the only one a supplier gets.
"""

import datetime
import json
import math
import re
from html import unescape
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, get_url, getdate, nowdate

from erpnext_enhancements.portals.customer import get_settings
from erpnext_enhancements.portals.parties import granted_users, parties_for_user
from erpnext_enhancements.portals.route_guard import is_portal_account

RFQ = "Request for Quotation"
RFQ_SUPPLIER = "Request for Quotation Supplier"
SQ = "Supplier Quotation"
SQ_ITEM = "Supplier Quotation Item"

PAGE = "/supplier"
TEMPLATE = "erpnext_enhancements/templates/emails/portals/new_request.html"

#: The Custom Field on Supplier Quotation Item that holds the supplier's note for a line.
NOTE_FIELD = "custom_supplier_note"

#: How many requests the page lists. It says when there are more.
LIST_LIMIT = 50
#: How long a request takes answers after its latest needed-by date (S1 review, 2026-12-01). After
#: that the page shows it as closed and ``answer_request`` refuses. Purchasing closes one sooner by
#: canceling it, which takes it off the page altogether.
ANSWER_GRACE_DAYS = 14
MAX_NOTE = 500
MAX_REFERENCE = 140
MAX_LEAD_DAYS = 730
MAX_RATE = 1_000_000_000
#: How far ahead "prices good until" may be.
MAX_VALID_DAYS = 366
#: How much of a line's description the page shows.
DESCRIPTION_CHARS = 400

#: Copied from the request's row onto the quotation's row. Never from the request body.
FROM_RFQ_ROW = (
	"item_code",
	"item_name",
	"description",
	"qty",
	"uom",
	"stock_uom",
	"conversion_factor",
	"warehouse",
	"material_request",
	"material_request_item",
	"cost_center",
)

#: Price fields on a quotation row that ERPNext could fill from a price list or another
#: supplier's last purchase. All written as 0 and checked after the save.
BORROWED_PRICE_FIELDS = (
	"price_list_rate",
	"base_price_list_rate",
	"discount_percentage",
	"discount_amount",
	"margin_rate_or_amount",
	"rate_with_margin",
)

NOT_FOUND = "That request for quotation was not found."


def _not_found():
	frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)


# ---------------------------------------------------------------------------------------------
# Whose requests
# ---------------------------------------------------------------------------------------------


def portal_suppliers(user=None):
	"""The Suppliers a portal user may see: ``parties.parties_for_user(user, "Supplier")``.

	A Supplier counts only through a Portal Access Grant that names it (made by **Invite to supplier
	portal**), while the granted Contact is bound to this account, still links to that Supplier, and
	was made by staff. A grant for a Customer never opens a Supplier, even on a Contact that links
	both.
	"""
	return sorted(parties_for_user(user or frappe.session.user, "Supplier"))


def _pairs(suppliers, rfq=None):
	"""``[(rfq, supplier, supplier_name)]`` for the supplier rows naming one of ``suppliers``."""
	if not suppliers:
		return []
	filters = {"parenttype": RFQ, "parentfield": "suppliers", "supplier": ["in", list(suppliers)]}
	if rfq:
		filters["parent"] = rfq
	rows = frappe.get_all(RFQ_SUPPLIER, filters=filters, fields=["parent", "supplier", "supplier_name"])
	return [(r["parent"], r["supplier"], r.get("supplier_name") or r["supplier"]) for r in rows]


def answered(rfq_names, suppliers):
	"""``{(rfq, supplier): date}`` for every draft or submitted Supplier Quotation against them."""
	rfq_names = sorted({n for n in rfq_names if n})
	if not rfq_names or not suppliers:
		return {}
	items = frappe.get_all(
		SQ_ITEM,
		filters={"parenttype": SQ, "request_for_quotation": ["in", rfq_names], "docstatus": ["<", 2]},
		fields=["parent", "request_for_quotation"],
	)
	by_quotation = {}
	for row in items:
		by_quotation.setdefault(row["parent"], set()).add(row["request_for_quotation"])
	if not by_quotation:
		return {}
	quotations = frappe.get_all(
		SQ,
		filters={
			"name": ["in", sorted(by_quotation)],
			"supplier": ["in", list(suppliers)],
			"docstatus": ["<", 2],
		},
		fields=["name", "supplier", "transaction_date"],
	)
	found = {}
	for quotation in quotations:
		for rfq in by_quotation.get(quotation["name"], ()):
			found.setdefault((rfq, quotation["supplier"]), quotation.get("transaction_date"))
	return found


def answers_close_on(needed_by_dates, header_date=None):
	"""The last day a request takes answers: its latest needed-by date plus :data:`ANSWER_GRACE_DAYS`.

	``needed_by_dates`` are the lines' ``schedule_date`` (required on every RFQ line); the header's
	``schedule_date`` counts too. None, meaning no cutoff, only when there is no date at all.
	"""
	dates = [getdate(d) for d in [*needed_by_dates, header_date] if d]
	if not dates:
		return None
	return getdate(add_days(max(dates), ANSWER_GRACE_DAYS))


def answers_open(closes_on):
	return closes_on is None or getdate(nowdate()) <= closes_on


def _closes_on_by_request(rfqs):
	"""``{rfq: closes_on}`` for list rows (``name`` and header ``schedule_date``), one query for the lines."""
	names = [r["name"] for r in rfqs]
	dates = {}
	if names:
		for row in frappe.get_all(
			"Request for Quotation Item",
			filters={"parenttype": RFQ, "parent": ["in", names]},
			fields=["parent", "schedule_date"],
		):
			dates.setdefault(row["parent"], []).append(row.get("schedule_date"))
	return {r["name"]: answers_close_on(dates.get(r["name"], []), r.get("schedule_date")) for r in rfqs}


def list_requests(user=None):
	"""What the ``/supplier`` list shows: ``(rows, more)``. Read-only, scoped, submitted only."""
	suppliers = portal_suppliers(user)
	pairs = _pairs(suppliers)
	if not pairs:
		return [], False
	rfqs = frappe.get_all(
		RFQ,
		filters={"name": ["in", sorted({p[0] for p in pairs})], "docstatus": 1},
		fields=["name", "transaction_date", "schedule_date"],
		order_by="transaction_date desc, name desc",
		limit_page_length=LIST_LIMIT + 1,
	)
	more = len(rfqs) > LIST_LIMIT
	rfqs = rfqs[:LIST_LIMIT]
	done = answered([r["name"] for r in rfqs], suppliers)
	closing = _closes_on_by_request(rfqs)
	rows = []
	for rfq in rfqs:
		for name, supplier, supplier_name in pairs:
			if name != rfq["name"]:
				continue
			rows.append(
				frappe._dict(
					rfq=name,
					supplier=supplier,
					supplier_name=supplier_name,
					sent=rfq.get("transaction_date"),
					needed_by=rfq.get("schedule_date"),
					answered_on=done.get((name, supplier)),
					answered=(name, supplier) in done,
					closes_on=closing.get(name),
					closed=not answers_open(closing.get(name)),
				)
			)
	return rows, more


def _plain(html, limit=None):
	"""Text Editor HTML as one line of plain text. A tag becomes a space, so two paragraphs do not
	run together, and entities are decoded because the page escapes everything it prints; left
	encoded, ``R&amp;D`` would show as written."""
	text = " ".join(unescape(re.sub(r"<[^>]*>", " ", html or "")).split())
	if limit and len(text) > limit:
		text = text[: limit - 1].rstrip() + "…"
	return text


def _qty(value):
	"""``5`` for 5.0 and ``2.5`` for 2.5: a quantity as a person writes it."""
	try:
		number = float(value or 0)
	except (TypeError, ValueError):
		return ""
	return f"{number:.3f}".rstrip("0").rstrip(".")


def _message(doc):
	"""The request's message to suppliers as plain text, or "" when it is a template.

	ERPNext renders ``message_for_supplier`` as a Jinja template for its email. This page shows
	text only and renders nothing, so a message with template tags in it is left out rather than
	shown with its tags.
	"""
	if doc.get("use_html"):
		return ""
	raw = doc.get("message_for_supplier") or ""
	if "{{" in raw or "{%" in raw:
		return ""
	return _plain(raw, 1000)


def quotable_request(rfq, supplier, user=None):
	"""The submitted Request for Quotation ``rfq``, when it was sent to ``supplier`` and ``supplier``
	is the user's; None otherwise, whatever the reason."""
	if not rfq or not isinstance(rfq, str) or not supplier or not isinstance(supplier, str):
		return None
	if supplier not in portal_suppliers(user):
		return None
	if not any(p[0] == rfq and p[1] == supplier for p in _pairs([supplier], rfq=rfq)):
		return None
	try:
		doc = frappe.get_doc(RFQ, rfq)
	except frappe.DoesNotExistError:
		return None
	if doc.docstatus != 1 or supplier not in {row.supplier for row in doc.get("suppliers") or []}:
		return None
	return doc


def request_detail(rfq, supplier=None, user=None):
	"""Everything the answer form shows for one request, or None when it is not the user's.

	``supplier`` may be left out when exactly one of the user's suppliers is on the request.
	"""
	if not rfq or not isinstance(rfq, str):
		return None
	if not supplier:
		mine = {p[1] for p in _pairs(portal_suppliers(user), rfq=rfq)}
		if len(mine) != 1:
			return None
		supplier = mine.pop()
	doc = quotable_request(rfq, supplier, user)
	if not doc:
		return None
	supplier_row = next(row for row in doc.suppliers if row.supplier == supplier)
	lines = []
	for row in doc.get("items") or []:
		lines.append(
			frappe._dict(
				row=row.name,
				item_code=row.item_code,
				item_name=row.get("item_name") or row.item_code,
				description=_plain(row.get("description"), DESCRIPTION_CHARS),
				qty=row.get("qty"),
				qty_display=_qty(row.get("qty")),
				uom=row.get("uom"),
				needed_by=row.get("schedule_date"),
				supplier_part_no=frappe.db.get_value(
					"Item Supplier", {"parent": row.item_code, "supplier": supplier}, "supplier_part_no"
				),
			)
		)
	done = answered([doc.name], [supplier])
	closes_on = answers_close_on(
		[row.get("schedule_date") for row in doc.get("items") or []], doc.get("schedule_date")
	)
	return frappe._dict(
		rfq=doc.name,
		supplier=supplier,
		supplier_name=supplier_row.get("supplier_name") or supplier,
		sent=doc.get("transaction_date"),
		needed_by=doc.get("schedule_date"),
		message=_message(doc),
		terms=_plain(doc.get("terms"), 2000),
		# The quotation is saved in the supplier's account currency, so the form says which.
		currency=_currency(supplier, doc.company),
		lines=lines,
		answered=(doc.name, supplier) in done,
		closes_on=closes_on,
		closed=not answers_open(closes_on),
		answered_on=done.get((doc.name, supplier)),
	)


# ---------------------------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------------------------


class AnswerError(Exception):
	"""A problem with what the supplier typed. The message is for them."""


def _text(value, limit, label):
	"""The supplier's text, or :class:`AnswerError`. ``<`` and ``>`` are refused, not stripped.

	Stripping tags is not enough: frappe 16.61.0's ``strip_html_tags`` and its save-time sanitizer
	both look for a complete ``<...>``, so a tag left unclosed (``<img src=x onerror=...``) passed
	both untouched, and ERPNext's item table prints a Small Text column unescaped. A note is plain
	text, so the two characters are simply not allowed.
	"""
	if value in (None, ""):
		return ""
	if not isinstance(value, str):
		raise AnswerError(_("{0} must be text.").format(label))
	text = value.strip()
	if "<" in text or ">" in text:
		raise AnswerError(_("{0} can't contain < or >.").format(label))
	if len(text) > limit:
		raise AnswerError(_("{0} is too long: keep it under {1} characters.").format(label, limit))
	return text


#: A price written with thousands commas, the only way a comma is read: "1,250.50".
_THOUSANDS = re.compile(r"\d{1,3}(,\d{3})+(\.\d+)?")


def _rate(value, line_no):
	if isinstance(value, bool) or value in (None, ""):
		raise AnswerError(_("Line {0}: enter your price.").format(line_no))
	text = str(value).strip().replace("$", "").strip()
	# "1,50" means 1.50 in much of the world and 150 here; a wrong guess is a price nobody typed, so
	# a comma is accepted only as a thousands separator and anything else is asked again.
	if "," in text:
		if not _THOUSANDS.fullmatch(text):
			raise AnswerError(_("Line {0}: use a period for cents, like 1250.50.").format(line_no))
		text = text.replace(",", "")
	try:
		rate = float(text)
	except ValueError:
		raise AnswerError(_("Line {0}: the price must be a number.").format(line_no)) from None
	if not math.isfinite(rate) or rate <= 0:
		raise AnswerError(_("Line {0}: the price must be more than zero.").format(line_no))
	if rate > MAX_RATE:
		raise AnswerError(_("Line {0}: that price is too large.").format(line_no))
	return rate


def _lead_time(value, line_no):
	if value in (None, ""):
		return None
	if isinstance(value, bool):
		raise AnswerError(_("Line {0}: the lead time must be a whole number of days.").format(line_no))
	try:
		days = float(str(value).strip())
	except ValueError:
		raise AnswerError(
			_("Line {0}: the lead time must be a whole number of days.").format(line_no)
		) from None
	if not math.isfinite(days) or days != int(days) or not 0 <= days <= MAX_LEAD_DAYS:
		raise AnswerError(
			_("Line {0}: the lead time must be a whole number of days, up to {1}.").format(
				line_no, MAX_LEAD_DAYS
			)
		)
	return int(days)


def _valid_till(value):
	if value in (None, ""):
		return None
	# The form's date box always sends YYYY-MM-DD. Parsed here rather than by getdate, which
	# guesses at free text and raises frappe's own message on a failure.
	if not isinstance(value, str):
		raise AnswerError(_("Enter the date your prices are good until as a date."))
	try:
		date = datetime.date.fromisoformat(value.strip())
	except ValueError:
		raise AnswerError(_("Enter the date your prices are good until as a date.")) from None
	today = getdate(nowdate())
	if date < today:
		raise AnswerError(_("The date your prices are good until has already passed."))
	if date > getdate(add_days(today, MAX_VALID_DAYS)):
		raise AnswerError(_("The date your prices are good until must be within a year."))
	return date


def parse_answer(doc, lines, quotation_number=None, valid_till=None):
	"""The supplier's answer to ``doc`` as clean values, or :class:`AnswerError`.

	``lines`` is a list (or its JSON) of ``{"row", "rate", "lead_time_days", "note"}``, one per row
	of the request, each row exactly once. Any other key is ignored: nothing from the request body
	reaches the quotation except these four, the quote reference and the date.
	"""
	if isinstance(lines, str):
		try:
			lines = json.loads(lines)
		except ValueError:
			raise AnswerError(_("The answer could not be read. Reload the page and try again.")) from None
	if not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines):
		raise AnswerError(_("The answer could not be read. Reload the page and try again."))

	rows = list(doc.get("items") or [])
	position = {row.name: idx for idx, row in enumerate(rows, start=1)}
	sent = {}
	for line in lines:
		key = line.get("row")
		if not isinstance(key, str) or key not in position or key in sent:
			raise AnswerError(_("The answer does not match this request. Reload the page and try again."))
		sent[key] = line
	missing = [position[row.name] for row in rows if row.name not in sent]
	if missing:
		raise AnswerError(_("Line {0}: enter your price.").format(missing[0]))

	clean = []
	for row in rows:
		line_no = position[row.name]
		line = sent[row.name]
		clean.append(
			frappe._dict(
				rfq_row=row,
				rate=_rate(line.get("rate"), line_no),
				lead_time_days=_lead_time(line.get("lead_time_days"), line_no),
				note=_text(line.get("note"), MAX_NOTE, _("Line {0}: the note").format(line_no)),
			)
		)
	return frappe._dict(
		lines=clean,
		quotation_number=_text(quotation_number, MAX_REFERENCE, _("Your quote reference")),
		valid_till=_valid_till(valid_till),
	)


def _accounting_dimensions():
	try:
		from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
			get_accounting_dimensions,
		)

		return list(get_accounting_dimensions() or [])
	except Exception:
		return []


def _currency(supplier, company):
	try:
		from erpnext.accounts.party import get_party_account_currency

		currency = get_party_account_currency("Supplier", supplier, company)
	except Exception:
		currency = None
	return currency or frappe.get_cached_value("Company", company, "default_currency")


def clear_borrowed_prices(quotation):
	for item in quotation.get("items") or []:
		for field in BORROWED_PRICE_FIELDS:
			item.set(field, 0)
		item.set("margin_type", "")


def borrowed_prices(quotation):
	"""``[(row number, field)]`` for every price field that is not 0 on the quotation."""
	found = []
	for idx, item in enumerate(quotation.get("items") or [], start=1):
		for field in BORROWED_PRICE_FIELDS:
			try:
				value = float(item.get(field) or 0)
			except (TypeError, ValueError):
				value = 1.0
			if value:
				found.append((idx, field))
	return found


def build_quotation(doc, supplier, answer):
	"""An unsaved draft Supplier Quotation for ``answer``. Every field it sets is named here."""
	quotation = frappe.new_doc(SQ)
	quotation.update(
		{
			"supplier": supplier,
			"company": doc.company,
			"transaction_date": nowdate(),
			"currency": _currency(supplier, doc.company),
			# The supplier's typed rate is their price: no buying pricing rule may change it.
			"ignore_pricing_rule": 1,
			"has_unit_price_items": doc.get("has_unit_price_items") or 0,
			"quotation_number": answer.quotation_number or None,
			"valid_till": answer.valid_till,
		}
	)
	project = doc.get("custom_project")
	if project:
		quotation.project = project
	dimensions = _accounting_dimensions()
	for line in answer.lines:
		row = line.rfq_row
		values = {field: row.get(field) for field in FROM_RFQ_ROW}
		values.update({field: row.get(field) for field in dimensions if row.get(field)})
		values.update(
			{
				"project": row.get("project_name") or project or None,
				"request_for_quotation": doc.name,
				"request_for_quotation_item": row.name,
				"supplier_part_no": frappe.db.get_value(
					"Item Supplier", {"parent": row.item_code, "supplier": supplier}, "supplier_part_no"
				),
				"rate": line.rate,
				"lead_time_days": line.lead_time_days,
				NOTE_FIELD: line.note or None,
				"margin_type": "",
			}
		)
		values.update({field: 0 for field in BORROWED_PRICE_FIELDS})
		quotation.append("items", values)
	# The supplier is a Website User with no read on Item. erpnext v16.61.0's _get_item_details skips
	# its Item permission check for exactly this case, a Supplier Quotation saved with
	# ignore_permissions (its own portal answer does the same), so the flag goes on before the
	# fill-in. If a later ERPNext drops that exception, the answer fails loudly, never quietly.
	quotation.flags.ignore_permissions = True
	quotation.run_method("set_missing_values")
	# set_missing_values fills only fields that are still None, and these are 0, but the
	# rule does not rest on that: they are written again just before the save.
	clear_borrowed_prices(quotation)
	return quotation


def _lock_request(rfq):
	"""Lock the request's row until the transaction ends, so a second answer to it waits here."""
	frappe.db.sql("SELECT name FROM `tabRequest for Quotation` WHERE name = %s FOR UPDATE", (rfq,))


def already_answered(rfq, supplier):
	"""True when ``supplier`` has a draft or submitted quotation against ``rfq``. A locking read.

	The lock alone is not the rule. MariaDB's default REPEATABLE READ gives each transaction one
	snapshot, taken at its first plain read, which in a request is long before this point; a plain
	SELECT after waiting on the lock still reads that snapshot and cannot see the quotation the
	other request just committed. A locking read (``FOR UPDATE``) reads the latest committed rows,
	so the answer that waited sees the one that went first. (ERPNext's own portal answer pairs the
	same lock with a plain read.)
	"""
	return bool(
		frappe.db.sql(
			"""SELECT sq.name FROM `tabSupplier Quotation` sq
			JOIN `tabSupplier Quotation Item` sqi ON sqi.parent = sq.name AND sqi.parenttype = 'Supplier Quotation'
			WHERE sq.supplier = %s AND sqi.request_for_quotation = %s AND sq.docstatus < 2
			LIMIT 1 FOR UPDATE""",
			(supplier, rfq),
		)
	)


def _notify_owner(doc, quotation, user):
	"""A bell notification for whoever made the request. Never raises."""
	try:
		from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

		enqueue_create_notification(
			[doc.owner],
			{
				"type": "Alert",
				"document_type": SQ,
				"document_name": quotation.name,
				"subject": _("{0} answered request for quotation {1} on the supplier portal").format(
					quotation.get("supplier_name") or quotation.supplier, doc.name
				),
				"from_user": user,
			},
		)
	except Exception:
		frappe.log_error(
			title="Supplier portal: answer notification not sent", message=frappe.get_traceback()
		)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def answer_request(rfq, supplier, lines, quotation_number=None, valid_till=None):
	"""Save the signed-in supplier's answer to ``rfq`` as one draft Supplier Quotation."""
	user = frappe.session.user
	if not is_portal_account(user):
		frappe.throw(_("This page is for supplier accounts."), frappe.PermissionError)
	doc = quotable_request(rfq, supplier, user)
	if not doc:
		_not_found()
	closes_on = answers_close_on(
		[row.get("schedule_date") for row in doc.get("items") or []], doc.get("schedule_date")
	)
	if not answers_open(closes_on):
		frappe.throw(
			_(
				"This request closed for answers on {0}. If you still want to quote, reply to our email or call us."
			).format(closes_on.isoformat())
		)

	_lock_request(doc.name)
	if already_answered(doc.name, supplier):
		frappe.throw(
			_("You have already answered this request. To change your answer, reply to our email or call us.")
		)
	try:
		answer = parse_answer(doc, lines, quotation_number, valid_till)
	except AnswerError as e:
		frappe.throw(str(e))

	quotation = build_quotation(doc, supplier, answer)
	quotation.insert()
	leaked = borrowed_prices(quotation)
	if leaked:
		# Fail closed: raising rolls the whole request back, so nothing is kept. The Error Log is
		# deferred (queued in Redis, written by the scheduler) because an ordinary insert would be
		# rolled back with everything else, and nobody would hear of it.
		frappe.log_error(
			title="Supplier portal: answer refused, a price field was filled",
			message=f"{doc.name} / {supplier}: {leaked}",
			defer_insert=True,
		)
		frappe.throw(_("Your answer could not be saved. We have been told; please call us."))

	text = _("{0} answered on the supplier portal: {1}.").format(user, quotation.name)
	quotation.add_comment("Info", text)
	doc.add_comment("Info", text)
	_notify_owner(doc, quotation, user)
	return {"ok": True, "rfq": doc.name}


# ---------------------------------------------------------------------------------------------
# The "new request" email
# ---------------------------------------------------------------------------------------------


def _portal_account(email):
	"""``email`` lower-cased when it is an enabled Website User, else None."""
	email = (email or "").strip().lower()
	if not email:
		return None
	row = frappe.db.get_value("User", email, ["name", "user_type", "enabled"], as_dict=True)
	if row and row.enabled and row.user_type == "Website User":
		return row.name.lower()
	return None


def supplier_portal_accounts(supplier):
	"""The enabled portal accounts granted ``supplier`` (``parties.granted_users``), the same rule as
	the page."""
	return {account for account in map(_portal_account, granted_users(supplier, "Supplier")) if account}


def new_request_recipients(row):
	"""Who gets the "new request" email for one supplier row of a Request for Quotation: every
	enabled portal account granted that supplier. Each was invited for that supplier on purpose, and
	each can open the request on the page anyway, so the row's Contact field is not consulted (the
	server does not hold it to the supplier, and the email names both the supplier and the request).
	"""
	return sorted(supplier_portal_accounts(row.supplier))


def answer_url(rfq, supplier):
	return get_url(PAGE + "?" + urlencode({"rfq": rfq, "supplier": supplier}))


def notify_new_request(doc, method=None):
	"""``on_submit`` of a Request for Quotation: email each supplier's portal accounts. Never raises.

	Raising here would stop purchasing from submitting the request, so a failure is logged instead.
	"""
	try:
		if not get_settings().invitations_open:
			return
		from erpnext_enhancements import email_style

		dates = [row.get("schedule_date") for row in doc.get("items") or [] if row.get("schedule_date")]
		needed_by = min(dates) if dates else doc.get("schedule_date")
		for row in doc.get("suppliers") or []:
			recipients = new_request_recipients(row)
			if not recipients:
				continue
			url = answer_url(doc.name, row.supplier)
			frappe.sendmail(
				recipients=recipients,
				subject=_("Request for quotation {0} from Sapphire Fountains").format(doc.name),
				message=email_style.render(
					TEMPLATE,
					{
						"supplier_name": row.get("supplier_name") or row.supplier,
						"rfq": doc.name,
						"line_count": len(doc.get("items") or []),
						"needed_by": frappe.format(needed_by, {"fieldtype": "Date"}) if needed_by else "",
						"answer_url": url,
					},
					title=_("New request for quotation"),
					eyebrow=_("Supplier portal"),
					tagline=True,
				),
				reference_doctype=RFQ,
				reference_name=doc.name,
			)
	except Exception:
		frappe.log_error(title="Supplier portal: new request email not sent", message=frappe.get_traceback())
