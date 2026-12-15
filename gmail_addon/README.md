# Gmail add-on: ERPNext email capture

The source of the Google Workspace add-on that logs a Gmail thread to ERPNext with one click, and
(since v1.922.0) puts an ERPNext Email Template into a Gmail draft. It is
not part of the Frappe app and is not deployed by this repository's pipeline: the operations manager
pastes these two files into an Apps Script project, once, and again whenever they change.

| File | What it is |
|---|---|
| `appsscript.json` | The manifest: the seven OAuth scopes, the two ERPNext sites Apps Script may call, and the Gmail triggers (the open-thread panel and the compose window's **Insert a template**). |
| `Code.gs` | The panel: reads the open thread, asks ERPNext where it would land, logs it, uploads attachments, undo and move. **Reply with a template** and **Insert a template**: ERPNext renders a template against a record of the thread's Account, and the add-on writes it into a draft. A personal template (v1.925.0) signs in full on a reply draft; **Insert** asks, with a remembered tick, because the draft may already hold the person's Gmail signature. **Find another record of this Account** (v1.926.0) lists the Account's Opportunities, Projects, Service jobs or Events, closed ones on a tick, through ERPNext's `records` action. **Keep logging** (v1.927.0): a tick by **Log**, or a button on a thread already logged, asks ERPNext to remember the thread; opening it or **Refresh** then logs its new emails first, to where ERPNext says, and **Stop** is on the thread card and the home card. Opening sends headers first; bodies go only for the emails ERPNext marks new, and none when ERPNext says the thread is now skipped (the watch ends instead). |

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
- **Keep the Gmail scopes narrow.** `gmail.addons.current.message.readonly` reaches only the thread
  the person has open. `gmail.addons.current.message.metadata` lets the compose window share the
  draft's recipients (`draftAccess: METADATA`, never `ALL`), and `gmail.addons.current.action.compose`
  lets the add-on write into a draft, only when the person presses a button. A broader Gmail scope
  would give the add-on the whole mailbox, and no scope that can send mail belongs here: **the add-on
  never sends an email.**
- **The token goes in the JSON body**, never an `Authorization` header (frappe 16 refuses an
  unknown one before the endpoint runs).
- **A new ERPNext address** must be added to `urlFetchWhitelist`, or Apps Script refuses the call.
- The ERPNext site is `https://erp.sapphirefountains.com` unless the script property `ERP_URL` says
  otherwise (the TEST site, while testing).

`erpnext_enhancements/tests/test_email_capture.py` checks the manifest's scopes, the whitelist, the
compose trigger, the absence of anything that looks like a secret, and that the code never sends.
`scripts/test_gmail_addon_record_picker.mjs` and `scripts/test_gmail_addon_keep_logging.mjs` run
`Code.gs` itself, through `scripts/gmail_addon_harness.mjs` (a recording CardService, a fake Gmail
thread and a fake ERPNext), to check the record picker's and Keep logging's cards.

**Changing the scopes of an installed add-on** is a Google-side step as well as a paste: see
`docs/customer-email-capture.md`, section 7, "Already installed before v1.922.0".
