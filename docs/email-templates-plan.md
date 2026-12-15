# Email templates: branded campaigns and personal emails (options)

Status: **options for the operations manager to pick from** (2026-12-15). Nothing here is built, no
email was sent, and nothing was written on prod while this was researched. Section 6 has the questions
whose answers change the build.

Facts below were read on 2026-12-15:

- from prod, read-only: frappe 16.63.2, erpnext 16.62.0, the `newsletter` app, this app 1.920.1;
- from the frappe source at tag `v16.63.2` and the erpnext source at tag `v16.62.0`, not from the
  `develop` checkouts;
- from the `newsletter` app's source (branch and commit in section 1.3);
- from the sending domain's public DNS records.

The request has two halves, and they have different answers:

- **Mass campaigns:** branded email to customers and prospects (section 2).
- **Personal emails:** a library of templates staff use day to day (section 3).

---

## 1. What exists today

### 1.1 On prod (read-only, 2026-12-15)

| What | Count | What it means |
|---|---|---|
| Email Template records | 9 | 6 stock defaults (HR and delivery), `Request For Quote`, and two this app seeds: `Planner Date Confirmation` and `Supplier Return Request`. None is a sales, PM or service template. |
| Newsletter / Email Group / Email Group Member | 0 / 0 / 0 | The `newsletter` app is installed and has never been used. |
| Campaign / Email Campaign | 0 / 0 | ERPNext's CRM campaigns have never been used. |
| Email Unsubscribe | 2 | Both global, both frappe's install placeholders for `example.com` addresses. No real address is unsubscribed. |
| Contacts with an email address | 2,273 of 3,341 | Most keep it in `custom_email`, not in the Contact Email table. Any audience query must read both. |
| …linked to an Account (Customer) | 1,482 | The core of a customer audience. |
| …linked to a Lead / Opportunity / Prospect | 147 / 67 / 2 | Plus 177 Leads with their own `email_id`. |
| …linked to a Supplier | 57 | Must never be in a marketing audience. |
| Contacts or Leads marked `unsubscribed` | 0 | The stock checkbox exists and has never been set. No consent field exists. |
| Accounts by type | 1,467 Commercial, 360 Residential, 11 Partnership | `customer_group` is blank on almost every Account, so it cannot segment. |
| Accounts with a business size | 560 (242 Large, 121 Medium, 197 Small) | From the account-size work; usable as a segment. |
| Active maintenance contracts | 18 | The natural audience for service-season mail. |
| Staff (enabled System Users) | 19 | 1 has an ERPNext email signature. |
| Staff email sent from the Desk composer, last 90 days | **1** | Staff write to customers from Gmail, not from ERPNext. |
| Email Queue, last 30 days | 556, all Sent | About 20 a day; the busiest day was 42. |
| Sent Communications marked "Read", last 90 days | 1,422 of 1,531 (93%) | Open tracking is on, and the number is not believable as human reading (section 2.6). |

### 1.2 How prod sends mail

Prod has **one Email Account**, "Sapphire Fountains" (the `notifications@` address):

- **Outgoing only.** It sends through Google Workspace's SMTP relay (`smtp-relay.gmail.com:587`,
  TLS, Basic auth). Incoming mail is off, so **no reply and no bounce ever reaches ERPNext**: both
  land in a Gmail mailbox.
- **Every message is From the account**, whoever pressed Send: `always_use_account_email_id_as_sender`
  and `always_use_account_name_as_sender_name` are on. `add_reply_to_header` is on.
- **`send_unsubscribe_message` and `track_email_status` are on.** No signature, footer or brand logo
  is set on the account.
- **The domain is authenticated.** Public DNS has SPF (`include:_spf.google.com ~all`), a 2048-bit
  DKIM key at `google._domainkey`, and DMARC at `p=quarantine` with aggregate reports.
- **Limits that matter here:** the SMTP relay allows each sending user 10,000 unique recipients a day
  and 100 recipients per SMTP transaction ([Google](https://support.google.com/a/answer/2956491)).
  Gmail's bulk-sender rules (one-click unsubscribe, spam rate under 0.3%) are mandatory from 5,000
  messages a day to Gmail addresses, and Google enforces them more strictly since November 2025
  ([Google](https://support.google.com/mail/answer/81126),
  [FAQ](https://support.google.com/mail/answer/14229414)). A campaign to every customer contact
  (about 1,500) is far under both lines, but the same signals decide whether it reaches the inbox.

### 1.3 The framework's building blocks

Read at frappe `v16.63.2`, erpnext `v16.62.0`, and the `newsletter` app's `version-16` branch (commit
`642986c`; the app reports version 0.0.1, so the installed commit is not recorded on prod).

**Email Template** (frappe).

- Fields: `subject`, `reference_doctype` (optional), `response` (rich text) or `response_html` (when
  `use_html`). Desk User can read every template; only System Manager can write one.
- Rendering (`get_email_template`) checks read permission, then runs `frappe.render_template` with
  **the record's fields as the context**: a template says `{{ customer_name }}`, not
  `{{ doc.customer_name }}`. The Jinja environment is sandboxed. HTML templates also get
  `{{ email_signature }}` and `{{ email_footer }}` from the sending account.
- **The composer's picker already filters by DocType**: it lists templates whose `reference_doctype`
  is the open record's DocType, or blank. Picking one replaces the subject and puts the rendered text
  above whatever is in the editor.
- **A DocType can name a default template** (`default_email_template`, set in Customize Form). The
  composer then shows a "Default template: … Apply" banner on a new email. It never applies it by
  itself. No DocType on prod names one.

**The Desk composer** (frappe `communication.js`).

- Its From list is the user's own outgoing User Email rows; no staff member has one, so every composer
  email goes out through the default account, From `notifications@`.
- The signature is added in the browser when the composer opens: the User's `email_signature`, else
  the account's signature if `add_signature` is on (it is off).
- Because the account has `send_unsubscribe_message` on, **every email a person sends from the
  composer ends with a "Leave this conversation" link.** One click stops ERPNext mail to that address
  about that record (a per-record Email Unsubscribe row), with no notice to the sender.

**Unsubscribe** (frappe).

- `frappe.sendmail` adds a signed unsubscribe link only when asked (`add_unsubscribe_link` and a
  `reference_doctype`, plus an `unsubscribe_message` or a Newsletter reference). The link is filled
  in per recipient at send time.
- The default endpoint writes a **per-record** Email Unsubscribe row. A **global** row blocks every
  email to that address, transactional ones included: contracts, sign-off links, payment links.
  Apart from two install placeholders, nothing in frappe creates a global row.
- **No `List-Unsubscribe` or `List-Unsubscribe-Post` header is emitted anywhere** in frappe, erpnext or
  newsletter. That one-click header pair (RFC 8058) is what Gmail and Yahoo require of marketing mail.
  `frappe.sendmail(email_headers=...)` can add it, one call per recipient.
- Unsubscribed addresses are dropped when the queue is built, not when it is sent. Lead, Contact and
  User each have an `unsubscribed` box that frappe's own sending never reads.

**The send queue** (frappe).

- `frappe.email.queue.flush` runs on every scheduler tick (240 seconds by default) and sends up to
  500 queued emails per tick (`email_queue_batch_size`). A row is retried 3 times, then marked Error.
- **frappe has no hourly or daily send limit.** Pacing is the sender's job, through `send_after`.
- Open tracking is a 1×1 pixel that marks the Communication Read. **There is no click tracking.**

**The `newsletter` app.**

- A Newsletter has a subject, Rich Text, Markdown or HTML content, attachments, Email Groups as its
  audience, a sender, an optional hourly schedule, a "Send test email" button, a public web view, and a
  `total_views` count from its own pixel. Only Newsletter Manager can use it.
- **Content is rendered once for everybody** (`{"doc": newsletter}`), so there is no "Hi {first name}".
- **It sends in a fixed 600px-wide box** (`templates/emails/newsletter.html`), the narrow-card look the
  email design system removed, and not in this app's shell.
- Each recipient gets their own queued email, with no Communication. The unsubscribe link opens a
  page of the address's Email Groups; nothing changes until the person submits it, and then only the
  Email Group Member is flagged.
- **Email Group "Import from"** copies a DocType's *first* email field. For Contact that is the stock
  `email_id`, so an import would miss the 1,814 Contacts whose address is in `custom_email`.

**ERPNext Campaign and Email Campaign** (CRM).

- A Campaign is a schedule of Email Templates ("day 0, day 7, day 21"). An Email Campaign runs it for
  **one** Lead, **one** Contact, or one Email Group, from a start date.
- It sends once a day in `daily_maintenance` (no time-of-day control), renders the template against the
  Lead or Contact (an Email Group gets one rendering for all), and honours the Lead's or Contact's
  `unsubscribed` box. Its unsubscribe link stops that one Email Campaign only.
- The Communication it records references the Email Campaign, not the Lead or Contact.

**Auto Email Report** (frappe) mails a saved report's output to staff on a daily, weekly or monthly
schedule. It is for internal reporting, not campaigns; prod has one.

**Replies** reach ERPNext only through an Email Account with incoming mail on, which prod does not
have. frappe then threads a reply by Message-ID onto the record the original email referenced.
Whether Google's relay keeps frappe's Message-ID intact has not been checked on a real send.

### 1.4 This app

- **The email design system** ([`email-design-system.md`](email-design-system.md)). Every email the
  app sends renders through `templates/emails/_shell.html`: the Pillar Stripe letterhead, the four
  pillar colours, a footer with the tagline, components in `_components.html`. Python calls
  `email_style.wrap()` / `render()`; Notification and Email Template bodies call the `ee_*` Jinja
  globals (`ee_email`, `ee_p`, `ee_kv`, `ee_button`, `ee_doc_button`, `ee_callout`, `ee_project` and
  others). `tests/test_email_design.py` fails the build on any email chrome outside the shell.
- **An Email Template can already wear the shell.** `project_enhancements/customer_confirmations.py`
  reads the Desk's Email Template `Planner Date Confirmation`, renders it with an escaped context,
  and wraps the result with `email_style.wrap(..., pillar=...)`. `supplier_returns.py` does the same.
  Both templates are seeded once by an insert-only patch, so the Desk owns the wording afterwards.
  That is the pattern a template library should follow.
- **No mass email of any kind.** Nothing in the app uses Newsletter, Email Group, Email Campaign,
  Email Unsubscribe, `List-Unsubscribe` or a signature. The `marketing/` module is social publishing,
  ad spend, GA4/Search Console and Tracked Links (`marketing/performance/links.py`: UTM-tagged URLs
  and QR codes). `crm_enhancements/attribution.py` already maps `utm_medium=email` to the Lead Source
  "Email Campaign", so campaign clicks that become web leads are attributed once links carry UTM tags.
- **The Gmail add-on** (`gmail_addon/`, v1.911.0) logs the open Gmail thread to an Account, Contact,
  Opportunity or Project. It is built and **not yet switched on** (its setup is section 7 of
  [`customer-email-capture.md`](customer-email-capture.md)). It authenticates with the person's
  Google ID token, calls one endpoint (`api/email_capture.addon`), and already resolves an email
  address to its Account, Contacts and open Opportunities and Projects. It has **no compose trigger**:
  its scopes are read-only for the open message, so it cannot write into a draft today.
- **Composer entry points.** The form kit's "New Email" (`public/js/form_kit/ui/record_tools.js`), the
  Water Feature Design and Fountain Designer email drafts, and the Project accounting notice open the
  stock composer. None passes a template.

### 1.5 Decisions already on record

- **The marketing platform plan (2026-08-13, [`marketing-platform-plan.md`](marketing-platform-plan.md)
  "Decisions taken")**: #12 "Email/SMS on Frappe Newsletter + Twilio/Triton — no new vendor", and #11
  "Consent tracking + unsubscribe": a per-Contact marketing email opt-in with source, timestamp and
  IP, and unsubscribe honoured across channels. The recommended options below follow both. Option M4
  (an outside email service) would reverse #12, and is listed so the trade is visible, not because it
  is recommended.
- **Email capture (2026-12-14):** staff email customers from Gmail, and the Gmail add-on is the way
  their mail reaches ERPNext.
- **The email design system:** one shell; Notification and template bodies use `ee_*` and
  `doc.get()`; customer mail carries the tagline.

---

## 2. Mass campaigns

### 2.1 What a campaign needs, and what is missing

| Need | Today |
|---|---|
| **An audience** from Accounts, Contacts, Leads or Opportunities, by segment | No Email Groups. Email Group's "Import from" misses `custom_email`. Segments that exist in the data: Account type (Commercial, Residential), business size, an active maintenance contract, past or open Projects and Opportunities, Lead status. `customer_group` is blank. |
| **A branded template** | The shell exists for system mail. The Newsletter app sends in its own 600px box. |
| **Consent, unsubscribe, CAN-SPAM** | No consent field. Unsubscribe is per Newsletter Email Group or per record; no one-click header; no postal address in any footer. |
| **Pacing and deliverability** | frappe sends as fast as its queue drains (up to 500 every 4 minutes). The sending address averages 20 emails a day. Bounces never reach ERPNext. |
| **Tracking back to the record** | An open pixel per Communication; nothing for clicks; replies land in Gmail. |

### 2.2 Options

| | Build | The operations manager sets up | Risks |
|---|---|---|---|
| **M1. Newsletter for writing and scheduling, plus a campaign layer in this app (recommended)** | **Medium-large: about 2–3 weeks, in two PRs** (section 2.3). Keeps the Newsletter form (subject, content, test send, schedule, web view) and replaces how it sends: our shell, per-recipient merge, one-click unsubscribe, pacing, a consent field, saved audiences, and a per-recipient log. | A From address for campaigns (section 2.4). The company's postal address checked on its Address record. Google Postmaster Tools for the domain. Approve each campaign's real send. | The most code to own. Deliverability still rides on one domain shared with contracts and invoices (section 2.4). |
| **M2. The Newsletter app as it ships** | **None** (a short how-to). | Email Groups filled by hand or by "Import from", and Newsletter Manager given to whoever sends. | Off-brand 600px box. No one-click unsubscribe header, so the mail falls short of Gmail's and Yahoo's rules for marketing mail. "Import from" misses most Contacts' addresses (`custom_email`). An unsubscribe only flags the Email Group Member, so nothing else in ERPNext knows. No first-name merge. |
| **M3. ERPNext Email Campaign (drip sequences)** | **Small** to use; **medium** to make usable (an audience job that creates one Email Campaign per Lead or Contact). | Campaign schedules of Email Templates. | Built for one recipient at a time; daily batch with no send time; unsubscribe stops one campaign only; the record it keeps references the campaign, not the Account. Drips, if wanted, are better as a later feature of M1. |
| **M4. An outside email service** (a Mailchimp-type service), synced from ERPNext | **Medium** (1–2 weeks): a nightly audience push through its API, and a nightly pull of unsubscribes, bounces, opens and clicks back onto the Contact. | An account with a monthly subscription that grows with the list, the service's DNS records for the domain, and the brand rebuilt in its editor. | **Reverses decision #12** (no new vendor). Customer contact data lives with a vendor. Two places to keep the brand. In return it brings bounce handling, warm sending IPs and per-person click tracking without building them. |
| **M5. Gmail mail merge** (Workspace Business Standard and above include it for outside recipients) | **Tiny**: an ERPNext report that exports an audience to a Google Sheet. | Gmail layouts for the look; the person sending runs the merge. | Up to 1,500 recipients a day per person ([Google](https://support.google.com/mail/answer/12921167)). Gmail adds its own unsubscribe link, but an unsubscribe applies only to that sender and cannot be read back, so ERPNext never learns it and another person's merge reaches the same address. Nothing is recorded in ERPNext. Layouts are not our shell. |

**Recommendation: M1.** It follows the decisions already taken (Newsletter, no new vendor, consent
with unsubscribe), it is the only option that puts campaigns in the brand shell and records them on
the Contact, and it meets the one-click rule that M2 and M3 miss. M5 is a reasonable stopgap if a
campaign is wanted before M1 ships, accepting that its unsubscribes stay in Gmail.

### 2.3 M1 in detail

**PR 1: consent, unsubscribe and sending (about 1–1.5 weeks).**

- **Consent on Contact and Lead.** A "Marketing email" field: Subscribed, Unsubscribed or Not asked,
  with the date and the source (a web form, an import, a person's edit, an unsubscribe click). This is
  decision #11's opt-in record. It is separate from the stock `unsubscribed` box, which the build keeps
  in step.
- **One-click unsubscribe.** Each campaign email carries `List-Unsubscribe` (an HTTPS link signed for
  that recipient) and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`, plus a visible link in the
  shell's footer. The one-click POST unsubscribes at once. The visible link opens a page with one
  button, because link scanners in mail filters open every GET link and must not unsubscribe anyone.
  Either way the address is set to Unsubscribed on every matching Contact and Lead and every Email
  Group Member. **It never writes a global Email Unsubscribe row**, because that would also stop
  contracts, sign-off requests and payment links.
- **Campaign mail in the shell.** The Newsletter's content is wrapped with `email_style.wrap()`: a
  pillar (or none), the tagline, and a campaign footer with the unsubscribe link and the company's
  postal address (CAN-SPAM). The footer lives in `_shell.html`, so the design tests keep guarding it.
  Content is written in the Newsletter's editor, or from campaign templates built from the
  `_components.html` macros (section 4.2).
- **Per-recipient sending.** The Newsletter's send is replaced (`override_doctype_class`): one rendered
  email per recipient, so `{{ first_name }}`-style merge fields work and each gets its own headers.
  Recipients are checked again at send time, so someone who unsubscribes after the campaign is queued
  is still skipped.
- **Pacing.** A campaign is spread over the day with `send_after`, at a rate set on a settings page
  (for example 200 an hour), and stops itself if the bounce or failure share passes a limit. The first
  campaigns go to the most recently active Accounts first.
- **Test and approval.** "Send test" goes only to the person pressing it. A real send needs a
  manager's approval on the Newsletter. No campaign email goes anywhere without the operations
  manager's explicit OK for that send.

**PR 2: audiences and tracking (about 1 week).**

- **Saved audiences.** A "Campaign Audience" record holds a recipe of ticks and choices: Account type,
  business size, active maintenance contract, a Project finished in the last N years, an open
  Opportunity, Lead status, include or leave out Residential. It shows a live count and a sample, and
  fills its Email Group before each send, reading both `email_id` and `custom_email`. It always leaves
  out supplier Contacts, staff addresses, disabled Contacts (`custom_disabled`), the email-capture
  block list, and anyone Unsubscribed (or, under an opt-in model, anyone not Subscribed).
- **A list check before the first send.** Address syntax, the domain's mail servers (an MX lookup from
  our own server), role addresses and duplicates, so the first campaign does not bounce off years-old
  addresses.
- **A per-recipient log.** One row per recipient per campaign: queued, sent, failed, opened, unsubscribed.
  A small "Campaigns" panel on the Contact and the Account shows it, instead of 1,500 Communications
  cluttering the timelines.
- **Opens**, through a signed per-recipient pixel. They are shown as an indicator, not a fact
  (section 2.6).
- **Clicks**, by UTM tags. Every link to the website gets `utm_source=newsletter`,
  `utm_medium=email` and the campaign, through the existing Tracked Link code, so GA4 and the
  Marketing Performance page count visits per campaign, and `attribution.py` already turns
  `utm_medium=email` into the Lead Source "Email Campaign". This counts per campaign, not per person.
- **Replies** go to the Reply-To address chosen per campaign (a monitored team mailbox), where staff
  can log a reply onto the Account with the Gmail add-on.

### 2.4 Sending identity and deliverability

- **The volume is small.** About 1,500 customer contacts, against a relay limit of 10,000 unique
  recipients a day and Gmail's 5,000-a-day bulk-sender line. Volume is not the risk; reputation is.
- **The domain is shared.** Campaigns, contracts, sign-off links and payment links all go out from
  the same domain. If recipients mark a campaign as spam, the contract email after it is more likely
  to land in spam too. The protections are: send only to people with a relationship, make
  unsubscribing one click, keep the spam rate under 0.1% (watch it in Google Postmaster Tools), and
  pace sends.
- **The From address** decides how a campaign reads and where its replies go. `notifications@` reads
  automated. A dedicated address (a "hello" or "news" mailbox, or a pillar's team address) needs its
  own Email Account in ERPNext so frappe sends From it; that is the operations manager's change, through
  the same relay. A sending **subdomain** would isolate campaign reputation completely, at the cost of
  new DNS records; at this volume it is optional.
- **Bounces** come back to the From mailbox, not to ERPNext. The first campaigns need someone to read
  that mailbox; the list check above keeps the count down. Feeding bounces into ERPNext automatically
  needs a mailbox with incoming mail on, which is a later, separate change.

### 2.5 CAN-SPAM in one table

US law applies to commercial email whatever the volume. Most of it is opt-out; the build makes it
automatic.

| The rule | How M1 meets it |
|---|---|
| No misleading From, Reply-To or subject | The From is a real company mailbox; subjects are written by people and reviewed at approval. |
| Say it is an advertisement, unless the person opted in | A line in the campaign footer, dropped for Subscribed recipients if the operations manager prefers. |
| A valid physical postal address | The campaign footer prints the company's address from its Address record. |
| A clear way to opt out, honoured within 10 business days and working for 30 days after the send | One-click and a visible link, applied at once, with signed links that do not expire for at least 30 days. |
| The company answers for anyone who sends on its behalf | M1 sends only from ERPNext, where these rules are built in. With M4 or M5 the company still answers for the service or the person sending. |

Gmail's and Yahoo's own rules add one-click unsubscribe headers on marketing mail and a spam rate under
0.3%. They are mandatory above 5,000 messages a day and recommended below it. M1 covers the first and
gives the tools to watch the second.

### 2.6 What "opened" means

93% of the emails ERPNext sent in the last 90 days are marked Read. That is not people reading. Gmail
loads images through its own proxy, Apple Mail preloads them for privacy, and mail filters fetch them
to scan, and each of those fires the pixel. Open counts are useful only to compare one campaign with
another. Clicks (through UTM tags) and replies are the honest measures.

---

## 3. Personal emails

### 3.1 Where staff actually write

Staff write to customers **from Gmail**. In 90 days, staff sent one email from the Desk composer. The
email capture work found the same (17 hand-sent emails in ERPNext's whole history). So a template
library that lives only in the Desk composer would be used rarely; the place it pays off is Gmail.

The two surfaces behave differently, and the difference is worth knowing before picking:

| | Sent from the Desk composer | Sent from Gmail |
|---|---|---|
| **From** | `notifications@` and the account's name: no staff member has an outgoing mailbox in ERPNext, and the account forces its own address and name anyway | The person |
| **Replies go to** | The person, through the Reply-To header (not yet checked on a real send) | The person |
| **Footer** | A "Leave this conversation" link (section 1.3) | None |
| **In the person's Gmail Sent folder** | No | Yes |
| **Recorded on the ERPNext record** | Always, as a Communication | Only when they press **Log** in the add-on |
| **Signature** | The ERPNext user's `email_signature` (1 of 19 staff has one) | Their Gmail signature |

### 3.2 Options

| | Build | The operations manager sets up | Risks |
|---|---|---|---|
| **P1. A template library in ERPNext, used from the Desk composer** | **Small** (1–2 days). Seed the starter templates (section 4) by an insert-only patch, as the planner confirmation does, each with its `reference_doctype` set, so the stock picker already shows only the ones that fit the open record. Name them by team ("Sales · Quote follow-up"). Add the merge helpers in section 3.3, and a test that renders every seeded template against a sample record. Optionally stop the "Leave this conversation" link on person-to-person composer mail (section 5). | Review the wording before the patch ships. | Used rarely, because staff do not send from the Desk (section 3.1). Mail goes out From `notifications@`, which reads less personal. |
| **P2. P1, plus the same library inside Gmail through the add-on (recommended)** | **Medium** (P1 plus 4–6 days). Two new add-on actions. **Reply with a template**, on the thread card the add-on already shows: it knows the thread's Account, Contacts and open Opportunity or Project, so the person picks a template and presses **Draft reply**; ERPNext renders it against that record, and Gmail opens a reply draft with the text in it. **Insert a template**, in a new email: Gmail gives the add-on the draft's recipients, ERPNext finds their records, the person picks one and a template, and the text lands at the cursor with the subject filled in. Every render is a permission-checked read as that person. | A new add-on version with two more Gmail scopes, also listed in the Marketplace SDK configuration: `gmail.addons.current.action.compose` (write into a draft the person has open) and `gmail.addons.current.message.metadata` (see a draft's recipients). Each person consents once. **The add-on is not switched on yet**, so the first install can include them; afterwards it means a redeploy and a re-consent. | The add-on does not see the Send button, so a sent template is recorded only when the person presses Log (the same as any Gmail mail today). Gmail's composer keeps simple formatting (paragraphs, bold, links, lists) and drops layout, so **personal templates are plain by design**: no letterhead, no tables. |
| **P3. Gmail's own templates only** | **None.** Each person saves canned replies in Gmail (Settings → Advanced → Templates). | Turn the feature on if it is off; show staff. | No merge fields: every name, date and number is typed by hand. Each person keeps their own copies, which drift. Nothing is shared or recorded. Useful as a stopgap, not as the library. |
| **P4. Send from ERPNext as the person, through their own Gmail** | **Small** in code: one OAuth Email Account per person, so the Desk composer sends From them and Gmail files it in their Sent folder. | A Google OAuth client, and each person connects their mailbox. | **Not recommended.** Gmail's SMTP needs the full-mailbox scope, so the server would hold a token that can read every person's whole mailbox. The email capture work rejected exactly this (its option (a)). And staff would still have to start their email in the Desk. |

**Recommendation: P2.** It puts the library where staff already write, reuses what the add-on
already knows about a thread, and keeps one copy of every template in ERPNext, editable in the Desk.
P1 comes with it at little extra cost, for the emails that do start in ERPNext.

### 3.3 Merge fields

- **In the Desk composer** the stock picker renders a template against the open record, with **its
  fields as top-level names**: `{{ name }}`, `{{ customer_name }}`, `{{ valid_till }}`. A field the
  record lacks renders empty; nothing raises. `doctype` and `name` are always there, so a helper can
  be handed the record itself: `{{ ee_greeting_name(doctype, name) }}`. The composer sends the form's
  values from the browser, so an unsaved edit shows up in the email.
- **In Gmail** ERPNext renders the same template the same way, against the record the person picked,
  so one template works in both places.
- **New helpers**, for the values a person needs and a record does not hold directly (all `ee_*` Jinja
  globals, never raising, each with a fallback):
  - `ee_greeting_name(doctype, name)`: the first name of the record's contact, else "there";
  - `ee_sender()`, `ee_sender_phone()`: the person sending (the Desk user, or the add-on's verified
    user);
  - `ee_date(value)`: "Wednesday, March 3" rather than `2027-03-03`;
  - the existing `ee_project(project, number=None)`: "PRJ-00769 · Sample Plaza Fountain", never the
    number alone.
- **Who may edit templates.** A template body is Jinja that runs on the server when someone picks it.
  frappe's environment is sandboxed, but a template can still call the read helpers the framework
  exposes to Jinja. Today only System Manager can write an Email Template, and every Desk user can read
  and use them. The recommendation is to keep it that way and widen it to one named manager role later
  if the wording needs a non-admin owner. Everyone else picks a template and edits the text in their
  own draft.

### 3.4 Signatures

| | Build | Set-up | Risks |
|---|---|---|---|
| **S1. ERPNext generates each person's standard signature (recommended)** | **Small** (1 day). One signature design in the brand palette: name, title, mobile and office phone, the web address, from the User and Employee records. A **Copy my signature** button on the user's settings shows it ready to paste into Gmail, and the same HTML fills the ERPNext `email_signature` for Desk sends. | Each person pastes it into Gmail once (a minute each). | A person can still change their Gmail signature; nothing enforces it. A logo image in a signature is often shown as an attachment or blocked, so the signature is text and colour, with no image. |
| **S2. Push signatures into every Gmail centrally** | **Medium** (2–3 days). A job writes each person's Gmail signature through the Gmail API. | A Google admin grant: domain-wide delegation of `gmail.settings.basic` to a service account, and its key stored on the server. | A service account that can change every staff member's Gmail settings is a powerful credential to hold, for a one-off job. |
| **S3. Leave signatures as they are** | None. | None. | Mixed signatures, and the Desk composer sends with none. |


---

## 4. Starter templates

The wording is drafted after the picks and reviewed before anything ships. Every template is short,
written as a person would write it, and leaves a marked gap where only the sender knows what to say.
None carries a price; where money matters it links to the document. Merge fields are the record's own
fields (top-level names) and the helpers in section 3.3.

### 4.1 Personal templates (P1/P2)

| Team | Template | Used on | When | Merge fields |
|---|---|---|---|---|
| Sales | Thanks for reaching out | Lead, Opportunity | First reply to a web or phone inquiry | `ee_greeting_name(doctype, name)`, the inquiry's pillar from `custom_value_stream`, `ee_sender()`, `ee_sender_phone()` |
| Sales | Design meeting or site visit | Opportunity | Proposing times to meet on site | greeting, `customer_name`, the site address, two blank time slots, sender |
| Sales | Your quote | Quotation | Sending a quote (PDF attached by the composer, or the customer's quote link once that ships) | greeting, `name`, `title`, `ee_date(valid_till)`, sender |
| Sales | Quote follow-up | Quotation | A week or two after sending | greeting, `name`, `ee_date(transaction_date)`, `ee_date(valid_till)`, sender |
| Sales | Checking in | Opportunity | A deal that has gone quiet | greeting, `title` or `customer_name`, sender |
| PM | Welcome and next steps | Project | Right after Closed Won | greeting, `ee_project(name)`, `ee_date(expected_start_date)`, the PM from `custom_project_owner`, sender phone, a blank list of what we need from the customer |
| PM | Before we arrive | Project | Site prep, access, water and power ahead of install | greeting, `ee_project(name)`, `custom_project_address`, `ee_date(expected_start_date)`, a blank prep list |
| PM | Progress update | Project | Weekly or at milestones | greeting, `ee_project(name)`, `percent_complete`, blanks for done / next / needed from you |
| PM | Walkthrough and handover | Project | Substantial completion | greeting, `ee_project(name)`, a blank date, a line offering a maintenance plan |
| Service | Your visit is scheduled | Sapphire Maintenance Record | A one-off visit outside the planner's automatic confirmation | greeting, `ee_project(project, name)`, `ee_date(scheduled_visit_date)`, the technician's name |
| Service | What we found today | Sapphire Maintenance Record | After a visit with something to fix | greeting, `ee_project(project, name)`, `ee_date(visit_date)`, `visit_notes`, a line when `has_out_of_range_readings`, a blank recommendation |
| Service | Startup or winterization | Sapphire Maintenance Contract | Scheduling the seasonal visit | greeting, `ee_project(project)`, `startup_month` or `winterization_month`, sender |
| Service | Your plan renews soon | Sapphire Maintenance Contract | Before `end_date` | greeting, `ee_project(project)`, `ee_date(end_date)`, whether it renews by itself (`auto_renew`); no rates in the text |
| Rent | Your date is on hold | Rental Booking | A hold that needs the agreement and deposit | greeting, `event_name`, `ee_date(event_start_datetime)`, `ee_date(hold_expires_on)` |
| Rent | Event site details | Rental Booking | Confirming delivery, water, power and site contact | greeting, `event_name`, `ee_date(delivery_datetime)`, `site_contact_name`, `power_source`, `water_source` |
| Billing | Friendly payment reminder | Sales Invoice | An invoice past due | greeting, `name`, `ee_date(due_date)`, a link to pay online where the invoice has one; the amount is read from the invoice, never typed into the template |

### 4.2 Campaign templates (M1)

Each is a Newsletter content block built from the shell's components (`ee_h`, `ee_p`, `ee_button`,
`ee_callout`) under a pillar, with merge fields per recipient.

| Pillar | Campaign | Audience recipe | Merge fields |
|---|---|---|---|
| Service | Spring startup season | Accounts with a finished fountain Project or an active maintenance contract | first name, Account name, the site (`ee_project`) when there is exactly one |
| Service | Winterization reminder | The same, in the fall | as above |
| Design / Build | What we built this year | Commercial Accounts and open Leads | first name |
| Rent | Rental season opener | Past rental customers and event Leads | first name |

---

## 5. Risks that apply whatever is picked

- **"Leave this conversation" on personal mail.** Every email sent from the Desk composer carries it,
  because the account has `send_unsubscribe_message` on. A customer who clicks it on one Project email
  silently stops every later ERPNext email to them that references that Project, and the sender is not
  told. Turning the setting off is an Email Account change (the operations manager's); P1 can instead drop the link
  from person-to-person composer mail only.
- **One domain carries everything.** A campaign's reputation is the invoices' reputation (section 2.4).
- **Old addresses.** Most Contacts came from the QuickBooks era. Expect bounces on the first campaign
  unless the list check runs first.
- **Opens are noise** (section 2.6). Judge campaigns by clicks and replies.
- **The Gmail add-on is not live yet.** P2 depends on its setup (section 7 of
  `customer-email-capture.md`) happening first, or at the same time.
- **Template code is code.** A template author can make a template read data through the framework's
  Jinja helpers. Keep template writing with a manager role, and render seeded templates in tests.
- **Nothing here may send without a person's go-ahead.** Test sends go only to the person pressing
  Send test; every campaign's real send needs approval.

---

## 6. Questions for the operations manager

Only the questions whose answers change what gets built. Recommendations first.

1. **Mass campaigns: which way?**
   M1, Newsletter plus our campaign layer (recommended) · M5, Gmail mail merge now and M1 later ·
   M4, an outside email service · not now.
2. **Who may a campaign go to?**
   - (a) **People we already do business with, opt-out (recommended):** customer and Lead contacts with
     an address, minus suppliers, staff, disabled Contacts and anyone who unsubscribed. CAN-SPAM
     allows it, and everyone starts as "Not asked".
   - (b) **Opt-in first:** the first campaign is a one-time "Would you like our seasonal emails?" invite,
     and later campaigns go only to people who said yes. Smaller lists, cleanest reputation; the build
     adds the invite and confirm steps.
   - (c) **Customers only, opt-out:** as (a) without Leads.
3. **Personal templates: where?**
   P2, in Gmail and in the Desk (recommended) · P1, the Desk composer only · P3, Gmail's own templates,
   no build.
4. **Signatures?**
   S1, ERPNext generates them and each person pastes theirs into Gmail once (recommended) · S2, pushed
   into every Gmail centrally (a Google admin grant) · S3, leave them.
5. **Per-person click tracking?**
   No: count clicks per campaign through UTM tags and GA4 (recommended; the Marketing insights work
   chose UTM tags over a counting redirect for the same reason) · Yes: every link becomes a signed redirect
   through ERPNext, a new public address, so the Contact shows what each person clicked.

---

## 7. After the picks

- **Only the picks get built, as draft PRs**, each with its own version bump and CHANGELOG entry,
  merged by the Sapphire Manager. The likely split:
  1. P1 + S1, plus the composer's "Leave this conversation" fix: small, first.
  2. P2: the add-on's two actions, timed with the add-on's first install.
  3. M1 PR 1 (consent, unsubscribe, sending), then M1 PR 2 (audiences, list check, tracking).
- **Templates reach prod only through a reviewed PR and an approved deploy**: an insert-only patch
  seeds them once, after which the Desk owns the wording. No Email Group, Newsletter or template is
  created on prod by hand.
- **No email is sent**, test sends included, without the operations manager's OK for that send.
- **The operations manager's own steps**, whichever options are picked:
  - review the template wording before its PR is marked ready;
  - choose the campaign From and Reply-To addresses, and create that Email Account (M1);
  - check the company's postal address on its Address record (M1);
  - add the domain to Google Postmaster Tools (M1);
  - include the two compose scopes when installing the Gmail add-on (P2);
  - decide whether to turn off "Send unsubscribe message" on the Email Account (section 5).
