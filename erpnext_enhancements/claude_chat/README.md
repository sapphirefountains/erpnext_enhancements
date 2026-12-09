# Claude Chat (`claude_chat/`)

Claude in Google Chat, answering from ERPNext. Staff message the Chat app; it looks things up
through the AI tools this app already gives assistants, **as the person who asked**, so it sees
only what that person can see in ERPNext. Why it is built this way, and how it relates to the
retired Google Chat mirror, is in [ADR 0020](../../decisions/adr/0020-claude-in-google-chat.md).

**This is PR 1 of three, and it only reads.** It answers in direct messages; in a space it says it
works in direct messages only. It writes nothing to ERPNext. Spaces, the room-safe rule, and
changes proposed as AI Pending Action cards come in PR 2; files saved to ERPNext, memory per space
and scheduled posts in PR 3. It is off until a System Manager ticks **Enabled** in
**Claude Chat Settings**.

## How a message is answered

1. **Google Chat posts the event** to `/api/method/erpnext_enhancements.claude_chat.events.receive`
   with a Google-signed token in `Authorization: Bearer …`.
2. **[`auth.py`](auth.py) checks the token** before Frappe dispatches anything. Frappe v16 answers
   401 to any two-part `Authorization` header it cannot match to an API key or OAuth token, so a
   whitelisted `allow_guest` method never sees the request. The `auth_hooks` entry acts on that one
   exact path, only for a POST with a Bearer token, and only while Chat is enabled. It verifies the
   token against Google's published keys for **this** project
   ([`google_token.py`](google_token.py)), then signs the request in as the **gateway account**
   (`claude-chat-gateway@erpnext-enhancements.test`): a Website User with no roles, no password
   and no API key, created by [`gateway.py`](gateway.py). **Disabling that user switches Claude
   Chat off**, whatever the settings say: the hook refuses a disabled gateway. The address is on
   `.test` (RFC 2606, never resolves) and must never be on `.invalid`: frappe 16.63 refuses that
   domain for anyone but Administrator and Guest, and skips the check under `frappe.in_test`, so only
   a real site would notice. v1.898.0 used `.invalid`; v1.898.1's patch moved it (see
   [`gateway.py`](gateway.py)). A refused token leaves
   the request as it was, and Frappe answers 401 as before. Every other request passes the hook
   untouched.
3. **[`events.py`](events.py) reads the event.** It accepts both shapes Google sends: a Workspace
   add-on event (`{"chat": {"messagePayload": …}}`) and a classic Chat app event
   (`{"type": "MESSAGE", …}`), and answers in the same shape. With an allowed domain set it refuses
   an event from another domain **and one that names no email**; it ignores other bots, and looks
   the person up in **Claude Chat Link**.
   - Not linked yet, or linked to an account that no longer qualifies: it answers with a **Link my
     ERPNext account** button (below).
   - Linked, but the account's **Enable Assistant Access** is off: a plain sentence saying so, and no
     button, because linking again cannot fix it.
   - Already waiting on an answer, or over the hourly cap: a sentence saying so. Nothing is
     recorded or queued.
   - Otherwise: it records a **Claude Chat Request**, posts a "Working on it…" message, and queues
     `agent.run` on the `long` queue. Google waits at most 30 seconds for an answer, and Claude
     often takes longer, so the answer is always posted afterwards.
   - A Chat retry of the same message is recognised by its message name (unique on the request) and
     ignored.
4. **[`agent.py`](agent.py) answers** as the linked person (`frappe.set_user`). It sends the
   question, the last few answers from the same conversation, and the read-only tools the person may
   use to Claude, runs each tool Claude asks for through Frappe Assistant Core's registry (so FAC's
   permission checks and audit apply), and loops until Claude answers, the round limit is reached
   (8 unless set), or the answer's time budget runs out: no Claude call starts after 360 seconds,
   each call gets at most 90 (one retry), and the job's timeout is 600.
   The "Working on it…" message becomes a live checklist of the lookups, then the answer, with a
   one-line footer of what was checked. Long answers are split below Chat's 4,096-character limit.
5. **The request row keeps the record**: the question, the answer, each tool call, tokens in and
   out, and an estimated cost in US dollars. The answer is recorded **before** it is posted.
   Requests older than the retention setting (90 days unless set) are deleted every night.

**A deploy flushes the job queues and restarts the workers**, which drops a queued answer without a
trace. [`sweep.py`](sweep.py) runs every five minutes and looks only at requests whose job RQ no
longer holds (a question still waiting behind other jobs is left alone): one still Queued after five
minutes with no attempt is queued again once; one still Queued after ten minutes, or Running after
fifteen, is marked Interrupted and the person is told to ask again. It re-reads the request under a
row lock first, so a job that claimed or finished it in the meantime wins.

## Linking a Chat user to an ERPNext account

Chat identifies a person by a stable id (`users/123…`) and does not promise their email in an
event, so each person links once, while signed in to ERPNext:

1. They message the app. It stores the SHA-256 of a random token (never the token) on their
   **Claude Chat Link** row, valid for 30 minutes, and answers with a button to
   `/claude-chat-link?t=<token>`.
2. The page asks them to sign in, shows the Chat account and the ERPNext account that would be
   joined, and has one **Link** button, a POST with Frappe's CSRF token. Opening the page changes
   nothing.
3. [`link.py`](link.py) `confirm` refuses Administrator, Guest and the gateway account, a disabled
   account or a Website User, an account whose **Enable Assistant Access** is off (Frappe Assistant
   Core's per-user switch, the one its own endpoint checks), and an email outside the allowed
   domain. Chat must have shared the person's email, and it must be the account's own. There is no
   match by display name: anyone can set theirs.

**A person whose events carry no email cannot be served.** The allowed domain is required while
Claude Chat is enabled, and an event that names no email is refused as outside it before the link is
looked at. A System Manager can still link someone in the Desk (open **Claude Chat Link**, pick the
row, choose the user and set the status to Linked), for a person who cannot use the page, but that
does not let an event without an email through. Setup step 5 checks this before anything is enabled.

**The account's owner is emailed every time a link is made**, by the page or in the Desk: which
Chat account, when, by whom, and how to undo it. One Chat identity links to one ERPNext account and
the other way round. Every event and the job check the link again, so it stops working the moment
its account is disabled, becomes a Website User, leaves the domain or has Assistant Access switched
off. A person whose account stopped qualifying is offered a fresh link (the old row goes back to
Pending). Typing `unlink` revokes it.

## What Claude may use

`constants.READ_TOOLS`: Frappe Assistant Core's read tools (`get_document`, `list_documents`,
`search` and the rest) and this app's read-only assistant tools. Each is offered only if FAC gives
the person access to it, and runs as them. **Left out on purpose:** `run_database_query`, because
SQL never consults DocPerm, and read-only tools that spend money or queue work, which a chat
question should not do unasked: `generate_report` (can queue a Prepared Report), `supplier_search`
and `item_naming_suggest` (Gemini), `crew_day_route` and `crew_schedule_suggestions` (Google
Routes). `crew_who_is_free` stays, because it prices drives without calling Google. No tool that writes is on the list, and
[`tests/test_claude_chat.py`](../tests/test_claude_chat.py) fails the build if one is added that the
AI write gate counts as a write. Frappe Assistant Core stays optional: nothing here imports it at
module load.

## Files

| File | What it does |
|---|---|
| [`constants.py`](constants.py) | Names, limits, prices and the read-only tool list. Reads nothing |
| [`auth.py`](auth.py) | The `auth_hooks` entry: verify Chat's token, sign in as the gateway account |
| [`google_token.py`](google_token.py) | Token checks for both audiences, with Google's certificates cached for an hour |
| [`events.py`](events.py) | The event endpoint: normalise both event shapes, link prompts, queue questions |
| [`agent.py`](agent.py) | The background job: the Claude loop, tools, the live reply, usage and cost |
| [`chat_api.py`](chat_api.py) | Posting and editing messages as the Chat app (`chat.bot` scope) |
| [`formatting.py`](formatting.py) | Markdown to Chat markup, splitting, the checklist and footer |
| [`link.py`](link.py) | The account link: tokens, the rules, the confirm endpoint |
| [`settings.py`](settings.py) | Reading Claude Chat Settings, **Test connection**, storing a service account key |
| [`gateway.py`](gateway.py) | Creates the gateway account and retires the v1.898.0 one; the patches run it, and it is safe to run again by hand |
| [`sweep.py`](sweep.py) | The five-minute sweep for requests a deploy cut off, and the nightly purge of old requests |
| [`logs.py`](logs.py) | A hand-built Error Log that never raises (no request data in it) |
| [`../www/claude-chat-link.html`](../www/claude-chat-link.html), [`../www/claude_chat_link.py`](../www/claude_chat_link.py) | The account-link page |

### DocTypes

| DocType | What it holds |
|---|---|
| **Claude Chat Settings** (Single) | Enabled, the Google Cloud project number, the token audience and endpoint URL, the allowed domain, the Anthropic API key (Password), an optional service account key, model, effort, the tool round limit, questions per person per hour and how long requests are kept. Blank numbers mean the code's defaults (8, 20, 90 days). System Manager only |
| **Claude Chat Link** | One row per Chat user: status (Pending, Linked, Revoked), the ERPNext user, the Chat id, display name and email, the direct message space, and the token hash |
| **Claude Chat Request** | One row per question: status (Queued, Running, Answered, Failed, Interrupted), who asked, where, the question and answer, tool calls, tokens and cost. Read-only, System Manager only; it cannot be shared, emailed, exported or printed. Deleted after the retention period |

## Setup

Every step below is done by a person; nothing in the deploy does them. **Enabled** stays unticked
until **Test connection** passes every check.

1. **Install the Claude library on the bench, once.** An app deploy runs `bench migrate` and
   `bench build` but not `bench setup requirements`, so a new package in `pyproject.toml` reaches
   the bench only at the next upstream update. To install it now, on each VM:

   ```bash
   sudo -iu frappe
   cd ~/frappe-bench
   bench pip install "anthropic>=2.5,<3"
   exit
   sudo systemctl restart frappe-bench
   ```

2. **Google Cloud: configure the Chat app.** In the Google Cloud project that runs the VM (so the
   app can post with the VM's own service account and no key):
   - Enable the **Google Chat API**.
   - Open **Google Chat API → Configuration**. Name it **Claude**, give it an avatar and a short
     description.
   - Under **Functionality**, turn on receiving one-to-one messages. Leave joining spaces off until
     PR 2.
   - Under **Connection settings**, choose **HTTP endpoint URL** and enter
     `https://<the site>/api/method/erpnext_enhancements.claude_chat.events.receive`.
   - Under **Authentication audience**, choose **HTTP endpoint URL** (the default when the app is
     built as a Workspace add-on) or **Project number**. Whichever you pick goes in the settings
     below. **A classic Chat app (one not built as a Workspace add-on) must use Project number.**
     Under the URL audience its tokens name Chat's own account, which is the same for every Google
     Cloud project, so they cannot prove the event came from this one, and they are refused.
   - Under **Visibility**, start with specific people (yourself), then widen it.
   - Turn on **Log errors to Logging**.

3. **Anthropic Console: an API key with a spending limit.** Create a key in a workspace of its own
   for this app, and set that workspace's **monthly spend limit**. When the limit is reached, Claude
   answers that it has reached its monthly spend limit, and nothing else breaks. Paste the key only into
   Claude Chat Settings, never into a chat or a ticket.

4. **Claude Chat Settings** (Desk, System Manager): the project number, the audience you chose,
   the endpoint URL (when the audience is the URL), the allowed domain, the API key, and the model
   (`claude-opus-5-5` by default), effort and round limit. If the Chat app is configured in a
   different Google Cloud project from the VM, create a service account key there and store it with
   **Set Service Account Key**; otherwise leave it empty.

5. **On TEST first: confirm that events carry the person's email.** Every event that names no
   email is refused (the allowed domain is required while enabled), so a Chat app whose events leave
   `user.email` out can serve nobody, and no other check shows it. Do steps 1, 4 and 6 on TEST, point
   the Chat app's endpoint URL (step 2) at TEST, tick **Enabled** there, and message the app from an
   account in the allowed domain. The **Link my ERPNext account** button means the email arrived.
   "Sorry, I can only help accounts in this organization" means it did not: stop, and do not enable
   production. Point the endpoint URL back at production before going on.

6. **Test connection.** It checks the gateway account, the library, the API key, posting to Chat,
   the tools available to you, and the event settings. Fix anything it flags, then tick
   **Enabled** and save. If it says the gateway account is missing (its patch failed once, and
   `bench migrate` never retries a patch recorded in `tabPatch Log`), create it with the first line,
   and retire the v1.898.0 account at the old `.invalid` address with the second:

   ```bash
   bench --site <the site> execute erpnext_enhancements.claude_chat.gateway.ensure
   bench --site <the site> execute erpnext_enhancements.claude_chat.gateway.retire_old_address
   ```

7. **Assistant Access for each person.** Claude answers only people whose ERPNext account has
   Frappe Assistant Core's **Enable Assistant Access** ticked (on the User). Tick it for the
   pilot group.

8. **Try it.** Message the app in Chat, press **Link my ERPNext account**, confirm on the page, and
   ask a question. The account's owner gets an email saying the link was made.

## Known limits of PR 1

- **Direct messages only, read-only.** See the top of this file for what PR 2 and PR 3 add.
- **An answer holds a background worker.** Answers run on the `long` queue. The repository's
  process units ([`infra/configs/systemd`](../../infra/configs/systemd)) give that queue workers of
  its own, `background_workers` of them (1 when unset), apart from the `short` and `default` ones;
  the development Procfile ran one worker for every queue. Either way an answer holds a worker while
  it runs and the jobs behind it on that queue wait. PR 1 bounds that: one question in flight per
  person and an hourly cap per person (Claude Chat Settings, 20 unless set), both checked under a lock
  per person, a 360-second budget for an answer's Claude calls and a 600-second job timeout.
- **The Google token does not cover the request body.** It proves Chat sent a request for this
  project; TLS protects the body. See the residual risks in ADR 0020.
- **Attachments are not read yet.** A message with only an attachment gets a note saying so.
- **Posting without a key is unproven on this host.** If **Test connection** says posting fails
  without a key, store a service account key (step 4).
