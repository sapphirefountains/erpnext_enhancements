# 0020. Claude answers in Google Chat from inside this app, as the person who asked

- **Status:** Accepted
- **Date:** 2026-12-09 (v1.898.0, PR 1 of 3); PR 2 recorded 2026-12-14 (v1.915.0)
- **Narrows:** [0011](0011-retire-google-chat-and-coworker-chat.md). 0011 stays in force: the
  Google Chat mirror and the coworker chat product are gone and are not coming back. This record
  adds something 0011 did not consider, a Chat **app** that answers questions, and explains why it
  does not bring back what 0011 removed.

## Context

On 2026-12-09 the operations manager asked for chat rooms in Google Chat where staff can ask Claude
things and have it act, "like Claude Tag if possible" (Claude Tag is Claude in Slack: mention it in
a channel, it answers in the thread). The picks, from a design page with three options:

- **Option A, inside this app.** Not Claude Managed Agents behind a relay (B), and not a separate
  service calling ERPNext over its API (C).
- **Model:** Claude Opus 5.5.
- **First jobs:** look up ERPNext data, propose ERPNext changes, summarize and draft, files and
  charts.
- **Rollout:** every standing space at once, after the pilot PRs.

ADR 0011 removed a Google Chat integration because it was fragile in ways that are easy to
rebuild by accident: Workspace Events subscriptions that silently stopped renewing, a Pub/Sub
puller, an outbox relay, and echo suppression, all of it mirroring every message in both
directions. Anything new in Google Chat has to avoid that shape, not just be more careful with it.

Three platform facts decide the design. Each was read from source or Google's documentation on
2026-12-09; the framework ones at frappe v16.61.0, prod's version that day.

1. **A Chat app over HTTP needs no subscription.** Google posts an event to one URL for each
   message in a direct message and each @mention in a space, signed with a Google token. Nothing is
   renewed, nothing is mirrored, and the app sees nothing it was not addressed.
2. **Frappe v16 refuses that request before any code of ours runs.** `validate_auth` treats a
   two-part `Authorization` header as an API key or OAuth token, and one it cannot match answers 401,
   even for an `allow_guest` method. Chat sends `Authorization: Bearer <Google token>`, and the
   header cannot be configured away. An `auth_hooks` entry runs inside `validate_auth` after those
   checks and before the 401, which is the one place a request with that header can be accepted.
3. **Google waits 30 seconds for a reply, and an answer that looks things up takes longer.** The
   reply has to be posted afterwards, as the Chat app, from a background job. A deploy flushes the
   job queues and restarts the workers, so a queued answer can vanish without a trace.

## Decision

**1. The app lives in this repository, in `claude_chat/`.** It reuses what already decides who may
see and change what: Frappe Assistant Core's tool registry, its permission checks and audit, the AI
write gate and its Pending Action cards. A separate service would need a second identity and a
second copy of every rule.

**2. The Chat token is checked in an `auth_hooks` entry scoped to one path.** It acts only on a POST
with a Bearer token to `/api/method/erpnext_enhancements.claude_chat.events.receive`, and only while
the feature is enabled. It verifies the token against Google's published keys **for this project**:
either Chat's own signature with the project number as audience, or a Google ID token with the
endpoint URL as audience whose email claim names this project's add-on service agent. A URL-audience
token whose email is Chat's own account is refused: that email is the same for every project and the
URL is not a secret, so nothing in such a token ties the event to this project. A classic Chat app
(one not built as a Workspace add-on) therefore has to use the project-number audience. A token for
any other project is refused. Then it signs the request in as a **gateway account**, a Website User
with no roles, no password and no API key, which only this hook can sign in, and only while that
account is enabled, a Website User and without roles: disabling it, or giving it a role by mistake,
switches the feature off whatever its settings say. Every other
request passes the hook untouched.

**3. Every lookup runs as the person who asked.** A Chat user links their Chat id to their ERPNext
account once, by pressing a button that opens ERPNext while they are signed in and confirming with
a CSRF-protected POST. The link is keyed on Chat's stable `users/{id}`, because Chat does not promise
the email in an event. The page links only when Chat shared the person's email and it is the
account's own; there is no match by display name, which anyone can set. A person whose events carry
no email cannot be served at all: the allowed domain is required while the feature is on, and an event
naming no email is refused before the link is read, so a link a System Manager makes in the Desk does
not help them. The module README's setup checks that events carry it, on production with the app
visible to one person (PR 1 said TEST, where the check cannot run: see PR 2 below). The account must have Frappe Assistant Core's **Enable Assistant Access**
switch on, the same per-user switch FAC's own endpoint checks. The account's owner is emailed
whenever a link is made. Every event and the job check the link again, so a disabled account, a
Website User, or Assistant Access switched off stops working at once. The background job switches to
that account before it calls a tool. `run_database_query` is never offered, because SQL never
consults DocPerm, and neither are read-only tools that spend money or queue work (report
generation, Gemini, Google Routes).

**4. Answers are posted by a background job and survive a deploy.** The event handler records a
request, posts a placeholder, and queues the job. A five-minute sweep looks only at requests whose
job RQ no longer holds: it queues a lost request once more, or marks it interrupted and tells the
person to ask again. It re-reads the request under the same row lock the job takes, so a job that
claimed or finished the request in the meantime wins, and the job records its answer before posting
it, so an answer already in Chat is never replaced by "ask again".

**5. It is built in three draft PRs, and the first only reads.** PR 1: direct messages, read-only
tools, the link, the request record. PR 2: spaces, a rule that posts an answer in a space only when
every member could read every record it came from (otherwise it answers the asker privately), and
changes proposed as AI Pending Action cards that the asker confirms in the Desk (ADR 0006 and 0014
unchanged). PR 3: files saved in ERPNext and linked, memory per space, scheduled posts.

**6. The Anthropic SDK is a declared dependency**, `anthropic>=2.5,<3`. ADR 0004's reason for
hand-rolling integrations was a host where packages could not be installed; the twilio and pypdf
entries already show that this bench installs pure-Python wheels, and the SDK's dependencies sit
inside frappe 16.61's own pins. It is imported lazily, so a bench that does not have it yet loads
the app normally and the feature reports itself not ready.

## Consequences

- **Nothing in 0011's list of failures can recur here.** There is no subscription to renew, no
  relay, no mirrored message, and no echo to suppress: the app speaks only when spoken to.
- **The auth hook is security-critical and narrow on purpose.** Widening its path match, accepting
  a token without the project binding, or giving the gateway account a role would let a Google
  token from anyone's project act on this site. Its tests fail on each of those.
- **The read-only tool list is a list of names, and the build holds it apart from every write.**
  `tests/test_claude_chat.py` fails if a name on it is one the AI write gate counts as a write. PR 2
  adds writes through the gate, not around it.
- **It costs money per question**, about $0.21 each on Opus 5.5 by the design page's estimate. The
  Anthropic workspace's monthly spend limit is the cap, and each request records its tokens and an
  estimated cost.
- **Setup is a person's work**: the Chat API configuration in Google Cloud, the Anthropic key and
  limit, and installing the SDK on the bench, because an app deploy does not run
  `bench setup requirements`. The module README lists the steps.
- **An answer holds a background worker** on the `long` queue while it runs, and the jobs behind it
  on that queue wait. (The repository's process units give `long` workers of its own, apart from the
  short and default ones; the development Procfile ran one worker for every queue.) PR 1 bounds that:
  one question in flight per person and an hourly cap per person (20 unless set), both checked under a
  lock per person, a 360-second budget for an answer's Claude calls (each call at most 90 seconds, one
  retry), and a 600-second job timeout above it.
- **Requests are kept 90 days** unless Claude Chat Settings says otherwise, then deleted nightly. They
  hold each question and answer; only System Managers can read them, and they cannot be shared,
  emailed, exported or printed.

## PR 2 (v1.915.0): spaces, the room rule, changes as cards

Built 2026-12-14 after the operations manager picked it, alongside the setup of PR 1. Decision 5's
three parts, the manager's rules for it, and how each was made to fail toward safety:

**Everything is off until a System Manager ticks it.** Claude Chat Settings has a tool table and a
space table. A tool or space with no ticked row is off; the Load buttons add rows unticked; no row can
add a tool that is on neither of the code's lists. In a space that is not ticked the app posts nothing
at all, whatever the event: adding the app to a space does not switch it on there. A conversation Chat
calls a direct message counts as one only when it is the asker and the app alone (Chat's
`singleUserBotDm`, or the member list when that mark is missing); with anyone else in it, it is a space.

**The room rule fails toward privacy.** In a space, the job collects the records each tool result put
in front of Claude: the record a `get_document` or `fetch` names and every record in its result, each
search hit (a hit it cannot name makes the answer private), the whole doctype for a `list_documents`
(a list also says how many there are; one that suggests records of another doctype is private). An
app tool whose board or summary reads records the rule cannot list makes the answer private, and so do
a failed call, whose error may quote anything, and an earlier private answer in the same conversation.
The members come from the Chat API's own list, read as the app; a Google Group, anyone not linked, a
disabled account, a list that does not include the asker, a list that cannot be read, or a space that
Google does not say is PRIVATE makes the answer private. For each person and record the check is
`frappe.permissions.has_permission` as that person, run signed in as that person because a hook may
read the session rather than the user it is handed, plus field levels: Frappe Assistant Core from 3.4.0
hands Claude only the fields the asker may read, so the asker's levels are the bar; with an older FAC
every level the doctype uses is. A named record must also read for the person as it read for Claude:
a fresh copy through the controller's `apply_fieldlevel_read_permissions`, signed in as the person,
must hold everything the asker's copy held, so a controller that hides more than the field levels do
(KPI Snapshot drops its revenue rows) is covered too. A whole doctype needs unrestricted read, with each list-condition hook
(the doctype's own and `"*"`, as ERPNext registers) called for that person as Frappe calls it, and no
Permission Query server script. The check has a 60-second budget and a 60-record cap. A private answer
is a Chat private message to the asker in the space, and the thread gets a note with no data in it.
While Claude works, a space sees only a count of steps. An answer never mentions anyone.

**No link button and no account refusal in a space.** A button there could be pressed by someone
else, and a refusal would tell the room about one person's account. People link in a direct message;
a refusal raised while answering goes to the asker privately.

**Every change is a card in the asker's name, and changes fail closed.** `create_document`,
`update_document` and `create_followup_task` are offered only while one is ticked, AI write gating is
on, and the gate is attached to Frappe Assistant Core's tool class in the job's process (its marker on
`BaseTool._safe_execute`); the last two are checked again at each call. The job runs as the asker, so
the card's `requested_by` is them. The gate makes no exception for this client: its
`ALWAYS_CARD_CLIENTS` names `claude-chat`, and a call from it skips the per-call rule (a Task moved to
Working runs at once for other assistants) and the settings exemption list (a Comment or ToDo). That
rule lives in the gate, not here, because only the gate can make it; it can only add cards. The build
fails if a change tool is not one the gate counts as a write, or if `claude-chat` leaves that set. An
`on_update` hook on AI Pending Action posts each card's outcome back in Chat, with the summary only
where the answer was not public. The hook only queues, after the commit, and never raises: a note must
never stop or slow a decision.

**Only the asker decides a card from a space** (the operations manager's decision, 2026-12-14). The
Desk lets a System Manager decide anybody's card, for when its requester is away. A card from a space
is linked in a thread everyone there reads, and a confirmed action runs with the confirmer's rights,
so that override would let anyone with the role in the space run someone else's proposal with System
Manager rights. The confirm, cancel and reveal endpoints refuse everyone but the requester for a
`claude-chat` card unless its request was a direct message, and any doubt counts as a space. The
rule is enforced on the server; the buttons are not the guard.

**Setup step 5 moved off TEST.** TEST's outbound lockdown blocks the fetch of Google's signing
certificates and the Anthropic API, so every event there is refused before its email is read. The
email check now runs on production with the Chat app visible to one person.

**An independent review before it was offered for merge** found the rule calling `frappe.has_permission`
with `print_logs`, which frappe 16.63.2's top-level function does not take: every check raised, and the
fail-closed catch made every answer in a populated space private, silently. It also found the search
shapes, list suggestions, failed calls, wildcard hooks, discoverable spaces and unmarked direct
messages above. All were fixed in the same PR, with tests on stubs that carry 16.63.2's real signatures.
A second review, of the fixed branch, found the checks still ran signed in as Administrator. Frappe
passes each permission hook the user it asks about, but this app's KPI Snapshot hook read the
session's roles instead, so a Finance snapshot would have passed for anyone in a space. The check now
signs in as each person, and the KPI hook reads the user it is given. That review also found a
`search` result of an unexpected shape passing unchecked, and a space that says nothing about its
access counting as private; both now answer privately. A third pass found KPI Snapshot's revenue rows
still reaching a thread: its controller, not its permission hook or the field levels, hides them from
a reader without Accounts Manager, so a Sales member passed every check. The rule now compares the
record as each person reads it with the record as the asker read it.

## Residual risks

Accepted in review, written down so they are not rediscovered as surprises:

- **Google's token does not cover the request body.** The token proves Chat sent *a* request to this
  endpoint for this project, within its lifetime; it does not sign the JSON. Someone who could read
  a token in transit, inside its lifetime, could pair it with a body of their own. TLS is what stands
  in the way, and the token's short lifetime bounds the window. Nothing in PR 1 writes, so the most
  such a body could do is ask a question as a linked person and have the answer posted to that
  person's own direct message. From PR 2 such a body could also ask in a ticked space, where the room rule
  still decides who sees the answer, and propose a change, which still waits for that person's own
  confirmation in the Desk.
- **The room rule is checked once, when the answer is posted.** Someone who joins the space later can
  read the thread's history, and a person whose access is narrowed later keeps what they already saw.
  Chat's own history setting for the space bounds the first.
- **The rule trusts the Chat API's member list.** A list that leaves someone out without leaving out
  the asker would pass. The list is read as the app, and a space that hides members from apps answers
  privately.
- **The email claim decides who is in the domain.** With an allowed domain set, an event without an
  email is refused rather than trusted, and the page links only an account whose email matches the
  one Chat shared.
- **To revisit:** if Google adds a supported way to call an app's endpoint without a Bearer header,
  the auth hook can go. If staff leave Google Chat, the module goes with it, as 0011's closing
  paragraph describes for the old one.
