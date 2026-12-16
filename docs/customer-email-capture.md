# Customer email capture: Gmail threads on Accounts, Contacts, Opportunities and Projects

Status: **built, not yet set up** (2026-12-14). The operations manager picked option (d), the Gmail
add-on, on 2026-12-14 (section 9 has the picks). The code is in this repository; nothing works until
the Google side and Email Capture Settings are done (section 7), and capture stays off until then.

Facts below were read on 2026-12-14 from prod (frappe 16.63.2, erpnext 16.62.0, this app 1.909.0) and
from the frappe source at the `v16.63.2` tag, not from the `develop` checkout.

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

## 2. What existed before the build

### 2.1 This app's Communication hooks (`hooks.py`, `doc_events["Communication"]`)

| Hook | What it does | What capture does about it |
|---|---|---|
| `api.communication.after_insert_communication` (after_insert) | For **every** received email, queues a Vertex AI reply in the Triton persona. The reply is inserted as a Draft outbound Communication plus an "AI thoughts" Comment. | **Skips captured mail.** Otherwise every captured customer email would cost one AI call and put a draft reply on the timeline. |
| `water_engineering.email_hooks.wrap_design_email` (after_insert) | Wraps emails sent from a Water Feature Design. | Returns at once for anything else. No change. |
| `accounting_intake.channels.email_from_communication` (on_update) | Sends PDF and image attachments of received emails to Document Intake when Accounting Intake Settings has `intake_enabled` **and** an `email_account`. | Prod has `intake_enabled` 1 and a **blank** `email_account`, so it returns today. But it skips other accounts only when the Communication names an Email Account, and captured mail names none. So the day someone filled that setting, a captured customer email's attachments would have been posted as vendor bills. **It now skips captured mail explicitly.** |
| `crm_enhancements.lead_triage.stamp_first_response` (on_update) | Stamps a Lead's first response. | Lead references only. Capture never references a Lead. No change. |
| `public/js/communication.js` | "Suggest Reply" on received SMS. | Not email. No change. |

### 2.2 What Frappe does with an email Communication (v16.63.2)

- **Automatic Contact linking reads the Contact Email table only.** On every email, `Communication.validate`
  runs `set_timeline_links`. That passes each From, To, Cc and Bcc address to `get_contact_name`, which
  reads `tabContact Email`. Every Contact it finds is linked, and so is every Dynamic Link on that
  Contact (its Account, Supplier and so on).
- **That misses most of Sapphire's Contacts.** Prod has 3,150 Contacts. 1,814 keep their email in
  `custom_email`, and only 442 have a Contact Email row. Just 9 have both. So Frappe's own linking
  finds about one emailable Contact in five. Capture does its own lookup, which reads both.
- **Staff have Contacts too.** 36 Contacts carry an `@sapphirefountains.com` address, so Frappe's
  linking would tie staff Contacts (and whatever they link to) to every email they are on. Capture
  therefore puts a captured email's links back after Frappe's validate, on every save (section 4.4).
- **An Email Account with `create_contact` ticked makes a Contact for every unknown address.** The
  existing account has it ticked. Captured email has no Email Account, so this can never fire.
- **Parent records react to a referencing email.** `update_parent_document_on_communication` sets a
  record's status from Replied back to Open on a received email. On prod neither Opportunity (stages
  Qualification … On Hold) nor Project has Open or Replied, so nothing flips. Frappe also stamps an
  Opportunity's empty `first_response_time` from the first *sent* Communication that references it
  (`update_first_response_time`, read at v16.63.2). It measures to the Communication's `creation`,
  which for a captured email is the moment it was logged, not the email's date, so an old thread
  logged today would record a first response of weeks. **Capture puts the field back** as it found it
  (with the record's `modified`), on landing and on Move. A captured email never sets a first
  response; an email sent from ERPNext still does.
- **The timeline prints a Communication's `subject`, `content` and sender's name raw**
  (`timeline_message_box.html`, `form_timeline.js`). Frappe sanitizes fields on save, but
  `sanitize_html` returns any value that parses as JSON unchanged unless `always_sanitize` is passed
  (`utils/html_utils.py`). An outside sender writes all three, so capture sanitizes them itself,
  with `always_sanitize`, before it saves (section 4.4).
- **A reply received by IMAP threads onto a captured email.** Frappe's inbound mail
  (`email/receive.py`, `parent_communication`) looks up the In-Reply-To Message-ID on every
  Communication, with no Email Account filter, and files the reply against that Communication's
  reference. So once ERPNext receives mail, a customer's reply to a message someone captured lands on
  the same Opportunity, Project or Account. That changes ordinary inbound mail. On 2026-12-14 prod's
  one Email Account has incoming mail off, so nothing is received today.

### 2.3 Who can read a captured email on Desk

- **The timeline shows the full email to anyone who can open the record.**
  `frappe.desk.form.load.get_communication_data` returns every Communication that references the open
  record or is linked to it, **content included**, with no check on the Communication itself. On prod,
  17 of the 19 enabled staff can read Accounts and Projects, and 16 can read Opportunities and Contacts.
  So a captured email reaches the same people a pasted Comment reaches today. The difference is that
  it carries the whole body and its attachments, not just what the person chose to paste.
- **The Communication form and list are narrower.** The roles that can read Communications are System
  Manager, Inbox User, Agent and Agent Manager, plus everyone for their own (`All`, if owner).
- **Attachments** are saved as private Files on the Communication. Whether a teammate without a
  Communication role can download one from the timeline is **not yet verified**. It is a check on TEST
  (section 8).

## 3. The options that were compared

| | (a) Email Account per person, IMAP | (b) Shared capture address | (c) Gmail API, label pull | **(d) "Log to ERPNext" in Gmail (picked)** |
|---|---|---|---|---|
| **How** | Frappe reads each opted-in person's mailbox over IMAP with Google OAuth, label folder only. | Staff BCC `log@` when they send and forward customer replies to it. | The app polls each opted-in mailbox for an "ERPNext" label through the Gmail REST API. | A Google Workspace add-on in Gmail's side panel, on desktop and in the Gmail apps. One click logs the open thread. |
| **Staff effort per email** | Label the thread. | BCC every send, forward every reply. | Label the thread once. | 1–2 clicks per thread. |
| **Privacy risk** | **High:** a full-mailbox token per person on the server. | **Low** for BCC; higher with routing rules. | **High:** a mailbox-read token per person on the server. | **Lowest:** the add-on reaches only the open thread, and **nothing on the server can read mail.** |
| **How it fails** | Silently (expired token); drops the person's own first email. | Silently (forgotten BCC). | Silently (revoked token). | **Visibly**, in the panel, at the click. |

A Chrome extension that reads Gmail's page was also considered and rejected: it breaks when Gmail's
page changes and works only in desktop Chrome.

## 4. How a thread is matched and landed

`crm_enhancements/email_capture_rules.py` holds every rule that needs no database (pure, and tested
without a bench). `crm_enhancements/email_capture.py` does the lookups and the writes.

### 4.1 Guards: nothing is logged

1. **The person has not turned capture on** for themselves (their **Email Capture User** row).
2. **Blocked.** Anyone on the thread, in any message, is at a blocked domain or a subdomain of one.
   This wins over everything: a thread that touches payroll is not logged even if a customer is on it.
   The list starts with `intuit.com` (QuickBooks payroll), `empower.com` and
   `empowerretirement.com` (401(k)), and `wcf.com` (workers' compensation). See section 9 on how
   those were checked.
3. **Internal only.** Every address is a staff domain (Email Capture Settings) or an enabled staff
   account's own address.
4. **Automated.** A single message is skipped when it carries `Auto-Submitted` (other than `no`),
   `Precedence: bulk/junk/list/auto_reply`, or a `noreply`-style sender.
5. **Already in ERPNext.** A message whose Message-ID any Communication already has (logged by a
   colleague, or sent from ERPNext itself) is shown as already there and is never changed.

### 4.2 Account and Contacts

1. **Find Contacts.** Each outside address (lowercased; then again without a `+tag`) is matched against
   `Contact.custom_email` **and** the Contact Email table. Today 446 of the 1,795 distinct addresses
   belong to more than one Contact, and all of them are found.
2. **Find Accounts** through the matched Contacts' Dynamic Links, enabled Accounts the person can read.
   - **Exactly one:** that is the Account.
   - **Several** (13 addresses map to more than one Account today): the person picks one in the panel.
   - **None:** the panel offers an Account that has Contacts at the same domain, unless the domain is a
     free mail provider (gmail.com, yahoo.com and the rest of the Free Mail Domains list; 319 of the
     1,795 known addresses are at one). It is only a suggestion; nothing is applied without a click.
3. **Unknown sender.** **Nothing creates an Account or a Contact.** The person can search for an Account
   they can read and log to it.

### 4.3 Opportunity or Project

1. **A record named in the subject wins**: `[PRJ-00580]`, `[SRV-00123]`, `[EVT-00045]` or
   `[CRM-OPP-2026-00229]`. It must belong to the Account and be readable by the person.
2. **Thread continuity.** If a message of the same thread already landed on a record of that Account,
   the rest follows it.
3. **Otherwise, the open records.** Opportunities count as open unless Lost or Closed Won (so On Hold
   is open); Projects are open when Active, Client Hold or Parked.
   - **Exactly one open record:** it is proposed.
   - **Several:** the open Opportunity whose `contact_person` is a matched Contact is proposed, if
     exactly one is.
   - **Otherwise:** the Account alone is proposed.

   The person sees the proposal, with the reason, and can pick another open record or the Account
   alone before logging, or find any other record of the Account (4.5). Today 85 Accounts have an
   open record: **59 have exactly one** and 26 have several.
4. **Which Projects are the Account's** (v1.927.0): those whose customer is the Account, and those
   made from one of the Account's Opportunities, even when the Project names another customer. On
   2026-12-15 that second group was 22 Projects: 21 billed to a different Account, such as a
   contractor on the owner's job (2 of them Active), and one with no customer. The card shows them
   with "via CRM-OPP-…", and names the Opportunity only to someone who may open it. Subject tags,
   Log and Move all use the same rule. **Both links must agree** for a Project that has a customer
   of its own: the Opportunity's `custom_created_project` names the Project *and* the Project's
   `custom_opportunity` names the Opportunity. Both are plain editable Link fields, so one alone
   would let anyone who can edit an Account's Opportunity make another Account's Project count as
   that Account's. A Project with no customer counts through either link. On 2026-12-15, 20 of the
   21 had both links agreeing. The one the rule drops is an Active Service job (SRV-00773) whose own
   `custom_opportunity` names the Opportunity while the Opportunity names a different Project; it is
   still offered under its own customer's Account.
5. **A proposal that is not open is still shown.** A subject tag or an earlier capture can name a
   Completed Project. Log always accepted one; before v1.927.0 the card did not list it and picked
   **The Account only** instead, silently.

### 4.4 Landing

- **One Communication per message**, medium Email, type Communication. It is **Sent** when the sender is
  staff and **Received** otherwise. Its reference is the chosen Opportunity or Project, or the Account.
  Its timeline links are the Account, the matched Contacts that belong to that Account, and the chosen
  record, and nothing else. A Communication `validate` hook puts the links back after Frappe's own
  linking: on insert and Move to exactly these; on any later save to the links the email had before
  Frappe's `validate` ran (a `before_validate` hook notes them). So a link someone adds by hand on the
  Communication form stays, and only Frappe's automatic additions go.
- **What an outside sender wrote is sanitized first.** The body goes through `sanitize_html` with
  `always_sanitize`; the subject and the sender's name are sanitized and then kept as plain text,
  with no tags (section 2.2).
- **One Captured Email row per message** records who logged it, from which Gmail thread, and where it
  landed. Its Message-ID is unique, so two people logging the same message at the same moment cannot
  make two copies.
- **No Email Account on the Communication,** so `create_contact` can never fire.
- **The body** is the HTML when it fits (300,000 characters), else the plain text, marked as shortened.
  Capture sanitizes it before saving, and Frappe again on save.
- **Attachments** follow, one request each, after the messages: a file over the per-file cap (10 MB)
  or past the per-message total (25 MB) stays in Gmail and is named on the panel. Inline signature
  images are not sent. Files are private.
- **Nothing is queued.** Every log runs inside the click's own request, so the deploy's Redis FLUSHDB
  cannot lose one. An upload cut short (an add-on click has about 30 seconds) shows "Upload N
  attachments" on the panel until it is finished.

### 4.5 Picking any record of the Account (v1.927.0)

Asked for by the operations manager on 2026-12-15: when the proposal is wrong, or nothing matched,
the person can still log to the right Opportunity or Project.

- **Once the Account is set** (matched, picked from several, or found with **Search Accounts by
  name** and **Use**), the **Log to** section shows the **Record** dropdown (the open records, the
  proposal picked) and under it **Find another record of this Account**:
  - **Type of record:** Any type, Opportunity, Project, Service job or Event. Service jobs and Events
    are Projects told apart by their **Project Type**, never by the SRV-/EVT- prefix.
  - **Name or number:** every word must be in the record's number, its title, a Project's former
    number (so **PRJ-00566** still finds **SRV-00566**) or the Opportunity it came through.
  - **Include closed and finished ones:** off by default. When it is off and closed records match,
    the card says how many.
- Changing the type or the tick, or pressing **Find**, redraws the card. Gmail cards have no
  search-as-you-type, so the search is a button. At most 25 records are listed, open ones first
  and newest first; with more, the card asks for a narrower search. The record picked before stays
  picked when it is still listed, and a search that leaves one record picks it. Otherwise **The
  Account only** stays picked until the person picks.
- **Nothing matched:** Search Accounts by name → **Use** → the same card, with the picker. The
  several-Accounts card offers the search too, and a matched Account can be swapped in the folded
  **Not this Account?** section.
- **Server side:** the add-on's `records` action (`email_capture.list_records`). It changes nothing
  and needs capture turned on. It refuses an Account the person cannot open before it reads
  anything. It reads the Account's records with `frappe.get_list` as the person, so a record they
  cannot read is neither listed nor counted, and it checks each listed record again with `can_read`.
  A DocType the person cannot read is left out of **Any type**. It reads at most 500 records per
  DocType and returns 25. **Log refuses any record that is not the Account's** (`wrong_account`),
  whatever the add-on sends.
- **Not offered:** Quotations (capture has never logged to one), and the 227 Projects with no
  customer and no Opportunity (86 of them closed Service jobs and Events), which belong to no Account.

### 4.6 Keep logging a thread (v1.928.0)

Picked by the operations manager on 2026-12-15 (W1 in section 11): new emails on a thread already
logged follow it into ERPNext when the person opens the thread.

- **Turning it on.** Tick **Keep logging new emails on this thread** before pressing **Log**, or press
  **Keep logging new emails** on a thread you already logged. One email of the thread logged by you is
  needed, because that is what says where new ones go. ERPNext keeps one **Watched Email Thread** row
  per person and thread, at most 50 per person.
- **What happens.** Each time you open the thread in Gmail with the panel open, or press **Refresh**,
  the add-on logs its new emails before it draws the card, and says so ("Kept logged: 1 new email to
  PRJ-00580."). They go through the same Log, with the same guards (4.1) and the same read checks,
  to where **your newest capture on the thread** went. So **Move mine here** moves where new emails go
  as well. The add-on sends no Account or record for it: ERPNext decides. Attachments get 8 seconds
  of uploading; what is left is offered by **Upload N attachments**, as after Log.
- **What it sends.** Opening the thread sends its headers, as for any thread (section 6). The add-on
  sends bodies only for the emails ERPNext then marks new, and only when ERPNext says the thread can
  still be logged. When the lookup says the thread is now skipped (a blocked address joined it, say),
  the add-on ends the watch and sends nothing more. When you can no longer open the Account or the
  record, or the record now belongs to another Account, ERPNext would refuse the log, so the add-on
  sends nothing at all: the card says so and offers **Stop**, and the watch waits for you. A thread
  in **Spam** is never kept logged on open either: the catch-up logs without a click, and a spoofed
  reply Gmail flagged must not land on a customer's record because someone opened it. The card says
  so; **Log** still works, as your own decision.
- **An email taken out of ERPNext stays out.** Undo, or deleting the email in ERPNext, records its
  Message-ID in **Withdrawn Email**. A watch never logs that email again, including a colleague's
  watch on the same conversation from their own mailbox, where it would otherwise look new. The card
  says "1 of them was taken out of ERPNext earlier". Only someone pressing **Log** brings it back,
  and that clears the record.
- **A closed record keeps receiving.** A watch on an Opportunity that is Lost or Closed Won, or a
  Project that is Completed or Cancelled, keeps logging there. The card shows the record's status and
  says the record is closed, so the person can stop keeping the thread logged if it should not follow
  it there. The hourly check (4.7) does not log to a closed record: only an open thread does.
- **Nothing happens while Gmail is closed**, or on a thread you do not open. A Workspace add-on has no
  trigger for new mail (section 11). The hourly check (4.7) fills that gap once it is switched on.
- **It ends**, and the row is deleted, when:
  - you press **Stop keeping it logged** on the thread, or **Stop** under **Threads you keep logged**
    on the add-on's home card;
  - you **Undo** any email you logged on the thread (from the thread or the home card), or the email is
    deleted in ERPNext (its Captured Email row or its Communication). The email is new again to the
    thread, so it would otherwise be logged straight back;
  - you turn capture off for yourself, a System Manager unticks your **Email Capture User** row, or the
    row is deleted. Turning capture back on does not restart them;
  - your ERPNext User is disabled (a User `on_update` hook). Enabling it again does not restart them;
  - one of the thread's new emails fails to land (an error, not a refusal). The thread's other new
    emails are still logged, and the card says to press **Log** to try the stuck one by hand, so it
    does not write an Error Log on every open;
  - a new email can no longer be logged there: the thread is now skipped (4.1, for example a blocked
    address joined it), or nothing you logged from it is left in ERPNext. The card says why. (A
    destination you can no longer open, or a record now another Account's, sends nothing instead, as
    above; ERPNext still ends the watch if a log reaches it anyway.)

  While **Turn On Email Capture** is off, nothing is logged, and the rows wait.
- **A colleague's capture does not count.** Gmail thread IDs belong to one mailbox. A thread that only
  a colleague logged offers no **Keep logging**: ask them to turn it on, or log one email yourself.
- **Server side:** the add-on's `watch` and `unwatch` actions, and `log` with `watched`
  (`email_capture.watch`, `unwatch` and `log_watched`). `log_watched` reads where to log from the
  person's own Captured Email rows and calls `log_thread` with `watched`, which skips withdrawn
  emails; a Log that is not a watch's clears the Withdrawn Email rows of what it lands. A refusal about the thread or the record
  deletes the watch and answers ok with the reason, because a refusal would roll the request back, the
  delete with it. `lookup` returns the watch, and where it goes when the person can still open it.
  When the thread's addresses match no Account today, the card is drawn for the watch's Account.

### 4.7 The hourly check (v1.929.0, off until TEST shows it works)

Picked by the operations manager on 2026-12-15 (W2 in section 11), "hourly after TEST": a thread kept
logged (4.6) is also checked about once an hour while Gmail is closed.

- **Off by default, and off on every site until someone ticks it.** Email Capture Settings → **Check
  Kept-Logged Threads Every Hour**. While it is unticked the add-on makes no trigger, lists none and
  reads nothing extra; ERPNext hands out no threads (`watched`) and refuses any hourly log
  (`hourly_off`). Catching up on open (4.6) works the same either way. A site where the settings were
  never saved since v1.929.0 reads the box as unticked, so nothing changes on deploy.
- **Which threads: the person's own list, not ERPNext's.** The add-on keeps, in the person's own
  Apps Script user properties, the list of threads the hourly check may read. Only the person's own
  click puts a thread on it, always the thread open in Gmail: **Keep logging** (the tick by **Log**,
  or the button), or **Check it every hour too**, which the card offers on a thread kept logged before
  v1.929.0 reached their add-on. **Stop**, **Undo** on the thread, and the person's own **Turn email
  capture off for me** take threads off it before ERPNext is even asked, so a broken or hostile
  ERPNext cannot keep a thread on it; so does a watch that ends at log time. When capture is turned
  off for the person any other way (a System Manager), the list stays, but ERPNext has nothing to hand
  out and the trigger deletes itself on its next run. ERPNext is sent the list and can only narrow it:
  it answers which of those to check now and which it no longer watches. The add-on then reads only
  IDs that are on the list and look like Gmail thread IDs (sixteen hex digits), whatever ERPNext
  answers.
- **How it runs.** With the box ticked, opening a kept-logged thread that is on the list makes one
  Apps Script time-driven trigger for that person, `onWatchTick`, every hour (Google picks the
  minute). The home card never makes it: it only says whether it runs. It runs in Google, as the
  person:
  1. sends ERPNext its list (`watched`, with the person's own ID token). ERPNext answers with at most
     **20** of the person's own kept-logged threads among them, the least recently checked first. So
     50 threads take three runs;
  2. reads each of those threads, by its ID, through the Gmail API (`Users.Threads.get`), and nothing
     else of the mailbox: no search, no list, no labels, no history;
  3. asks ERPNext which of its emails are new (`lookup`, marked `hourly`, which stamps **Last Hourly
     Check** on the thread), then fetches and sends bodies only for those, as `log` with `watched` and
     `hourly`, as the catch-up on open does (4.6): never an email taken out of ERPNext earlier, and
     nothing at all for a thread ERPNext now skips, whose watch ends instead. ERPNext logs them
     exactly as in 4.6: same skip rules, same read checks, to where the person's newest capture on the
     thread went; the add-on sends no Account or record. Drafts, trashed messages and messages in
     **Spam** are left out (a spoofed reply Gmail flagged must not land on a customer's record with
     nobody looking), and so are inline images. A large body that Gmail hands over separately is
     fetched too, so no email is logged without its text;
  4. uploads their attachments, within what is left of the run.

  A run stops after about **4 minutes** (Apps Script allows 6); what is left waits for the next one.
  A thread is stamped when it is looked up, not when it is handed out, so the threads a run did not
  reach come first next time; and whatever the lookup answers, so a thread ERPNext refuses (more than
  100 emails, say) or fails on gives up its turn too. A thread deleted from Gmail, or with every email
  in the Trash or Spam, ends its watch, so it stops holding a turn. "Deleted" means Gmail's own
  answer, "Requested entity was not found.", or an error whose HTTP code is 404, never "404" somewhere
  in the text: a 403 names the Cloud project's number and a 429 a timestamp, and either can hold
  those digits, which in the second version unwatched every thread at once. A thread whose
  destination is out of reach (the person can no longer open the record, or it now belongs to another
  Account) leaves the list without a failure: nothing could be logged there, and opening it shows
  why. One that fails (Gmail would not hand it over, or ERPNext refused or failed it) waits for the
  next run; one that fails **three runs in a row** leaves the list, so it cannot write an Error Log
  every hour. While others work, every failure counts against the thread. In a run where every thread
  failed, only ERPNext's refusal or failure of the thread itself does (`failed`, `too_many`): so a
  list ERPNext refuses thread by thread empties in three runs, while an answer that is not ERPNext's,
  a rate limit, `invalid_token` or a Gmail error counts only against the run. It stays kept logged
  when opened, and its card offers **Check it every hour too** again.
- **A closed record is skipped** (the operations manager's pick, 2026-12-15): an Opportunity that is
  Lost or Closed Won, or a Project that is Completed or Cancelled, by the same test the card's
  "closed" uses. With nobody looking, the run decodes and sends no body for it and logs nothing; the
  new emails are not marked logged, and the watch and the list stay. It is not a failure, so it
  costs no strike and writes no Error Log, and the lookup still stamps the thread, so it gives up its
  turn. When the person opens the thread, the catch-up on open (4.6) still runs, with the card saying
  the record is closed, and they decide whether to stop. A record that reopens is checked hourly
  again. ERPNext enforces it too: an hourly `log` to a closed record lands nothing and answers `ok`
  with `skipped: "closed"`. It asks whether the record is closed only after the person may open it
  and it is still the Account's; otherwise the log is refused and the watch ends, as on open.
- **It deletes its own trigger** when ERPNext says there is nothing it may do: the box is unticked,
  capture is off for everyone or for the person, the person has no kept-logged thread on the list, or
  the sign-in is refused (`disabled`, `not_configured`, `unknown_client`, `wrong_domain`,
  `unverified`, `no_account`, `opt_in`, `turned_off`, `hourly_off`). Also when the list is empty,
  without asking ERPNext. And after **three failed runs in a row**: anything that throws (the ID
  token, the fetch, Gmail), an answer that is not ERPNext's (a rate limit, a 403, 404 or 502),
  `invalid_token` (it can pass: Google's certificates failed to load, or a deploy emptied ERPNext's
  cache of them), or a run in which **every thread it tried failed** (with the Gmail API off in the
  Cloud project, every read fails). So an outage cannot keep it firing every hour. A run that works
  resets the count. A run Google itself refuses, for a revoked grant say, never reaches the add-on's
  code, so the add-on cannot count it (section 8). **Stop** on the last thread, **Undo** that ends
  the last watch, and turning capture off in the panel delete it at once. Opening a kept-logged
  thread on the list makes it again, with a fresh count; the home card does not, so a lookup that
  fails every hour is not restarted by every look at the sidebar.
- **The card says so.** "…each time you open it, and about once an hour while Gmail is closed,
  unless the record is closed." On a closed record: "…each time you open it, but not hourly while the
  record is closed." It claims the hourly part only when the thread is on the list and the trigger
  exists, so a person who has not granted the new scopes is told the truth; the home card likewise.
  It offers **Check it every hour too** only on a thread whose destination is in reach.
- **Its first job is the TEST check** (section 7, "Trying the hourly check on TEST"). Whether
  `ScriptApp.getIdentityToken()` returns a token inside a time-driven trigger is not documented by
  Google. **Last Hourly Check** is the proof: ERPNext writes it only for a request whose ID token it
  verified, so a stamped row means the token worked inside the trigger.
- **Testers only, while testing.** Script properties are shared by every deployment of the add-on.
  `TEST_SITE_USERS`, a script property listing Google addresses, sends only those people's add-on to
  TEST; everyone else stays on `ERP_URL` or prod. Every card of an add-on pointed anywhere but prod
  says so in its header ("TEST site: beta.erp.sapphirefountains.com"), so a tester left in the
  property, or `ERP_URL` left on TEST, cannot log real mail to TEST without seeing it.

## 5. Authentication: how ERPNext knows who is clicking

The add-on has no ERPNext session and holds **no API key, password or shared secret**, and neither
does this repository or Email Capture Settings. Each request instead carries the person's **Google ID
token**:

1. Apps Script issues it (`ScriptApp.getIdentityToken()`, with the `openid` and `userinfo.email`
   scopes). It is a JWT signed by Google, valid for about an hour, naming the person and the add-on's
   OAuth client.
2. The add-on sends it in the JSON body (`id_token`), not in an `Authorization` header: frappe 16
   treats any two-part `Authorization` header as an ERPNext credential and refuses the request before a
   guest endpoint runs.
3. `api/email_capture.addon` (guest, POST only, rate-limited per IP and then per person) refuses unless
   **all** of these hold, before it reads or writes anything:
   - email capture is turned on in Email Capture Settings;
   - the token's audience is one of the **Add-on OAuth Client IDs** in the settings, so a token made
     for any other app, even a Google one, is refused;
   - the signature checks against Google's published certificates and the token has not expired
     (`claude_chat.google_token`, which uses google-auth, already installed);
   - Google issued it, the address is verified, and the token's `hd` and the address are the
     settings' Workspace domain;
   - the address is an **enabled ERPNext System User** that is not Administrator or Guest.
4. Only then does the request run as that person (`frappe.set_user`). Every Account, Contact,
   Opportunity and Project shown or written to is then checked with `frappe.has_permission` as that
   person, DocType first, then existence, then the record, so a refusal never reveals whether a record
   exists. A record they cannot read is refused, never quietly linked. The Communication and Captured
   Email rows themselves are inserted with `ignore_permissions` after those checks, because most staff
   hold no Communication role; that is what Frappe's own `add_comment` does after its read check.
5. The request's form data is emptied first, because frappe copies it into any Error Log written during
   the request, and this request carries customer email. (The `id_token` key would be masked anyway.)

An OAuth client ID is not a secret: Google prints it in every token it issues for that client.

## 6. Privacy

- **Opt-in per person.** Each person turns capture on for themselves in the panel. A System Manager
  can turn one person off (untick their Email Capture User row) or everyone (untick Turn On Email
  Capture). **A System Manager's untick sticks.** The row records who turned it off (Turned Off By),
  and the panel turns capture back on only for a person who turned it off themself; for anyone else
  it says a System Manager turned it off, and ERPNext refuses the request too. To let the person
  decide again, tick the row (or set Turned Off By to them). To stop someone who turned it off on
  their own, set Turned Off By to yourself.
- **Nothing automatic until the person asks.** Opening a thread sends its headers (addresses, subjects,
  dates, Message-IDs, attachment names and sizes) to ERPNext to ask where it would land; ERPNext stores
  nothing for that. Only pressing **Log** stores anything, and on a thread the person chose to keep
  logged (4.6), opening it logs its new emails. That stays the person's own choice, per thread, and
  **Stop** ends it. Even then the add-on sends bodies only for the emails ERPNext marks new, and none
  when the thread is now skipped.
- **Withdrawn Email keeps a Message-ID, nothing else.** It records that an email was taken out of
  ERPNext, so that no watch logs it again (4.6): the Message-ID, who took it out and when. No subject,
  address or text. Only a System Manager can read or delete one; deleting one lets watches log that
  email again.
- **Only customer threads.** The guards in 4.1 skip internal-only mail, blocked domains and automated
  mail.
- **See and undo.** The panel's home card lists what the person logged, with **Undo** on each; a thread
  the person logged shows **Undo mine** and **Move mine here**. Undo deletes the Communication and its
  files **permanently**, with no copy kept in Deleted Document, because the usual reason to undo is
  that the email should not be in ERPNext at all. **Undo and Move in the panel reach only what the
  person themself logged, whatever their roles**: the panel sends every Message-ID of the open thread,
  and a colleague may have logged some of them. In Desk, each person can read and delete their own
  Captured Email rows (deleting one deletes its email), and the form has **Move**. A System Manager can
  do that for anyone's row, one row at a time, on purpose. An email already in ERPNext before capture
  is never touched by Undo.
- **Deleting.** A Captured Email row never stops a delete: it is in `ignore_links_on_delete`.
  Deleting the captured Communication deletes its row (a Communication `on_trash` hook). Deleting the
  Customer, Opportunity or Project it points at leaves the row naming a record that is gone, which
  capture treats as no target, and Frappe itself clears the email's reference and timeline link to
  it. A rename or merge rewrites the row's links like any other (`rename_doc`).
- **Who sees it.** Everyone who can open the Account, Opportunity or Project (16–17 of 19 staff) sees
  the full email on its timeline. That is the same audience as today's pasted Comment, but with the
  whole body. So the rule for staff is: **log a thread only if everyone who can open that Account may
  read it.**
- **Templates (v1.924.0) store nothing and send nothing.** **Reply with a template** sends the open
  thread's headers, as opening it already does; **Insert a template** sends the draft's To and Cc
  addresses, which is all the compose window shares (`draftAccess: METADATA`: never the draft's text).
  ERPNext renders the template as the person, against a record they can read, with the fields they
  cannot read removed first (field-level permissions: a Project's money totals sit at permlevel 3),
  and the add-on writes the result into the draft. The person edits it and sends it from Gmail. Templates log nothing, so
  they need no opt-in, and they are offered to a person a System Manager turned capture off for; the
  **Turn On Email Capture** switch stops them along with everything else.
- **No mailbox token on the server.** No mailbox token or key is ever stored on the server, and
  ERPNext never asks Google for mail. Until the hourly check's scopes are granted (4.7, section 7),
  the add-on's own Gmail scope (`gmail.addons.current.message.readonly`) reaches only the thread the
  person has open, while the panel runs. Given the August 2026 compromise of prod, that is the main
  reason for (d).
- **The hourly check (4.7) widens what Google allows the add-on, and the add-on draws the line
  itself.** Plainly: once its two scopes are granted, **`gmail.readonly` lets the add-on read every
  message in the person's mailbox**, Google-side. Google has no narrower scope for reading a thread
  that is not open. And because an administrator accepts the scopes for the add-on (section 7), that
  grant covers every person the add-on is installed for, not only those who keep a thread logged.
  So the add-on does not take ERPNext's word for which threads to read: **it reads only threads on
  the person's own list**, which only their own Keep logging click (or **Check it every hour too**)
  writes, always for the thread open in front of them. ERPNext can narrow that list and never add to
  it. It reads them one at a time by ID, with their attachments: no search, list, label or history
  call, which `test_email_capture.py` pins. It reads them in Google, as the person, and sends ERPNext
  only what Log would send. **What a compromised ERPNext could still do**: answer that every email of
  a listed thread is new, and so receive the full text **and the attachments** of the threads the
  person chose to keep logged hourly, which are threads whose emails it was being sent anyway,
  including one taken out of ERPNext earlier. It could also delay or withhold the checks, and learn
  which threads are on the list. It cannot reach any other thread of the mailbox, and it cannot keep
  a thread on the list: Stop and Undo take it off in the add-on first. `script.scriptapp` lets the
  add-on create and delete its own triggers, nothing more. The add-on still cannot send, change or delete mail.

## 7. Setup: the operations manager's clicks

About 30 minutes, once. Every step is on the Google side or in Email Capture Settings; nothing here
changes an Email Account, a Gmail routing rule, domain-wide delegation or IAM. The add-on's files are
in `gmail_addon/` at the top of this repository. Test against TEST first (steps 1–10), then prod
(steps 11–17).

### Google Cloud project

1. Go to **console.cloud.google.com**. Create a project named **ERPNext email capture** (or pick an
   existing standard project of the organization). Note its **project number** (Dashboard, Project
   info).
2. In that project, open **APIs & Services → OAuth consent screen** (Google Auth Platform → Branding /
   Audience in the newer console). Set **User type: Internal**. App name **ERPNext email capture**, your
   support email, developer contact. Under **Data access** (scopes), add these seven:
   - `https://www.googleapis.com/auth/gmail.addons.execute`
   - `https://www.googleapis.com/auth/gmail.addons.current.message.readonly`
   - `https://www.googleapis.com/auth/gmail.addons.current.message.metadata` (v1.924.0: the compose
     window's recipients, for **Insert a template**)
   - `https://www.googleapis.com/auth/gmail.addons.current.action.compose` (v1.924.0: writing a
     template into a draft)
   - `https://www.googleapis.com/auth/script.external_request`
   - `https://www.googleapis.com/auth/userinfo.email`
   - `openid`

   Save.

### Apps Script project

3. Go to **script.google.com → New project**. Name it **ERPNext email capture**.
4. **Project Settings** (gear icon) → tick **Show "appsscript.json" manifest file in editor**.
5. **Editor**: replace the contents of `appsscript.json` with `gmail_addon/appsscript.before-hourly.json`
   (the seven scopes of step 2; the hourly check's two come later, in steps 27–41), and of `Code.gs`
   with `gmail_addon/Code.gs`. Save (Ctrl+S).
6. **Project Settings → Google Cloud Platform (GCP) Project → Change project**: enter the project
   number from step 1. Confirm.
7. **Project Settings → Script Properties → Add script property**: `ERP_URL` =
   `https://beta.erp.sapphirefountains.com` (TEST). Save.

### Try it on TEST, on your own account

8. **Deploy → Test deployments → Install.** Open Gmail on the desktop. Open the **ERPNext email
   capture** icon in the right-hand side panel and authorize it when asked.
9. The panel says email capture is not turned on yet. Open **Setup details** and copy the **Add-on
   client ID** (it ends in `.apps.googleusercontent.com`).
10. On **TEST** (beta.erp.sapphirefountains.com), open **Email Capture Settings**: paste the client ID
    into **Add-on OAuth Client IDs**, check **Google Workspace Domain** is `sapphirefountains.com`, tick
    **Turn On Email Capture**, and save. Then in Gmail open a customer thread, press **Turn on email
    capture for me**, check where it proposes to land, press **Log**, and look at the Account (and
    Opportunity or Project) on TEST. Press **Undo mine** and check it is gone. Try a thread with a
    blocked domain and an internal-only thread: both must say "Not logged".

### Prod

11. In the Apps Script project, **Project Settings → Script Properties**: delete `ERP_URL` (the add-on
    then uses `https://erp.sapphirefountains.com`). Script properties are shared by every deployment of
    the project, so do this before step 12.
12. **Deploy → New deployment → Select type: Add-on.** Description `v1`. **Deploy.** Copy the
    **Deployment ID**.
13. On **prod**, open **Email Capture Settings**: paste the same client ID, tick **Turn On Email
    Capture**, save. This is the one prod write; it is yours to make.

### Publish privately and install for the staff who email customers

14. In the Cloud project: **APIs & Services → Library → Google Workspace Marketplace SDK → Enable**.
    Then **Manage → App Configuration**:
    - App visibility: **Private**.
    - Installation settings: **Admin install only**.
    - App integration: **Google Workspace add-on → Deploy using Apps Script deployment ID**, paste the
      Deployment ID from step 12.
    - OAuth scopes: the seven from step 2.
    - Developer name, website and email. Save.
15. **Store Listing** (same SDK page): app name, short and long description, category (Productivity),
    the 32 px and 128 px icons, and terms of service and privacy policy links (the company site is
    fine for a private app). **Publish**. A private app is available to the domain at once.
16. **admin.google.com → Apps → Google Workspace Marketplace apps → Apps list → Add app → Add internal
    app**. Pick **ERPNext email capture** → **Admin install** → choose the organizational unit or group
    that holds **all sales and project management staff** → accept the scopes → **Finish**. The add-on
    appears in their Gmail (desktop and phone) within a few hours.
17. Each person turns it on once: Gmail side panel → **ERPNext email capture** → **Turn on email
    capture for me**.

### Already installed before v1.924.0

v1.924.0 adds **Reply with a template** and **Insert a template**, which need the two scopes marked
v1.924.0 in step 2. An add-on that was set up with five scopes needs these clicks once, after the
release reaches prod:

18. **APIs & Services → OAuth consent screen → Data access**: add the two new scopes. Save.
19. **Apps Script project**: paste `gmail_addon/appsscript.before-hourly.json` as `appsscript.json`
    (from v1.929.0 on; before it, `gmail_addon/appsscript.json`) and `gmail_addon/Code.gs`. Your test deployment
    (step 8) runs the pasted code at once; everyone else keeps the old version until step 20. Do not
    set `ERP_URL` to TEST for this: script properties are shared by every deployment, so it would
    point every installed copy at TEST. Trying a template on prod is safe, because rendering one stores
    nothing and the add-on sends nothing.
20. **Deploy → Manage deployments → the add-on deployment → Edit → Version: New version → Deploy.** The
    Deployment ID stays the same.
21. **Marketplace SDK → App Configuration → OAuth scopes**: add the same two. Save.
22. **admin.google.com → Apps → Google Workspace Marketplace apps → ERPNext email capture**: Google
    asks an administrator to accept added scopes for an admin-installed app. Accept them. Until then
    the two template buttons fail for staff; logging keeps working.

**Off switches**, fastest first: untick **Turn On Email Capture** in Email Capture Settings (every
request refused at once); untick one person's **Email Capture User** row (it stays off until a System
Manager ticks it again: section 6); uninstall the app in the Admin console.

### Updating the add-on for the personal templates (v1.926.0)

v1.926.0 changes `Code.gs` only: **Insert a template** gains a **Sign with my title and phone** tick
for the personal templates, and **Draft reply** asks ERPNext to sign them in full. No new scope (the
choice is kept with the Properties service the add-on already uses for `ERP_URL`), so no consent-screen
or Admin console step. After the release reaches prod:

21. **Apps Script project**: paste the new `Code.gs`. Try **Insert a template** from your test
    deployment.
22. **Deploy → Manage deployments → the add-on deployment → Edit → Version: New version → Deploy.**

Until step 22, everyone else's add-on asks for no sign-off, and ERPNext signs personal templates by
the Desk's rule: first name alone for a person with an ERPNext email signature, in full otherwise.

### Updating the add-on for the record picker (v1.927.0)

v1.927.0 changes `Code.gs` and adds one read-only action on the ERPNext side. No new scope, so no
consent-screen, Marketplace SDK or Admin console step. After the release reaches prod:

23. **Apps Script project**: paste the new `Code.gs`. Try it from your test deployment on a customer
    thread: **Find another record of this Account** → **Type of record: Project**, tick **Include
    closed and finished ones**.
24. **Deploy → Manage deployments → the add-on deployment → Edit → Version: New version → Deploy.**

Until step 24, everyone else's add-on works as before.

### Updating the add-on for keep logging (v1.928.0)

v1.928.0 changes `Code.gs` and adds two DocTypes, **Watched Email Thread** and **Withdrawn Email**,
which `bench migrate` creates on the deploy. No new scope (the add-on still reads only the thread that is open), so no
consent-screen, Marketplace SDK or Admin console step. After the release reaches prod:

25. **Apps Script project**: paste `gmail_addon/Code.gs` from `main` as `Code.gs`. The manifest stays
    the seven-scope one: if `appsscript.json` in the editor lists `gmail.readonly`, replace it with
    `gmail_addon/appsscript.before-hourly.json` first. From your test deployment, log a customer thread
    with **Keep logging new emails on this thread** ticked, then try the check in section 8.
26. **Deploy → Manage deployments → the add-on deployment → Edit → Version: New version → Deploy.**

Until step 26, everyone else's add-on offers no **Keep logging**, and nothing changes for them.

**Which manifest to deploy, from v1.929.0 on.** `main` then holds two: `gmail_addon/appsscript.json`
(nine scopes, with the hourly check's) and `gmail_addon/appsscript.before-hourly.json` (the seven
before it, otherwise identical; a test keeps them in step). **Every New version before step 40 is
deployed with `appsscript.before-hourly.json`**, whatever else it is for. A version deployed with the
nine-scope manifest before the domain has accepted the two scopes reaches every installed person.
`Code.gs` from `main` runs with either manifest: without the two scopes it makes no trigger and the
cards say "each time you open it".

### Trying the hourly check on TEST (v1.929.0)

v1.929.0 adds the hourly check (4.7), with two new scopes. **Merging it changes nothing**: the box that
turns it on is unticked on every site, and staff keep the deployed version until step 41. These are all
your clicks; run steps 27–38 before anything on prod. They need v1.929.0 on TEST (merging deploys TEST)
and the v1.928.0 steps 25–26 done first, with the seven-scope manifest, so that staff already run
`Code.gs` from `main`.

**From step 29 until step 41, the editor holds the nine-scope manifest, and only your test deployment
runs it.** If anything else needs a New version in that window, paste
`gmail_addon/appsscript.before-hourly.json` back as `appsscript.json` before deploying it, and
`gmail_addon/appsscript.json` again afterwards to go on testing.

You need a customer thread you control on both ends: an outside mailbox of your own (a personal
address, say) whose address is a Contact of a test Account on **TEST**, and a thread between it and your
work mailbox. Use your own work account throughout: the test deployment is yours alone.

27. **Consent screen.** console.cloud.google.com → the **ERPNext email capture** project → **APIs &
    Services → OAuth consent screen → Data access → Add or remove scopes**. Add
    `https://www.googleapis.com/auth/gmail.readonly` and
    `https://www.googleapis.com/auth/script.scriptapp`. Save. Google shows `gmail.readonly` as
    *restricted*; an **Internal** app needs no verification for it.
28. **Gmail API.** Same project → **APIs & Services → Library → Gmail API → Enable**. (The add-on calls
    it as the Apps Script advanced service named in `appsscript.json`, which needs the API on in the
    project the script uses.)
29. **Apps Script project.** Paste `gmail_addon/appsscript.json` (nine scopes) as `appsscript.json`
    and `gmail_addon/Code.gs` as `Code.gs`, both from `main`. Save. Under **Services** in the editor's
    left bar, **Gmail** should now be listed. Only your test deployment runs this; the deployed version
    staff use does not change. **Do not deploy a New version now** (see above).
30. **Script property.** **Project Settings → Script Properties → Add script property**:
    `TEST_SITE_USERS` = your work address. This sends only your add-on to TEST. Do **not** set
    `ERP_URL` to TEST: it is shared by every deployment and would point everyone at TEST.
31. **TEST settings.** On **beta.erp.sapphirefountains.com**, open **Email Capture Settings**: the
    **Add-on OAuth Client IDs** holds the add-on's client ID, **Turn On Email Capture** is ticked, and
    tick **Check Kept-Logged Threads Every Hour**. Save.
32. **Authorize.** In Gmail (desktop), open the test deployment's panel on any email. It asks you to
    authorize again, for the two new scopes. Accept.
33. **Keep a thread logged.** Open the test thread. The card's header says **TEST site:
    beta.erp.sapphirefountains.com** and it shows TEST's records (your address is in
    `TEST_SITE_USERS`). Log it to an **open** record: the hourly check skips a closed one. Tick **Keep
    logging new emails on this thread**, press **Log**. The card now says "…each time you open it,
    and about once an hour while Gmail is closed, unless the record is closed." (On a thread you kept
    logged before this, press **Check it every hour too** instead: the hourly check reads only threads
    you put on your own list.)
34. **The trigger exists.** Open **script.google.com/home/triggers**. There is exactly one trigger for
    **ERPNext email capture**: function `onWatchTick`, event **Time-based**, **Hour timer**.
35. **Reply with Gmail closed.** From your outside mailbox, reply to the thread. Then **close Gmail**
    and do not open the thread: opening it would catch up on open (4.6), which proves nothing here.
36. **Wait one to two hours.** Google picks the minute within the hour.
37. **What to look for.**
    - In the Apps Script project → **Executions**: an `onWatchTick` run of type **Time Driven**, status
      **Completed**, whose log reads "Keep logging, hourly: checked 1 of 1 threads, logged 1 email."
    - On TEST → **Watched Email Thread** list → your row: **Last Hourly Check** is filled. This is the
      proof that `ScriptApp.getIdentityToken()` worked inside the trigger: ERPNext writes it only after
      verifying the token.
    - On TEST, the record you logged to: the reply is on its timeline, with its attachments.

    **What failure looks like.** **Last Hourly Check** stays empty, and the execution's log reads
    "ERPNext answered invalid_token." (the token was not issued inside a trigger), or "Keep logging,
    hourly: the run failed: …" with an authorization error. After three such runs in a row the
    trigger deletes itself ("3 runs in a row failed"). Either way, W2 cannot work as built: report
    it, leave the box unticked on prod, and skip steps 39–43. Catch up on open (4.6) is not affected.

    **A setup gap, not a failure of W2**: the log reads "a thread could not be read from Gmail: …"
    (the Gmail API is not enabled, or not in the project the script uses) and then "every thread it
    tried failed, so the run counts as failed". **Last Hourly Check** stays empty here too, because
    the thread was never looked up. After three such runs the trigger deletes itself. Do step 28, then
    open the test thread with the panel to make the trigger again, and go back to step 35.
38. **Removing the trigger**, if it misbehaves or once the check is done, any one of these:
    - **script.google.com/home/triggers** → the `onWatchTick` row → **⋮ → Delete trigger**. The sure way,
      and the one to use if runs fail;
    - untick **Check Kept-Logged Threads Every Hour** on TEST: the next run deletes it;
    - **Stop keeping it logged** on the thread, or **Stop** on the home card, for every kept thread;
    - **Turn email capture off for me** on the add-on's home card, or untick **Turn On Email Capture**
      on TEST.

    **Clean up:** delete the `TEST_SITE_USERS` script property **before step 41**. Once a new version
    is deployed, the property would send everyone it lists to TEST (their cards would say **TEST
    site** in the header, but nothing else would stop them).

### Turning the hourly check on for staff (v1.929.0, after the TEST check passes)

In this order, so no one runs a manifest that asks for a scope the domain has not accepted. **Never
deploy `gmail_addon/appsscript.json` (nine scopes) before step 40 is done.**

39. **Marketplace SDK.** Cloud project → **Google Workspace Marketplace SDK → App Configuration → OAuth
    scopes**: add the same two scopes as step 27. Save.
40. **Admin re-accept.** **admin.google.com → Apps → Google Workspace Marketplace apps → ERPNext email
    capture**: accept the added scopes.
41. **Apps Script project**: check the editor holds `gmail_addon/appsscript.json` (its scopes include
    `gmail.readonly` and `script.scriptapp`) and `gmail_addon/Code.gs`, both from the same `main`
    commit; paste them again if unsure. Check `TEST_SITE_USERS` is gone (step 38). Then **Deploy →
    Manage deployments → the add-on deployment → Edit → Version: New version → Deploy.** Staff get the
    two scopes; with the box on prod still unticked, they see no change.
42. **Prod.** Open **Email Capture Settings** on prod and tick **Check Kept-Logged Threads Every Hour**.
    This is the one prod write; it is yours to make. Each person's trigger is made the next time they
    open a kept-logged thread on their list (the home card does not make it). A thread kept logged
    before that offers **Check it every hour too**: the hourly check reads it only once its person
    presses that.
43. **To turn it off for everyone again**, untick that box: each trigger deletes itself on its next run.

**If the panel says "This add-on's client ID (…) is not in Email Capture Settings"**, paste that ID
into the settings: it means the token came from a different OAuth client than the one configured,
for example after the project in step 6 was changed.

## 8. Checks still open

- **Not yet run on a site.** The bench-free tests cover the rules, the refusals and the hooks; nothing
  has been clicked through in Gmail. Step 10 is that check.
- **Attachment download by a teammate without a Communication role**, from the Account's timeline:
  check on TEST in step 10 with a second account.
- **Templates in Gmail (v1.924.0) are not clicked through either.** Check on TEST: **Reply with a
  template** on a customer thread opens a reply draft to the customer (also when the last message on
  the thread is your own); **Insert a template** in a new email to a customer offers that Account's
  records, puts the text at the cursor and, ticked, sets the subject. The compose window's form input
  reaching **Insert** is the one Google behaviour the code assumes without a document to cite.
- **Personal templates (v1.926.0) are not clicked through.** Check on TEST: **Draft reply** with
  "Personal - After our visit or call" ends with your full name, title and phone and no second
  signature. Then **Insert** it into a new email whose Gmail signature is on: with the tick off,
  it signs with your first name above the signature, and the tick stays off the next time. That a
  draft the add-on makes carries no Gmail signature is the Google behaviour this assumes.
- **The record picker (v1.927.0) is not clicked through.** Check on TEST: on a thread whose Account
  has a Completed Project, pick **Project**, tick **Include closed and finished ones**, pick it and
  **Log**; it lands there. A search that finds nothing says so. On a thread with no matching
  Account, **Search Accounts by name** → **Use** → the picker. Changing the type redraws the card at
  once (`setOnChangeAction`); the code assumes the Gmail phone apps do the same, and **Find** does
  the same job if they do not.
- **Keep logging (v1.928.0) is not clicked through.** Check on TEST: log a customer thread with the
  tick on; the card says **Keep logging is on** and where. Reply to it from a second address, open the
  thread with the panel open: the reply is logged before the card draws, with a notice, and lands on
  the same record. **Undo** one email: the notice says keep logging is off. With a second account
  keeping the same conversation logged, undo an email from the first: the second account's next open
  does not log it back, and its card says one was taken out. On the home card, **Threads
  you keep logged** lists the others with **Stop**. That the contextual trigger runs on opening a
  thread in the Gmail phone apps too is Google's documented behaviour, not yet seen here.
- **The hourly check (v1.929.0) is not proven, and that is the point of TEST.** Steps 27–38 are the
  check: that `ScriptApp.getIdentityToken()` returns a token inside a time-driven trigger, which
  Google does not document. Also unseen: which deployment's code a trigger made from the test
  deployment runs (expected: the code it was made from), that the Gmail API's messages read the
  same as `GmailApp`'s for bodies in other charsets (the executed test covers one), and that a large
  body arrives by `attachmentId` as the Gmail API documents (the executed test feeds one). And what a
  **revoked grant** does to the trigger: Google refuses such a run before `onWatchTick` starts, so the
  add-on's own failure count never sees it. Expected: Google stops the trigger, or it fails every
  hour in the Executions list until someone deletes it (step 38). Check on TEST by removing the
  add-on's access at myaccount.google.com → Security → Third-party access, then watching Executions.
- **The `hd` claim.** Google includes `hd` in ID tokens for Workspace accounts; capture refuses a token
  without it. Step 9–10 proves it for Apps Script's tokens.

## 9. Decisions (operations manager, 2026-12-14)

1. **Option:** the Gmail add-on (d).
2. **Who:** all sales and project management staff from day one; the install in step 16 targets that
   group.
3. **Open records:** as recommended. An Opportunity is open unless Lost or Closed Won (On Hold counts);
   a Project is open when Active, Client Hold or Parked.
4. **Unknown senders:** the person may pick an Account by hand; no Contact is created.
5. **Attachments:** included, capped at 10 MB per file and 25 MB per message (Email Capture Settings).
6. **Block list:** Intuit (QuickBooks payroll), Empower Retirement (401(k)) and WCF (workers'
   compensation), as domains `intuit.com`, `empower.com`, `empowerretirement.com` and `wcf.com`,
   editable in Email Capture Settings. **These domains could not be confirmed from ERPNext's own data:**
   on 2026-12-14 the four matching Suppliers had no email address or website, and no Contact or
   Communication on prod used any of these domains. They are the providers' public domains; check them
   against a real payroll, 401(k) and workers' compensation email and add any other sending domain to
   the list. The repository holds domains only, never addresses.

## 10. Where the code is

| File | What it is |
|---|---|
| `crm_enhancements/email_capture_rules.py` | Every rule that needs no database: address parsing, guards, block list, open records, subject tags, target choice, body and attachment caps, token claims. |
| `crm_enhancements/email_capture.py` | Lookups and writes: settings, identity, Contact and Account matching, landing, sanitizing, attachments, undo, move, the two hook guards and the Communication `before_validate`, `validate` and `on_trash` hooks. |
| `crm_enhancements/addon_templates.py` | Email Templates in Gmail (v1.924.0): which templates and records to offer for an email, and one template rendered as the person. |
| `api/email_capture.py` | `addon` (the add-on's one URL) and the Desk Move button's two endpoints. |
| `crm_enhancements/doctype/email_capture_settings/` | The settings (a Single, System Manager only). |
| `crm_enhancements/doctype/email_capture_user/` | Who turned capture on, and who turned it off. |
| `crm_enhancements/doctype/captured_email/` | One row per logged message; delete it to delete the email; Move button. |
| `crm_enhancements/doctype/watched_email_thread/` | One row per person and thread kept logged (v1.928.0); delete it to stop. |
| `crm_enhancements/doctype/withdrawn_email/` | The Message-ID of each email taken out of ERPNext, so that no watch logs it again (v1.928.0). |
| `gmail_addon/` | The add-on: `appsscript.json`, `Code.gs`, and `appsscript.before-hourly.json` (the manifest without the hourly check's two scopes, to deploy until the domain accepts them: section 7). |
| `tests/test_email_capture.py` | The bench-free suite. |
| `scripts/gmail_addon_harness.mjs` | Loads the real `Code.gs` in a node VM with a recording CardService, a fake Gmail thread and a fake ERPNext, for the tests below. |
| `scripts/test_gmail_addon_record_picker.mjs` | The record picker (v1.927.0), executed. |
| `scripts/test_gmail_addon_keep_logging.mjs` | Keep logging (v1.928.0), executed. |
| `scripts/test_gmail_addon_hourly.mjs` | The hourly check (v1.929.0), executed against a fake Gmail API, trigger service and ERPNext. |

## 11. Watching a thread: options (researched 2026-12-15)

The operations manager asked whether new emails on a thread already logged could be added to ERPNext
automatically. They picked W1 and W2 on 2026-12-15, W2 only after TEST shows it works. **W1 is built
in v1.928.0** as "Keep logging" (4.6). **W2 is built in v1.929.0** as the hourly check (4.7), switched
off until the TEST check in section 7 passes. Facts from Google's documentation, read 2026-12-15:

- A Workspace add-on has **no trigger for new mail** or for a message added to a thread. Its Gmail
  triggers are the homepage, the compose window, and the contextual trigger. The contextual trigger
  runs only when the add-on panel is open on a message, or is opened on one; this also works in the
  Gmail phone apps.
- An add-on may create an Apps Script **time-driven trigger, at most once an hour**, with a
  randomized start. Limits: 20 triggers per user per script and 6 hours of trigger time a day.
- Reading a thread that is not open in Gmail needs a **restricted** Gmail scope (`gmail.readonly`
  through the Gmail API, or `https://mail.google.com/` through `GmailApp`). The consent screen is
  Internal, so Google needs no verification. Whether `ScriptApp.getIdentityToken()` works in a
  trigger run is **not documented**.
- **Gmail labels belong to messages: a new reply does not inherit its thread's label.**
- Gmail's `users.watch` sends only "this mailbox changed" to Pub/Sub. The server then needs
  credentials for each mailbox (domain-wide delegation, which reaches every mailbox, or a token per
  person) to read what changed. The watch must be renewed at least every 7 days.

| | W1 Catch up on open | W2 Hourly trigger in the add-on | W3 Label + server job | W4 `users.watch` + Pub/Sub | W5 Frappe IMAP Email Account |
|---|---|---|---|---|---|
| **How** | The person ticks **Keep logging this thread**. Each time they open the thread with the panel open, new messages are logged without pressing Log. | The tick also starts one hourly trigger for that person. It reads only the threads on the person's own list (what they ticked) and sends new messages with the person's own ID token. | The server polls each mailbox for an "ERPNext" label. | Gmail tells Pub/Sub, Pub/Sub tells ERPNext, and ERPNext reads the change. | ERPNext reads a mailbox or label over IMAP. Replies thread onto captured emails by In-Reply-To (2.2). |
| **New Google setup** | **None** | `gmail.readonly` and `script.scriptapp` scopes; Gmail API enabled in the add-on's project; Marketplace SDK scopes; admin accepts the new scopes | Domain-wide delegation (super admin) or a token per person on the server | Cloud project, topic, IAM grant, domain-wide delegation or tokens per person, a public endpoint and a daily renewal | An OAuth client and a Connected App per mailbox, IMAP on |
| **Runs with Gmail closed** | No | Yes | Yes | Yes | Yes |
| **Delay** | Until the thread is next opened | Up to 1–2 hours | The poll interval | Seconds to minutes | Minutes |
| **Cost, quotas** | None | Free, far inside the quotas | Free | About free | Free |
| **Privacy** | Unchanged | Google lets the add-on read the person's whole mailbox; the code reads only the threads on the person's own list, which ERPNext can narrow and never widen; the ERPNext server still holds no mail access | The server can read mailboxes (with domain-wide delegation, all of them) | Same as W3 | The server holds a full-mailbox token |

Every option logs new messages through the same `log_thread` path, so the blocked, internal-only
and automated rules apply to each one. Each must also respect the person's opt-in and the System
Manager off switches, keep **Undo** per message, and offer **Stop watching** per thread, on the
thread card and on the home card.

**Recommendation:** build W1 now; it needs no Google setup. Add W2 once the operations manager
approves the two scopes and TEST shows the ID token works in an hourly trigger. Not W3, W4 or W5:
each puts mailbox access on the server, which option (d) was chosen to avoid after the August 2026
compromise (section 6).
