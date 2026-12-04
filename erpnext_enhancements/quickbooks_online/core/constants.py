"""Static configuration for the QuickBooks Online (QBO) accounting integration.

This module is the single source of truth for the QBO REST endpoints, OAuth2
authorization parameters and the entity catalogue used across the
OAuth -> client -> mapping -> sync -> log pipeline. Nothing here performs I/O;
it is pure data imported by ``client.py`` (URLs/OAuth scope), ``sync.py``
(entity ordering and CDC entity list) and ``mapping.py``/``webhooks.py``
(QBO entity -> ERPNext DocType resolution).
"""

# All QBO accounting entities this integration knows how to import. Used as the
# default selection for a full "Import All" run.
ACCOUNTING_ENTITIES = [
	"Term",
	"PaymentMethod",
	"Account",
	"Customer",
	"Vendor",
	"Item",
	"TaxCode",
	"Class",
	"Estimate",
	"Invoice",
	"CreditMemo",
	"SalesReceipt",
	"RefundReceipt",
	"Bill",
	"VendorCredit",
	"Payment",
	"BillPayment",
	"Purchase",
	"Transfer",
	"CreditCardPayment",
	"JournalEntry",
	"PurchaseOrder",
	"Deposit",
]

# Master-data entities are imported first so that transactions (below) can
# resolve their references (e.g. an Invoice's CustomerRef) to already-mapped
# ERPNext records. See sync.ordered_entities for how this ordering is applied.
# Term/PaymentMethod precede Customer/Vendor so a party's SalesTermRef resolves
# to an already-imported Payment Terms Template; Class (-> Cost Center) is a
# hierarchical master like Account.
MASTER_ENTITIES = ["Term", "PaymentMethod", "Account", "Customer", "Vendor", "Item", "TaxCode", "Class"]
TRANSACTION_ENTITIES = [
	"Estimate",
	"Invoice",
	"CreditMemo",
	"SalesReceipt",
	"RefundReceipt",
	"Bill",
	"VendorCredit",
	"Payment",
	"BillPayment",
	"Purchase",
	"Transfer",
	"CreditCardPayment",
	"JournalEntry",
	"PurchaseOrder",
	"Deposit",
]

# Entities polled by the Change Data Capture (CDC) endpoint on the hourly
# scheduler. QBO returns every record of these types changed since a cursor
# timestamp (settings.last_cdc_sync). Note: TaxCode is intentionally omitted
# because QBO's CDC endpoint does not support it; CreditCardPayment is omitted
# for the same reason (it is a newer entity outside QBO's CDC catalogue), so it
# is incremental-synced only via a periodic full import.
CDC_ENTITIES = [
	"Term",
	"PaymentMethod",
	"Account",
	"Customer",
	"Vendor",
	"Item",
	"Class",
	"Estimate",
	"Invoice",
	"CreditMemo",
	"SalesReceipt",
	"RefundReceipt",
	"Bill",
	"VendorCredit",
	"Payment",
	"BillPayment",
	"Purchase",
	"Transfer",
	"JournalEntry",
	"PurchaseOrder",
	"Deposit",
]

# Fallback destination for imported sales tax, by account NUMBER, used when
# ``QuickBooks Online Settings.sales_tax_account`` is blank. A number (not a name) so it
# resolves on any company regardless of the abbreviation ERPNext appends, and so a fresh
# site needs no patch to pick up the right account.
#
# One account on purpose. QBO TaxCodes are rate definitions, not GL accounts: QuickBooks
# books all sales tax to a single agency-payable account and keeps the jurisdiction in its
# Sales Tax Centre, outside the ledger. Posting to the per-TaxCode accounts ``_map_tax_code``
# creates would build a parallel tax-liability structure that could never tie back to
# QuickBooks. Measured 2026-08-05: those accounts are 63 TaxCode mappings collapsing onto
# only 36 distinct Accounts (``_map_tax_code`` names them from ``payload["Name"]``, so
# duplicates merge), every one carrying ``tax_rate 0.0``, hung flat off the Liability root,
# with ZERO Journal Entry lines at any docstatus and ZERO GL rows -- they have never
# received a posting. 25010 is the only tax account QBO data has ever been routed to.
# The jurisdiction survives on each charge row's description.
DEFAULT_SALES_TAX_ACCOUNT_NUMBER = "25010"

# The group / territory a QBO-created Supplier or Customer lands in: none. QuickBooks has
# no notion of a supplier group, customer group or territory, and until v1.496.0 the
# importer invented one with ``frappe.db.get_value(doctype, {"is_group": 0}, "name")`` --
# and a dict-filtered ``get_value`` on Frappe v16 orders by ``creation`` DESC, so "any
# leaf" meant "the leaf somebody created most recently". Every Supplier Group anyone added
# became, for the next sync, the group of all 911 QBO-linked Suppliers at once (Staffing ->
# Event Decor -> Encapsulant -> Labels -> Garbage & Junk Removal, 2026-06-18 to
# 2026-09-16), and 466 Customers sat in "Government" for the same reason. The operations manager's call,
# 2026-09-22: a wrong group is worse than no group, so a party the importer creates gets
# NO group (none of the three Links is ``reqd`` on v16) and a person files it. If a named
# default is ever wanted, put its NAME here -- ``_default_group`` resolves it with
# ``frappe.db.exists`` -- never a lookup.
DEFAULT_PARTY_GROUP = None

# Party fields ERPNext owns from the moment a record exists. The importer never writes
# them on update (``_drop_party_groups_on_update``), whatever the record holds, and they
# are excluded from the ``owned_fields`` snapshot and from ``detect_conflicts`` so a
# person re-grouping a party is never a conflict. Keyed on the ERPNext DocType; mirrors
# what ``_map_supplier`` / ``_map_customer`` emit.
ERPNEXT_OWNED_PARTY_FIELDS = {
	"Supplier": ("supplier_group",),
	"Customer": ("customer_group", "territory"),
}

# ``QuickBooks Sync Mapping.conflict_status`` for a linked record whose QuickBooks side has
# moved on and no longer agrees with ERPNext (v1.800.0, the operations manager's 2026-10-06 decision: the sync
# links, never overwrites). The sync sets it and stores the differences in ``qbo_changes``;
# only a person on the Record Matching page clears it (Keep ERPNext / Use QuickBooks values /
# Refresh draft). It is an option in the doctype's own JSON. ``Conflict`` is the status the
# sync wrote before v1.800.0; rows that still carry it are re-read on their next sync and
# become this status or ``Clean``.
QBO_CHANGED = "QuickBooks Changed"
LEGACY_CONFLICT = "Conflict"

# QBO rejects a CDC ``changedSince`` cursor older than 30 days. When the stored
# cursor predates that window (e.g. the integration was paused), sync.run_cdc
# clamps it to stay inside the window so the poll still succeeds; anything older
# is reconciled by the next full Import All.
CDC_MAX_LOOKBACK_DAYS = 30

# API host per environment. The Settings "environment" field (Sandbox/Production)
# selects which base URL the client uses for all data/query/CDC calls.
ENVIRONMENT_BASE_URLS = {
	"Sandbox": "https://sandbox-quickbooks.api.intuit.com",
	"Production": "https://quickbooks.api.intuit.com",
}

# Intuit OAuth2 endpoints (shared across Sandbox and Production).
AUTHORIZATION_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
# Token revocation endpoint: revoking the refresh token tears down the whole
# OAuth2 grant. Used by client.revoke_tokens on an explicit Disconnect.
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
OAUTH_SCOPE = "com.intuit.quickbooks.accounting"
# Pinned QBO API minor version sent as the "minorversion" query param on every
# data request to lock the response schema this mapping code was written for.
MINOR_VERSION = 75

# Canonical QBO entity name -> native ERPNext DocType. Used to decide whether a
# QBO record has an ERPNext destination at all (webhooks.get_erpnext_doctype)
# and to dispatch to the right mapper (mapping.map_qbo_to_erpnext). Several QBO
# types collapse onto the same ERPNext DocType (e.g. Deposit -> Payment Entry,
# TaxCode -> Account).
ENTITY_DOCTYPE_MAP = {
	"Account": "Account",
	"Customer": "Customer",
	"Vendor": "Supplier",
	"Item": "Item",
	"TaxCode": "Account",
	# Additional master data: payment terms, payment methods and tracking classes
	# map onto their native ERPNext equivalents (Class -> Cost Center dimension).
	"Term": "Payment Terms Template",
	"PaymentMethod": "Mode of Payment",
	"Class": "Cost Center",
	"Invoice": "Sales Invoice",
	"SalesReceipt": "Sales Invoice",
	"Bill": "Purchase Invoice",
	"Payment": "Payment Entry",
	"JournalEntry": "Journal Entry",
	"Estimate": "Quotation",
	"PurchaseOrder": "Purchase Order",
	# Cash-movement and credit transactions QBO models with explicit GL account
	# lines (rather than items) are imported as balanced Journal Entries.
	"Purchase": "Journal Entry",
	"Transfer": "Journal Entry",
	"BillPayment": "Journal Entry",
	"CreditCardPayment": "Journal Entry",
	"VendorCredit": "Journal Entry",
	"Deposit": "Journal Entry",
	# Customer credits and POS refunds are the sell-side twins of VendorCredit and
	# import the same way: a Journal Entry, not a return Sales Invoice. ERPNext models
	# a credit note as a Sales Invoice with negative quantities and a ``return_against``
	# link to the invoice being credited -- and QBO supplies neither, since a CreditMemo
	# stands alone against the customer's A/R rather than against a named invoice.
	"CreditMemo": "Journal Entry",
	"RefundReceipt": "Journal Entry",
}

