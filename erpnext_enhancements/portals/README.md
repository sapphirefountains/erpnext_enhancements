# Portals

Accounts for Sapphire's customers and suppliers on `erp.sapphirefountains.com`, so they can see
their own records. The plan, and Nik's picks of 2026-12-01, are in
[`docs/portals/plan.md`](../../docs/portals/plan.md). The ERPNext tracker is TASK-2026-03337.

**Step C1 (v1.863.0) is the customer account. Step S1 is the supplier's quote requests:** a
supplier answers Requests for Quotation on `/supplier`. Next is S2, their purchase orders and bill
status. Nothing in this module is open to guests.

## Files

| File | What it does |
|---|---|
| `parties.py` | Which Contacts may tie an account to a Customer (`contacts_for_user`, `linked`), the write walls on Contact and Address for portal accounts, and the refusal of new `portal_users` rows |
| `customer.py` | What `/my-account` shows (`account_context`), and the invoice history rule every customer page uses (`visible_invoices`, `invoice_is_visible`) |
| `supplier.py` | S1. Whose requests (`portal_suppliers`), the `/supplier` list and form (`list_requests`, `request_detail`), the answer (`answer_request`, POST), and the "new request" email (`notify_new_request`, `on_submit` of a Request for Quotation) |
| `stock_endpoints.py` | S1. ERPNext's `make_purchase_invoice_from_portal` and `create_supplier_quotation` refuse portal accounts (overrides), and their originals come off the whitelist (`seal_originals`, `before_request`) |
| `invite.py` | **Invite to customer portal** / **Invite to supplier portal** / **Invite to portal** on a Contact: `invite_preview` (GET) and `invite_contact` (POST) |
| `route_guard.py` | `StockPortalRouteGuard`, a `page_renderer` hook: a portal account on any of ERPNext's stock portal pages is sent to `/my-account` |
| `setup.py` | `apply_portal_settings`: the portal home becomes `/my-account`, and the stock Customer/Supplier menu rows go off. Run once by `patches/portal_home_and_stock_menu_off.py` |
| `doctype/portal_access_settings/` | **Portal Access Settings** (Single): **Invitations Open**, and **Customers See Invoices From** |

Outside the module: `www/my-account.html` + `www/my_account.py` and `www/supplier.html` +
`www/supplier.py` (the pages), `public/js/portals/contact_portal_invite.js` (the Contact button),
`templates/emails/portals/invite.html` (the invitation) and
`templates/emails/portals/new_request.html` (the "new request" email), and the shared nav bar
`templates/includes/sf_portal_nav.html`, which gains **My Account** and, on the supplier page,
**Quote Requests**. Fixtures: the Property Setters that default ERPNext's RFQ **Send Email** and
**Send Attached Files** boxes to unticked, and the **Supplier's Note** Custom Field on Supplier
Quotation Item.

## Whose records

One rule for every customer page in this app, `/pay` and `/rentals` included:
`stripe_payments.core.api.get_portal_customers`. A user's Contact (by `Contact.user`, else by
email), then that Contact's Customer links. Every list is filtered to those Customers and to
submitted records, and names the fields it reads.

Suppliers get the same rule with Supplier links: `supplier.portal_suppliers`, through the same
`parties.contacts_for_user`.

ERPNext's stock portal pages decide differently, through `Customer.portal_users` and
`Supplier.portal_users` rows. We never fill those rows, and `Portal Settings.default_role` stays
blank. With that setting filled, ERPNext would create a Customer or Supplier for anyone with the
role at sign-in.

## Only staff-made Contacts count (`parties.py`)

The ownership rule is only as good as the Contacts it reads. On production the `All` role, which
every Website User holds, may create Contacts and Addresses. So `parties.py` adds two layers
(v1.863.0, from the independent review of #1538):

1. **A portal account or guest never writes a Contact or an Address.** A `has_permission` hook
   refuses create, write, delete, submit, cancel, amend and share. A `validate` wall refuses any
   such save that was not made with `ignore_permissions`. System flows (an events agreement's
   signer, a web buyer, a staff invite, frappe's own User-to-Contact sync) save with that flag and
   are unaffected.
2. **`contacts_for_user` ignores any Contact a Website User owns.** `Guest` and `Administrator`
   count as the system: an agreement signed through its emailed link makes the signer's Contact
   while the session is Guest. It reads `owner`, not `modified_by`, because frappe's
   User-to-Contact sync saves a person's own Contact as them whenever they edit their profile.

Every resolver uses it:

- `get_portal_customers`;
- `supplier.portal_suppliers` and the "new request" email's audience (portals S1);
- `sapphire_maintenance.permissions._customers_for_user`;
- the training `_customer_for_user` lookups.

`tests/test_customer_account_portal.py` fails the build if any other code reads `Contact.user` to
find a party.

ERPNext's own door is `Customer.portal_users` / `Supplier.portal_users`, which its stock print,
list and payment-request endpoints read. A save that adds a row is refused. The invite also
refuses while any row or any Payment Gateway Account exists, because ERPNext's RFQ flow adds
Supplier rows past validation.

## The invoice history rule (commerce plan D17)

Every Sales Invoice on production before the cutover came from QuickBooks, and 163 still show a
balance, some from 2010. Many are likely payments QuickBooks recorded that never reached ERPNext.

- **Customers See Invoices From set:** only invoices dated on or after it show, on `/my-account`
  and `/pay`, and only those can be paid on `/pay-card` or opened as a PDF.
- **Not set:** invoices that came from QuickBooks (they have a `QuickBooks Sync Mapping` row) are
  hidden and refused. Invoices made in ERPNext, rental invoices say, show as before.

The payment endpoints check the rule after their own ownership check
(`stripe_payments.core.api._portal_shows`), so typing a hidden invoice's number pays and opens
nothing, with the same answer as another customer's invoice.

## Suppliers: quote requests (S1)

**What a supplier sees.** `/supplier` lists the submitted Requests for Quotation whose supplier
table names one of their Suppliers, newest first, each marked **To answer** or **Answered**. A
request opens with its lines (item, quantity and unit, needed-by date, their own part number when
the Item records one) and the request's message to suppliers as plain text. The other suppliers on
a request are never read into the page. A draft, canceled, missing or someone else's request gets
one answer: not found.

**The answer.** A price on every line, and optionally a lead time in days and a note per line, a
quote reference, and a "prices good until" date (today to a year out). `answer_request` reads only
those fields from the request body. It builds one **draft** Supplier Quotation:

- item, quantity, unit, warehouse, material request, cost center and accounting dimensions from the
  request's own row, and the project from the row or the request;
- company from the request, currency from the supplier, pricing rules off;
- price-list rate, discount and margin written as 0, so the typed rate is the price and nothing
  else is. The saved document is checked, and one that comes back with any of those fields filled
  is refused and logged, never kept.

One answer per supplier per request, drafts included, as in ERPNext; the request's row is locked
while that is checked. Purchasing gets a bell notification and a comment on the request. To change
an answer, the supplier asks purchasing, who edit the draft.

**The "new request" email** replaces ERPNext's RFQ email, which makes a supplier's account with a
set-your-password link. When purchasing submits a request, each supplier on it is emailed:

- only while **Invitations Open** is ticked;
- to the row's Contact when that person has a portal account, otherwise to every portal account
  (an enabled Website User) linked to that supplier, so somebody never invited gets nothing;
- with no sign-in key: the button opens `/supplier`, which sends a ten-minute link;
- skipping an address ERPNext emails itself, when somebody ticked that row's **Send Email** box.

It never raises, so it cannot stop a submit. ERPNext's **Send Email** (per supplier row) and **Send
Attached Files** (on the request) now default to unticked, so ERPNext emails and attaches nothing
unless a person ticks the box.

**ERPNext's own supplier endpoints.** `route_guard` closes the stock `/rfq`,
`/supplier-quotations`, `/purchase-orders` and `/purchase-invoices` pages. Two POST endpoints
behind them are not pages, so `stock_endpoints.py` refuses them for portal accounts:
`make_purchase_invoice_from_portal` (a supplier has no business drafting a bill) and
`create_supplier_quotation` (replaced by `answer_request`). Staff get ERPNext's functions
unchanged.

## The portal home and ERPNext's stock pages

frappe 16.61.0 sends a customer who signs in with an emailed link to Portal Settings'
`default_portal_home`. On production that was `/desk`, which refuses Website Users. The patch moves
it to `/my-account`, but only when it still points at the Desk or is blank.

A Role home page would have been wrong: staff hold the Customer role, and frappe reads role home
pages for System Users too. `/` also resolves to the portal home for every user, so `/my-account`
sends staff on to the Desk. An account linked only to a Supplier goes on to `/supplier`.

Unticking a Portal Settings menu row hides it and closes nothing. `route_guard.py` closes the pages
themselves. It matches the endpoint frappe hands a page renderer, after `website_route_rules`, so
`/orders` and `/Sales Order` are both caught. It sends only Website Users. Staff keep `/printview`,
which the Desk prints through, and a shared document link still opens `/printview?key=` for someone
signed out. ERPNext's `tasks`, `issues` and `addresses` web forms are left to
`setup/stock_web_forms.py`.

## Invites

**Invite to customer portal** (the Portal group on a Contact) makes or reuses the person's portal
account through `portal_login.ensure_portal_user`: a Website User holding the Customer role, with no
welcome email and the Contact linked. It then emails an invitation from the shared email shell. On a
Contact linked to a Supplier the button reads **Invite to supplier portal** and the account gets the
Supplier role; on one linked to both it reads **Invite to portal** and the account gets both.

The invitation carries **no sign-in key**. It links to `/my-account` (or `/supplier` for a
supplier-only account), which asks for the email and sends a ten-minute link, so a mail filter that
opens every link spends nothing.

It refuses, with the reason, in these cases:

- invitations are closed (**Invitations Open**, ticked by a System Manager after the opening gate);
- the caller may not invite this contact: a customer's contact needs a System, Sales or Accounts
  Manager, a supplier's a System, Purchase or Accounts Manager, one linked to both needs both kinds
  (System or Accounts Manager), and every case needs write on the Contact;
- ERPNext's own portal door is open (a Portal User row or a Payment Gateway Account exists);
- the Contact was made by a portal account;
- the Contact has no Customer or Supplier link, or no email;
- the email is a staff account, or a disabled portal account;
- the Contact already signs in as someone else;
- the email sits on more than one Contact.

The confirmation names every Customer and Supplier the account will show, including those it
already sees through the person's other Contacts.

## Not here yet

- **Order detail, tracking and the order emails:** C2, with the web store.
- **Visit report PDFs:** C2. The record pages behind `/maintenance-records` look unreachable (the
  DocType has no `route` field). This is not checked live.
- **Suppliers' purchase orders and bill status:** S2. **Their own contact details and uploads:** S3.
- **The opening gate:** plan section 6.
