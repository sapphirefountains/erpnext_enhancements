"""KPI snapshot engine — nightly precompute of department KPIs.

Mirrors the Morning Briefing pattern (api/briefing.py): a cron entry checks the
master switch and hands a batch to the ``long`` queue; the batch builds one
**KPI Snapshot** per department, committing per-department so one slow/broken
aggregator can't sink the rest. Each aggregator is a pure read over the same
doctypes the dashboard catalog cites (Sales Invoice / Purchase Invoice / Payment
Entry as the post-QBO-sync system of record, Opportunity / Lead, Sapphire
Maintenance Record / Contract, etc.) — it never calls QBO/Stripe live; freshness
of those syncs is recorded in ``source_freshness_json`` so a stale upstream shows
a Watch badge instead of a silently-wrong number.

Adding a department is one entry in ``AGGREGATORS`` returning
``{"values": [...], "freshness": {...}}``, plus its name in the ``department``
Select on KPI Snapshot and KPI Target and a role set in ``api.kpi.DEPARTMENT_ROLES``;
``tests/test_kpi_departments.py`` fails the build when those disagree.

Settings: the "KPI Dashboards" section of ERPNext Enhancements Settings —
``kpi_dashboards_enabled`` master switch (default off, the app's staged-rollout
convention) and ``kpi_snapshot_retention_days``.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, getdate, now_datetime, nowdate

from erpnext_enhancements.crm_enhancements.attribution import UNKNOWN_LEAD_SOURCE
from erpnext_enhancements.crm_enhancements.historical import exclude_sql
from erpnext_enhancements.kpi_dashboards import metrics

DEFAULT_RETENTION_DAYS = 120

# Department -> aggregator. A department absent here has no snapshot yet (the
# endpoint reports it as "not configured").
# AGGREGATORS is defined at the bottom, once the aggregator fns exist.


# --------------------------------------------------------------------- settings


def _settings():
	return frappe.get_cached_doc("ERPNext Enhancements Settings")


def kpi_enabled(settings=None):
	settings = settings or _settings()
	return bool(cint(settings.get("kpi_dashboards_enabled")))


def _retention_days(settings=None):
	settings = settings or _settings()
	return cint(settings.get("kpi_snapshot_retention_days")) or DEFAULT_RETENTION_DAYS


# ------------------------------------------------------------------ query helpers


def _scalar(query, params=None):
	"""First cell of a single-row aggregate query, or None."""
	res = frappe.db.sql(query, params or {})
	if res and res[0]:
		return res[0][0]
	return None


def _exists(doctype):
	return bool(frappe.db.exists("DocType", doctype))


# ------------------------------------------------------------- department metrics


def _collector():
	"""Return (values, add) where ``add`` appends a metric, skipping None values."""
	values = []

	def add(kpi_key, label, value, unit, source, direction):
		if value is None:
			return
		values.append(
			{
				"kpi_key": kpi_key,
				"label": label,
				"value": flt(value),
				"unit": unit,
				"source": source,
				"direction": direction,
			}
		)

	return values, add


def _finance_metrics():
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	month_start = today.replace(day=1)
	values, add = _collector()
	freshness = {}

	add(
		"ar_outstanding",
		"Accounts Receivable",
		_scalar("select sum(outstanding_amount) from `tabSales Invoice` where docstatus=1 and outstanding_amount>0"),
		"USD",
		"Sales Invoice",
		metrics.LOWER,
	)
	add(
		"ar_overdue",
		"AR Overdue",
		_scalar(
			"select sum(outstanding_amount) from `tabSales Invoice` "
			"where docstatus=1 and outstanding_amount>0 and due_date < %(t)s",
			{"t": today},
		),
		"USD",
		"Sales Invoice",
		metrics.LOWER,
	)
	add(
		"revenue_30",
		"Revenue (30d)",
		_scalar(
			"select sum(base_grand_total) from `tabSales Invoice` where docstatus=1 and posting_date >= %(d)s",
			{"d": d30},
		),
		"USD",
		"Sales Invoice",
		metrics.HIGHER,
	)
	add(
		"revenue_mtd",
		"Revenue (MTD)",
		_scalar(
			"select sum(base_grand_total) from `tabSales Invoice` where docstatus=1 and posting_date >= %(d)s",
			{"d": month_start},
		),
		"USD",
		"Sales Invoice",
		metrics.HIGHER,
	)
	# DSO = AR / (trailing-90d revenue / 90)
	rev90 = flt(
		_scalar(
			"select sum(base_grand_total) from `tabSales Invoice` where docstatus=1 and posting_date >= %(d)s",
			{"d": d90},
		)
	)
	ar = flt(_scalar("select sum(outstanding_amount) from `tabSales Invoice` where docstatus=1 and outstanding_amount>0"))
	dso = (ar / (rev90 / 90.0)) if rev90 else None
	add("dso", "Days Sales Outstanding", dso, "days", "Sales Invoice", metrics.LOWER)

	add(
		"ap_outstanding",
		"Accounts Payable",
		_scalar("select sum(outstanding_amount) from `tabPurchase Invoice` where docstatus=1 and outstanding_amount>0"),
		"USD",
		"Purchase Invoice",
		metrics.LOWER,
	)
	add(
		"cash_collected_30",
		"Cash Collected (30d)",
		_scalar(
			"select sum(base_received_amount) from `tabPayment Entry` "
			"where docstatus=1 and payment_type='Receive' and posting_date >= %(d)s",
			{"d": d30},
		),
		"USD",
		"Payment Entry",
		metrics.HIGHER,
	)
	add(
		"overdue_invoices",
		"Overdue Invoices",
		_scalar("select count(*) from `tabSales Invoice` where docstatus=1 and status='Overdue'"),
		"count",
		"Sales Invoice",
		metrics.LOWER,
	)

	if _exists("QuickBooks Sync Log"):
		add(
			"qbo_failed_7d",
			"QBO Failed Syncs (7d)",
			_scalar(
				"select count(*) from `tabQuickBooks Sync Log` where status='Failed' and creation >= %(d)s",
				{"d": add_days(today, -7)},
			),
			"count",
			"QuickBooks Sync Log",
			metrics.LOWER,
		)
	if _exists("QuickBooks Sync Mapping"):
		add(
			"qbo_conflicts",
			"QBO Open Conflicts",
			# 'QuickBooks Changed' is what the sync flags since v1.800.0; 'Conflict' is what
			# it wrote before. Counting only the old one would read 0 from then on.
			_scalar(
				"select count(*) from `tabQuickBooks Sync Mapping`"
				" where conflict_status in ('Conflict', 'QuickBooks Changed')"
			),
			"count",
			"QuickBooks Sync Mapping",
			metrics.LOWER,
		)
	if _exists("Stripe Payment"):
		add(
			"stripe_unreconciled",
			"Stripe Paid w/o Entry",
			_scalar("select count(*) from `tabStripe Payment` where status='Paid' and coalesce(payment_entry,'')=''"),
			"count",
			"Stripe Payment",
			metrics.LOWER,
		)
	if _exists("Document Intake"):
		add(
			"intake_review_queue",
			"AP Intake Review Queue",
			_scalar("select count(*) from `tabDocument Intake` where status='Needs Review'"),
			"count",
			"Document Intake",
			metrics.LOWER,
		)

	freshness.update(_qbo_freshness())
	return {"values": values, "freshness": freshness}


def _party_naming_pct(doctype):
	"""Percentage of in-scope ``doctype`` records named after the party they belong to.

	Computed by running the SAME rules the Party Naming Audit report and the three form
	advisories use — `crm_enhancements.party_naming_rules` — rather than by a second SQL
	definition of "compliant". Two definitions that disagree by one row is a bug report
	nobody can close, and this is a number people will quote at each other.

	**The denominator is in-scope records, not all of them**, and that is the whole reason
	this is a helper rather than a query. An internal Project is not badly named, it is a
	different kind of record; counting the 101 of them as failures would make the figure
	describe the taxonomy rather than the naming. Same for the 442 Addresses linked to
	nothing — there is no party to name them after.

	Returns None when nothing is in scope, and `add` drops None rather than publishing a 0%
	that reads as a catastrophe or a 100% that reads as a triumph.
	"""
	if not _exists(doctype):
		return None
	try:
		from erpnext_enhancements.crm_enhancements import party_naming
		from erpnext_enhancements.crm_enhancements import party_naming_rules as naming

		rows, _meta = party_naming.read_rows(doctype)
		return naming.summarise(naming.audit(doctype, rows)).get("compliance_pct")
	except Exception:
		# Wrapped because the batch loop catches per DEPARTMENT, not per metric: an
		# aggregator that raises takes every other number in that department with it, and a
		# naming figure is worth less than the ones it would sink.
		frappe.log_error(frappe.get_traceback(), f"{doctype} naming compliance KPI failed")
		return None


# Supplier checkbox that marks a walk-in counter (Home Depot, Lowe's). Created by
# patches/split_service_kpi_dashboard with create_custom_fields, like the procurement fields
# on Purchase Order, and read here with a has_column guard because doc_events and this job
# can run on a site whose migrate has not reached the patch yet.
STORE_RUN_FIELD = "custom_store_run_vendor"


def _store_run_suppliers():
	"""Names of the Suppliers ticked as store-run vendors, or [] when none are (or the
	field does not exist yet)."""
	if not frappe.db.has_column("Supplier", STORE_RUN_FIELD):
		return []
	return frappe.get_all("Supplier", filters={STORE_RUN_FIELD: 1}, pluck="name")


#: Purchase Receipt fields a Stock Scan store-run line writes (patches/add_store_run_receipt_fields):
#: the run id every receipt of one trip carries, and the paper receipt's total with tax.
STORE_RUN_RECEIPT_FIELD = "custom_store_run"
STORE_RUN_TOTAL_FIELD = "custom_receipt_total"

#: The store-run KPI's source, one label for both halves. No freshness entry: a stale QuickBooks
#: sync must not grey out the runs technicians recorded today.
STORE_RUN_SOURCE = "Purchase Receipt + QuickBooks"

#: How far before the window the rows are read: a trip just before it still claims its card
#: charge inside it (``metrics.combine_store_runs`` pairs a charge up to three days later).
#: Defined in ``metrics`` since v1.543.0, because the Store Run Charge Matching report reads from
#: the same distance and its window logic is pure.
STORE_RUN_LOOKBACK_DAYS = metrics.STORE_RUN_LOOKBACK_DAYS


def _store_runs(suppliers, since):
	"""(count, spend) of unscheduled counter purchases from ``suppliers`` since ``since``.

	The rows come from :func:`_store_run_rows`; ``metrics.combine_store_runs`` pairs recorded
	trips with card charges so a trip with both counts once. See both.
	"""
	from erpnext_enhancements.inventory_enhancements.stock_scan_rules import store_key

	charges, receipts = _store_run_rows(suppliers, since)
	return metrics.combine_store_runs(charges, receipts, since, store_key)


def _store_run_rows(suppliers, since):
	"""``(charges, receipts)`` for the store-run KPI, every query ``frappe.db.sql`` with bound params.

	**Charges** are money records, one per card charge, dated at the purchase:

	* **QuickBooks card purchases** (until the cutover, ~2026-10-21). The sync imports a QBO
	  ``Purchase`` as a draft Journal Entry with no party on any line, so the vendor is only in
	  the raw payload. The newest payload per purchase gives ``EntityRef``; its id maps to a
	  Supplier through the Vendor sync mapping. ``EntityRef.type`` must be Vendor, because QBO
	  ids are unique per entity type and a Customer 55 and a Vendor 55 can both exist. ``Credit``
	  purchases are card refunds and are not runs. Cancelled Journal Entries are out; drafts
	  are in, because every synced QBO Journal Entry is a draft.
	* **A submitted Purchase Invoice** from the store with no PO and no receipt behind any line.
	  An invoice made from a store-run receipt has ``purchase_receipt`` set and is the same trip,
	  so it is not a charge. Returns are out.
	* **A submitted Journal Entry crediting the store's payable** -- a purchase booked as a Journal
	  Entry -- not a QuickBooks import (those are the first arm). Only the credits count, one
	  charge per entry (``metrics.journal_store_charges``): a debit to the store is a payment,
	  and a bill plus its payment booked as two unlinked entries would otherwise count as two
	  runs. After the cutover a card charge booked without a Purchase Invoice would otherwise
	  leave the KPI, and the target could be met by not recording.

	**Payment Entries are never charges**, allocated or not: a payment is money for a purchase
	already booked (a Purchase Invoice or a Journal Entry credit), so counting one as well would
	count the trip twice until someone reconciled the two -- and each nightly snapshot would keep
	the doubled figure.

	**Receipts** are what the Stock Scan page (or the Desk) recorded: submitted, non-return
	Purchase Receipts from the store with no PO line, with the run id (``custom_store_run``, or
	the receipt's own name), the receipt total and the receipt number.

	Rows start :data:`STORE_RUN_LOOKBACK_DAYS` before ``since``; the pairing decides what counts.

	**Identifying columns** (v1.543.0), for the Store Run Charge Matching report; the count reads
	none of them. Each charge carries ``voucher_type``, ``voucher_no``, ``docstatus`` (a QuickBooks
	card purchase is a draft until step S-D submits it), ``source`` (``QuickBooks`` or
	``ERPNext``) and ``company``. Each receipt carries its name (``receipt``), ``company``,
	``recorded_by`` (the owner), ``net_amount`` (its lines before tax), ``is_stock_item`` (a line
	of it went into stock: it has a stock ledger entry) and ``stock_amount``: its stock lines before
	tax, read as what the receipt credited to the company's Stock Received But Not Billed account in
	the GL (v16 credits ``base_net_amount`` per stock line; a non-stock line posts nothing). That is
	the amount a matching card charge must move to 2210.

	**Charges come back in a fixed order** (v1.543.0): the QuickBooks arm, then Purchase Invoices,
	then Journal Entries, each by posting date and voucher name (a Journal Entry's lines by row
	too). ``metrics.pair_store_runs`` breaks an exact tie -- same day, same distance from the amount
	-- by input order, and without an ``order by`` that was the database's return order, which is
	not guaranteed: two tied charges could swap between runs and the report name a different
	voucher each time. The order changes only which of two tied charges a trip takes (and, in a
	contrived case, what the other then pairs with).
	"""
	early = add_days(since, -STORE_RUN_LOOKBACK_DAYS)
	params = {"since": since, "early": early, "suppliers": tuple(suppliers)}
	qbo = _exists("QuickBooks Sync Mapping") and _exists("QuickBooks Raw Payload")
	charges = []

	if qbo:
		charges += frappe.db.sql(
			"""
			select vm.erpnext_name as supplier, je.posting_date as day, je.total_debit as amount,
				'Journal Entry' as voucher_type, je.name as voucher_no, je.docstatus as docstatus,
				'QuickBooks' as source, je.company as company
			from `tabQuickBooks Sync Mapping` m
			join `tabJournal Entry` je
				on je.name = m.erpnext_name and je.docstatus < 2 and je.posting_date >= %(early)s
			join `tabQuickBooks Raw Payload` rp on rp.name = (
				select rp2.name from `tabQuickBooks Raw Payload` rp2
				where rp2.qbo_entity_type = 'Purchase' and rp2.qbo_id = m.qbo_id
				order by rp2.received_at desc limit 1
			)
			join `tabQuickBooks Sync Mapping` vm
				on vm.qbo_entity_type = 'Vendor' and vm.erpnext_doctype = 'Supplier'
				and vm.qbo_id = json_value(rp.payload, '$.EntityRef.value')
			where m.qbo_entity_type = 'Purchase' and m.erpnext_doctype = 'Journal Entry'
				and coalesce(m.deleted, 0) = 0
				and json_value(rp.payload, '$.EntityRef.type') = 'Vendor'
				and coalesce(json_value(rp.payload, '$.Credit'), '0') not in ('1', 'true')
				and vm.erpnext_name in %(suppliers)s
			order by je.posting_date, je.name
			""",
			params,
			as_dict=True,
		)

	charges += frappe.db.sql(
		"""
		select pi.supplier, pi.posting_date as day, pi.base_grand_total as amount,
			'Purchase Invoice' as voucher_type, pi.name as voucher_no, pi.docstatus as docstatus,
			'ERPNext' as source, pi.company as company
		from `tabPurchase Invoice` pi
		where pi.docstatus = 1 and pi.is_return = 0 and pi.posting_date >= %(early)s
			and pi.supplier in %(suppliers)s
			and not exists (
				select 1 from `tabPurchase Invoice Item` i
				where i.parent = pi.name
					and (coalesce(i.purchase_order, '') <> '' or coalesce(i.purchase_receipt, '') <> '')
			)
		order by pi.posting_date, pi.name
		""",
		params,
		as_dict=True,
	)

	# Never a QuickBooks import: its card purchases are the first arm, whatever becomes of their
	# lines at cutover, and its Bill/BillPayment pairs at store vendors were never runs (the
	# baseline of 231 counts neither).
	not_qbo = (
		"""
			and not exists (
				select 1 from `tabQuickBooks Sync Mapping` qm
				where qm.erpnext_doctype = 'Journal Entry' and qm.erpnext_name = je.name
			)
		"""
		if _exists("QuickBooks Sync Mapping")
		else ""
	)
	# One row per party line; metrics.journal_store_charges keeps the unreferenced credits only
	# (a debit to the store is a payment), so the rule is tested bench-free. It names the entry
	# as the voucher; the query reads submitted entries only, hence docstatus 1. The entry's company
	# is carried beside it for the report, which names that company's 2210 account.
	journal_lines = frappe.db.sql(
		f"""
		select je.name as entry, jea.party as supplier, je.posting_date as day,
			jea.credit as credit, jea.debit as debit,
			coalesce(jea.reference_type, '') as reference_type, je.company as company
		from `tabJournal Entry` je
		join `tabJournal Entry Account` jea on jea.parent = je.name and jea.parenttype = 'Journal Entry'
		where je.docstatus = 1 and je.posting_date >= %(early)s
			and coalesce(je.is_opening, 'No') <> 'Yes'
			and jea.party_type = 'Supplier' and jea.party in %(suppliers)s
			{not_qbo}
		order by je.posting_date, je.name, jea.idx
		""",
		params,
		as_dict=True,
	)
	company_of = {str(row.get("entry") or ""): row.get("company") for row in journal_lines}
	charges += [
		dict(charge, docstatus=1, source="ERPNext", company=company_of.get(charge["voucher_no"]))
		for charge in metrics.journal_store_charges(journal_lines)
	]

	# The run id and the receipt total exist once patches/add_store_run_receipt_fields has run;
	# before that every receipt is its own trip, as it always was.
	run_expr = "pr.name"
	total_expr = "0"
	if frappe.db.has_column("Purchase Receipt", STORE_RUN_RECEIPT_FIELD):
		run_expr = f"coalesce(nullif(pr.`{STORE_RUN_RECEIPT_FIELD}`, ''), pr.name)"
	if frappe.db.has_column("Purchase Receipt", STORE_RUN_TOTAL_FIELD):
		total_expr = f"coalesce(pr.`{STORE_RUN_TOTAL_FIELD}`, 0)"
	# The identifying columns after receipt_number are the report's (see the docstring). Both stock
	# columns read what the receipt POSTED, not the Item's stock flag today: an Item made a stock
	# item after its receipt (allowed while it has no stock ledger) would otherwise count lines
	# that credited nothing to 2210. On production MAT-PRE-2026-00038 credited 81.00 there while
	# its Items' current flags said 205.50 (2026-09-25).
	receipts = frappe.db.sql(
		f"""
		select pr.supplier, pr.posting_date as day, {run_expr} as run,
			pr.base_grand_total as amount, {total_expr} as receipt_total,
			coalesce(pr.supplier_delivery_note, '') as receipt_number,
			pr.name as receipt, pr.company, pr.owner as recorded_by, pr.base_net_total as net_amount,
			exists(
				select 1 from `tabStock Ledger Entry` sle
				where sle.voucher_type = 'Purchase Receipt' and sle.voucher_no = pr.name
					and sle.is_cancelled = 0
			) as is_stock_item,
			(
				select coalesce(sum(g.credit) - sum(g.debit), 0) from `tabGL Entry` g
				where g.voucher_type = 'Purchase Receipt' and g.voucher_no = pr.name and g.is_cancelled = 0
					and g.account = (
						select c.stock_received_but_not_billed from `tabCompany` c where c.name = pr.company
					)
			) as stock_amount
		from `tabPurchase Receipt` pr
		where pr.docstatus = 1 and pr.is_return = 0 and pr.posting_date >= %(early)s
			and pr.supplier in %(suppliers)s
			and not exists (
				select 1 from `tabPurchase Receipt Item` i
				where i.parent = pr.name and coalesce(i.purchase_order, '') <> ''
			)
		""",
		params,
		as_dict=True,
	)
	return charges, receipts


#: Which ``Item Reorder`` rows are a rule (alias ``r``): ERPNext's own trigger test,
#: ``reorder_level or reorder_qty`` (``erpnext/stock/reorder_item.py``; the Reorder Board's
#: ``reorder_rules.is_below`` has the same). Before v1.732.0 the stock KPIs asked for a level above 0,
#: so an item reordered "when it runs out" (level 0 with a Buy above 0, allowed since v1.728.0) was
#: not a stocked item and dropped out of every count. The quantity is an alternative to the level and
#: not a replacement for it, so a rule that only ever had a level still counts, as before.
STOCKED_RULE_SQL = "(coalesce(r.warehouse_reorder_level,0) > 0 or coalesce(r.warehouse_reorder_qty,0) > 0)"

#: What the item has on hand: actual qty summed over every bin. Not the Reorder Board's projected qty
#: per warehouse or group (which counts open orders), so the KPI and the board differ by design: with
#: ``<=`` against this figure 30 more prod items counted as below, nearly all with orders already open.
#:
#: Kept as the every-bin figure. The three KPIs that ask "does the SHOP have it" no longer use it
#: (v1.817.0): they use :func:`_shop_on_hand_sql`, which leaves out stock on a job site and on the
#: Project Shelf.
ON_HAND_SQL = "coalesce((select sum(b.actual_qty) from `tabBin` b where b.item_code=r.parent),0)"


def _not_shop_warehouses():
	"""The warehouses whose stock is not the shop's (every job site, and the Project Shelf), as
	a sorted list. Empty when neither is set up, or when it cannot be read: the KPIs then count
	every bin, as they did before v1.817.0. Never raises."""
	try:
		from erpnext_enhancements.inventory_enhancements import project_shelf

		return sorted(project_shelf.not_shop_warehouses())
	except Exception:
		return []


def _shop_on_hand_sql(item_column, names):
	"""``(sql, params)``: what the shop has on hand of ``item_column``'s item, as a scalar
	subquery. Actual qty summed over every bin **except** ``names`` (job sites and the Project
	Shelf): parts that are across town, or bought for a job and waiting for it, do not stock the
	shop's shelf. With no ``names`` it is the every-bin figure.

	Which stock KPI means what, since v1.817.0:

	* *Stocked Items Below Reorder*, *Stocked Items Out of Stock*, *Out-of-Stock Sellable
	  Items*: **shop stock**. They ask whether the shop can supply the part; a reorder rule is
	  about the shop's shelf, and the Reorder Board already reads it this way.
	* *Inventory Stock Value*, *Stock at Placeholder Cost*: **all stock**. They are about what
	  the books carry and whether it is costed, wherever it sits.
	* *Stocked Items Counted (90d)*: a count anywhere counts, as before.
	"""
	params = {f"ns{n}": name for n, name in enumerate(names or ())}
	exclude = (" and b.warehouse not in (" + ", ".join(f"%({key})s" for key in params) + ")") if params else ""
	sql = (
		"coalesce((select sum(b.actual_qty) from `tabBin` b "
		f"where b.item_code={item_column}{exclude}),0)"
	)
	return sql, params


def _operations_metrics():
	"""Operations — inventory and purchasing, since v1.530.0.

	The maintenance KPIs that used to open this dashboard moved to ``_service_metrics``
	(the Service dashboard, listed under Production), and the three stock-level KPIs moved
	here from Product: stock quantities and cost are Operations' to manage, catalogue data
	quality stays with Product. Device compliance, unsynced time logs and project naming
	stay here because they are neither maintenance nor catalogue.

	The inventory set answers the plan's three questions. *Are we making store runs?* (store
	runs and their spend.) *Is the shelf stocked?* (stocked items below reorder or out.) *Is
	the record true?* (stock at a placeholder cost, unpriced PO lines, count coverage, and the
	queue of adds nobody has reviewed.) "Stocked item" means an Item with a reorder rule
	(:data:`STOCKED_RULE_SQL`, a rule at level 0 included since v1.732.0): that is ERPNext's own
	marker for "we keep this on the shelf", so no second list exists to drift from it.
	"""
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	values, add = _collector()
	freshness = {}

	# --- store runs. Not published at all until a supplier is flagged: with nothing flagged
	#     the count is 0 by construction, and a 0 here reads as the goal met. Since v1.536.0 a
	#     trip recorded on the Stock Scan page and its card charge count once (_store_runs). ---
	suppliers = _store_run_suppliers()
	if suppliers:
		runs, spend = _store_runs(suppliers, d30)
		# One source label for both halves, and deliberately no freshness entry for it: the
		# QuickBooks half lags weeks by nature, and a stale-sync badge would grey out the runs
		# technicians recorded today on the Stock Scan page (v1.536.0).
		add("store_runs_30", "Store Runs (30d)", runs, "count", STORE_RUN_SOURCE, metrics.LOWER)
		add("store_run_spend_30", "Store-Run Spend (30d)", spend, "USD", STORE_RUN_SOURCE, metrics.LOWER)

	# --- stock levels (moved from Product; "stocked" is any reorder rule since v1.732.0, and a rule
	#     at level 0 counts as below when the item is out). Quantities are actual qty summed over
	#     the SHOP's bins (v1.817.0: job sites and the Project Shelf are left out, see
	#     _shop_on_hand_sql), not the Reorder Board's projected qty per warehouse or group. ---
	not_shop = _not_shop_warehouses()
	shop_on_hand, shop_params = _shop_on_hand_sql("r.parent", not_shop)
	if _exists("Item Reorder") and _exists("Bin") and frappe.db.has_column("Item Reorder", "warehouse_reorder_level"):
		add(
			"items_below_reorder",
			"Stocked Items Below Reorder",
			_scalar(
				"select count(distinct r.parent) from `tabItem Reorder` r "
				"where " + STOCKED_RULE_SQL + " and ("
				+ shop_on_hand + " < coalesce(r.warehouse_reorder_level,0) or "
				"(coalesce(r.warehouse_reorder_level,0) = 0 and " + shop_on_hand + " <= 0))",
				shop_params,
			),
			"count",
			"Item Reorder",
			metrics.LOWER,
		)
		add(
			"stocked_items_out",
			"Stocked Items Out of Stock",
			_scalar(
				"select count(distinct r.parent) from `tabItem Reorder` r "
				"where " + STOCKED_RULE_SQL + " and " + shop_on_hand + " <= 0",
				shop_params,
			),
			"count",
			"Item Reorder",
			metrics.LOWER,
		)
		# Share of stocked items counted in the last 90 days. A count reaches the ledger as a
		# Stock Reconciliation (the count page finalizes into one, and the opening stock went in
		# as four), so the stock ledger is the one place every count shows up.
		stocked = flt(
			_scalar("select count(distinct r.parent) from `tabItem Reorder` r where " + STOCKED_RULE_SQL)
		)
		if stocked:
			counted = flt(
				_scalar(
					"select count(distinct r.parent) from `tabItem Reorder` r "
					"where " + STOCKED_RULE_SQL + " and exists ("
					"select 1 from `tabStock Ledger Entry` sle where sle.item_code = r.parent "
					"and sle.voucher_type = 'Stock Reconciliation' and sle.is_cancelled = 0 "
					"and sle.posting_date >= %(d)s)",
					{"d": d90},
				)
			)
			add(
				"stocked_items_counted_90",
				"Stocked Items Counted (90d)",
				counted / stocked * 100.0,
				"%",
				"Stock Ledger Entry",
				metrics.HIGHER,
			)
	if _exists("Bin"):
		add(
			"inventory_stock_value",
			"Inventory Stock Value",
			_scalar("select sum(stock_value) from `tabBin`"),
			"USD",
			"Bin",
			metrics.HIGHER,
		)
		add(
			"out_of_stock_sellable",
			"Out-of-Stock Sellable Items",
			_scalar(
				"select count(*) from `tabItem` i where i.is_sales_item=1 and i.is_stock_item=1 and i.disabled=0 "
				"and " + _shop_on_hand_sql("i.name", not_shop)[0] + " <= 0",
				shop_params,
			),
			"count",
			"Item",
			metrics.LOWER,
		)
		# The opening stock of 2026-09-23 went in at a $0.01 placeholder rate, so 439 of 448
		# stocked bin rows were valued at a cent and the whole store read $787. Anything at or
		# under a cent is treated as not yet costed; zero is the same problem one step worse.
		add(
			"placeholder_cost_stock_lines",
			"Stock at Placeholder Cost",
			_scalar("select count(*) from `tabBin` where actual_qty > 0 and coalesce(valuation_rate,0) <= 0.01"),
			"count",
			"Bin",
			metrics.LOWER,
		)

	# --- purchasing data. A $0 PO line receives its stock at $0, which is how a shelf ends up
	#     worth nothing on paper. 281 of 327 lines were $0 in the 90 days to 2026-09-24. ---
	add(
		"unpriced_po_lines_90",
		"Unpriced PO Lines (90d)",
		_scalar(
			"select count(*) from `tabPurchase Order Item` poi "
			"join `tabPurchase Order` po on po.name = poi.parent "
			"where po.docstatus = 1 and po.transaction_date >= %(d)s and coalesce(poi.rate,0) = 0",
			{"d": d90},
		),
		"count",
		"Purchase Order",
		metrics.LOWER,
	)

	# --- the Stock Scan page's own review queue: stock added without a PO -- an Add Without PO
	#     at a cost the page chose, or (v1.536.0) a store-run line at the receipt's price -- that
	#     nobody has looked at. Undone saves need no review. The key is unchanged, so a KPI
	#     Target set against it keeps grading; the label now covers both. ---
	if _exists("Stock Scan Log"):
		add(
			"stock_scan_review_queue",
			"Stock Scan Saves Awaiting Review",
			_scalar(
				"select count(*) from `tabStock Scan Log` "
				"where needs_review = 1 and coalesce(reviewed,0) = 0 and status = 'Posted'"
			),
			"count",
			"Stock Scan Log",
			metrics.LOWER,
		)
	if _exists("Inventory Count Session"):
		add(
			"inventory_open_counts",
			"Open Inventory Counts",
			_scalar(
				"select count(*) from `tabInventory Count Session` "
				"where coalesce(status,'') not in ('Completed','Cancelled','')"
			),
			"count",
			"Inventory Count Session",
			metrics.LOWER,
		)

	# --- not inventory, not maintenance: these stayed on Operations ---
	# naming compliance, per the party-naming rules (v1.339.0)
	add(
		"project_naming_compliance_pct",
		"Project Naming Compliance",
		_party_naming_pct("Project"),
		"%",
		"Project",
		metrics.HIGHER,
	)
	if _exists("Managed Device"):
		add(
			"device_noncompliant",
			"Non-Compliant Devices",
			_scalar(
				"select count(*) from `tabManaged Device` where coalesce(compliance_status,'') not in ('Compliant','')"
			),
			"count",
			"Managed Device",
			metrics.LOWER,
		)
	if _exists("Job Interval") and frappe.db.has_column("Job Interval", "sync_status"):
		add(
			"time_unsynced",
			"Unsynced Time Logs",
			_scalar("select count(*) from `tabJob Interval` where coalesce(sync_status,'') not in ('Synced','')"),
			"count",
			"Job Interval",
			metrics.LOWER,
		)
	return {"values": values, "freshness": freshness}


def _service_metrics():
	"""Service — field service and maintenance, listed under Production in the dashboards
	sidebar. These six KPIs were the first half of Operations until v1.530.0 and moved
	unchanged, keys included, so a KPI Target set against one follows it (the patch moves the
	row) and ``_EXEC_ROLLUP`` reads two of them from here."""
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	values, add = _collector()

	completed_30 = _scalar(
		"select count(*) from `tabSapphire Maintenance Record` "
		"where workflow_state='Final/Submitted' and creation >= %(d)s",
		{"d": d30},
	)
	add("visits_completed_30", "Visits Completed (30d)", completed_30, "count", "Sapphire Maintenance Record", metrics.HIGHER)
	add(
		"visits_open",
		"Open Visit Drafts",
		_scalar(
			"select count(*) from `tabSapphire Maintenance Record` where workflow_state in ('Draft','Pending Review')"
		),
		"count",
		"Sapphire Maintenance Record",
		metrics.LOWER,
	)
	oor_30 = _scalar(
		"select count(*) from `tabSapphire Maintenance Record` "
		"where has_out_of_range_readings=1 and creation >= %(d)s",
		{"d": d30},
	)
	add("chem_oor_30", "Out-of-Range Visits (30d)", oor_30, "count", "Sapphire Maintenance Record", metrics.LOWER)
	comp = flt(completed_30)
	oor_rate = (flt(oor_30) / comp * 100.0) if comp else None
	add("chem_oor_rate", "Out-of-Range Rate", oor_rate, "%", "Sapphire Maintenance Record", metrics.LOWER)

	add(
		"active_contracts",
		"Active Maintenance Contracts",
		_scalar("select count(*) from `tabSapphire Maintenance Contract` where status='Active'"),
		"count",
		"Sapphire Maintenance Contract",
		metrics.HIGHER,
	)
	add(
		"contracts_expiring_60",
		"Contracts Expiring (60d)",
		_scalar(
			"select count(*) from `tabSapphire Maintenance Contract` "
			"where status='Active' and end_date is not null and end_date between %(a)s and %(b)s",
			{"a": today, "b": add_days(today, 60)},
		),
		"count",
		"Sapphire Maintenance Contract",
		metrics.LOWER,
	)
	return {"values": values, "freshness": {}}


def _sales_metrics():
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	values, add = _collector()
	open_filter = "status not in ('Closed Won','Lost','Closed','Converted')"
	# Historical deals (pre-ERPNext, untouched for 90 days -- crm_enhancements/historical.py,
	# v1.629.0) are out of the open-pipeline KPIs and every Closed-Won measure below, and out
	# of BOTH legs of the win rate: dropping them from one leg only would move the rate by the
	# size of the history. "1=1" until the column exists. Not folded into open_filter, which
	# reads as the status rule it is.
	not_historical = exclude_sql(None)

	# --- naming compliance, per the party-naming rules (v1.339.0) ---
	add(
		"opportunity_naming_compliance_pct",
		"Opportunity Naming Compliance",
		_party_naming_pct("Opportunity"),
		"%",
		"Opportunity",
		metrics.HIGHER,
	)
	# Addresses sit in Sales rather than Operations because they are account data, which is
	# the same reason `Account Data Quality` is a CRM report.
	add(
		"address_naming_compliance_pct",
		"Address Naming Compliance",
		_party_naming_pct("Address"),
		"%",
		"Address",
		metrics.HIGHER,
	)

	add(
		"open_pipeline_value",
		"Open Pipeline Value",
		_scalar(f"select sum(opportunity_amount) from `tabOpportunity` where {open_filter} and {not_historical}"),
		"USD",
		"Opportunity",
		metrics.HIGHER,
	)
	add(
		"open_opportunities",
		"Open Opportunities",
		_scalar(f"select count(*) from `tabOpportunity` where {open_filter} and {not_historical}"),
		"count",
		"Opportunity",
		metrics.HIGHER,
	)
	# Use the stamped close date if the CRM customization is present, else modified.
	closed_col = "custom_date_closed_won" if frappe.db.has_column("Opportunity", "custom_date_closed_won") else "modified"
	# `not_historical` (defined at the top) applies to every Closed-Won measure below.
	won_90 = flt(
		_scalar(
			f"select count(*) from `tabOpportunity` where status='Closed Won' and {closed_col} >= %(d)s and {not_historical}",
			{"d": d90},
		)
	)
	lost_90 = flt(
		_scalar(
			# 'Closed' was in this list until v1.402.0, when the 144 rows carrying it were
			# retired to 'Lost'. It is now unreachable. Note the leg is keyed on `modified`,
			# which is why that patch updates the rows WITHOUT touching it -- doing so would
			# have dropped all 144 into this 90-day window and taken the reported win rate
			# from 36.9% to 16.1% overnight.
			f"select count(*) from `tabOpportunity` where status = 'Lost' and modified >= %(d)s and {not_historical}",
			{"d": d90},
		)
	)
	decided = won_90 + lost_90
	add("win_rate_90", "Win Rate (90d)", (won_90 / decided * 100.0) if decided else None, "%", "Opportunity", metrics.HIGHER)

	won_30 = _scalar(
		f"select count(*) from `tabOpportunity` where status='Closed Won' and {closed_col} >= %(d)s and {not_historical}",
		{"d": d30},
	)
	add("won_count_30", "Closed-Won (30d)", won_30, "count", "Opportunity", metrics.HIGHER)
	won_val_30 = _scalar(
		f"select sum(opportunity_amount) from `tabOpportunity` where status='Closed Won' and {closed_col} >= %(d)s and {not_historical}",
		{"d": d30},
	)
	add("won_value_30", "Closed-Won Value (30d)", won_val_30, "USD", "Opportunity", metrics.HIGHER)
	cnt30 = flt(won_30)
	add(
		"avg_deal_size",
		"Avg Deal Size (30d)",
		(flt(won_val_30) / cnt30) if cnt30 else None,
		"USD",
		"Opportunity",
		metrics.HIGHER,
	)

	add(
		"new_leads_30",
		"New Leads (30d)",
		_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": d30}),
		"count",
		"Lead",
		metrics.HIGHER,
	)
	total_leads = flt(_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": d90}))
	converted = flt(
		_scalar("select count(*) from `tabLead` where status='Converted' and creation >= %(d)s", {"d": d90})
	)
	add(
		"lead_conversion_90",
		"Lead Conversion (90d)",
		(converted / total_leads * 100.0) if total_leads else None,
		"%",
		"Lead",
		metrics.HIGHER,
	)
	add(
		"stalled_opportunities",
		"Stalled Opportunities (>14d)",
		_scalar(
			f"select count(*) from `tabOpportunity` where {open_filter} and modified < %(d)s and {not_historical}",
			{"d": add_days(today, -14)},
		),
		"count",
		"Opportunity",
		metrics.LOWER,
	)
	if frappe.db.has_column("Opportunity", "custom_created_project"):
		from erpnext_enhancements.crm_enhancements.product_sale import product_sale_names

		# Historical deals excluded (v1.629.0), as in the nag and the Sales Dashboard widget. Product
		# sales too (v1.827.0): they get no project by design. Counted in Python so the rule is the
		# one the hand-off uses (crm_enhancements/product_sale.py); the list is small (195 rows on prod).
		waiting = frappe.db.sql_list(
			"select name from `tabOpportunity` where status='Closed Won' and coalesce(custom_created_project,'')='' "
			f"and {not_historical}"
		)
		add(
			"handoff_backlog",
			"Hand-Off Backlog",
			len(set(waiting) - product_sale_names(waiting)),
			"count",
			"Opportunity",
			metrics.LOWER,
		)
	# Loss-reason capture, from ERPNext's native `lost_reasons` (rows of
	# `Opportunity Lost Reason Detail`). As of v1.159.0 this replaced the app's
	# own `custom_lost_reason` Select, which duplicated the native taxonomy and
	# was removed (patches.remove_opportunity_lost_reason). Winning captures no
	# reason (v1.149.0, custom_won_reason removed).
	if frappe.db.exists("DocType", "Opportunity Lost Reason Detail"):
		add(
			"lost_to_competitor_90",
			"Lost to Competitor (90d)",
			_scalar(
				"""select count(distinct o.name) from `tabOpportunity` o
				join `tabOpportunity Lost Reason Detail` d
				  on d.parent = o.name and d.parenttype = 'Opportunity'
				where o.status='Lost' and d.lost_reason like '%%Competit%%' and o.modified >= %(d)s""",
				{"d": d90},
			),
			"count",
			"Opportunity",
			metrics.LOWER,
		)
		lost_total = flt(
			_scalar(
				"select count(*) from `tabOpportunity` where status='Lost' and modified >= %(d)s",
				{"d": d90},
			)
		)
		with_reason = flt(
			_scalar(
				"""select count(distinct o.name) from `tabOpportunity` o
				join `tabOpportunity Lost Reason Detail` d
				  on d.parent = o.name and d.parenttype = 'Opportunity'
				where o.status='Lost' and o.modified >= %(d)s""",
				{"d": d90},
			)
		)
		add(
			"close_reason_capture_90",
			"Loss-Reason Capture (90d)",
			(with_reason / lost_total * 100.0) if lost_total else None,
			"%",
			"Opportunity",
			metrics.HIGHER,
		)
	return {"values": values, "freshness": {}}


def _design_metrics():
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	values, add = _collector()
	wip = "status in ('Draft','Derived','Inputs Gathered','Calculated','Reviewed')"

	add(
		"designs_created_30",
		"Designs Created (30d)",
		_scalar("select count(*) from `tabWater Feature Design` where docstatus<2 and creation >= %(d)s", {"d": d30}),
		"count",
		"Water Feature Design",
		metrics.HIGHER,
	)
	add(
		"designs_issued_30",
		"Designs Issued (30d)",
		_scalar("select count(*) from `tabWater Feature Design` where status='Issued' and modified >= %(d)s", {"d": d30}),
		"count",
		"Water Feature Design",
		metrics.HIGHER,
	)
	add(
		"design_wip",
		"Design WIP",
		_scalar(f"select count(*) from `tabWater Feature Design` where docstatus<2 and {wip}"),
		"count",
		"Water Feature Design",
		metrics.LOWER,
	)
	add(
		"designs_with_warnings",
		"Designs w/ Warnings",
		_scalar("select count(*) from `tabWater Feature Design` where docstatus<2 and has_warnings=1"),
		"count",
		"Water Feature Design",
		metrics.LOWER,
	)
	issued = flt(_scalar("select count(*) from `tabWater Feature Design` where status='Issued'"))
	clean = flt(_scalar("select count(*) from `tabWater Feature Design` where status='Issued' and coalesce(has_warnings,0)=0"))
	add("clean_issue_rate", "Clean-Issue Rate", (clean / issued * 100.0) if issued else None, "%", "Water Feature Design", metrics.HIGHER)
	add(
		"design_revisions",
		"Open Design Revisions",
		_scalar("select count(*) from `tabWater Feature Design` where docstatus<2 and coalesce(amended_from,'')<>''"),
		"count",
		"Water Feature Design",
		metrics.LOWER,
	)
	add(
		"avg_wip_completion",
		"Avg WIP Completion",
		_scalar(f"select avg(completion_percent) from `tabWater Feature Design` where docstatus<2 and {wip}"),
		"%",
		"Water Feature Design",
		metrics.HIGHER,
	)
	return {"values": values, "freshness": {}}


def _production_metrics():
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	values, add = _collector()
	has = frappe.db.has_column

	# "Active"/in-progress Project filter. The stock Project status is 'Open',
	# but this site (and prod) books live projects as status='Active' — zero rows
	# are ever 'Open'. Accept both so the active/overdue/backlog KPIs populate
	# regardless of a site's convention, mirroring how _product_metrics handles
	# rentals. Terminal-ish states ('Completed','Cancelled','Paid','Invoiced')
	# are intentionally excluded from "active".

	add(
		"projects_completed_30",
		"Projects Completed (30d)",
		_scalar("select count(*) from `tabProject` where status='Completed' and modified >= %(d)s", {"d": d30}),
		"count",
		"Project",
		metrics.HIGHER,
	)
	add(
		"active_projects",
		"Active Projects",
		_scalar("select count(*) from `tabProject` where status in ('Open','Active')"),
		"count",
		"Project",
		metrics.HIGHER,
	)
	add(
		"projects_overdue",
		"Overdue Projects",
		_scalar(
			"select count(*) from `tabProject` where status in ('Open','Active') and expected_end_date is not null and expected_end_date < %(t)s",
			{"t": today},
		),
		"count",
		"Project",
		metrics.LOWER,
	)
	add(
		"avg_project_completion",
		"Avg Project Completion",
		_scalar("select avg(percent_complete) from `tabProject` where status in ('Open','Active')"),
		"%",
		"Project",
		metrics.HIGHER,
	)
	# Build-segment throughput. project_type already encodes the segment
	# (Build / Service / Events / Design) — no separate segment field needed.
	if has("Project", "project_type"):
		add(
			"builds_completed_30",
			"Builds Completed (30d)",
			_scalar(
				"select count(*) from `tabProject` where status='Completed' and project_type='Build' and modified >= %(d)s",
				{"d": d30},
			),
			"count",
			"Project",
			metrics.HIGHER,
		)
		add(
			"active_builds",
			"Active Builds",
			_scalar("select count(*) from `tabProject` where status in ('Open','Active') and project_type='Build'"),
			"count",
			"Project",
			metrics.HIGHER,
		)
		add(
			"builds_overdue",
			"Overdue Builds",
			_scalar(
				"select count(*) from `tabProject` where status in ('Open','Active') and project_type='Build' "
				"and expected_end_date is not null and expected_end_date < %(t)s",
				{"t": today},
			),
			"count",
			"Project",
			metrics.LOWER,
		)
		if has("Project", "custom_project_dollar_amount"):
			add(
				"build_backlog_value",
				"Build Backlog Value",
				_scalar("select sum(custom_project_dollar_amount) from `tabProject` where status in ('Open','Active') and project_type='Build'"),
				"USD",
				"Project",
				metrics.HIGHER,
			)
	if has("Project", "custom_time_budget_in_hours") and has("Project", "custom_total_time_elapsed"):
		# The two fields disagree about units, and this KPI read ~3600x high until
		# v1.252.0 because of it:
		#
		#   custom_total_time_elapsed  — Duration  -> SECONDS
		#   custom_time_budget_in_hours — Data     -> free text, nominally hours
		#
		# It summed one against the other directly, so a project 60% through its
		# budget reported ~217,000%. Nothing caught it because the KPI has no
		# target: with no target there is no Good/Watch/Bad grading, so an absurd
		# number rendered as a plain grey figure nobody had a reason to disbelieve.
		#
		# Summing in SQL also leaned on MySQL coercing a varchar to a number, which
		# silently reads "n/a" as 0. Both sides are now parsed in Python with flt()
		# and a project whose budget text does not parse to a positive number is
		# excluded from BOTH sums — leaving it in the numerator only would inflate
		# the ratio again, more subtly.
		#
		# api/production_dashboard.py::get_hours_variance does the same conversion
		# per project; tests/test_dashboard_widgets.py fails if either side drops it.
		rows = frappe.get_all(
			"Project",
			filters={"status": ("in", ("Open", "Active"))},
			fields=["custom_total_time_elapsed", "custom_time_budget_in_hours"],
			limit_page_length=0,
		)
		used_hours = 0.0
		budget_hours = 0.0
		for r in rows:
			budget = flt(r.custom_time_budget_in_hours)
			if budget <= 0:
				continue
			budget_hours += budget
			used_hours += flt(r.custom_total_time_elapsed) / 3600.0
		if budget_hours:
			add(
				"labor_budget_utilization",
				"Labor Budget Utilization",
				used_hours / budget_hours * 100.0,
				"%",
				"Project",
				metrics.LOWER,
			)
	if has("Project", "custom_project_dollar_amount"):
		add(
			"backlog_value",
			"Backlog (Open Project Value)",
			_scalar("select sum(custom_project_dollar_amount) from `tabProject` where status in ('Open','Active')"),
			"USD",
			"Project",
			metrics.HIGHER,
		)
	if _exists("Project Process Step"):
		add(
			"milestones_overdue",
			"Overdue Milestones",
			_scalar(
				"select count(*) from `tabProject Process Step` where status='Pending' and due_by is not null and due_by < %(t)s",
				{"t": today},
			),
			"count",
			"Project Process Step",
			metrics.LOWER,
		)
		done = flt(
			_scalar(
				"select count(*) from `tabProject Process Step` where status='Completed' and completed_on is not null and modified >= %(d)s",
				{"d": d90},
			)
		)
		ontime = flt(
			_scalar(
				"select count(*) from `tabProject Process Step` where status='Completed' and completed_on is not null "
				"and due_by is not null and completed_on <= due_by and modified >= %(d)s",
				{"d": d90},
			)
		)
		add("on_time_milestone_rate", "On-Time Milestone Rate (90d)", (ontime / done * 100.0) if done else None, "%", "Project Process Step", metrics.HIGHER)
	# WI-075 sub-phase K renamed this key rather than re-pointing it. It has always counted
	# contract revisions -- a contract that was edited after issue -- and called them change
	# orders because nothing else existed to count. Re-pointing `change_orders` at the new
	# DocType in place would put an unexplainable step in a live chart: the series would drop to
	# near zero on deploy day and nobody reading it later could tell a real improvement from a
	# change of definition. So the old key now says what it actually measures, and a fresh
	# `change_orders` below is fed by the record that can genuinely answer the question.
	# Snapshot retention is 120 days, so the renamed series ages out inside one window.
	if _exists("Project Contract") and frappe.db.has_column("Project Contract", "revision"):
		add(
			"contract_revisions",
			"Contract Revisions",
			_scalar("select count(*) from `tabProject Contract` where coalesce(revision,0)>0"),
			"count",
			"Project Contract",
			metrics.LOWER,
		)
	if _exists("Change Order"):
		# Submitted only: a draft change order is a proposal, and counting proposals as change
		# orders would make the number move when somebody opens a form.
		add(
			"change_orders",
			"Change Orders (submitted)",
			_scalar("select count(*) from `tabChange Order` where docstatus=1"),
			"count",
			"Change Order",
			metrics.LOWER,
		)
		# The measure that a revision count could never give: how much of the change was ours.
		# "How much did the job change" and "how much change did we cause" are different
		# questions, and only the second is a quality signal.
		add(
			"change_orders_self_caused",
			"Change Orders We Caused",
			_scalar(
				"select count(*) from `tabChange Order` where docstatus=1 and cause in "
				"('Sapphire Error','Design Error')"
			),
			"count",
			"Change Order",
			metrics.LOWER,
		)
		# Signed, so a credit subtracts. Summing magnitudes would report a job that added 50k
		# and credited 48k as a 98k upheaval.
		add(
			"change_order_net_value",
			"Change Order Net Value",
			_scalar("select sum(cost_impact) from `tabChange Order` where docstatus=1"),
			"USD",
			"Change Order",
			metrics.LOWER,
		)
	return {"values": values, "freshness": {}}


def _marketing_metrics():
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	month_start = today.replace(day=1)
	values, add = _collector()
	open_filter = "status not in ('Closed Won','Lost','Closed','Converted')"

	add(
		"new_leads_30",
		"New Leads (30d)",
		_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": d30}),
		"count",
		"Lead",
		metrics.HIGHER,
	)
	add(
		"new_leads_mtd",
		"New Leads (MTD)",
		_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": month_start}),
		"count",
		"Lead",
		metrics.HIGHER,
	)
	total = flt(_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": d90}))
	converted = flt(_scalar("select count(*) from `tabLead` where status='Converted' and creation >= %(d)s", {"d": d90}))
	add("lead_conversion_90", "Lead Conversion (90d)", (converted / total * 100.0) if total else None, "%", "Lead", metrics.HIGHER)
	# NOTE: reads custom_lead_source, NOT `source`.
	#
	# This counted `coalesce(source,'')=''` until v1.243.0 — against a column with
	# no DocField behind it since erpnext v15 renamed the field to `utm_source`.
	# frappe never drops columns, so the query ran happily and returned a number;
	# it just was not this number. Nothing writes `source`, so every newly created
	# Lead scored as unsourced forever while the KPI looked plausible. The same
	# dead column is what the August marketing review's "45% of opportunities have
	# no source" was measured against.
	#
	# custom_lead_source is the field the app actually populates (see
	# crm_enhancements/attribution.py). The "Unknown (pre-Aug 2026)" bucket counts
	# as unsourced on purpose: it is a recorded gap, not a channel.
	add(
		"leads_unsourced",
		"Unsourced Leads (30d)",
		_scalar(
			"""select count(*) from `tabLead`
			   where creation >= %(d)s
			     and (coalesce(custom_lead_source,'') = '' or custom_lead_source = %(unknown)s)""",
			{"d": d30, "unknown": UNKNOWN_LEAD_SOURCE},
		),
		"count",
		"Lead",
		metrics.LOWER,
	)
	# Source attribution lives on custom_lead_source, NOT on `source`.
	#
	# All three of these read `coalesce(source,'')` until v1.243.0 — the column
	# erpnext v15 orphaned when it renamed the field to `utm_source`. frappe never
	# drops columns, so `has_column("Opportunity", "source")` returned True, the
	# queries ran, and three plausible-looking numbers came back. They were
	# measuring pre-2023 data that nothing has written to since: "Sourced
	# Pipeline" could only ever fall, and "Unsourced Opportunities" could only
	# ever rise, regardless of what anybody did about attribution.
	#
	# `sourced` counts a real channel only — the "Unknown (pre-Aug 2026)" bucket
	# from patches.backfill_unknown_lead_source is a recorded gap, not a source,
	# and counting it as attributed would launder the exact hole WP-1 exists to
	# expose.
	if frappe.db.has_column("Opportunity", "custom_lead_source"):
		sourced = "coalesce(custom_lead_source,'') not in ('', %(unknown)s)"
		unsourced = "coalesce(custom_lead_source,'') in ('', %(unknown)s)"
		unknown = {"unknown": UNKNOWN_LEAD_SOURCE}

		add(
			"marketing_pipeline",
			"Sourced Pipeline Value",
			_scalar(
				f"select sum(opportunity_amount) from `tabOpportunity` where {open_filter} and {sourced}",
				unknown,
			),
			"USD",
			"Opportunity",
			metrics.HIGHER,
		)
		closed_col = "custom_date_closed_won" if frappe.db.has_column("Opportunity", "custom_date_closed_won") else "modified"
		add(
			"marketing_won_30",
			"Sourced Wins (30d)",
			_scalar(
				f"select count(*) from `tabOpportunity` where status='Closed Won' and {sourced} and {closed_col} >= %(d)s "
				f"and {exclude_sql(None)}",
				dict(unknown, d=d30),
			),
			"count",
			"Opportunity",
			metrics.HIGHER,
		)
		add(
			"opportunities_unsourced",
			"Unsourced Opportunities",
			_scalar(
				f"select count(*) from `tabOpportunity` where {open_filter} and {unsourced}",
				unknown,
			),
			"count",
			"Opportunity",
			metrics.LOWER,
		)
	# Manual monthly spend paste (Marketing Spend doctype) -> Cost Per Lead.
	if _exists("Marketing Spend"):
		spend_mtd = _scalar("select sum(amount) from `tabMarketing Spend` where month >= %(d)s", {"d": month_start})
		add("marketing_spend_mtd", "Marketing Spend (MTD)", spend_mtd, "USD", "Marketing Spend", metrics.LOWER)
		leads_mtd = flt(_scalar("select count(*) from `tabLead` where creation >= %(d)s", {"d": month_start}))
		if spend_mtd is not None and leads_mtd:
			add("cpl_mtd", "Cost Per Lead (MTD)", flt(spend_mtd) / leads_mtd, "USD", "Marketing Spend", metrics.LOWER)

	# Web traffic — read the cached daily GA4/GSC pull (snapshot_marketing_web),
	# never a live call here. Each source is gated on its own ok-flag so a
	# GA4-only site shows GA4 metrics without misleading 0s for Search Console.
	if _exists("Marketing Web Snapshot"):
		rows = frappe.get_all(
			"Marketing Web Snapshot",
			fields=["sessions_30", "active_users_30", "organic_clicks_30", "organic_impressions_30", "ga4_ok", "gsc_ok"],
			order_by="snapshot_date desc",
			limit=1,
		)
		if rows:
			w = rows[0]
			if w.ga4_ok:
				add("web_sessions_30", "Web Sessions (30d)", w.sessions_30, "count", "GA4", metrics.HIGHER)
				add("web_users_30", "Web Active Users (30d)", w.active_users_30, "count", "GA4", metrics.HIGHER)
			if w.gsc_ok:
				add("organic_clicks_30", "Organic Clicks (30d)", w.organic_clicks_30, "count", "Search Console", metrics.HIGHER)
				add("organic_impressions_30", "Organic Impressions (30d)", w.organic_impressions_30, "count", "Search Console", metrics.HIGHER)

	return {"values": values, "freshness": {}}


def _qbo_freshness():
	"""Last QBO CDC sync time + staleness, for the Watch badge on QBO-sourced KPIs."""
	out = {}
	try:
		if _exists("QuickBooks Online Settings"):
			last = frappe.db.get_single_value("QuickBooks Online Settings", "last_cdc_sync")
			stale = metrics.is_source_stale(last, max_age_hours=6)
			entry = {"last_sync": str(last) if last else None, "stale": stale}
			out["QuickBooks Sync Log"] = entry
			out["QuickBooks Sync Mapping"] = entry
	except Exception:
		frappe.log_error(frappe.get_traceback(), "KPI snapshot — QBO freshness")
	return out


def _latest_snapshot_values(department, period="Daily"):
	"""Map kpi_key -> value from a department's most recent snapshot (any date)."""
	name = frappe.get_all(
		"KPI Snapshot",
		filters={"department": department, "period": period},
		order_by="snapshot_date desc",
		limit=1,
		pluck="name",
	)
	if not name:
		return {}
	rows = frappe.get_all("KPI Snapshot Value", filters={"parent": name[0]}, fields=["kpi_key", "value"])
	return {r.kpi_key: r.value for r in rows}


# (exec_key, label, source_department, source_kpi_key, unit, direction)
_EXEC_ROLLUP = (
	("revenue_30", "Revenue (30d)", "Finance", "revenue_30", "USD", metrics.HIGHER),
	("cash_collected_30", "Cash Collected (30d)", "Finance", "cash_collected_30", "USD", metrics.HIGHER),
	("ar_outstanding", "Accounts Receivable", "Finance", "ar_outstanding", "USD", metrics.LOWER),
	("dso", "Days Sales Outstanding", "Finance", "dso", "days", metrics.LOWER),
	("open_pipeline_value", "Open Pipeline", "Sales", "open_pipeline_value", "USD", metrics.HIGHER),
	("win_rate_90", "Win Rate (90d)", "Sales", "win_rate_90", "%", metrics.HIGHER),
	("backlog_value", "Backlog (Open Project Value)", "Production", "backlog_value", "USD", metrics.HIGHER),
	("on_time_milestone_rate", "On-Time Milestone Rate", "Production", "on_time_milestone_rate", "%", metrics.HIGHER),
	# Service since v1.530.0. Left pointing at Operations, these two would vanish from the
	# Executive dashboard without an error: a key a department no longer emits is skipped.
	("active_contracts", "Active Maintenance Contracts", "Service", "active_contracts", "count", metrics.HIGHER),
	("chem_oor_rate", "Maintenance Out-of-Range Rate", "Service", "chem_oor_rate", "%", metrics.LOWER),
	("turnover_rate_12m", "Turnover Rate (12m)", "HR", "turnover_rate_12m", "%", metrics.LOWER),
)


def _executive_metrics():
	"""Company-wide rollup. Re-surfaces curated KPIs from the freshest department
	snapshots (Executive is built last in the nightly batch, so it sees today's),
	plus a couple of direct exec-only computes."""
	values, add = _collector()
	cache = {}

	def latest(dept):
		if dept not in cache:
			cache[dept] = _latest_snapshot_values(dept, "Daily")
		return cache[dept]

	for exec_key, label, dept, src_key, unit, direction in _EXEC_ROLLUP:
		v = latest(dept).get(src_key)
		if v is not None:
			add(exec_key, label, v, unit, f"{dept} snapshot", direction)

	if _exists("Employee"):
		headcount = _scalar("select count(*) from `tabEmployee` where status='Active'")
		add("headcount", "Active Headcount", headcount, "count", "Employee", metrics.HIGHER)
		rev = latest("Finance").get("revenue_30")
		if rev is not None and headcount:
			add("revenue_per_employee", "Revenue per Employee (30d)", flt(rev) / flt(headcount), "USD", "Employee", metrics.HIGHER)

	return {"values": values, "freshness": {}}


def _product_metrics():
	"""Product Management — the fountain product catalog: revenue mix, SKU health,
	rentals, inventory, and catalog data-quality. Reads native ERPNext doctypes
	(Item / Bin / Sales Invoice Item / Project) — no live external calls.

	Grounded-data notes (probed 2026-06-26): the product taxonomy is ``item_group``
	(not a custom segment field); rentals are ``Project`` rows with
	``project_type='Events'`` and this site books live projects as ``status='Active'``
	(not 'Open'), so the rental KPIs accept both for portability; and QBO-synced
	Sales Invoices are currently drafts, so the submitted-only (``docstatus=1``)
	revenue KPIs populate once invoices are submitted — same convention as Finance.
	"""
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	d365 = add_days(today, -365)
	values, add = _collector()
	has = frappe.db.has_column

	# --- catalog revenue (submitted Sales Invoices). A per-item-group split is
	#     intentionally NOT attempted: on this instance every Sales Invoice Item
	#     line carries item_group='All Item Groups' (the root — the leaf taxonomy
	#     is not copied onto QBO-synced invoice lines), so a "Products"-vs-total
	#     split is degenerate and would emit a misleading 0% share. Total catalog
	#     revenue is always correct; it populates once invoices are submitted
	#     (today the QBO-synced invoices are all drafts). ---
	if _exists("Sales Invoice Item") and has("Sales Invoice Item", "base_net_amount"):

		def _catalog_revenue(since):
			return _scalar(
				"select sum(sii.base_net_amount) from `tabSales Invoice Item` sii "
				"join `tabSales Invoice` si on si.name=sii.parent "
				"where si.docstatus=1 and si.posting_date >= %(d)s",
				{"d": since},
			)

		add("catalog_revenue_30", "Catalog Revenue (30d)", _catalog_revenue(d30), "USD", "Sales Invoice", metrics.HIGHER)
		add("catalog_revenue_365", "Catalog Revenue (1y)", _catalog_revenue(d365), "USD", "Sales Invoice", metrics.HIGHER)

	# --- catalog size & freshness ---
	add(
		"active_sku_count",
		"Active SKUs",
		_scalar("select count(*) from `tabItem` where is_sales_item=1 and disabled=0"),
		"count",
		"Item",
		metrics.HIGHER,
	)
	add(
		"new_items_90",
		"New Items (90d)",
		_scalar("select count(*) from `tabItem` where is_sales_item=1 and creation >= %(d)s", {"d": d90}),
		"count",
		"Item",
		metrics.HIGHER,
	)
	add(
		"new_items_365",
		"New Items (1y)",
		_scalar("select count(*) from `tabItem` where is_sales_item=1 and creation >= %(d)s", {"d": d365}),
		"count",
		"Item",
		metrics.HIGHER,
	)

	# --- rentals (Project rows, project_type='Events'; live status is 'Active' here) ---
	if has("Project", "project_type"):
		add(
			"active_rentals",
			"Active Events",
			_scalar("select count(*) from `tabProject` where project_type='Events' and status in ('Open','Active')"),
			"count",
			"Project",
			metrics.HIGHER,
		)
		add(
			"rentals_started_30",
			"Events Started (30d)",
			_scalar("select count(*) from `tabProject` where project_type='Events' and creation >= %(d)s", {"d": d30}),
			"count",
			"Project",
			metrics.HIGHER,
		)
		if has("Project", "custom_project_dollar_amount"):
			add(
				"rental_backlog_value",
				"Events Backlog Value",
				_scalar(
					"select sum(custom_project_dollar_amount) from `tabProject` "
					"where project_type='Events' and status in ('Open','Active')"
				),
				"USD",
				"Project",
				metrics.HIGHER,
			)

	# --- the rental FLEET (v1.567.0): the Events KPIs above count projects, which cannot say
	#     whether the fountains themselves are earning their keep. Utilization and idle
	#     fountains read each fountain's calendar; revenue reads the Rental Bookings; the pool
	#     figure looks ahead. asset_management/rental_kpis.py. A failure there is logged and
	#     costs these KPIs only, never the rest of the snapshot. ---
	try:
		from erpnext_enhancements.asset_management.rental_kpis import metrics as rental_fleet_metrics

		for key, label, value, unit, source, direction in rental_fleet_metrics():
			add(key, label, value, unit, source, direction)
	except Exception:
		frappe.log_error(title="Rental fleet KPIs failed", message=frappe.get_traceback())

	# --- inventory: Inventory Stock Value and Out-of-Stock Sellable Items moved to
	#     _operations_metrics in v1.530.0 with their definitions unchanged. Stock quantity
	#     and cost are Operations' to manage; catalogue data quality stays here. ---

	# --- catalog data-quality completeness % ---
	total_sellable = flt(_scalar("select count(*) from `tabItem` where is_sales_item=1 and disabled=0"))
	if total_sellable:
		if has("Item", "custom_sku"):
			with_sku = flt(_scalar("select count(*) from `tabItem` where is_sales_item=1 and disabled=0 and coalesce(custom_sku,'')<>''"))
			add("sku_completeness_pct", "SKU Completeness", with_sku / total_sellable * 100.0, "%", "Item", metrics.HIGHER)
		if has("Item", "custom_item_identifier"):
			with_id = flt(
				_scalar("select count(*) from `tabItem` where is_sales_item=1 and disabled=0 and coalesce(custom_item_identifier,'')<>''")
			)
			add("item_identifier_completeness_pct", "Item Identifier Completeness", with_id / total_sellable * 100.0, "%", "Item", metrics.HIGHER)
	# --- item naming compliance, per the SOP (v1.337.0) ---
	#
	# Computed by running the SAME rules the Item Naming Audit report and the Item form use --
	# `item_naming_rules.audit` -- rather than by a second SQL definition of "compliant". Two
	# definitions that disagree by one row is a bug report nobody can close, and this is a
	# number people will quote at each other.
	#
	# Wrapped because an aggregator raising sinks the whole Product department: the batch loop
	# catches per department, not per metric. A naming figure is worth less than the eight
	# metrics above it.
	if _exists("Item"):
		naming_rows = None
		try:
			from erpnext_enhancements.inventory_enhancements import item_naming
			from erpnext_enhancements.inventory_enhancements import item_naming_rules as naming

			corpus, _corpus_meta = item_naming.read_corpus()
			naming_rows = naming.audit(corpus, brands=item_naming.read_brands())
			summary = naming.summarise(naming_rows)
			# `compliance_pct` is None on an empty catalogue, and `add` drops None rather than
			# publishing a 0% that reads as a catastrophe or a 100% that reads as a triumph.
			add(
				"item_naming_compliance_pct",
				"Item Naming Compliance",
				summary.get("compliance_pct"),
				"%",
				"Item",
				metrics.HIGHER,
			)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Item naming compliance KPI failed")

		# --- the same audit, restricted to items created since POL-0602 took effect (v1.532.0) ---
		#
		# The operations manager, 2026-09-24 (TASK-2026-02238): new items are held to 100%; the whole-catalogue figure
		# above stays the backlog measure. Restricted AFTER auditing the whole corpus rather than by
		# auditing the new items alone, so a new item named like an old one still counts as a
		# collision (item_naming_rules.restrict_to). None until the first item is created on or
		# after NAMING_GO_LIVE, and `add` drops None -- a 100% of nothing would read as the target
		# met. Its own try: a failure here must not take the backlog figure with it.
		if naming_rows is not None:
			try:
				new_codes = frappe.get_all(
					"Item", filters={"creation": [">=", naming.NAMING_GO_LIVE]}, pluck="item_code"
				)
				new_summary = naming.summarise(naming.restrict_to(naming_rows, new_codes))
				add(
					"item_naming_new_compliance_pct",
					"Item Naming Compliance (New Items)",
					new_summary.get("compliance_pct"),
					"%",
					"Item",
					metrics.HIGHER,
				)
			except Exception:
				frappe.log_error(frappe.get_traceback(), "Item naming compliance (new items) KPI failed")

	if has("Item", "custom_rated_gpm") and has("Item", "custom_pump_hp"):
		pumps = flt(_scalar("select count(*) from `tabItem` where item_group='Pumps'"))
		if pumps:
			pumps_ok = flt(
				_scalar("select count(*) from `tabItem` where item_group='Pumps' and coalesce(custom_rated_gpm,0)<>0 and coalesce(custom_pump_hp,0)<>0")
			)
			add("pump_spec_completeness_pct", "Pump Spec Completeness", pumps_ok / pumps * 100.0, "%", "Item", metrics.HIGHER)

	# --- SEMI: gross margin needs COGS via perpetual-inventory incoming_rate on
	#     submitted Sales Invoice lines. Skip unless it is actually populated. ---
	if _exists("Sales Invoice Item") and has("Sales Invoice Item", "incoming_rate") and has("Sales Invoice Item", "stock_qty"):
		rev_365 = _scalar(
			"select sum(sii.base_net_amount) from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name=sii.parent "
			"where si.docstatus=1 and si.posting_date >= %(d)s",
			{"d": d365},
		)
		cogs_365 = _scalar(
			"select sum(sii.incoming_rate*sii.stock_qty) from `tabSales Invoice Item` sii join `tabSales Invoice` si on si.name=sii.parent "
			"where si.docstatus=1 and si.posting_date >= %(d)s",
			{"d": d365},
		)
		if rev_365 and cogs_365:
			add("gross_margin_pct", "Gross Margin (1y)", (flt(rev_365) - flt(cogs_365)) / flt(rev_365) * 100.0, "%", "Sales Invoice", metrics.HIGHER)

	# --- SEMI: design fountain-type mix (only if Water Feature Design carries it). ---
	if _exists("Water Feature Design") and has("Water Feature Design", "fountain_type"):
		distinct_ft = _scalar("select count(distinct fountain_type) from `tabWater Feature Design` where coalesce(fountain_type,'')<>''")
		if distinct_ft:
			add("design_fountain_types", "Distinct Fountain Types Designed", distinct_ft, "count", "Water Feature Design", metrics.HIGHER)

	return {"values": values, "freshness": {}}


def _hr_metrics():
	"""HR / People — Employee-master-driven. The hrms app is not installed on this
	site (no Attendance / Leave / Job Opening / Salary tables; payroll lives in
	QuickBooks), so the automatic KPIs read only ``tabEmployee``, which is fully
	populated (joining/relieving dates, department, designation).

	Small-n stance (14 active employees): headline KPIs are counts; the only rate
	KPIs use a 365-day window — one exit at n=14 moves a turnover rate ~7 points,
	so a 90-day rate would whipsaw. Historical headcount for the turnover
	denominator is reconstructed from date_of_joining/relieving_date, so no
	snapshot history is needed.

	Time-tracking KPIs (Job Interval / Timesheet) are guarded and self-suppressing:
	sum() over zero rows is NULL, which ``add`` skips — they appear the day crews
	start clocking in. The two manual KPIs read the newest HR Stat Entry row and
	carry a freshness entry so a forgotten month shows the stale badge.
	"""
	today = getdate(nowdate())
	d30 = add_days(today, -30)
	d90 = add_days(today, -90)
	d365 = add_days(today, -365)
	values, add = _collector()
	freshness = {}

	def _headcount_on(day):
		"""Employed on ``day``, reconstructed from joining/relieving dates.
		Inactive/Suspended count as employed (they are); Left rows missing a
		relieving_date are excluded rather than counted as employed forever."""
		return flt(
			_scalar(
				"select count(*) from `tabEmployee` "
				"where date_of_joining is not null and date_of_joining <= %(d)s "
				"and (relieving_date is null or relieving_date > %(d)s) "
				"and not (status='Left' and relieving_date is null)",
				{"d": day},
			)
		)

	# --- headcount & mix ---
	active = flt(_scalar("select count(*) from `tabEmployee` where status='Active'"))
	add("active_headcount", "Active Headcount", active, "count", "Employee", metrics.HIGHER)
	add(
		"full_time_count",
		"Full-Time Employees",
		_scalar("select count(*) from `tabEmployee` where status='Active' and employment_type='Full-time'"),
		"count",
		"Employee",
		metrics.HIGHER,
	)
	if active:
		classified = flt(
			_scalar("select count(*) from `tabEmployee` where status='Active' and coalesce(employment_type,'')<>''")
		)
		add(
			"employment_type_completeness_pct",
			"Employment Type Completeness",
			classified / active * 100.0,
			"%",
			"Employee",
			metrics.HIGHER,
		)

	# --- hiring & separations (counts headline both windows so the raw numerator
	#     always sits next to the 12-month rate). Windows are half-open
	#     (a, b] to match _headcount_on's "relieving_date > day" convention: an
	#     employee relieved exactly on the window-start day is already absent
	#     from the start headcount, so counting them as a window separation
	#     would put them in the turnover numerator but neither endpoint. ---
	hires_90 = flt(
		_scalar(
			"select count(*) from `tabEmployee` where date_of_joining > %(a)s and date_of_joining <= %(b)s",
			{"a": d90, "b": today},
		)
	)
	seps_90 = flt(
		_scalar(
			"select count(*) from `tabEmployee` where status='Left' and relieving_date > %(a)s and relieving_date <= %(b)s",
			{"a": d90, "b": today},
		)
	)
	add("new_hires_90d", "New Hires (90d)", hires_90, "count", "Employee", metrics.HIGHER)
	add("separations_90d", "Separations (90d)", seps_90, "count", "Employee", metrics.LOWER)
	add("net_headcount_change_90d", "Net Headcount Change (90d)", hires_90 - seps_90, "count", "Employee", metrics.HIGHER)
	add(
		"new_hires_365",
		"New Hires (1y)",
		_scalar(
			"select count(*) from `tabEmployee` where date_of_joining > %(a)s and date_of_joining <= %(b)s",
			{"a": d365, "b": today},
		),
		"count",
		"Employee",
		metrics.HIGHER,
	)
	seps_365 = flt(
		_scalar(
			"select count(*) from `tabEmployee` where status='Left' and relieving_date > %(a)s and relieving_date <= %(b)s",
			{"a": d365, "b": today},
		)
	)
	add("separations_365", "Separations (1y)", seps_365, "count", "Employee", metrics.LOWER)
	add(
		"turnover_rate_12m",
		"Turnover Rate (12m)",
		metrics.turnover_rate_pct(seps_365, _headcount_on(d365), _headcount_on(today)),
		"%",
		"Employee",
		metrics.LOWER,
	)

	# --- tenure ---
	add(
		"avg_tenure_years",
		"Avg Tenure (Active)",
		_scalar(
			"select avg(datediff(%(t)s, date_of_joining)) / 365.25 from `tabEmployee` "
			"where status='Active' and date_of_joining is not null",
			{"t": today},
		),
		"years",
		"Employee",
		metrics.HIGHER,
	)
	add(
		"avg_tenure_at_exit_12m",
		"Avg Tenure at Exit (12m)",
		_scalar(
			# Same (a, b] window as separations_365 — the upper bound matters:
			# a Left row with a future relieving_date (notice period logged in
			# advance) is not yet an exit and _headcount_on still counts it.
			"select avg(datediff(relieving_date, date_of_joining)) / 365.25 from `tabEmployee` "
			"where status='Left' and date_of_joining is not null "
			"and relieving_date > %(a)s and relieving_date <= %(b)s",
			{"a": d365, "b": today},
		),
		"years",
		"Employee",
		metrics.HIGHER,
	)

	# --- org shape ---
	row = frappe.db.sql(
		"select count(*), count(distinct e.reports_to) from `tabEmployee` e "
		"join `tabEmployee` m on m.name = e.reports_to and m.status='Active' "
		"where e.status='Active'"
	)
	directs, managers = (flt(row[0][0]), flt(row[0][1])) if row and row[0] else (0.0, 0.0)
	add("span_of_control", "Avg Directs per Manager", (directs / managers) if managers else None, "", "Employee", metrics.HIGHER)

	# --- SEMI: workforce time. Sum-based and guarded so these stay silent until
	#     the time doctypes carry real data (today Job Interval is empty and the
	#     only Timesheets are draft test rows). ---
	if _exists("Job Interval"):
		field_hours_30 = _scalar(
			"select sum(greatest(timestampdiff(second, start_time, end_time) - coalesce(total_paused_seconds, 0), 0)) / 3600.0 "
			"from `tabJob Interval` where status='Completed' and end_time >= %(d)s",
			{"d": d30},
		)
		add("field_labor_hours_30d", "Field Labor Hours (30d)", field_hours_30, "hours", "Job Interval", metrics.HIGHER)
		if field_hours_30 is not None:
			# Only meaningful once intervals exist — a standing 0 before the
			# kiosk rollout would read as "nobody works here".
			add(
				"field_staff_clocking_30d",
				"Field Staff Clocking In (30d)",
				_scalar("select count(distinct employee) from `tabJob Interval` where start_time >= %(d)s", {"d": d30}),
				"count",
				"Job Interval",
				metrics.HIGHER,
			)
	if _exists("Timesheet"):
		add(
			"timesheet_hours_30",
			"Timesheet Hours (30d)",
			_scalar("select sum(total_hours) from `tabTimesheet` where docstatus=1 and start_date >= %(d)s", {"d": d30}),
			"hours",
			"Timesheet",
			metrics.HIGHER,
		)

	# --- MANUAL: monthly HR Stat Entry paste (open roles, eNPS). Newest row wins;
	#     an entry older than the previous calendar month flags the source stale. ---
	if _exists("HR Stat Entry"):
		latest = frappe.get_all(
			"HR Stat Entry", fields=["month", "open_positions", "enps"], order_by="month desc", limit=1
		)
		if latest:
			entry = latest[0]
			add("open_positions", "Open Positions", entry.open_positions, "count", "HR Stat Entry", metrics.LOWER)
			# Int fields store 0 when unfilled, and an eNPS of exactly 0 is rare —
			# treat 0 as "not surveyed" (documented on the field) so a blank month
			# doesn't masquerade as a neutral score.
			enps = cint(entry.enps)
			add("enps", "eNPS", enps if enps else None, "", "HR Stat Entry", metrics.HIGHER)
			prev_month_start = add_months(today.replace(day=1), -1)
			freshness["HR Stat Entry"] = {
				"last_sync": str(entry.month),
				"stale": bool(entry.month and getdate(entry.month) < prev_month_start),
			}

	return {"values": values, "freshness": freshness}


AGGREGATORS = {
	"Finance": _finance_metrics,
	"Sales": _sales_metrics,
	"Operations": _operations_metrics,
	"Design": _design_metrics,
	"Production": _production_metrics,
	# Service is built before Executive so the exec rollup reads today's contract and
	# chemistry figures (see _EXEC_ROLLUP).
	"Service": _service_metrics,
	"Marketing": _marketing_metrics,
	# Product is built before Executive so a future exec rollup can read it.
	"Product": _product_metrics,
	# HR is built before Executive so the exec rollup reads today's turnover.
	"HR": _hr_metrics,
	# Executive is intentionally last: the nightly batch builds it after the
	# source departments, so its rollup reads today's fresh snapshots.
	"Executive": _executive_metrics,
}


# ------------------------------------------------------------------- build/merge


def _prior_values(department, period, today):
	"""Map kpi_key -> value from the most recent snapshot before ``today`` (for trend)."""
	prior = frappe.get_all(
		"KPI Snapshot",
		filters={"department": department, "period": period, "snapshot_date": ("<", today)},
		order_by="snapshot_date desc",
		limit=1,
		pluck="name",
	)
	if not prior:
		return {}
	rows = frappe.get_all("KPI Snapshot Value", filters={"parent": prior[0]}, fields=["kpi_key", "value"])
	return {r.kpi_key: r.value for r in rows}


def _targets(department, period):
	"""Map kpi_key -> target dict, preferring a target whose period matches ``period``."""
	out = {}
	for r in frappe.get_all(
		"KPI Target",
		filters={"department": department},
		fields=["kpi_key", "target_value", "direction", "period"],
	):
		existing = out.get(r.kpi_key)
		if existing is None or (existing.get("period") != period and r.period == period):
			out[r.kpi_key] = {"target_value": r.target_value, "direction": r.direction, "period": r.period}
	return out


def _append_value(doc, v, targets, prior, freshness):
	key = v["kpi_key"]
	target = targets.get(key) or {}
	direction = target.get("direction") or v.get("direction") or metrics.HIGHER
	target_value = target.get("target_value")
	value = flt(v.get("value"))
	unit = v.get("unit") or ""
	source = v.get("source") or ""
	stale = bool((freshness.get(source) or {}).get("stale"))
	doc.append(
		"values",
		{
			"kpi_key": key,
			"label": v.get("label") or key,
			"value": value,
			"value_text": v.get("value_text") or metrics.fmt_value(value, unit),
			"unit": unit,
			"target_value": target_value,
			"status": metrics.compute_status(value, target_value, direction),
			"direction": direction,
			"trend_pct": metrics.compute_trend_pct(value, prior.get(key)),
			"source": source,
			"is_stale": 1 if stale else 0,
		},
	)


def build_department_snapshot(department, period="Daily", generated_by="Scheduler"):
	"""Compute and persist one snapshot for ``department`` today (idempotent)."""
	aggregator = AGGREGATORS.get(department)
	if not aggregator:
		frappe.throw(frappe._("No KPI aggregator is configured for {0}.").format(department))

	today = nowdate()
	name = f"KPI-{department}-{period}-{today}"
	prior = _prior_values(department, period, today)
	targets = _targets(department, period)

	error = None
	try:
		result = aggregator()
	except Exception:
		error = frappe.get_traceback()
		frappe.log_error(error, f"KPI aggregator failed: {department}")
		result = {"values": [], "freshness": {}}

	if frappe.db.exists("KPI Snapshot", name):
		frappe.delete_doc("KPI Snapshot", name, force=True, ignore_permissions=True)

	freshness = result.get("freshness") or {}
	doc = frappe.new_doc("KPI Snapshot")
	doc.department = department
	doc.period = period
	doc.snapshot_date = today
	doc.generated_at = now_datetime()
	doc.generated_by = generated_by
	doc.generation_error = (error or "")[:500] or None
	doc.source_freshness_json = json.dumps(freshness, default=str, indent=2)
	for v in result.get("values") or []:
		_append_value(doc, v, targets, prior, freshness)
	doc.insert(ignore_permissions=True)
	return doc


# ------------------------------------------------------------------- scheduler


def _sum_dataset(chart, name_contains):
	"""Sum a Frappe-charts dataset (``{labels, datasets:[{name, values}]}``) whose
	name contains ``name_contains`` (case-insensitive). None if absent/unparseable."""
	if not isinstance(chart, dict):
		return None
	for ds in chart.get("datasets") or []:
		if name_contains.lower() in str(ds.get("name", "")).lower():
			try:
				return sum(int(v or 0) for v in ds.get("values") or [])
			except (TypeError, ValueError):
				return None
	return None


def snapshot_marketing_web():
	"""Pull GA4 + Search Console once and cache the 30-day totals in Marketing
	Web Snapshot. Called at the head of the nightly batch so the Marketing
	aggregator reads cached numbers instead of calling Google in the snapshot
	path. Fully guarded: never raises into the batch; skips quietly when GA4 is
	not configured (the common case on most sites)."""
	if not _exists("Marketing Web Snapshot") or not _exists("GA4 Settings"):
		return
	try:
		if not frappe.db.get_single_value("GA4 Settings", "ga4_property_id"):
			return
	except Exception:
		return

	sessions = users = clicks = impressions = None
	ga4_ok = gsc_ok = False
	gsc_site = None
	errors = []
	channels = []
	try:
		from erpnext_enhancements.api.analytics import get_ga4_data

		ga = get_ga4_data()
		if isinstance(ga, dict) and ga.get("error"):
			errors.append("GA4: " + str(ga.get("error")))
		elif isinstance(ga, dict):
			tl = ga.get("traffic_timeline") or {}
			sessions = _sum_dataset(tl, "session")
			users = _sum_dataset(tl, "active user")
			# The channel breakdown has been fetched by get_ga4_data all along
			# (the sessionDefaultChannelGroup dimension) and thrown away every
			# night because nothing stored it. WP-4 keeps it: site totals answer
			# "is traffic up", and the money question is "up from where".
			channels = _channel_rows(ga.get("acquisition_channels"), sessions)
			ga4_ok = True
	except Exception:
		errors.append("GA4 exception")
		frappe.log_error(frappe.get_traceback(), "KPI marketing web — GA4")

	try:
		from erpnext_enhancements.api.analytics import get_gsc_data

		gsc = get_gsc_data()
		if isinstance(gsc, dict) and gsc.get("error"):
			errors.append("GSC: " + str(gsc.get("error")))
		elif isinstance(gsc, dict):
			st = gsc.get("search_timeline") or {}
			clicks = _sum_dataset(st, "click")
			impressions = _sum_dataset(st, "impression")
			gsc_ok = True
			# Which property form Search Console accepted (sc-domain: or a URL prefix): prod
			# stores a bare domain, and get_gsc_data tries each form (TASK-2026-01474).
			gsc_site = gsc.get("property")
	except Exception:
		errors.append("GSC exception")
		frappe.log_error(frappe.get_traceback(), "KPI marketing web — GSC")

	status = f"GA4 {'✓' if ga4_ok else '✗'} · GSC {'✓' if gsc_ok else '✗'}"
	if gsc_site:
		status = f"{status} ({gsc_site})"[:140]
	today = nowdate()
	name = f"MWS-{today}"
	if frappe.db.exists("Marketing Web Snapshot", name):
		frappe.delete_doc("Marketing Web Snapshot", name, force=True, ignore_permissions=True)
	doc = frappe.new_doc("Marketing Web Snapshot")
	doc.snapshot_date = today
	doc.generated_at = now_datetime()
	doc.sessions_30 = sessions
	doc.active_users_30 = users
	doc.organic_clicks_30 = clicks
	doc.organic_impressions_30 = impressions
	doc.source_status = status
	doc.ga4_ok = 1 if ga4_ok else 0
	doc.gsc_ok = 1 if gsc_ok else 0
	doc.pull_error = ("; ".join(errors))[:300] or None
	for row in channels:
		doc.append("channels", row)
	doc.insert(ignore_permissions=True)

	# Surface a broken source instead of parking the reason in a field nobody
	# opens. This is not hypothetical: GSC had failed on 40 of 40 nightly pulls
	# since the dataset began on 2026-06-26 — HTTP 403, organic clicks and
	# impressions zero for the entire history — and the only trace was pull_error.
	_alert_on_source_change(ga4_ok, gsc_ok, errors)


def _channel_rows(acquisition, total_sessions):
	"""Turn get_ga4_data's chart-shaped acquisition payload into child rows.

	The payload is ``{"labels": [...], "datasets": [{"values": [...]}]}`` because
	it was built to feed a chart. Guarded on every access — a shape change
	upstream must not take the whole nightly batch down for a breakdown that is
	a nice-to-have next to the totals.
	"""
	try:
		labels = (acquisition or {}).get("labels") or []
		datasets = (acquisition or {}).get("datasets") or []
		values = (datasets[0] or {}).get("values") if datasets else []
	except Exception:
		return []

	total = flt(total_sessions) or sum(cint(v) for v in (values or []))
	rows = []
	for index, label in enumerate(labels):
		if index >= len(values or []):
			break
		sessions = cint(values[index])
		rows.append({
			"channel": str(label)[:140],
			"sessions": sessions,
			"share_pct": (sessions / total * 100.0) if total else 0,
		})
	return rows


#: Cache key holding the last reported (ga4_ok, gsc_ok) pair. Redis rather than a
#: field, because this is notification bookkeeping and not part of the record.
_SOURCE_STATE_KEY = "kpi:marketing_web:source_state"


def _alert_on_source_change(ga4_ok, gsc_ok, errors):
	"""Notify when a data source starts failing, and again when it recovers.

	**On transitions only.** A nightly email saying "GSC is still broken" is
	unsubscribed from within a week and then the next real outage is invisible —
	which is roughly how a 40-day failure went unremarked. One message when it
	breaks, one when it comes back.

	Never raises: this runs at the head of the nightly batch, and a notification
	problem must not cost the snapshot.

	That swallow-everything guard is also why this function was silently dead
	from the day it was written until v1.250.1: the module imported ``frappe``
	but not ``_``, so every ``_(...)`` below raised ``NameError``, the ``except``
	caught it, and the only trace was an Error Log row reading "KPI marketing web
	— source alert" — which looks like the *alerting* broke, not the data source.
	So the one notification that exists to stop a stale marketing number being
	read as a real one had never fired. Keep the guard; it is correct. But note
	that a bare ``except Exception`` around user-facing message construction turns
	a NameError into silence, and F821 is a hard CI gate now precisely because of
	this.
	"""
	try:
		current = {"ga4": bool(ga4_ok), "gsc": bool(gsc_ok)}
		previous = frappe.cache().get_value(_SOURCE_STATE_KEY) or {}

		transitions = []
		for source in ("ga4", "gsc"):
			was = previous.get(source)
			now = current[source]
			if was is None:
				# First run since a restart. Report a source that is DOWN — an
				# unknown previous state is not a reason to stay quiet about a
				# broken one — but stay silent about a healthy one.
				if not now:
					transitions.append((source, "failing"))
			elif was != now:
				transitions.append((source, "recovered" if now else "failing"))

		frappe.cache().set_value(_SOURCE_STATE_KEY, current)

		if not transitions:
			return

		for source, state in transitions:
			label = source.upper()
			if state == "failing":
				subject = _("Marketing data source {0} is failing").format(label)
				message = _(
					"The nightly marketing web pull could not read {0}.<br><br>"
					"<b>Reported error:</b> {1}<br><br>"
					"Until this is fixed, every figure derived from {0} is stale or zero — "
					"and a zero looks like a real number on a dashboard."
				).format(label, frappe.utils.escape_html("; ".join(errors) or _("no detail")))
			else:
				subject = _("Marketing data source {0} is working again").format(label)
				message = _("The nightly marketing web pull read {0} successfully.").format(label)

			_notify_managers(subject, message)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "KPI marketing web — source alert")


def _notify_managers(subject, message):
	"""Raise a desk Notification Log for System Managers.

	A Notification Log rather than an email: it lands in the bell menu of people
	who are already in the desk, needs no outbound mail configuration to work, and
	cannot be silently filtered into a folder nobody reads.
	"""
	recipients = frappe.get_all(
		"Has Role",
		filters={"role": "System Manager", "parenttype": "User"},
		pluck="parent",
		limit=20,
	)
	for user in set(recipients):
		if user in ("Administrator", "Guest"):
			continue
		frappe.get_doc({
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"subject": subject,
			"email_content": message,
		}).insert(ignore_permissions=True)


def scheduled_kpi_run():
	"""Cron entry (nightly): hand the batch to a long worker if enabled."""
	if not kpi_enabled():
		return
	frappe.enqueue(
		"erpnext_enhancements.kpi_dashboards.snapshots.generate_all_snapshots",
		queue="long",
		timeout=1800,
		period="Daily",
	)


def verify_daily_snapshots():
	"""Later-morning re-drive if the nightly KPI batch was lost to a deploy FLUSHDB.

	``scheduled_kpi_run`` enqueues the batch once at 05:00; a merge to main between the cron
	tick and completion FLUSHDBs the queue redis and destroys the job, leaving a *permanent*
	gap in the trend data (there is no other generation path, and ``enqueue`` already reported
	success). This runs a few hours later: if any department is missing today's snapshot,
	re-enqueue the batch. ``build_department_snapshot`` upserts by deterministic name, so a
	re-run is idempotent — a department that did generate is simply rebuilt in place.
	"""
	if not kpi_enabled():
		return
	from frappe.utils import getdate, nowdate

	today = getdate(nowdate())
	have = set(
		frappe.get_all(
			"KPI Snapshot",
			filters={"snapshot_date": today, "period": "Daily"},
			pluck="department",
		)
	)
	if set(AGGREGATORS) - have:
		frappe.enqueue(
			"erpnext_enhancements.kpi_dashboards.snapshots.generate_all_snapshots",
			queue="long",
			timeout=1800,
			period="Daily",
		)


def generate_all_snapshots(period="Daily"):
	"""Build every department's snapshot; one failure never kills the batch."""
	settings = _settings()
	if not kpi_enabled(settings):
		return
	# Refresh the cached GA4/GSC pull first so the Marketing aggregator reads
	# today's web numbers. Guarded — a slow/failed pull never blocks the batch.
	try:
		snapshot_marketing_web()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(frappe.get_traceback(), "KPI snapshot batch — marketing web")
	for department in AGGREGATORS:
		try:
			build_department_snapshot(department, period=period, generated_by="Scheduler")
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(frappe.get_traceback(), f"KPI snapshot batch — {department}")


def purge_old_snapshots():
	"""Daily scheduler: drop snapshots older than the retention window."""
	cutoff = add_days(nowdate(), -_retention_days())
	for name in frappe.get_all("KPI Snapshot", filters={"snapshot_date": ("<", cutoff)}, pluck="name"):
		frappe.delete_doc("KPI Snapshot", name, force=True, ignore_permissions=True)
