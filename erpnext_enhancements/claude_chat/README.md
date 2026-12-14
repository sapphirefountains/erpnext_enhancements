# Claude Chat (`claude_chat/`)

Claude in Google Chat, answering from ERPNext. Staff message the Chat app; it looks things up
through the AI tools this app already gives assistants, **as the person who asked**, so it sees
only what that person can see in ERPNext. Why it is built this way, and how it relates to the
retired Google Chat mirror, is in [ADR 0020](../../decisions/adr/0020-claude-in-google-chat.md).

**PR 2 of three (v1.915.0).** PR 1 (v1.898.0) answered direct messages and only read. PR 2 adds:

- **Spaces, one at a time.** In a space a System Manager has switched on, mention the app and it
  answers in the thread, but only when everyone in the space may read what the answer drew on.
  Otherwise it answers the asker privately and says so in the thread ([the room
  rule](#answers-in-a-space-the-room-rule)). In any other space it posts nothing at all.
- **Changes, as cards.** With a change tool ticked, Claude can propose a change. **Every** change is
  an AI Pending Action card in the name of the person who asked, which they confirm in the Desk; the
  outcome is posted back in Chat ([changes](#changes-proposed-as-cards)).
- **A tool table and a space table** in Claude Chat Settings. Every tool and every space is off until
  a System Manager ticks it.

Files saved to ERPNext, memory per space and scheduled posts come in PR 3. It is all off until a
System Manager ticks **Enabled** in **Claude Chat Settings**, and after that Claude has only the tools
and spaces ticked there. **That includes direct messages: after PR 2 deploys, Claude has no tools at
all** until a System Manager presses **Setup ▸ Load tools**, ticks the tools Claude may use, and
saves. Until then every question gets "I have no ERPNext tools I can use for you yet".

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
   - Not linked yet, or linked to an account that no longer qualifies: in a direct message it answers
     with a **Link my ERPNext account** button (below).
   - Linked, but the account's **Enable Assistant Access** is off: in a direct message, a plain
     sentence saying so, and no button, because linking again cannot fix it.
   - **In a space that is not switched on** (no ticked row in Claude Chat Settings' space table):
     nothing at all, before any of the checks above, whatever the event. Adding the app to a space
     does not switch it on there.
   - **In a space that is switched on**, neither of the first two: a link button there could be
     pressed by someone else, and a refusal would tell the room about one person's account. The reply
     only asks them to message the app directly. Being added to such a space gets a short note on how
     answers work there.
   - Already waiting on an answer, or over the hourly cap: a sentence saying so. Nothing is
     recorded or queued.
   - Otherwise: it records a **Claude Chat Request**, posts a "Working on it…" message (in a space, in
     the thread of the mention), and queues
     `agent.run` on the `long` queue. Google waits at most 30 seconds for an answer, and Claude
     often takes longer, so the answer is always posted afterwards.
   - A Chat retry of the same message is recognised by its message name (unique on the request) and
     ignored.
4. **[`agent.py`](agent.py) answers** as the linked person (`frappe.set_user`). It sends the
   question, the last few answers from the same conversation (in a space, the same thread), and the
   read-only tools the person may use to Claude, runs each tool Claude asks for through Frappe
   Assistant Core's registry (so FAC's permission checks and audit apply), and loops until Claude
   answers, the round limit is reached
   (8 unless set), or the answer's time budget runs out: no Claude call starts after 360 seconds,
   each call gets at most 90 (one retry), and the job's timeout is 600.
   The "Working on it…" message becomes a live checklist of the lookups, then the answer, with a
   one-line footer of what was checked. In a space the checklist shows only a count of steps: a step
   names a record, and whether everyone there may see it is known only once the answer is finished.
   Long answers are split below Chat's 4,096-character limit. An answer never mentions anyone:
   Chat's `<users/…>` markup is taken out, so text in a record cannot make Claude notify a space.
   In a space, [`room.py`](room.py) then decides whether the answer goes in the thread or to the
   asker privately.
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
does not let an event without an email through. Setup step 5 checks this on production while the
app is visible to one person.

**The account's owner is emailed every time a link is made**, by the page or in the Desk: which
Chat account, when, by whom, and how to undo it. One Chat identity links to one ERPNext account and
the other way round. Every event and the job check the link again, so it stops working the moment
its account is disabled, becomes a Website User, leaves the domain or has Assistant Access switched
off. A person whose account stopped qualifying is offered a fresh link (the old row goes back to
Pending). Typing `unlink` revokes it.

## Answers in a space: the room rule

An answer goes in the thread only if **everyone in the space may read every record it came from**
(ADR 0020, decision 5). Otherwise it is sent to the asker alone, as a private message in the space
("Only visible to you" in Chat), and the working message becomes a note saying the answer went
privately. The rule fails toward privacy: anything it cannot check makes the answer private.

**What an answer came from.** As the job calls tools, [`room.py`](room.py) collects the records each
result put in front of Claude:

| Tool | Counts as |
|---|---|
| `get_document`, `fetch` | the record named, and every record in the result (child rows are their parent's) |
| `search`, `search_documents` | each hit (for a `link_value` search, the record its value names); a hit with no name, or a result without a `results` list: **private** |
| `list_documents` | the whole doctype, because a list also says how many there are and which; a list that came back with `unresolved_filters` suggests records of another doctype: **private** |
| a call that failed, or returned an error | **private**: the error text may quote anything |
| a change tool | the record it names, and the record a comment or follow-up is about (`reference_doctype`, `reference_name`, in the call or in its values); a card adds none |
| `get_doctype_info`, `report_list`, `report_requirements`, `water_calc` | nothing: fields, filters, a calculation |
| **any other tool** | **private**: an app tool's board or summary reads records the rule cannot list |

An earlier private answer in the same thread makes the next one there private too, because it is in
Claude's context; a new thread starts clean ([Known limits](#known-limits)). So does a result the rule
cannot parse, more than 60 records in all, or a check that runs past its 60-second budget.

**Claude is steered toward what the rule can check.** In a space, the system prompt names the tools in
the table above that can keep an answer in the thread, among those the person was given: the record
tools (`get_document`, `fetch`, `search`, `search_documents`, `list_documents`) and the ones that read no
record. It tells Claude to use them first whenever they can answer. To say how a project stands, for
example, it should read the Project itself rather than ask an overview tool. It should use another tool
only when they cannot answer, and accept that the answer then goes privately. The names come from
`room.CHECKABLE_READ_TOOLS`, the set the rule itself decides by, so the two cannot drift apart. This is
guidance only: every ticked tool is still offered in a space, and the rule still decides where each
answer goes. A direct message's prompt has no such line. Before v1.918.0 nothing told Claude, so a
plain status question in a fresh space went to `project_status_overview` and was answered privately.

**Who is in the space.** The Chat API's member list, read as the app (`spaces.members.list`, with
Google Groups shown). The answer is private when the list is empty or cannot be read, when it does not
include the asker (so it is not the whole list), when a Google Group is a member, when there are more
than 100 people, or when anyone in the space has not linked Google Chat to ERPNext or has a disabled
account. It is private too unless Google says the space is PRIVATE (`spaces.get`,
`accessSettings.accessState`): one that people outside it can find and read, or one that says nothing,
may have readers who are not on the member list. A group chat has no access settings, and only its
members read it.
**So in practice, everyone in a space links once before answers appear in its threads.**

**May they read it.** For each person and record: Frappe's own
`frappe.permissions.has_permission`, as that person (roles, User Permissions, sharing, owner rules, any
app's `has_permission` hook), and the field levels. Each person's check runs **signed in as that
person** (`frappe.set_user`), and the job signs back in as Administrator after. Frappe hands every hook
the user it asks about, but a hook can read the session instead, and Administrator reads everything:
until v1.915.0 the KPI Snapshot hook read `frappe.get_roles()` with no user, so a Finance snapshot
would have passed for everyone in a space. Frappe Assistant Core from 3.4.0 hands Claude only
the fields the asker may read (`readable_doc_dict`), so every level the asker reads must be one the
person reads too; with an older FAC, which hands over every field, the person must read every level the
doctype and its child tables use. The rule checks which FAC it is running with.

**And it must read the same for them.** Opening a record is not all of what a reader sees. Frappe's
`apply_fieldlevel_read_permissions` masks fields per person, and a controller can override it to hide
more: KPI Snapshot's drops the revenue and margin rows for anyone without Accounts Manager or System
Manager, after its department hook has let a Sales member in. So for each named record the rule reads a
fresh copy through that method signed in as the person, and another signed in as the asker (what
Claude was shown; the whole record with an older FAC), and the person's copy must hold everything the
asker's held: every field with the same value, every child row by name. A field removed or masked for
a reader counts as unread, and `creation` and `modified` are left out. A person who may read *more*
than the asker passes, since that leaks nothing; requiring the two to be equal would send an answer
private whenever a manager is in the space. Any failure means not readable.

A whole doctype needs
unrestricted read: through a role not limited to the owner, no User Permissions on the person at all,
no list condition for them from any `permission_query_conditions` hook (the doctype's own or `"*"`,
each called for that person as Frappe calls it), and no Permission Query server script on the doctype.

**A direct message counts as one only with the asker and the app alone.** Chat marks those
`singleUserBotDm`. A conversation it calls a direct message without that mark is checked against its
member list, and with anyone else in it, or a list that cannot be read, it is handled as a space:
silent unless ticked, and under this rule if it is.

**A refusal about the asker's account goes privately.** In a space, "Assistant Access is turned off"
or "no longer linked" reaches only the asker, never the thread.

The request records where the answer went (**Answered**: Direct message, Thread or Private) and, for
a private one, why (**Why Private**).

## Changes: proposed as cards

The change tools are `constants.WRITE_TOOLS`: `create_document`, `update_document` and
`create_followup_task`, each offered only while its row in the tool table is ticked. Claude is told to
propose only the change the person asked for. **A change tool never makes the change.** It goes
through this app's AI write gate exactly as it does from the MCP server, so it becomes an **AI Pending
Action** card in the name of the person who asked (the job runs as them, and the card's
`requested_by` is the session user), which they confirm in the Desk (ADR 0006 and 0014), with the
gate's denylists, sealed arguments and expiry.

**Every change is a card, with no exception.** The gate runs some writes at once for other
assistants: a Task moved to Working (its per-call rule) and the doctypes on its exemption list in
ERPNext Enhancements Settings (Comment and ToDo among them). For this client it does neither: the
gate's `ALWAYS_CARD_CLIENTS` names `claude-chat`, and a call from it skips both steps
(`assistant_tools/_gate.py`, tested in `tests/test_ai_gate_per_call.py`). That rule can only turn an
immediate write into a card.

**Only the person who asked decides a card from a space** (the operations manager's decision). The
card's link is posted in a thread everyone in the space reads, and a confirmed action runs with the
confirmer's rights. The Desk normally lets a System Manager decide anybody's card, for when its
requester is away, so anyone with that role in the space could run a stranger's proposal as a System
Manager. For a `claude-chat` card the confirm, cancel and reveal endpoints therefore refuse everyone
but the requester unless the card's request was a direct message (`gating_api._requester_only`,
tested in `tests/test_ai_gate_batch.py`). Any doubt counts as a space. A card from a direct message
keeps the usual rule. The Desk still shows the buttons to a System Manager; the server refuses them.

Changes are offered only while all three of these hold, checked on every question (fail closed):

1. At least one change tool is ticked in Claude Chat Settings' tool table.
2. **AI write gating** is on in ERPNext Enhancements Settings. With it off, the gate lets writes run
   at once, so a change from Chat would never become a card.
3. The gate is **attached** in the job's process: Frappe Assistant Core's `BaseTool._safe_execute`
   carries the gate's marker.

**Test connection** reports which of them is missing. Every name in `WRITE_TOOLS` must be one the gate
counts as a write, or [`tests/test_claude_chat.py`](../tests/test_claude_chat.py) fails the build.

The job marks itself to the gate as client `claude-chat`, with the request as the session, so each
card records where it came from. The answer gets a link to each card it proposed, if Claude left the
link out. When a card is confirmed and made, fails, is canceled or expires,
[`changes.py`](changes.py) posts a note where the answer went: the card's summary in a direct message
or a private answer; only the outcome in a space's thread. The note is a courtesy. A deploy that
flushes the queue can lose one, and the card and its Desk notification are the record.

## What Claude may use

`constants.READ_TOOLS`: Frappe Assistant Core's read tools (`get_document`, `list_documents`,
`search` and the rest) and this app's read-only assistant tools, plus `constants.WRITE_TOOLS` while
changes are on (above). **Every tool is off until a System Manager ticks it** in Claude Chat
Settings' tool table: press **Setup ▸ Load tools** to list every tool with what it does (each new row
unticked), tick the ones Claude may use, and save. A tool with no row is off, so a tool added to the
code later is offered only once someone ticks it. A ticked tool is still offered only if FAC gives
the person access to it, and it runs as them. With nothing ticked, Claude is not called: the person
is told no tools are switched on. No row can add a tool: a name that is not on either list does
nothing, and its row says **Not offered**. **Left out on purpose:** `run_database_query`, because
SQL never consults DocPerm, and read-only tools that spend money or queue work, which a chat
question should not do unasked: `generate_report` (can queue a Prepared Report), `supplier_search`
and `item_naming_suggest` (Gemini), `crew_day_route` and `crew_schedule_suggestions` (Google
Routes). `crew_who_is_free` stays, because it prices drives without calling Google. No tool that writes is on
the read list, and [`tests/test_claude_chat.py`](../tests/test_claude_chat.py) fails the build if one
is added that the AI write gate counts as a write. Frappe Assistant Core stays optional: nothing here imports it at
module load.

## Files

| File | What it does |
|---|---|
| [`constants.py`](constants.py) | Names, limits, prices and the read-only tool list. Reads nothing |
| [`auth.py`](auth.py) | The `auth_hooks` entry: verify Chat's token, sign in as the gateway account |
| [`google_token.py`](google_token.py) | Token checks for both audiences, with Google's certificates cached for an hour |
| [`events.py`](events.py) | The event endpoint: normalise both event shapes, link prompts, queue questions |
| [`agent.py`](agent.py) | The background job: the Claude loop, tools, the live reply, usage and cost, whether changes are offered |
| [`room.py`](room.py) | The room rule: what an answer came from, who is in the space, and whether each of them may read it |
| [`changes.py`](changes.py) | The note in Chat when a card Claude proposed is decided (an `AI Pending Action` `on_update` hook) |
| [`chat_api.py`](chat_api.py) | Posting, editing and private messages as the Chat app (`chat.bot` scope), and a space's members |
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
| **Claude Chat Settings** (Single) | Enabled, the Google Cloud project number, the token audience and endpoint URL, the allowed domain, the Anthropic API key (Password), an optional service account key, model, effort, the tool round limit, the **Tools** and **Spaces** tables, questions per person per hour and how long requests are kept. Blank numbers mean the code's defaults (8, 20, 90 days). System Manager only |
| **Claude Chat Tool** (child of the settings) | One tool: its name, its kind (Read, Change, or Not offered), whether it is on (off until ticked), and what it does |
| **Claude Chat Space** (child of the settings) | One Chat space: its resource name (`spaces/…`; a pasted address is turned into it on save), its name in Chat, and whether Claude answers there (off until ticked) |
| **Claude Chat Link** | One row per Chat user: status (Pending, Linked, Revoked), the ERPNext user, the Chat id, display name and email, the direct message space, and the token hash |
| **Claude Chat Request** | One row per question: status (Queued, Running, Answered, Failed, Interrupted), who asked, where, where the answer went and why it went privately, the cards it proposed, the question and answer, tool calls, tokens and cost. Read-only, System Manager only; it cannot be shared, emailed, exported or printed. Deleted after the retention period |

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
   - Under **Functionality**, turn on receiving one-to-one messages. Turn on joining spaces and group
     conversations once direct messages work (step 9).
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

5. **Confirm that events carry the person's email, on production, with the app visible to you
   alone.** Every event that names no email is refused (the allowed domain is required while
   enabled), so a Chat app whose events leave `user.email` out can serve nobody, and no other check
   shows it. **This cannot be checked on TEST**: TEST's outbound lockdown blocks both the fetch of
   Google's signing certificates (so every event there is refused before its email is read) and the
   Anthropic API. PR 1's version of this step said to use TEST, and it cannot work. Instead, with
   **Visibility** in the Chat API configuration (step 2) set to your own account only, do step 6,
   tick **Enabled** on production, and message the app from your account. The **Link my ERPNext
   account** button means the email arrived. "Sorry, I can only help accounts in this organization"
   means it did not: untick **Enabled** and stop.

6. **Tools, then Test connection.** Press **Setup ▸ Load tools**, tick the read tools Claude may use
   in Chat (every row arrives unticked), and save; leave the change tools unticked for now (step 10). Then
   press **Test connection**. It checks the gateway account, the library, the API key, posting to
   Chat, the tools on for you, the spaces, and the event settings. Fix anything it flags, then tick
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

9. **Spaces, one at a time.** Turn on joining spaces in the Chat API configuration (step 2), and
   widen **Visibility** to the people who will use it. Add the app to the space; nothing is posted
   there yet. In Claude Chat Settings press **Setup ▸ Load spaces** (each new row arrives unticked),
   tick that space, and save. You can also paste the space's address from Chat into a new row; it is
   turned into the `spaces/…` name on save. Each person in the space links once, by messaging the app
   directly: until everyone has, answers there go to the asker privately (the room rule). The
   request's **Why Private** says what stopped an answer going in the thread. Untick the row to stop
   Claude posting there; a question it was already working on gets no answer in the space, and its
   "Working on it" message says so.
   **Check the first answer in a PRIVATE space.** It must go in the thread once everyone there has
   linked. If its **Why Private** says "Google did not say the space is private", Google leaves
   `accessSettings.accessState` out of a space read with app auth, every space answer will go
   privately, and the rule needs another way to tell; tell whoever maintains this module.

10. **Changes (optional).** First, the check nothing bench-free can make: on TEST, with **AI write
    gating** on, call `create_document` through Frappe Assistant Core (the MCP connector will do). It
    must come back as an AI Pending Action card and create no record. If it creates the record, the
    installed FAC's `execute_tool` no longer passes through the gate, and no change tool may be ticked
    anywhere. Then, on production: turn on **AI write gating** in ERPNext Enhancements Settings if it
    is not on, tick the change tools to give in Claude Chat Settings' tool table, save, and press
    **Test connection**: its **Changes** line must say "On". Then ask for a small change and confirm
    the card in the Desk. A note about it appears in Chat. Before ticking any other change tool, ask
    Claude in Chat to create a record: it must answer with a card, and the record must not exist until
    the card is confirmed.

## Known limits

- **The room rule is checked when the answer is posted.** Someone who joins the space later can read
  the thread's history, including answers cleared for the people who were there. Chat's own history
  setting for the space decides how far back they can see.
- **A space that hides its member list from apps** gets private answers only: the rule cannot see
  everyone, so it never posts in the thread.
- **Most app tools make an answer private in a space**, because their boards and summaries read
  records the rule cannot list. Claude is told to answer from the record tools first there
  ([above](#answers-in-a-space-the-room-rule)), so a question about one record, or a list, can be
  answered in the thread. A question only an app tool can answer, such as a board, a dashboard or a
  route, still goes privately, and Claude may still pick an app tool when it judges the plain reads
  cannot answer.
- **A private answer keeps its own thread private, and only that thread.** With each question Claude
  is sent the asker's earlier questions and answers from the same conversation (the last six, from
  the last two hours). In a space the conversation is the **thread**: a new mention starts a thread of
  its own, and a reply in a thread carries that thread's name (the request's `thread_name`, from the
  event's `message.thread.name`). An earlier answer there that went privately goes back to Claude with
  the follow-up, so the follow-up goes privately too, and the thread stays that way while the person
  keeps asking in it: each private answer is context for the next. To get an answer in the thread
  again, mention the app in a new message rather than a reply. That message starts without the earlier
  answers, so it has to say what it is about. A question in a space that arrives with no thread name
  gets no earlier answers at all. Direct messages keep the whole conversation, whatever thread Chat
  gives each message. Before v1.918.0 the earlier answers came from the whole space, so one private
  answer (a dashboard tool's, say) made every later answer by that person in the space private, and
  each one restarted the two hours.
- **A list is answered in a thread only where nobody's list is narrowed.** A Permission Query server
  script on the doctype makes every list answer about it private, because the rule does not run the
  script for each person.
- **A change note can be lost to a deploy** (the flush of the queue). The card and its Desk
  notification still say what happened. A change the person had already proposed elsewhere (the same
  tool and arguments, still waiting) gets that card back from the gate, and its note goes where that
  card came from, not to this thread.
- **Unticking a space mid-answer leaves the "Working on it" message as it was.** Nothing more is
  posted there, the answer included; the request records why.
- **An answer holds a background worker.** Answers run on the `long` queue. The repository's
  process units ([`infra/configs/systemd`](../../infra/configs/systemd)) give that queue workers of
  its own, `background_workers` of them (1 when unset), apart from the `short` and `default` ones;
  the development Procfile ran one worker for every queue. Either way an answer holds a worker while
  it runs and the jobs behind it on that queue wait. That is bounded: one question in flight per
  person and an hourly cap per person (Claude Chat Settings, 20 unless set), both checked under a lock
  per person, a 360-second budget for an answer's Claude calls and a 600-second job timeout.
- **The Google token does not cover the request body.** It proves Chat sent a request for this
  project; TLS protects the body. See the residual risks in ADR 0020.
- **Attachments are not read yet.** A message with only an attachment gets a note saying so.
- **Posting without a key is unproven on this host.** If **Test connection** says posting fails
  without a key, store a service account key (step 4).
