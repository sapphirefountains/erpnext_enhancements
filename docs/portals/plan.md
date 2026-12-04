# Customer and supplier portals: plan

**Status:** written 2026-12-01. The operations manager picked the first step and three other choices the same day
([section 5](#5-niks-picks-2026-12-01)). Steps C1 (v1.869.0) and S1 are built in
[`erpnext_enhancements/portals/`](../../erpnext_enhancements/portals/README.md). The ERPNext
tracker is TASK-2026-03337 and the Tasks under it (S1 is TASK-2026-03340).

The operations manager, 2026-12-01: replacing QuickBooks means Sapphire's processes have to be simple and useful.
That means:

1. selling products on the website (the web store, [`../website-commerce/plan.md`](../website-commerce/plan.md));
2. giving **customers** accounts where they see their own information;
3. giving **suppliers** accounts where they fill out and reply to quotation requests.

This plan covers 2 and 3, on `erp.sapphirefountains.com`. It builds on the commerce plan's
section 6 ("the customer's account lives in ERPNext") and does not repeat its research. Everything
here was read at frappe and ERPNext **v16.61.0**, production's versions on the day, and checked
read-only on production. Security specifics are in a note to the operations manager, not in this public repository.

---

## Contents

1. [The short version](#1-the-short-version)
2. [Today](#2-today)
3. [How it is built](#3-how-it-is-built)
4. [Phases](#4-phases)
5. [the operations manager's picks, 2026-12-01](#5-niks-picks-2026-12-01)
6. [The opening gate](#6-the-opening-gate)
7. [What staff do](#7-what-staff-do)

---

## 1. The short version

- **Customers** get one page, `/my-account`. It shows their invoices (with pay links and PDFs),
  orders, maintenance visits and rentals. They sign in with an emailed link: no password, and never
  a staff account. Staff invite them from the Contact, once the operations manager opens invitations.
- **Suppliers** get one page that lists the Requests for Quotation sent to them. They answer each
  line with a price, a lead time and a note, and that becomes a draft Supplier Quotation for
  purchasing to review. Later they also see their purchase orders and whether each bill is paid.
- **Both use this app's own pages**, scoped by the person's Contact links, the rule every existing
  customer page already uses. ERPNext's stock portal pages are closed to portal accounts.

## 2. Today

Checked on production, 2026-12-01.

**Nobody outside the company has a portal account.** No Website User holds the Customer or
Supplier role, and no Customer or Supplier has portal-user rows. The 16 accounts holding Customer
and the 4 holding Supplier are staff.

### What a customer could do if invited today

| Page | What it gives | Gap |
|---|---|---|
| Sign-in | Emailed link only; staff refused (v1.565.0, v1.755.0) | **Lands on `/desk`, which refuses customers**, so every customer sign-in ends on "not permitted" (commerce plan D21) |
| `/pay`, `/pay-card` | Their unpaid invoices, card and bank payment, every payment-safety rule | Lists **every** unpaid invoice, including the QuickBooks-era balances: 163 invoices still show one, some from 2010 |
| Invoice PDF | Their own submitted invoice, the customer print format only | — |
| `/rentals` | Their rentals, site prep, change requests | — |
| `/maintenance-records` | Their submitted visit records, through ERPNext's portal list | The record pages behind the list look unreachable: the DocType has no `route` field, which frappe's document router needs. Not checked live |
| E-sign, visit sign-off, service-call approval | One-page links with a token, no account | — |
| Orders, quotes, projects | Nothing of ours | There are no Sales Orders yet (web orders will be the first); all 708 Quotations are drafts |
| **How an account is made** | Only by signing an events agreement | No staff invite path |

**ERPNext's own portal pages still open by typed address.** That covers orders, invoices, quotations,
shipments, projects, timesheets, material requests and the print view, even with their menu rows
off. They find nothing today, because no Customer has portal-user rows. Some of them show more than a
customer should see, and their Pay button goes around this app's payment guard. They become live the
day the first customer is invited, which is why C1 closes them before any invite.

### What a supplier could do if invited today

Nothing of ours exists. ERPNext v16.61.0 ships a supplier portal: Requests for Quotation, Supplier
Quotations, Purchase Orders and Purchase Invoices. Its access comes from portal-user rows on the
Supplier. It is not safe to switch on as it stands, for these reasons (the specifics went to the operations manager):

- submitting an RFQ creates the supplier's account with a set-your-password welcome email, which
  contradicts email-link-only sign-in;
- by default it emails every attachment on the RFQ to every supplier;
- some quote and bill paths show a supplier more than their own figures;
- drafts open by typed address.

## 3. How it is built

- **One ownership rule.** A signed-in user's Customers come from their Contact (by `Contact.user`,
  else by email) and that Contact's Customer links (`get_portal_customers`). Suppliers get the same
  rule through the Contact's Supplier links (`portals.supplier.portal_suppliers`). ERPNext's stock pages use `portal_users` rows
  instead; we do not fill those, and we keep `Portal Settings.default_role` blank, because that
  setting creates parties on sign-in.
- **Access is an explicit grant per party.** A Portal Access Grant names one Contact, one account and
  one Customer (or Supplier), and is written only by the invite, the rental invite and a signed events
  agreement (`portals/access.py`). Linking a Contact to another customer later gives that account
  nothing new. Typing an email onto a Contact gives no access; frappe's automatic binding of
  a Contact to the User with that email is undone without a grant. Only staff write Contacts and
  Addresses, and a portal account cannot rename itself (`portals/parties.py`, after two independent
  reviews of #1538).
- **Submitted records only**, explicit field lists, and "not yours" answered the same way as "does
  not exist" on every page and endpoint.
- **Every endpoint declares `methods=`**, reads are GET and writes are POST, and nothing is open to
  guests. A guest endpoint would need an entry in `tests/data/guest_endpoints.json`.
- **Bench-free tests pin each rule** (`tests/test_customer_account_portal.py` for C1).

## 4. Phases

### Customers

| Step | What | Depends on |
|---|---|---|
| **C1** (built, v1.869.0) | `/my-account`: invoices to pay and past invoices with PDFs, orders, maintenance visits, rentals. The portal home moves from `/desk` to `/my-account`. ERPNext's stock portal pages send a portal account to `/my-account`, and their menu rows go off. A staff **Invite to customer portal** button on a Contact, refused until invitations are open. The invoice history cut-off (D17) on `/my-account`, `/pay`, `/pay-card` and the invoice PDF | — |
| **C2** | Order detail: lines, shipments with carrier and tracking link, the invoice. "Track your order" and "Your order has shipped" emails. A portal account at a web buyer's first order (D16). Visit report PDFs, the same way as invoice PDFs. Commerce plan phase 3b (TASK-2026-03306) | The web store sync (part 2) |
| **C3** | "Ask a question" from any record (an Issue the customer can follow, D20). Quotes to accept online, once quotes are submitted in ERPNext. Statements | Who answers the questions (D20) |

Projects are not on My account (the operations manager's pick). They come back as their own step when he asks.

### Suppliers

| Step | What | Depends on |
|---|---|---|
| **S1** (built) | `/supplier` lists the submitted Requests for Quotation sent to them. They answer each line with a price, a lead time and a note (plus an optional quote reference and "prices good until" date), which creates a draft Supplier Quotation; that is the only thing they can write. Our invite and a "new request" email replace ERPNext's RFQ email and its password-welcome account. The RFQ defaults change so nothing is emailed or attached unless a person chooses. ERPNext's own portal endpoints for drafting a quotation or a bill refuse portal accounts. Staff invite from the Contact, as for customers | C1's guard and invite (built) |
| **S2** | Their submitted purchase orders (open, received) and each of their bills as paid or unpaid with its due date (the operations manager's pick) | S1 |
| **S3** | They keep their own contact details and upload quote PDFs and certificates | S2 |

## 5. The operations manager's picks, 2026-12-01

Made through question cards and recorded on TASK-2026-03338.

1. **The first build is the customer account** (C1), ahead of the supplier quote page.
2. **Projects stay off My account for now.**
3. **Invites come from a staff button on a Contact**, which refuses until a System Manager ticks
   **Invitations Open** in Portal Access Settings. The operations manager ticks it after the opening gate.
4. **Supplier step 2 shows POs and bill status:** their purchase orders, and each bill as paid or
   unpaid with its due date.

Commerce plan decisions that still hold here: D15 (this app's pages, stock pages guarded), D16 (web
buyers get an account at their first order), D17 (history from a cut-off Accounts reconciles), D20
(the portal question form), D21 (fix the portal home now).

## 6. The opening gate

No real customer or supplier is invited until all of these are done. Each is on the operations manager's Task.

1. C1 is deployed, and one test sign-in as a test customer lands on `/my-account` and sees only that
   customer's records. From that test account, creating a Contact is refused (403), and a Contact the
   account somehow owns grants nothing.
2. ERPNext's own portal door is shut: no Portal User rows and no Payment Gateway Account (the invite
   refuses otherwise).
3. An audit of what the Customer, Supplier, All and Guest roles can reach through the REST and RPC
   APIs, with anything a portal account has no business calling removed.
4. A Cloudflare rate limit on the sign-in and email-link endpoints (commerce plan §6.6).
5. A sign-in page a mail scanner cannot use up: the emailed link opens a page with a Sign in
   button (commerce plan §6.6). Invitations already carry no key: they link to `/my-account`.
6. Accounts names the invoice history cut-off date, and the operations manager enters it in Portal Access Settings,
   or the operations manager records that QuickBooks invoices stay hidden. Until then, invoices that came from
   QuickBooks stay hidden and cannot be paid in the portal.

## 7. What staff do

- **Invite a customer:** open their Contact (linked to the Customer, with the email they use), then
  Portal ▸ **Invite to customer portal**. The confirmation names the email and every customer whose
  records the account will show. The person gets an email with a link to `/my-account`.
- **See or take away access:** the Portal Access Grant list shows who can use which Contact. Delete a
  grant to take that access away; the account itself stays.
- **Refused invites say why:** invitations closed, no customer link, no email, a staff address, a
  disabled account, a Contact that already signs in as someone else, or an email on two Contacts.
- **Invite a supplier (S1):** open their Contact (linked to the Supplier, with the email they
  use), then Portal ▸ **Invite to supplier portal**. A Purchase Manager, Accounts Manager or System
  Manager can press it, once invitations are open. The person gets an email with a link to
  `/supplier`.
- **Ask for prices (S1):** create and submit the Request for Quotation in ERPNext as today. On
  submit, each supplier's invited contacts get our "new request" email. ERPNext's own supplier
  email is off: a request with **Send Email** ticked on a supplier row will not save, and **Send
  Supplier Emails** is refused, because that email makes a password account outside the invite.
  **Send Attached Files** starts unticked; tick it only for files every supplier on the request may
  see. A request takes answers until 14 days after its latest needed-by date; cancel it to close it
  sooner.
- **Review the answer (S1):** the supplier's answer arrives as a draft Supplier Quotation, with a
  bell notification to whoever made the request and a comment on it. Each line carries the
  supplier's rate, lead time and note (**Supplier's Note**). Check it and submit it as today; to
  change an answer for the supplier, edit the draft.
