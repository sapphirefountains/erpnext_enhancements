"""Project Enhancements module.

Top-level project helper functions (formerly erpnext_enhancements/project_enhancements.py,
folded into this package __init__ during the multi-app consolidation). These are referenced
as erpnext_enhancements.project_enhancements.<fn> from hooks.py and client scripts."""

import frappe
from frappe import _

from erpnext_enhancements import email_style
from erpnext_enhancements import procurement_overview
from erpnext_enhancements import procurement_prices
from erpnext_enhancements import procurement_quantities
from erpnext_enhancements.utils import attachment_copies


def require_project_read(project_name):
	"""Gate the whitelisted procurement feeds on Project read permission.

	These endpoints run raw / ignore-permission queries and return a whole job's
	supplier, quotation, Purchase Order and invoice chain — including vendors and
	amounts — keyed only on a caller-supplied project name. Frappe's `is_whitelisted`
	blocks only Guest, so without this any authenticated account (Website/portal users
	included) could read any project's procurement by enumerating the sequential
	`PRJ-xxxxx` names. Mirrors the Project-read gate on the sibling `pickup_routing`
	endpoints; the `project_procurement_status` MCP tool adds its own `require_doc_read`
	upstream, so this closes the browser path the module README flagged as ungated.

	`check_permission("read")` also honours user-permission (row-level) restrictions, so
	a user with the Project read role but no permission on *this* project is still blocked.
	"""
	frappe.get_doc("Project", project_name).check_permission("read")


def _price_access():
	"""What the person asking may see of prices: ``{"orders": bool, "quotes": bool}``, or ``None``
	for nothing (v1.814.0).

	**The tracker's endpoints ask only for Project read**, and so does the Project form: anyone who
	can open a job can read its procurement feed. Prices are the Purchase Orders' own, so they are
	shown to a person who may read **Purchase Orders**, decided here on the server and not by hiding
	a column in the browser: for anybody else the price keys are not in the response at all. A quote
	is a Supplier Quotation's, so a quote's rate also needs that doctype. On production 17 of the 18
	enabled people who can open a Project can also read Purchase Orders (the one who cannot is an
	HR-only account), so in practice the people who use the tracker see prices; the rule is for the
	one who does not, and for an account added later.

	It is the doctype-level right, like the rest of the feed (which ignores row-level user
	permissions on the documents it lists).
	"""
	if not frappe.has_permission("Purchase Order", "read"):
		return None
	return {"orders": True, "quotes": bool(frappe.has_permission("Supplier Quotation", "read"))}


def _company_currency(project_name):
	"""The currency the amounts are in: the company's, which is what ``base_amount`` is in."""
	try:
		company = frappe.db.get_value("Project", project_name, "company")
		currency = frappe.get_cached_value("Company", company, "default_currency") if company else None
		return currency or frappe.db.get_default("currency")
	except Exception:
		return None


@frappe.whitelist()
def get_procurement_status(project_name):
	"""
	Fetches the procurement status for items linked to a Project.
	Aggregates data from:
	1. Material Requests (External Purchasing & Internal Transfers)
	2. Direct Purchase Orders (No Material Request)
	"""
	if not project_name:
		return {}

	require_project_read(project_name)

	access = _price_access()
	result = _chain_rows(project_name, access)
	# Each line's state and where its item is now (v1.811.0), so the assistant tool's default
	# view carries them as the tracker does. Added keys only: nothing above is renamed.
	_attach_overview(project_name, [row for rows in result.values() for row in rows], access)
	return result


def _chain_rows(project_name, prices=None):
	"""The chain query behind :func:`get_procurement_status`, grouped by the latest stage each
	line has reached. No permission check and no where-now: both callers add their own.

	``prices`` is what the caller may see of prices (:func:`_price_access`). The query always
	reads the price columns, so the two halves of its ``UNION`` stay one shape, but a row only
	carries the price keys (``procurement_prices.PRICE_KEYS``) when ``prices`` is not ``None``."""
	# Combined query for Material Request based flows and Direct Purchase Orders
	sql = """
        SELECT
            *
        FROM (
            /* PART 1: Material Request Flow (External & Internal) */
            SELECT
                'Material Request' as source_doctype,
                mr_item.item_code,
                mr_item.item_name,
                mr_item.qty as mr_qty,
                /* Per-line truth. These are ERPNext's own denormalized rollups on the
                   request line, so they are immune to the OR-join fan-out below (one
                   request line split across two Purchase Orders arrives as two rows)
                   and they already net out amendments, cancellations and returns.
                   Stock-UOM basis throughout: status_updater maintains ordered_qty and
                   received_qty against stock_qty, so stock_qty is the only denominator
                   that makes the ratio mean anything. */
                mr_item.name as mr_item_name,
                mr_item.stock_qty as mr_requested_qty,
                mr_item.ordered_qty as mr_ordered_qty,
                mr_item.received_qty as mr_received_qty,
                /* Both UOMs, so the displayed figure can say which one it is in. A
                   line requested in FT against a stock UOM of Unit is real on this
                   data, and the quantities above are the stock-UOM ones. */
                mr_item.uom as line_uom,
                mr_item.stock_uom as line_stock_uom,
                mr.name as mr_name,
                mr.transaction_date as transaction_date,
                mr.status as mr_status,
                rfq.name as rfq_name,
                rfq.status as rfq_status,
                sq.name as sq_name,
                sq.status as sq_status,
                po.name as po_name,
                po.status as po_status,
                po_item.name as po_item_name,
                po.docstatus as po_docstatus,
                po_item.qty as po_line_qty,
                po_item.received_qty as po_line_received_qty,
                pr.name as pr_name,
                pr.status as pr_status,
                pi.name as pi_name,
                pi.status as pi_status,
                se.name as se_name,
                CASE
                    WHEN se.docstatus=1 THEN 'Submitted'
                    WHEN se.docstatus=2 THEN 'Cancelled'
                    ELSE 'Draft'
                END as se_status,
                COALESCE(pr_item.warehouse, sed.t_warehouse) as warehouse,
                /* For the tracker's filters (v1.811.0): who it is bought from, and the date
                   it is due. The order line's expected date once there is a live order, else
                   the request line's required-by date. Both SELECTs of this UNION carry the
                   same four columns in the same place. */
                COALESCE(po.supplier, sq.supplier) as supplier,
                COALESCE(IF(po.name IS NULL, NULL, po_item.schedule_date), mr_item.schedule_date) as expected_date,
                po_item.conversion_factor as po_conversion_factor,
                /* What the lines cost (v1.814.0), for procurement_prices. The order line's own rate and
                   base amount (company currency), the receipt line, and the quotation line. They reach
                   the response only for a person who may read Purchase Orders. */
                po_item.rate as po_line_rate,
                po_item.base_rate as po_line_base_rate,
                po_item.base_amount as po_line_base_amount,
                po_item.is_free_item as po_line_free,
                po_item.uom as po_line_uom,
                pr_item.name as pr_item_name,
                pr_item.qty as pr_line_qty,
                sq_item.name as sq_item_name,
                sq_item.rate as sq_line_rate,
                sq_item.base_rate as sq_line_base_rate,
                sq_item.base_amount as sq_line_base_amount,
                sq_item.conversion_factor as sq_line_conversion_factor,
                /* The receipt's and the quotation's own docstatus: these two joins carry no docstatus
                   filter (they never did), so a canceled document's line is in the rows. The listing
                   is unchanged; only what is PRICED looks at these (a canceled quote or receipt has
                   no price, a draft one is labeled a draft). */
                pr.docstatus as pr_docstatus,
                sq.docstatus as sq_docstatus,
                /* The old `po_item.qty as ordered_qty` and
                   `COALESCE(pr_item.qty, sed.qty) as received_qty` are gone: both were
                   *one chain row's* quantities being read as the line's totals, so an
                   MR line split across two Purchase Orders reported whichever row came
                   back, and a line received over two Purchase Receipts reported one of
                   them. The per-line rollups selected at the top of this SELECT answer
                   the same question correctly, Stock Entry receipts on internal
                   transfers included. */
                pr.is_subcontracted as is_subcontracted
            FROM
                `tabMaterial Request Item` mr_item
            JOIN
                `tabMaterial Request` mr ON mr.name = mr_item.parent
            LEFT JOIN
                `tabRequest for Quotation Item` rfq_item ON rfq_item.material_request_item = mr_item.name
            LEFT JOIN
                `tabRequest for Quotation` rfq ON rfq.name = rfq_item.parent
            LEFT JOIN
                `tabSupplier Quotation Item` sq_item ON sq_item.request_for_quotation_item = rfq_item.name
            LEFT JOIN
                `tabSupplier Quotation` sq ON sq.name = sq_item.parent
            LEFT JOIN
                `tabPurchase Order Item` po_item ON (
                    po_item.supplier_quotation_item = sq_item.name
                    OR po_item.material_request_item = mr_item.name
                )
            LEFT JOIN
                /* Cancelled orders are not part of the chain. Part 2 has always
                   filtered them; Part 1 never did, which was latent only because this
                   site has no cancelled Purchase Orders yet. */
                `tabPurchase Order` po ON po.name = po_item.parent AND po.docstatus < 2
            LEFT JOIN
                `tabPurchase Receipt Item` pr_item ON pr_item.purchase_order_item = po_item.name
            LEFT JOIN
                `tabPurchase Receipt` pr ON pr.name = pr_item.parent
            LEFT JOIN
                `tabPurchase Invoice Item` pi_item ON (
                    pi_item.pr_detail = pr_item.name
                    OR pi_item.po_detail = po_item.name
                )
            LEFT JOIN
                `tabPurchase Invoice` pi ON pi.name = pi_item.parent
            LEFT JOIN
                `tabStock Entry Detail` sed ON sed.material_request_item = mr_item.name
            LEFT JOIN
                `tabStock Entry` se ON se.name = sed.parent
            WHERE
                (
                    mr_item.project = %(project)s
                    OR mr.custom_project = %(project)s
                    OR rfq.custom_project = %(project)s
                )
                AND mr.docstatus < 2

            UNION ALL

            /* PART 2: Direct Purchase Orders */
            SELECT
                'Purchase Order' as source_doctype,
                po_item.item_code,
                po_item.item_name,
                0 as mr_qty,
                /* No Material Request behind this line. NULL, not 0 — "nobody asked"
                   and "asked for none" are different facts and the feed used to print
                   both as 0. */
                NULL as mr_item_name,
                NULL as mr_requested_qty,
                NULL as mr_ordered_qty,
                NULL as mr_received_qty,
                po_item.uom as line_uom,
                po_item.stock_uom as line_stock_uom,
                NULL as mr_name,
                po.transaction_date as transaction_date,
                NULL as mr_status,
                NULL as rfq_name,
                NULL as rfq_status,
                NULL as sq_name,
                NULL as sq_status,
                po.name as po_name,
                po.status as po_status,
                po_item.name as po_item_name,
                po.docstatus as po_docstatus,
                /* Transaction-UOM basis on this axis, deliberately unlike the request
                   line above: status_updater maintains Purchase Order Item.received_qty
                   against `qty`, not `stock_qty`, so comparing it to stock_qty would be
                   wrong the day a line carries a conversion factor. Every line on this
                   site has conversion_factor = 1 today, which is exactly why the error
                   would be invisible. */
                po_item.qty as po_line_qty,
                po_item.received_qty as po_line_received_qty,
                pr.name as pr_name,
                pr.status as pr_status,
                pi.name as pi_name,
                pi.status as pi_status,
                NULL as se_name,
                NULL as se_status,
                pr_item.warehouse as warehouse,
                po.supplier as supplier,
                po_item.schedule_date as expected_date,
                po_item.conversion_factor as po_conversion_factor,
                po_item.rate as po_line_rate,
                po_item.base_rate as po_line_base_rate,
                po_item.base_amount as po_line_base_amount,
                po_item.is_free_item as po_line_free,
                po_item.uom as po_line_uom,
                pr_item.name as pr_item_name,
                pr_item.qty as pr_line_qty,
                NULL as sq_item_name,
                NULL as sq_line_rate,
                NULL as sq_line_base_rate,
                NULL as sq_line_base_amount,
                NULL as sq_line_conversion_factor,
                pr.docstatus as pr_docstatus,
                NULL as sq_docstatus,
                pr.is_subcontracted as is_subcontracted
            FROM
                `tabPurchase Order Item` po_item
            JOIN
                `tabPurchase Order` po ON po.name = po_item.parent
            LEFT JOIN
                `tabPurchase Receipt Item` pr_item ON pr_item.purchase_order_item = po_item.name
            LEFT JOIN
                `tabPurchase Receipt` pr ON pr.name = pr_item.parent
            LEFT JOIN
                `tabPurchase Invoice Item` pi_item ON (
                    pi_item.pr_detail = pr_item.name
                    OR pi_item.po_detail = po_item.name
                )
            LEFT JOIN
                `tabPurchase Invoice` pi ON pi.name = pi_item.parent
            WHERE
                /* Union of the item-row project and the header project, the rule
                   procurement_project.py declares mandatory: a PO whose HEADER names the
                   project but whose item rows' project is blank (the documented legacy state
                   before cascade_project_to_items, which fills blanks on save only) otherwise
                   never reached this chain query and fell through to the supplementary sweep,
                   where _minimal_item_row reports its full qty as ordered and 0 received —
                   drafts counted as ordered, received orders shown 0%%. Routing them here gives
                   them a real chain row through _line_progress, which honours docstatus and
                   received_qty.

                   The doubled percent sign above is not a typo. This comment travels inside
                   a string MySQLdb binds with Python's own percent operator, so a single
                   percent here is read as a conversion specifier: it raised "not enough
                   arguments for format string" and took the whole procurement panel down for
                   v1.342.4. Prose in a parameterised query must double every percent;
                   tests/test_sql_percent_escaping.py fences it. */
                ifnull(nullif(po_item.project, ''), po.project) = %(project)s
                AND (po_item.material_request_item IS NULL OR po_item.material_request_item = '')
                AND po.docstatus < 2
        ) as combined_results
        ORDER BY
            transaction_date DESC, mr_name DESC, po_name DESC
    """

	data = frappe.db.sql(sql, {"project": project_name}, as_dict=True)

	# Post-processing to group by doctype and format data
	result = {}
	for index, row in enumerate(data):
		progress = _line_progress(row)

		# Determine the latest stage for this procurement chain (Graduation Logic)
		stage = "Material Request"
		if row.get("pi_name"):
			stage = "Purchase Invoice"
		elif row.get("pr_name"):
			stage = "Purchase Receipt"
		elif row.get("se_name"):
			stage = "Stock Entry"
		elif row.get("po_name"):
			stage = "Purchase Order"
		elif row.get("sq_name"):
			stage = "Supplier Quotation"
		elif row.get("rfq_name"):
			stage = "Request for Quotation"

		# Special case for Subcontracting
		if stage == "Purchase Receipt" and row.get("is_subcontracted"):
			stage = "Subcontracting Receipt"

		if stage not in result:
			result[stage] = []

		source_doc_type = row.get("source_doctype")
		source_doc_name = None
		if source_doc_type == 'Material Request':
			source_doc_name = row.get('mr_name')
		elif source_doc_type == 'Purchase Order':
			source_doc_name = row.get('po_name')


		item_row = {
			"source_doc_type": source_doc_type,
			"source_doc_name": source_doc_name,
			"item_code": row.get("item_code"),
			"item_name": row.get("item_name"),
			# Stable identity for this line. The feed's own OR-join can emit the same
			# request line twice (once per Purchase Order it was split across), so an
			# array index is not an identity — it is a position.
			"mr_item": row.get("mr_item_name"),
			"po_item": row.get("po_item_name"),
			# Unique per emitted row, which the child-row names above are not: the
			# fan-out can repeat the same (request line, order line) pair. The browser
			# needs a key that survives re-ordering — an array index makes Vue reuse
			# the wrong DOM nodes the moment a column is sorted, smearing the search
			# highlight spans across rows.
			"row_id": "{0}#{1}".format(
				row.get("mr_item_name") or row.get("po_item_name") or "row", index
			),
			"mr": row.get("mr_name"),
			"mr_status": row.get("mr_status"),
			"rfq": row.get("rfq_name"),
			"rfq_status": row.get("rfq_status"),
			"sq": row.get("sq_name"),
			"sq_status": row.get("sq_status"),
			"po": row.get("po_name"),
			"po_status": row.get("po_status"),
			"pr": row.get("pr_name"),
			"pr_status": row.get("pr_status"),
			"pi": row.get("pi_name"),
			"pi_status": row.get("pi_status"),
			"stock_entry": row.get("se_name"),
			"stock_entry_status": row.get("se_status"),
			"warehouse": row.get("warehouse"),
			"uom": row.get("line_uom"),
			"stock_uom": row.get("line_stock_uom"),
			# This ORDER's own share of the line, kept for the Purchase Order document rollup.
			# For an MR-linked row the progress fields below are Material Request grain (the
			# line's totals across every PO it was split over), so summing them per PO double-
			# counts; _document_rollup swaps in these per-PO figures on a Purchase Order card.
			"po_line_qty": row.get("po_line_qty"),
			"po_line_received_qty": row.get("po_line_received_qty"),
			"po_docstatus": row.get("po_docstatus"),
			# For the filters and the by-item view (v1.811.0, procurement_overview).
			"supplier": row.get("supplier"),
			"expected_date": str(row.get("expected_date")) if row.get("expected_date") else None,
			"conversion_factor": row.get("po_conversion_factor"),
		}
		if prices:
			# Only for a person who may read Purchase Orders: the keys are absent otherwise.
			item_row.update(
				procurement_prices.price_keys(row, orders=prices["orders"], quotes=prices["quotes"])
			)
		# requested_qty / ordered_qty / received_qty / order_status / receive_status /
		# completion_percentage, all computed from THIS line's own quantities. The
		# item row no longer borrows its parent's answer.
		item_row.update(progress)
		result[stage].append(item_row)

	return result


def _line_progress(row):
	"""Per-line quantity progress for one chain row.

	Two shapes reach here. A **Material Request line** answers from ERPNext's own
	denormalized rollups on that line — per-line, so the OR-join fan-out cannot
	inflate them, and already net of amendments, cancellations and returns. A
	**direct Purchase Order line** has no request behind it, so the order is the ask.

	The two use different UOM bases on purpose; see the SELECT comments. Both are
	internally consistent, which is what matters — the ratio is always taken between
	two numbers maintained against the same basis.
	"""
	if row.get("mr_item_name"):
		return procurement_quantities.quantity_progress(
			requested=row.get("mr_requested_qty"),
			ordered=row.get("mr_ordered_qty"),
			received=row.get("mr_received_qty"),
		)

	# Direct Purchase Order line. Only a submitted order is an order; a draft is an
	# intention, reported separately so it is visible without being counted.
	line_qty = row.get("po_line_qty")
	submitted = row.get("po_docstatus") == 1
	return procurement_quantities.quantity_progress(
		requested=None,
		ordered=line_qty if submitted else 0,
		received=row.get("po_line_received_qty"),
		draft_ordered=0 if submitted else line_qty,
	)


# ---------------------------------------------------------------------------
# Document-centric procurement view (custom_material_request_feed)
#
# get_procurement_status() above is item/chain centric (grouped by the latest
# stage of each item's chain). The Project feed instead wants a document-centric
# tree: DocType -> list of documents -> expand a document -> its items (each item
# still carrying its full Doc Chain). get_procurement_documents() builds that on
# top of get_procurement_status(): the chain rows already carry every doc name in
# the chain, so we just regroup them per document, then add any documents that
# are linked to the project but never appeared in a chain.
# ---------------------------------------------------------------------------

# Fixed top-to-bottom order requested for the feed.
PROCUREMENT_DOCTYPE_ORDER = [
	"Material Request",
	"Request for Quotation",
	"Supplier Quotation",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
]

# Maps each procurement DocType to the key it occupies on a chain/item row.
_CHAIN_FIELD = {
	"Material Request": "mr",
	"Request for Quotation": "rfq",
	"Supplier Quotation": "sq",
	"Purchase Order": "po",
	"Purchase Receipt": "pr",
	"Purchase Invoice": "pi",
}

# Date field shown in the document row, per DocType.
_DATE_FIELD = {
	"Material Request": "transaction_date",
	"Request for Quotation": "transaction_date",
	"Supplier Quotation": "transaction_date",
	"Purchase Order": "transaction_date",
	"Purchase Receipt": "posting_date",
	"Purchase Invoice": "posting_date",
}

# DocTypes that carry a single supplier on the header.
_HAS_SUPPLIER = {"Supplier Quotation", "Purchase Order", "Purchase Receipt", "Purchase Invoice"}


def _docstatus_label(docstatus):
	return {0: "Draft", 1: "Submitted", 2: "Cancelled"}.get(docstatus, "")


#: Stages at which a quantity on the document is a *commitment to buy*, as opposed to
#: a request or a quote. Used only for documents that never joined a chain — see
#: :func:`_minimal_item_row`.
_ORDER_STAGE_DOCTYPES = {"Purchase Order", "Purchase Receipt", "Purchase Invoice"}


def _minimal_item_row(doctype, docname, status, item, supplier=None, docstatus=None, prices=None, project=None):
	"""Builds an item row (same shape the feed expects) for a document that was
	not reached through the chain query. Only the document's own chain node is
	populated; upstream/downstream nodes are left blank.

	``prices`` (see :func:`_price_access`) adds the price keys, read from the line's own rate; a
	line that names another job's project has none (``procurement_prices.minimal_price_keys``)."""
	# All that is knowable here is the document's own line quantity — by definition
	# this document is not in a chain, so there is no ordered-against-requested pair
	# to compare. Which side of the fence that quantity falls on depends on the stage:
	# a Material Request line is an ask, a Purchase Order line is an order. The old
	# code put it in `ordered_qty` for every doctype, so an untouched request rendered
	# as fully ordered here too.
	qty = item.get("qty") or 0
	if doctype in _ORDER_STAGE_DOCTYPES and docstatus == 0:
		# A draft is an intention. Only a submitted order is ordered (procurement_quantities), and
		# this was the one path where a draft still counted: a draft Purchase Order that never
		# joined a chain read "Ordered" and was added to the item's ordered total. Its quantity is
		# reported as draft, the way a chain row reports it, and the line reads To order.
		progress = procurement_quantities.quantity_progress(
			requested=None, ordered=0, received=0, draft_ordered=qty
		)
	elif doctype == "Purchase Receipt" and docstatus == 1:
		# A submitted receipt with no order behind it (a store run): the goods are here. It used
		# to read "Not Received" on the receipt that received it (v1.811.0).
		progress = procurement_quantities.quantity_progress(requested=None, ordered=qty, received=qty)
	elif doctype in _ORDER_STAGE_DOCTYPES:
		progress = procurement_quantities.quantity_progress(requested=None, ordered=qty, received=0)
	else:
		progress = procurement_quantities.quantity_progress(requested=qty, ordered=0, received=0)

	row = {
		"source_doc_type": doctype,
		"source_doc_name": docname,
		"item_code": item.get("item_code"),
		"item_name": item.get("item_name"),
		"mr_item": None,
		"po_item": None,
		"mr": None, "mr_status": None,
		"rfq": None, "rfq_status": None,
		"sq": None, "sq_status": None,
		"po": None, "po_status": None,
		"pr": None, "pr_status": None,
		"pi": None, "pi_status": None,
		"stock_entry": None, "stock_entry_status": None,
		"warehouse": item.get("warehouse"),
		"uom": item.get("uom"),
		"stock_uom": item.get("stock_uom"),
		"supplier": supplier,
		"expected_date": str(item.get("schedule_date")) if item.get("schedule_date") else None,
		"conversion_factor": item.get("conversion_factor"),
		# This document never joined a chain, so the row has no mr_item/po_item to key
		# on — but the child row it was built from has its own name, which is identity
		# enough for the browser's row key.
		"row_id": "{0}#{1}".format(doctype, item.get("name") or item.get("item_code")),
	}
	row.update(progress)
	if prices:
		row.update(
			procurement_prices.minimal_price_keys(
				doctype, docstatus, item, project=project, orders=prices["orders"], quotes=prices["quotes"]
			)
		)
	field = _CHAIN_FIELD[doctype]
	row[field] = docname
	row[field + "_status"] = status
	return row


def _supplementary_documents(project_name, doctype, existing_names, prices=None):
	"""Finds documents of `doctype` linked to the project (via item.project or the
	parent's project/custom_project field) that are not already present, and
	returns {docname: [item_row, ...]} for them."""
	item_doctype = f"{doctype} Item"
	existing = set(existing_names)

	candidate_names = set()

	item_meta = frappe.get_meta(item_doctype)
	if item_meta.has_field("project"):
		for r in frappe.get_all(
			item_doctype, filters={"project": project_name}, fields=["parent"], distinct=True
		):
			candidate_names.add(r.parent)

	parent_meta = frappe.get_meta(doctype)
	for field in ("custom_project", "project"):
		if parent_meta.has_field(field):
			for name in frappe.get_all(doctype, filters={field: project_name}, pluck="name"):
				candidate_names.add(name)

	candidate_names -= existing
	if not candidate_names:
		return {}

	header_fields = ["name", "status", "docstatus"]
	if doctype in _HAS_SUPPLIER:
		header_fields.append("supplier")
	valid = frappe.get_all(
		doctype,
		filters={"name": ["in", list(candidate_names)], "docstatus": ["<", 2]},
		fields=header_fields,
	)

	item_fields = ["name", "parent", "item_code", "item_name", "qty"]
	# Guarded per field: these child tables are not uniform, and a missing column here
	# raises rather than degrades. `_supplementary_documents` is wrapped in a bare
	# except upstream, so an unguarded read would silently drop a whole doctype group
	# from the feed rather than erroring visibly.
	for optional in ("warehouse", "uom", "stock_uom", "schedule_date", "conversion_factor"):
		if item_meta.has_field(optional):
			item_fields.append(optional)
	if prices:
		# The money, and the project the line names (another job's line is not this job's spend).
		for optional in (
			"rate", "base_rate", "base_amount", "is_free_item", "allow_zero_valuation_rate", "project"
		):
			if item_meta.has_field(optional):
				item_fields.append(optional)

	result = {}
	for v in valid:
		status = v.status or _docstatus_label(v.docstatus)
		items = frappe.get_all(item_doctype, filters={"parent": v.name}, fields=item_fields)
		result[v.name] = [
			_minimal_item_row(
				doctype, v.name, status, it, supplier=v.get("supplier"), docstatus=v.docstatus,
				prices=prices, project=project_name,
			)
			for it in items
		]
	return result


def _document_rollup(items, doctype=None):
	"""Requested / ordered / received totalled across one document's item rows.

	**De-duplicates before summing, and that is the whole reason this is a function.**
	The feed's Purchase Order join matches ``supplier_quotation_item OR
	material_request_item``, so a request line reachable by both paths comes back more
	than once — on PRJ-00566 that is 19 rows for MAT-MR-2026-00001's 10 lines. A naive
	``sum(row["ordered_qty"] for row in items)`` nearly doubles the total. Keying on the
	child row name collapses the duplicates; rows with no child row of their own (the
	supplementary sweep builds those) are distinct objects and count once each.

	On a **Purchase Order** card the per-line progress is the wrong grain for MR-linked rows:
	those ``ordered_qty`` / ``received_qty`` values are the *Material Request line's* totals
	across every PO it was split over, so an MR line for 10 split PO-A=4 / PO-B=6 rolls each PO
	card up to 10 and summing the cards reports 20 ordered against 10 asked. For a PO card the
	row's own ``po_line_qty`` / ``po_line_received_qty`` are this order's real share, so they
	are recomputed into per-order progress before the sum. (Purchase Receipt / Invoice cards are
	left at MR grain: their correct per-receipt share is not carried on the row, and the PO-line
	total would be a *different* over-count there — a separate fix.)
	"""
	rows = procurement_quantities.dedupe_lines(items)
	if doctype == "Purchase Order":
		rows = [_po_grain_row(r) for r in rows]
	return procurement_quantities.rollup_quantity_progress(rows)


def _po_grain_row(row):
	"""A copy of one feed row whose progress reflects THIS Purchase Order's own share.

	Only MR-linked rows are rewritten (they carry the wrong-grain MR-line totals); a direct-PO
	row already carries per-order figures from :func:`_line_progress`. Reuses
	``quantity_progress`` so the derived status/percent fields stay consistent with the rest.
	"""
	if not row.get("mr_item") or row.get("po_line_qty") is None:
		return row
	submitted = row.get("po_docstatus") == 1
	po_qty = row.get("po_line_qty")
	progress = procurement_quantities.quantity_progress(
		requested=po_qty,
		ordered=po_qty if submitted else 0,
		received=row.get("po_line_received_qty"),
		draft_ordered=0 if submitted else po_qty,
	)
	adjusted = dict(row)
	adjusted.update(progress)
	return adjusted


def _fetch_doc_meta(doctype, names, prices=None):
	"""Bulk-fetches header metadata (date, supplier, status) for a set of documents. With ``prices``,
	an order's or a quotation's header total too (``base_total``, company currency)."""
	if not names:
		return {}
	date_field = _DATE_FIELD[doctype]
	fields = ["name", "status", "docstatus", f"{date_field} as doc_date"]
	if doctype in _HAS_SUPPLIER:
		fields.append("supplier")
	# Drives the tracker's "Receive" action: whether this order still has goods
	# outstanding is a question about the number, not the status label.
	if doctype == "Purchase Order":
		fields.append("per_received")
	if prices and doctype in ("Purchase Order", "Supplier Quotation"):
		fields.append("base_total")
	rows = frappe.get_all(doctype, filters={"name": ["in", list(names)]}, fields=fields)
	return {r.name: r for r in rows}


_PRICED_DOCTYPES = ("Purchase Order", "Purchase Receipt", "Supplier Quotation")


def _line_counts(doctype, names):
	"""``{document: number of lines}`` for a few documents, in one query: how many lines each
	document has in all, so a total for *this job's* lines can say when it is not the whole."""
	names = list(names or ())
	if not names:
		return {}
	rows = frappe.db.sql(
		"select parent, count(*) as n from `tab{0} Item` where parent in %(names)s group by parent".format(doctype),
		{"names": tuple(names)},
		as_dict=True,
	)
	return {r["parent"]: r["n"] for r in rows}


def _price_total(doctype, rows, meta, line_count):
	"""A document's price total for this job's lines (``procurement_prices.document_total``), with
	whether it is only part of the document: an order can span several jobs, and the lines this job
	holds are then not the order. ``doc_total`` is the whole order's (or quotation's) own total, only
	when it differs."""
	total = procurement_prices.document_total(doctype, rows)
	if not total:
		return None
	partial = bool(line_count) and total["job_lines"] < line_count
	total["partial"] = partial
	total["doc_lines"] = line_count
	total["doc_total"] = None
	if partial and meta.get("base_total") is not None and doctype != "Purchase Receipt":
		total["doc_total"] = float(meta.get("base_total") or 0)
	return total


@frappe.whitelist()
def get_procurement_documents(project_name):
	"""Document-centric procurement feed for a Project.

	Returns an ordered list (Material Request -> ... -> Purchase Invoice, empty
	groups omitted):

		[
			{
				"doctype": "Material Request",
				"open_rule": "<what open means here>" | None,
				"documents": [
					{"name", "date", "supplier", "status", "is_open", "items": [<item row>, ...]},
					...
				],
			},
			...
		]

	Each item row keeps the full Doc Chain fields (mr/rfq/sq/po/pr/pi + statuses).
	``is_open`` / ``open_rule`` come from ``procurement_quantities.document_is_open`` and
	drive the tracker's Print → Open choice; both are ``None`` for a doctype with no "open".

	Since v1.811.0 each item row also says what it is waiting on (``line_state`` and friends)
	and where its item is now (``where_now``, ``where_now_text``); see
	:func:`get_procurement_overview` and ``procurement_overview``.
	"""
	if not project_name:
		return []

	require_project_read(project_name)
	output, _rows, _items, _located = _documents_and_overview(project_name, _price_access())
	return output


def _documents_and_overview(project_name, prices=None):
	"""``(groups, rows, items, located)``: the document tree, its distinct item rows with their
	state and where-now attached, the by-item rows, and whether the where-now lookup worked.

	``prices`` is what the caller may see of prices (:func:`_price_access`); ``None`` leaves every
	price key out of every row and every document."""
	# 1. Flatten the chain rows (each already carries every doc name in its chain).
	status = _chain_rows(project_name, prices)
	chain_rows = [item for items in status.values() for item in items]

	# 2. Group every chain row under each document it belongs to.
	doc_items = {dt: {} for dt in PROCUREMENT_DOCTYPE_ORDER}
	for row in chain_rows:
		for dt, field in _CHAIN_FIELD.items():
			docname = row.get(field)
			if docname:
				doc_items[dt].setdefault(docname, []).append(row)

	# 3. Add documents linked to the project that never appeared in a chain.
	for dt in PROCUREMENT_DOCTYPE_ORDER:
		try:
			supplementary = _supplementary_documents(project_name, dt, doc_items[dt].keys(), prices)
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"Procurement feed: supplementary {dt} failed")
			supplementary = {}
		for docname, items in supplementary.items():
			doc_items[dt].setdefault(docname, []).extend(items)

	# 4. Assemble the ordered output, skipping empty groups.
	output = []
	for dt in PROCUREMENT_DOCTYPE_ORDER:
		names = list(doc_items[dt].keys())
		if not names:
			continue
		meta = _fetch_doc_meta(dt, names, prices)
		line_counts = _line_counts(dt, names) if prices and dt in _PRICED_DOCTYPES else {}
		documents = []
		for name in names:
			m = meta.get(name) or {}
			items = doc_items[dt][name]
			# Not `status`: that name already holds get_procurement_status() above.
			doc_status = m.get("status") or _docstatus_label(m.get("docstatus"))
			documents.append(
				{
					"name": name,
					"date": str(m.get("doc_date")) if m.get("doc_date") else None,
					"supplier": m.get("supplier"),
					"status": doc_status,
					"docstatus": m.get("docstatus"),
					"per_received": m.get("per_received"),
					# True / False, or None where this doctype has no notion of open. Decided
					# here, once, so the print dialog's Open choice and the MCP tool read
					# the same answer rather than each re-deriving it from the status.
					"is_open": procurement_quantities.document_is_open(
						dt, m.get("docstatus"), doc_status, m.get("per_received")
					),
					"items": items,
					# Totals across this document's lines, computed here rather than in
					# the browser so the MCP tool gets them too and so the de-duplication
					# happens where the child row names are known.
					"rollup": _document_rollup(items, dt),
				}
			)
			if prices and dt in _PRICED_DOCTYPES:
				# This document's total for the job's lines (v1.814.0). Absent without price access.
				documents[-1]["price_total"] = _price_total(dt, items, m, line_counts.get(name))
		# Newest documents first.
		documents.sort(key=lambda d: (d["date"] or "", d["name"]), reverse=True)
		output.append(
			{
				"doctype": dt,
				# What "open" means for this doctype, in words, or None when it has no Open.
				"open_rule": procurement_quantities.OPEN_RULES.get(dt),
				"documents": documents,
			}
		)

	# 5. Each line's state and where its item is now: one pass over the distinct rows (the same
	#    dict sits under every document its chain touches), one lookup for the whole project.
	rows, seen = [], set()
	for dt in PROCUREMENT_DOCTYPE_ORDER:
		for doc_rows in doc_items[dt].values():
			for row in doc_rows:
				if id(row) not in seen:
					seen.add(id(row))
					rows.append(row)
	items, located = _attach_overview(project_name, rows, prices)
	return output, rows, items, located


def _today():
	from frappe.utils import nowdate

	return nowdate()


def _attach_overview(project_name, rows, prices=None):
	"""Attach each line's state and where-now (``procurement_overview.attach``) and return
	``(by-item rows, located)``.

	The where-now is a second opinion on top of the feed, read from the stock ledger
	(``inventory_enhancements.project_stock``): a fixed handful of queries for the whole
	project. If it fails, the feed still answers, every line still has its state, and
	``located`` is False so the tracker can say the locations could not be read instead of
	showing blanks that look like "nowhere". The failure goes to the Error Log.
	"""
	found = None
	try:
		from erpnext_enhancements.inventory_enhancements import project_stock

		codes = {row.get("item_code") for row in rows if row.get("item_code")}
		found = project_stock.places_for(project_name, codes)["items"]
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Procurement feed: where-now lookup failed")
	items = procurement_overview.attach(rows, found, _today(), prices=bool(prices))
	return items, found is not None


@frappe.whitelist()
def get_procurement_overview(project_name):
	"""Everything the Project form's Procurement Tracker draws (v1.811.0).

	``{"groups", "items", "filters", "located", "today"}``:

	* ``groups`` -- :func:`get_procurement_documents`, unchanged in shape.
	* ``items`` -- the tracker by item: one row per item for the project, with requested,
	  ordered and received across every document, its suppliers and documents, and where it is
	  now (``procurement_overview.by_item``).
	* ``filters`` -- the suppliers, states and locations at least one line is in, so the tracker
	  offers no filter that matches nothing.
	* ``located`` -- False when the where-now lookup failed; the tracker says so.

	Gated on Project read like every tracker endpoint.
	"""
	if not project_name:
		return {"groups": [], "items": [], "filters": {}, "located": True, "today": _today()}

	require_project_read(project_name)
	access = _price_access()
	output, rows, items, located = _documents_and_overview(project_name, access)
	overview = {
		"groups": output,
		"items": items,
		"filters": procurement_overview.filter_options(rows, items),
		"located": located,
		"today": _today(),
	}
	if access:
		# Only for a person who may read Purchase Orders: without it there is no ``prices`` key, and
		# no price anywhere else in the response.
		overview["prices"] = dict(
			procurement_prices.spent_total(items),
			currency=_company_currency(project_name),
			quotes=access["quotes"],
		)
	return overview


def sync_attachments_from_opportunity(doc, method):
	"""
	Sync attachments from the linked Opportunity (and its parent Lead) to the Project.

	Reads the persisted ``custom_opportunity`` link (with a fallback to the
	legacy in-memory ``custom_sales_opportunity`` attribute, which only ever
	existed within the creation request — the v1.3.0 note on the retired
	``opportunity_enhancements.make_project`` override, removed in v1.882.0). Idempotent: a file the Project already holds (same stored URL or
	same name) is never re-copied, and a file the sources carry twice is copied
	once (``attachment_copies.files_to_copy``, v1.749.1), so running on every save
	just picks up late additions. The creation job asks the same rule a moment
	after this runs inside its ``project.insert``.

	Copies nothing for someone who cannot read the Opportunity (v1.882.0 review). Projects User,
	HR User, HR Manager and Website Manager can save a Project and cannot read a deal, and the
	Link field only checks that the deal exists, so without this, naming any Opportunity on a
	Project would hand its files to them. The creator's job runs as Administrator, and its
	endpoint already requires write on the Opportunity. A name that is not an Opportunity at all
	is refused too: the file query below matches ``attached_to_name`` on any DocType.
	"""
	source_opportunity = doc.get("custom_opportunity") or doc.get("custom_sales_opportunity")
	if not source_opportunity:
		return
	if frappe.session.user != "Administrator":
		try:
			permitted = frappe.has_permission("Opportunity", "read", doc=source_opportunity)
		except Exception:
			# frappe loads the document to judge it, and raises when there is none.
			permitted = False
		if not permitted:
			return

	# 1. Get the files ALREADY on this Project (prevent duplicates)
	existing_files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Project", "attached_to_name": doc.name},
		fields=["file_name", "file_url"],
	)

	# 2. Identify all related IDs (Opportunity + original Lead)
	ids_to_check = [source_opportunity]

	# We need to load the Opportunity to see if it has a parent Lead
	try:
		# Try loading as standard Opportunity
		source_opp = frappe.get_doc("Opportunity", source_opportunity)

		# Check if it is linked to a Lead (standard field 'party_name' or 'lead')
		if source_opp.opportunity_from == "Lead" and source_opp.party_name:
			ids_to_check.append(source_opp.party_name)

	except Exception:
		# If standard load fails, it might be a 'CRM Opportunity' (custom app)
		# We try to find the Lead ID from the ID string itself if possible
		pass

	# 3. Find files attached to ANY of these IDs (Opportunity OR Lead)
	# We filter ONLY by name, ignoring the DocType, to catch both Lead and Opp files
	source_files = frappe.get_all(
		"File",
		filters={"attached_to_name": ["in", ids_to_check]},
		fields=["file_name", "file_url", "is_private", "attached_to_name"],
		order_by="creation asc",
	)

	copied_count = 0

	# 4. Copy the files the Project does not hold yet, one of each
	for file in attachment_copies.files_to_copy(existing_files, source_files):
		try:
			new_file = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": file.file_name,
					"file_url": file.file_url,
					"attached_to_doctype": "Project",
					"attached_to_name": doc.name,
					"is_private": file.is_private,
				}
			)
			new_file.insert(ignore_permissions=True)
			copied_count += 1
		except Exception as e:
			frappe.log_error(f"Error copying {file.file_name}: {e!s}")

	# 5. Success Message
	if copied_count > 0:
		frappe.msgprint(f"Success: Synced {copied_count} attachments (from Opportunity/Lead).")


def send_project_start_reminders():
	"""
	Sends email reminders for projects starting today.
	Run daily at midnight.
	"""
	today = frappe.utils.nowdate()
	projects = frappe.get_all(
		"Project",
		filters={"expected_start_date": today},
		fields=["name", "project_name", "expected_start_date"],
	)

	if not projects:
		return

	settings = frappe.get_single("ERPNext Enhancements Settings")
	if not settings.project_reminder_emails:
		return

	recipients = [row.email for row in settings.project_reminder_emails if row.email]
	if not recipients:
		return

	for project in projects:
		subject = _("Project Reminder: {0} starts today").format(project.project_name or project.name)

		message = email_style.wrap(
			email_style.rich(
				_("The project <b>{0}</b> is expected to start today ({1}).").format(
					frappe.utils.escape_html(project.project_name or project.name),
					project.expected_start_date,
				)
			)
			+ email_style.button(frappe.utils.get_url_to_form("Project", project.name), _("View Project")),
			title=subject,
			eyebrow=_("Projects"),
		)

		frappe.sendmail(recipients=recipients, subject=subject, message=message)


def get_dashboard_data(data):
	"""
	Override Project dashboard to include documents linked via custom_project field,
	plus a Travel group (Travel Trip links Projects through its read-only
	``project`` mirror field — see travel_management).
	"""
	if not data:
		data = {}

	if "non_standard_fieldnames" not in data:
		data["non_standard_fieldnames"] = {}

	data["non_standard_fieldnames"].update(
		{
			"Material Request": "custom_project",
			"Request for Quotation": "custom_project",
			"Travel Trip": "project",
		}
	)

	data.setdefault("transactions", []).append(
		{"label": _("Travel"), "items": ["Travel Trip"]}
	)

	# The job's site warehouse (v1.801.0, inventory_enhancements/job_sites.py): a Warehouse
	# whose custom_job_site_project is this Project. From there, the Warehouse form's "Open
	# Stock Scan" shows what is on site. Only once the field exists: the dashboard counts
	# with a query on that column, and before the patch has run the Project form would fail
	# to load its connections over a column that is not there.
	if _job_sites_ready():
		data["non_standard_fieldnames"]["Warehouse"] = "custom_job_site_project"
		data["transactions"].append({"label": _("Job Site"), "items": ["Warehouse"]})

	return data


def _job_sites_ready():
	"""Whether Warehouse.custom_job_site_project exists. Never raises: this runs on every
	Project form load."""
	try:
		from erpnext_enhancements.inventory_enhancements import job_sites

		return job_sites.ready()
	except Exception:
		return False


@frappe.whitelist()
def get_project_comments(project_name):
	"""
	Retrieves standard comments for a given project. Requires read permission on the Project.
	"""
	if not project_name:
		return []
	frappe.has_permission("Project", "read", doc=project_name, throw=True)

	# Fetch standard comments linked to the project
	comments = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Project",
			"reference_name": project_name,
			"comment_type": "Comment"
		},
		fields=["name", "content", "owner", "creation"],
		order_by="creation desc"
	)

	# Get user details in bulk to avoid N+1 queries
	user_ids = [c.get("owner") for c in comments]
	if not user_ids:
		return []

	# Get user images
	user_ids = [c.owner for c in comments if c.owner]
	user_map = {}
	if user_ids:
		users = frappe.get_all(
			"User",
			filters={"name": ["in", list(set(user_ids))]},
			fields=["name", "full_name", "user_image"]
		)
		user_map = {u.name: u for u in users}

	# Combine comment data with user details
	for comment in comments:
		user = user_map.get(comment.get("owner"))
		if user:
			comment["full_name"] = user.get("full_name")
			comment["user_image"] = user.get("user_image")
		else:
			comment["full_name"] = comment.get("owner")
			comment["user_image"] = None

	return comments


@frappe.whitelist(methods=["POST"])
def add_project_comment(project_name, comment_text):
	"""
	Adds a standard comment to a project. Requires read permission on the Project, the same
	right the Desk's own comment box asks for; the Comment row itself is then inserted with
	``ignore_permissions``.
	"""
	if not project_name or not comment_text:
		frappe.throw(_("Project name and comment text are required."))
	frappe.has_permission("Project", "read", doc=project_name, throw=True)

	doc = frappe.new_doc("Comment")
	doc.comment_type = "Comment"
	doc.reference_doctype = "Project"
	doc.reference_name = project_name
	doc.content = comment_text
	doc.insert(ignore_permissions=True)

	# Refetch the comment to include user details for the frontend
	user_details = frappe.get_doc("User", doc.owner)

	return {
		"name": doc.name,
		"content": doc.content,
		"owner": doc.owner,
		"creation": doc.creation,
		"full_name": user_details.full_name,
		"user_image": user_details.user_image
	}


@frappe.whitelist(methods=["POST"])
def delete_project_comment(project_name, comment_name):
	"""
	Deletes a comment if the user is the owner.
	"""
	if not comment_name:
		frappe.throw(_("Comment name is required."))

	try:
		comment = frappe.get_doc("Comment", comment_name)

		if comment.owner != frappe.session.user:
			frappe.throw(_("You are not allowed to delete this comment."))

		comment.delete(ignore_permissions=True)
		return {"success": True}
	except frappe.PermissionError:
		frappe.throw(_("You are not allowed to delete this comment."))
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Comment Deletion Failed")
		return {"success": False, "error": str(e)}


@frappe.whitelist(methods=["POST"])
def update_project_comment(project_name, comment_name, comment_text):
	if not comment_name or not comment_text:
		frappe.throw(_("Comment name and comment text are required."))

	try:
		comment = frappe.get_doc("Comment", comment_name)

		if comment.owner != frappe.session.user:
			frappe.throw(_("You are not allowed to edit this comment."))

		comment.content = comment_text
		comment.save(ignore_permissions=True)

		user_details = frappe.get_doc("User", comment.owner)

		return {
			"name": comment.name,
			"content": comment.content,
			"owner": comment.owner,
			"creation": comment.creation,
			"full_name": user_details.full_name,
			"user_image": user_details.user_image
		}

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Error updating project comment")
		return {"error": str(e)}
