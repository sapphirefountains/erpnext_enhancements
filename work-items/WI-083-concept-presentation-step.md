# WI-083: Concept presentation step on the Opportunity
**Status:** drafted 2026-12-18 from the CEO's proposal of the same day ("Concept presentations in the sales
process: ERPNext integration proposal"). The open questions went to the operations manager on 2026-12-18; the
answers are recorded under [Decisions](#decisions) when they come back. No feature code is authorized by this
file: Phase 1's code change and Phase 2 each become their own PR when the operations manager says to build.
**Phase:** 2 (after the cutover)   **Type:** CONFIG + APP_CODE   **Size:** Phase 1 = S (config, one SOP, one small
code change); Phase 2 = S to M (one button, its fields, one daily reminder)
**Blocked by:** WI-006 (Drive provisioning; complete). WI-063 (job-folder layout; in progress, due 2027-02-12),
for the folder names only: Phase 1 ships them as editable settings rows, so WI-063 can rename them without code.
Phase 2 also needs the preconditions below.   **Blocks:** WI-084 (component library and Estimate link)

## Why
Today the deck, its due date and the customer's pick are not on the deal. The Process Document "Sales — Lead to
Closed-Won" goes straight from "Qualify & advance the opportunity" to "Build quote / proposal". The concept deck
made in December 2026 for a festival customer was built entirely outside ERPNext:
- it was copied from an older deck by hand;
- its images were found by file name;
- its due date was kept in someone's head, and it went out after that date;
- nothing on the Opportunity says a deck exists, who reviewed it, or which concepts the customer picked.

The quote that follows is priced from those picks, so the gap runs straight into estimating.

## Where it fits
The flow becomes:
1. capture the lead;
2. qualify (scope, budget, schedule, the customer's requests logged on the Scope tab);
3. **concept presentation** (a deck from the template, the customer picks concepts and levels, and Design
   reviews the deck);
4. estimate and quote, priced from the picks;
5. won or lost, with the reason recorded;
6. Project and the hand-off (PRO-0204).

The step sits on the Opportunity while it is in **Needs Analysis**. It ends when the customer picks a concept and
its levels; the Account Executive then moves the deal to **Proposal/Price Quote**.

| RACI | Role | Does |
|---|---|---|
| Responsible | Account Executive | builds the deck from the template and sends it |
| Accountable | Value stream group lead, one for each group the Opportunity includes | approves the deck before it goes to the customer |
| Consulted | Designer | checks that each component and level is buildable |
| Informed | Project Manager | sees the chosen concept at the hand-off |

The step is available on every Opportunity and required on none.

## Native-first check
- **Process step and SOP (Phase 1):** native and existing. A `Process Document Step` row on the existing
  Process Document; a `Knowledge Article` (SOP, department 09 Sales) through the knowledge base's own draft and
  approval flow (WI-080). No code.
- **Template and image folders (Phase 1):** Google Drive is the store (WI-063). The template lives in a Drive
  folder Marketing owns. Shortlisting concept images is done **by folder, not by file name**:
  - generated images go into the deal's *Concept Images* folder;
  - chosen ones move into *Customer Presentations/Component* or *Customer Presentations/Big Picture*.

  No ERPNext record is needed for that.
- **Opportunity subfolders (Phase 1):** not native and not config. The only folder template in the app is
  `Project Folder Google Drive Settings.project_folder_template`. It is applied to **Project** folders only, and
  Opportunity folders are created empty (`google_drive/drive_utils.py`, `provision_opportunity_folder`).
  Adding subfolders needs a small code change: a second settings table read by the Opportunity provisioning job.
  It is the smallest change that keeps the names editable.
- **Deck creation (Phase 2):** no native ERPNext feature copies a Google Slides file or fills it. Google's own
  route is Drive `files.copy` plus Slides `presentations.batchUpdate` with `replaceAllText`. The app already holds
  the Drive service account and the Google client libraries (`google-api-python-client` and `google-auth` are
  dependencies in `pyproject.toml`; `get_drive_service()` builds the Drive client). So Phase 2 adds no package.
- **Due date and reminders (Phase 2):** the Process Step engine (`process_steps.py`) is **Project-only**:
  - its rows live in `Project.custom_process_steps`;
  - its roles resolve per Project;
  - its daily sweep reads `parenttype = "Project"`.

  The one Opportunity-side precedent is the hand-off meeting step: `custom_handoff_due_by`,
  `custom_handoff_last_reminded_on` and `escalate_overdue_handoffs`, which nags the owner and their manager once
  a day. Phase 2 copies that shape for the deck rather than stretching the Project engine onto a second doctype.

  A native `Notification` with a "Days After" event was considered. It can email on the due date, but it cannot
  repeat daily while the deck stays late, nor copy the owner's manager the way every other overdue step here
  does. An overdue deck must escalate like a hand-off step (acceptance criterion 5).

**Verdict:** Phase 1 is config plus one small code change. Phase 2's code is limited to:
- one button: copy the template, fill the cover, save the link, start the due date;
- one "deck sent" action;
- one daily reminder function beside the hand-off one.

Anything more (images, a component library, Estimate seeding, a portal page) is WI-084.

## Verified against production (2026-12-18, read-only; frappe 16.63.2, erpnext 16.62.0, this app 1.934.2)
- **Process Document:** "Sales — Lead to Closed-Won" has 6 step rows: capture lead, qualify, build quote,
  won/lost, convert, hand-off. It was seeded by the insert-only patch
  `patches/seed_process_maps_remaining_departments.py`. The `after_migrate` Mermaid sync
  (`setup/process_documents.py`) does not include it, so a site edit to it survives deploys.
- **Knowledge Base:** 7 published articles, none in 09 Sales. A new SOP there is numbered SOP-09-0001 when a KB
  Approver publishes it.
- **Opportunity statuses:** the options (Property Setter) include Needs Analysis and Proposal/Price Quote.
  - 23 open deals are in Needs Analysis and none in Proposal/Price Quote.
  - `sales_stage` is hidden on the form.
- **Drive folders:** `create_opportunity_folders` = 1.
  - All 61 open Opportunities are Customer-party, and all 61 have `custom_drive_folder_id`.
  - A Lead-party Opportunity gets no folder, neither at insert nor from the daily `resweep_missing_drive_folders`.
  - The festival customer's Opportunity folder already holds hand-made *Concept Images* and *Customer
    Presentations* subfolders, with the deck in the latter: the convention this item makes standard.
  - `project_folder_template` is empty, so Projects get the default set.
- **Value streams:** `Value Streams` (the master behind `Opportunity.custom_value_stream`) holds only a name. Nothing
  records who leads each group, so "the group lead for each value stream" cannot be looked up today. Open deals use
  Build 51, Design 44, Service 18, Products 10, Events 5, Delivery 3.
- **Feature flags:** `process_automation_enabled` = 1 and `handoff_gate_enabled` = 1.
- **Sales Templates folder:** no folder of that name exists in any shared drive. The 2022 brand guide is
  DOC-0040 Company Brand Guide.
- **Slides API facts** (Google's reference, read 2026-12-18):
  - `presentations.batchUpdate` and `presentations.get` accept the `https://www.googleapis.com/auth/drive` scope
    the app already requests (`google_drive/drive_utils.py`, `SCOPES`). **No new scope is needed.** A service
    account without domain-wide delegation has no admin-console scope list to change.
  - `CreateImageRequest.url` must be "publicly accessible". Google's own guide says private images must first be
    made public, for example through Cloud Storage signed URLs. The service account's Drive access does not let
    Slides fetch a Drive image. Image insertion is therefore WI-084's decision, not this item's.

## Preconditions
- **For Phase 1:**
  - the operations manager's answers below;
  - the Account Executive named as the SOP's process owner;
  - a KB Approver other than the author to publish it.
- **For Phase 2:**
  - a 30-minute session with the CEO and the sales lead on what every deck must contain (the cover
    placeholders depend on it);
  - the branded template approved by Marketing and stored in the Sales Templates folder, with its cover text
    using the placeholders below;
  - WI-063's folder layout signed off;
  - the cutover's day-1 support finished (around 2027-02-15).
- **Google Cloud, the operations manager's clicks, before Phase 2 is tested:**
  1. In the Google Cloud project that owns the ERP's Drive service account, open *APIs & Services → Library*,
     find **Google Slides API**, and click **Enable**. (Drive API is already enabled there.)
  2. If the Sales Templates folder sits outside the Customer Accounts shared drive, share **that folder only**
     with the service account as **Viewer**. The copy needs read access to the template and write access to
     the destination, which the account already has.
  3. Nothing else: no new OAuth scope, no domain-wide delegation, no new key.

## Scope

### Phase 1: process and config (January 2027)
1. **Process Document step.** In "Sales — Lead to Closed-Won", insert step 3, "Concept presentation: deck from
   template, customer picks concepts and levels, Design review":
   - RACI as above;
   - on Opportunity, action Review, enforcement Manual, coverage Config Needed, target artifact
     "WI-083 Phase 2: Create Concept Deck button".

   Renumber the later rows 4 to 7 and add the node to the Mermaid diagram. This is a site edit on prod with the
   operations manager's yes; the seed patch is insert-only, so it is not overwritten.
2. **SOP.** "Preparing a Customer Concept Presentation", kind SOP, department 09 Sales: the first 09 Sales
   article. It covers:
   - copying the template;
   - filling Section 1 (Individual Components) and Section 2 (Big Picture Concepts);
   - matching the customer's stated limits, such as the number of concepts;
   - labeling each component reused or new;
   - a brand check against DOC-0040;
   - the Design review and the group lead's approval;
   - sending the deck ahead of the call and logging it on the Opportunity;
   - moving the deal to Proposal/Price Quote when the customer picks.

   Drafted through the knowledge base's own flow; it stays a draft until the operations manager says publish.
3. **Sales Templates folder.** A folder Marketing owns, holding the branded template. The festival deck stays in
   its deal folder as the worked example, reached from Sales Templates by a Drive shortcut. Creating the folder
   or the shortcut needs the operations manager's yes. The template itself is Marketing's, and only Marketing
   edits it.
4. **Opportunity subfolders (the one code change).**
   - **Settings:** a second table on `Project Folder Google Drive Settings`, `opportunity_folder_template` (rows of
     the existing `Drive Folder Template Item`; the `project_type` column is ignored for Opportunities).
   - **Default set when the table is empty:** *Customer Presentations*, *Customer Presentations/Component*,
     *Customer Presentations/Big Picture*, *Concept Images*.
   - **Who gets them:** `provision_opportunity_folder` find-or-creates them, so only new deals get them, plus any
     deal whose folder is made later by the daily resweep. There is no backfill of the 61 open deals; that is an
     optional DATA step for the business to accept or decline.
   - **At Closed Won:** the Opportunity folder is renamed in place into the Project folder
     (`provision_project_folder_for_opportunity`), so the decks travel with the job, beside WI-063's Accounting
     & Legal / Build / Design / Project Management.
   - **WI-063:** its SOP draft (`docs/document-hub-sop.md`) gets one line: sales-stage decks live in Customer
     Presentations; Design holds the design team's own presentations after the hand-off.

### Phase 2: the Create Concept Deck button (Q1 2027, its own PR)
- **Settings.** On `Project Folder Google Drive Settings`:
  - `concept_deck_template_id`: the template's Drive file id;
  - `concept_deck_sla_business_days`: Int, default 5.

  It needs a backfill patch, per the Singles rule in `CLAUDE.md`.
- **Opportunity fields** (Custom Fields in `fixtures/`, in a "Concept Presentation" section of the Scope tab):
  - `custom_concept_deck_url` (Data, Options URL, read-only);
  - `custom_concept_deck_id` (Data, hidden);
  - `custom_concept_deck_created_on` (Datetime, read-only);
  - `custom_concept_deck_due_by` (Datetime, editable);
  - `custom_concept_deck_sent_on` (Date, read-only);
  - `custom_concept_deck_last_reminded_on` (Datetime, hidden).
- **The button**, "Create Concept Deck", is on a saved Opportunity the user may write. It calls a POST-only
  whitelisted method, `crm_enhancements.concept_deck.create_concept_deck(opportunity)`, which:
  1. refuses on a Lead-party deal ("convert the Lead to a Customer first"; there are 0 such open deals, and the
     guided page always makes Customer-party ones). If a Customer-party deal's folder is missing (a queued job
     lost to a deploy's FLUSHDB), it provisions the folder synchronously first;
  2. find-or-creates *Customer Presentations* in the deal folder;
  3. copies the template there with Drive `files.copy` (`supportsAllDrives`), named `<OPP-ID> - <deal name> -
     Concept Presentation - <YYYY-MM-DD>`;
  4. fills the cover with one Slides `batchUpdate` of `replaceAllText` requests;
  5. stores the link and id, sets the due date `add_working_days(now, sla, holiday_list=handoff_holiday_list)`,
     and adds a dated CRM Note: "Concept deck created from the template, due <date>. <link>".

  Pressing it again when a deck exists asks first and makes a new dated copy. It never overwrites a file.
- **Cover placeholders** (Marketing's template carries them as literal text; the button replaces them):

  | Placeholder | Filled with |
  |---|---|
  | `{{CUSTOMER_NAME}}` | customer name |
  | `{{OPPORTUNITY_NAME}}` | `custom_opportunity_name` or title |
  | `{{DATE}}` | the date, e.g. "January 20, 2027" |
  | `{{AE_NAME}}`, `{{AE_EMAIL}}` | the Opportunity owner's full name and email |

  `replaceAllText` reports occurrences changed. When a placeholder is not found, the button still finishes and
  says which placeholder the template lacks, so a template edit cannot silently ship a cover reading
  "[name, email]".
- **"Mark Deck Sent"** sets `custom_concept_deck_sent_on` and adds a dated CRM Note. It ends the reminders.
- **Reminder.** `escalate_overdue_concept_decks()` sits beside `escalate_overdue_handoffs()` and is called from the
  same daily `escalate_overdue_steps`, behind `process_automation_enabled()`. It picks deals:
  - in Needs Analysis;
  - with a past `custom_concept_deck_due_by`;
  - with no `custom_concept_deck_sent_on`.

  It nags the owner and their manager at most once per calendar day, repeating while late, and skips historical
  deals the same way the hand-off sweep does.
- **Out of the button:** images (WI-084), the group lead's approval record (Phase 1's SOP covers it as a
  manual step), and status changes (the Account Executive moves the deal).
- **Tests:** a bench-free suite (stubbed `frappe`, stubbed Google clients) at the end of `unit-tests-2` in
  `.github/workflows/ci-suites.yml`, before the "Email editor" step that must stay last. It covers:
  - the refusal on a Lead-party deal;
  - the Slides request body;
  - a placeholder missing from the template;
  - the business-day due date;
  - the once-a-day reminder.

## Acceptance criteria
1. **Process Document:** "Sales — Lead to Closed-Won" has 7 rows, and row 3's `step_title` starts "Concept
   presentation". Its R/A/C/I read Account Executive / value stream group lead / Designer / Project Manager.
2. **SOP:** `SELECT kb_number FROM \`tabKnowledge Article\` WHERE department_block='09 Sales' AND kind='SOP' AND
   status='Published'` returns SOP-09-0001 "Preparing a Customer Concept Presentation", linked from the Sales Hub
   workspace.
3. **Subfolders:** an Opportunity created on TEST for a Customer, with `create_opportunity_folders` = 1, gets a
   Drive folder holding exactly the four default subfolders within one run of the long queue. Its Drive Sync Log
   row reads Success.
4. **Button:** from that new Opportunity, one click makes a deck in its Customer Presentations folder with the
   cover's five placeholders filled. `custom_concept_deck_url` opens it, `custom_concept_deck_due_by` equals five
   business days later (holidays skipped), and a CRM Note records both.
5. **Escalation:** with the due date moved into the past on TEST, the next daily sweep sends one reminder to the
   owner and one to their manager. A second run the same day sends none. "Mark Deck Sent" stops it.
6. **Refusal:** the button on a Lead-party Opportunity refuses with the message above and creates nothing in
   Drive.

## Rollback
- **Phase 1:** delete the step row and restore the Mermaid text; retire the SOP through the knowledge base; empty
  `opportunity_folder_template`, which falls back to the default set. To stop subfolders altogether, revert the
  code change; folders already made are harmless.
- **Phase 2:** clear `concept_deck_template_id`. The button is drawn only when it is set, and the reminder returns
  early without it, so this switches both off. Then hide the fields (Property Setters `hidden` = 1). Decks stay
  in Drive.

## Explicitly NOT in this work item
- Inserting images into the deck. Google's Slides API needs public image URLs, so this needs a decision on public
  links versus a Cloud Storage bucket: WI-084.
- A Concept Component library, a concept image list or chosen-concepts table on the Opportunity, seeding an
  Estimate from the picks, and a customer portal page: all WI-084.
- Recording the group lead's approval in ERPNext, or adding a Group Lead field to Value Streams. This waits on the
  operations manager's answer to question 6.
- Making the step required, or blocking Proposal/Price Quote without a deck.
- Editing any customer's existing deck. The gaps found in the December 2026 festival deck are sales actions,
  handed to the Account Executive.
- Backfilling the subfolders into the 61 open deals' folders. That is an optional DATA step for the business to
  accept or decline.
- Any change to the Project Process Step engine or to PRO-0204.

## Decisions
Questions sent to the operations manager on 2026-12-18, each with a recommendation. Answers are recorded here as
they come back.

| # | Question | Recommendation | Answer |
|---|---|---|---|
| 1 | Build Phase 2 now as a held draft PR, or wait? | Wait; build from a fresh `main` about 2027-02-15 | — |
| 2 | Phase 3 as a work item only? | Yes (WI-084), not scheduled; image insertion moves there | — |
| 3 | Where does the template live? | A Sales Templates folder in the Marketing shared drive; the service account is Viewer on that folder only | — |
| 4 | Build the Opportunity subfolder change? | Yes, as a small draft PR in January; editable settings rows | — |
| 5 | Write the new Process Document step on prod? | Yes, roles not names, existing rows left alone | — |
| 6 | Who approves for each value stream? | Roles only in SOP v1; a Group Lead field later if wanted | — |
| 7 | SOP process owner? | The Account Executive; draft only until "publish" | — |
| 8 | Due date and reminders? | Mirror the hand-off-meeting pattern; 5 business days | — |
| 9 | Which workspace links the SOP? | Sales Hub | — |
