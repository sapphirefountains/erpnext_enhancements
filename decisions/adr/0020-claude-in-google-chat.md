# 0020. Claude answers in Google Chat from inside this app, as the person who asked

- **Status:** Accepted
- **Date:** 2026-12-09 (v1.895.0, PR 1 of 3)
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
the project number as audience, or the endpoint URL with the email claim naming Chat or this
project's add-on service agent. A token for any other project is refused. Then it signs the
request in as a **gateway account**, a Website User with no roles, no password and no API key, which
only this hook can sign in. Every other request passes the hook untouched.

**3. Every lookup runs as the person who asked.** A Chat user links their Chat id to their ERPNext
account once, by pressing a button that opens ERPNext while they are signed in and confirming with
a CSRF-protected POST. The link is keyed on Chat's stable `users/{id}`, because Chat does not promise
the email in an event. The background job switches to that account before it calls a tool.
`run_database_query` is never offered, because SQL never consults DocPerm.

**4. Answers are posted by a background job and survive a deploy.** The event handler records a
request, posts a placeholder, and queues the job. A five-minute sweep queues a lost request once
more, or marks it interrupted and tells the person to ask again.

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
- **One background worker serves every queue on this bench**, so a long answer delays other jobs.
  A second worker for the `long` queue is part of PR 2.
- **To revisit:** if Google adds a supported way to call an app's endpoint without a Bearer header,
  the auth hook can go. If staff leave Google Chat, the module goes with it, as 0011's closing
  paragraph describes for the old one.
