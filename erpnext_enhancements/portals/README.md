# Portals

Accounts for Sapphire's customers and suppliers on `erp.sapphirefountains.com`, so they can see
their own records. The plan, and the operations manager's picks of 2026-12-01, are in
[`docs/portals/plan.md`](../../docs/portals/plan.md). The ERPNext tracker is TASK-2026-03337.

**Step C1 (v1.869.0) is the customer account. Step S1 is the supplier's quote requests:** a
supplier answers Requests for Quotation on `/supplier`. Next is S2, their purchase orders and bill
status. Nothing in this module is open to guests.

## Files

| File | What it does |
|---|---|
| `access.py` | `grant_portal_access`, the one way an account gets access (Portal Access Grants per party, then the Contact bound), `contact_for` (the Contact on one customer whose own address it is), `contact_email` (`email_id`, else `custom_email`) |
| `parties.py` | Which parties an account sees (`parties_for_user`, `granted_users`), the staff-only writes on Contact and Address, the binding guard, the link-change warning, the User rename guard, and the refusal of new `portal_users` rows |
| `customer.py` | What `/my-account` shows (`account_context`), and the invoice history rule every customer page uses (`visible_invoices`, `invoice_is_visible`) |
| `supplier.py` | S1. Whose requests (`portal_suppliers`), the `/supplier` list and form (`list_requests`, `request_detail`), the answer (`answer_request`, POST), and the "new request" email (`notify_new_request`, `on_submit` of a Request for Quotation) |
| `stock_endpoints.py` | S1. ERPNext's `make_purchase_invoice_from_portal` and `create_supplier_quotation` refuse portal accounts (overrides), and their originals come off the whitelist (`seal_originals`, `before_request`) |
| `invite.py` | **Invite to customer portal** / **Invite to supplier portal** / **Invite to portal** on a Contact: `invite_preview` (GET) and `invite_contact` (POST) |
| `route_guard.py` | `StockPortalRouteGuard`, a `page_renderer` hook: a portal account on any of ERPNext's stock portal pages is sent to `/my-account` |
| `setup.py` | `apply_portal_settings`: the portal home becomes `/my-account`, and the stock Customer/Supplier menu rows go off. Run once by `patches/portal_home_and_stock_menu_off.py` |
| `doctype/portal_access_settings/` | **Portal Access Settings** (Single): **Invitations Open**, and **Customers See Invoices From** |
| `doctype/portal_access_grant/` | **Portal Access Grant**: one row per Contact, account and party; named from those four values; code writes it, deleting one takes the access away |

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

## Access is an explicit grant (`access.py`, `parties.py`)

Two independent reviews of #1538 found two ways an account could end up tied to someone else's
Customer:

- **Writing a Contact.** On production the `All` role, which every Website User holds, may create
  Contacts and Addresses.
- **Data entry.** frappe's `Contact.validate` (`set_user`) binds a blank `user` to any User with the
  same email on every save.

So:

1. **Access is a Portal Access Grant per party.** A row names one Contact, one account and one
   Customer (or Supplier). `parties_for_user` counts that party only when all of these hold:
   - the Contact's `user` is that account;
   - the Contact still links to the party;
   - a System User or the system made the Contact.

   Linking a granted Contact to one more customer gives nothing, and staff are told so on save.
   Unlinking takes that customer away.

   There is no lookup by email. Every way an account gets access goes through
   `access.grant_portal_access`, which writes the grant and then binds exactly the Contact it was
   given:
   - Invite to customer portal;
   - the rental's Invite to portal;
   - a signed events agreement, through `portal_login.ensure_portal_user`. This grants the booking's
     customer only, through the Contact on that customer whose own address is the signer's, and
     refuses a staff or disabled address before making anything;
   - the switched-off training grant.

   To take access away, delete the grant. The account stays.
2. **No binding without a grant.** `keep_portal_binding_explicit`, a Contact `validate` hook that runs
   after `set_user`, undoes any new binding to a portal account that has no grant.
3. **Only staff write Contacts and Addresses.** A `has_permission` hook and a `validate` wall refuse
   writes by anyone who is not a System User or Administrator. That includes web forms, which frappe
   saves with `ignore_permissions`. Other system saves made with that flag still pass.
4. **A portal account cannot rename itself.** A `before_rename` hook on User refuses everyone but a
   System Manager or Administrator. frappe shares each user's own User with them for writing, and a
   rename moves the email.

**One kind of party per source** (`access.SOURCE_PARTY_TYPES`):

- the customer invite, the rental invite, a signed agreement and training grant Customers;
- only the supplier invite (S1) grants Suppliers.

The account gets the granted type's role only.

**ERPNext's stock read path** for Sales Order, Sales Invoice, Quotation and Delivery Note is closed to
portal accounts and guests by a `has_website_permission` hook (`parties.no_stock_website_read`), which
frappe ANDs with ERPNext's own. A keyed `/printview` link is checked separately and still opens.

**The Contact's address** is `email_id`, else the older `custom_email`, where most of the customer
list keeps it (1,154 of 1,911 customer Contacts on 2026-12-01).

**A new account's Contact is loaded again before it is bound.** ERPNext's `User.after_insert` hook
saves the Contact holding the new address, and saving an older copy would fail `check_if_latest`.

**Who counts as staff:** Administrator, Guest (the system, for Contacts made in a guest session) and
existing System Users. Disabled System Users count too, since much of the customer list was entered
by people who have left. A custom User Type, a Website User and a deleted account do not count.

**Every resolver uses it:**

- `get_portal_customers`;
- the maintenance visit permissions;
- both training lookups;
- `supplier.portal_suppliers` (portals S1);
- the reverse lookups (`parties.granted_users`), which feed training's customer report and board, and the
  supplier portal's "new request" email.

`tests/test_customer_account_portal.py` fails the build on any other read of a Contact's user, any
lookup of Contacts by email (ORM, SQL or query builder; three exact calls are allowed with reasons),
and any other code that makes a Website User.

**ERPNext's own door.** ERPNext's stock print, list and payment-request endpoints read
`Customer.portal_users` / `Supplier.portal_users`. A save that adds a row is refused. The invite
also refuses while any row or any Payment Gateway Account exists, because ERPNext's RFQ flow adds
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
table names a Supplier the account holds a grant for (`parties.parties_for_user(user, "Supplier")`:
only a grant made by **Invite to supplier portal** names a Supplier; a customer's grant never opens
one), newest first, each marked **To answer**, **Answered** or **Closed**. A request takes answers
until 14 days after its latest needed-by date (`supplier.ANSWER_GRACE_DAYS`); after that the page
says so and the endpoint refuses. To close one sooner, cancel it. A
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
- to every enabled portal account granted that supplier (`parties.granted_users(supplier,
  "Supplier")`), so somebody never invited for it gets nothing;
- with no sign-in key: the button opens `/supplier`, which sends a ten-minute link.

It never raises, so it cannot stop a submit.

**ERPNext's RFQ email is off.** It makes a supplier's account with a set-your-password link and adds
a `Supplier.portal_users` row past validation, ERPNext's own portal door around the grant. A
Request for Quotation with **Send Email** ticked on any supplier row is refused on save, with a
message pointing at Invite to supplier portal, and **Send Supplier Emails** is refused for everyone
(`stock_endpoints.refuse_erpnext_supplier_emails`, `stock_endpoints.send_supplier_emails`). **Send
Email** and **Send Attached Files** also default to unticked (Property Setters).

**ERPNext's website permission refuses portal accounts** on Supplier Quotation, Purchase Order and
Purchase Invoice (`stock_endpoints.deny_portal_accounts`, a `has_website_permission` hook). frappe
ANDs every hook for a doctype, so this closes ERPNext's print view and PDF for those documents to a
portal account whatever ERPNext's own hook says; for staff it returns True and changes nothing.

**ERPNext's own supplier endpoints.** `route_guard` closes the stock `/rfq`,
`/supplier-quotations`, `/purchase-orders` and `/purchase-invoices` pages. Two POST endpoints
behind them are not pages, so `stock_endpoints.py` refuses them for portal accounts:
`make_purchase_invoice_from_portal` (a supplier has no business drafting a bill) and
`create_supplier_quotation` (replaced by `answer_request`). Staff get ERPNext's functions
unchanged. All three overridden originals are sealed off the whitelist (`seal_originals`).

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

**Invite to customer portal** (the Portal group on a Contact) gives the person a Portal Access Grant on
that Contact through `access.grant_portal_access`: a Website User holding only its party roles, with
no welcome email, and the Contact bound. It then emails an invitation from the shared email shell. On a
Contact linked to a Supplier the button reads **Invite to supplier portal** (grant source `Supplier
Invite`) and the account gets the Supplier role; on one linked to both it reads **Invite to portal** and
the account gets both.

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
