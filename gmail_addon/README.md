# Gmail add-on: ERPNext email capture

The source of the Google Workspace add-on that logs a Gmail thread to ERPNext with one click. It is
not part of the Frappe app and is not deployed by this repository's pipeline: the operations manager
pastes these two files into an Apps Script project, once, and again whenever they change.

| File | What it is |
|---|---|
| `appsscript.json` | The manifest: the five OAuth scopes, the two ERPNext sites Apps Script may call, and the Gmail triggers. |
| `Code.gs` | The panel: reads the open thread, asks ERPNext where it would land, logs it, uploads attachments, undo and move. |

- **Setup, step by step:** [`docs/customer-email-capture.md`](../docs/customer-email-capture.md),
  section 7.
- **How ERPNext knows who is clicking:** the same document, section 5. In one line: the person's
  Google ID token, checked by ERPNext against Google's certificates and the client ID in Email Capture
  Settings, then mapped to their enabled ERPNext account.
- **The server side:** `erpnext_enhancements/api/email_capture.py` and
  `erpnext_enhancements/crm_enhancements/email_capture.py`.

Rules for changing these files:

- **No secret goes here, ever.** No API key, password, token or ERPNext credential. Identity is the
  Google ID token; nothing else is needed.
- **Keep the Gmail scope narrow.** `gmail.addons.current.message.readonly` reaches only the thread
  the person has open. A broader Gmail scope would give the add-on the whole mailbox.
- **The token goes in the JSON body**, never an `Authorization` header (frappe 16 refuses an
  unknown one before the endpoint runs).
- **A new ERPNext address** must be added to `urlFetchWhitelist`, or Apps Script refuses the call.
- The ERPNext site is `https://erp.sapphirefountains.com` unless the script property `ERP_URL` says
  otherwise (the TEST site, while testing).

`erpnext_enhancements/tests/test_email_capture.py` checks the manifest's scopes, the whitelist and the
absence of anything that looks like a secret.
