# `accounting_intake/` — accounting document intake

Vendor bills, receipts and customer remittances arrive by email, Drive, mobile and manual
upload. This module funnels all of them through one door, extracts their contents with AI,
proposes a posting, and puts a human in front of it before anything reaches the ledger.

Pipeline overview: [`docs/DOCUMENT_MERGE.md`](../../docs/DOCUMENT_MERGE.md) covers the
related merge behaviour; this README is the code map.

## Flow

```
channel ──> intake.ingest_document ──> Document Intake (review queue)
                  (dedupe by                    │
                   content hash)         extraction via Triton
                                                │
                                     matching (advisory only)
                                                │
              Stock Manager approves new Items ─┤
                                                │
              Accounts Manager approves ────> Approved
                                                │
                                     actions.post_document (enqueued)
                                                │
                                     DRAFT ERPNext record  ──> filing
```

## Everything posted is a draft

Every posting handler creates a **docstatus 0** record — never submitted. The accountant has
approved the *proposal*; the resulting Purchase Invoice or Payment Entry still goes through
the normal ERPNext review and submit flow. An Expense Claim is possible only on a site with
hrms, which this one does not have.

This is the module's central safety property. A handler that submits its output collapses two
independent approvals into one and puts AI-extracted figures straight into the ledger.

## File map

| File | Purpose |
|---|---|
| `intake.py` | **The single entry point every channel funnels through.** `ingest_document` dedupes by content hash, creates the `Document Intake` row, and (when enabled) enqueues extraction via Triton. The manual-upload channel lives here |
| `channels.py` | The other adapters, all thin wrappers over that one door: `email_from_communication` (inbound-email attachments, on `Communication.on_update` — the mail pipeline creates the Files *after* insert, so `after_insert` sees none; it skips email logged by customer email capture, which has no Email Account and is never a bill, v1.911.0), `poll_watched_folder` (a Google Drive folder, hourly), plus `ingest_mobile_photo` (phone capture). A chat-origin adapter was planned and never written; the chat product it would have read was retired in v1.426.0, so `Document Intake.source_channel` carries a `Chat` option nothing writes — harmless, and dropping a Select option is a data migration, not an edit |
| `extraction.py` | Maps a Triton Document AI extraction onto the review record — header fields, line items with Item resolution, advisory matches, resulting review status. Items that can't be resolved are **proposed on the line** for the inventory clerk rather than created |
| `matching.py` | Advisory party (Supplier/Customer) and source-document (PO / Sales Invoice) suggestions, reusing the pure fuzzy scorer in `google_drive/drive_match.py` |
| `review.py` | The whitelisted review actions and the two-gate approval (below) |
| `actions/base.py` | `post_document` — the enqueued dispatcher that routes an Approved document to its per-type handler |
| `actions/vendor_bill.py` | → draft Purchase Invoice. With a matched PO carrying stock items, creates a draft Purchase Receipt first (3-way match); otherwise invoices against the PO, or builds standalone. Also serves company-card receipts |
| `actions/receipt_expense.py` | → *Create Reimbursement Bill*: a draft Purchase Invoice to the employee's own reimbursement Supplier (`Employee.custom_reimbursement_supplier`), with the merchant kept in the remarks. The reviewer must set **Paid By** before approving. The hrms *Create Expense Claim* handler is still here, but this site has no hrms, so it refuses and extraction never proposes it. Company-card receipts go to `vendor_bill` instead |
| `actions/customer_remittance.py` | → draft Payment Entry (Receive), allocated against the reviewer-selected Sales Invoice, or on-account. Field recipe mirrors `quickbooks_online/core/mapping.py::_map_payment_entry` |
| `filing.py` | Attaches the source document to the created record, and — when enabled — pushes a copy to the party's Google Drive folder |
| `setup.py` | `after_migrate` — adds `custom_drive_folder_id` to Supplier, mirroring the existing Customer/Project/Opportunity fields |

## Two reviewers, two gates

Approval is deliberately split by competence, not merged into one button:

1. **Stock Manager** — `approve_items`, approving any proposed new Items. An accountant
   should not be inventing Item codes. Since v1.532.0 the Stock Manager enters them: each
   proposed line has a *Proposed Item Code* (the vendor's part number, or a CON-/PDT-/SRV-
   code per the Item Naming Schema), and the Item naming guard applies, because a person is
   creating the Item. From 2026-10-01 (POL-0602) `_naming_problems` checks every approved line
   with the guard's rule before the first insert: a line with no code (its name would also be
   its code) or a code that clashes with an existing one once case and punctuation are
   ignored refuses the whole batch, naming each line. Nothing is half-created. A line whose
   code, or whose name, already matches an Item links to it instead, as before; so does
   setting the line's *Matched Item* by hand.
2. **Accounts Manager** — `approve_document`, which moves the record to `Approved` and
   triggers posting.

Access rules on the endpoints (v1.833.0): `ingest_upload` and `ingest_mobile_photo` accept a
File only when the caller has read permission on it (`intake.require_file_read`, in the
whitelisted wrappers; `ingest_document` itself does no check, because the email and Drive
channels call it in-process). `reprocess` resets only a document still being worked up
(Received, Extracting, Needs Item Review, Needs Review, Failed) and is rate limited per user;
`reject_document` and `reprocess` refuse a Posting or Posted document, or one that names the
record it created. A person who sets or changes **Source File** on the form or through the REST
resource must be able to read that file (`DocumentIntake.validate`, the same rule); the channels
save with `ignore_permissions` and are not asked, and a save that leaves the file as it was is
not asked, so a reviewer works a document whoever sent it in. Tests:
`tests/test_intake_access_checks.py`.

## Matching is advisory, always

A suggested supplier or purchase order is a suggestion. The reviewer decides, and **a
no-match never blocks posting** — it just means the reviewer fills it in. Making a match
mandatory would stall the queue on exactly the documents that most need a human.

## Filing is best-effort

Drive filing runs *after* a successful posting and **never fails the posting it follows**.
Suppliers get a folder provisioned under a configurable Shared Drive and parent folder, with
an "Accounting & Legal" subfolder found-or-created. A Drive outage must not turn into an
accounting outage.

## DocTypes

| DocType | Role |
|---|---|
| `Document Intake` | The review-queue record: source file, extracted header, status |
| `Document Intake Line` | Extracted line items, including proposed new Items |
| `Document Intake Match` | Advisory party / source-document matches |
| `Accounting Intake Settings` | Single — channel toggles, Drive filing config, feature gates |
| `Accounting Intake Log` | Audit of intake and posting activity |

## The finance forms: what's hidden and why

Simpler financials, phase 1 (v1.875.0, 2026-12-03). Sales Invoice, Purchase Invoice, Payment Entry
and Journal Entry, plus their line tables, hide the ERPNext features Sapphire has never used, and
relabel some jargon. They are not this module's doctypes, but this module is where the finance
work lives, so the list is kept here. Everything is a Property Setter in
[`fixtures/property_setter.json`](../fixtures/property_setter.json). No permission, Custom Field,
validation or ledger change.

**Evidence.** Each hidden field was checked on prod on 2026-12-03, read-only, across every
document, drafts included: it was empty or at its default on all of them. The totals were 1,685
Sales Invoices (6,306 lines), 10 Purchase Invoices (21 lines), 1,502 Payment Entries (1,312
references) and 14,116 Journal Entries (33,715 rows). Auto Repeat, hidden on Payment Entry and
Journal Entry in v1.875.3, was checked the same way that day: empty on all 1,502 Payment Entries
and all 14,117 Journal Entries, and no Auto Repeat record names either doctype.

Purchase Invoices are few so far. Their hides rest on the feature being unused, not on volume.
Each hidden field was also searched for in this app's code.
[`tests/test_finance_form_trims.py`](../tests/test_finance_form_trims.py) fails the build if a
hidden field is required with no default, is conditionally required, is a Custom Field of this
app, is written by this app's code, or is a setter ERPNext's settings own. "Required" also counts a
`reqd` added by a fixture Property Setter or a Custom Field, and the Link a required field fetches
its value through. The same test fails if a hidden Tab, Section or Column Break would hide such a
field.

**Visible inputs per form.** These are fields a person can see, not counting layout breaks.

| Form | Before | After | Editable before → after |
|---|---|---|---|
| Sales Invoice | 155 | 108 | 97 → 64 |
| Purchase Invoice | 131 | 103 | 81 → 61 |
| Payment Entry | 62 | 48 | 40 → 30 |
| Journal Entry | 43 | 28 | 30 → 21 |
| Sales Invoice Item | 69 | 51 | 35 → 27 |
| Purchase Invoice Item | 70 | 54 | 41 → 31 |
| Payment Entry Reference | 20 | 12 | 8 → 5 |
| Journal Entry Account | 20 | 17 | 14 → 14 |

The counts use the method of the 2026-12 forms study. Fields that show only under a condition
(`depends_on`) are counted, so a new draft shows fewer than these. They are v1.875.0's counts;
v1.875.3 hides one more read-only field on Payment Entry and on Journal Entry (Auto Repeat).

### Hidden (151 fields)

- **Sales Invoice (47)**
  - POS and counter payments: `is_pos`, `pos_profile`, `is_consolidated`, `payments`, `base_paid_amount`, `paid_amount`, `base_change_amount`, `change_amount`, `account_for_change_amount`.
  - Loyalty: `redeem_loyalty_points`, `loyalty_points`, `loyalty_amount`, `loyalty_program`, `dont_create_loyalty_points`, `loyalty_redemption_account`, `loyalty_redemption_cost_center`.
  - Tax withholding: `apply_tds`, `tax_withholding_group`, `ignore_tax_withholding_threshold`, `override_tax_withholding_entries`, `tax_withholding_entries`.
  - Inter-company: `is_internal_customer`, `represents_company`, `inter_company_invoice_reference`, `unrealized_profit_loss_account`, `set_target_warehouse`.
  - Subscriptions: `subscription`, `from_date`, `to_date`.
  - Timesheet billing: `timesheets`, `total_billing_hours`, `total_billing_amount`.
  - Shipping rules and trade terms: `shipping_rule`, `incoterm`, `named_place`, `total_net_weight`, `dispatch_address_name`, `dispatch_address`.
  - Other: `company_tax_id`, `is_debit_note`, `coupon_code`, `is_cash_or_non_trade_discount`, `use_company_roundoff_cost_center`, `company_contact_person`, `group_same_items`, `select_print_heading`, `is_discounted`.
- **Sales Invoice Item (18)**
  - Tax withholding: `tax_withholding_category`, `apply_tds`.
  - Deferred revenue: `deferred_revenue_account`, `enable_deferred_revenue`, `service_start_date`, `service_end_date`, `service_stop_date`.
  - Item weights: `weight_per_unit`, `total_weight`, `weight_uom`.
  - POS and internal transfer: `pos_invoice`, `pos_invoice_item`, `purchase_order`, `purchase_order_item`.
  - Other: `has_item_scanned`, `mapped_additional_discount_amount`, `is_free_item`, `finance_book`.
- **Purchase Invoice (28)**
  - Tax withholding: `apply_tds`, `tax_withholding_group`, `ignore_tax_withholding_threshold`, `override_tax_withholding_entries`, `tax_withholding_entries`.
  - Subcontracting: `is_subcontracted`, `supplier_warehouse`, `supplied_items`.
  - Inter-company: `is_internal_supplier`, `represents_company`, `inter_company_invoice_reference`, `unrealized_profit_loss_account`, `set_from_warehouse`.
  - Subscriptions: `subscription`, `from_date`, `to_date`.
  - Shipping rules and trade terms: `shipping_rule`, `incoterm`, `named_place`, `total_net_weight`, `dispatch_address`, `dispatch_address_display`.
  - Other: `use_transaction_date_exchange_rate`, `claimed_landed_cost_amount`, `use_company_roundoff_cost_center`, `group_same_items`, `select_print_heading`, `sender`.
  - **Note on the ships-from address.** `dispatch_address` and `dispatch_address_display` are empty on every Purchase Invoice, but ERPNext's Purchase Order → Purchase Invoice and Purchase Receipt → Purchase Invoice mappers copy them. On 2026-12-03, 8 Purchase Orders and 4 Purchase Receipts held one. So a bill made from one of those carries a ships-from address nobody sees on the form. It isn't money data and doesn't print. If the accountant wants to see it, unhide both fields (see "Bringing a field back").
- **Purchase Invoice Item (16)**
  - Tax withholding: `tax_withholding_category`, `apply_tds`.
  - Deferred expense: `deferred_expense_account`, `enable_deferred_expense`, `service_start_date`, `service_end_date`, `service_stop_date`.
  - Item weights: `weight_per_unit`, `total_weight`, `weight_uom`.
  - Manufacturing and assets: `bom`, `include_exploded_items`, `wip_composite_asset`.
  - Other: `product_bundle`, `landed_cost_voucher_amount`, `sales_invoice_item`.
- **Payment Entry (15)**
  - Tax withholding: `apply_tds`, `tax_withholding_group`, `ignore_tax_withholding_threshold`, `override_tax_withholding_entries`, `tax_withholding_entries`.
  - Taxes on payments: `purchase_taxes_and_charges_template`, `sales_taxes_and_charges_template`, `taxes`, `total_taxes_and_charges`, `base_total_taxes_and_charges`.
  - Other: `book_advance_payments_in_separate_party_account`, `party_bank_account`, `print_heading`, `payment_order`.
  - Auto Repeat (v1.875.3): `auto_repeat`, the only field in its section, so the empty "Auto Repeat" section goes too.
- **Payment Entry Reference (8)**
  - Advance-ledger plumbing: `account_type`, `payment_type`, `reconcile_effect_on`, `advance_voucher_type`, `advance_voucher_no`. Unused because separate advance accounts are off.
  - Multi-currency: `exchange_gain_loss`.
  - Payment Requests: `payment_request`, `payment_request_outstanding`. None exist.
- **Journal Entry (16)**
  - Tax withholding: `apply_tds`, `tax_withholding_group`, `ignore_tax_withholding_threshold`, `override_tax_withholding_entries`, `tax_withholding_entries`.
  - Multi-currency: `multi_currency`.
  - Periodic stock accounting: `for_all_stock_asset_accounts`, `stock_asset_account`.
  - Links to unused documents: `inter_company_journal_entry_reference`, `process_deferred_accounting`, `payment_order`, `stock_entry`.
  - Other: `is_system_generated`, `select_print_heading`, `finance_book`.
  - Auto Repeat (v1.875.3): `auto_repeat`, as on Payment Entry.
- **Journal Entry Account (3)**: `advance_voucher_type`, `advance_voucher_no`, `is_tax_withholding_account`.

### Relabeled (23)

| Form | Field | Was | Now |
|---|---|---|---|
| Sales Invoice | `posting_date` | Posting Date | Invoice Date |
| Sales Invoice | `set_posting_time` | Edit Posting Date and Time | Edit Invoice Date and Time |
| Sales Invoice | `debit_to` | Debit To | Receivable Account |
| Sales Invoice | `is_return` | Is Return (Credit Note) | Credit Note (Return) |
| Sales Invoice | `return_against` | Return Against | Original Invoice |
| Purchase Invoice | `credit_to` | Credit To | Payable Account |
| Purchase Invoice | `is_return` | Is Return (Debit Note) | Debit Note (Return) |
| Purchase Invoice | `return_against` | Return Against Purchase Invoice | Original Invoice |
| Purchase Invoice | `mode_of_payment` | Mode of Payment | Payment Method |
| Purchase Invoice Item | `expense_account` | Expense Head | Expense Account |
| Purchase Invoice Item | `qty` | Accepted Qty | Quantity |
| Payment Entry | `mode_of_payment` | Mode of Payment | Payment Method |
| Payment Entry | `party_type` | Party Type | Payer or Payee Type |
| Payment Entry | `party` | Party | Payer or Payee |
| Payment Entry | `party_name` | Party Name | Payer or Payee Name |
| Payment Entry | `reference_no` | Cheque/Reference No | Check or Reference No |
| Payment Entry | `reference_date` | Cheque/Reference Date | Check or Reference Date |
| Payment Entry | `total_allocated_amount` | Total Allocated Amount | Total Applied |
| Payment Entry | `unallocated_amount` | Unallocated Amount | Unapplied Amount |
| Payment Entry | `custom_remarks` | Custom Remarks | Edit Remarks |
| Payment Entry Reference | `allocated_amount` | Allocated | Applied |
| Journal Entry | `pay_to_recd_from` | Pay To / Recd From | Paid To or Received From |
| Journal Entry | `custom_remark` | Custom Remark | Edit Remark |

On Purchase Invoice lines, "Quantity" is ERPNext's Accepted Qty, the part of the delivery that
was kept. Rejected Qty stays beside it and is what supplier returns fill.

The Payment Entry party fields say "Payer or Payee", not "Customer", for two reasons:

- A Payment Entry also pays suppliers.
- This site translates the word "Customer" to "Accounts", so a bare "Customer" label would read "Accounts".

"Applied" and "Unapplied" are QuickBooks' words for the same amounts. ERPNext still adds the
currency in brackets to the amount labels, as before.

**Re-download Data Import templates after this ships.** Data Import matches a CSV column to a field
by its label (or its field name), so every relabel above changes that field's column header. Some
examples: "Posting Date" is now "Invoice Date", "Accepted Qty (Items)" is "Quantity (Items)", and
"Cheque/Reference No" is "Check or Reference No". In a template saved earlier, those columns no
longer match, and the importer skips them with a warning unless each one is mapped by hand. A
template whose headers are field names (`posting_date`) still works.

### Collapsed, and why nothing is defaulted

- **Collapsed:** the Sales Invoice "Pricing Rules" section. Its table is filled only by ERPNext, and no invoice has a row.
- **Payment Entry type: a new entry opens with no type (v1.876.3).** The form won't save until someone picks Receive, Pay or Internal Transfer. Until then only Payment Type and Payment Method show; picking Pay sets the party type to Supplier, and picking the supplier fills the payable account, as before.
  - **How.** One Property Setter, `Payment Entry-payment_type-options`, gives the field a blank first option: `\nReceive\nPay\nInternal Transfer`. `reqd` stays on, so a blank type is refused on save.
  - **Why a setter is needed.** frappe gives a Select field with no `default` its first option, and ERPNext lists Receive first. frappe 16.61 does this in two places:
    - `get_static_default_value` in `frappe/model/create_new.py`, used by `frappe.new_doc`;
    - the matching branch in `create_new.js`.

    That reaches the Desk form, an API insert (through `Document._set_defaults`) and Data Import (whose importer builds each row with `frappe.new_doc`). So with no setter every new entry was a receipt unless someone changed it, and after January 1 a supplier payment recorded that way would have been a receipt. Dropping a Receive default in v1.875.0 changed nothing; v1.876.1 corrected the note that said otherwise.
  - **Every path that creates an entry in code still sets the type**, checked against ERPNext 16.61 and this app on 2026-12-04:
    - ERPNext's `get_payment_entry` (Create > Payment on a Sales or Purchase Invoice or Order, and this app's Supplier Return refund);
    - the Bank Reconciliation Tool's create-payment and internal-transfer paths;
    - the banking screen's record-payment dialog;
    - this app's QuickBooks mapping, Stripe reconciliation and remittance intake.
  - **What now asks for a type:**
    - the Desk form;
    - the Customer form's **Create > Payment Entry**: ERPNext's mapping fills the customer but not the type, so the entry opens blank, and picking Receive fetches the accounts;
    - a Data Import without a Payment Type column, and an API insert that leaves the type out. Both are refused: ERPNext reports a missing party or payment type. Its validation asks for the party type and party before it checks the payment type, so an entry without a party hears about the party first.
  - **Checked before building**, on TEST on 2026-12-04, with the blank option applied in the page only:
    - nothing in ERPNext's Payment Entry script or this app's two Payment Entry scripts threw;
    - Save was refused in the browser, before any request, with Payment Type first in the list.
  - **Edge case.** Picking Payment Method before the type puts the method's account in both account fields for a moment. Picking the customer then corrects Account Paid From to the receivable account.
  - **Guarded** by `test_finance_form_trims`: the build fails if the blank option, `reqd` or ERPNext's three options change, or if a default or a hide comes back. The guided "record a payment" flow (phase 2) will set the type from the task.
- **Company, currency and naming series** already hold one value on every document, filled from the company's defaults. A Property Setter would add nothing.

### Kept on purpose

- **Required fields with no default.** These are the currency and exchange rate, the price list fields, the Payment Entry account currencies and exchange rates, and the base totals. A hidden required field makes the form unsaveable. ERPNext already hides the multi-currency ones on a USD document.
- **Stock, serial and packed-item fields on Sales Invoice lines.** The website and counter sales ship stock from the invoice, and the product-fulfillment QC gate reads serials and packed items.
- **The free-item and zero-valuation flags, rejected quantities and pricing rules on Purchase Invoices.** The receipt-price check and supplier returns read or write them.
- **Fields people are likely to use at cutover**, even where unused so far:
  - credit notes and their return links;
  - the customer's PO number;
  - project and cost center;
  - advances and write-offs;
  - Auto Repeat. On Payment Entry and Journal Entry, v1.875.3 hides only the read-only Auto Repeat
    link and its empty section. A recurring entry is still set up from the form's **Repeat** menu,
    and once a document has one, frappe shows it in the form's sidebar;
  - payment method and payment terms;
  - opening entries, which the cutover uses;
  - journal references, cheque fields and bill fields;
  - item tax templates and tax categories, which wait on the sales tax decision.
- **Conditionally required fields.** These are `tax_withholding_category` on Payment Entry and Journal Entry, and `periodic_entry_difference_account`. They stay unhidden and still appear only when their condition holds.
- **Setters ERPNext's settings own.** These are the tax ID, barcode and rounded-total setters. To hide those, change Selling, Stock or Global Defaults settings instead.

### Bringing a field back

To try it on TEST now, untick **Hidden** for the field in Customize Form. The next deploy that
touches the fixtures reverts that change.

To keep it, set that record's `value` to `"0"` in `property_setter.json` and ship it. Fixture sync
updates the existing record, so no patch is needed. Then remove the field from the list above and
from the test's expectations, if any.

A label goes back the same way: set `value` to the old label shown in the table.

### Field order setters go stale on ERPNext upgrades

Sales Invoice, Purchase Invoice, Payment Entry and Journal Entry each take their layout from a
`<DocType>-main-field_order` Property Setter in the fixtures. frappe drops the names an upgrade
removed, and it puts each standard field the setter leaves out right after its old neighbour, so
a section an upgrade added can swallow the fields that follow it in the setter.

Since v1.875.3, all four are generated by [`scripts/layout`](../../scripts/layout/README.md)
from a spec:

- Purchase Invoice's spec arranges the form on purpose.
- Sales Invoice's, Journal Entry's and Payment Entry's keep ERPNext's own order and only place
  the Custom Fields in it.

`test_layout_field_order_coverage` fails the build if one of their Custom Fields is left out.
`test_finance_form_trims` fails it if one of their setters misses a standard field or break of
the 16.61 snapshot, or lists a field the form lacks. It also fails if Sales Invoice, Journal
Entry or Payment Entry stops following ERPNext's order.

**After an ERPNext upgrade, re-run the generator** against the new release's doctype JSON, as the
layout README says. Then regenerate `tests/data/finance_form_fields_v16_61.json` from the same
tag.

On Payment Entry a stale setter hid Check or Reference No and Date inside the "Tax Withholding
Entry" section, which shows only when `apply_tds` is ticked. ERPNext refuses a bank payment without
both, so no bank Payment Entry could be saved from the form. v1.875.0 moved the three fields in
the setter to where ERPNext 16.61 puts them, and `test_finance_form_trims` now fails if a setter
puts a required field behind a condition ERPNext's own layout doesn't.

The Sales Invoice and Journal Entry setters were stale in the same way, but only cosmetically. They
were snapshots of ERPNext v14 and v13, with no field moved on purpose:

- **Journal Entry:** Total Debit, Total Credit and Difference sat under an "Auto Repeat" heading.
- **Sales Invoice:** In Words, Total Advance and Outstanding Amount sat under "Totals (Company
  Currency)".

v1.875.2 rebuilt both from ERPNext 16.61.0's own order. The Custom Fields stay beside the same
fields as before, and the Journal Entry "Comments" tab stays last.

One visible change comes with it, because that is where 16.61 puts these fields: 14 Journal Entry
fields move from the first tab to **More Info**. They are Remark and Edit Remark, Is Opening, Mode
of Payment, From Template, the bill fields, Reversal Of, Paid To or Received From, Letter Head,
and the write-off fields. Amended From and the two visible Periodic Accounting fields move the
other way, from More Info to the first tab.

This is on purpose. On 2026-12-03 the operations manager chose ERPNext's own layout over pinning Remark, Is Opening
or the others to the first tab. To pin one later, move it in
`scripts/layout/specs/journal_entry.json` and re-run the generator.

Payment Entry's setter was the last one saved by hand. It left out 8 of 16.61's fields and
breaks, among them the Tax Withholding Entry and Auto Repeat sections, and still listed 11 names
the form no longer has, such as `party_balance` and an old `comments_tab`. v1.875.3 rebuilt it
from ERPNext 16.61.0's own order, so it now matches ERPNext's plain layout apart from the Custom
Fields. Those keep their neighbours from prod's meta: Workflow State first (hidden), Source
Document Intake and QuickBooks ID after Company, the two Stripe fields after Check or Reference
No, and the Comments tab last. Check or Reference No and Date stay where v1.875.0 put them, which
is where 16.61 has them.

Four fields change section:

- **Company Bank Account** moves up from Payment From / To to Type of Payment, under Payment
  Method. It still shows only for a Receive or Pay entry: that condition is the field's own in
  ERPNext, not only its old section's.
- **Auto Repeat** moves from the collapsed More Information section to its own Auto Repeat
  section at the bottom of the form, where ERPNext puts it. That section has no condition, and
  prod draws empty read-only fields (`hide_empty_read_only_fields` is off), so every Payment
  Entry would have shown an empty Auto Repeat field there, as Journal Entry would since v1.875.2.
  v1.875.3 hides the field on both forms instead, and frappe drops a section with nothing visible
  in it. The Repeat menu and the sidebar's "Repeats" line still work (see "Kept on purpose"
  above).
- **Tax Withholding Category** moves from Taxes and Charges to Payment From / To. It shows only
  when `apply_tds` is ticked, and the fixtures hide `apply_tds`.
- **Title** moves from Auto Repeat to More Information. It is hidden.

None of the four is required, and no required field changes condition. On 2026-12-03 none of
prod's 1,502 Payment Entries had Company Bank Account, Auto Repeat, `apply_tds` or Tax
Withholding Category set.

## Related

Triton exposes a `document_intake_queue` MCP tool over this pipeline; ownership of Document
Intake between the two systems is covered in Triton's `docs/convergence.md`.
