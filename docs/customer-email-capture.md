# Customer email capture: Gmail threads on Accounts, Contacts, Opportunities and Projects

Status: **proposal, waiting for the operations manager's pick** (2026-12-14). Phase 1 of the customer
email capture Task on PRJ-00580. This document changes no code. Facts below were read on 2026-12-14
from prod (frappe 16.63.2, erpnext 16.62.0, this app 1.909.0) and from the frappe source at the
`v16.63.2` tag, not from the `develop` checkout.

## 1. The problem

Account executives and other staff email customers from Gmail (Google Workspace). To keep a record in
ERPNext they copy a whole thread into a Comment. An account executive asked for a way to stop doing
that, and the operations manager wants the same for other staff.

What ERPNext holds today:

- **One received email, ever.** Prod has one Email Account, "Sapphire Fountains"
  (`notifications@`). It sends only: `enable_incoming` 0, `enable_automatic_linking` 0, Basic auth.
  Its 6,430 sent emails are Automated Messages. There are 17 hand-sent emails and 1 received email.
- **Pasting is rare.** 12 Comments look like pasted threads (a `From:` line plus `Sent:`, `Subject:`
  or `wrote:`). One person wrote all 12, between 2025-09 and 2026-11: 11 on Accounts and 1 on a Project.
  The low count does not mean the need is small. It means almost no customer mail reaches ERPNext.

## 2. What exists today

### 2.1 This app's Communication hooks (`hooks.py`, `doc_events["Communication"]`)

| Hook | What it does | What it means for capture |
|---|---|---|
| `api.communication.after_insert_communication` (after_insert) | For **every** received email, queues a Vertex AI reply in the Triton persona. The reply is inserted as a Draft outbound Communication plus an "AI thoughts" Comment. | **Must skip captured mail.** Otherwise every captured customer email costs one AI call and puts a draft reply on the timeline. The build adds the skip. |
| `water_engineering.email_hooks.wrap_design_email` (after_insert) | Wraps emails sent from a Water Feature Design. | Returns at once for anything else. No change. |
| `accounting_intake.channels.email_from_communication` (on_update) | Sends PDF and image attachments of received emails to Document Intake when Accounting Intake Settings has `intake_enabled` **and** an `email_account`. | Prod has `intake_enabled` 1 and a **blank** `email_account`, so it returns. The handler skips other accounts only when the Communication names an Email Account. So the day someone fills that setting, a captured email with no Email Account would have its attachments posted as vendor bills. **The build makes it skip captured mail explicitly.** |
| `crm_enhancements.lead_triage.stamp_first_response` (on_update) | Stamps a Lead's first response. | Lead references only. No change. |
| `public/js/communication.js` | "Suggest Reply" on received SMS. | Not email. No change. |

**Can the accounting intake channel be reused?** Only its shape. It does no reading of its own: a
Frappe Email Account pulls a mailbox, and a Communication hook picks out what it wants. Options (a)
and (b) below use the same shape. The handler itself posts bills and has nothing to reuse for matching
customers.

### 2.2 What Frappe does with an email Communication (v16.63.2)

- **Automatic Contact linking reads the Contact Email table only.** On every email, `Communication.validate`
  runs `set_timeline_links`. That passes each From, To, Cc and Bcc address to `get_contact_name`, which
  reads `tabContact Email`. Every Contact it finds is linked, and so is every Dynamic Link on that
  Contact (its Account, Supplier and so on).
- **That misses most of Sapphire's Contacts.** Prod has 3,150 Contacts. 1,814 keep their email in
  `custom_email`, and only 442 have a Contact Email row. Just 9 have both. So Frappe's own linking
  finds about one emailable Contact in five. Every option needs our own lookup that reads
  `custom_email` too.
- **An Email Account with `create_contact` ticked makes a Contact for every unknown address.** The
  existing account has it ticked. That is harmless today only because the account receives nothing.
  Any account that reads mail for capture must have it off. The build refuses to save a capture
  account with it on.
- **Staff have Contacts too.** 36 Contacts carry an `@sapphirefountains.com` address, so Frappe links
  staff Contacts to their own emails. The build strips links to internal Contacts.
- **`+` addressing (`enable_automatic_linking`)** reads `user+DocType=name@` addresses. Turning it on
  also changes how every address on the site is matched (`get_email_without_link`). We don't need it.
  The build parses its own short tags (section 4.3).
- **Pulling a mailbox drops your own first email.** `InboundMail.process` raises `SentEmailInInboxError`
  for a message whose From is the Email Account's own address and that is not a reply. Duplicates
  are caught by Message-ID **per Email Account**, not site-wide. The pull position (UIDVALIDITY and
  UIDNEXT for each IMAP folder) is stored in the database, and the scheduler queues a new pull on every
  tick. So the deploy's Redis FLUSHDB costs one tick and loses nothing.
- **Parent records react to a referencing email.** `update_parent_document_on_communication` sets a
  record's status from Replied back to Open on a received email. On prod neither Opportunity (stages
  Qualification … On Hold) nor Project has Open or Replied, so nothing flips. ERPNext stamps an
  Opportunity's empty `first_response_time` from the first *sent* Communication that references it. A
  captured outbound email will set it, which is the right meaning.

### 2.3 Who can read a captured email on Desk

- **The timeline shows the full email to anyone who can open the record.**
  `frappe.desk.form.load.get_communication_data` returns every Communication that references the open
  record or is linked to it, **content included**, with no check on the Communication itself. On prod,
  17 of the 19 enabled staff can read Accounts and Projects, and 16 can read Opportunities and Contacts.
  So a captured email reaches the same people a pasted Comment reaches today. The difference is that
  it carries the whole body and its attachments, not just what the person chose to paste.
- **The Communication form and list are narrower.** The roles that can read Communications are System
  Manager, Inbox User, Agent and Agent Manager, plus everyone for their own (`All`, if owner). In the
  list view, anyone without System Manager or Super Email User sees only non-email Communications unless
  an Email Account is assigned to them. Opening a Communication that references a record also needs
  read on that record.
- **The owner can delete their own Communication** (`All`: delete, if owner). If a captured email is
  owned by the person who captured it, "undo" is Frappe's own delete, with no new permission.
- **Attachments** are saved as private Files on the Communication. Whether a teammate without a
  Communication role can download one from the timeline is **not yet verified**. It gets checked on
  TEST before rollout.

## 3. The options

| | (a) Email Account per person, IMAP | (b) Shared capture address | (c) Gmail API, label pull | **(d) "Log to ERPNext" in Gmail** |
|---|---|---|---|---|
| **How** | Frappe reads each opted-in person's mailbox over IMAP with Google OAuth (XOAUTH2). It reads **only a label folder**, such as "ERPNext", because reading INBOX would copy all of their mail. | Staff BCC `log@` when they send and forward customer replies to it. One Email Account reads it. `log+PRJ-00580@` or `[PRJ-00580]` in the subject picks a record. | The app polls each opted-in mailbox for the "ERPNext" label through the Gmail REST API (`requests`, `historyId` kept in the database). | A Google Workspace add-on in Gmail's side panel, on desktop and in the Gmail apps. On an open thread it shows the matched Account, Contacts and open Opportunities and Projects. One click logs the thread to the record it shows, or to one the person picks. |
| **Staff effort per email** | Label the thread, or let a Gmail filter label it. | Add the BCC on every send. Forward every reply, which is 3–4 clicks plus the address. | Label the thread once. Later replies should carry the label (Gmail behavior, to confirm in a pilot). | 1–2 clicks per thread. Later replies need another click; the panel says "2 new messages not logged". |
| **Setup (who clicks what)** | The operations manager: an Internal OAuth client with scope `https://mail.google.com/`, a Connected App in ERPNext, and an Email Account per person. Each person: Authorize. | The operations manager: a mailbox or an alias, plus its credential, and one Email Account in prod. That is a prod write. | The operations manager adds `gmail.readonly` to the OAuth consent screen. Each person: Authorize with Google, as for Calendar Sync. *Variant:* domain-wide delegation on the Drive service account. | The operations manager: an Apps Script project from this repo's files, an Internal consent screen, and a private publish and install for a pilot group (section 6). **No Email Account change on prod.** |
| **Privacy risk** | **High.** The server holds a token per person with full control of that mailbox: read, send and delete (IMAP has no narrower scope). Only the label is pulled, but the token can do much more. | **Low** for BCC and forwarding, because only what is sent there is stored. **Medium to high** if an Admin-console routing rule copies all external mail instead. | **High:** a token per person that can read the whole mailbox sits on the server. The domain-wide delegation variant is **very high**: one key reads **every** mailbox in the domain, opted in or not. Rejected. | **Lowest.** Scope `gmail.addons.current.message.readonly` reaches only the open thread, and only while the panel runs. **Nothing on the server can read mail.** |
| **Cost** | None. | None with an alias. A dedicated mailbox is one Workspace license. | None. | None. |
| **How it fails** | A revoked or expired token stops that person's capture and only logs an error. **Their own first email in a thread is dropped** (`SentEmailInInboxError`), and replies they sent are stored as Received. Two people labeling one thread store it twice. | Forgotten BCCs leave silent gaps, which is the commonest failure. Parsing a forward wrongly lands it on the wrong party. A broken mailbox login stops everyone's capture at once. | A revoked token stops one person, and their settings say so. After about a week without a poll the history runs out, and it falls back to rescanning the label. Either way it can be run again. | **Visibly.** The person sees the error in the panel when they click. A forgotten click is a gap, as it is today. |
| **Replies / threads** | One Communication per message, chained by In-Reply-To. | BCC copies keep their Message-IDs, so outbound threads stay in order. A forward loses the original Message-ID, so inbound threads split. | Gmail's thread ID keeps a thread together, both directions, with the right direction for each message. | Each message is keyed by Message-ID. Logging again changes nothing, and a second person logging the same thread adds no copies. Direction is right. |
| **Attachments** | Saved as Files. | Saved as Files. Inline signature images too, unless filtered out. | Fetched through the API with a size cap. | Sent with the log, with a size cap. Inline signature images are skipped. |
| **Build size** | Small to medium. | Medium (forward parser, tag parser, review queue). | Large (OAuth, sync loop, history, label removal). | Medium (engine and endpoint, plus about 300 lines of Apps Script). |

A **Chrome extension** that reads Gmail's page is the other "one click" route. It breaks whenever
Gmail's page changes, works only in desktop Chrome, and needs a force-install policy. It is not
recommended.

## 4. Matching rules (any option)

One engine on the server takes a message (From, To, Cc, Subject, Message-ID, In-Reply-To, References,
Gmail thread ID where known, body and attachments), who captured it, and an optional explicit target.
It decides where the message lands. Every channel calls it. Most of it is pure and testable without a
bench.

### 4.1 Guards: store nothing

1. **The person has not opted in.** The capture switch is off for them (section 5).
2. **Internal only.** Every address is internal: an internal domain (`sapphirefountains.com` plus any
   configured) or an enabled User's address.
3. **Blocked.** Any address or domain is on the block list. It starts empty, and the operations manager
   adds payroll, benefits and HR providers.
4. **Automated.** The message carries `Auto-Submitted`, `Precedence: bulk/junk`, or a `noreply` sender.

### 4.2 Account and Contacts

1. **Find Contacts.** Each external address (lowercased and trimmed, with any `+tag` removed) is matched
   against `Contact.custom_email` **and** the Contact Email table. Today 446 of the 1,795 distinct
   addresses belong to more than one Contact (duplicates), and all of them get linked.
2. **Find Accounts.** These are the Accounts on the matched Contacts' Dynamic Links.
   - **Exactly one Account:** that is the Account.
   - **Several** (13 addresses map to more than one Account today): it lands on the Contacts only, and
     the person picks the Account (in the panel, or from a queue in the automatic options).
   - **None:** try the domain, unless it is a generic mail domain such as gmail.com or yahoo.com (319
     of the 1,795 known addresses are generic). If exactly one Account has Contacts at that domain, it
     is **offered** as "same company domain". It is never applied without a person's click.
3. **Unknown sender.** **Never create an Account or a Contact.** In the panel the person can search for
   an Account and log to it. In the automatic options the message waits in a review queue, or is
   skipped, as configured.

### 4.3 Opportunity or Project

1. **An explicit target wins.** That is one picked in the panel, `[PRJ-00580]` or an Opportunity name in
   the subject, or `log+PRJ-00580@`. It must belong to the Account, or it is ignored and flagged.
2. **Thread continuity.** If an earlier message of the same thread already landed on a record, the new
   message follows it.
3. **Otherwise, the candidates.** These are the Account's open Opportunities (status not Lost or Closed
   Won, so On Hold counts as open) and open Projects (Active, Client Hold, Parked). When several are open,
   the one whose `contact_person` is a matched Contact wins.
   - **Exactly one:** the message references it.
   - **Several or none:** the message references the Account. The Communication form, and the panel,
     get a one-click **Attach to Opportunity / Project** that lists the candidates.

   Today 85 Accounts have an open record: **59 have exactly one** and 26 have several. All 61 open
   Opportunities come from Accounts, none from Leads.

### 4.4 Landing

- **One Communication per message.** It is medium Email and type Communication. It is **Sent** when
  From is internal and **Received** otherwise. Its reference is the target from 4.3, or the Account.
  Its timeline links are the Account, every matched Contact and the target, but never an internal
  Contact.
- **The capturer is the owner,** so they can delete it. It carries the Message-ID and the Gmail thread
  ID, and records who captured it and through which channel.
- **No Email Account on it,** so `create_contact` can never fire.
- **One copy per message.** If a Communication with that Message-ID already exists, the new capture only
  adds links. No second copy.
- **Skipped hooks.** A flag makes the AI reply draft and accounting intake skip it.

## 5. Privacy

- **Opt-in per person.** A capture switch for each person, which they turn on and off themselves.
  Nothing is captured for anyone who has not turned it on. In option (d), clicking is itself the
  consent for that one thread.
- **Only customer threads.** The guards in 4.1 skip internal-only mail (that covers HR and payroll
  between staff), blocked parties and automated mail. In the automatic options, anything that matches
  no Account goes to the queue, not the timeline.
- **See and undo.** A "My captured email" list shows everything a person captured. **Remove** deletes
  it (Frappe's owner delete), and **Move** re-attaches it to another record. A System Manager can do
  the same for anyone. In option (d) the panel also shows "Logged ✓ · Undo" on the thread.
- **Who sees it.** Everyone who can open the Account, Opportunity or Project (16–17 of 19 staff) sees
  the full email on its timeline. That is the same audience as today's pasted Comment, but with the
  whole body. A timeline entry cannot be hidden per message without patching Frappe. So the rule for
  staff is: **log a thread only if everyone who can open that Account may read it.**
- **Keep less.** Attachments are capped (proposed: 10 MB per file, 25 MB per message), and inline
  signature images are skipped. With option (d), no mailbox token or key is ever stored on the server.
  Given the August 2026 compromise of prod, that is the main reason for the recommendation.

## 6. Recommendation

**Option (d), the Gmail add-on, on top of a shared server engine (section 4).**

- **Lowest privacy risk.** Only the thread a person clicks leaves Gmail. The server holds nothing that
  can read anyone's mailbox.
- **Precise matching.** The person sees where the email will land, and picks when there is more than
  one choice (26 of the 85 Accounts with open records have several). The automatic options would have
  to queue those.
- **Fails visibly,** at the moment of the click. The automatic options fail silently, by a token
  expiring or a BCC being forgotten.
- **Covers both directions and whole threads,** including the person's own first email. (a) drops that
  email, and (b) needs a forward for every reply.
- **Works in the Gmail phone apps.**
- **Leaves prod's mail settings alone.** No Email Account changes.

The cost is a click per thread. If the operations manager prefers **zero clicks**, the runner-up is
**(c) with per-person OAuth**: label once and the rest is automatic, in exchange for a mailbox-read
token per person on the server. The engine is the same, so (c) or a BCC address (b) can be added later
for people who want them.

### Setup for (d): the operations manager's clicks (one time, about 20 minutes)

1. **Create the project.** Go to script.google.com and choose **New project**, named "ERPNext email log".
   Paste the files from `erpnext_enhancements/integrations/gmail_addon/` (the build adds them).
2. **Link a Google Cloud project.** In Project Settings, link a standard Google Cloud project, the one
   that holds the Google Settings OAuth client or a new one. Set its OAuth consent screen to
   **Internal**.
3. **Make a deployment.** Choose **Deploy, then Test deployments, then Install** to try it on your own
   account. Choose **Deploy, then New deployment, then Add-on** for the version others get.
4. **Publish it privately.** In the Cloud project, enable the **Google Workspace Marketplace SDK**. Set
   App Visibility to **Private** and give it the deployment ID. Then, in the Admin console, go to
   **Apps, then Google Workspace Marketplace apps, then Add app**, and install it for the pilot
   group (an OU or a Google Group).
5. **Tell ERPNext about it.** In ERPNext, open **Email Capture Settings**. Paste the add-on's OAuth client
   ID, which is the audience the server checks on each person's Google identity token, and turn on
   the pilot users.

No ERPNext Email Account, Gmail routing rule, domain-wide delegation or IAM change is involved.

## 7. Build plan for (d)

1. **The engine** (`crm_enhancements/email_capture/`): matching (pure and tested without a bench),
   landing, Email Capture Settings (opted-in users, internal and generic domains, block list, the
   add-on audience, attachment caps), a "Captured Emails" list with Remove and Move, an **Attach to
   Opportunity / Project** button on the Communication form, and the guards in the AI-draft and
   accounting-intake hooks.
2. **Endpoints.**
   - `lookup` takes a thread's headers and returns the proposed landing and what is already logged.
   - `log` takes the messages and the target.
   - `undo` and `attach` do what they say.

   All POST-only and rate-limited. The caller is identified by a Google ID token, verified with
   `google-auth`, which is already installed (no new packages). Its `hd` must be the company domain,
   and the token is mapped to an enabled System User with the switch on.
3. **The add-on source** (`integrations/gmail_addon/`): `appsscript.json` and `Code.gs`, plus a README
   with the click-list above.
4. **Tests and release.** A bench-free pytest suite with its own `ci.yml` step, the docs, the version
   bump and the CHANGELOG entry. A check on the TEST VM if it can be reached.

No background job is involved: each log happens in the click's own request, so a deploy's FLUSHDB
cannot lose anything.

## 8. Decisions needed from the operations manager

1. **Which option?** (d) is recommended, (c) is the runner-up, and (b) and (a) are listed for
   completeness.
2. **Who pilots it?** The account executive who asked is the obvious first user.
3. **Are "open" right?** Opportunity open means not Lost and not Closed Won, so On Hold counts. Project
   open means Active, Client Hold or Parked.
4. **Unknown senders in the panel.** May a person search for an Account and log to it, without creating
   a Contact? Recommended: yes.
5. **Attachments.** Include them, with a 10 MB per file and 25 MB per message cap? Recommended: yes.
6. **The block list.** Which payroll, benefits or HR providers go on it from day one?
