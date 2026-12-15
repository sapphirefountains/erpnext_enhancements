# Gmail add-on: ERPNext email capture

The source of the Google Workspace add-on that logs a Gmail thread to ERPNext with one click, and
(since v1.924.0) puts an ERPNext Email Template into a Gmail draft. It is
not part of the Frappe app and is not deployed by this repository's pipeline: the operations manager
pastes these two files into an Apps Script project, once, and again whenever they change.

| File | What it is |
|---|---|
| `appsscript.json` | The manifest: the nine OAuth scopes, the Gmail API advanced service (v1.929.0), the two ERPNext sites Apps Script may call, and the Gmail triggers (the open-thread panel and the compose window's **Insert a template**). |
| `appsscript.before-hourly.json` | The same manifest without the hourly check's two scopes and the Gmail service (v1.929.0). Every deploy uses it until the domain has accepted those scopes (`docs/customer-email-capture.md` section 7); a pytest keeps it equal to `appsscript.json` minus them. |
| `Code.gs` | The panel: reads the open thread, asks ERPNext where it would land, logs it, uploads attachments, undo and move. **Reply with a template** and **Insert a template**: ERPNext renders a template against a record of the thread's Account, and the add-on writes it into a draft. A personal template (v1.926.0) signs in full on a reply draft; **Insert** asks, with a remembered tick, because the draft may already hold the person's Gmail signature. **Find another record of this Account** (v1.927.0) lists the Account's Opportunities, Projects, Service jobs or Events, closed ones on a tick, through ERPNext's `records` action. **Keep logging** (v1.928.0): a tick by **Log**, or a button on a thread already logged, asks ERPNext to remember the thread; opening it or **Refresh** then logs its new emails first, to where ERPNext says, and **Stop** is on the thread card and the home card. Opening sends headers first; bodies go only for the emails ERPNext marks new, and none when ERPNext says the thread is now skipped (the watch ends instead). **The hourly check** (v1.929.0, off until Email Capture Settings' **Check Kept-Logged Threads Every Hour** is ticked): one time-driven trigger per person, `onWatchTick`, reads only threads on the person's own list (their UserProperties, written only by their own Keep logging or **Check it every hour too** click on the open thread; ERPNext can narrow it, never add to it), through the Gmail API, and logs their new emails the same way; it deletes itself when there is nothing it may do, and after three failed runs in a row. Any site but prod is named in every card's header. |

- **Setup, step by step:** [`docs/customer-email-capture.md`](../docs/customer-email-capture.md),
  section 7.
- **How ERPNext knows who is clicking:** the same document, section 5. In one line: the person's
  Google ID token, checked by ERPNext against Google's certificates and the client ID in Email Capture
  Settings, then mapped to their enabled ERPNext account.
- **The server side:** `erpnext_enhancements/api/email_capture.py`,
  `erpnext_enhancements/crm_enhancements/email_capture.py` and, for templates,
  `erpnext_enhancements/crm_enhancements/addon_templates.py`.

Rules for changing these files:

- **No secret goes here, ever.** No API key, password, token or ERPNext credential. Identity is the
  Google ID token; nothing else is needed.
- **Keep the Gmail scopes narrow, and the code narrower than the scopes.**
  `gmail.addons.current.message.readonly` reaches only the thread the person has open.
  `gmail.addons.current.message.metadata` lets the compose window share the draft's recipients
  (`draftAccess: METADATA`, never `ALL`), and `gmail.addons.current.action.compose` lets the add-on
  write into a draft, only when the person presses a button. **`gmail.readonly` (v1.929.0, the hourly
  check) is the exception, and it is broad: Google-side it lets the add-on read the person's whole
  mailbox.** Google has no narrower scope for a thread that is not open. So the code holds the line
  the scope does not: it calls only `Gmail.Users.Threads.get`, on a thread ID from the person's own
  list (never one only ERPNext named), and
  `Gmail.Users.Messages.Attachments.get` on that thread's messages. No search, list, label or history
  call; `test_email_capture.py` fails the build on one. `script.scriptapp` only manages the add-on's
  own trigger. No scope that can send, change or delete mail belongs here: **the add-on never sends
  an email.**
- **The token goes in the JSON body**, never an `Authorization` header (frappe 16 refuses an
  unknown one before the endpoint runs).
- **A new ERPNext address** must be added to `urlFetchWhitelist`, or Apps Script refuses the call.
- The ERPNext site is `https://erp.sapphirefountains.com` unless the script property `ERP_URL` says
  otherwise (the TEST site, while testing). `TEST_SITE_USERS` (v1.929.0) sends only the Google
  addresses it lists to TEST, which is how one tester tries a change while everyone else stays on
  prod. Script properties are shared by every deployment, so delete it before deploying a new version;
  a card pointed at any site but prod says so in its header.

`erpnext_enhancements/tests/test_email_capture.py` checks the manifest's scopes, the whitelist, the
compose trigger, the absence of anything that looks like a secret, that the code never sends, and
which Gmail API calls the hourly check may make. `scripts/test_gmail_addon_record_picker.mjs`,
`scripts/test_gmail_addon_keep_logging.mjs` and `scripts/test_gmail_addon_hourly.mjs` run `Code.gs`
itself, through `scripts/gmail_addon_harness.mjs` (a recording CardService, a fake Gmail thread and a
fake ERPNext; the hourly test adds a fake Gmail API and trigger service), to check the record
picker's and Keep logging's cards and the hourly run.

**Changing the scopes of an installed add-on** is a Google-side step as well as a paste: see
`docs/customer-email-capture.md`, section 7, "Already installed before v1.924.0", and for the
hourly check's two scopes "Trying the hourly check on TEST" and the steps after it.
