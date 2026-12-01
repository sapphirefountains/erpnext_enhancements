# Portals

Accounts for Sapphire's customers and suppliers on `erp.sapphirefountains.com`, so they can see
their own records. The plan, and Nik's picks of 2026-12-01, are in
[`docs/portals/plan.md`](../../docs/portals/plan.md). The ERPNext tracker is TASK-2026-03337.

**Step C1 (v1.858.0) is the customer account.** Suppliers come next (S1: answer Requests for
Quotation; S2: their purchase orders and bill status). Nothing in this module is open to guests.

## Files

| File | What it does |
|---|---|
| `parties.py` | Which Contacts may tie an account to a Customer (`contacts_for_user`, `linked`), the write walls on Contact and Address for portal accounts, and the refusal of new `portal_users` rows |
| `customer.py` | What `/my-account` shows (`account_context`), and the invoice history rule every customer page uses (`visible_invoices`, `invoice_is_visible`) |
| `invite.py` | **Invite to customer portal** on a Contact: `invite_preview` (GET) and `invite_contact` (POST) |
| `route_guard.py` | `StockPortalRouteGuard`, a `page_renderer` hook: a portal account on any of ERPNext's stock portal pages is sent to `/my-account` |
| `setup.py` | `apply_portal_settings`: the portal home becomes `/my-account`, and the stock Customer/Supplier menu rows go off. Run once by `patches/portal_home_and_stock_menu_off.py` |
| `doctype/portal_access_settings/` | **Portal Access Settings** (Single): **Invitations Open**, and **Customers See Invoices From** |

Outside the module: `www/my-account.html` + `www/my_account.py` (the page),
`public/js/portals/contact_portal_invite.js` (the Contact button),
`templates/emails/portals/invite.html` (the invitation), and the shared nav bar
`templates/includes/sf_portal_nav.html`, which gains **My Account**.

## Whose records

One rule for every customer page in this app, `/pay` and `/rentals` included:
`stripe_payments.core.api.get_portal_customers`. A user's Contact (by `Contact.user`, else by
email), then that Contact's Customer links. Every list is filtered to those Customers and to
submitted records, and names the fields it reads.

ERPNext's stock portal pages decide differently, through `Customer.portal_users` rows. We never fill
those rows, and `Portal Settings.default_role` stays blank. With that setting filled, ERPNext would
create a Customer or Supplier for anyone with the role at sign-in.

## Only staff-made Contacts count (`parties.py`)

The ownership rule is only as good as the Contacts it reads. On production the `All` role, which
every Website User holds, may create Contacts and Addresses. So `parties.py` adds two layers
(v1.858.0, from the independent review of #1538):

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

## The portal home and ERPNext's stock pages

frappe 16.61.0 sends a customer who signs in with an emailed link to Portal Settings'
`default_portal_home`. On production that was `/desk`, which refuses Website Users. The patch moves
it to `/my-account`, but only when it still points at the Desk or is blank.

A Role home page would have been wrong: staff hold the Customer role, and frappe reads role home
pages for System Users too. `/` also resolves to the portal home for every user, so `/my-account`
sends staff on to the Desk.

Unticking a Portal Settings menu row hides it and closes nothing. `route_guard.py` closes the pages
themselves. It matches the endpoint frappe hands a page renderer, after `website_route_rules`, so
`/orders` and `/Sales Order` are both caught. It sends only Website Users. Staff keep `/printview`,
which the Desk prints through, and a shared document link still opens `/printview?key=` for someone
signed out. ERPNext's `tasks`, `issues` and `addresses` web forms are left to
`setup/stock_web_forms.py`.

## Invites

**Invite to customer portal** (the Portal group on a Contact) makes or reuses the person's portal
account through `portal_login.ensure_portal_user`: a Website User holding only Customer, with no
welcome email and the Contact linked. It then emails an invitation from the shared email shell.

The invitation carries **no sign-in key**. It links to `/my-account`, which asks for the email and
sends a ten-minute link, so a mail filter that opens every link spends nothing.

It refuses, with the reason, in these cases:

- invitations are closed (**Invitations Open**, ticked by a System Manager after the opening gate);
- the caller is not a System, Sales or Accounts Manager with write on the Contact;
- ERPNext's own portal door is open (a Portal User row or a Payment Gateway Account exists);
- the Contact was made by a portal account;
- the Contact has no Customer link or no email;
- the email is a staff account, or a disabled portal account;
- the Contact already signs in as someone else;
- the email sits on more than one Contact.

The confirmation names every Customer the account will show, including those it already sees
through the person's other Contacts.

## Not here yet

- **Order detail, tracking and the order emails:** C2, with the web store.
- **Visit report PDFs:** C2. The record pages behind `/maintenance-records` look unreachable (the
  DocType has no `route` field). This is not checked live.
- **Suppliers:** S1 and S2.
- **The opening gate:** plan section 6.
