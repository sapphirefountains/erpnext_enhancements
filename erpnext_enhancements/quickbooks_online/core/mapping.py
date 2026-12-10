"""Entity mapping, matching and idempotent upsert between QBO and ERPNext.

The transform-and-persist heart of the integration, called by ``sync.py`` for
every fetched/received QBO record. Responsibilities:

  * Translate a QBO payload into an ERPNext DocType + field values
    (``map_qbo_to_erpnext`` and the ``_map_*`` functions).
  * Decide what to do with it idempotently via the ``QuickBooks Sync Mapping``
    ledger (``upsert_entity``): auto-link an existing ERPNext record by fuzzy match
    (``find_existing_match`` / ``_match_*``), create a new one, or defer to manual
    review on missing-required-field or ambiguous-match conditions.
  * **Never save over a record a mapping already links (v1.800.0).** Once a record is
    linked -- matched or created by the import -- a later QuickBooks edit is compared
    with it and, where the two differ, flagged ``QuickBooks Changed`` on the mapping
    with the differences stored field by field (``_review_linked_record``). A person
    resolves the flag on the Record Matching page; ``keep_erpnext_values``,
    ``use_qbo_values`` and ``refresh_linked_draft`` below are the only code that writes
    QuickBooks values onto a linked record, each for one record a person chose.
  * Track what the last sync stored (``owned_fields``), so the review can say which
    side changed.

The mapping ledger keyed on (qbo_entity_type, qbo_id) is what makes repeated
imports/webhooks/CDC safe to re-run.
"""

from __future__ import annotations

import re

import frappe
from frappe.utils import cint, flt, now_datetime

from erpnext_enhancements.quickbooks_online.core.constants import (
	DEFAULT_PARTY_GROUP,
	DEFAULT_SALES_TAX_ACCOUNT_NUMBER,
	ENTITY_DOCTYPE_MAP,
	ERPNEXT_OWNED_PARTY_FIELDS,
	LEGACY_CONFLICT,
	QBO_CHANGED,
	TRANSACTION_ENTITIES,
)
from erpnext_enhancements.quickbooks_online.core.utils import (
	is_rq_job_timeout,
	json_dumps,
	json_loads,
	parse_qbo_datetime,
)

MAPPING_DOCTYPE = "QuickBooks Sync Mapping"

#: How many differing rows of one child table a flag stores for the reviewer. The full
#: QuickBooks rows are stored beside them, so *Use QuickBooks values* is never truncated.
TABLE_DIFF_ROW_CAP = 25

#: What ERPNext owns on a record that already exists, beyond a party's group and territory
#: (``ERPNEXT_OWNED_PARTY_FIELDS``) and a Project's title. Keyed on (QBO entity type,
#: ERPNext DocType), because one DocType is fed by more than one mapper. Every field here
#: is something a mapper supplies so that a *new* record can be inserted, and none of it is
#: QuickBooks data about an existing one, so for a linked record it is dropped before the
#: comparison: never flagged, and never applicable from a flag by one click.
#:
#: * **Constants.** A job's ``status`` (the first open-like option) and ``company`` (the
#:   Settings company): applied to existing Projects, those two reopened 338 of them and
#:   re-pointed 13 to another company. An Item's ``item_group`` ("All Item Groups"),
#:   ``stock_uom`` ("Nos") and ``is_stock_item`` (0): one "Use QuickBooks values" would
#:   re-file an Item a person categorised and try to turn a stock item into a non-stock one.
#:   ``company`` on an Account and a Cost Center. ``enabled`` on a Mode of Payment. Every
#:   field of a TaxCode's Account but its name: the mapper invents a Tax ledger under the
#:   Liability root, and a TaxCode matched to an existing Account must not rebuild it.
#: * **Create-time guesses.** ``customer_type`` / ``supplier_type``: QuickBooks has no such
#:   field. The mapper picks Company or Individual from whether ``CompanyName`` is filled,
#:   then resolves that against the site's own options, falling back to the first one.
#: * **The record's own name.** ``item_code``, ``template_name`` and ``mode_of_payment``
#:   are what those DocTypes are named by. Setting the field on an existing record renames
#:   nothing and leaves the field disagreeing with the name.
#:
#: Transactions are not listed. Each one the import created has a full baseline, so its
#: constants (price list, receivable account, ``set_posting_time``) read as unchanged
#: unless the constant itself changes, and *Refresh draft* rebuilds the whole draft anyway.
MAPPER_DEFAULTS_ERPNEXT_OWNS = {
	("Customer", "Project"): ("status", "company"),
	("Customer", "Customer"): ("customer_type",),
	("Vendor", "Supplier"): ("supplier_type",),
	("Item", "Item"): ("item_code", "item_group", "stock_uom", "is_stock_item"),
	("Account", "Account"): ("company",),
	("TaxCode", "Account"): ("company", "parent_account", "is_group", "root_type", "account_type"),
	("Term", "Payment Terms Template"): ("template_name",),
	("PaymentMethod", "Mode of Payment"): ("mode_of_payment", "enabled"),
	("Class", "Cost Center"): ("company",),
}

#: Mapped values that are instructions to ERPNext, not facts from QuickBooks. They are
#: written when a document is built (a create, a person's *Refresh draft* or *Use
#: QuickBooks values*) and never compared, flagged or settled.
#:
#: * ``price_list_rate`` on every item line, equal to its ``rate``. Without it ERPNext
#:   v16 fills the line's list price on save (``set_missing_item_details`` fills a None)
#:   and ``calculate_item_rate`` then replaces a rate of 0 with it, and shows a rate below
#:   list as list price less a discount QuickBooks never gave. See ``_priced_line``.
#: * ``ignore_pricing_rule`` on the document: a Pricing Rule must not reprice an import.
#: * ``price_list_currency`` and ``plc_conversion_rate`` on the document
#:   (``_price_list_pair``). QuickBooks has no price list. ERPNext derives both from the
#:   document's Price List on every save (``AccountsController.set_price_list_currency``),
#:   whatever it is sent. A difference in either is never QuickBooks changing something,
#:   and no *Use QuickBooks values* or *Refresh draft* could write it away.
BUILD_ONLY_FIELDS = ("ignore_pricing_rule", "price_list_currency", "plc_conversion_rate")
BUILD_ONLY_ROW_FIELDS = ("price_list_rate",)

#: How far a line's ``amount`` may sit from QuickBooks' after a person's write and still
#: be ERPNext's own arithmetic, in units of the last decimal the ``amount`` field stores:
#: one cent on a two-decimal field. ``_without_recomputed_amounts`` has the rule.
RECOMPUTED_AMOUNT_UNITS = 1

#: Mapped fields ERPNext writes for itself on every save, whatever it is given, so the
#: check a person's write runs on its own result (``_differences_after_write``) leaves
#: them out. A Payment Entry composes its own remarks unless ``custom_remarks`` is ticked.
REWRITTEN_ON_SAVE = {"Payment Entry": ("remarks",)}

#: ``match_rule`` of a QuickBooks job consolidated onto its parent Customer.
JOB_CONSOLIDATION_RULE = "job_merge_no_project"

_REVIEW_TAG = re.compile(r"<[^>]+>")
_REVIEW_SCHEME = re.compile(r"^https?://", re.IGNORECASE)
_NO_REFERENCE = object()
_CLEAR = object()


def get_erpnext_doctype(entity_type: str) -> str | None:
	"""Return the ERPNext DocType a QBO entity maps to, or None if unmapped."""
	return ENTITY_DOCTYPE_MAP.get(entity_type)


def map_qbo_to_erpnext(entity_type: str, payload: dict, settings) -> tuple[str | None, dict]:
	"""Dispatch a QBO payload to its per-entity mapper.

	Returns ``(erpnext_doctype, values)`` -- the target DocType and a dict of
	ERPNext field values -- or ``(None, {})`` when the entity type has no mapper.
	Pure transform; performs no writes (though some mappers read existing
	mappings/defaults from the DB to resolve references).
	"""
	mappers = {
		"Account": _map_account,
		"Customer": _map_customer,
		"Vendor": _map_supplier,
		"Item": _map_item,
		"Invoice": _map_sales_invoice,
		"SalesReceipt": _map_sales_receipt,
		"CreditMemo": _map_credit_memo,
		"RefundReceipt": _map_refund_receipt,
		"Bill": _map_purchase_invoice,
		"Payment": _map_payment_entry,
		"JournalEntry": _map_journal_entry,
		"Estimate": _map_quotation,
		"PurchaseOrder": _map_purchase_order,
		"Purchase": _map_purchase,
		"Transfer": _map_transfer,
		"BillPayment": _map_bill_payment,
		"CreditCardPayment": _map_credit_card_payment,
		"VendorCredit": _map_vendor_credit,
		"Deposit": _map_deposit,
		"TaxCode": _map_tax_code,
		"Term": _map_term,
		"PaymentMethod": _map_payment_method,
		"Class": _map_class,
	}
	mapper = mappers.get(entity_type)
	if not mapper:
		return None, {}
	return mapper(payload, settings)


def upsert_entity(
	entity_type: str, payload: dict, settings, *, overwrite=False, preview=False, recheck=False
):
	"""Idempotently create/update/link an ERPNext record from a QBO payload.

	The core decision tree, driven by the (entity_type, qbo_id) mapping ledger:

	  0. Mapping marked ``Ignored``  -> ``ignored``, untouched (unless QBO moved on).
	  1. No mapper / no Id          -> ``skipped``.
	  2. Already mapped & exists    -> **never saved** (v1.800.0). QuickBooks has not
	     moved since the mapping's last sync -> ``unchanged``, nothing written. It has,
	     and nothing it changed differs from the record -> ``unchanged``, the mapping
	     cursor advances. It has, and a field it changed differs -> ``flagged``: the
	     mapping becomes ``QuickBooks Changed`` and the differences are stored for a
	     person to review.
	     A submitted document keeps its own path (``manual_review``). See
	     ``_review_linked_record``.
	  3. Preflight validation fails -> ``manual_review`` (records a pending mapping).
	  4. Unmapped but a fuzzy match exists -> auto-link (fill only blank fields);
	     multiple candidates -> ``manual_review``. So does a match that another mapping
	     already links (v1.800.0): the sync never saves a linked record, this door included.
	  5. Otherwise                  -> create a new record (after required-field check).
	     Exception: a QBO job never creates a Project (link-only) -- it consolidates
	     to its parent Customer, or parks for review when the parent isn't imported.
	     A new sub-account never promotes a parent Account that a mapping links.

	``preview=True`` computes the would-be action without writing (verbs become
	create/link/delete, and ``would_flag`` for a linked record that differs).

	``recheck=True`` is what a person-started Preview Resync / Run Resync passes: a linked
	record is compared with the payload **even when QuickBooks has not moved** since the
	mapping's last sync. That is the one way to surface a standing difference -- a mapper
	fix that changes what a draft should hold, a field that has differed since the record
	was first linked -- and it still only flags. Scheduled and CDC syncs never pass it.

	``overwrite`` is accepted and **ignored**. Until v1.800.0 ``overwrite=True`` (Run
	Resync) let QuickBooks win a conflict and saved over the linked record. It is kept
	in the signature so an old caller still runs, and so the next reader finds this
	sentence instead of wiring it back up: no flag on this function may write a linked
	record. ``tests/test_quickbooks_link_only.py`` runs the linked path with
	``overwrite=True`` and with ``recheck=True`` and asserts nothing was saved.

	Side effects (non-preview): ERPNext doc insert (create), a save of a record being
	linked for the first time (auto-link), and Sync Mapping writes.
	Returns an action dict consumed by ``sync._track_result``.
	"""
	erpnext_doctype, values = map_qbo_to_erpnext(entity_type, payload, settings)
	if not erpnext_doctype:
		return {"action": "skipped", "reason": "No native ERPNext mapping"}

	# ``or ""`` before the str(), not after: str(None) is the truthy string "None",
	# which made the guard below dead code. An Id-less payload would have sailed
	# past it and keyed every downstream write on the literal id "None" -- one
	# mapping named QBO-MAP-<entity>-None per entity type, each silently
	# overwriting the last.
	qbo_id = str(payload.get("Id") or "")
	if not qbo_id:
		return {"action": "skipped", "reason": "QBO payload has no Id"}

	mapping = get_mapping(entity_type, qbo_id)

	# Durable "Ignored". A human closed this record out -- typically a voided or $0.00
	# QuickBooks transaction that can never produce an ERPNext document. Its preflight
	# fails on every run, and save_manual_review_mapping resets BOTH conflict_status and
	# match_status to "Pending Review", so without this branch a single full Import All
	# silently undoes every one of those decisions. Honour it: return before preflight,
	# writing nothing. The one way back in is QuickBooks itself moving -- a SyncToken
	# (or LastUpdatedTime) past what we stored means the record really changed there, so
	# someone un-voiding a transaction is re-evaluated normally rather than staying
	# permanently invisible.
	if mapping and mapping.conflict_status == "Ignored" and not _qbo_record_advanced(mapping, payload):
		return {
			"action": "ignored",
			"doctype": mapping.erpnext_doctype or erpnext_doctype,
			"name": mapping.erpnext_name,
			"qbo_id": qbo_id,
			"reason": "Mapping is marked Ignored and is unchanged in QuickBooks since it was closed out",
		}

	# Preflight: only the fields we actually mapped (don't yet enforce all
	# DocType-required fields -- a later create-time check does that). Computed here and
	# acted on below: for a record that is already linked a failing preflight is a note on
	# the flag, never a reason to rewrite the mapping (see _review_linked_record).
	preflight_issues = validate_mapped_values(
		entity_type, erpnext_doctype, values, include_doc_required=False, payload=payload
	)

	# Already-linked path: the record is ERPNext's now, and the sync never saves it.
	# (``mapping`` was read above for the Ignored check; nothing since then writes to it.)
	# The mapping must name THIS run's DocType: a QBO id linked to a Customer whose payload
	# now resolves to a Project is the doctype-flip guard's case further down, even when a
	# Project happens to carry the Customer's name.
	if (
		mapping
		and mapping.erpnext_name
		and (getattr(mapping, "erpnext_doctype", None) or erpnext_doctype) == erpnext_doctype
		and frappe.db.exists(erpnext_doctype, mapping.erpnext_name)
	):
		doc = frappe.get_doc(erpnext_doctype, mapping.erpnext_name)
		# Submitted-document guard (Final Review B6). A docstatus=1 record is never saved:
		# if QBO has not advanced since we synced it there is nothing to do (-> unchanged);
		# if it genuinely advanced the change cannot be applied in place, so flag the mapping
		# for a human via frappe.db.set_value (NOT save_mapping, which would rewrite
		# owned_fields and destroy the conflict-detection baseline of ~15,700 posted docs)
		# and park it for manual review. Since v1.800.0 this runs BEFORE the preflight
		# parking below, which rewrote owned_fields on a posted document whose new payload
		# failed validation -- the very loss this guard exists to prevent.
		# (doc.get(): a submitted-doc double in the bench-free suite has no docstatus attr.)
		if doc.get("docstatus") == 1:
			if not _qbo_record_advanced(mapping, payload):
				return {"action": "unchanged", "doctype": erpnext_doctype, "name": doc.name}
			if not preview:
				frappe.db.set_value(
					"QuickBooks Sync Mapping",
					mapping.name,
					{"conflict_status": "Pending Review", "match_status": "Pending Review"},
					update_modified=False,
				)
			return {
				"action": "manual_review",
				"doctype": erpnext_doctype,
				"name": doc.name,
				"qbo_id": qbo_id,
				"reason": (
					f"{erpnext_doctype} '{doc.name}' is submitted (docstatus=1) and QuickBooks "
					f"changed it since it was synced; a posted document cannot be updated in "
					f"place -- resolve manually (amend/cancel or reconcile)."
				),
			}
		return _review_linked_record(
			entity_type,
			qbo_id,
			payload,
			erpnext_doctype,
			values,
			mapping,
			doc,
			preview=preview,
			recheck=recheck,
			preflight_issues=preflight_issues,
		)

	if preflight_issues:
		if not preview:
			save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, preflight_issues)
		return {
			"action": "manual_review",
			"doctype": erpnext_doctype,
			"qbo_id": qbo_id,
			"reason": "; ".join(preflight_issues),
			"issues": preflight_issues,
		}

	# A child Account can't be written under a ledger parent, so promote the
	# parent to a group first (no-op for other doctypes / group parents). Below the
	# linked path on purpose: this saves the PARENT Account, which is itself a linked
	# record more often than not, and only a create or a first link may ask for that.
	if not preview:
		_ensure_group_parent(erpnext_doctype, values)

	# Settled job-consolidation guard. A QBO job the remediation tool consolidated onto
	# its parent Customer (because it has no matchable Project) must stay consolidated.
	# The live mapper always resolves a job to "Project", so without this the doctype-flip
	# guard below sees "mapping=Customer vs run=Project" and re-parks the job to manual
	# review on EVERY run even though nothing changed (this is what churns the internal /
	# no-project jobs). Honour the consolidation: keep the job linked to its parent
	# Customer (its transactions roll up untagged) and clear any stale review flag. If a
	# matching Project now exists, fall through so the flip guard defers the relink to the
	# job remediation tool rather than guessing here.
	if (
		mapping
		and mapping.erpnext_name
		and mapping.erpnext_doctype == "Customer"
		and erpnext_doctype == "Project"
		and _is_qbo_customer_job(payload)
		and frappe.db.exists("Customer", mapping.erpnext_name)
		and (_match_project(payload, settings) or {}).get("status") != "matched"
	):
		if not preview and (mapping.match_status != "Manual Matched" or mapping.conflict_status != "Clean"):
			mapping.match_status = "Manual Matched"
			mapping.conflict_status = "Clean"
			mapping.match_rule = mapping.match_rule or "job_merge_no_project"
			mapping.save(ignore_permissions=True)
		return {
			"action": "skipped",
			"doctype": "Customer",
			"name": mapping.erpnext_name,
			"qbo_id": qbo_id,
			"reason": "Job consolidated to parent customer (no matching project)",
		}

	# Doctype-flip guard. This QBO id is already linked to a DIFFERENT ERPNext DocType
	# (the classic case: a QBO Customer imported as a Customer that a later payload
	# reclassifies as a job -> Project). The in-place-update branch above keys on THIS
	# run's resolved DocType, so it was skipped; left alone the flow below would create
	# a brand-new record of the new DocType and orphan the original -- a Customer+Project
	# duplicate for one qbo_id. Flag the existing mapping for review (the job_remediation
	# tool merges/relinks these) instead of silently creating a duplicate.
	if (
		mapping
		and mapping.erpnext_name
		and mapping.erpnext_doctype
		and mapping.erpnext_doctype != erpnext_doctype
		and frappe.db.exists(mapping.erpnext_doctype, mapping.erpnext_name)
	):
		reason = (
			f"QBO {entity_type} {qbo_id} is already linked to {mapping.erpnext_doctype} "
			f"'{mapping.erpnext_name}' but now resolves to {erpnext_doctype}; deferred to "
			f"manual review (run job remediation to relink) to avoid creating a duplicate."
		)
		if not preview:
			mapping.conflict_status = "Pending Review"
			mapping.match_status = "Pending Review"
			mapping.save(ignore_permissions=True)
		return {
			"action": "manual_review",
			"doctype": mapping.erpnext_doctype,
			"name": mapping.erpnext_name,
			"qbo_id": qbo_id,
			"reason": reason,
		}

	# Not yet linked: try to attach to a pre-existing ERPNext record by fuzzy match.
	existing_match = find_existing_match(entity_type, payload, settings)
	if existing_match:
		if existing_match["status"] == "ambiguous":
			if not preview:
				save_pending_mapping(entity_type, qbo_id, payload, erpnext_doctype, existing_match)
			return {
				"action": "manual_review",
				"doctype": erpnext_doctype,
				"candidates": existing_match["candidates"],
				"reason": existing_match["reason"],
			}
		# The matched record may already be another QuickBooks record's link: a customer
		# re-created in QuickBooks under the same name, two jobs carrying one PRJ number, a
		# TaxCode named like a linked Account. Linking here would fill its blank fields and
		# save it -- a sync saving a linked record, by the side door (v1.800.0). Park it
		# for a person instead, naming the existing link; no save, no second link.
		other = other_mapping_linking(erpnext_doctype, existing_match["name"], entity_type, qbo_id)
		if other:
			taken_reason = (
				f"{erpnext_doctype} '{existing_match['name']}' matches this QuickBooks {entity_type} "
				f"({existing_match['rule']}), but QuickBooks {getattr(other, 'qbo_entity_type', '')} "
				f"{getattr(other, 'qbo_id', '')} is already linked to it. The sync does not link a second "
				f"QuickBooks record to a linked record by itself; choose the record on the Record Matching page."
			)
			if not preview:
				save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, [taken_reason])
			return {
				"action": "manual_review",
				"doctype": erpnext_doctype,
				"qbo_id": qbo_id,
				"candidates": [{"doctype": erpnext_doctype, "name": existing_match["name"]}],
				"reason": taken_reason,
				"issues": [taken_reason],
			}
		if preview:
			return {
				"action": "link",
				"doctype": erpnext_doctype,
				"name": existing_match["name"],
				"match_rule": existing_match["rule"],
			}
		doc = frappe.get_doc(erpnext_doctype, existing_match["name"])
		_drop_self_parent_account(erpnext_doctype, values, doc.name)
		applied_values = apply_blank_values(doc, values)
		# Repair a pre-existing invalid Select value (e.g. a customer_type left as
		# "Company" after the site re-customized the field's options) with the valid
		# value we mapped: apply_blank_values keeps the stale value and the
		# whole-document re-validation on save would otherwise reject it.
		for fieldname in _heal_invalid_owned_selects(doc, values):
			applied_values[fieldname] = values[fieldname]
		# A QBO group account auto-linked to a pre-existing ledger must become a
		# group or its children can never nest under it (apply_blank_values
		# treats the existing 0 as a value and leaves it).
		if erpnext_doctype == "Account" and values.get("is_group") and not doc.get("is_group"):
			doc.is_group = 1
			applied_values["is_group"] = 1
		# Conversely, never demote an account that already has ERPNext children to a
		# ledger just because QBO reports it as a leaf.
		if _keep_account_as_group(erpnext_doctype, doc):
			applied_values["is_group"] = 1
		if _clear_account_type_for_group_conversion(erpnext_doctype, doc):
			applied_values.pop("account_type", None)
		review = _save_or_manual_review(entity_type, qbo_id, payload, erpnext_doctype, doc)
		if review:
			return review
		save_mapping(
			entity_type,
			qbo_id,
			payload,
			erpnext_doctype,
			doc.name,
			applied_values or _matching_owned_values(doc, values),
			conflict_status="Clean",
			match_status="Auto Matched",
			match_rule=existing_match["rule"],
			match_confidence=existing_match["confidence"],
		)
		return {
			"action": "linked",
			"doctype": erpnext_doctype,
			"name": doc.name,
			"match_rule": existing_match["rule"],
			"filled_fields": list(applied_values),
		}

	# Link-only guard for QBO jobs: live sync must never CREATE a Project. Projects
	# are ERPNext-owned (minted by the Closed-Won hand-off); a job links to its
	# existing PRJ-### Project via the auto-link branch above, and a job with no
	# matching Project must not fabricate one -- that is exactly how the colon-bug
	# import minted hundreds of duplicate records (see job_remediation.py, which
	# consolidated 571 of them). Mirror the remediation's no-project policy: link
	# the job to its top-level parent Customer (its transactions roll up untagged;
	# the settled-consolidation guard above keeps it quiet on later polls, and the
	# doctype-flip guard parks it for relinking once a matching Project appears).
	# When the parent isn't imported yet, park for manual review instead of guessing.
	if erpnext_doctype == "Project" and _is_qbo_customer_job(payload):
		parent_customer = _top_level_customer(payload, settings)
		if parent_customer:
			if not preview:
				save_mapping(
					entity_type,
					qbo_id,
					payload,
					"Customer",
					parent_customer,
					{},
					conflict_status="Clean",
					match_status="Manual Matched",
					match_rule="job_merge_no_project",
				)
			return {
				"action": "skipped",
				"doctype": "Customer",
				"name": parent_customer,
				"qbo_id": qbo_id,
				"reason": "Job consolidated to parent customer (no matching project; live sync never creates Projects)",
			}
		no_create_reason = (
			"QBO job has no matching ERPNext Project and its parent customer is not imported yet; "
			"live sync never creates Projects (link-only)"
		)
		if not preview:
			save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, [no_create_reason])
		return {
			"action": "manual_review",
			"doctype": erpnext_doctype,
			"qbo_id": qbo_id,
			"reason": no_create_reason,
		}

	if preview:
		create_issues = validate_mapped_values(entity_type, erpnext_doctype, values, payload=payload)
		if create_issues:
			return {
				"action": "manual_review",
				"doctype": erpnext_doctype,
				"qbo_id": qbo_id,
				"reason": "; ".join(create_issues),
				"issues": create_issues,
			}
		return {"action": "create", "doctype": erpnext_doctype, "fields": list(values)}

	create_issues = validate_mapped_values(entity_type, erpnext_doctype, values, payload=payload)
	if create_issues:
		save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, create_issues)
		return {
			"action": "manual_review",
			"doctype": erpnext_doctype,
			"qbo_id": qbo_id,
			"reason": "; ".join(create_issues),
			"issues": create_issues,
		}

	doc = frappe.new_doc(erpnext_doctype)
	if erpnext_doctype == "Item":
		# An imported QuickBooks Item takes its code from the SKU, else from its Name, and its
		# name from that same Name (_map_item) -- so a QBO item with no SKU is name == code by
		# construction. The Item naming guard (v1.532.0) refuses that for a person creating an
		# Item, and already skips every save outside a web request, which is how this sync
		# normally runs. The dashboard's per-entity Sync button runs it INSIDE a request, and an
		# import must not park or pass depending on which door started it.
		doc.flags.ignore_naming_guard = True
	apply_values(doc, values)
	review = _insert_or_manual_review(entity_type, qbo_id, payload, erpnext_doctype, doc)
	if review:
		return review
	save_mapping(
		entity_type,
		qbo_id,
		payload,
		erpnext_doctype,
		doc.name,
		values,
		conflict_status="Clean",
		match_status="Created",
	)
	return {"action": "created", "doctype": erpnext_doctype, "name": doc.name}


def link_existing_record(
	entity_type: str, qbo_id: str, erpnext_doctype: str, erpnext_name: str, *, apply_qbo_data=False
):
	"""Manually link a QBO entity to a chosen ERPNext record (dashboard action).

	Backs the "Link Existing Records" dialog. Reads the latest stored raw payload
	for the entity (sync/preview must have run first), validates the chosen
	DocType matches the entity's expected mapping, and writes a "Manual Matched"
	Sync Mapping. With ``apply_qbo_data`` it also fills the record's blank fields
	from QBO data. Side effects: optional doc save, mapping write, commit. Returns
	the mapping name. Raises if the record or a raw payload is missing.
	"""
	settings = frappe.get_single("QuickBooks Online Settings")
	if not frappe.db.exists(erpnext_doctype, erpnext_name):
		frappe.throw(f"{erpnext_doctype} {erpnext_name} does not exist.")

	payload_doc = _latest_raw_payload(entity_type, qbo_id)
	payload = json_loads(payload_doc.payload, default={}) if payload_doc else {}
	if not payload:
		frappe.throw("No QuickBooks raw payload is available for this entity. Sync or preview it first.")

	expected_doctype, values = map_qbo_to_erpnext(entity_type, payload, settings)
	if expected_doctype and expected_doctype != erpnext_doctype:
		frappe.throw(f"{entity_type} should be linked to {expected_doctype}, not {erpnext_doctype}.")

	owned_values = {}
	if apply_qbo_data:
		# Two QuickBooks records linked to one ERPNext record is allowed (the operations manager, 2026-10-22:
		# a warning, not a refusal). Writing the second one's data onto it is not: that
		# record is already another QuickBooks record's, and its blanks are not this one's
		# to fill. The link itself goes ahead without "Fill blank fields".
		other = other_mapping_linking(erpnext_doctype, erpnext_name, entity_type, qbo_id)
		if other:
			frappe.throw(
				f"{erpnext_doctype} {erpnext_name} is already linked to QuickBooks "
				f"{getattr(other, 'qbo_entity_type', '')} {getattr(other, 'qbo_id', '')}. Link it without "
				f"'Fill blank fields from QBO': QuickBooks data is not written onto a record another "
				f"QuickBooks record is linked to."
			)
		doc = frappe.get_doc(erpnext_doctype, erpnext_name)
		owned_values = apply_blank_values(doc, values)
		doc.save(ignore_permissions=True)

	mapping = save_mapping(
		entity_type,
		qbo_id,
		payload,
		erpnext_doctype,
		erpnext_name,
		owned_values or _matching_owned_values(frappe.get_doc(erpnext_doctype, erpnext_name), values),
		conflict_status="Clean",
		match_status="Manual Matched",
		match_rule="manual",
		match_confidence=100,
	)
	frappe.db.commit()
	return mapping.name


def preview_existing_matches(entity_types=None, limit=100):
	"""Suggest ERPNext records to link for as-yet-unmapped QBO master entities.

	Scans recent ``QuickBooks Raw Payload`` rows (master entities by default),
	skips any already mapped, and for each runs ``find_existing_match`` to propose
	a candidate. Read-only; returns a list the dashboard renders in the "Link
	Existing Records" dialog.
	"""
	settings = frappe.get_single("QuickBooks Online Settings")
	results = []
	for raw in frappe.get_all(
		"QuickBooks Raw Payload",
		filters={
			"qbo_entity_type": ["in", entity_types or ["Account", "Customer", "Vendor", "Item", "TaxCode"]]
		},
		fields=["qbo_entity_type", "qbo_id", "payload"],
		order_by="creation desc",
		limit_page_length=limit,
	):
		if not raw.qbo_id or get_mapping(raw.qbo_entity_type, raw.qbo_id):
			continue
		payload = json_loads(raw.payload, default={}) or {}
		erpnext_doctype, values = map_qbo_to_erpnext(raw.qbo_entity_type, payload, settings)
		match = find_existing_match(raw.qbo_entity_type, payload, settings)
		results.append(
			{
				"entity_type": raw.qbo_entity_type,
				"qbo_id": raw.qbo_id,
				"qbo_name": _display_name(payload),
				"erpnext_doctype": erpnext_doctype,
				"match": match,
				"mapped_fields": values,
			}
		)
	return results


def mark_deleted(entity_type: str, qbo_id: str, *, preview=False):
	"""Flag a mapping as deleted when QBO reports the entity removed (via CDC).

	Soft delete: sets the mapping's ``deleted`` flag rather than touching the
	linked ERPNext document. Called from ``sync.run_cdc`` for "Deleted" payloads.

	An Id-less payload is skipped rather than looked up: ``get_mapping`` would
	stringify the missing id, match nothing, and this would report a clean
	"deleted" for a delete that never happened.
	"""
	if not qbo_id:
		return {"action": "skipped", "reason": "QBO payload has no Id"}
	mapping = get_mapping(entity_type, qbo_id)
	if preview:
		return {"action": "delete", "mapping": mapping.name if mapping else None}
	if mapping:
		mapping.deleted = 1
		mapping.conflict_status = "Clean"
		# A record QuickBooks deleted has nothing left to review.
		mapping.qbo_changes = None
		mapping.save(ignore_permissions=True)
	return {"action": "deleted"}


def get_mapping(entity_type: str, qbo_id: str):
	"""Fetch the ``QuickBooks Sync Mapping`` for (entity_type, qbo_id), or None."""
	name = frappe.db.get_value(
		"QuickBooks Sync Mapping",
		{"qbo_entity_type": entity_type, "qbo_id": str(qbo_id)},
		"name",
	)
	return frappe.get_doc("QuickBooks Sync Mapping", name) if name else None


# ---------------------------------------------------------------------------
# The already-linked path (v1.800.0): compare, flag, never save.
#
# The operations manager's decision of 2026-10-06 -- "QuickBooks sync links, never overwrites". Until then
# the sync applied every mapped value to a linked record on every pass and saved it.
# For a QuickBooks job linked to a Project that meant status, customer and company: one
# import reopened 338 Projects and re-pointed 13 to another company, and the hourly CDC
# went on rewriting a Project's customer whenever its job was touched in QuickBooks.
#
# Everything from here to ``_owned_snapshot`` is that rule. The sync's half
# (``_review_linked_record``) writes only the mapping row, and only through
# ``frappe.db.set_value`` so ``owned_fields`` survives. The person's half
# (``keep_erpnext_values``, ``use_qbo_values``, ``refresh_linked_draft``) is reached only
# from the Record Matching page's operator-gated endpoints, one record per decision.
# ---------------------------------------------------------------------------


def other_mapping_linking(erpnext_doctype: str, erpnext_name: str, entity_type=None, qbo_id=None):
	"""Another live mapping that already links this ERPNext record, or None.

	"Another" means not the mapping for (``entity_type``, ``qbo_id``). A QuickBooks job
	consolidated onto its parent Customer (``JOB_CONSOLIDATION_RULE``) does not count: that
	row files the job's transactions under the Customer and says nothing about which
	QuickBooks customer the Customer *is*, so the Customer's own QuickBooks record must
	still be able to link to it.

	Three callers, one question -- "would this write land on a record a different
	QuickBooks record already owns the link to?": the auto-link path, a person's Link with
	*Fill blank fields*, and the promotion of a parent Account.

	**A mapping marked ``deleted`` counts.** ``deleted`` says QuickBooks removed its record;
	the ERPNext record it names is still one the sync linked, and the linked path itself
	never asks about the flag. Filtering on ``deleted = 0`` here left exactly those records
	open to both side doors: promoted as a parent, or auto-linked, filled and saved.
	"""
	if not erpnext_doctype or not erpnext_name:
		return None
	rows = frappe.get_all(
		MAPPING_DOCTYPE,
		filters={"erpnext_doctype": erpnext_doctype, "erpnext_name": erpnext_name},
		fields=["name", "qbo_entity_type", "qbo_id", "match_rule", "deleted"],
	)
	for row in rows or []:
		if (
			entity_type
			and getattr(row, "qbo_entity_type", None) == entity_type
			and str(getattr(row, "qbo_id", "")) == str(qbo_id)
		):
			continue
		if getattr(row, "match_rule", None) == JOB_CONSOLIDATION_RULE:
			continue
		return row
	return None


def _review_linked_record(
	entity_type: str,
	qbo_id: str,
	payload: dict,
	erpnext_doctype: str,
	values: dict,
	mapping,
	doc,
	*,
	preview=False,
	recheck=False,
	preflight_issues=None,
):
	"""Compare a QBO payload with the record it is linked to. **Never saves the record.**

	The whole of what a sync may do to a record a mapping already links, drafts included:

	* QuickBooks has not moved since the mapping's last sync -> ``unchanged``, and nothing
	  at all is written. A person's edit in ERPNext is not QuickBooks' business. (A
	  person-started resync passes ``recheck`` and is compared anyway: it is how someone
	  asks for the full comparison after a mapper fix. It flags like any other pass.)
	* QuickBooks moved and nothing it changed differs from the record -> ``unchanged``;
	  the mapping's cursor advances and the reference for each field moves to what
	  QuickBooks now says (``_advance_mapping_cursor``).
	* QuickBooks moved and a field it changed differs (``_linked_differences`` has the
	  rule) -> ``flagged``. The mapping becomes ``QuickBooks
	  Changed`` and ``qbo_changes`` stores, field by field, what ERPNext holds and what
	  QuickBooks now says. **The cursor does not advance and ``owned_fields`` is not
	  touched**, the same shape as the submitted-document guard: a replay of the same
	  payload re-reads it and finds the same flag, and only a person's decision on the
	  Record Matching page moves the row on.

	``preview`` reports ``would_flag`` and writes nothing.

	**A flag a person's own write left is not this pass's to restate.** *Refresh draft* and
	*Use QuickBooks values* leave a note marked ``after_write`` when the saved record still
	differs. Each field that note names is judged here the way the write judged it
	(``_rejudge_what_a_write_left``), and while any of them still differs the note keeps
	its mark, whatever else QuickBooks has changed since.

	The guards that used to keep the update path from damaging a record now decide what is
	worth a person's attention: what ERPNext owns on an existing record (a Project's title,
	a party's group, the constants a mapper supplies for a create) is dropped before the
	comparison, so it is never flagged and could never be applied from a flag.

	``preflight_issues`` are the reasons QuickBooks' data would not validate as an ERPNext
	record. On the create path that parks the record. Here the record already exists, so
	the reasons ride on a flag (a person may still *Keep ERPNext*) and block *Use
	QuickBooks values* until they are fixed. While there are issues a mapped None is read
	as "did not resolve" and flagged wherever the record or the reference holds a value;
	with nothing to flag, nothing is written at all and the cursor stays where it was.
	They used to rewrite the mapping through ``save_manual_review_mapping``, which replaced
	``owned_fields`` with the issue list.

	**A stale payload does nothing.** A payload older than the newest one the mapping has
	seen (its cursor, or the token stored on its flag) returns ``unchanged`` with
	``stale``. Without that check a Run Resync replaying a stored token-3 payload cleared a
	flag raised at token 4 and left the mapping Clean while QuickBooks said otherwise.
	"""
	_strip_values_erpnext_owns(entity_type, erpnext_doctype, values, doc)
	result = {"doctype": erpnext_doctype, "name": doc.name}
	# A payload older than the newest one this mapping has seen is a replay: Run Resync
	# reading what an earlier Preview Resync stored, a webhook arriving late. It says what
	# QuickBooks USED to say. It never flags, never clears a flag and never moves the cursor.
	if _payload_is_stale(mapping, payload):
		return {"action": "unchanged", **result, "stale": True}
	moved = _linked_record_needs_a_look(mapping, payload)
	if not moved and not recheck:
		return {"action": "unchanged", **result}

	issues = [str(issue) for issue in (preflight_issues or []) if issue]
	# With preflight issues a mapped None may be a value that did not resolve rather than
	# QuickBooks saying nothing, so it is read strictly (see _linked_differences).
	changes = _linked_differences(doc, values, mapping, unresolved=bool(issues))
	# What a person's own write left differing is judged again by that write's check, and
	# keeps its mark on the note for as long as any of it is still open.
	write_left = _rejudge_what_a_write_left(mapping, doc, values, changes, unresolved=bool(issues))
	fields = sorted(changes["fields"]) + sorted(changes["tables"])
	if not fields:
		if issues:
			# QuickBooks' data does not validate and nothing that maps differs. Nothing is
			# written: the cursor stays (a pass that could not read everything settles
			# nothing), and a row an earlier failure parked keeps its parked status.
			return {"action": "unchanged", **result, "issues": issues}
		# Every field was looked at and none flagged: each reference moves to what
		# QuickBooks says now. Nothing to record when QuickBooks did not move.
		if moved and not preview:
			settled = _settle_unflagged(mapping, erpnext_doctype, values)
			_advance_mapping_cursor(mapping, payload, erpnext_doctype, values, doc, settled=settled)
		return {"action": "unchanged", **result}

	# The fields that were not flagged have been accounted for too -- unless the pass had
	# issues, in which case only the flag is trusted.
	settled = None if issues else _settle_unflagged(mapping, erpnext_doctype, values, flagged=fields)
	if preview:
		return {"action": "would_flag", **result, "qbo_id": qbo_id, "fields": fields, "issues": issues}
	_flag_qbo_changed(mapping, payload, changes, issues, settled=settled, write_left=write_left)
	return {
		"action": "flagged",
		**result,
		"qbo_id": qbo_id,
		"fields": fields,
		"issues": issues,
		"reason": (
			f"QuickBooks changed {entity_type} {qbo_id} and it no longer matches {erpnext_doctype} "
			f"'{doc.name}'. Nothing was written to the record; review it under QuickBooks changed "
			f"on the Record Matching page."
		),
	}


def _strip_values_erpnext_owns(entity_type: str, erpnext_doctype: str, values: dict, doc):
	"""Drop, in place, the mapped values that never reach an existing record.

	The same guards the pre-v1.800.0 update path ran before it wrote, now run before the
	comparison and again before a person's *Use QuickBooks values* or *Refresh draft*: a
	Project keeps its title, a party keeps its group and territory, an Account is never its
	own parent. New in v1.800.0:

	* ``MAPPER_DEFAULTS_ERPNEXT_OWNS``: the constants and create-time guesses a mapper
	  supplies, and the fields that are the record's own name. None of it is QuickBooks
	  data about an existing record.
	* A group Account or Cost Center that has children in ERPNext is never told it is a
	  ledger. ``is_group`` comes from ``_qbo_has_children``, which only a full query sets,
	  so every CDC payload of a parent reads as a leaf. ``_keep_account_as_group`` forced
	  that back on every write; flagging it instead would raise the same flag forever. The
	  Account Type goes with it: a group has none, and the mapper only sends one for a leaf.
	"""
	_protect_existing_project_title(erpnext_doctype, values, doc)
	_drop_party_groups_on_update(erpnext_doctype, values, doc)
	for fieldname in MAPPER_DEFAULTS_ERPNEXT_OWNS.get((entity_type, erpnext_doctype), ()):
		values.pop(fieldname, None)
	_drop_self_parent_account(erpnext_doctype, values, doc.name)
	parent_field = {"Account": "parent_account", "Cost Center": "parent_cost_center"}.get(erpnext_doctype)
	if (
		parent_field
		and "is_group" in values
		and not cint(values.get("is_group"))
		and cint(doc.get("is_group"))
		and frappe.db.exists(erpnext_doctype, {parent_field: doc.name})
	):
		values.pop("is_group", None)
		values.pop("account_type", None)


def _linked_record_needs_a_look(mapping, payload: dict) -> bool:
	"""True when a linked record should be compared with this payload at all.

	QuickBooks moving on (``_qbo_record_advanced``) is the ordinary reason. Two more:

	* The mapping is already flagged (``QuickBooks Changed``, or the ``Conflict`` the sync
	  wrote before v1.800.0). A flag never advances the cursor, so the same payload usually
	  reads as advanced anyway; this covers the row whose flag was raised with no token
	  movement, and lets a flag that no longer holds (someone fixed the record by hand)
	  clear itself on the next pass.
	* The mapping never recorded a cursor and the payload carries one. "Not advanced" is
	  the safe answer for the Ignored check, but here it would mean such a row is never
	  compared, whatever QuickBooks does.
	"""
	if _qbo_record_advanced(mapping, payload):
		return True
	if getattr(mapping, "conflict_status", None) in (QBO_CHANGED, LEGACY_CONFLICT):
		return True
	has_cursor = getattr(mapping, "sync_token", None) not in (None, "") or bool(
		getattr(mapping, "last_qbo_updated_at", None)
	)
	return not has_cursor and bool(_payload_cursor(payload))


def _payload_cursor(payload: dict) -> dict:
	"""The mapping-cursor columns a payload can fill (a missing one never blanks a stored one)."""
	cursor = {}
	if payload.get("SyncToken") is not None:
		cursor["sync_token"] = payload.get("SyncToken")
	updated = parse_qbo_datetime((payload.get("MetaData") or {}).get("LastUpdatedTime"))
	if updated:
		cursor["last_qbo_updated_at"] = updated
	return cursor


def _cursor_order(token, updated, other_token, other_updated) -> int | None:
	"""-1, 0 or 1 as the first (SyncToken, LastUpdatedTime) is older than, the same as or
	newer than the second; None when the two cannot be compared. Tokens decide when both
	are whole numbers, as ``_qbo_record_advanced`` reads them; otherwise the times do."""
	try:
		left, right = int(str(token)), int(str(other_token))
	except (TypeError, ValueError):
		left = right = None
	if left is not None:
		return (left > right) - (left < right)
	if updated and other_updated:
		try:
			return (updated > other_updated) - (updated < other_updated)
		except TypeError:
			return None
	return None


def _newest_seen(mapping) -> tuple:
	"""The newest (SyncToken, LastUpdatedTime) this mapping has seen: its cursor, or the
	payload its flag was raised from -- a flag holds the cursor back on purpose, so the
	cursor alone understates what has already been read."""
	newest = (getattr(mapping, "sync_token", None), getattr(mapping, "last_qbo_updated_at", None))
	if getattr(mapping, "conflict_status", None) == QBO_CHANGED:
		note = stored_changes(mapping)
		flagged = (note.get("sync_token"), parse_qbo_datetime(note.get("last_updated")))
		if _cursor_order(*flagged, *newest) == 1:
			newest = flagged
	return newest


def _payload_is_stale(mapping, payload: dict) -> bool:
	"""True when ``payload`` is older than the newest one the mapping has seen."""
	token = payload.get("SyncToken")
	updated = parse_qbo_datetime((payload.get("MetaData") or {}).get("LastUpdatedTime"))
	return _cursor_order(token, updated, *_newest_seen(mapping)) == -1


def _forward_cursor(mapping, payload: dict) -> dict:
	"""``_payload_cursor`` unless it would move the stored cursor backwards, in which case
	nothing. Every write of a mapping's cursor goes through here or ``_stamp_cursor``."""
	token = payload.get("SyncToken")
	updated = parse_qbo_datetime((payload.get("MetaData") or {}).get("LastUpdatedTime"))
	stored = (getattr(mapping, "sync_token", None), getattr(mapping, "last_qbo_updated_at", None))
	if _cursor_order(token, updated, *stored) == -1:
		return {}
	return _payload_cursor(payload)


def _stamp_cursor(mapping, payload: dict):
	"""Set a mapping document's cursor from a payload, never backwards. The ``save_*``
	helpers used to assign both columns from whatever payload they were handed, so a
	replayed older payload could wind a mapping's cursor back."""
	token = payload.get("SyncToken")
	updated = parse_qbo_datetime((payload.get("MetaData") or {}).get("LastUpdatedTime"))
	stored = (getattr(mapping, "sync_token", None), getattr(mapping, "last_qbo_updated_at", None))
	if _cursor_order(token, updated, *stored) == -1:
		return
	mapping.sync_token = token
	mapping.last_qbo_updated_at = updated


#: Field types whose stored value is a rounded number, and the System Settings default
#: each falls back to when the field names no precision of its own.
_NUMBER_FIELDTYPES = {"Currency": 0, "Float": 1, "Percent": 1}


def number_precisions(doctype) -> dict:
	"""``{fieldname: decimals}`` for the Currency / Float / Percent fields of a DocType,
	and ``{table fieldname: {...}}`` for the same fields of each child table. Empty when
	the meta cannot be read, in which case every number is compared exactly."""
	try:
		fields = list(frappe.get_meta(doctype).fields or [])
	except Exception:
		return {}
	defaults = _erpnext_item_precisions()
	precisions = {}
	for field in fields:
		fieldname, fieldtype = getattr(field, "fieldname", None), getattr(field, "fieldtype", None)
		if not fieldname:
			continue
		if fieldtype in _NUMBER_FIELDTYPES:
			precisions[fieldname] = cint(getattr(field, "precision", None)) or defaults[_NUMBER_FIELDTYPES[fieldtype]]
		elif fieldtype in ("Table", "Table MultiSelect") and getattr(field, "options", None):
			child = number_precisions(field.options)
			if child:
				precisions[fieldname] = child
	return precisions


def _is_blank(value) -> bool:
	"""None, an empty string, an empty table, False and a numeric zero all mean "nothing here"."""
	if value is None or value is False or value == "" or value == []:
		return True
	return isinstance(value, (int, float)) and value == 0


def _same_for_review(current, incoming, precision=None) -> bool:
	"""True when ``incoming`` is not worth a person's attention against ``current``.

	Looser than ``_values_equal`` on purpose. That one answered "would a save store
	something different?" and erred toward saving; this one answers "would an accountant
	call these different?" and a wrong yes costs a person a review. So, beyond what
	``_values_equal`` already forgives (date objects, ``1`` vs ``1.0``): blank is blank
	whatever its type, and two strings are compared the way ERPNext would have stored them
	(``_review_text``: markup and edge whitespace gone, a web address with or without its
	scheme).

	**Numbers are compared at the precision the field stores, and exactly when that is not
	known.** ``precision`` is the field's decimals (``number_precisions``): a Currency
	field that keeps 2 decimals holds 12.35 for a mapped 12.3456, and the two are the same
	value. There is no blanket tolerance. The first version called any two numbers of 1
	or more within half a cent equal, whatever the field: an exchange rate moving from 1.32
	to 1.3245 read as unchanged, and so did a four-decimal unit price.
	"""
	if isinstance(current, list) or isinstance(incoming, list):
		return False
	if _is_blank(current) and _is_blank(incoming):
		return True
	if isinstance(current, str) and isinstance(incoming, str):
		return current.strip() == incoming.strip() or _review_text(current) == _review_text(incoming)
	if _values_equal(current, incoming):
		return True
	if isinstance(current, bool) or isinstance(incoming, bool):
		return False
	if isinstance(precision, int) and (isinstance(current, (int, float)) or isinstance(incoming, (int, float))):
		try:
			return flt(float(current), precision) == flt(float(incoming), precision)
		except (TypeError, ValueError):
			return False
	return False


def _review_text(value: str) -> str:
	"""A string as ERPNext's own clean-up would leave it, for comparison only.

	What ERPNext does to text between the mapper and the column: an Item description
	loses its markup, a Data field its edge whitespace, a website gains the scheme it was
	saved without (``_heal_invalid_urls``). Without this every QuickBooks edit to a
	customer with a bare-domain website would raise "www.example.com against
	https://www.example.com" for a person to dismiss.
	"""
	text = " ".join(_REVIEW_TAG.sub(" ", value).split())
	if _REVIEW_SCHEME.match(text) or text.lower().startswith("www."):
		text = _REVIEW_SCHEME.sub("", text).rstrip("/").lower()
	return text


def _same_qbo_value(reference, incoming, precision=None) -> bool:
	"""True when QuickBooks still says what it said before (``reference``).

	``reference`` was read back from JSON, so ``incoming`` is put through the same round
	trip before the two are compared; child-table rows are compared whole and exactly (a
	table that differs here is still held against the record cell by cell).
	"""
	normalised = json_loads(json_dumps(incoming))
	if isinstance(reference, list) or isinstance(normalised, list):
		return _rows_qbo_said(reference) == _rows_qbo_said(normalised)
	return _same_for_review(reference, normalised, precision if isinstance(precision, int) else None)


def _rows_qbo_said(rows):
	"""Child-table rows without the build-only keys (``BUILD_ONLY_ROW_FIELDS``). A snapshot
	stored before v1.800.0 has no ``price_list_rate`` on its lines and the mapper now
	sends one; that is not QuickBooks changing the table."""
	if not isinstance(rows, list):
		return rows
	return [
		{key: value for key, value in row.items() if key not in BUILD_ONLY_ROW_FIELDS} if isinstance(row, dict) else row
		for row in rows
	]


def _table_differences(current_rows, incoming_rows: list, precisions=None, unresolved=False) -> list[dict]:
	"""Row-by-row differences between a record's child table and the rows QBO maps to.

	Rows are paired by position, the order the importer wrote them in. Only the keys the
	mapper supplies are compared, so the columns ERPNext computes for itself never count;
	nor do the build-only keys (``BUILD_ONLY_ROW_FIELDS``), which are not QuickBooks data.
	A live row is a child Document on a site and a plain namespace in the bench-free
	suite; both are read by attribute name. ``precisions`` is the child DocType's number
	precisions. A None cell is "QuickBooks says nothing" and skipped -- unless
	``unresolved`` (the payload failed the preflight), when a None beside a value the
	record holds is an account or item that did not resolve, and is a difference.
	"""
	current_rows = list(current_rows) if isinstance(current_rows, (list, tuple)) else []
	precisions = precisions if isinstance(precisions, dict) else {}
	differences = []
	for index, incoming in enumerate(incoming_rows):
		if index >= len(current_rows):
			differences.append({"row": index + 1, "only_in": "qbo"})
			continue
		if not isinstance(incoming, dict):
			continue
		current = current_rows[index]
		fields = {}
		for key, value in incoming.items():
			if isinstance(value, (list, dict)) or key in BUILD_ONLY_ROW_FIELDS:
				continue
			held = current.get(key) if isinstance(current, dict) else getattr(current, key, None)
			if value is None:
				if unresolved and not _is_blank(held):
					fields[key] = {"erpnext": held, "qbo": None}
				continue
			if not _same_for_review(held, value, precisions.get(key)):
				fields[key] = {"erpnext": held, "qbo": value}
		if fields:
			differences.append({"row": index + 1, "fields": fields})
	for index in range(len(incoming_rows), len(current_rows)):
		differences.append({"row": index + 1, "only_in": "erpnext"})
	return differences


def _owned_baseline(mapping) -> dict | None:
	"""The mapping's snapshot of what the last sync stored, or None when ``owned_fields``
	is a parking note (``issues`` / ``candidates``) rather than a snapshot."""
	owned = json_loads(getattr(mapping, "owned_fields", None), default={}) or {}
	if not isinstance(owned, dict) or "issues" in owned or "candidates" in owned:
		return None
	return owned


def _settled_values(mapping) -> dict:
	"""The QuickBooks value last settled for each field of this mapping: applied to the
	record (by the import, or by a person's *Use QuickBooks values* / *Refresh draft*),
	declined with *Keep ERPNext*, or seen to agree with the record on a later pass."""
	settled = json_loads(getattr(mapping, "settled_qbo_values", None), default={}) or {}
	return settled if isinstance(settled, dict) else {}


def _settled_from(erpnext_doctype: str, values: dict) -> dict:
	"""The scalar part of ``values`` worth remembering as settled. Child tables are left
	out: ``owned_fields`` already keeps them exactly as mapped, and is read as the fallback."""
	return {
		fieldname: value
		for fieldname, value in _without_erpnext_owned_party_fields(erpnext_doctype, values).items()
		if value is not None and not isinstance(value, list) and fieldname not in BUILD_ONLY_FIELDS
	}


def _reference(fieldname: str, settled: dict, baseline: dict):
	"""The last thing QuickBooks is known to have said for a field, or ``_NO_REFERENCE``:
	the settled value, else what the last sync stored."""
	if fieldname in settled:
		return settled[fieldname]
	return baseline.get(fieldname, _NO_REFERENCE)


def _linked_differences(doc, values: dict, mapping, *, unresolved=False) -> dict:
	"""``{"fields": {...}, "tables": {...}}``: where the record and the payload disagree.

	**A field with a reference is a difference only when QuickBooks changed it.** The flag
	is called "QuickBooks changed", and a field where QuickBooks still says what it said
	before is not that, however far ERPNext has moved: an accountant's edit to a draft, a
	customer renamed here, a description tidied up. So each field is first held against its
	*reference* (``_reference``): the settled value in ``settled_qbo_values``, else what
	the last sync stored in ``owned_fields``. Same as the reference: skipped. That is also
	what makes one *Keep ERPNext* final for a standing difference, and what keeps ERPNext's
	own clean-up of a value from reading as a change.

	**A field with no reference is compared with the record directly**, and so flags on
	the first pass that looks at it, whichever side changed. That is every field of a
	record the import linked to (not created) that differed on the day of the link and was
	therefore never written. The entry carries ``no_baseline`` so the page can say "never
	synced before" and leave it unticked: QuickBooks may not have changed it at all.

	**A mapped None is QuickBooks saying nothing.** With no reference, or a blank one,
	there never was a value and it is skipped, as the update path always skipped it. Where
	the reference held a value, QuickBooks cleared the field (a payment term removed, a
	reference that no longer resolves): flagged with ``cleared`` if the record still holds
	something.

	**Unless the payload failed the preflight** (``unresolved``). Then a None may be a
	value QuickBooks does hold and ERPNext could not resolve -- a new ledger or term that
	is not imported yet -- and reading it as "nothing" lets a real change through with the
	cursor advanced. So with issues a None is flagged ``unresolved`` wherever the record
	holds a value and the field has no reference, or the reference held a value; a None
	cell in a child table likewise, beside a value the record holds. A field whose
	reference is already blank is still skipped: that None has been seen and answered.

	``BUILD_ONLY_FIELDS`` are skipped: they tell ERPNext how to build a document and say
	nothing about what QuickBooks holds.

	Each field entry carries ``erpnext_edited`` when the record no longer holds what the
	last sync stored, i.e. both sides moved. That is what the pre-v1.800.0 code called a
	conflict; here it is a note for the reviewer, and nothing branches on it.
	"""
	settled = _settled_values(mapping)
	baseline = _owned_baseline(mapping) or {}
	precisions = number_precisions(getattr(doc, "doctype", None))
	fields, tables = {}, {}
	for fieldname, incoming in values.items():
		if fieldname in BUILD_ONLY_FIELDS:
			continue
		reference = _reference(fieldname, settled, baseline)
		current = doc.get(fieldname)
		precision = precisions.get(fieldname)
		if incoming is None:
			if isinstance(reference, list):
				continue
			if reference is _NO_REFERENCE:
				if not unresolved or _is_blank(current):
					continue
				entry = {"erpnext": current, "qbo": None, "unresolved": True}
			elif _is_blank(reference):
				continue
			elif unresolved:
				entry = {"erpnext": current, "qbo": None, "unresolved": True}
			elif _is_blank(current):
				continue
			else:
				entry = {"erpnext": current, "qbo": None, "cleared": True}
		elif reference is not _NO_REFERENCE and _same_qbo_value(reference, incoming, precision):
			continue
		elif isinstance(incoming, list):
			rows = _table_differences(current, incoming, precision, unresolved)
			if rows:
				tables[fieldname] = {
					"erpnext_rows": len(current) if isinstance(current, (list, tuple)) else 0,
					"qbo_rows": len(incoming),
					"rows": rows[:TABLE_DIFF_ROW_CAP],
					"more_rows": max(0, len(rows) - TABLE_DIFF_ROW_CAP),
					"qbo": incoming,
				}
				if reference is _NO_REFERENCE:
					tables[fieldname]["no_baseline"] = True
			continue
		elif _same_for_review(current, incoming, precision):
			continue
		else:
			entry = {"erpnext": current, "qbo": incoming}
		if reference is _NO_REFERENCE:
			entry["no_baseline"] = True
		if fieldname in baseline and not _same_for_review(current, baseline[fieldname], precision):
			entry["erpnext_edited"] = True
		fields[fieldname] = entry
	return {"fields": fields, "tables": tables}


def _settle_unflagged(mapping, erpnext_doctype: str, values: dict, flagged=()) -> dict | None:
	"""``settled_qbo_values`` after a pass, or None when the pass changes nothing in it.

	Every mapped field that was looked at and not flagged is settled at what QuickBooks
	says now. Without this the reference stayed at an old value while the cursor moved on,
	and a real change was lost: ERPNext is edited from Commercial to Partnership,
	QuickBooks moves to Partnership too (they agree, the cursor advances), QuickBooks then
	moves back to Commercial -- which equalled the stale reference, so it read as "QuickBooks
	did not change it" and was never flagged. A field QuickBooks cleared is settled at
	None for the same reason. Flagged fields are left for the reviewer's answer.
	"""
	settled = _settled_values(mapping)
	baseline = _owned_baseline(mapping) or {}
	precisions = number_precisions(erpnext_doctype)
	flagged = set(flagged)
	changed = False
	for fieldname, incoming in _without_erpnext_owned_party_fields(erpnext_doctype, values).items():
		if fieldname in flagged or fieldname in BUILD_ONLY_FIELDS:
			continue
		reference = _reference(fieldname, settled, baseline)
		if incoming is None:
			if reference is _NO_REFERENCE or _is_blank(reference):
				continue
			settled[fieldname] = None
		elif reference is not _NO_REFERENCE and _same_qbo_value(reference, incoming, precisions.get(fieldname)):
			continue
		else:
			settled[fieldname] = json_loads(json_dumps(incoming))
		changed = True
	return settled if changed else None


def _advance_mapping_cursor(mapping, payload: dict, erpnext_doctype: str, values: dict, doc, *, settled=None):
	"""QuickBooks moved and nothing it changed differs from the record: record that, on
	the mapping only.

	``frappe.db.set_value``, never ``save_mapping``: the cursor moves, each field's
	reference moves to what QuickBooks now says (``settled``, from ``_settle_unflagged``),
	and a flag that no longer holds is cleared, while ``owned_fields`` stays exactly as it
	was. The one exception is a row whose ``owned_fields`` is a parking note from an
	earlier failure: the record now agrees with QuickBooks, so the note is out of date and
	a real snapshot replaces it. Never called while QuickBooks' data fails the preflight
	(such a row keeps its parked status), and the cursor only ever moves forward
	(``_forward_cursor``): a payload older than the stored cursor writes no token.
	"""
	updates = dict(_forward_cursor(mapping, payload), last_synced_at=now_datetime(), deleted=0)
	if settled is not None:
		updates["settled_qbo_values"] = json_dumps(settled)
	if getattr(mapping, "conflict_status", None) in (QBO_CHANGED, LEGACY_CONFLICT, "Pending Review"):
		updates["conflict_status"] = "Clean"
	if getattr(mapping, "qbo_changes", None):
		updates["qbo_changes"] = None
	if getattr(mapping, "match_status", None) == "Pending Review":
		updates["match_status"] = "Auto Matched"
	if _owned_baseline(mapping) is None:
		updates["owned_fields"] = json_dumps(_owned_snapshot(erpnext_doctype, doc.name, values))
	frappe.db.set_value(MAPPING_DOCTYPE, mapping.name, updates, update_modified=False)


def _after_write_fields(note: dict) -> list:
	"""The fields a note marked ``after_write`` says a person's write left differing. A
	note written by v1.800.0 lists none, and every field it holds is one of them."""
	named = note.get("after_write_fields")
	if isinstance(named, list):
		return [str(fieldname) for fieldname in named]
	return sorted(note.get("fields") or {}) + sorted(note.get("tables") or {})


def _rejudge_what_a_write_left(mapping, doc, values: dict, changes: dict, *, unresolved=False):
	"""Hold the fields a person's write left differing to that write's own check, in place
	in ``changes``. Returns ``(action, fields still open)``, or None when the mapping
	carries no such note or every field of it has come right.

	*Refresh draft* and *Use QuickBooks values* flag the mapping themselves when the saved
	record still differs (``_still_flagged_updates``), and mark the note ``after_write``.
	Until v1.801.2 the next sync that looked at the row rewrote that note as an ordinary
	"QuickBooks changed" one. The page then said QuickBooks had changed a record that a
	person had just rebuilt from QuickBooks, and "nothing was written". Worse, the sync
	judged those fields by its own rules, which are not the write's:

	* It counts a line ``amount`` that is one cent off through rounding, which the write
	  had passed (``_without_recomputed_amounts``). A draft a person then corrected by hand
	  stayed flagged for the cent.
	* It skips a field QuickBooks says nothing about once the field has no reference. A
	  clear that did not take has exactly that shape, so the next pass found nothing and
	  cleared the flag while the record still held the value.

	So each field the note names is judged as ``_differences_after_write`` judged it: the
	record against what QuickBooks says now, a table without its recomputed amounts, a
	clear still open while the record holds a value. A field that has come right drops
	out, here and from the mark. ``no_baseline`` is removed from the ones that remain:
	"never synced before" is not what happened to them.

	The mark goes only when the difference does: a person's *Keep ERPNext*, a write that
	comes back clean, or a pass that finds every one of these fields agreeing (someone
	corrected the record, or QuickBooks moved to what ERPNext holds).
	"""
	if getattr(mapping, "conflict_status", None) != QBO_CHANGED:
		return None
	note = stored_changes(mapping)
	action = note.get("after_write")
	if not action:
		return None
	precisions = number_precisions(getattr(doc, "doctype", None))
	still_open = []
	for fieldname in _after_write_fields(note):
		if fieldname in changes["tables"]:
			_drop_recomputed_amounts(changes["tables"], fieldname, doc, precisions, unresolved=unresolved)
		elif fieldname not in changes["fields"] and values.get(fieldname) is None:
			held = doc.get(fieldname)
			if (note["fields"].get(fieldname) or {}).get("cleared") and not _is_blank(held):
				changes["fields"][fieldname] = {"erpnext": held, "qbo": None, "cleared": True}
		entry = changes["fields"].get(fieldname) or changes["tables"].get(fieldname)
		if not entry:
			continue
		entry.pop("no_baseline", None)
		still_open.append(fieldname)
	return (action, still_open) if still_open else None


def _flag_qbo_changed(
	mapping, payload: dict, changes: dict, issues: list, *, settled=None, write_left=None
) -> bool:
	"""Flag a mapping ``QuickBooks Changed`` and store what QuickBooks now says.

	Writes ``conflict_status`` and ``qbo_changes`` with ``frappe.db.set_value`` -- not
	``save_mapping``, which would rewrite ``owned_fields`` -- and leaves the cursor where
	it was, so the flag is re-derived from any replay of the payload. A replay that finds
	the same differences writes nothing (returns False), so an hourly poll of an unreviewed
	row does not churn it. The payload's own SyncToken is stored in the note: *Keep
	ERPNext* advances the cursor to exactly what the reviewer was shown. ``settled``
	carries the new reference of the fields that were *not* flagged in this pass.

	``write_left`` is ``_rejudge_what_a_write_left``'s answer: the note keeps
	``after_write`` and names the fields of that write that are still open. An ordinary
	pass over a row a write left flagged therefore builds the note it already has, and
	writes nothing.
	"""
	record = {
		"sync_token": payload.get("SyncToken"),
		"last_updated": (payload.get("MetaData") or {}).get("LastUpdatedTime"),
		"fields": changes["fields"],
		"tables": changes["tables"],
		"issues": list(issues or []),
	}
	if write_left:
		record["after_write"], record["after_write_fields"] = write_left
	record = json_loads(json_dumps(record))
	stored = stored_changes(mapping)
	stored.pop("detected_at", None)
	same_note = getattr(mapping, "conflict_status", None) == QBO_CHANGED and stored == record
	if same_note and settled is None:
		return False
	updates = {}
	if not same_note:
		record["detected_at"] = str(now_datetime() or "")
		updates.update({"conflict_status": QBO_CHANGED, "qbo_changes": json_dumps(record)})
	if settled is not None:
		updates["settled_qbo_values"] = json_dumps(settled)
	if cint(getattr(mapping, "deleted", 0)):
		updates["deleted"] = 0
	frappe.db.set_value(MAPPING_DOCTYPE, mapping.name, updates)
	return True


def stored_changes(mapping) -> dict:
	"""The ``qbo_changes`` note of a mapping as a dict with every key present."""
	note = json_loads(getattr(mapping, "qbo_changes", None), default={}) or {}
	if not isinstance(note, dict):
		note = {}
	fields = note.get("fields") if isinstance(note.get("fields"), dict) else {}
	tables = note.get("tables") if isinstance(note.get("tables"), dict) else {}
	issues = note.get("issues") if isinstance(note.get("issues"), list) else []
	return dict(note, fields=fields, tables=tables, issues=issues)


def _linked_docstatus(mapping) -> int | None:
	"""The linked record's docstatus, or None when there is no such record."""
	doctype, name = getattr(mapping, "erpnext_doctype", None), getattr(mapping, "erpnext_name", None)
	if not doctype or not name:
		return None
	value = frappe.db.get_value(doctype, name, "docstatus")
	return None if value is None else cint(value)


def _linked_doc_for_review(mapping):
	"""The linked record, loaded for a person's write -- refused unless it is a draft or
	a master. The submitted-document guard, on the review side: a posted document is
	never updated in place, whoever asks."""
	doctype, name = mapping.erpnext_doctype, mapping.erpnext_name
	if not doctype or not name or not frappe.db.exists(doctype, name):
		frappe.throw(f"{doctype or 'The record'} {name or ''} no longer exists; link the QuickBooks record again.")
	doc = frappe.get_doc(doctype, name)
	docstatus = cint(doc.get("docstatus") or 0)
	if docstatus == 1:
		frappe.throw(
			f"{doctype} {name} is submitted. A posted document cannot be updated in place: amend or "
			f"cancel it in ERPNext, then choose Keep ERPNext here."
		)
	if docstatus == 2:
		frappe.throw(f"{doctype} {name} is cancelled and cannot be updated. Choose Keep ERPNext.")
	return doc


def _save_reviewed_record(doc):
	"""Save a record a person chose to update from QuickBooks. A refusal is raised to them.

	Unlike ``_save_or_manual_review`` this never turns a ValidationError into a parked
	mapping: the person is at the screen, the caller's savepoint undoes the attempt, and
	the flag stays as it was. ``ignore_links`` and the URL healing are the update path's
	own allowances for data the sync never set (a stale Link elsewhere on the record, a
	website saved without a scheme).
	"""
	_heal_invalid_urls(doc)
	doc.flags.ignore_links = True
	doc.save(ignore_permissions=True)


def _differences_after_write(erpnext_doctype: str, erpnext_name: str, values: dict, clears=()) -> dict:
	"""``{"fields": {...}, "tables": {...}}``: where the record, **read back after a
	person's write**, still disagrees with the QuickBooks values that write was given.

	*Refresh draft* and *Use QuickBooks values* both used to trust their own save: set the
	values, save, mark the mapping Clean. But a save is not a copy. ERPNext's controllers
	run between the two, and the one case found so far (``_priced_line``) put a list price
	back on eight lines QuickBooks had at 0 while the page reported the draft rebuilt. So
	the record is loaded again and held against ``values`` directly, field by field and
	row by row, with the comparison the flag itself uses (``_linked_differences`` with no
	reference, so nothing is skipped as "QuickBooks did not change it"). ``clears`` are the
	fields the write blanked; one still holding a value is a difference too.

	Left out: the build-only keys, and the fields ERPNext composes for itself on every
	save (``REWRITTEN_ON_SAVE``). A None in ``values`` is QuickBooks saying nothing and was
	not written, so it is not checked.

	**A line's ``amount`` is not held against it when its ``qty`` and ``rate`` both took
	and the two amounts are within a cent** (``_without_recomputed_amounts``, one rule for
	every DocType). ERPNext does not store the amount it is given; it computes
	``qty * rate`` from the rate as the field rounds it (``_sales_items``). QuickBooks keeps
	unit prices to more decimals than a Currency field does, so 3 at 33.33333 is 100.00
	there and 99.99 here. Counting that cent would leave such a draft flagged after every
	rebuild, with nothing a rebuild could do about it. Further out than a cent, or where
	the quantity or the rate did not take, the amount is reported.
	"""
	saved = frappe.get_doc(erpnext_doctype, erpnext_name)
	rewritten = REWRITTEN_ON_SAVE.get(erpnext_doctype, ())
	written = {fieldname: value for fieldname, value in values.items() if fieldname not in rewritten}
	remaining = _linked_differences(saved, written, None)
	for fieldname in clears:
		held = saved.get(fieldname)
		if not _is_blank(held):
			remaining["fields"][fieldname] = {"erpnext": held, "qbo": None, "cleared": True}
	precisions = number_precisions(erpnext_doctype)
	for fieldname in list(remaining["tables"]):
		_drop_recomputed_amounts(remaining["tables"], fieldname, saved, precisions)
	for group in ("fields", "tables"):
		for entry in remaining[group].values():
			entry.pop("no_baseline", None)
	return remaining


def _drop_recomputed_amounts(tables: dict, fieldname: str, doc, precisions: dict, *, unresolved=False):
	"""Re-list one flagged table's differing rows without the amounts ERPNext recomputed
	(``_without_recomputed_amounts``), in place; the table leaves ``tables`` when no row is
	left. Works from every differing row, not the capped list a note stores: a long draft
	can have more rounding cents than the cap, and they must not hide behind ``more_rows``.
	"""
	entry = tables[fieldname]
	incoming = entry.get("qbo") or []
	row_precisions = precisions.get(fieldname) if isinstance(precisions, dict) else None
	rows = _without_recomputed_amounts(
		_table_differences(doc.get(fieldname), incoming, row_precisions, unresolved), incoming, row_precisions
	)
	if not rows:
		del tables[fieldname]
		return
	entry["rows"] = rows[:TABLE_DIFF_ROW_CAP]
	entry["more_rows"] = max(0, len(rows) - TABLE_DIFF_ROW_CAP)


def _without_recomputed_amounts(differences: list, incoming_rows: list, precisions=None) -> list:
	"""Row differences minus a line ``amount`` that ERPNext recomputed to within a cent of
	QuickBooks'. **One rule for every DocType the importer writes**: it reads the row, not
	the DocType, so a Quotation and a Purchase Order line get what a Sales Invoice and a
	Purchase Invoice line get.

	**What is tolerated, and how much.** Only the ``amount`` cell, only on a row the mapper
	gave a ``qty`` and a ``rate``, only when both of those agree with the record, and only
	when the two amounts are no more than one unit of the last decimal the ``amount``
	field stores apart (``RECOMPUTED_AMOUNT_UNITS``; one cent at two decimals, and two
	decimals when the field's precision cannot be read). ERPNext never stores the amount
	it is given: ``calculate_item_values`` writes ``flt(rate * qty)`` from the rate and
	quantity as their fields round them. QuickBooks multiplies the unrounded pair. 3 at
	33.33333 is 100.00 there and 99.99 here, and no write can change that.

	**Why one cent and no more.** It is the allowance the Sales Invoice preflight gives a
	line (``_sales_rounding_tolerance``). Until v1.801.2 the amount was dropped at any
	distance, on the ground that the preflight had already refused a total further out
	than rounding explains. That holds for a Sales Invoice (``_sales_invoice_shortfall``)
	and a Purchase Invoice (``_purchase_invoice_imbalance``). A Quotation and a Purchase
	Order have no such preflight, so nothing bounded what was passed over: a quantity of
	0.6666999, stored as 0.667, moves a line by dollars and the rebuild still read Clean.
	The bound now lives here, where every DocType meets it. A line that rounding moves by
	more than a cent stays flagged after a write, and a person's *Keep ERPNext* is the
	answer to it. **The cent does not grow with the quantity**, on purpose: a unit price
	rounded by 0.0027 across 100 units is 27 cents out, and that line stays flagged.

	**Why a changed rate is never hidden by it.** ``rate`` and ``qty`` get no tolerance at
	all: each is compared at the precision its own field stores (``_same_for_review``),
	and if either differs the row is left exactly as it was found, amount included. The
	cent is granted to a column ERPNext computes, never to one QuickBooks states. That is
	the opposite of the blanket half-cent on every number that the second review of #1437
	removed, under which an exchange rate moving from 1.32 to 1.3245 read as unchanged.
	"""
	precisions = precisions if isinstance(precisions, dict) else {}
	decimals = precisions.get("amount")
	if not isinstance(decimals, int):
		decimals = _erpnext_item_precisions()[0]
	kept = []
	for difference in differences:
		fields = difference.get("fields")
		index = cint(difference.get("row")) - 1
		incoming = incoming_rows[index] if 0 <= index < len(incoming_rows) else None
		if (
			isinstance(fields, dict)
			and "amount" in fields
			and isinstance(incoming, dict)
			and incoming.get("qty") is not None
			and incoming.get("rate") is not None
			and "qty" not in fields
			and "rate" not in fields
			and _within_recomputed_amount(fields["amount"], decimals)
		):
			fields = {key: value for key, value in fields.items() if key != "amount"}
			if not fields:
				continue
			difference = dict(difference, fields=fields)
		kept.append(difference)
	return kept


def _within_recomputed_amount(cell, decimals: int) -> bool:
	"""True when a differing ``amount`` cell is within ``RECOMPUTED_AMOUNT_UNITS`` of the
	field's last stored decimal. Anything that is not two numbers is not."""
	if not isinstance(cell, dict):
		return False
	try:
		gap = abs(float(cell.get("erpnext")) - float(cell.get("qbo")))
	except (TypeError, ValueError):
		return False
	return flt(gap, decimals) <= flt(RECOMPUTED_AMOUNT_UNITS * 10**-decimals, decimals)


def _still_differs(remaining: dict) -> list:
	"""The field names of a ``_differences_after_write`` result, scalars then tables."""
	return sorted(remaining["fields"]) + sorted(remaining["tables"])


def _still_flagged_updates(mapping, shown: dict, remaining: dict, action: str) -> dict:
	"""Mapping columns for a write that did not bring the record into line: the row stays
	(or becomes) ``QuickBooks Changed``, and its note is what still differs.

	**Never Clean on a record that disagrees with what QuickBooks said.** The note keeps
	the token of the payload the write was built from (``shown``) and carries
	``after_write`` (``"refresh"`` or ``"use"``), which is how the page says "rebuilt, but
	still differs" instead of "QuickBooks changed this record", and ``after_write_fields``,
	the fields the write left. A later sync keeps both while any of those fields still
	differs (``_rejudge_what_a_write_left``).

	Each field that still differs also loses its reference -- it is dropped from
	``owned_fields`` and from ``settled_qbo_values`` -- because a reference that says
	"QuickBooks said X, and that was dealt with" is exactly what would let the next sync
	clear the flag while the record still holds something else. With no reference the
	field is compared with the record on every pass that looks, until the two agree or a
	person chooses *Keep ERPNext*.
	"""
	still = set(_still_differs(remaining))
	note = {
		"sync_token": shown.get("sync_token"),
		"last_updated": shown.get("last_updated"),
		"fields": remaining["fields"],
		"tables": remaining["tables"],
		"issues": [],
		"after_write": action,
		"after_write_fields": sorted(still),
		"detected_at": str(now_datetime() or ""),
	}
	updates = {"conflict_status": QBO_CHANGED, "qbo_changes": json_dumps(note)}
	owned = _owned_baseline(mapping)
	if owned is not None:
		updates["owned_fields"] = json_dumps({key: value for key, value in owned.items() if key not in still})
	settled = {key: value for key, value in _settled_values(mapping).items() if key not in still}
	updates["settled_qbo_values"] = json_dumps(settled) if settled else None
	return updates


def _resolved_updates(mapping, changes: dict) -> dict:
	"""Mapping columns every resolved flag sets: the flag off, the cursor at what was shown."""
	updates = {"conflict_status": "Clean", "qbo_changes": None}
	shown = {"SyncToken": changes.get("sync_token"), "MetaData": {"LastUpdatedTime": changes.get("last_updated")}}
	updates.update(_forward_cursor(mapping, shown))
	return updates


def _status_before_parking(mapping) -> str:
	"""Best account of how a parked row was linked, for when a person un-parks it. The
	submitted-document guard overwrote ``match_status`` with Pending Review and left
	``match_rule`` alone: none means the import created the record, ``manual`` a person
	linked it, anything else a matcher did."""
	rule = getattr(mapping, "match_rule", None)
	if not rule:
		return "Created"
	return "Manual Matched" if rule == "manual" else "Auto Matched"


def keep_erpnext_values(entity_type: str, qbo_id: str) -> dict:
	"""*Keep ERPNext*: clear the flag and advance the cursor. **Writes nothing to the record.**

	Three kinds of row can be kept:

	* ``QuickBooks Changed``: the declined values are settled in ``settled_qbo_values`` so
	  the same difference is not raised again while QuickBooks still says the same thing,
	  and the cursor moves to the token stored on the flag -- what the reviewer was shown.
	* ``Conflict``, the status the sync wrote before v1.800.0. There is no note, so the
	  newest stored payload is compared with the record here (a read) and what differs is
	  settled the same way.
	* ``Pending Review`` on a **submitted** document, where the submitted-document guard
	  parked it: QuickBooks changed a posted document, which cannot be updated in place.
	  The person has dealt with it in ERPNext (or decided not to); the row is un-parked and
	  the cursor moves to the newest stored payload.

	Mapping row only, by ``frappe.db.set_value``; ``owned_fields`` is untouched.
	"""
	mapping = get_mapping(entity_type, qbo_id)
	if not mapping:
		frappe.throw(f"No mapping exists for {entity_type} {qbo_id}.")
	status = mapping.conflict_status
	if status == QBO_CHANGED:
		changes = stored_changes(mapping)
		settled = _settled_values(mapping)
		for group in ("fields", "tables"):
			for fieldname, entry in changes[group].items():
				settled[fieldname] = (entry or {}).get("qbo")
		updates = _resolved_updates(mapping, changes)
		updates["settled_qbo_values"] = json_dumps(settled) if settled else None
		kept = sorted(changes["fields"]) + sorted(changes["tables"])
	elif status == LEGACY_CONFLICT:
		updates, kept = _keep_from_newest_payload(mapping, entity_type, qbo_id, settle=True)
	elif status == "Pending Review" and _linked_docstatus(mapping) == 1:
		updates, kept = _keep_from_newest_payload(mapping, entity_type, qbo_id, settle=False)
		if mapping.match_status == "Pending Review":
			updates["match_status"] = _status_before_parking(mapping)
	else:
		frappe.throw(
			f"{entity_type} {qbo_id} is not flagged QuickBooks changed (it is {status or 'Clean'}). "
			f"Refresh the page."
		)
	frappe.db.set_value(MAPPING_DOCTYPE, mapping.name, updates, update_modified=False)
	return {
		"mapping": mapping.name,
		"doctype": mapping.erpnext_doctype,
		"name": mapping.erpnext_name,
		"kept": kept,
	}


def _keep_from_newest_payload(mapping, entity_type: str, qbo_id: str, *, settle: bool):
	"""``(updates, kept)`` for a *Keep ERPNext* on a row that carries no ``qbo_changes``
	note: the cursor moves to the newest stored payload, and with ``settle`` whatever that
	payload says differently from the record is settled as declined. Reads the record;
	never writes it."""
	updates = {"conflict_status": "Clean", "qbo_changes": None}
	payload = _raw_payload_dict(entity_type, qbo_id) or {}
	updates.update(_forward_cursor(mapping, payload))
	kept = []
	doctype, name = mapping.erpnext_doctype, mapping.erpnext_name
	if settle and payload and doctype and name and frappe.db.exists(doctype, name):
		settings = frappe.get_single("QuickBooks Online Settings")
		mapped_doctype, values = map_qbo_to_erpnext(entity_type, payload, settings)
		if mapped_doctype == doctype:
			doc = frappe.get_doc(doctype, name)
			_strip_values_erpnext_owns(entity_type, doctype, values, doc)
			changes = _linked_differences(doc, values, mapping)
			kept = sorted(changes["fields"]) + sorted(changes["tables"])
			settled = _settle_unflagged(mapping, doctype, values, flagged=kept) or _settled_values(mapping)
			for group in ("fields", "tables"):
				for fieldname, entry in changes[group].items():
					settled[fieldname] = (entry or {}).get("qbo")
			updates["settled_qbo_values"] = json_dumps(settled) if settled else None
	return updates, kept


def _refuse_fields_the_doctype_lacks(erpnext_doctype: str, fieldnames):
	"""A flag's field names are stored JSON. Before a person's *Use QuickBooks values*
	sets any of them, each must be a real field of the DocType: ``meta.has_field`` knows
	the DocType's own fields and Custom Fields, and not ``name``, ``owner``, ``docstatus``
	or anything else a stored note has no business writing."""
	meta = frappe.get_meta(erpnext_doctype)
	unknown = sorted(fieldname for fieldname in fieldnames if not meta.has_field(fieldname))
	if unknown:
		frappe.throw(f"Not a field of {erpnext_doctype}: {', '.join(unknown)}. Nothing was written.")


def use_qbo_values(entity_type: str, qbo_id: str, fields=None) -> dict:
	"""*Use QuickBooks values*: write the flagged values onto the one linked record.

	Only fields the flag stored, and nothing else on the record: the ones named in
	``fields``, or with no list the ones QuickBooks is known to have changed to a value (a
	field with no baseline, or one QuickBooks cleared, is taken only when it is named).
	Every flagged value -- taken or left -- is remembered as settled.
	A field QuickBooks cleared is blanked when it is chosen. Refused for a submitted or
	cancelled document, for a flag whose QuickBooks data did not validate (``issues``), for
	a field the flag does not hold, and for a name that is not a field of the DocType. What
	ERPNext owns on the record (``_strip_values_erpnext_owns``) is dropped even if a stored
	note names it. This is the old update path's write -- the same guards,
	``apply_values``, the Account fixups -- behind a person's decision instead of a
	scheduler.

	**The write checks its own result** (``_differences_after_write``). A chosen field the
	saved record does not hold as QuickBooks has it is returned in ``still_differs``, is
	not counted as applied or settled, and keeps the row flagged with what remains.
	"""
	mapping = get_mapping(entity_type, qbo_id)
	if not mapping:
		frappe.throw(f"No mapping exists for {entity_type} {qbo_id}.")
	if mapping.conflict_status != QBO_CHANGED:
		frappe.throw(
			f"{entity_type} {qbo_id} is not flagged QuickBooks changed (it is "
			f"{mapping.conflict_status or 'Clean'}). Refresh the page."
		)
	changes = stored_changes(mapping)
	if changes["issues"]:
		frappe.throw(
			"QuickBooks' data for this record does not pass ERPNext's checks: "
			+ "; ".join(str(issue) for issue in changes["issues"])
			+ ". Fix the cause and sync the record again, or choose Keep ERPNext."
		)
	flagged = {fieldname: (entry or {}).get("qbo") for fieldname, entry in changes["fields"].items()}
	flagged.update({fieldname: (entry or {}).get("qbo") for fieldname, entry in changes["tables"].items()})
	cleared = {fieldname for fieldname, entry in changes["fields"].items() if (entry or {}).get("cleared")}
	# An ``unresolved`` entry only exists beside preflight issues, which were refused above.
	if fields is None:
		# No list given: what the page ticks by default. A field with no baseline may not
		# have been changed by QuickBooks at all, and taking a cleared one blanks ERPNext's
		# value, so neither is taken unless it is named.
		chosen = [
			fieldname
			for fieldname in flagged
			if not (changes["fields"].get(fieldname) or changes["tables"].get(fieldname) or {}).get("no_baseline")
			and fieldname not in cleared
		]
	else:
		chosen = [str(fieldname) for fieldname in fields]
		unknown = sorted(set(chosen) - set(flagged))
		if unknown:
			frappe.throw(f"Not flagged on this record: {', '.join(unknown)}. Refresh the page.")
	if not chosen:
		frappe.throw("Tick at least one field to take from QuickBooks, or choose Keep ERPNext.")

	doc = _linked_doc_for_review(mapping)
	erpnext_doctype = mapping.erpnext_doctype
	_refuse_fields_the_doctype_lacks(erpnext_doctype, chosen)
	# One dict through the guards, so a protected field is dropped whether QuickBooks
	# sends a value for it or a clear. ``_CLEAR`` stands in for the None a clear carries.
	values = {
		fieldname: (_CLEAR if fieldname in cleared else flagged[fieldname])
		for fieldname in chosen
		if fieldname in cleared or flagged[fieldname] is not None
	}
	_strip_values_erpnext_owns(entity_type, erpnext_doctype, values, doc)
	if not values:
		frappe.throw(
			"Nothing on this flag can be written to the record: the flagged fields are ERPNext's own. "
			"Choose Keep ERPNext."
		)
	clears = sorted(fieldname for fieldname, value in values.items() if value is _CLEAR)
	values = {fieldname: value for fieldname, value in values.items() if value is not _CLEAR}
	apply_values(doc, values)
	for fieldname in clears:
		doc.set(fieldname, None)
	if _keep_account_as_group(erpnext_doctype, doc):
		values["is_group"] = 1
	if _clear_account_type_for_group_conversion(erpnext_doctype, doc):
		values.pop("account_type", None)
	_save_reviewed_record(doc)

	# The save is checked, not trusted: a value ERPNext did not keep stays flagged.
	remaining = _differences_after_write(erpnext_doctype, doc.name, values, clears)
	still = _still_differs(remaining)
	applied = sorted((set(values) | set(clears)) - set(still))
	owned = _owned_baseline(mapping) or {}
	owned.update(
		_owned_snapshot(
			erpnext_doctype,
			doc.name,
			{name: value for name, value in dict(values, **{name: None for name in clears}).items() if name not in still},
		)
	)
	# Taken or left, each flagged value has now been answered -- except one ERPNext
	# refused to hold, which is still an open question.
	settled = _settled_values(mapping)
	settled.update({fieldname: value for fieldname, value in flagged.items() if fieldname not in still})
	declined = sorted(set(flagged) - set(applied) - set(still))
	updates = _resolved_updates(mapping, changes)
	updates.update(
		{
			"owned_fields": json_dumps(owned),
			"settled_qbo_values": json_dumps(settled),
			"last_synced_at": now_datetime(),
		}
	)
	if mapping.match_status == "Pending Review":
		updates["match_status"] = "Auto Matched"
	if still:
		mapping.owned_fields, mapping.settled_qbo_values = updates["owned_fields"], updates["settled_qbo_values"]
		updates.update(_still_flagged_updates(mapping, changes, remaining, "use"))
	frappe.db.set_value(MAPPING_DOCTYPE, mapping.name, updates, update_modified=False)
	return {
		"mapping": mapping.name,
		"doctype": erpnext_doctype,
		"name": doc.name,
		"applied": applied,
		"kept": declined,
		"still_differs": still,
		"remaining": remaining,
	}


def refresh_linked_draft(entity_type: str, qbo_id: str) -> dict:
	"""*Refresh draft*: rebuild one draft transaction from the newest stored payload.

	For a docstatus 0 transaction only. Maps the newest ``QuickBooks Raw Payload`` again,
	refuses if it does not pass the preflight, applies every mapped value (child tables
	included) and saves, then records a fresh snapshot with ``save_mapping``. It reads no
	QuickBooks API and touches no other record. Works on a draft that is flagged
	``QuickBooks Changed`` and on one an earlier run parked (``Pending Review``) -- until
	v1.800.0 the next import rebuilt those by itself.

	**The rebuild checks its own result.** After the save the draft is read back and held
	against the same mapped values (``_differences_after_write``). If every one of them
	is there the mapping is Clean. If not, the draft stays rebuilt -- the save is not
	undone, most of it is right -- but the mapping is flagged ``QuickBooks Changed`` with
	what still differs, and the result names those fields in ``still_differs``.
	"""
	if entity_type not in TRANSACTION_ENTITIES:
		frappe.throw(f"Refresh draft is for draft transactions. For a {entity_type}, choose Use QuickBooks values.")
	mapping = get_mapping(entity_type, qbo_id)
	if not mapping or not mapping.erpnext_name:
		frappe.throw(f"{entity_type} {qbo_id} is not linked to an ERPNext draft.")
	payload = _raw_payload_dict(entity_type, qbo_id)
	if not payload:
		frappe.throw("No QuickBooks payload is stored for this record. Sync it first.")
	settings = frappe.get_single("QuickBooks Online Settings")
	erpnext_doctype, values = map_qbo_to_erpnext(entity_type, payload, settings)
	if erpnext_doctype != mapping.erpnext_doctype:
		frappe.throw(
			f"{entity_type} {qbo_id} is linked to a {mapping.erpnext_doctype} but QuickBooks' "
			f"data now maps to a {erpnext_doctype}; it cannot be refreshed in place."
		)
	doc = _linked_doc_for_review(mapping)
	issues = validate_mapped_values(
		entity_type, erpnext_doctype, values, include_doc_required=False, payload=payload
	)
	if issues:
		frappe.throw(
			"QuickBooks' data for this transaction does not pass ERPNext's checks: "
			+ "; ".join(str(issue) for issue in issues)
		)
	_strip_values_erpnext_owns(entity_type, erpnext_doctype, values, doc)
	apply_values(doc, values)
	_save_reviewed_record(doc)
	# The save is checked, not trusted (``_differences_after_write``).
	remaining = _differences_after_write(erpnext_doctype, doc.name, values)
	still = _still_differs(remaining)
	extra = {"conflict_status": "Clean"}
	if mapping.match_status == "Pending Review":
		extra["match_status"] = "Auto Matched"
	saved_mapping = save_mapping(entity_type, qbo_id, payload, erpnext_doctype, doc.name, values, **extra)
	if still:
		shown = {
			"sync_token": payload.get("SyncToken"),
			"last_updated": (payload.get("MetaData") or {}).get("LastUpdatedTime"),
		}
		frappe.db.set_value(
			MAPPING_DOCTYPE,
			mapping.name,
			_still_flagged_updates(saved_mapping, shown, remaining, "refresh"),
			update_modified=False,
		)
	return {
		"mapping": mapping.name,
		"doctype": erpnext_doctype,
		"name": doc.name,
		"applied": sorted(
			fieldname
			for fieldname, value in values.items()
			if value is not None and fieldname not in still and fieldname not in BUILD_ONLY_FIELDS
		),
		"still_differs": still,
		"remaining": remaining,
	}


def _owned_snapshot(erpnext_doctype: str, erpnext_name: str, values: dict) -> dict:
	"""Snapshot what ERPNext actually STORED for each mapped scalar field.

	``owned_fields`` is the baseline ``detect_conflicts`` compares against to spot a
	*user's* later edit. Storing the mapper's INPUT values flags a false conflict on
	every field ERPNext normalises or rewrites on save -- ``conversion_rate`` 1 -> 1.0,
	a Payment Entry's auto-generated ``remarks``, an Item ``description`` stripped of
	HTML -- because the stored value never equals the input, so detect_conflicts trips
	on it on every subsequent sync (and then *blocks* that record from receiving QBO
	updates). Reading the value back off the saved record makes the baseline reflect
	what ERPNext kept, so a record only conflicts when the ERPNext value actually moves
	away from it. Child-table (list) values are kept as mapped -- detect_conflicts skips
	them anyway -- and the input values are used unchanged if the record can't be read.

	A party's group / territory (``ERPNEXT_OWNED_PARTY_FIELDS``) is never in the snapshot,
	whichever path wrote it: the mapper only ever supplies a default for those, so they are
	ERPNext's from the moment the record exists and a later edit to one is not a conflict.
	"""
	values = _without_erpnext_owned_party_fields(erpnext_doctype, values)
	if not erpnext_name or not frappe.db.exists(erpnext_doctype, erpnext_name):
		return values
	try:
		doc = frappe.get_doc(erpnext_doctype, erpnext_name)
	except Exception as exc:
		# RQ's one-shot job timeout must reach the run wrapper (see sync.safe_upsert).
		if is_rq_job_timeout(exc):
			raise
		return values
	return {
		fieldname: (value if isinstance(value, list) else doc.get(fieldname))
		for fieldname, value in values.items()
	}


def _without_erpnext_owned_party_fields(erpnext_doctype: str, values: dict) -> dict:
	"""``values`` minus the group / territory fields ERPNext owns on a Supplier / Customer."""
	owned_by_erpnext = ERPNEXT_OWNED_PARTY_FIELDS.get(erpnext_doctype, ())
	if not owned_by_erpnext:
		return values
	return {fieldname: value for fieldname, value in values.items() if fieldname not in owned_by_erpnext}


def save_mapping(
	entity_type: str,
	qbo_id: str,
	payload: dict,
	erpnext_doctype: str,
	erpnext_name: str,
	values: dict,
	**extra,
):
	"""Create or update the ledger row linking a QBO entity to an ERPNext record.

	Records the QBO ``SyncToken`` and ``LastUpdatedTime`` (concurrency/cursor
	metadata), the sync timestamp, and ``owned_fields`` -- the snapshot of the
	QBO-sourced values *as ERPNext stored them* (see ``_owned_snapshot``) used later
	by ``detect_conflicts``. ``**extra`` sets match_status/match_rule/conflict_status
	etc. Upserts by (entity_type, qbo_id).

	Every caller is a moment the record and the payload were just brought into line (a
	create, a first link, a person's link or *Refresh draft*), so a stored ``QuickBooks
	Changed`` note is out of date by definition and is cleared, and ``values`` -- what
	QuickBooks said and the record now reflects -- join ``settled_qbo_values``, the
	reference the next comparison reads. Settled values belong to the record they were
	settled on, and start again when the link moves.
	**The sync's already-linked path never calls this** -- it would rewrite
	``owned_fields`` -- and writes its cursor and its flag with ``frappe.db.set_value``.
	"""
	mapping = get_mapping(entity_type, qbo_id) or frappe.new_doc("QuickBooks Sync Mapping")
	same_record = (getattr(mapping, "erpnext_doctype", None), getattr(mapping, "erpnext_name", None)) == (
		erpnext_doctype,
		erpnext_name,
	)
	settled = _settled_values(mapping) if same_record else {}
	settled.update(_settled_from(erpnext_doctype, values))
	mapping.settled_qbo_values = json_dumps(settled) if settled else None
	mapping.qbo_changes = None
	mapping.qbo_entity_type = entity_type
	mapping.qbo_id = str(qbo_id)
	mapping.erpnext_doctype = erpnext_doctype
	mapping.erpnext_name = erpnext_name
	_stamp_cursor(mapping, payload)
	mapping.last_synced_at = now_datetime()
	mapping.deleted = 0
	mapping.owned_fields = json_dumps(_owned_snapshot(erpnext_doctype, erpnext_name, values))
	for fieldname, value in extra.items():
		setattr(mapping, fieldname, value)
	if mapping.is_new():
		mapping.insert(ignore_permissions=True)
	else:
		mapping.save(ignore_permissions=True)
	return mapping


def save_pending_mapping(entity_type: str, qbo_id: str, payload: dict, erpnext_doctype: str, match: dict):
	"""Persist a "Pending Review" mapping for an ambiguous fuzzy match.

	Stores the competing candidate records (in ``owned_fields``) so a human can
	resolve the link from the dashboard rather than the sync guessing wrong.
	"""
	mapping = get_mapping(entity_type, qbo_id) or frappe.new_doc("QuickBooks Sync Mapping")
	mapping.qbo_entity_type = entity_type
	mapping.qbo_id = str(qbo_id)
	mapping.erpnext_doctype = erpnext_doctype
	_stamp_cursor(mapping, payload)
	mapping.last_synced_at = now_datetime()
	mapping.deleted = 0
	mapping.conflict_status = "Pending Review"
	mapping.match_status = "Pending Review"
	mapping.match_rule = match.get("reason")
	mapping.match_confidence = 50
	mapping.owned_fields = json_dumps({"candidates": match.get("candidates", [])})
	if mapping.is_new():
		mapping.insert(ignore_permissions=True)
	else:
		mapping.save(ignore_permissions=True)
	return mapping


def save_manual_review_mapping(entity_type: str, qbo_id: str, payload: dict, erpnext_doctype: str, issues: list[str]):
	"""Persist a "Pending Review" mapping for a record that failed validation.

	Used when required fields are missing (or a stock-account rule is violated);
	the failing ``issues`` are stored so the record can be triaged instead of
	silently dropped.
	"""
	mapping = get_mapping(entity_type, qbo_id) or frappe.new_doc("QuickBooks Sync Mapping")
	mapping.qbo_entity_type = entity_type
	mapping.qbo_id = str(qbo_id)
	mapping.erpnext_doctype = erpnext_doctype
	_stamp_cursor(mapping, payload)
	mapping.last_synced_at = now_datetime()
	mapping.deleted = 0
	mapping.conflict_status = "Pending Review"
	mapping.match_status = "Pending Review"
	mapping.match_rule = "preflight"
	mapping.match_confidence = 0
	mapping.owned_fields = json_dumps({"issues": issues})
	if mapping.is_new():
		mapping.insert(ignore_permissions=True)
	else:
		mapping.save(ignore_permissions=True)
	return mapping


def validate_mapped_values(
	entity_type: str,
	erpnext_doctype: str,
	values: dict,
	*,
	include_doc_required: bool = True,
	payload: dict | None = None,
) -> list[str]:
	"""Return a list of blocking issues, or empty if the mapped values are insertable.

	Checks required fields (entity-specific plus, when ``include_doc_required``,
	the DocType's own reqd fields), the QBO->ERPNext quirk that journal lines
	posting to Stock accounts can't be booked via a plain Journal Entry, and that
	the mapped document still totals what QuickBooks says it totals. A non-empty
	list routes the record to manual review.

	``payload`` is the source QBO record. It is optional so the field-level checks
	stay callable on their own, but the two totals guards need it: one to compare
	against QuickBooks' own ``TotalAmt``, both to name which QBO lines could not be
	carried across instead of reporting a bare arithmetic difference.
	"""
	issues = []
	for fieldname in sorted(_required_mapped_fields(entity_type, erpnext_doctype, values, include_doc_required)):
		if _is_empty_required_value(values.get(fieldname)):
			issues.append(f"Missing required field: {fieldname}")
	for account in _blocked_stock_accounts(erpnext_doctype, values):
		issues.append(f"Stock account requires a stock transaction: {account}")
	for account in _blocked_party_accounts(erpnext_doctype, values):
		issues.append(f"Journal Entry line requires a Party for Receivable/Payable account: {account}")
	imbalance = _journal_imbalance(erpnext_doctype, values, payload)
	if imbalance:
		issues.append(imbalance)
	shortfall = _purchase_invoice_imbalance(erpnext_doctype, values, payload)
	if shortfall:
		issues.append(shortfall)
	sales_shortfall = _sales_invoice_shortfall(erpnext_doctype, values, payload)
	if sales_shortfall:
		issues.append(sales_shortfall)
	unlinked_project = _blocked_unlinked_project(erpnext_doctype, values, include_doc_required)
	if unlinked_project:
		issues.append(unlinked_project)
	unpromotable_parent = _blocked_unpromotable_parent(erpnext_doctype, values)
	if unpromotable_parent:
		issues.append(unpromotable_parent)
	return issues


def _blocked_unpromotable_parent(erpnext_doctype: str, values: dict) -> str | None:
	"""Issue when this child's parent Account is a posting ledger that must stay one.

	``_ensure_group_parent`` promotes a ledger parent so a child can be written
	under it, and part of promoting is **clearing ``account_type``** — a group
	never posts, so on a clean account the type is informational. On an account
	that has been posted to it is not informational at all: dropping ``Tax`` from
	a sales-tax account is how taxed invoices end up short by exactly the tax.

	ERPNext's ``validate_group_or_ledger`` already refuses the save when the
	account has GL entries, so the destructive write has never landed. But it
	refuses by *throwing*, one 40-frame traceback into the Error Log per sync
	run, for a record no retry can ever fix — QBO 193 ("Sales Tax Payable
	(deleted)", ``Active: false``) has been asking for 25010 to become a group
	since 2026-09-09, and 25010 carries 426 GL entries.

	Catching it here turns that into what it actually is: a record needing a
	human to restructure the chart. It routes to manual review before any write,
	which is the same answer, said once, somewhere an accountant will see it.

	Note the message ERPNext throws reads "cannot be converted to ledger" in
	**both** directions — its GL-entry branch is checked before it looks at which
	way ``is_group`` moved — so the wording is no guide to what was attempted.
	"""
	if erpnext_doctype != "Account":
		return None
	parent_name = values.get("parent_account")
	if not parent_name:
		return None
	is_group = frappe.db.get_value("Account", parent_name, "is_group")
	# Unknown parent, or one that is already a group: nothing would be promoted.
	if is_group is None or int(is_group):
		return None
	# Mirrors Account.check_gle_exists exactly (no is_cancelled filter in v16), so
	# this blocks on the same condition the controller would throw on.
	if frappe.db.get_value("GL Entry", {"account": parent_name}):
		return (
			f"Parent account {parent_name} is a ledger with posted GL entries and cannot be made a "
			"group; move this account under a group parent in the chart of accounts first."
		)
	# The parent is a record the sync has already linked (v1.800.0). Promoting it is a
	# save of a linked record -- is_group set, account_type cleared -- on behalf of a
	# different QuickBooks record, on any path a new sub-account arrives by, the hourly
	# CDC included. A person makes it a group; the child waits.
	linked = other_mapping_linking("Account", parent_name)
	if linked:
		return (
			f"Parent account {parent_name} is a ledger that QuickBooks "
			f"{getattr(linked, 'qbo_entity_type', '')} {getattr(linked, 'qbo_id', '')} is linked to, and the "
			"sync does not change a linked record. Make it a group by hand in the chart of accounts, then "
			"retry this account."
		)
	return None


def _blocked_unlinked_project(erpnext_doctype: str, values: dict, include_doc_required: bool) -> str | None:
	"""Issue when a QBO job would create a Project with no parent Customer resolved.

	Only blocks at create time (``include_doc_required`` True), never at preflight, so a
	job with a ``PRJ-###`` number still links to its existing Project via ``_match_project``
	first -- this is reached only when no match was found. A job's top-level Customer may
	not be imported yet (QBO Customer order isn't guaranteed parent-first), and creating
	the Project unlinked would orphan it and let two customers' same-titled jobs collide.
	Defer to manual review; a later sync, once the parent Customer exists, creates it
	linked. (Net-new jobs WITH a resolved customer still create normally.)
	"""
	if not include_doc_required or erpnext_doctype != "Project":
		return None
	if values.get("customer"):
		return None
	return "QBO job has no resolved parent Customer yet; deferring Project creation to manual review."


def _required_mapped_fields(
	entity_type: str, erpnext_doctype: str, values: dict, include_doc_required: bool = True
) -> set[str]:
	"""Compute the set of field names that must be non-empty for this entity.

	Combines a hardcoded per-entity baseline with the DocType's own required
	fields (when ``include_doc_required``), but only those we can meaningfully
	check pre-insert (see ``_can_validate_required_field``).
	"""
	# Key the baseline on the actual target DocType so an entity that can map to
	# more than one (a Bill becomes a Purchase Invoice when it has item lines, or a
	# Journal Entry when it has only expense-account lines) is checked against the
	# fields its chosen DocType actually needs.
	if erpnext_doctype == "Journal Entry":
		fields = {"company", "accounts"}
	else:
		fields = {
			"Invoice": {"company", "customer", "items"},
			"SalesReceipt": {"company", "customer", "items"},
			"Bill": {"company", "supplier", "items"},
			"Estimate": {"company", "party_name", "items"},
			"PurchaseOrder": {"company", "supplier", "items"},
		}.get(entity_type, set())
	if not include_doc_required:
		return fields
	try:
		meta = frappe.get_meta(erpnext_doctype)
	except Exception:
		return fields
	for df in getattr(meta, "fields", []) or []:
		if not getattr(df, "reqd", 0) or not getattr(df, "fieldname", None):
			continue
		if _can_validate_required_field(df, values):
			fields.add(df.fieldname)
	return fields


def _can_validate_required_field(df, values: dict) -> bool:
	"""Whether a DocType required field is one we can pre-validate.

	True if we mapped it. Otherwise we skip the fields ERPNext fills for us on
	insert, so a record is not parked for manual review over values its
	controller computes anyway:

	  * ``naming_series`` -- assigned by autoname.
	  * ``read_only``     -- computed totals (grand_total, base_*_amount, ...).
	  * ``fetch_from``    -- pulled from a linked doc (e.g. account currency).
	  * has a ``default`` -- ERPNext applies the field default.

	Everything else is checked, but only for data-bearing field types (layout/
	virtual types are ignored).
	"""
	if df.fieldname in values:
		return True
	if df.fieldname == "naming_series":
		return False
	if getattr(df, "read_only", 0):
		return False
	if getattr(df, "fetch_from", None):
		return False
	if getattr(df, "default", None):
		return False
	return getattr(df, "fieldtype", None) in {
		"Attach",
		"Check",
		"Code",
		"Currency",
		"Data",
		"Date",
		"Datetime",
		"Float",
		"Int",
		"Link",
		"Long Text",
		"Percent",
		"Select",
		"Small Text",
		"Table",
		"Text",
		"Time",
	}


def _is_empty_required_value(value):
	"""True for None, empty string, or empty list (e.g. an items/accounts table)."""
	return value in (None, "") or (isinstance(value, list) and not value)


def _blocked_stock_accounts(erpnext_doctype: str, values: dict) -> list[str]:
	"""List Stock accounts referenced by a Journal Entry's lines.

	ERPNext forbids posting to a Stock-type account through a Journal Entry
	(stock value must come from a stock transaction), so any such account is a
	validation blocker. Keyed on the resolved target DocType so it covers every
	entity that maps onto a Journal Entry (native JournalEntry, the cash-movement
	types, and expense-only Bills).
	"""
	if erpnext_doctype != "Journal Entry":
		return []
	accounts = []
	for row in values.get("accounts") or []:
		account = row.get("account")
		if account and frappe.db.get_value("Account", account, "account_type") == "Stock":
			accounts.append(account)
	return accounts


def _blocked_party_accounts(erpnext_doctype: str, values: dict) -> list[str]:
	"""List party-less Receivable/Payable lines on a Journal Entry.

	ERPNext requires a Party (Customer/Supplier) on any Journal Entry line posting
	to a Receivable or Payable account ("Party Type and Party is required for
	Receivable / Payable account ..."). A line that already carries a party_type and
	party (e.g. the A/P leg of an expense-only Bill) is fine; one without -- a QBO
	credit-card account (account_type Payable) credited by a Purchase, or an A/R/A/P
	control account with no party -- can't be booked, so route it to manual review.
	"""
	if erpnext_doctype != "Journal Entry":
		return []
	accounts = []
	for row in values.get("accounts") or []:
		account = row.get("account")
		if not account or (row.get("party_type") and row.get("party")):
			continue
		if frappe.db.get_value("Account", account, "account_type") in ("Receivable", "Payable"):
			accounts.append(account)
	return accounts


def _journal_imbalance(erpnext_doctype: str, values: dict, payload: dict | None = None) -> str | None:
	"""Return an issue string if a Journal Entry's debits and credits don't match.

	Applies to every entity mapped onto a Journal Entry (native JournalEntry, the
	cash-movement types Purchase/Transfer/BillPayment/Deposit/..., and expense-only
	Bills). Routing a lopsided entry to manual review beats failing on insert with
	ERPNext's opaque "Total Debit must equal Total Credit".

	The message names the actual cause, because the two causes need opposite fixes
	and this used to blame the wrong one. An unresolved ``AccountRef`` is fixed by
	importing that account; a skipped item-based line is a mapping limitation
	(``_map_purchase`` and the other JE mappers read only account-based lines --
	an item line's expense account lives on the ERPNext Item, not the QBO line)
	that importing accounts will never fix. The old wording asserted the former for
	every case, which is wrong for all 18 Purchase records parked today: every
	account on them is correctly mapped.
	"""
	if erpnext_doctype != "Journal Entry":
		return None
	rows = values.get("accounts") or []
	if not rows:
		return None
	debit = sum(_to_amount(row.get("debit_in_account_currency")) for row in rows)
	credit = sum(_to_amount(row.get("credit_in_account_currency")) for row in rows)
	if round(debit - credit, 2) == 0:
		return None
	causes = _journal_imbalance_causes(payload, values)
	if not causes:
		causes = [
			"No QuickBooks account on this transaction is unresolved and no line was skipped, "
			"so the mapping does not account for the difference."
		]
	return f"Journal Entry is unbalanced (debit {debit:.2f} vs credit {credit:.2f}). " + " ".join(causes)


def _journal_imbalance_causes(payload: dict | None, values: dict | None = None) -> list[str]:
	"""Explain what a Journal Entry mapping could not carry across from its QBO payload.

	``values`` is the mapped entry. It is needed, not merely convenient: the company
	(for resolving Item Defaults) and the rows already built both live there, and
	without them this can only guess why an item line is missing.
	"""
	if not payload:
		return []
	causes = _item_line_causes(payload, values or {})
	unresolved = _unresolved_account_refs(payload)
	if unresolved:
		causes.append(
			f"{len(unresolved)} QuickBooks account(s) referenced by this transaction are not "
			f"imported into ERPNext: {_format_refs(unresolved)}."
		)
	return causes


def _item_line_causes(payload: dict, values: dict) -> list[str]:
	"""Explain item-based lines that produced no journal row, and say which failed.

	Since ``_map_purchase`` resolves item lines through Item Defaults, "item lines
	are always skipped" stopped being true and this no longer claims it. The three
	remaining outcomes need different fixes, so they read differently:

	  * the QBO item was never imported     -> import the Item
	  * the Item has no expense account     -> set one on the Item (or the Company)
	  * both resolve but no row was built   -> this entity's mapper reads only
	    account-based lines (VendorCredit), which importing nothing will fix

	A line that DID produce a row is not reported at all -- silence here is the
	correct answer for a Purchase whose items now map, and the caller still has a
	catch-all for an imbalance nothing on this list explains.
	"""
	item_lines = [line for line in payload.get("Line") or [] if line.get("ItemBasedExpenseLineDetail")]
	if not item_lines:
		return []
	company = values.get("company")
	mapped_accounts = {row.get("account") for row in values.get("accounts") or []}
	unimported, no_account, not_carried = [], [], []
	for line in item_lines:
		detail = line["ItemBasedExpenseLineDetail"]
		item_ref = detail.get("ItemRef") or {}
		item_code = _linked_name("Item", "Item", item_ref.get("value"))
		if not item_code:
			unimported.append(item_ref)
			continue
		account = _item_expense_account(item_code, company)
		if not account:
			no_account.append(item_code)
		elif account not in mapped_accounts:
			not_carried.append(line)
	causes = []
	if unimported:
		causes.append(
			f"{len(unimported)} item-based line(s) reference QuickBooks items not imported "
			f"into ERPNext: {_format_refs(unimported)}."
		)
	for item_code in no_account:
		causes.append(f'Item "{item_code}" has no default expense account for company {company}.')
	if not_carried:
		total = sum(_to_amount(line.get("Amount")) for line in not_carried)
		causes.append(
			f"{len(not_carried)} item-based line(s) totalling {total:.2f} resolve to an expense "
			"account but were not carried into this entry: this entity's mapper reads only "
			"account-based lines."
		)
	return causes


def _purchase_invoice_imbalance(erpnext_doctype: str, values: dict, payload: dict | None) -> str | None:
	"""Return an issue string if a Purchase Invoice doesn't total the QBO ``TotalAmt``.

	Journal Entries have ``_journal_imbalance``; Purchase Invoices had no equivalent,
	and that gap is precisely what let a mixed-shape Bill import 67.54 short while
	validating, saving and looking like a clean invoice. Compare what was actually
	mapped (item amounts plus Actual charges) against QuickBooks' own stated total,
	and park anything that doesn't reconcile -- naming the lines that could not be
	carried across. No fallback is ever invented to close the gap: a
	wrong-but-plausible invoice that posts is worse than a parked one, because
	nobody looks at it again.

	Skipped when the payload carries no ``TotalAmt``: there is then nothing
	authoritative to reconcile against, and inventing a total would be the same
	mistake in a different place.
	"""
	if erpnext_doctype != "Purchase Invoice" or not payload:
		return None
	if payload.get("TotalAmt") is None:
		return None
	qbo_total = _to_amount(payload.get("TotalAmt"))
	mapped = sum(_to_amount(row.get("amount")) for row in values.get("items") or [])
	mapped += sum(_to_amount(row.get("tax_amount")) for row in values.get("taxes") or [])
	difference = round(qbo_total - mapped, 2)
	if difference == 0:
		return None
	causes = _purchase_invoice_shortfall_causes(payload)
	if not causes:
		causes = [
			"Every QuickBooks line on this bill was carried across, so the mapping does not "
			"account for the difference (the bill may carry tax, a discount or a charge the "
			"importer does not model)."
		]
	return (
		f"Purchase Invoice does not reconcile to QuickBooks (mapped {mapped:.2f} vs "
		f"TotalAmt {qbo_total:.2f}, off by {difference:.2f}). " + " ".join(causes)
	)


def _sales_rounding_tolerance(items) -> float:
	"""How far a Sales Invoice may miss QuickBooks before it is worth parking.

	Not a fudge factor: it is the arithmetic ceiling on unavoidable rounding. ERPNext
	rounds every item row to two decimals, so each row can move the invoice total by up
	to half a cent in either direction, and N rows can drift up to N/2 cents. QuickBooks
	stores unit prices and quantities at more decimals than ERPNext keeps (``UnitPrice``
	2051.9872727, ``Qty`` 0.6666999), so on those invoices the two systems genuinely
	cannot agree to the penny -- there is no mapping that would fix it.

	**One cent per item row, floor two cents.** Deliberately tighter than the drift bound
	so it stays inside "a penny here or there": a 2-line invoice tolerates 2c and still
	parks over the $22.98 differences seen in the data, while a 17-line invoice tolerates
	17c, which is what its rounding can actually produce. Measured over the pre-2026
	backlog this absorbs 19 invoices whose whole discrepancy is sub-10c rounding and
	leaves every difference above $0.10 parked.

	The trade is explicit: a genuine error smaller than a cent per line now imports
	silently. That is accepted because at that size it is indistinguishable from the
	rounding it sits beside, and a guard that cried wolf on 19 penny differences would
	stop being read.
	"""
	return max(0.02, 0.01 * len(items or []))


def _erpnext_item_precisions():
	"""``(rate_precision, qty_precision)`` ERPNext rounds an item row to before multiplying.

	``round_floats_in`` uses the Currency precision for ``rate`` and the Float precision
	for ``qty``. Both come from System Settings; a blank ``currency_precision`` means
	"derive it from the number format", which for every format this app ships against is
	2. The fallbacks are ERPNext's own defaults, so a site that has never touched System
	Settings gets the same answer as one that set them explicitly.
	"""
	try:
		currency = cint(frappe.db.get_single_value("System Settings", "currency_precision"))
		number = cint(frappe.db.get_single_value("System Settings", "float_precision"))
	except Exception:
		currency, number = 0, 0
	return currency or 2, number or 3


def _sales_invoice_shortfall(erpnext_doctype: str, values: dict, payload: dict | None) -> str | None:
	"""Return an issue string if a Sales Invoice doesn't total the QBO ``TotalAmt``.

	The sell-side twin of ``_purchase_invoice_imbalance``, and its ABSENCE is why the two
	largest data-fidelity bugs in this integration survived unnoticed for the whole
	import. The buy side has reconciled against QuickBooks' own total since the mixed-Bill
	fix; the sell side never did, so a Sales Invoice could validate, save and look
	entirely clean while posting a number QuickBooks disagreed with. Both the zero-quantity
	overstatement fixed in v1.244.0 (615 invoices wrong, $2.63M) and the dropped sales tax
	fixed here (424 invoices, $58,162.96) would have been caught on the first import by
	this one comparison. It is worth more than either fix.

	Sums ``qty * rate`` per line, NOT the informational ``amount`` the mapper carries
	across. That is a deliberate divergence from the purchase-side guard: ERPNext
	RECOMPUTES the line amount on save, so that product is what actually reaches
	``base_grand_total`` and therefore the only number whose agreement with QuickBooks
	means anything.

	REPRODUCING IT EXACTLY MATTERS, AND THE ORDER OF OPERATIONS IS THE WHOLE TRICK.
	ERPNext's ``calculate_item_values`` calls ``round_floats_in(item)`` FIRST -- rounding
	``rate`` to currency precision and ``qty`` to float precision -- and only then
	multiplies, with ``flt`` (half-to-even) rather than Python's ``round``. Rounding
	after multiplying, or with the wrong rounding function, produces a number ERPNext
	never posts, and the guard then blesses invoices that are wrong and parks invoices
	that are right. Both failure modes were observed on real payloads: QBO invoice
	I101613 carries ``Qty 0.6666999``, which ERPNext stores as ``0.667`` and posts at
	$54,527.25 against QuickBooks' $54,502.72 -- $24.53 out, and a multiply-then-round
	guard calls it reconciled. Across the cached payloads, 46 invoices reconcile under
	the naive form while ERPNext posts a different total ($723.65 absolute, worst single
	invoice $109.80).

	The cent it now refuses to overlook is a real cent: a QBO ``UnitPrice`` carrying more
	than two decimals (2051.9872727 on I100352) is simply not representable at ERPNext's
	rate precision, so that invoice genuinely cannot post QuickBooks' total. Parking it
	is the honest answer -- the acceptance criterion for this work is
	``base_grand_total == TotalAmt``, and a guard that quietly tolerated the difference
	would be asserting something false.

	Skipped when the payload carries no ``TotalAmt`` -- there is then nothing
	authoritative to reconcile against, and inventing a total would be the same mistake
	in a different place.
	"""
	if erpnext_doctype != "Sales Invoice" or not payload:
		return None
	if payload.get("TotalAmt") is None:
		return None
	qbo_total = flt(payload.get("TotalAmt"), 2)
	rate_precision, qty_precision = _erpnext_item_precisions()
	items = values.get("items") or []
	mapped = sum(
		flt(flt(row.get("rate"), rate_precision) * flt(row.get("qty"), qty_precision), 2)
		for row in items
	)
	mapped += sum(flt(row.get("tax_amount"), 2) for row in values.get("taxes") or [])
	mapped -= flt(values.get("discount_amount"), 2)
	difference = flt(qbo_total - mapped, 2)
	if abs(difference) <= _sales_rounding_tolerance(items):
		return None
	causes = _sales_invoice_shortfall_causes(payload, values)
	if not causes:
		causes = [
			"Every QuickBooks line on this invoice was carried across, so the mapping does "
			"not account for the difference (the invoice may carry a charge the importer "
			"does not model)."
		]
	return (
		f"Sales Invoice does not reconcile to QuickBooks (mapped {mapped:.2f} vs "
		f"TotalAmt {qbo_total:.2f}, off by {difference:.2f}). " + " ".join(causes)
	)


def _sales_invoice_shortfall_causes(payload: dict, values: dict) -> list[str]:
	"""Explain what a Sales Invoice mapping could not carry across from its QBO payload.

	Three causes, each needing a different fix, so they read differently rather than sharing
	one vague message. ``values`` is needed to tell "this invoice has no tax" from "this
	invoice has tax we could not book anywhere".

	THE ITEM CAUSE ONCE LIED, AND IT SENT A DAY OF TRIAGE AFTER A NON-PROBLEM. It tested
	only whether the line's ``ItemRef`` RESOLVED, so a billable-expense passthrough line --
	which carries no ``ItemRef`` at all -- was reported as referencing "QuickBooks items not
	imported into ERPNext". Every one of the 157 invoices parked by the first post-fix
	resync said so, and all 265 QBO Items were in fact imported and mapped. The message even
	rendered the missing ids as ``None, None, None``, which was the only visible tell. It now
	requires an ``ItemRef`` value before blaming a missing Item.

	Discount lines used to be a further cause; they are now imported (``_sales_discount``),
	so a discounted invoice that still fails to reconcile falls to the caller's catch-all
	rather than being blamed on its discount.
	"""
	causes = []
	item_lines = [line for line in payload.get("Line") or [] if line.get("SalesItemLineDetail")]
	unmapped_items = [
		line
		for line in item_lines
		if not _is_passthrough_line(line["SalesItemLineDetail"])
		and not _linked_name("Item", "Item", ((line["SalesItemLineDetail"].get("ItemRef") or {}).get("value")))
	]
	if unmapped_items:
		total = sum(_to_amount(line.get("Amount")) for line in unmapped_items)
		refs = [line["SalesItemLineDetail"].get("ItemRef") or {} for line in unmapped_items]
		causes.append(
			f"{len(unmapped_items)} line(s) totalling {total:.2f} reference QuickBooks items "
			f"not imported into ERPNext: {_format_refs(refs)}."
		)
	# Passthrough lines whose destination account did not resolve. Distinct from a missing
	# Item and fixed differently -- by importing or mapping the ACCOUNT, not the item.
	unbooked = [
		line
		for line in item_lines
		if _is_passthrough_line(line["SalesItemLineDetail"])
		and _to_amount(line.get("Amount")) != 0
		and not _passthrough_line_account(line["SalesItemLineDetail"])
	]
	if unbooked:
		total = sum(_to_amount(line.get("Amount")) for line in unbooked)
		refs = [line["SalesItemLineDetail"].get("ItemAccountRef") or {} for line in unbooked]
		causes.append(
			f"{len(unbooked)} billable-expense line(s) totalling {total:.2f} could not be booked: "
			f"their QuickBooks account is not imported into ERPNext, or is a group with no "
			f"'{GENERAL_LEDGER_SUFFIX}' ledger child: {_format_refs(refs)}."
		)
	# Tax present in QuickBooks but no charge row built: the destination account did not
	# resolve. Fixed by configuring it, not by importing anything.
	total_tax = _to_amount((payload.get("TxnTaxDetail") or {}).get("TotalTax"))
	if total_tax and not (values.get("taxes") or []):
		causes.append(
			f"QuickBooks charged {total_tax:.2f} of sales tax that could not be booked: no "
			"usable Sales Tax Account is configured on QuickBooks Online Settings (and the "
			"default account number is missing, a group, or disabled)."
		)
	return causes


def _purchase_invoice_shortfall_causes(payload: dict) -> list[str]:
	"""Explain which QBO Bill lines the Purchase Invoice mapping could not carry across."""
	causes = []
	unmapped_items = [
		line
		for line in payload.get("Line") or []
		if line.get("ItemBasedExpenseLineDetail")
		and not _linked_name(
			"Item", "Item", ((line["ItemBasedExpenseLineDetail"].get("ItemRef") or {}).get("value"))
		)
	]
	if unmapped_items:
		total = sum(_to_amount(line.get("Amount")) for line in unmapped_items)
		refs = [line["ItemBasedExpenseLineDetail"].get("ItemRef") or {} for line in unmapped_items]
		causes.append(
			f"{len(unmapped_items)} item line(s) totalling {total:.2f} reference QuickBooks items "
			f"not imported into ERPNext: {_format_refs(refs)}."
		)
	unresolved_accounts = [
		line
		for line in payload.get("Line") or []
		if line.get("AccountBasedExpenseLineDetail")
		and _to_amount(line.get("Amount")) != 0
		and not _linked_name(
			"Account",
			"Account",
			((line["AccountBasedExpenseLineDetail"].get("AccountRef") or {}).get("value")),
		)
	]
	if unresolved_accounts:
		total = sum(_to_amount(line.get("Amount")) for line in unresolved_accounts)
		refs = [line["AccountBasedExpenseLineDetail"].get("AccountRef") or {} for line in unresolved_accounts]
		causes.append(
			f"{len(unresolved_accounts)} expense line(s) totalling {total:.2f} reference QuickBooks "
			f"accounts not imported into ERPNext: {_format_refs(refs)}."
		)
	return causes


# Every key a QBO payload can hang an account reference off, at the top level or on a
# line detail. APAccountRef is deliberately absent: _supplier_payable_line falls back to
# the company default payable, so an unmapped A/P reference still produces a line and
# naming it would send triage after a non-problem.
_ACCOUNT_REF_KEYS = (
	"AccountRef",
	"FromAccountRef",
	"ToAccountRef",
	"DepositToAccountRef",
	"BankAccountRef",
	"CCAccountRef",
	"CreditCardAccountRef",
)


def _payload_account_refs(payload: dict):
	"""Yield every account reference a mapper would try to resolve on this payload."""
	containers = [payload]
	# CheckPayment / CreditCardPayment hang a BillPayment's funding account one level down.
	containers.extend(
		payload[key] for key in ("CheckPayment", "CreditCardPayment") if isinstance(payload.get(key), dict)
	)
	for line in payload.get("Line") or []:
		containers.append(line)
		containers.extend(
			detail
			for key, detail in line.items()
			if key.endswith("LineDetail") and isinstance(detail, dict)
		)
	for container in containers:
		for key in _ACCOUNT_REF_KEYS:
			ref = container.get(key)
			if isinstance(ref, dict) and ref.get("value"):
				yield ref


def _unresolved_account_refs(payload: dict) -> list[dict]:
	"""Every account reference in a QBO payload with no ERPNext Account mapped to it."""
	unresolved, seen = [], set()
	for ref in _payload_account_refs(payload):
		qbo_id = str(ref.get("value"))
		if qbo_id in seen:
			continue
		seen.add(qbo_id)
		if not _linked_name("Account", "Account", qbo_id):
			unresolved.append(ref)
	return unresolved


def _format_refs(refs) -> str:
	"""Render QBO refs as ``id (name)`` so an issue message is triageable as written."""
	return ", ".join(
		f"{ref.get('value')} ({ref.get('name')})" if ref.get("name") else str(ref.get("value"))
		for ref in refs
	)


def _qbo_record_advanced(mapping, payload: dict) -> bool:
	"""True when a QBO payload is newer than what the mapping last recorded.

	QuickBooks bumps ``SyncToken`` on every edit, so a token past the stored one means
	the record genuinely changed there. When the tokens aren't comparable (either side
	missing, or non-numeric) fall back to QBO's ``LastUpdatedTime`` cursor. With
	neither signal available this reports "not advanced", which is the safe answer for
	the Ignored check (it would otherwise reopen a deliberately closed-out record on
	every single sync) and for the submitted-document guard. The linked path asks
	``_linked_record_needs_a_look`` instead, which also looks when the mapping never
	recorded a cursor at all.
	"""
	incoming_token = payload.get("SyncToken")
	stored_token = mapping.sync_token
	if incoming_token is not None and stored_token not in (None, ""):
		try:
			return int(str(incoming_token)) > int(str(stored_token))
		except (TypeError, ValueError):
			return str(incoming_token) != str(stored_token)
	incoming_updated = parse_qbo_datetime((payload.get("MetaData") or {}).get("LastUpdatedTime"))
	stored_updated = mapping.last_qbo_updated_at
	if incoming_updated and stored_updated:
		try:
			return incoming_updated > stored_updated
		except TypeError:
			return False
	return False


def detect_conflicts(doc, incoming_values: dict, mapping) -> list[str]:
	"""Return field names a user changed away from their last QBO-synced value.

	Compares the current ERPNext value against the last value QBO owned
	(``mapping.owned_fields``). A field conflicts only if it differs from BOTH
	the previously-synced value (proving a local edit) AND the incoming QBO value
	(proving the edit isn't just QBO catching up) -- so a true three-way divergence.

	Child-table fields (lists -- e.g. a Journal Entry's ``accounts`` or an invoice's
	``items``) are skipped: the sync rewrites them wholesale on every update rather
	than owning them row by row, and the live value comes back as child DocType
	objects whose ``str()`` never equals the plain-dict snapshot, so comparing them
	would flag a conflict on every re-sync and freeze the record's updates.

	A party's group / territory is skipped too, even when an older mapping still lists it
	(snapshots written before v1.496.0 do): those fields are ERPNext's, the mapper only
	ever defaults them, and a person re-grouping a Supplier must never park it in Conflict.
	"""
	owned = json_loads(mapping.owned_fields, default={}) or {}
	owned_by_erpnext = ERPNEXT_OWNED_PARTY_FIELDS.get(getattr(doc, "doctype", None), ())
	conflicts = []
	for fieldname, previous_value in owned.items():
		if fieldname not in incoming_values or fieldname in owned_by_erpnext:
			continue
		if isinstance(previous_value, list) or isinstance(incoming_values[fieldname], list):
			continue
		current_value = doc.get(fieldname)
		if _normalize(current_value) != _normalize(previous_value) and _normalize(
			current_value
		) != _normalize(incoming_values[fieldname]):
			conflicts.append(fieldname)
	return conflicts


def apply_values(doc, values: dict) -> bool:
	"""Set every non-None mapped value on the doc (full overwrite of mapped fields).

	Returns True when any applied value actually differs from what the doc already
	holds, so the in-place update path can skip the ``doc.save()`` entirely when a
	re-sync carries nothing new -- a full import / CDC replay used to re-save 1000+
	value-identical Customers/Suppliers/Items/Projects per run, churning
	``modified``/``modified_by`` and firing a ``doc_update`` realtime event at
	anyone viewing those records. Equality is judged with the same ``_normalize``
	as ``detect_conflicts`` (via ``_values_equal``) so "unchanged" and "conflict"
	agree on what equal means; list / child-table values are conservatively always
	treated as changed (see ``_values_equal``), so transactions still save.
	"""
	changed = False
	for fieldname, value in values.items():
		if value is None:
			continue
		if not _values_equal(doc.get(fieldname), value):
			changed = True
		doc.set(fieldname, value)
	return changed


def apply_blank_values(doc, values: dict) -> dict:
	"""Fill only currently-empty scalar fields on the doc; return what was set.

	Non-destructive merge used when auto/manual-linking an existing record: child
	tables (lists) and already-populated fields are left untouched so existing
	ERPNext data wins.
	"""
	applied = {}
	for fieldname, value in values.items():
		if value is None:
			continue
		if isinstance(value, list):
			continue
		if doc.get(fieldname) in (None, ""):
			doc.set(fieldname, value)
			applied[fieldname] = value
	return applied


def find_existing_match(entity_type: str, payload: dict, settings):
	"""Find a pre-existing ERPNext record to link a master entity to.

	Dispatches to a per-entity matcher (master types only: Account/Customer/
	Vendor/Item/TaxCode/Term/PaymentMethod/Class). Returns a match dict
	(matched/ambiguous) or None. Transactions are never auto-matched -- they are
	always created fresh.
	"""
	matchers = {
		"Account": _match_account,
		"Customer": _match_customer,
		"Vendor": _match_supplier,
		"Item": _match_item,
		"TaxCode": _match_tax_code,
		"Term": _match_term,
		"PaymentMethod": _match_payment_method,
		"Class": _match_class,
	}
	matcher = matchers.get(entity_type)
	# A QBO job is entity_type "Customer" but maps to a Project, so it matches against
	# existing ERPNext Projects (by PRJ number), not Customers.
	if entity_type == "Customer" and _is_qbo_customer_job(payload):
		matcher = _match_project
	return matcher(payload, settings) if matcher else None


def _normalize(value):
	"""Coerce a value to a string for tolerant equality comparison (None -> "")."""
	return "" if value is None else str(value)


def _values_equal(current, incoming) -> bool:
	"""True when writing ``incoming`` over ``current`` would store the same value.

	The comparison behind ``apply_values``' changed flag. Primary test is the same
	``_normalize`` string coercion ``detect_conflicts`` uses (dates stored as
	``datetime.date`` equal their ``YYYY-MM-DD`` string form). A numeric fallback
	keeps representation drift (a Float/Check field stored as ``1.0``/``1`` vs an
	incoming ``1``/``True``/``"1"``) from reporting a change on every poll --
	Frappe casts on save, so the stored value would be identical. The fallback
	only applies when at least one side is a real number: two *strings* that
	differ only numerically ("0123" vs "123" in a Data field that keeps leading
	zeros) stay unequal, so a genuine change is never skipped. Anything uncertain
	(lists/child tables -- live child rows are DocType objects that can't be
	compared to the mapped plain dicts, same reason detect_conflicts skips them --
	or values ``float()`` can't coerce) reports "not equal", which errs toward
	saving: the pre-fix behavior.
	"""
	if isinstance(current, list) or isinstance(incoming, list):
		return False
	if _normalize(current) == _normalize(incoming):
		return True
	if isinstance(current, str) and isinstance(incoming, str):
		return False
	if isinstance(current, (int, float)) or isinstance(incoming, (int, float)):
		try:
			return float(current) == float(incoming)
		except (TypeError, ValueError):
			return False
	return False


def _display_name(payload):
	"""Best human-readable label for a QBO record.

	``FullyQualifiedName`` is preferred over ``DisplayName`` so QBO sub-customers
	and sub-vendors (jobs like ``Landmark Aquatics:100023 - Daybreak Splash Pad``)
	keep their parent context and stay unique -- a bare ``DisplayName`` is only
	the leaf and can collide across different parents. For top-level records the
	two are identical, so this is a no-op there.
	"""
	return (
		payload.get("FullyQualifiedName")
		or payload.get("DisplayName")
		or payload.get("Name")
		or payload.get("Id")
	)


def _is_qbo_customer_job(payload) -> bool:
	"""True if a QBO Customer payload is a sub-customer / job (a "Project" in QBO),
	not a top-level customer.

	QBO marks these with ``Job``/``IsProject`` true, a ``ParentRef``, or ``Level`` > 0,
	and their ``FullyQualifiedName`` is the colon path ``Parent:Job``. Sapphire's jobs
	are per-project (named ``PRJ-### ...``) and ``BillWithParent``; they belong in
	ERPNext as **Projects** under the parent Customer, not as flat colon-named
	Customers. Importing them as Customers produced thousands of ``Parent:Job``
	records and, via the Customer ``after_insert`` Drive hook, orphan top-level Drive
	folders -- which is the bug this routing fixes (see ``_map_qbo_job_to_project``).
	"""
	return bool(
		payload.get("Job")
		or payload.get("IsProject")
		or payload.get("ParentRef")
		or (payload.get("Level") or 0) > 0
	)


# Numeric token of a "PRJ-###" label, with any leading zeros dropped, so a QBO job
# leaf ("PRJ-401 ...") matches an ERPNext project id ("PRJ-00401") -- both reduce to
# "401". Case-insensitive; tolerates the optional hyphen ("PRJ419").
#
# PRJ ONLY, ON PURPOSE (v1.831.0). New Service and Events jobs are numbered SRV-##### and
# EVT-##### (project_enhancements/job_prefixes.py), but none of them can have a QuickBooks
# counterpart: ERPNext never pushes a job to QuickBooks, and the QBO-to-ERPNext job link is
# the cutover's, for the PRJ- jobs that already existed. QuickBooks DOES hold ten old
# customer-jobs of its own named SRV-00000 to SRV-00015 ("Wasatch Retail & Hospitality:
# SRV-00003 - 4-17-13", checked on prod 2026-11-19), linked to their parent Customers by
# job_merge_no_project. Teaching this to read SRV- would match QBO job 1504 to a new ERPNext
# SRV-00003 at confidence 95, and the remediation's invoice tagging could then stamp that
# customer's invoices, and their GL rows, with an unrelated project.
_PRJ_NUMBER_RE = re.compile(r"PRJ-?0*(\d+)", re.IGNORECASE)


def _prj_number(text) -> str | None:
	"""Return the digits of a 'PRJ-###' token in ``text`` (zero-padding stripped), or None."""
	match = _PRJ_NUMBER_RE.search(text or "")
	return match.group(1) if match else None


# A QBO job's DisplayName mirrors the ERPNext project it belongs to and is prefixed
# with that project's number ("PRJ-401 - 4th West Fountain", "PRJ000062 - Terror
# Ride Fountain"). That number is already the Project's ``name``, so carrying it into
# ``project_name`` duplicates it ("PRJ-00581 Myers Mortuary" instead of "Myers
# Mortuary"). This matches a single leading PRJ-### token plus its separator/space so
# the title can be stripped clean. Anchored to the start; the optional separator and
# zero-padding tolerate every format the data carries ("PRJ-96", "PRJ00097",
# "PRJ-111 District ...").
_PRJ_PREFIX_RE = re.compile(r"^\s*PRJ-?0*\d+\s*[-–—:]?\s*", re.IGNORECASE)


def strip_prj_prefix(text):
	"""Drop a single redundant leading ``PRJ-###`` token (and its separator) from a
	title, returning just the human name. Returns the input unchanged when there is no
	prefix, or when stripping would leave nothing (a title that is only a number) so a
	title is never blanked. Shared by the job mapper and the project-title remediation."""
	if not text:
		return text
	stripped = _PRJ_PREFIX_RE.sub("", text, count=1).strip()
	return stripped or text


def _job_project_title(payload) -> str | None:
	"""Project title for a QBO job: its leaf DisplayName with the redundant leading
	PRJ-### number stripped (that number is the Project's ``name``, not part of the
	title). Falls back to the raw leaf when stripping would empty it (a job named by
	number only) so a Project is never left titleless."""
	return strip_prj_prefix(payload.get("DisplayName") or _display_name(payload))


def _raw_payload_dict(entity_type, qbo_id):
	"""Most-recent stored raw QBO payload for an entity as a dict, or None."""
	doc = _latest_raw_payload(entity_type, qbo_id)
	if not doc or not doc.payload:
		return None
	try:
		return json_loads(doc.payload)
	except (TypeError, ValueError):
		return None


def _latest_raw_payload(entity_type, qbo_id):
	"""Return the most recent stored raw payload doc for an entity, or None."""
	name = frappe.db.get_value(
		"QuickBooks Raw Payload",
		{"qbo_entity_type": entity_type, "qbo_id": str(qbo_id)},
		"name",
		order_by="creation desc",
	)
	return frappe.get_doc("QuickBooks Raw Payload", name) if name else None


def _matching_owned_values(doc, incoming_values: dict):
	"""Subset of mapped values that already equal the doc's current values.

	When linking without filling blanks, this is recorded as the mapping's
	``owned_fields`` so future conflict detection only guards fields QBO and
	ERPNext already agree on.
	"""
	return {
		fieldname: value
		for fieldname, value in incoming_values.items()
		if not isinstance(value, list) and _normalize(doc.get(fieldname)) == _normalize(value)
	}


# ---------------------------------------------------------------------------
# Per-entity mappers: QBO payload -> (ERPNext DocType, field-value dict).
# Each returns the tuple consumed by map_qbo_to_erpnext. References to other
# QBO entities (CustomerRef, ItemRef, AccountRef, ...) are resolved to ERPNext
# names via _linked_name, i.e. they require the referenced entity to be mapped
# already (hence the master-before-transaction import order).
# ---------------------------------------------------------------------------


def _map_account(payload, settings):
	"""Map a QBO Account to an ERPNext Account (root/type derived from AccountType).

	Group accounts get no ``account_type``: they never receive postings, and a
	set Account Type blocks ERPNext's ledger->group conversion when a linked
	leaf later turns out to have children.
	"""
	parent_account = _qbo_parent_account(payload, settings)
	is_group = (
		1
		if payload.get("_qbo_has_children") or (payload.get("SubAccount") is False and not parent_account)
		else 0
	)
	return "Account", {
		"account_name": payload.get("Name"),
		"company": settings.company,
		"parent_account": parent_account,
		"is_group": is_group,
		"root_type": _account_root_type(payload.get("AccountType")),
		"account_type": None if is_group else _account_type(payload.get("AccountType")),
	}


def _map_customer(payload, settings):
	"""Map a QBO Customer to an ERPNext Customer (company vs individual by CompanyName).

	QBO sub-customers / jobs are not customers -- they are per-project records that
	``BillWithParent``. They route to an ERPNext **Project** under the top-level
	Customer (``_map_qbo_job_to_project``) rather than a flat ``Parent:Job``
	colon-named Customer. ``customer_type`` is resolved against the field's actual
	Select options -- sites customize them via Property Setter (e.g. Commercial/
	Residential/Partnership), and an option not in the list fails validation on insert.
	"""
	if _is_qbo_customer_job(payload):
		return _map_qbo_job_to_project(payload, settings)
	return "Customer", {
		"customer_name": _display_name(payload),
		"customer_type": _select_option(
			"Customer",
			"customer_type",
			("Company", "Commercial") if payload.get("CompanyName") else ("Individual", "Residential"),
		),
		# None unless DEFAULT_PARTY_GROUP names a leaf: a person files the customer. The
		# update path drops both whatever the record holds (_drop_party_groups_on_update),
		# and neither is ever QBO-owned.
		"customer_group": _default_group("Customer Group"),
		"territory": _default_group("Territory"),
		# Links to an already-imported Payment Terms Template when QBO assigns the
		# customer a sales term (Term is imported before Customer); None otherwise.
		"payment_terms": _linked_name(
			"Term", "Payment Terms Template", (payload.get("SalesTermRef") or {}).get("value")
		),
	}


def _map_qbo_job_to_project(payload, settings):
	"""Map a QBO job / sub-customer to an ERPNext Project under its top-level Customer.

	The job's leaf ``DisplayName`` (e.g. ``PRJ-401 4th West Fountain ...``) becomes the
	project title, with the redundant leading ``PRJ-###`` number stripped
	(``_job_project_title``) -- that number is already the Project's ``name``, so keeping
	it in ``project_name`` duplicates it ("PRJ-00581 Myers Mortuary" vs "Myers Mortuary").
	``customer`` is the top-level ancestor Customer (``_top_level_customer``).
	The matcher (``_match_project``) links to an already-existing ERPNext project by its
	``PRJ-###`` number first, so this create path is only hit for jobs with no project
	yet. ``project_name`` is filled only when blank on an auto-linked project, and the
	in-place update path (``_protect_existing_project_title``) never overwrites a set
	title, so an existing project title is never clobbered by the job's DisplayName.
	"""
	values = {
		"project_name": _job_project_title(payload),
		# Sites customize the Project status Select via Property Setter (e.g.
		# Active/Client Hold/.../Canceled, with no "Open"). Resolve to a valid option
		# (preferring an open-like status), falling back to the field's first option,
		# so the insert never fails with "Status cannot be 'Open'".
		"status": _select_option("Project", "status", ("Open", "Active")),
	}
	customer = _top_level_customer(payload, settings)
	if customer:
		values["customer"] = customer
	if _has_field("Project", "company"):
		values["company"] = settings.company
	return "Project", values


def _top_level_customer(payload, settings):
	"""ERPNext Customer for the top-level ancestor of a QBO job, or None.

	Walks ``ParentRef`` up the QBO customer tree (a job's parent may itself be a job)
	until it reaches a QBO customer imported as an ERPNext Customer. A parent that
	imported as a Project (i.e. is also a job) contributes its own ``customer``.
	Returns None if no ancestor is mapped yet -- the Project is still created, and a
	later sync fills the link. Customer import is ordered top-level-first
	(``sync.query_entity_payloads``), so the immediate parent is normally resolvable.
	"""
	seen: set[str] = set()
	parent_id = (payload.get("ParentRef") or {}).get("value")
	while parent_id and str(parent_id) not in seen:
		seen.add(str(parent_id))
		customer = _linked_name("Customer", "Customer", parent_id)
		if customer:
			return customer
		project = _linked_name("Customer", "Project", parent_id)
		if project:
			customer = frappe.db.get_value("Project", project, "customer")
			if customer:
				return customer
		parent_payload = _raw_payload_dict("Customer", parent_id)
		if not parent_payload:
			break
		parent_id = (parent_payload.get("ParentRef") or {}).get("value")
	return None


def _map_supplier(payload, settings):
	"""Map a QBO Vendor to an ERPNext Supplier."""
	return "Supplier", {
		"supplier_name": _display_name(payload),
		"supplier_type": _select_option(
			"Supplier",
			"supplier_type",
			("Company", "Commercial") if payload.get("CompanyName") else ("Individual", "Residential"),
		),
		# None unless DEFAULT_PARTY_GROUP names a leaf: a person files the supplier. The
		# update path drops it whatever the record holds (_drop_party_groups_on_update),
		# and it is never QBO-owned.
		"supplier_group": _default_group("Supplier Group"),
		# Links to an already-imported Payment Terms Template when QBO assigns the
		# vendor a term (Term is imported before Vendor); None otherwise.
		"payment_terms": _linked_name(
			"Term", "Payment Terms Template", (payload.get("TermRef") or {}).get("value")
		),
	}


def _map_item(payload, settings):
	"""Map a QBO Item to an ERPNext Item (non-stock; item_code from SKU/Name/Id)."""
	return "Item", {
		"item_code": payload.get("Sku") or payload.get("Name") or payload.get("Id"),
		"item_name": payload.get("Name"),
		"description": payload.get("Description"),
		"item_group": _default_or_none("Item Group", "All Item Groups"),
		"stock_uom": _default_or_none("UOM", "Nos"),
		"is_stock_item": 0,
	}


def _map_sales_invoice(payload, settings):
	"""Map a QBO Invoice to an ERPNext Sales Invoice (customer + line items).

	Sets the currency/exchange and receivable account ERPNext otherwise can't
	infer from the minimal payload, so the invoice is insertable rather than
	parked for missing required fields. ``base_*``/``grand_total`` are left for
	ERPNext to compute.
	"""
	currency, rate = _txn_currency(payload, settings)
	# A job's invoice resolves to the parent Customer + the job's Project (job costing);
	# a top-level customer's invoice resolves to that Customer with project None.
	customer, project = _resolve_customer_ref((payload.get("CustomerRef") or {}).get("value"))
	price_list = _default_price_list(selling=True)
	list_currency, list_rate = _price_list_pair(price_list, currency, rate, settings)
	return "Sales Invoice", {
		"company": settings.company,
		"customer": customer,
		"project": project,
		"posting_date": payload.get("TxnDate"),
		"set_posting_time": 1,
		"currency": currency,
		"conversion_rate": rate,
		"debit_to": _company_value(settings, "default_receivable_account"),
		"selling_price_list": price_list,
		"price_list_currency": list_currency,
		"plc_conversion_rate": list_rate,
		"ignore_pricing_rule": 1,
		"items": _sales_items(payload),
		# Always mapped, even when empty, so a re-sync REPLACES the charges table rather
		# than leaving a stale tax row beside a fresh one -- apply_values rewrites child
		# tables wholesale. Same reasoning as the Purchase Invoice ``taxes`` mapping.
		# Billable expenses first, tax last: Actual rows do not compound, so the order is
		# presentational only, and an invoice reads as its charges followed by its tax.
		"taxes": _sales_passthrough_charges(payload) + _sales_charges(payload, settings),
		"discount_amount": _sales_discount(payload),
		# QBO discounts the subtotal before tax, which is exactly what "Net Total" means
		# here. Set unconditionally so it cannot be left on a stale "Grand Total" from a
		# hand edit while a discount is being re-applied underneath it.
		"apply_discount_on": "Net Total",
		"remarks": f"Imported from QuickBooks Online Invoice {payload.get('DocNumber') or payload.get('Id')}",
	}


def _sales_discount(payload):
	"""Total the QBO ``DiscountLineDetail`` lines into ERPNext's header discount amount.

	QuickBooks models a discount as a **transaction-level** line: one entry in ``Line``
	with ``DetailType: "DiscountLineDetail"`` and a POSITIVE ``Amount`` that is
	SUBTRACTED from the subtotal. Verified across the affected invoices --
	``sum(item lines) - discount + TotalTax == TotalAmt`` reproduces QuickBooks exactly,
	including on percent-based discounts, where QBO has already resolved the percentage
	to an amount (``I100725``: 33% of 150.00 recorded as 49.50).

	It goes on the HEADER (``Sales Invoice.discount_amount`` with
	``apply_discount_on = "Net Total"``), not spread across the item rows. The source has
	no per-line discount to carry: allocating one transaction-level figure over N lines
	would invent detail QuickBooks never recorded, and would reintroduce exactly the
	per-row rounding drift ``_sales_invoice_shortfall`` exists to catch. Booking it as a
	negative tax charge was the other option and is worse still -- it would post a
	discount into a tax account.

	Was the single largest remaining fidelity gap: 36 of the 1,413 pre-2026 invoices,
	**$89,561.00**, more than the sales tax itself.
	"""
	total = sum(
		flt(line.get("Amount"))
		for line in payload.get("Line") or []
		if line.get("DiscountLineDetail") is not None
	)
	return flt(total, 2)


def _is_passthrough_line(detail) -> bool:
	"""True if a ``SalesItemLineDetail`` is a QBO billable-expense passthrough line.

	QuickBooks writes one of these when a Bill or Expense line is flagged billable to a
	customer and then reinvoiced: a ``SalesItemLineDetail`` with an **empty ``ItemRef``**
	that names its destination account in ``ItemAccountRef`` instead, alongside
	``MarkupInfo`` and ``ServiceDate``. There is no QBO Item behind it, so nothing about
	it is recoverable through the item mapping.

	THE TEST IS "NO ItemRef VALUE", NOT "ItemRef DOES NOT RESOLVE", and the difference is
	the whole point. A line naming an Item that was never imported is a genuinely missing
	Item and must keep parking its invoice with that said; routing it here instead would
	book it to an account and bury the missing Item forever. Measured over every cached
	Invoice payload (2026-08-05) the two populations do not overlap at all: 1,035 lines
	carry no ItemRef value, and **zero** lines name an unimported Item.
	"""
	return not (detail.get("ItemRef") or {}).get("value")


def _passthrough_line_account(detail):
	"""The ERPNext posting account a billable-expense passthrough line books to, or None.

	``ItemAccountRef`` is QBO's "this line posts here" reference -- on an ordinary sales
	line it is the Item's own income account, and on a passthrough line, where there is no
	Item, it is the account QuickBooks itself posted the reimbursement to. Booking to it
	reproduces QBO's ledger rather than guessing at one.

	Goes through ``_ledger_for_posting`` like every other QBO-account-to-posting-account
	path, so a reference onto a GROUP account resolves to its ``- General`` ledger child
	instead of something ERPNext will refuse to submit.
	"""
	if not _is_passthrough_line(detail):
		return None
	qbo_id = (detail.get("ItemAccountRef") or {}).get("value")
	if not qbo_id:
		return None
	return _ledger_for_posting(_linked_name("Account", "Account", qbo_id))


def _sales_passthrough_charges(payload):
	"""Build Sales Taxes and Charges rows from a QBO transaction's billable-expense lines.

	The fifth and last of the sell-side fidelity gaps, and the reason 157 invoices parked
	on the first post-fix resync. ``_sales_items`` requires a resolvable ``ItemRef``, so
	every passthrough line (see ``_is_passthrough_line``) was dropped in silence:
	**1,035 lines across 158 invoices, $33,024.34**, measured over every cached Invoice
	payload on 2026-08-05. Invoice I101635 is typical -- 4 of its 9 lines are passthrough,
	"HAS15841 HASA MURIATIC ACID DISPOSABLE S" at $70.26 beside "25% markup for HAS15841"
	at $17.57 -- and I101332 is the extreme, 97 of 102 lines.

	Each line becomes an ``Actual`` charge booked to its own ``ItemAccountRef`` account,
	exactly as ``_purchase_charges`` already handles the account-based lines of a Bill.
	That is the same posting QuickBooks makes: crediting ``52100 Service Materials``
	reduces the COGS the expense was originally booked to, which is what reimbursing a
	billable expense means, while the 511 markup lines credit
	``46300 Markup on Billable Expenses`` as income. All six destination accounts resolve
	to postable ERPNext ledgers, and every one of the 1,035 lines carries an
	``ItemAccountRef`` -- there is nothing here to guess at.

	Charges rather than item rows because there is no Item to put on one, and no quantity
	either: **not one of the 1,035 lines carries a ``Qty``**. Inventing a placeholder Item
	would put fictitious stock movement and an invented income account behind real money.

	Note ``Sales Taxes and Charges`` has no ``category`` or ``add_deduct_tax`` field --
	those are Purchase-only and Frappe would drop them silently -- so unlike
	``_purchase_charges`` this sets neither. See ``_sales_charges``.

	A line whose account will not resolve is omitted rather than given a fallback, the
	module's standing trade: the invoice then falls short of ``TotalAmt`` and
	``_sales_invoice_shortfall`` parks it naming the account. Zero-amount lines are
	dropped (QBO emits placeholders; 4 in the cached data) since ERPNext has nothing to
	post for them.
	"""
	charges = []
	for line in payload.get("Line") or []:
		detail = line.get("SalesItemLineDetail")
		if not detail or not _is_passthrough_line(detail):
			continue
		amount = _to_amount(line.get("Amount"))
		account = _passthrough_line_account(detail)
		if not account or amount == 0:
			continue
		account_ref = detail.get("ItemAccountRef") or {}
		row = {
			"charge_type": "Actual",
			"account_head": account,
			"description": line.get("Description") or account_ref.get("name") or account,
			"tax_amount": amount,
		}
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		charges.append(row)
	return charges


def _sales_charges(payload, settings):
	"""Build Sales Taxes and Charges rows from a QBO transaction's ``TxnTaxDetail``.

	QuickBooks carries invoice tax OUTSIDE the ``Line`` array, on ``TxnTaxDetail``, so
	``_sales_items`` -- which reads only ``Line`` -- never saw it and every taxed
	invoice imported at the net of its lines. QBO invoice I100549 (Myers Mortuary,
	2022-09-08) is $385.56 in QuickBooks: $360.00 of lines plus $25.56 of Utah tax at
	7.1%. It imported as $360.00. Across the 1,413 unposted pre-2026 Sales Invoices,
	424 carry tax and **$58,162.96** of it was dropped.

	The sell-side twin of ``_purchase_charges``, with two differences worth knowing:

	  * ``Sales Taxes and Charges`` has **no** ``category`` or ``add_deduct_tax``
	    field -- those are Purchase-only. Setting them here would be silently dropped
	    by Frappe rather than rejected, so they are deliberately absent.
	  * One row per transaction, not one per line: ``TotalTax`` is the whole liability
	    and ERPNext needs a single Actual charge to reproduce QBO's ``TotalAmt``.

	IDENTITY COMES FROM ``TxnTaxCodeRef``, NEVER ``TaxRateRef``. They are different
	QBO id spaces and confusing them resolves silently to a real-but-wrong account.
	On I100549 ``TxnTaxCodeRef`` 8 is the Ogden jurisdiction, while ``TaxRateRef`` 15
	read as a TaxCode is "Sandy Utah" -- a different city, no error, wrong tax. Only
	TaxCode is imported by this integration (``_map_tax_code``); TaxRate is not
	imported at all, so a TaxRateRef lookup can only ever hit an unrelated record that
	happens to share the number.

	Returns [] when the transaction carries no tax, and -- deliberately -- also when
	the destination account cannot be resolved. Omitting the row leaves the invoice
	short of ``TotalAmt`` so ``_sales_invoice_shortfall`` parks it, which is the
	module's standing trade: a wrong-but-plausible invoice posts to the ledger and
	nobody looks at it again; a parked one gets fixed.
	"""
	tax_detail = payload.get("TxnTaxDetail") or {}
	total_tax = _to_amount(tax_detail.get("TotalTax"))
	if not total_tax:
		return []
	account = _sales_tax_account(settings)
	if not account:
		return []
	return [
		{
			"charge_type": "Actual",
			"account_head": account,
			"description": _sales_tax_description(tax_detail),
			"tax_amount": total_tax,
		}
	]


def _sales_tax_description(tax_detail):
	"""Name the jurisdiction a tax charge came from, for the charge row's description.

	All sales tax posts to one account (see ``DEFAULT_SALES_TAX_ACCOUNT_NUMBER``), so
	this description is the ONLY place the jurisdiction survives at transaction level.
	It resolves the QBO **TaxCode** -- the id space ``TxnTaxCodeRef`` lives in -- to the
	Account ``_map_tax_code`` imported it as, and falls back to a generic label when
	that TaxCode has not been imported.

	The fallback is not hypothetical: ``TaxCode`` is deliberately absent from
	``CDC_ENTITIES`` because QBO's CDC endpoint does not support it, so a tax code
	created in QuickBooks today does not arrive until the next FULL import. Until then
	its invoices still import with the correct tax AMOUNT under the label "Sales Tax";
	a later full import plus resync fills the jurisdiction in. Losing a label is a far
	better failure than losing the money.
	"""
	code = _linked_name("TaxCode", "Account", (tax_detail.get("TxnTaxCodeRef") or {}).get("value"))
	return code or "Sales Tax"


def _sales_tax_account(settings):
	"""Resolve the single Account imported sales tax posts to, or None.

	Configurable via ``QuickBooks Online Settings.sales_tax_account`` so the destination
	can change without a deploy; blank falls back to account number
	``DEFAULT_SALES_TAX_ACCOUNT_NUMBER`` on the configured Company. A number rather than
	a name because ERPNext appends the company abbreviation to account names, so a
	hardcoded name would only ever work on one site.

	Returns None -- rather than a guess -- when the account is missing, is a group (not
	postable), or is disabled. The caller then omits the tax row and the shortfall guard
	parks the invoice.
	"""
	account = getattr(settings, "sales_tax_account", None)
	if not account:
		account = frappe.db.get_value(
			"Account",
			{"account_number": DEFAULT_SALES_TAX_ACCOUNT_NUMBER, "company": settings.company},
			"name",
		)
	if not account:
		return None
	row = frappe.db.get_value("Account", account, ["is_group", "disabled"], as_dict=True)
	if not row or row.get("is_group") or row.get("disabled"):
		return None
	return account


def _sales_tax_ledger_line(payload, settings):
	"""The tax leg for a sales transaction mapped to a Journal Entry, or None.

	``_map_credit_memo`` and ``_map_refund_receipt`` build Journal Entries, which have
	no taxes child table, so their tax needs an explicit line. Both credit the full
	``TotalAmt`` (tax included) and debit only the item lines' net, so without this the
	entry is short by exactly the tax and ``_journal_imbalance`` parks it.

	DEBIT, because both documents REVERSE a sale: the tax liability that was credited
	when the sale was booked is being taken back off.
	"""
	total_tax = _to_amount((payload.get("TxnTaxDetail") or {}).get("TotalTax"))
	if not total_tax:
		return None
	return _ledger_line(_sales_tax_account(settings), debit=total_tax)


def _map_sales_receipt(payload, settings):
	"""Map a QBO SalesReceipt to an ERPNext Sales Invoice.

	A Sales Receipt is an invoice paid at the point of sale; it is imported as a
	Sales Invoice (so revenue and the item income accounts post correctly). The
	cash side is not linked here -- see the migration notes on reconciling the
	deposit account.
	"""
	doctype, values = _map_sales_invoice(payload, settings)
	values["remarks"] = (
		f"Imported from QuickBooks Online Sales Receipt {payload.get('DocNumber') or payload.get('Id')}"
	)
	return doctype, values


def _map_purchase_invoice(payload, settings):
	"""Map a QBO Bill to an ERPNext Purchase Invoice or Journal Entry.

	QBO Bills come in three shapes, not two. Item-based bills
	(``ItemBasedExpenseLineDetail``) map to a Purchase Invoice with line items.
	Expense-account-only bills (``AccountBasedExpenseLineDetail`` -- the common case:
	a vendor charge booked straight to an expense account, with no inventory item)
	have no ERPNext items, so they map to a Journal Entry that debits each expense
	account and credits A/P with the supplier as party -- the same payable a Purchase
	Invoice would create.

	A MIXED bill carries both (an item order with a freight line on it). It stays a
	Purchase Invoice, since the item lines need real item rows, and its account-based
	lines are folded into Purchase Taxes and Charges as ``Actual`` charges booked to
	each line's own account -- the same posting the Journal Entry branch would make,
	and the same correction an accountant applies by hand. Before this, the
	account-based lines were silently dropped: the invoice validated, saved and
	looked clean while posting short of the QuickBooks total.
	"""
	items = _purchase_items(payload)
	if not items and _has_account_expense_lines(payload):
		return _map_bill_as_journal_entry(payload, settings)
	currency, rate = _txn_currency(payload, settings)
	return "Purchase Invoice", {
		"company": settings.company,
		"supplier": _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value")),
		"posting_date": payload.get("TxnDate"),
		"set_posting_time": 1,
		"currency": currency,
		"conversion_rate": rate,
		"credit_to": _company_value(settings, "default_payable_account"),
		"ignore_pricing_rule": 1,
		"items": items,
		# Always mapped, even when empty, so a re-sync REPLACES the charges table
		# instead of leaving a stale row beside a fresh one: apply_values rewrites
		# child tables wholesale, which is what makes re-syncing a hand-corrected
		# invoice idempotent rather than double-counting its freight.
		"taxes": _purchase_charges(payload, settings),
		"remarks": f"Imported from QuickBooks Online Bill {payload.get('DocNumber') or payload.get('Id')}",
	}


def _has_account_expense_lines(payload) -> bool:
	"""True if a Bill has any ``AccountBasedExpenseLineDetail`` (expense-account) line."""
	return any(line.get("AccountBasedExpenseLineDetail") for line in payload.get("Line") or [])


def _purchase_charges(payload, settings):
	"""Build Purchase Taxes and Charges rows from a Bill's account-based expense lines.

	Each line becomes an ``Actual`` charge in the ``Total`` category, booked straight
	to the line's resolved account and carrying the QBO ``Description`` so the row is
	legible on the invoice.

	A line whose ``AccountRef`` does not resolve is left out rather than given a
	fallback account -- inventing one would produce a balanced-but-wrong invoice that
	posts to the ledger and is never looked at again. The omission makes the invoice
	fall short of ``TotalAmt``, and ``_purchase_invoice_imbalance`` then parks the
	bill naming the account that is missing. Zero-amount lines are dropped (QBO emits
	placeholder rows), matching ``_ledger_line``'s treatment on the journal side.
	"""
	charges = []
	for line in payload.get("Line") or []:
		detail = line.get("AccountBasedExpenseLineDetail")
		if not detail:
			continue
		amount = _to_amount(line.get("Amount"))
		account_ref = detail.get("AccountRef") or {}
		account = _resolve_account(settings, account_ref.get("value"))
		if not account or amount == 0:
			continue
		row = {
			"charge_type": "Actual",
			"account_head": account,
			"description": line.get("Description") or account_ref.get("name") or account,
			"tax_amount": amount,
			"category": "Total",
			"add_deduct_tax": "Add",
		}
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		charges.append(row)
	return charges


def _map_bill_as_journal_entry(payload, settings):
	"""Map an expense-account QBO Bill to a Journal Entry (debit expenses, credit A/P).

	The A/P leg uses the company's default payable (a ledger) and carries the
	supplier as Party, so the bill posts the same outstanding payable a Purchase
	Invoice would and stays matchable against its later Bill Payment. The A/P credit
	is the bill ``TotalAmt``; if the expense lines don't sum to it (e.g. the bill
	carries tax not modeled here) the balance guard routes it to manual review.
	"""
	supplier = _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value"))
	total = _to_amount(payload.get("TotalAmt"))
	accounts = []
	payable = _company_value(settings, "default_payable_account")
	ap_line = _ledger_line(payable, credit=total)
	if ap_line:
		ap_line["party_type"] = "Supplier"
		ap_line["party"] = supplier
		accounts.append(ap_line)
	for line in payload.get("Line") or []:
		detail = line.get("AccountBasedExpenseLineDetail") or {}
		row = _ledger_line(
			_resolve_account(settings, (detail.get("AccountRef") or {}).get("value")),
			debit=_to_amount(line.get("Amount")),
		)
		if row:
			accounts.append(row)
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online Bill {payload.get('DocNumber') or payload.get('Id')}",
	)


def _map_payment_entry(payload, settings):
	"""Map a QBO Payment to an ERPNext Payment Entry.

	Returns ``(None, {})`` if the referenced party (Customer or Vendor) is not yet
	mapped, since a Payment Entry requires a party. Populates the bank/party
	accounts and amounts ERPNext requires: a customer Payment is a "Receive"
	(debit the company's default bank/cash, credit the receivable); a vendor
	Payment is a "Pay" (the reverse). Single-currency exchange rates are 1.

	``reference_no``/``reference_date`` are always set because ERPNext makes them
	mandatory once a bank account is involved ("Reference No and Reference Date is
	mandatory for Bank transaction"); the QBO payment reference is used, falling
	back to the QBO id so the field is never empty.

	``references`` allocates the receipt against the Sales Invoices it settles --
	but only the SUBMITTED ones. See ``_payment_references``.
	"""
	party_type, party = _payment_party(payload)
	if not party_type or not party:
		return None, {}
	currency, rate = _txn_currency(payload, settings)
	amount = _to_amount(payload.get("TotalAmt"))
	bank = _company_value(settings, "default_bank_account") or _company_value(settings, "default_cash_account")
	if party_type == "Customer":
		# Where the receipt lands. QBO names it in DepositToAccountRef when the payment
		# is deposited straight to a bank; when that's absent the receipt sits in
		# Undeposited Funds until a Deposit sweeps it to the bank (see _map_deposit).
		# Routing it to UF (not straight to the bank) is what lets that later Deposit's
		# UF->bank move avoid double-counting the bank and lets UF reconcile to zero.
		# Falls back to the bank only when no UF account is imported, preserving the
		# previous behaviour rather than failing to map.
		paid_to = (
			_resolve_account(settings, (payload.get("DepositToAccountRef") or {}).get("value"))
			or _undeposited_funds_account(settings)
			or bank
		)
		payment_type, paid_from = "Receive", _company_value(settings, "default_receivable_account")
	else:
		payment_type, paid_from, paid_to = "Pay", bank, _company_value(settings, "default_payable_account")
	return "Payment Entry", {
		"company": settings.company,
		"posting_date": payload.get("TxnDate"),
		"payment_type": payment_type,
		"party_type": party_type,
		"party": party,
		"paid_from": paid_from,
		"paid_to": paid_to,
		"paid_amount": amount,
		"received_amount": amount,
		"source_exchange_rate": rate,
		"target_exchange_rate": rate,
		"reference_no": payload.get("PaymentRefNum") or payload.get("DocNumber") or payload.get("Id"),
		"reference_date": payload.get("TxnDate"),
		# Always mapped, even when empty, so a re-sync REPLACES the reference table
		# rather than stacking a fresh allocation beside a stale one: apply_values
		# rewrites child tables wholesale. This is also what lets a payment imported
		# unallocated (its invoice was still a draft) pick up its allocation on a
		# later sync, once that invoice has been submitted.
		"references": _payment_references(payload),
		"remarks": f"Imported from QuickBooks Online payment {payload.get('Id')}",
	}


def _payment_references(payload):
	"""Build Payment Entry allocation rows from a QBO Payment's ``LinkedTxn`` lines.

	QBO records which invoices a payment settles on each payment LINE's ``LinkedTxn``
	(``TxnType: "Invoice"``, ``TxnId``), with that line's ``Amount`` as the amount
	applied to it -- so a single payment covering three invoices carries three lines.
	The data was always in the cached ``QuickBooks Raw Payload``; it was simply never
	read, which is why every imported payment landed fully unallocated and A/R aging
	showed invoices outstanding regardless of what had been received against them
	(1,314 pre-2026 payments, $4,069,818.35).

	ONLY SUBMITTED Sales Invoices are referenced (``docstatus == 1``). ERPNext refuses
	to allocate a Payment Entry against a draft, and this integration deliberately
	imports invoices as drafts for review before they hit the GL -- so during a
	migration the invoice a payment settles usually does not exist in postable form
	yet. That ordering is almost certainly why allocation was never implemented at
	all. Rather than fail the payment, an unpostable reference is dropped and the
	payment imports unallocated; because the table is re-mapped on every sync, a
	re-sync after the invoice is submitted fills the allocation in. Do NOT relax this
	guard to "invoice exists": it converts a clean, correctable import into a hard
	ValidationError on every payment in the backlog.

	Allocations are summed per invoice, since ERPNext rejects the same reference
	twice, and a payment's top-level ``LinkedTxn`` (a Deposit that later swept it to
	the bank) is ignored -- only line-level Invoice links are allocations.
	"""
	allocated = {}
	for line in payload.get("Line") or []:
		amount = _to_amount(line.get("Amount"))
		for txn in line.get("LinkedTxn") or []:
			if txn.get("TxnType") != "Invoice":
				continue
			invoice = _linked_name("Invoice", "Sales Invoice", txn.get("TxnId"))
			if not invoice:
				continue
			if frappe.db.get_value("Sales Invoice", invoice, "docstatus") != 1:
				continue
			allocated[invoice] = allocated.get(invoice, 0) + amount
	return [
		{"reference_doctype": "Sales Invoice", "reference_name": invoice, "allocated_amount": amount}
		for invoice, amount in allocated.items()
		if amount
	]


def _map_journal_entry(payload, settings):
	"""Map a QBO JournalEntry to an ERPNext Journal Entry (debit/credit lines)."""
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		_journal_accounts(payload),
		f"Imported from QuickBooks Online Journal Entry {payload.get('DocNumber') or payload.get('Id')}",
	)


def _map_purchase(payload, settings):
	"""Map a QBO Purchase (Expense / Check / Credit Card charge) to a Journal Entry.

	A normal purchase credits the funding account (bank or credit card,
	``AccountRef``) and debits every expense line; a ``Credit`` (refund /
	credit-card credit) reverses both sides.

	QBO writes an expense line one of two ways and this maps both. An
	``AccountBasedExpenseLineDetail`` names its GL account on the line. An
	``ItemBasedExpenseLineDetail`` names only an Item, so the account comes from
	that Item's ERPNext Item Default (see ``_item_expense_account``) -- the same
	account ERPNext itself would fill in on a Purchase Invoice line, resolved
	explicitly here because a Journal Entry has no item rows to resolve it from.

	Item lines used to be dropped, which credited the funding account for the full
	total against a short debit and left the balance guard to park the whole
	transaction. An item line whose account still cannot be resolved is left out
	rather than booked somewhere plausible; the entry then fails the balance guard
	and parks, naming the item.
	"""
	is_credit = bool(payload.get("Credit"))
	total = _to_amount(payload.get("TotalAmt"))
	accounts = []
	source = _ledger_line(
		_resolve_account(settings, (payload.get("AccountRef") or {}).get("value")),
		debit=total if is_credit else 0,
		credit=0 if is_credit else total,
	)
	if source:
		accounts.append(source)
	for line in payload.get("Line") or []:
		detail = line.get("AccountBasedExpenseLineDetail") or {}
		amount = _to_amount(line.get("Amount"))
		row = _ledger_line(
			_resolve_account(settings, (detail.get("AccountRef") or {}).get("value")),
			debit=0 if is_credit else amount,
			credit=amount if is_credit else 0,
		)
		if row:
			accounts.append(row)
	accounts.extend(_purchase_item_ledger_lines(payload, settings.company, is_credit=is_credit))
	label = payload.get("PaymentType") or "Purchase"
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online {label} {payload.get('DocNumber') or payload.get('Id')}",
	)


def _map_transfer(payload, settings):
	"""Map a QBO Transfer to a Journal Entry (debit the destination, credit the source)."""
	amount = _to_amount(payload.get("Amount"))
	accounts = [
		_ledger_line(_resolve_account(settings, (payload.get("ToAccountRef") or {}).get("value")), debit=amount),
		_ledger_line(_resolve_account(settings, (payload.get("FromAccountRef") or {}).get("value")), credit=amount),
	]
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		[row for row in accounts if row],
		f"Imported from QuickBooks Online Transfer {payload.get('Id')}",
	)


def _supplier_payable_line(settings, ap_ref, total, supplier):
	"""Build a vendor JE's A/P debit line, tagged with the supplier as Party.

	ERPNext requires a Party on any Payable-account line; the QBO vendor is that
	party, so the journal posts and stays matchable against the bill it settles.
	The A/P account falls back to the company default payable (a ledger) when the
	payload omits an explicit reference.
	"""
	line = _ledger_line(_resolve_account(settings, ap_ref, "default_payable_account"), debit=total)
	if line:
		line["party_type"] = "Supplier"
		line["party"] = supplier
	return line


def _map_bill_payment(payload, settings):
	"""Map a QBO BillPayment to a Journal Entry (debit A/P, credit the funding account).

	The funds come from a bank account (Check) or a credit card (CreditCard); the
	A/P account falls back to the company default when the payload omits it and
	carries the vendor as Party so the Payable line is accepted.
	"""
	total = _to_amount(payload.get("TotalAmt"))
	supplier = _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value"))
	funding_ref = (
		(payload.get("CheckPayment") or {}).get("BankAccountRef")
		or (payload.get("CreditCardPayment") or {}).get("CCAccountRef")
		or {}
	).get("value")
	accounts = [
		_supplier_payable_line(settings, (payload.get("APAccountRef") or {}).get("value"), total, supplier),
		_ledger_line(_resolve_account(settings, funding_ref), credit=total),
	]
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		[row for row in accounts if row],
		f"Imported from QuickBooks Online Bill Payment {payload.get('DocNumber') or payload.get('Id')}",
	)


def _map_credit_card_payment(payload, settings):
	"""Map a QBO CreditCardPayment to a Journal Entry (debit the card, credit the bank)."""
	amount = _to_amount(payload.get("Amount") or payload.get("TotalAmt"))
	accounts = [
		_ledger_line(
			_resolve_account(settings, (payload.get("CreditCardAccountRef") or {}).get("value")), debit=amount
		),
		_ledger_line(_resolve_account(settings, (payload.get("BankAccountRef") or {}).get("value")), credit=amount),
	]
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		[row for row in accounts if row],
		f"Imported from QuickBooks Online Credit Card Payment {payload.get('Id')}",
	)


def _map_vendor_credit(payload, settings):
	"""Map a QBO VendorCredit to a Journal Entry (debit A/P, credit each expense line)."""
	total = _to_amount(payload.get("TotalAmt"))
	supplier = _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value"))
	accounts = []
	ap = _supplier_payable_line(settings, (payload.get("APAccountRef") or {}).get("value"), total, supplier)
	if ap:
		accounts.append(ap)
	for line in payload.get("Line") or []:
		detail = line.get("AccountBasedExpenseLineDetail") or {}
		row = _ledger_line(
			_resolve_account(settings, (detail.get("AccountRef") or {}).get("value")),
			credit=_to_amount(line.get("Amount")),
		)
		if row:
			accounts.append(row)
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online Vendor Credit {payload.get('DocNumber') or payload.get('Id')}",
	)


def _customer_receivable_line(settings, ar_ref, total, customer):
	"""Build a customer JE's A/R credit line, tagged with the customer as Party.

	The sell-side mirror of ``_supplier_payable_line``: ERPNext requires a Party on
	any Receivable-account line, and the QBO customer is that party, so the credit
	stays matchable against the invoices it offsets. The A/R account falls back to
	the company default receivable when the payload omits an explicit reference,
	which QBO usually does.
	"""
	line = _ledger_line(_resolve_account(settings, ar_ref, "default_receivable_account"), credit=total)
	if line:
		line["party_type"] = "Customer"
		line["party"] = customer
	return line


def _map_credit_memo(payload, settings):
	"""Map a QBO CreditMemo to a Journal Entry (credit A/R, debit each line's income account).

	A credit memo reduces what a customer owes, so it is the exact counterweight to
	the imported Sales Invoices. Leaving it in QuickBooks -- which is what happened
	until now, since CreditMemo had no mapper at all -- overstates imported A/R by
	the full value of every credit never brought across.

	Modelled as a Journal Entry, matching ``_map_vendor_credit`` rather than ERPNext's
	native credit note: a return Sales Invoice needs negative quantities and a
	``return_against`` link to the invoice being credited, and QBO supplies neither
	(its credit stands against the customer's balance, not a named invoice).
	"""
	total = _to_amount(payload.get("TotalAmt"))
	customer, _project = _resolve_customer_ref((payload.get("CustomerRef") or {}).get("value"))
	accounts = []
	receivable = _customer_receivable_line(
		settings, (payload.get("ARAccountRef") or {}).get("value"), total, customer
	)
	if receivable:
		accounts.append(receivable)
	accounts.extend(_sales_item_ledger_lines(payload, settings.company))
	# The A/R credit is TotalAmt, which INCLUDES tax, while the item lines are net of
	# it -- so a taxed credit memo needs its tax leg or it cannot balance.
	tax_line = _sales_tax_ledger_line(payload, settings)
	if tax_line:
		accounts.append(tax_line)
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online Credit Memo {payload.get('DocNumber') or payload.get('Id')}",
	)


def _map_refund_receipt(payload, settings):
	"""Map a QBO RefundReceipt to a Journal Entry (credit the refunding account, debit income).

	A refund receipt is a point-of-sale refund: QBO settles it immediately out of
	``DepositToAccountRef`` (the bank or cash account the money left), so unlike a
	CreditMemo it never touches A/R. Reversing the revenue and the cash is the whole
	entry.
	"""
	total = _to_amount(payload.get("TotalAmt"))
	accounts = []
	refunded_from = _ledger_line(
		_resolve_account(settings, (payload.get("DepositToAccountRef") or {}).get("value")), credit=total
	)
	if refunded_from:
		accounts.append(refunded_from)
	accounts.extend(_sales_item_ledger_lines(payload, settings.company))
	# The bank credit is TotalAmt, tax included; the item lines are net of it.
	tax_line = _sales_tax_ledger_line(payload, settings)
	if tax_line:
		accounts.append(tax_line)
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online Refund Receipt {payload.get('DocNumber') or payload.get('Id')}",
	)


def _sales_item_ledger_lines(payload, company):
	"""Build Journal Entry rows reversing a QBO sales transaction's item lines.

	The income side shared by ``_map_credit_memo`` and ``_map_refund_receipt``: each
	``SalesItemLineDetail`` line DEBITS the income account its Item posts to, undoing
	revenue that was credited when the sale was booked. The sell-side twin of
	``_purchase_item_ledger_lines``, down to omitting (never substituting an account
	for) a line that cannot be resolved, so the balance guard parks the entry instead
	of the ledger quietly absorbing a wrong-but-balanced posting.
	"""
	rows = []
	for line in payload.get("Line") or []:
		detail = line.get("SalesItemLineDetail")
		if not detail:
			continue
		row = _ledger_line(_item_line_income_account(detail, company), debit=_to_amount(line.get("Amount")))
		if not row:
			continue
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		rows.append(row)
	return rows


def _map_deposit(payload, settings):
	"""Map a QBO Deposit to a Journal Entry (debit the deposited-to account, credit sources).

	A bank deposit moves money into ``DepositToAccountRef`` from each line's source
	account (commonly Undeposited Funds), preserving QBO's clearing-account flow.
	"""
	total = _to_amount(payload.get("TotalAmt"))
	accounts = []
	deposit_to = _ledger_line(
		_resolve_account(settings, (payload.get("DepositToAccountRef") or {}).get("value")), debit=total
	)
	if deposit_to:
		accounts.append(deposit_to)
	for line in payload.get("Line") or []:
		detail = line.get("DepositLineDetail") or {}
		account = _resolve_account(settings, (detail.get("AccountRef") or {}).get("value"))
		# A deposit line that merely sweeps a customer payment into the bank carries a
		# LinkedTxn (to the Payment) and no AccountRef -- the money is moving out of
		# Undeposited Funds, where _map_payment_entry parked that receipt. Credit UF so
		# the entry balances and imports, instead of dropping the credit leg and parking
		# the deposit as unbalanced (the common case for QBO's grouped bank deposits).
		if not account and (line.get("LinkedTxn") or detail.get("PaymentMethodRef")):
			account = _undeposited_funds_account(settings)
		row = _ledger_line(account, credit=_to_amount(line.get("Amount")))
		if row:
			accounts.append(row)
	return _journal_entry_doc(
		settings,
		payload.get("TxnDate"),
		accounts,
		f"Imported from QuickBooks Online Deposit {payload.get('Id')}",
	)


def _map_quotation(payload, settings):
	"""Map a QBO Estimate to an ERPNext Quotation (to a Customer).

	A job's estimate resolves to the parent Customer (and its Project, when Quotation
	carries a ``project`` field) -- see ``_resolve_customer_ref``.
	"""
	currency, rate = _txn_currency(payload, settings)
	customer, project = _resolve_customer_ref((payload.get("CustomerRef") or {}).get("value"))
	price_list = _default_price_list(selling=True)
	list_currency, list_rate = _price_list_pair(price_list, currency, rate, settings)
	values = {
		"company": settings.company,
		"quotation_to": "Customer",
		"party_name": customer,
		"transaction_date": payload.get("TxnDate"),
		"currency": currency,
		"conversion_rate": rate,
		"selling_price_list": price_list,
		"price_list_currency": list_currency,
		"plc_conversion_rate": list_rate,
		"ignore_pricing_rule": 1,
		"items": _sales_items(payload),
	}
	if project and _has_field("Quotation", "project"):
		values["project"] = project
	return "Quotation", values


def _map_purchase_order(payload, settings):
	"""Map a QBO PurchaseOrder to an ERPNext Purchase Order (supplier + items)."""
	currency, rate = _txn_currency(payload, settings)
	txn_date = payload.get("TxnDate")
	# ERPNext requires a "Required By" (schedule_date) on the PO header and each line.
	# QBO POs carry no delivery date, so default it to the PO's DueDate, else its date.
	required_by = payload.get("DueDate") or txn_date
	items = _purchase_items(payload)
	for item in items:
		item.setdefault("schedule_date", required_by)
	return "Purchase Order", {
		"company": settings.company,
		"supplier": _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value")),
		"transaction_date": txn_date,
		"schedule_date": required_by,
		"currency": currency,
		"conversion_rate": rate,
		"ignore_pricing_rule": 1,
		"items": items,
	}


def _map_tax_code(payload, settings):
	"""Map a QBO TaxCode to an ERPNext Tax-type Account under Liability."""
	return "Account", {
		"account_name": payload.get("Name") or f"QBO TaxCode {payload.get('Id')}",
		"company": settings.company,
		"parent_account": _root_account_for_type("Liability", settings),
		"is_group": 0,
		"root_type": "Liability",
		"account_type": "Tax",
	}


def _map_term(payload, settings):
	"""Map a QBO Term to an ERPNext Payment Terms Template (single 100% term).

	QBO ``STANDARD`` terms are "net N days" (``DueDays`` after the invoice date);
	``DATE_DRIVEN`` terms ("due the Nth of the month") are approximated as due a
	number of days after the end of the invoice month. ERPNext requires a
	template's portions to sum to 100%, so one full-portion term row carries the
	schedule.
	"""
	name = payload.get("Name") or f"QBO Term {payload.get('Id')}"
	if payload.get("Type") == "DATE_DRIVEN":
		due_date_based_on = "Day(s) after the end of the invoice month"
		credit_days = int(_to_amount(payload.get("DayOfMonthDue")))
	else:
		due_date_based_on = "Day(s) after invoice date"
		credit_days = int(_to_amount(payload.get("DueDays")))
	return "Payment Terms Template", {
		"template_name": name,
		"terms": [
			{
				"due_date_based_on": due_date_based_on,
				"invoice_portion": 100,
				"credit_days": credit_days,
				"description": name,
			}
		],
	}


def _map_payment_method(payload, settings):
	"""Map a QBO PaymentMethod to an ERPNext Mode of Payment.

	QBO credit-card methods become a Bank-type mode; everything else defaults to
	Cash. The mode is enabled so it is immediately selectable on payments.
	"""
	return "Mode of Payment", {
		"mode_of_payment": payload.get("Name") or f"QBO Payment Method {payload.get('Id')}",
		"enabled": 1,
		"type": "Bank" if payload.get("Type") == "CREDIT_CARD" else "Cash",
	}


def _map_class(payload, settings):
	"""Map a QBO Class to an ERPNext Cost Center under the company's root.

	QBO tracking classes are the closest analogue to ERPNext cost centers. Parent
	classes (those with children) become group cost centers so their children can
	nest; a leaf class is a postable ledger cost center.
	"""
	return "Cost Center", {
		"cost_center_name": payload.get("Name"),
		"company": settings.company,
		"parent_cost_center": _qbo_parent_cost_center(payload, settings),
		"is_group": 1 if payload.get("_qbo_has_children") else 0,
	}


def _linked_name(qbo_entity_type: str, erpnext_doctype: str, qbo_id: str | None):
	"""Resolve a QBO reference id to the ERPNext record name it was mapped to.

	The bridge that lets transaction mappers point at already-imported masters
	(e.g. an Invoice's CustomerRef -> the ERPNext Customer). Returns None if the
	referenced entity has not been mapped yet.
	"""
	if not qbo_id:
		return None
	return frappe.db.get_value(
		"QuickBooks Sync Mapping",
		{"qbo_entity_type": qbo_entity_type, "qbo_id": str(qbo_id), "erpnext_doctype": erpnext_doctype},
		"erpnext_name",
	)


def _resolve_customer_ref(qbo_customer_id):
	"""Resolve a QBO ``CustomerRef`` to ``(erpnext_customer, project)``.

	A top-level QBO customer maps to an ERPNext Customer (``project`` None). A QBO job
	maps to an ERPNext Project (see ``_map_qbo_job_to_project``); its transactions bill
	to the project's parent Customer, tagged with the Project for job costing. Returns
	``(None, None)`` when the reference is unmapped. This is the customer-side
	counterpart to ``_linked_name`` and the bridge that keeps a job's invoices/payments
	attached to the real customer after jobs stopped being flat Customers.
	"""
	if not qbo_customer_id:
		return None, None
	# Top-level customers map straight to an ERPNext Customer (the common case).
	customer = _linked_name("Customer", "Customer", qbo_customer_id)
	if customer:
		return customer, None
	# A job maps to an ERPNext Project; bill its parent Customer + tag the Project.
	project = _linked_name("Customer", "Project", qbo_customer_id)
	if project:
		return frappe.db.get_value("Project", project, "customer"), project
	return None, None


def _default_or_none(doctype: str, name: str):
	"""Return ``name`` if that record exists in ``doctype``, else None."""
	return name if frappe.db.exists(doctype, name) else None


def _default_group(doctype: str):
	"""Return the group a new party is filed into: ``DEFAULT_PARTY_GROUP`` when it names an
	existing leaf of ``doctype``, else None -- and it is None by default.

	A NAME, never a lookup. This used to be ``frappe.db.get_value(doctype, {"is_group": 0},
	"name")`` -- "any leaf group" -- and on Frappe v16 a dict-filtered ``get_value`` with no
	``order_by`` sorts by ``creation`` **descending**, so "any" meant "the one somebody
	created most recently". Because the in-place update path re-applied every mapped
	value on each re-sync, each new Supplier Group anyone added became the group of all
	911 QBO-linked Suppliers on the next scheduled run: Staffing (the 2026-06-18 vendor
	import), then Event Decor (07-21), Encapsulant (08-19), Labels (09-09) and Garbage &
	Junk Removal (09-16, 906 rows); 466 Customers landed in "Government" the same way.
	The operations manager's call (2026-09-22): a wrong group is worse than no group, so the importer files a
	new party into no group at all (none of the three Links is ``reqd`` on v16) and leaves
	the choice to a person. ``apply_values`` skips a None, so nothing is written.
	"""
	if not DEFAULT_PARTY_GROUP:
		return None
	return DEFAULT_PARTY_GROUP if frappe.db.exists(doctype, DEFAULT_PARTY_GROUP) else None


def _select_option(doctype: str, fieldname: str, preferred):
	"""Return the first ``preferred`` value that is a valid option of a Select field.

	Property Setters can replace a field's options (e.g. Customer.customer_type
	-> Commercial/Residential/Partnership), making the stock value invalid. Falls
	back to the field's first option, else the first preference.
	"""
	try:
		field = frappe.get_meta(doctype).get_field(fieldname)
		options = [option.strip() for option in (field.options or "").split("\n") if option.strip()]
	except Exception:
		options = []
	for value in preferred:
		if value in options:
			return value
	return options[0] if options else preferred[0]


def _to_amount(value):
	"""Coerce a QBO numeric (str/None/number) to a float, defaulting to 0."""
	try:
		return float(value)
	except (TypeError, ValueError):
		return 0.0


def _company_value(settings, fieldname: str):
	"""Read a field off the configured ERPNext Company (e.g. a default account)."""
	if not settings.company:
		return None
	return frappe.db.get_value("Company", settings.company, fieldname)


def _company_currency(settings):
	"""Return the company's default currency (the home currency for postings)."""
	return _company_value(settings, "default_currency")


def _default_price_list(selling: bool = True):
	"""Return an enabled selling/buying Price List name, or None if none exists."""
	field = "selling" if selling else "buying"
	return frappe.db.get_value("Price List", {field: 1, "enabled": 1}, "name")


def _price_list_pair(price_list, currency, rate, settings):
	"""``(price_list_currency, plc_conversion_rate)`` for a document built in ``currency``
	at exchange rate ``rate``, as ERPNext itself would set them for ``price_list``.

	Both mappers that name a Price List (Sales Invoice, Quotation) used to send the
	document's own currency and a rate of 1. That is right only where the Price List is in
	the document's currency and that is the company's. Read in erpnext v16.54.0:

	* ``AccountsController.set_price_list_currency`` runs on every save
	  (``set_missing_values``) and replaces ``price_list_currency`` with the Price List's
	  own currency. A document in another currency therefore never held what was mapped,
	  and *Refresh draft* could not come back Clean on it.
	* The same function sets ``plc_conversion_rate`` to 1 when that currency is the
	  company's, and otherwise keeps a rate it is given. So a Price List in a foreign
	  currency, on a document in that currency, kept the mapped 1: "one unit of it is one
	  unit of company currency". ``get_item_details.get_price_list_rate`` multiplies an
	  Item Price by that rate for any line that carries no list price, which is every
	  line a person adds to the draft by hand.

	What ERPNext does **not** do is convert a list price a line already carries. A line's
	``price_list_rate`` is in the document's currency, ``set_missing_item_details`` leaves a
	value that is not None alone, and ``calculate_item_values`` only derives
	``base_price_list_rate`` from it. So the pair ``_priced_line`` sets stays equal through
	a save in any currency, and this function is about the header alone.

	Three cases, the first being every document on a single-currency site:

	* The Price List is in the company's currency: that currency, 1.
	* It is in the document's (foreign) currency: that currency, and the document's own
	  exchange rate, which is what the Desk sets when the two currencies match.
	* It is in any other currency, neither the company's nor the document's: that
	  currency and **no rate**. A document in the company's own currency on a foreign Price
	  List is this case too. QuickBooks states no rate for the list's currency and this
	  module does not guess one. On a create the preflight parks the document for a missing
	  ``plc_conversion_rate``, on purpose (the old code sent the document's currency and 1
	  here, which made ERPNext look a rate up for itself); on *Refresh draft* the draft
	  keeps the rate it has.

	With no Price List, or one whose currency cannot be read, ERPNext leaves the pair as
	sent, and the document's own currency is the only one there is to name.

	Both fields are ``BUILD_ONLY_FIELDS``. The buy-side mappers name no Price List:
	ERPNext takes the supplier's or the Buying Settings default and derives the pair.
	"""
	list_currency = (frappe.db.get_value("Price List", price_list, "currency") if price_list else None) or currency
	if list_currency == _company_currency(settings):
		return list_currency, 1
	if list_currency == currency:
		return list_currency, rate
	return list_currency, None


def _txn_currency(payload, settings):
	"""Resolve a transaction's (currency, conversion_rate) from its QBO CurrencyRef.

	Falls back to the company currency and a rate of 1 -- the common case for a
	single-currency company, where every QBO transaction is in the home currency.
	"""
	currency = (payload.get("CurrencyRef") or {}).get("value") or _company_currency(settings)
	rate = _to_amount(payload.get("ExchangeRate")) or 1
	return currency, rate


GENERAL_LEDGER_SUFFIX = "- General"


def _ledger_for_posting(account):
	"""Redirect a GROUP Account to the ``- General`` ledger child it posts through.

	QuickBooks lets you post to an account that also has sub-accounts; ERPNext does
	not -- it refuses to submit a Journal Entry whose line names a group account.
	QBO genuinely booked money at the parent level and the source carries no
	finer-grained truth to recover, so each affected parent gets one ledger child
	named ``<parent> - General`` that means exactly "posted at this level in
	QuickBooks", leaving the parent's rollup identical to the penny.

	This redirect is what stops the data migration undoing itself. Those Journal
	Entries import as DRAFTS and stay re-syncable indefinitely, so without it the
	next CDC poll that touches one rewrites the line straight back to the group
	parent -- silently reverting the remap. Every path where a QBO account reference
	becomes a POSTING account goes through here (see ``_resolve_account``,
	``_journal_accounts``, ``_item_expense_account``, ``_item_income_account``);
	paths that merely test whether a QBO account is mapped, or that pick a PARENT for
	a new account, deliberately do not -- a group is the right answer there.

	Returns None when the parent has no ``- General`` child, which parks the
	transaction via the existing balance guard. That is the intended failure: this
	function never CREATES the child, because a mapper that writes to the chart of
	accounts while transforming a payload would invent ledger structure mid-import.
	A wrong-but-balanced entry posts and is never looked at again; a parked one gets
	fixed.
	"""
	if not account:
		return None
	if not frappe.db.get_value("Account", account, "is_group"):
		return account
	return frappe.db.get_value(
		"Account",
		{
			"parent_account": account,
			"is_group": 0,
			"account_name": ["like", f"%{GENERAL_LEDGER_SUFFIX}"],
		},
		"name",
		order_by="name asc",
	)


def _resolve_account(settings, qbo_id, company_default_field: str | None = None):
	"""Resolve a QBO account reference to an ERPNext posting Account name.

	Prefers the account the QBO id was mapped to; when the payload omits the ref
	(QBO often leaves A/P implicit) an optional Company default field is used as a
	fallback. Returns None when neither resolves -- the caller's balance guard
	then routes the transaction to manual review.

	Whichever of the two answers wins is then put through ``_ledger_for_posting``,
	so a QBO account that maps onto a GROUP account resolves to its ``- General``
	ledger child rather than to something ERPNext will refuse to submit.
	"""
	account = _linked_name("Account", "Account", qbo_id)
	if not account and company_default_field:
		account = _company_value(settings, company_default_field)
	return _ledger_for_posting(account)


def _undeposited_funds_account(settings):
	"""Resolve the company's Undeposited Funds clearing account, or None.

	QBO routes a customer payment with no explicit ``DepositToAccountRef`` into
	Undeposited Funds, and a later Deposit sweeps it to a bank. Both legs --
	``_map_payment_entry`` (the receipt) and ``_map_deposit`` (the sweep) -- post to
	this account so it nets to zero. Matched by QBO's standard account name (the
	importer preserves QBO names), scoped to the configured company. Returns None
	when it isn't imported, leaving the caller to fall back or drop the line.
	"""
	return frappe.db.get_value(
		"Account",
		{"company": settings.company, "account_name": "Undeposited Funds", "is_group": 0},
		"name",
	)


def _ledger_line(account, debit=0, credit=0):
	"""Build one Journal Entry account row, or None if it carries no posting.

	Returns None when the account didn't resolve, or when both debit and credit are
	zero -- QBO emits $0 placeholder lines (e.g. an "Amount Paid" row) that ERPNext
	rejects with "Both Debit and Credit values cannot be zero". A zero line adds
	nothing to the entry, so dropping it is safe and keeps it balanced.
	"""
	if not account:
		return None
	debit_amount = _to_amount(debit)
	credit_amount = _to_amount(credit)
	if debit_amount == 0 and credit_amount == 0:
		return None
	return {
		"account": account,
		"debit_in_account_currency": debit_amount,
		"credit_in_account_currency": credit_amount,
	}


def _journal_entry_doc(settings, posting_date, accounts, remark):
	"""Assemble the ``(\"Journal Entry\", values)`` tuple shared by the JE mappers."""
	return "Journal Entry", {
		"company": settings.company,
		"posting_date": posting_date,
		"accounts": accounts,
		"remark": remark,
	}


def _qbo_parent_account(payload, settings):
	"""Resolve an Account's parent: the mapped QBO ParentRef, else the root for its type."""
	parent_ref = payload.get("ParentRef") or {}
	parent_qbo_id = parent_ref.get("value")
	if parent_qbo_id:
		parent = _linked_name("Account", "Account", parent_qbo_id)
		if parent:
			return parent
	return _root_account_for_type(_account_root_type(payload.get("AccountType")), settings)


def _ensure_group_parent(erpnext_doctype: str, values: dict):
	"""Promote a ledger parent Account to a group so a child can be written under it.

	QBO parent accounts auto-linked to pre-existing chart-of-accounts leaves stay
	ledgers, and ERPNext then rejects every child with "Parent account ... can
	not be a ledger".

	A parent that has been **posted to**, or that **a mapping already links**, is never
	promoted: ``upsert_entity`` preflights both cases to manual review before reaching here (see
	``_blocked_unpromotable_parent``, which carries the reasoning). The check is
	repeated anyway because this is the function that clears ``account_type``,
	and an account with GL entries is one where clearing it loses real meaning —
	a guard belongs next to the write it guards, not only at the gate upstream.
	"""
	if erpnext_doctype != "Account":
		return
	parent_name = values.get("parent_account")
	if not parent_name:
		return
	is_group = frappe.db.get_value("Account", parent_name, "is_group")
	if is_group is None or int(is_group):
		return
	if frappe.db.get_value("GL Entry", {"account": parent_name}):
		return
	# Nor a parent the sync has linked (v1.800.0): the preflight parks that child too
	# (``_blocked_unpromotable_parent``), and the check is repeated for the same reason
	# the one above is -- this is the function that would save the linked record.
	if other_mapping_linking("Account", parent_name):
		return
	parent = frappe.get_doc("Account", parent_name)
	parent.is_group = 1
	# ERPNext refuses the conversion while an Account Type is set; groups never
	# receive postings, so the type is informational and safe to drop.
	parent.account_type = None
	parent.save(ignore_permissions=True)


def _clear_account_type_for_group_conversion(erpnext_doctype: str, doc) -> bool:
	"""Drop Account Type when an existing ledger Account is being made a group.

	ERPNext blocks the ledger->group conversion while an Account Type is set
	("Cannot covert to Group because Account Type is selected.", account.py's
	``validate_group_or_ledger``). Returns True when it cleared the field so the
	caller can drop ``account_type`` from the QBO-owned values it records.
	"""
	if erpnext_doctype != "Account" or not doc.get("is_group") or not doc.get("account_type"):
		return False
	was_group = frappe.db.get_value("Account", doc.name, "is_group")
	if was_group is None or int(was_group):
		return False
	doc.account_type = None
	return True


def _keep_account_as_group(erpnext_doctype: str, doc) -> bool:
	"""Force an Account to stay a group when ERPNext already has children under it.

	QBO can report an account as a leaf (``is_group`` 0) while the linked ERPNext
	account is the parent of other accounts -- common for the A/R and A/P control
	accounts, which carry Debtors/Creditors sub-ledgers that don't exist in QBO.
	Writing it as a ledger trips account.py's "Account with child nodes cannot be
	set as ledger" and fails the sync on every run. Force ``is_group`` back on (a
	no-op conversion, since the record is already a group) and report it so the
	caller records the corrected value. Returns True when it kept it a group.
	"""
	if erpnext_doctype != "Account" or doc.get("is_group"):
		return False
	if not frappe.db.exists("Account", {"parent_account": doc.name}):
		return False
	doc.is_group = 1
	return True


def _drop_self_parent_account(erpnext_doctype: str, values: dict, name: str):
	"""Clear a ``parent_account`` that points at the account itself (root accounts).

	A QBO top-level account has no ParentRef, so the mapper falls back to the root
	group for its type -- which, when the account *is* that root (e.g. an Income
	root linked to the QBO income parent), resolves to itself. ERPNext rejects an
	account that is its own parent, so drop it and let the account stay a root.
	"""
	if erpnext_doctype == "Account" and name and values.get("parent_account") == name:
		values.pop("parent_account", None)


def _protect_existing_project_title(erpnext_doctype: str, values: dict, doc):
	"""Never let a QBO job's DisplayName overwrite an existing Project's title.

	A QBO job links to its ERPNext Project by ``PRJ-###`` number; the Project's
	``project_name`` is the human-curated title and QBO is only secondary to it. The
	create / auto-link paths already fill it only when blank, but the in-place *update*
	path applies every mapped value -- which re-clobbered the title with the job's
	prefixed DisplayName ("PRJ-00581 Myers Mortuary") on every re-sync (this is the bug
	that prefixed ~377 project titles). Drop ``project_name`` from the values when the
	Project already has one, so the title is set once (on create) and then owned by
	ERPNext: it is excluded from conflict detection, the field write and the owned-field
	snapshot alike.
	"""
	if erpnext_doctype == "Project" and "project_name" in values and (doc.get("project_name") or "").strip():
		values.pop("project_name", None)


def _drop_party_groups_on_update(erpnext_doctype: str, values: dict, doc):
	"""An update never carries a party's group / territory -- whatever the record holds.

	QuickBooks carries no supplier group, customer group or territory; ``_map_supplier``
	and ``_map_customer`` can at most supply a create-time default (none, today -- see
	``DEFAULT_PARTY_GROUP``). The in-place update path applies every mapped value, so a
	default was re-written onto every already-linked Supplier and Customer on every
	re-sync -- and while the default was "whichever leaf is newest" (see
	``_default_group``), that moved all 911 QBO-linked Suppliers en bloc each time somebody
	added a Supplier Group. Drop each of the ``ERPNEXT_OWNED_PARTY_FIELDS`` from ``values``
	on every update, a blank record included: a person clearing a group means "no group",
	not "fill it for me" (the operations manager, 2026-09-22), so the fields are ERPNext's from the moment the
	record exists -- excluded from conflict detection, the field write and the owned-field
	snapshot alike. Same shape as ``_protect_existing_project_title``; ``doc`` is accepted
	for that symmetry and left unread.
	"""
	for fieldname in ERPNEXT_OWNED_PARTY_FIELDS.get(erpnext_doctype, ()):
		values.pop(fieldname, None)


def _heal_invalid_owned_selects(doc, values: dict) -> list[str]:
	"""Replace a record's invalid Select values with the (valid) value we mapped.

	When auto-linking to a pre-existing record, a Select field can hold a value
	that is no longer valid -- e.g. a site re-customized Customer's "Account Type"
	options from Company/Individual to Commercial/Residential/Partnership, leaving
	old records storing "Company". ``apply_blank_values`` leaves the (non-blank)
	stale value in place, and the whole-document re-validation on save then rejects
	it. For each field we map that is a Select whose current value is non-empty and
	no longer a valid option, overwrite it with our mapped value when that value is
	itself valid. Returns the healed fieldnames so the caller records ownership.
	"""
	try:
		meta = frappe.get_meta(doc.doctype)
	except Exception:
		return []
	get_field = getattr(meta, "get_field", None)
	if not callable(get_field):
		return []
	healed = []
	for fieldname, value in values.items():
		if value is None or isinstance(value, list):
			continue
		field = get_field(fieldname)
		if not field or getattr(field, "fieldtype", None) != "Select":
			continue
		options = [option.strip() for option in (field.options or "").split("\n") if option.strip()]
		current = doc.get(fieldname)
		if current in (None, "") or current in options:
			continue
		if value in options:
			doc.set(fieldname, value)
			healed.append(fieldname)
	return healed


def _heal_invalid_urls(doc) -> list[str]:
	"""Prepend a scheme to scheme-less URL fields so ERPNext's URL validation passes.

	A pre-existing Customer/Supplier (or one whose QBO ``WebAddr`` was a bare domain)
	can carry a ``website`` like ``www.fountainpeople.com`` with no ``http(s)://``.
	ERPNext re-validates every URL-type field on save and rejects the scheme-less value
	("'...' is not a valid URL"), parking the record -- which then cascades (that
	vendor's bill payments can no longer resolve a supplier party). Returns the healed
	fieldnames.

	**The implementation moved to ``crm_enhancements.website_cleanup`` in v1.324.0** and
	this is now a one-line delegation. The same defect turned out to be freezing 399
	desk records that the sync never touches, so the fix had to exist as a doc_event
	too -- and two copies of "what counts as a fixable URL" would eventually disagree
	about a record one of them had already rewritten. The name is kept because it is
	what the v1.36.0 changelog entry and the comment in ``_map_and_link`` refer to.
	"""
	from erpnext_enhancements.crm_enhancements.website_cleanup import heal_url_fields

	return heal_url_fields(doc)


def _save_or_manual_review(entity_type: str, qbo_id: str, payload: dict, erpnext_doctype: str, doc):
	"""Save a linked/updated ERPNext doc, routing its own validation failure to review.

	An auto-linked or previously synced ERPNext record can carry pre-existing data
	the QBO sync never set -- a website saved without a scheme, a Select value left
	invalid by a later field re-customization, a posting date outside any fiscal
	year. ERPNext re-validates the whole document on save, so such latent data fails
	the save and (via the failed-sync retry loop) re-errors on every run. Park the
	record for manual review with the validation message instead of aborting and
	endlessly re-logging. Concurrency errors (``TimestampMismatchError``) are
	re-raised so the normal retry path can handle them. Returns a manual_review
	action dict on a handled ValidationError, or None when the save succeeds.
	"""
	return _persist_or_manual_review(entity_type, qbo_id, payload, erpnext_doctype, doc, insert=False)


def _insert_or_manual_review(entity_type: str, qbo_id: str, payload: dict, erpnext_doctype: str, doc):
	"""Insert a brand-new ERPNext doc, routing its validation failure to manual review.

	The create-path twin of ``_save_or_manual_review``. A freshly mapped record can
	still fail ERPNext's own validation on insert -- most commonly a transaction
	(Quotation/Invoice/Journal Entry/...) whose QBO ``TxnDate`` falls outside every
	configured ERPNext Fiscal Year (``FiscalYearError``, a ValidationError subclass:
	e.g. a 2022 estimate on a company whose earliest Fiscal Year is 2025). Without
	this the insert raises, the record is logged as a hard failure, and -- because
	the failed run is retried -- it re-fails on every pass, which is exactly the
	cascade that buried CDC. Parking it for manual review keeps one bad record from
	failing the whole batch.
	"""
	return _persist_or_manual_review(entity_type, qbo_id, payload, erpnext_doctype, doc, insert=True)


def _persist_or_manual_review(entity_type: str, qbo_id: str, payload: dict, erpnext_doctype: str, doc, *, insert: bool):
	"""Insert/save ``doc``; on a ValidationError park it for manual review, else None.

	Shared body of ``_save_or_manual_review`` (save) and ``_insert_or_manual_review``
	(insert). ``TimestampMismatchError`` (a transient concurrency error) is re-raised
	so the caller's retry path handles it rather than mis-parking a good record.

	**An insert whose docname is already taken is parked too (v1.840.1).** Frappe raises
	``DuplicateEntryError`` for a primary-key collision, and that is a ``NameError`` in
	frappe's hierarchy, not a ``ValidationError``, so it went straight past the catch
	below. ``safe_upsert`` then failed the record, one failed record fails the CDC run,
	and ``last_cdc_sync`` advances only on a Completed run: every 20-minute poll replayed
	the same window and failed on the same record until a person stepped in. The
	common way in is a QuickBooks record renamed after it was imported -- its ERPNext
	docname keeps the first name -- followed by a new QuickBooks record under the old
	name. The sync is link-only (v1.800.0), so it neither renames the existing record
	nor invents a new name: it parks this one and says which record holds the name
	(``_name_collision_reason``). The save path is untouched: an UPDATE cannot collide on
	the primary key, and a save that raises it anyway is re-raised as before.
	"""
	# Normalise any scheme-less URL the record carries (typically a pre-existing
	# Customer/Supplier website) so the whole-doc re-validation doesn't reject it.
	_heal_invalid_urls(doc)
	# When re-saving an EXISTING record (update / auto-link), don't fail on a
	# pre-existing invalid Link the sync doesn't manage -- e.g. a Project's
	# ``custom_project_owner`` ("Project Manager", a Link to Employee) left holding a
	# stale email by an earlier import. ERPNext re-validates every link on save, so
	# that latent data raises "Could not find Project Manager: <email>" and re-parks
	# the record on every run. ``ignore_links`` leaves the bad value untouched (for
	# separate cleanup) rather than blocking the sync; the sync's own links are already
	# resolved to real records via ``_linked_name``, so nothing unvalidated slips in.
	# Inserts (brand-new records) still validate links normally.
	if not insert:
		doc.flags.ignore_links = True
	try:
		if insert:
			doc.insert(ignore_permissions=True)
		else:
			doc.save(ignore_permissions=True)
		return None
	except frappe.exceptions.TimestampMismatchError:
		raise
	except frappe.exceptions.ValidationError as exc:
		message = str(exc) or ("Validation failed on insert" if insert else "Validation failed on save")
		save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, [message])
		return {
			"action": "manual_review",
			"doctype": erpnext_doctype,
			"name": getattr(doc, "name", None),
			"qbo_id": qbo_id,
			"reason": message,
		}
	except Exception as exc:
		if not insert or not _is_own_name_collision(exc, erpnext_doctype, doc):
			raise
		# Parking returns normally, so ``safe_upsert`` releases its savepoint instead of rolling
		# back to it: what was written for this record before its INSERT is now KEPT, where the
		# old failure undid it. That is ``_ensure_group_parent`` promoting a ledger parent
		# Account to a group, the naming-series counter ``set_new_name`` advanced, and whatever a
		# ``before_insert`` / ``validate`` hook wrote -- ERPNext's Account ``validate`` copies a
		# new account into child companies (``validate_root_company_and_sync_account_to_children``,
		# v16.60.0), which cannot fire on production's single company. The ValidationError park
		# above has always kept the same writes, so this is not a new kind of exposure.
		message = _name_collision_reason(entity_type, qbo_id, erpnext_doctype, doc)
		save_manual_review_mapping(entity_type, qbo_id, payload, erpnext_doctype, [message])
		return {
			"action": "manual_review",
			"doctype": erpnext_doctype,
			"name": doc.name,
			"qbo_id": qbo_id,
			"reason": message,
		}


def _is_own_name_collision(exc, erpnext_doctype: str, doc) -> bool:
	"""True only for the ``DuplicateEntryError`` of ``doc``'s own row.

	Frappe raises it from ``db_insert`` as ``DuplicateEntryError(doctype, name, error)``
	(``frappe/model/document.py``, read at v16.60.2). The parent row is inserted first and
	its child rows after it, so a collision that names a different doctype or name is one
	the parent row already landed before: parking that would leave the new record in the
	transaction with no mapping (``safe_upsert``'s savepoint is rolled back only on a
	raise), which is the silent duplicate the savepoint exists to prevent. Those stay
	raised, and so does anything that does not carry the arguments this expects. Looked
	up with ``getattr``, as ``attachments._is_duplicate_row`` does, so a frappe stub that
	lacks the class is a plain "no".
	"""
	duplicate = getattr(frappe.exceptions, "DuplicateEntryError", None)
	if not duplicate or not isinstance(exc, duplicate):
		return False
	name = getattr(doc, "name", None)
	args = getattr(exc, "args", None) or ()
	return bool(name) and len(args) >= 2 and args[0] == erpnext_doctype and args[1] == name


def _name_collision_reason(entity_type: str, qbo_id: str, erpnext_doctype: str, doc) -> str:
	"""The manual-review note for a create whose ERPNext name is already taken.

	Names the record that holds the name and, when a QuickBooks Sync Mapping links it, the
	QuickBooks record it belongs to: that is the whole diagnosis a person needs, and the
	name alone does not give it, because a record renamed in QuickBooks still shows its
	first name in ERPNext. ``other_mapping_linking`` is the same lookup the auto-link and
	parent-promotion guards use (``erpnext_doctype`` + ``erpnext_name``, this record's own
	mapping and a job consolidated onto a Customer not counted). It does count a mapping
	marked ``deleted``, and the note says so.

	A record named from a counter is another story: there a collision almost always means
	the series is behind the records that already exist (an import that wrote names
	without moving the counter), not that QuickBooks renamed anything. So that note
	stays generic and does not tell anyone to rename the record holding the name.
	"""
	name = doc.name
	other = other_mapping_linking(erpnext_doctype, name, entity_type, qbo_id)
	holder = ""
	if other:
		holder = f"QuickBooks {getattr(other, 'qbo_entity_type', '')} {getattr(other, 'qbo_id', '')}"
		if cint(getattr(other, "deleted", 0)):
			holder += " (deleted in QuickBooks)"
	if _named_by_series(erpnext_doctype, doc):
		linked = f" by the {erpnext_doctype} linked to {holder}" if holder else ""
		return (
			f"Cannot create {erpnext_doctype} '{name}': the name is already taken{linked}. This "
			f"{erpnext_doctype} was named from a naming series, so the series counter is probably behind "
			f"the records that already exist. Check the naming series, or rename the existing record, "
			f"then retry this record."
		)
	if holder:
		return (
			f"Cannot create {erpnext_doctype} '{name}': that name is already taken by the "
			f"{erpnext_doctype} linked to {holder}. A QuickBooks record renamed after it was imported "
			f"keeps its first name in ERPNext, so a new QuickBooks record under the old name collides with "
			f"it. The sync does not rename records: rename '{name}' in ERPNext to match QuickBooks, then "
			f"retry this record."
		)
	return (
		f"Cannot create {erpnext_doctype} '{name}': a {erpnext_doctype} with that name already exists "
		f"and no QuickBooks record is linked to it. If it is the same record as this QuickBooks "
		f"{entity_type}, link the two on the Record Matching page; if not, rename one of them, then "
		f"retry this record."
	)


def _named_by_series(erpnext_doctype: str, doc) -> bool:
	"""Whether ``doc`` took its name from a counter rather than from its own data.

	Two shapes: a ``naming_series`` whose fixed prefix (the text before its first ``.``,
	``#`` or ``{``) begins the name -- ``ACC-JV-.YYYY.-`` naming ``ACC-JV-2026-00012`` -- or a
	DocType ``autoname`` with a ``#`` counter in it. The prefix check is what keeps a
	field-named record out: Item and Customer carry a ``naming_series`` default even when
	they are named by item code or customer name, so the field being set proves nothing on
	its own. An unreadable meta is a "no", which falls back to the ordinary note.
	"""
	name = str(getattr(doc, "name", "") or "")
	getter = getattr(doc, "get", None)
	series = str((getter("naming_series") if callable(getter) else getattr(doc, "naming_series", None)) or "")
	prefix = re.split(r"[.#{]", series, maxsplit=1)[0]
	if prefix and name.startswith(prefix):
		return True
	try:
		autoname = str(getattr(frappe.get_meta(erpnext_doctype), "autoname", "") or "")
	except Exception:
		return False
	return "#" in autoname


def _root_account_for_type(root_type, settings):
	"""Return the company's group account for a root type (Asset/Liability/...)."""
	if not root_type:
		return None
	accounts = frappe.get_all(
		"Account",
		filters={"company": settings.company, "is_group": 1, "root_type": root_type},
		fields=["name"],
		limit_page_length=1,
	)
	return accounts[0].name if accounts else None


def _qbo_parent_cost_center(payload, settings):
	"""Resolve a Class's parent Cost Center: the mapped ParentRef, else the root."""
	parent_qbo_id = (payload.get("ParentRef") or {}).get("value")
	if parent_qbo_id:
		parent = _linked_name("Class", "Cost Center", parent_qbo_id)
		if parent:
			return parent
	return _root_cost_center(settings)


def _root_cost_center(settings):
	"""Return the company's root (group) Cost Center, or None.

	The root carries no parent; falls back to the lowest-``lft`` group cost center
	so a non-standard parent value (``""`` vs NULL) still resolves.
	"""
	if not settings.company:
		return None
	root = frappe.db.get_value(
		"Cost Center", {"company": settings.company, "is_group": 1, "parent_cost_center": ""}, "name"
	)
	if root:
		return root
	roots = frappe.get_all(
		"Cost Center",
		filters={"company": settings.company, "is_group": 1},
		fields=["name"],
		order_by="lft asc",
		limit_page_length=1,
	)
	return roots[0].name if roots else None


def _payment_party(payload):
	"""Resolve a payment's party: a mapped Customer (a job resolves to its parent
	Customer), else a mapped Vendor, else (None, None)."""
	customer, _project = _resolve_customer_ref((payload.get("CustomerRef") or {}).get("value"))
	if customer:
		return "Customer", customer
	vendor = _linked_name("Vendor", "Supplier", (payload.get("VendorRef") or {}).get("value"))
	if vendor:
		return "Supplier", vendor
	return None, None


def _account_root_type(qbo_account_type):
	"""Translate a QBO AccountType to an ERPNext root_type (Asset/Liability/...)."""
	root_type_map = {
		"Bank": "Asset",
		"Accounts Receivable": "Asset",
		"Fixed Asset": "Asset",
		"Other Current Asset": "Asset",
		"Other Asset": "Asset",
		"Accounts Payable": "Liability",
		"Credit Card": "Liability",
		"Other Current Liability": "Liability",
		"Long Term Liability": "Liability",
		"Equity": "Equity",
		"Income": "Income",
		"Other Income": "Income",
		"Expense": "Expense",
		"Other Expense": "Expense",
		"Cost of Goods Sold": "Expense",
	}
	return root_type_map.get(qbo_account_type)


def _account_type(qbo_account_type):
	"""Translate a QBO AccountType to an ERPNext account_type (Bank/Receivable/...).

	QBO "Credit Card" accounts are deliberately left untyped (a plain Liability
	ledger). ERPNext has no Credit Card account type, and typing them "Payable"
	makes ERPNext demand a Party on every journal line that funds a purchase or
	bill payment from the card -- which a credit-card liability has none -- so the
	transaction can't post. An untyped liability ledger books freely.
	"""
	account_type_map = {
		"Bank": "Bank",
		"Accounts Receivable": "Receivable",
		"Accounts Payable": "Payable",
		"Fixed Asset": "Fixed Asset",
		"Expense": "Expense Account",
		"Other Expense": "Expense Account",
		"Income": "Income Account",
		"Other Income": "Income Account",
		"Cost of Goods Sold": "Cost of Goods Sold",
	}
	return account_type_map.get(qbo_account_type)


# ---------------------------------------------------------------------------
# Per-entity matchers: locate a pre-existing ERPNext record to link a QBO
# master entity to, returning a {status: matched|ambiguous, ...} dict (with a
# confidence score) or None. Used by find_existing_match during upsert and by
# the dashboard "Link Existing Records" preview.
# ---------------------------------------------------------------------------


def _match_account(payload, settings):
	"""Match a QBO Account by name + company."""
	return _single_or_ambiguous(
		"Account",
		{"account_name": payload.get("Name"), "company": settings.company},
		"account_name + company",
		payload,
		confidence=95,
	)


def _match_tax_code(payload, settings):
	"""Match a QBO TaxCode to an Account by tax-account name + company."""
	return _single_or_ambiguous(
		"Account",
		{
			"account_name": payload.get("Name") or f"QBO TaxCode {payload.get('Id')}",
			"company": settings.company,
		},
		"tax account name + company",
		payload,
		confidence=90,
	)


def _match_customer(payload, settings):
	"""Match a QBO Customer by display name, then company name, then email (descending confidence)."""
	name = _display_name(payload)
	email = (payload.get("PrimaryEmailAddr") or {}).get("Address")
	for filters, rule, confidence in [
		({"customer_name": name}, "customer_name", 95),
		({"customer_name": payload.get("CompanyName")}, "company_name", 90),
	]:
		match = _single_or_ambiguous("Customer", filters, rule, payload, confidence=confidence)
		if match:
			return match
	if email and _has_field("Customer", "email_id"):
		return _single_or_ambiguous("Customer", {"email_id": email}, "email_id", payload, confidence=85)
	return None


def _match_project(payload, settings):
	"""Match a QBO job to an existing ERPNext Project, by its ``PRJ-###`` number first.

	Sapphire's QBO jobs are named after ERPNext projects (e.g. ``PRJ-401 ...``), so the
	number links the bulk of them to the existing project. ERPNext ids are zero-padded
	(``PRJ-00401``), which ``_prj_number`` normalises, so the regexp matches both
	``name`` and ``project_name``, and ``custom_former_name`` for a job since renamed to
	SRV-/EVT-. A unique hit is a high-confidence match; multiple
	hits are ambiguous (manual review). With no number it falls back to an exact
	``project_name`` under the resolved parent customer.
	"""
	leaf = payload.get("DisplayName") or _display_name(payload)
	number = _prj_number(leaf)
	if number:
		# ``number`` is digits-only (from _prj_number); the pattern is bound as a
		# parameter, never string-built into the SQL. The boundary keeps "401" from
		# matching "4010".
		# A Service or Events job renamed from PRJ- to SRV-/EVT- (v1.899.0,
		# project_enhancements/job_number_rename.py) keeps its PRJ number in
		# custom_former_name, and QuickBooks still names the job after it.
		former = " or custom_former_name regexp %(pat)s" if _has_field("Project", "custom_former_name") else ""
		names = [
			row.name
			for row in frappe.db.sql(
				f"""select name from `tabProject`
				   where name regexp %(pat)s or project_name regexp %(pat)s{former}""",
				{"pat": f"PRJ-?0*{number}([^0-9]|$)"},
				as_dict=True,
			)
		]
		names = list(dict.fromkeys(names))
		if len(names) == 1:
			return {"status": "matched", "name": names[0], "rule": "prj_number", "confidence": 95}
		if len(names) > 1:
			return {
				"status": "ambiguous",
				"reason": "prj_number",
				"candidates": [{"doctype": "Project", "name": name} for name in names],
				"qbo_name": leaf,
			}
	# No PRJ number: only match on the exact title scoped to the resolved parent
	# Customer. If that parent isn't mapped yet, do NOT fall back to a title-only lookup
	# -- _single_or_ambiguous would drop the empty customer filter and could mislink to a
	# same-named project under a different customer. Return None so the job defers to
	# manual review (validate_mapped_values' unlinked-Project guard) instead of
	# mislinking or creating an orphan.
	customer = _top_level_customer(payload, settings)
	if not customer:
		return None
	return _single_or_ambiguous(
		"Project",
		{"project_name": leaf, "customer": customer},
		"project_name + customer",
		payload,
		confidence=90,
	)


def _match_supplier(payload, settings):
	"""Match a QBO Vendor by supplier name, then company name, then email."""
	name = _display_name(payload)
	email = (payload.get("PrimaryEmailAddr") or {}).get("Address")
	for filters, rule, confidence in [
		({"supplier_name": name}, "supplier_name", 95),
		({"supplier_name": payload.get("CompanyName")}, "company_name", 90),
	]:
		match = _single_or_ambiguous("Supplier", filters, rule, payload, confidence=confidence)
		if match:
			return match
	if email and _has_field("Supplier", "email_id"):
		return _single_or_ambiguous("Supplier", {"email_id": email}, "email_id", payload, confidence=85)
	return None


def _match_item(payload, settings):
	"""Match a QBO Item by SKU (item_code), then item name."""
	sku = payload.get("Sku")
	name = payload.get("Name")
	for filters, rule, confidence in [
		({"item_code": sku}, "item_code/SKU", 98),
		({"item_name": name}, "item_name", 90),
	]:
		match = _single_or_ambiguous("Item", filters, rule, payload, confidence=confidence)
		if match:
			return match
	return None


def _match_term(payload, settings):
	"""Match a QBO Term to an existing Payment Terms Template by name."""
	return _single_or_ambiguous(
		"Payment Terms Template",
		{"template_name": payload.get("Name")},
		"template_name",
		payload,
		confidence=90,
	)


def _match_payment_method(payload, settings):
	"""Match a QBO PaymentMethod to an existing Mode of Payment by name."""
	return _single_or_ambiguous(
		"Mode of Payment",
		{"mode_of_payment": payload.get("Name")},
		"mode_of_payment",
		payload,
		confidence=90,
	)


def _match_class(payload, settings):
	"""Match a QBO Class to an existing Cost Center by name + company."""
	return _single_or_ambiguous(
		"Cost Center",
		{"cost_center_name": payload.get("Name"), "company": settings.company},
		"cost_center_name + company",
		payload,
		confidence=90,
	)


def _single_or_ambiguous(doctype, filters, rule, payload, confidence):
	"""Resolve a candidate query to matched (exactly one), ambiguous (>1), or None.

	Drops empty filter values; returns a "matched" dict only on a single hit so
	the sync never auto-links when the lookup is non-unique (those become
	"ambiguous" -> manual review).
	"""
	filters = {key: value for key, value in filters.items() if value not in (None, "")}
	if not filters:
		return None
	candidates = frappe.get_all(doctype, filters=filters, fields=["name"], limit_page_length=5)
	if len(candidates) == 1:
		return {
			"status": "matched",
			"name": candidates[0].name,
			"rule": rule,
			"confidence": confidence,
		}
	if len(candidates) > 1:
		return {
			"status": "ambiguous",
			"reason": rule,
			"candidates": [{"doctype": doctype, "name": candidate.name} for candidate in candidates],
			"qbo_name": _display_name(payload),
		}
	return None


def _has_field(doctype, fieldname):
	"""Safely report whether a DocType has a given field (False on any error)."""
	try:
		return frappe.get_meta(doctype).has_field(fieldname)
	except Exception:
		return False


def _line_cost_center(detail):
	"""Resolve a QBO line's ClassRef to its mapped ERPNext Cost Center, or None.

	QBO tracking classes import as Cost Centers, so a line's ClassRef gives the row
	its cost center. Returning None lets ERPNext fall back to the company default
	cost center, which avoids the "Cost Center '' does not belong to company" error
	on lines (or sites) that carry no class.
	"""
	return _linked_name("Class", "Cost Center", (detail.get("ClassRef") or {}).get("value"))


def _sales_items(payload):
	"""Build ERPNext sales line items from a QBO transaction's SalesItemLineDetail lines.

	Shared by ``_map_sales_invoice`` (Invoice / SalesReceipt) and ``_map_quotation``
	(Estimate). Skips lines whose ItemRef isn't mapped to an ERPNext Item yet, and
	lines ``_line_qty_rate`` judges worthless (see there).

	Lines with NO ItemRef at all are QBO billable-expense passthrough, and they are not
	dropped -- ``_sales_passthrough_charges`` books them as charges on the Sales Invoice.
	A Quotation keeps dropping them: a quote is not a posting document, and adding a
	COGS-credit charge row to one would put accounting into a sales estimate.

	``amount`` is carried across for reference only: ERPNext RECOMPUTES it as
	``qty * rate`` on save, which is why the qty/rate pair has to reproduce QBO's
	own line amount rather than merely look plausible beside it.

	Every line goes through ``_priced_line``, or ERPNext replaces a rate of 0 with the
	Item's list price.
	"""
	items = []
	for line in payload.get("Line", []) or []:
		detail = line.get("SalesItemLineDetail") or {}
		item_ref = detail.get("ItemRef") or {}
		item_code = _linked_name("Item", "Item", item_ref.get("value"))
		if not item_code:
			continue
		amount = _to_amount(line.get("Amount"))
		qty, rate = _line_qty_rate(detail, amount)
		if qty is None:
			continue
		row = _priced_line(
			{
				"item_code": item_code,
				"description": line.get("Description") or item_ref.get("name"),
				"qty": qty,
				"rate": rate,
				"amount": amount,
			}
		)
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		items.append(row)
	return items


def _priced_line(row: dict) -> dict:
	"""Set an item line's ``price_list_rate`` to its ``rate`` and return the line.

	**What it does.** Nothing else: the one key, on the dict it is given. Every line
	``_sales_items`` and ``_purchase_items`` build goes through it, so Sales Invoice,
	Quotation, Purchase Invoice and Purchase Order lines all carry the pair.

	**Why.** Without the key, ERPNext v16 reprices a line QuickBooks priced at 0. Two
	upstream functions do it between them, on every save (read at erpnext v16.54.0):

	1. ``AccountsController.set_missing_item_details`` (``controllers/accounts_controller.py``)
	   copies what ``get_item_details`` returns onto each line, but only where the line's
	   own value **is None**; ``price_list_rate`` is not in ``force_item_fields``. A line
	   with no list price is given one by ``get_price_list_rate``
	   (``stock/get_item_details.py``): the Item Price of the document's Price List, or on
	   a buying document with no Item Price, the Item's last purchase rate.
	2. ``calculate_taxes_and_totals.calculate_item_rate`` (``controllers/taxes_and_totals.py``)
	   then runs ``if has_pricing_rules or not item.rate: item.rate = calculated_rate``.
	   A rate of 0 becomes the list price. A rate below list is kept, but stored as list
	   price less a ``discount_amount`` QuickBooks never gave; a rate above it, as list
	   price plus a margin.

	With ``price_list_rate`` equal to ``rate`` neither step has anything to do. A 0 is not
	None, so step 1 leaves it, and step 2 returns at ``if not item.price_list_rate``
	before it reads the rate. An equal non-zero pair computes the rate it already has,
	with no discount and no margin.

	**In another currency.** The pair stays equal: a line's list price is in the
	document's currency, and ERPNext converts only a list price it fetches itself, never
	one the line carries. The document's ``price_list_currency`` is a separate matter
	(``_price_list_pair``).

	A bench-free test cannot watch ERPNext reprice anything. ``test_quickbooks_link_only``
	asserts the key on every built line, and ``_differences_after_write`` is the check that
	runs against the real controller. The changelog entry for v1.800.0 has how this was
	found.
	"""
	row["price_list_rate"] = row["rate"]
	return row


def _line_qty_rate(detail, amount):
	"""Resolve a QBO line to the ``(qty, rate)`` ERPNext should bill, or ``(None, None)``.

	Shared by ``_sales_items`` (SalesItemLineDetail -> Sales Invoice / Quotation) and
	``_purchase_items`` (ItemBasedExpenseLineDetail -> Purchase Invoice / Purchase
	Order). The two are deliberately ONE function: they were separate copies of the
	same three lines, the sell side was fixed in v1.244.0 and the buy side was not,
	and nothing would have caught them drifting again.

	An absent ``Qty`` and a ``Qty`` of zero mean opposite things in QuickBooks, and
	conflating them is what billed a fortune that was never invoiced. QBO omits Qty
	when the line is a single unit; it writes an explicit ``0`` on a PROGRESS-BILLING
	invoice, which lists the whole contract and bills only the lines carrying a
	quantity this period. The old ``detail.get("Qty") or 1`` read Python-falsy zero as
	"missing" and substituted 1 -- so every unbilled contract line was billed at its
	full unit price once ERPNext recomputed ``amount = qty * rate`` on save. QBO
	invoice I100900 imported at $570,650.00 against a QBO total of $2,100.00: 122 of
	its 123 lines were ``Qty: 0`` and contributed $568,550.00 of unit prices nobody
	had billed. Across the pre-2026 backlog that pattern accounted for roughly $2.32M
	of a $2.63M overstatement.

	The four line shapes:

	  * ``Qty`` absent            -> one unit; the line's UnitPrice, else its Amount.
	  * ``Qty`` non-zero          -> that quantity, at a rate chosen so ``qty * rate``
	    reproduces QBO's Amount: UnitPrice when QBO gives one, else ``Amount / qty``.
	    The fallback also fixes a second-order bug -- a line with a quantity but no
	    UnitPrice took the WHOLE line amount as its rate and was then multiplied by
	    the quantity again.
	  * ``Qty`` 0 with Amount 0   -> dropped. It is worth nothing, and ERPNext rejects
	    a zero-quantity Sales Invoice line outright.
	  * ``Qty`` 0 with an Amount  -> one unit at the line amount, so the money survives
	    even though the quantity QBO reports cannot be billed.

	``UnitPrice`` is read for None, not truthiness: QBO emits an explicit ``null`` on
	lines it prices only at the Amount, and a legitimate UnitPrice of 0 must not be
	mistaken for one of those.

	On the buy side the bug was LATENT, not active: across every cached Bill (19
	item-based lines) and PurchaseOrder (49) payload, none carries ``Qty: 0``. One
	PurchaseOrder line does carry a quantity with no UnitPrice and so hit the
	second-order bug -- harmless only because its quantity happened to be 1.
	"""
	qty = detail.get("Qty")
	unit_price = detail.get("UnitPrice")
	if qty is None:
		return 1, _to_amount(unit_price) if unit_price is not None else amount
	qty = _to_amount(qty)
	if qty:
		if unit_price is not None:
			return qty, _to_amount(unit_price)
		return qty, amount / qty
	if not amount:
		return None, None
	return 1, amount


def _item_expense_account(item_code, company):
	"""Resolve the expense account an ERPNext Item posts to for ``company``.

	The Purchase Invoice path never needs this: ERPNext's own controller fills each
	line's ``expense_account`` from Item Defaults when the invoice saves. A Journal
	Entry has no item rows and no such controller, so a mapper building journal
	lines from QBO item lines has to look the account up itself -- this is that
	lookup, deliberately resolving to the SAME account ERPNext would have chosen.

	Falls back to the Company's own ``default_expense_account``, then gives up.
	Returning None is a real answer: the caller must park the transaction rather
	than book the amount somewhere plausible. A wrong-but-balanced journal entry
	posts to the ledger and nobody looks at it again; a parked one gets fixed.

	An Item Default (or a Company default) can name a GROUP account just as a QBO
	account reference can, so the winner goes through ``_ledger_for_posting`` too.
	The redirect is applied ONCE, to whichever account the fallback chain settled on:
	an Item pointing at a group with no ``- General`` child parks the transaction
	rather than quietly sliding down to the Company default, which would book the
	amount somewhere nobody chose.
	"""
	if not item_code or not company:
		return None
	account = frappe.db.get_value(
		"Item Default",
		{"parent": item_code, "parenttype": "Item", "company": company},
		"expense_account",
	)
	return _ledger_for_posting(account or frappe.db.get_value("Company", company, "default_expense_account"))


def _item_line_expense_account(detail, company):
	"""Resolve a QBO item line's ``ItemRef`` to the ERPNext expense account it posts to.

	Two hops, either of which can fail: the QBO item must be imported (the mapping
	ledger, not a fuzzy name match), and that ERPNext Item must carry a default
	expense account for this company.
	"""
	item_code = _linked_name("Item", "Item", (detail.get("ItemRef") or {}).get("value"))
	return _item_expense_account(item_code, company)


def _item_income_account(item_code, company):
	"""Resolve the income account an ERPNext Item posts revenue to for ``company``.

	The sell-side mirror of ``_item_expense_account``, and needed for the same reason:
	the Sales Invoice path lets ERPNext's controller fill each line's
	``income_account`` from Item Defaults, but a Journal Entry has no item rows and no
	such controller, so the credit-memo/refund mappers must resolve it themselves --
	to the SAME account ERPNext would have chosen.

	Falls back to the Company's ``default_income_account``, then gives up. Returning
	None is a real answer: the caller drops the line, the entry fails the balance
	guard and parks for review, rather than booking revenue to a guessed account. (On
	this dataset the fallback is the usual path -- no imported Item carries an income
	account of its own.)

	Goes through ``_ledger_for_posting`` for the same reason as
	``_item_expense_account``: an Item Default can name a group account, and ERPNext
	will not post to one.
	"""
	if not item_code or not company:
		return None
	account = frappe.db.get_value(
		"Item Default",
		{"parent": item_code, "parenttype": "Item", "company": company},
		"income_account",
	)
	return _ledger_for_posting(account or frappe.db.get_value("Company", company, "default_income_account"))


def _item_line_income_account(detail, company):
	"""Resolve a QBO sales line's ``ItemRef`` to the ERPNext income account it posts to.

	Two hops, either of which can fail: the QBO item must be imported (via the mapping
	ledger, not a fuzzy name match), and an income account must resolve for it.

	A billable-expense passthrough line has no ``ItemRef`` to make either hop with, so it
	falls back to the account QBO named on the line itself -- the Journal Entry twin of
	``_sales_passthrough_charges``, which does the same thing on the Sales Invoice side.
	Both are here for the same reason ``_line_qty_rate`` is one function: the sell side
	being fixed while an identically-shaped path was not is exactly how the
	zero-quantity bug survived a release. This half is DORMANT on this site -- CreditMemo
	and RefundReceipt gained mappers in v1.244.0 and have no cached payloads yet, so it
	cannot be measured against real data the way the invoice half can, only reasoned from
	the identical line shape.

	The fallback fires only when the line carries no ``ItemRef`` value at all. A line
	naming an Item that was never imported still resolves to nothing and still parks its
	entry, which is the answer that gets the Item imported.
	"""
	item_code = _linked_name("Item", "Item", (detail.get("ItemRef") or {}).get("value"))
	return _item_income_account(item_code, company) or _passthrough_line_account(detail)


def _purchase_item_ledger_lines(payload, company, *, is_credit=False):
	"""Build Journal Entry rows from a QBO transaction's item-based expense lines.

	Mirrors the account-based loop in ``_map_purchase``: a normal purchase debits
	each line, a ``Credit`` reverses it. Lines whose account can't be resolved are
	omitted (never given a stand-in account), which leaves the entry short and lets
	the balance guard park it with ``_item_line_causes`` naming the item.

	Cost centre is applied per row from the line's own ``ClassRef``, matching
	``_purchase_items``. The account-based rows deliberately keep their existing
	behaviour of not setting one -- adding it there would rewrite rows on every one
	of the thousands of already-imported cash transactions for no stated need.
	"""
	rows = []
	for line in payload.get("Line") or []:
		detail = line.get("ItemBasedExpenseLineDetail")
		if not detail:
			continue
		amount = _to_amount(line.get("Amount"))
		row = _ledger_line(
			_item_line_expense_account(detail, company),
			debit=0 if is_credit else amount,
			credit=amount if is_credit else 0,
		)
		if not row:
			continue
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		rows.append(row)
	return rows


def _purchase_items(payload):
	"""Build ERPNext purchase line items from QBO ItemBasedExpenseLineDetail lines.

	Feeds the Purchase Invoice (from a QBO Bill) and Purchase Order mappers. Skips
	lines whose ItemRef isn't mapped to an ERPNext Item yet, and lines
	``_line_qty_rate`` judges worthless. The expense account is left to ERPNext, which
	fills it from the Item's defaults on save -- the Journal Entry path has no such
	step and resolves it via ``_item_expense_account``.

	Quantity and rate come from the same ``_line_qty_rate`` the sell side uses. This
	path carried its own copy of the ``detail.get("Qty") or 1`` falsy-zero bug that
	v1.244.0 removed from ``_sales_items``, and the copies are now one function so
	they cannot drift apart again.

	Every line goes through ``_priced_line`` like the sell side's: the repricing it
	prevents is in the shared controller, and on the buy side it needs no Item Price at
	all (ERPNext falls back to the Item's last purchase rate).
	"""
	items = []
	for line in payload.get("Line", []) or []:
		detail = line.get("ItemBasedExpenseLineDetail") or {}
		item_ref = detail.get("ItemRef") or {}
		item_code = _linked_name("Item", "Item", item_ref.get("value"))
		if not item_code:
			continue
		amount = _to_amount(line.get("Amount"))
		qty, rate = _line_qty_rate(detail, amount)
		if qty is None:
			continue
		row = _priced_line(
			{
				"item_code": item_code,
				"description": line.get("Description") or item_ref.get("name"),
				"qty": qty,
				"rate": rate,
				"amount": amount,
			}
		)
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		items.append(row)
	return items


def _journal_line_party(detail):
	"""Resolve a QBO ``JournalEntryLineDetail.Entity`` to an ERPNext (party_type, party).

	A QBO JE line posting to A/R or A/P carries an ``Entity`` naming the Customer or
	Vendor; ERPNext requires a Party on Receivable/Payable journal lines, so it has to
	be mapped through. A Customer ``Entity`` that is a job (imported as a Project)
	contributes its top-level Customer. Returns ``(None, None)`` when there's no entity
	or it isn't mapped yet (the line then parks for review via the party guard).
	"""
	entity = detail.get("Entity") or {}
	qbo_id = (entity.get("EntityRef") or {}).get("value")
	if not qbo_id:
		return None, None
	if entity.get("Type") == "Vendor":
		supplier = _linked_name("Vendor", "Supplier", qbo_id)
		return ("Supplier", supplier) if supplier else (None, None)
	customer = _linked_name("Customer", "Customer", qbo_id)
	if customer:
		return "Customer", customer
	project = _linked_name("Customer", "Project", qbo_id)
	if project:
		top = frappe.db.get_value("Project", project, "customer")
		if top:
			return "Customer", top
	return None, None


def _journal_accounts(payload):
	"""Build ERPNext journal lines from QBO JournalEntryLineDetail lines.

	Maps each line's AccountRef to an ERPNext Account (skipping unmapped ones) and
	splits the amount into debit/credit columns based on QBO's PostingType. A line
	posting to a Receivable/Payable control account also carries its QBO ``Entity``
	through as the required Party.

	Resolves through ``_ledger_for_posting`` like every other posting path. This one
	is easy to miss because it calls ``_linked_name`` directly instead of
	``_resolve_account`` (it has no Company-default fallback to offer), and missing it
	would leave the native JournalEntry mapper -- 52 of the 1,726 draft entries that
	needed the group-account remap -- free to rewrite lines back onto group parents.
	"""
	accounts = []
	for line in payload.get("Line", []) or []:
		detail = line.get("JournalEntryLineDetail") or {}
		account_ref = detail.get("AccountRef") or {}
		account = _ledger_for_posting(_linked_name("Account", "Account", account_ref.get("value")))
		if not account:
			continue
		amount = _to_amount(line.get("Amount"))
		# Skip $0 lines: ERPNext rejects a journal row with zero debit and credit.
		if amount == 0:
			continue
		posting_type = detail.get("PostingType")
		debit = amount if posting_type == "Debit" else 0
		credit = amount if posting_type == "Credit" else 0
		# A missing/unexpected PostingType would leave both columns zero, which
		# ERPNext rejects ("Both Debit and Credit values cannot be zero"); skip it.
		if debit == 0 and credit == 0:
			continue
		row = {
			"account": account,
			"debit_in_account_currency": debit,
			"credit_in_account_currency": credit,
		}
		# ERPNext mandates a Party on any line posting to a Receivable/Payable account;
		# carry the QBO line Entity through so the entry isn't parked for a missing party.
		party_type, party = _journal_line_party(detail)
		if party_type and party and frappe.db.get_value("Account", account, "account_type") in ("Receivable", "Payable"):
			row["party_type"] = party_type
			row["party"] = party
		cost_center = _line_cost_center(detail)
		if cost_center:
			row["cost_center"] = cost_center
		accounts.append(row)
	return accounts
