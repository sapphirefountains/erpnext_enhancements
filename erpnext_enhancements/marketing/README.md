# Marketing

Social publishing, read-only paid-ads reporting, and the spend ↔ pipeline join. The plan of
record is [`docs/marketing-platform-plan.md`](../../docs/marketing-platform-plan.md);
the external approvals that gate publishing are in
[`docs/marketing-platform-approvals.md`](../../docs/marketing-platform-approvals.md).

**Everything here is dormant.** `Marketing Settings.enabled` is `0` and every per-platform
flag is `0` independently — the master switch alone turns nothing on. Since v1.503.0 the
**read-only ad-spend connectors** (Google Ads, Meta, LinkedIn) exist and write to the doctypes
below once a platform is switched on and connected; setup, checks and troubleshooting are in
[`docs/marketing-connectors-runbook.md`](../../docs/marketing-connectors-runbook.md).
Since v1.507.0 the **publishing switches and their gate** exist too (Phase 2's scaffold; see
[Publishing](#publishing-phase-2) below). They switch nothing on by themselves: no publisher
is installed yet. Since v1.508.0 the publishing connections, and since v1.509.0 the posts,
accounts, media and the outbox that will publish them. Every network has had a publisher since
v1.513.0 (TASK-2026-01483 to 01485), and since v1.514.0 a post can be approved (01486; see
[Roles and approval](#roles-and-approval)). Since v1.515.0 the marketing team works in its own
app at **`/marketing`** (01487; see [The /marketing app](#the-marketing-app)). Nothing goes out
until the switches are on and a network's platform approval has cleared.

## Files

| Path | What it is |
|---|---|
| `core/constants.py` | Pinned API versions (Google Ads v25, Meta v26.0, LinkedIn 202608), OAuth endpoints and read-only scopes, the **read-only allowlist**, and `SPEND_CAPABLE_SCOPES`, the scopes nothing in this module may request |
| `core/client.py` | The one HTTP transport (`requests`, no SDK): refuses anything off the allowlist, retries only 408/429/5xx, raises `from None` with redacted messages |
| `core/oauth.py` | Connect flow per platform: user-bound one-time `state`, code exchange, refresh, revoke |
| `core/sync.py` | The engine: accounts → campaigns → campaign-day metrics (→ Google clicks), restate + upsert, cursor only on a clean run, Sync Log, raw-payload archive, prune |
| `core/tasks.py` | Scheduler shims: master switch → 20 h throttle → only connected platforms → one `long` job |
| `core/api.py` | System-Manager endpoints: POST-only except the OAuth callback (GET, logged-in, state-bound, rate-limited) |
| `api.py` | Stable short path for the redirect URI registered in each platform console |
| `core/roas.py` | The spend → Lead → Opportunity → Project → invoice join, **pure**: utm_id then gclid, paid-but-unjoinable as its own row, lead-month cohorts, a 365-day window, contract value and invoiced revenue (TASK-2026-01477) |
| `report/ad_spend_roas/` | **Ad Spend ROAS** Script Report over `core/roas.py`: cost per lead, cost per won project, ROAS on contract and on invoiced. System Manager / Sales Manager |
| `report/social_post_performance/` | **Social Post Performance** Script Report over `publish/performance.py` (TASK-2026-01488): each post on each network, engagement beside leads, won deals, contract value and invoiced. The organic twin of Ad Spend ROAS. System Manager / Sales Manager / Marketing Manager (revenue is financial, so not Marketing Team) |
| `platforms/{google_ads,meta_ads,linkedin_ads}.py` | Per-platform request builders and **pure** parsers, tested against `tests/data/marketing_api_fixtures.json` |
| `publish/constants.py` | The four publishing networks (Facebook, Instagram, LinkedIn, YouTube) and each one's switch, named apart from the ad platforms |
| `publish/gate.py` | **Pure:** whether an approved post may go out to a network. Master switch AND the network's own switch; never a substitute for approval |
| `publish/client.py` | The publishing transport: its own allowlist (never an ad endpoint), reads retry, **writes never retry on their own**, one retry after a 401 with a refreshed token |
| `publish/oauth.py` | The three publishing connections: Connect (Meta keeps only the Page token and refuses a login that grants a spend-capable permission), token use and refresh, and the per-connection daily upkeep that clears a dead credential instead of retrying it |
| `publish/tasks.py` | Scheduler shim for that upkeep: master switch, then only *Connected* connections |
| `publish/outbox.py` | **The outbox state machine**, pure over a store: enqueue an approved post, claim, dispatch, retry or hold, and the rule that a job which may have sent goes to **Unconfirmed**, never back to Pending (TASK-2026-01481). Since v1.514.0 every outcome adds an **attempt-log** entry in the same write as the state, and `cancel_post` stops what has not gone out |
| `publish/sweeper.py` | The five-minute sweep and `FrappeStore`: reclaim expired leases, claim due jobs atomically, hand each to `run_dispatch` on `long`; `resolve_job` (POST; a Marketing Manager or System Manager, from a signed-in browser) for a person's answer on an Unconfirmed or Failed job |
| `publish/workflow.py` | **Pure:** draft → approve → publish and who may do each (TASK-2026-01486). Approver ≠ author or last editor; only from a signed-in browser (`signed_in_browser`: a token, job or console request has `sid == user`); status, approver and approval time move only through the actions |
| `publish/tracking.py` | **Pure:** the UTM tags a link to our own site carries as it is sent (TASK-2026-01488, decided 2026-09-22): `utm_source=<network>`, `utm_medium=social`, `utm_campaign=<Campaign or organic>`, `utm_content=<post>`. Never `utm_id` (the ad-spend report reads it as paid). A link already tagged is left alone. `tracking_vectors.json` holds it and the composer's JS twin to the same answers |
| `publish/metrics.py` | **Pure:** the engagement pull-back's engine over a store. A row is a lifetime total as of its date; YouTube's trailing days are restated; each job's cursor (`metrics_through`) moves only on a clean pull; a 401 stops that network for the run |
| `publish/insights.py` | Each network's read-only call and its **pure** parser, with 2026's metric names (Facebook `post_media_view`, Instagram `views`, LinkedIn share statistics, YouTube Analytics by day) |
| `publish/metrics_sync.py` | The nightly job (03:50) and `FrappeMetricsStore`; `pull_metrics_now` (POST, System Manager) |
| `publish/performance.py` | **Pure:** posts joined to leads and revenue on their tags, per network, with `core/roas.py`'s window and revenue columns |
| `publish/spa.py` | The `/marketing` app's endpoints (TASK-2026-01487), all POST, each starting with `_require()` (the three marketing roles) and then the DocPerms: bootstrap, calendar, a post, live checks, save, reschedule, the approval queue, delete, the media list and upload, and results |
| `publish/spa_rules.py` | **Pure:** the rules under them. Who may open the app, the composer's field allowlist (never status, approver or owner), site-local times and "a new time must be in the future", the calendar window, what each person may do to a post, the quota view |
| `publish/approval.py` | The four Social Post actions, all POST: **Submit for Approval**, **Approve** (writes the outbox rows in the same transaction, and refuses a post edited since the approver opened it), **Send Back**, **Cancel** |
| `publish/accounts.py` | Social Account rows from what a publishing connection reaches, written on Connect |
| `publish/ratelimit.py` | Rate limits (TASK-2026-01482): each rule a **pure** function (the spec) plus a **Redis Lua** script printed next to it, run against each other in CI. Instagram's rolling 24 h per account (live limit when known, 25 until then), YouTube's Pacific-day budgets, and connection pauses from Meta's usage headers or a 429's Retry-After. The sweep asks it before claiming; the publish transport reports every response to it. **The bucket is an optimisation; backoff is the correctness mechanism** |
| `publish/publishers/` | The per-network publisher registry and its **two-phase contract**: `prepare()` does everything non-public (retried freely), `send()` only the public step (never re-sent on an ambiguous failure). Networks without a module are not sendable |
| `publish/publishers/meta.py` | **Facebook Page + Instagram** (TASK-2026-01483). Facebook: photos uploaded unpublished, then one feed post; a video by URL. Instagram: live limit read, containers built and waited on in prepare, `media_publish` in send; a timed-out publish is settled by asking the container (PUBLISHED / FINISHED), not by re-sending. First comment and permalink failures are warnings on a success |
| `publish/publishers/linkedin.py` | **LinkedIn Company Page** (TASK-2026-01484). Images and documents registered, PUT and read back AVAILABLE in prepare (private files fine: we upload the bytes); `POST /rest/posts` in send, the URN from `x-restli-id`; a link post is an `article` with our *Link Title*; little-text escaping that keeps hashtags; a timed-out post is looked for among the Page's latest, never re-sent. No video yet |
| `publish/publishers/youtube.py` | **YouTube** (TASK-2026-01485). prepare opens a resumable upload session (no video exists yet); send PUTs 32 MiB chunks, and a failed chunk is settled by asking the session (308 resumes from YouTube's Range, 201 is the video, endless incomplete is `NotPublished`). Quota refusals (403/400 reasons) wait as 429s. Thumbnail and playlist are best-effort. Locked private until the YouTube audit passes |
| `publish/validation.py` | **Pure** pre-approval checks per network with Meta's figures (caption, hashtags, mentions, JPEG, ratios, Reel length, carousel size, one FB video). Fills Social Post's *Network Check*; `outbox.enqueue` refuses a post with any problem |
| `publish/media.py` | A URL each Marketing Media Asset can be fetched from: public file, or a 6-hour signed GCS URL (training's signer). Private files and Drive are refused before approval |
| `doctype/marketing_connections/` | Single, **System Manager only**: OAuth apps, the Google developer token, and the tokens (hidden, encrypted, set only by Connect), for the three ad platforms and, since v1.508.0, the three publishing connections. Connect / Test / Disconnect per connection; Sync now (ads) |
| `doctype/ad_click/` | One Google click (gclid → campaign, date): decision D's fallback join. Named by gclid |
| `doctype/ad_account/` | One row per connected advertising account. Identity is (platform, external_id) |
| `doctype/ad_campaign/` | One row per campaign. Identity is (ad_account, external_id) |
| `doctype/ad_daily_metric/` | Campaign × day. Identity is (campaign, metric_date) — the key that makes restating safe. Carries `upsert()` |
| `doctype/marketing_sync_log/` | One row per connector run: window covered, counters, error |
| `doctype/marketing_raw_payload/` | Append-only verbatim response archive, pruned on retention |
| `doctype/marketing_settings/` | Single: master switch, ad-platform and publishing switches, sync dials. Change-tracked, so the Version log shows who turned a switch on |
| `doctype/social_account/` | One Page, Instagram account, Company Page or channel. Identity (network, platform ID), set by Connect; a person only ticks **Enabled**. Token status is read from Marketing Connections, not copied here |
| `doctype/social_post/` (+ `social_post_target/`, `social_post_media/`) | The post, the accounts it goes to, its media in order. **Locked once approved** (`SocialPost.validate` compares `outbox.content_signature`); status, approver and approval time refused in an ordinary save; deletable only before anything was queued. Form buttons for the four actions. Change-tracked |
| `doctype/social_publish_job/` (+ `social_publish_attempt/`) | The outbox row. `external_post_id` is **unique**; indexes on (state, available_at) and (state, lease_expires_at) for the sweep; form buttons to resolve an Unconfirmed job. Its **Attempt Log** keeps every attempt and every person's answer |
| `doctype/social_post_metric/` | A published post on one account: its **lifetime** engagement as of a date, named from (job, date) so a restated day upserts. Filled nightly since v1.516.0; a post's figures are its newest row |
| `doctype/marketing_media_asset/` | A photo or video: where it lives, the Project it shows, and **usage rights**. Only *Cleared for social* can be queued; new assets start as *Needs client approval* |
| `performance/rules.py` | **Pure:** the Marketing Performance page's rules (v1.756.0). Who sees what, the date range, `normalize_page` (the GA4 ↔ Search Console join key), the landing-page join and its three flags, branded queries, channels, the funnel, the trend's gaps, the nightly restate window, and inbound calls (first-time callers, which call an Opportunity came from) |
| `performance/web_sync.py` | GA4 and Search Console **stored by day, kept forever**, at the finest grain (GA4: total, landing page, channel, landing page × source / medium, device, city; Search Console: total, page, query, page × query). The 03:40 pull restates 7 days, replacing only the days the answer holds. And **the history engine for every source**: each one is backfilled as far back as its API allows, once by itself when it is first ready, and again from the page's menu or `bench execute`; the cursor lives on its Marketing Sync Log row so a deploy flush only delays it |
| `performance/api.py` | `get_performance` (POST): every section of the page for a range, from stored rows only. Money only for System Manager / Sales Manager / Marketing Manager; who called only for System Manager / Sales Manager |
| `page/email_editor/` | The **email editor** Desk page (v1.933.0, `/desk/email-editor`, `/desk/email-editor/template/<name>`, `/desk/email-editor/campaign/<name>`): a personal template or a campaign edited as the email it is, without HTML. Open to every Desk user; the record's own write permission decides who saves. Server: `api/email_editor.py`; markup: `email_markup.py`. See [`docs/email-editor.md`](../../docs/email-editor.md) |
| `page/marketing_performance/` | The **Marketing Performance** Desk page (`/desk/marketing-performance?from=&to=&compare=1`). Replaces the GA4 Dashboard (now a redirect) and the Marketing Dashboard's four widgets |
| `performance/insights.py` | **Pure** (v1.757.0): the rules behind the six reports, the tabs' graphs, the alerts and the digest -- inquiry sources, query changes, the expected-CTR curve, near page one, fading pages, the service-line mapping, missed calls, funnel bars, alert rules, the Monday digest, the tracked-link builder |
| `performance/data.py`, `calls.py` | The reads the reports and tabs share (stored rows only); Call Log rows, through `frappe.get_list` when a report must respect Call Log's own permissions |
| `performance/events.py`, `alerts.py`, `digest.py`, `links.py` | Event markers (nightly fill + `log_marketing_event`), the 06:15 alerts, the Monday briefing section, tracked links and their QR codes |
| `report/{inquiry_sources,search_queries,near_page_one,fading_pages,service_line_funnel,missed_calls}/` | R1-R6, Script Reports over the stored history. Revenue columns only for the financial roles; Missed Calls reads Call Log as the viewer |
| `doctype/marketing_event/`, `doctype/tracked_link/` | A marker on the trend (by hand, nightly, or by an agent) and a tagged link with its QR code. Marketing Team may create both |
| `doctype/key_page_check/`, `doctype/marketing_alert/`, `doctype/marketing_service_line_rule/` | URL Inspection results kept per day, the alert throttle, and Marketing Settings' service-line rules |
| `gbp/` | **Google Business Profile**, read-only (v1.756.0): `constants.py` (hosts, the GET-only allowlist, the `business.manage` scope, confined here), `parse.py` (**pure** parsers), `sync.py` (03:45). Off and unconnected until Google approves API access |
| `publish/page_stats.py` | Followers, reach and views per Social Account through the **publishing connections'** read scopes (v1.756.0), 03:55. Pure parsers at the top |
| `doctype/ga4_daily_metric/`, `doctype/search_console_daily_metric/` | One day × (total \| landing page \| channel) of GA4, and × (total \| page \| query) of Search Console. Hash-named rows replaced by day; the deterministic name is `rules.record_name` |
| `doctype/business_profile_daily_metric/`, `doctype/social_page_daily_metric/` | One listing-day and one account-day, named from their keys (`GBP-{location_id}-{date}`, `SPDM-{social_account}-{date}`), so a restated day updates the same row. `metrics_read` / `reviews_read` / `followers_read` say which figures a row really holds: an Int column is never blank in the database |
| `doctype/business_profile_review/` | One Google review per row, snapshotted nightly (stars, comment, reply, first and last seen). One that a complete read no longer returns is marked *Gone From Google*, never deleted: Google does not give a deleted review back |
| `email_campaigns/rules.py` | **Pure** (v1.931.0): email campaigns' rules. Consent (Not asked, Subscribed, Unsubscribed) kept in step with the stock Unsubscribed box, one refusal refusing an address everywhere; the Newsletter's campaign life (Draft, Approved, Sending, Paused, Sent, Stopped), the Social Post approval rule and, from v1.932.0, what takes an approval back (`reapproval_reasons`: a fingerprint part that moved, or anyone the approval did not cover); the pace, the window and the automatic stop; the signed unsubscribe link. See [`docs/email-campaigns.md`](../../docs/email-campaigns.md) |
| `email_campaigns/consent.py`, `links.py`, `unsubscribe.py` | Consent read from every address field a Contact or Lead has (`custom_email`, the Contact Email table, Lead's three); an unsubscribe that sets all of them and every Email Group Member, and **never** frappe's global Email Unsubscribe; the two signed links; the two guest POST endpoints (one-click and the `/email-preferences` button) |
| `email_campaigns/audience_rules.py` | **Pure** (v1.932.0): an audience recipe as bound SQL conditions, the screening order (staff, blocked domain, supplier, disabled, refused, broken address, no mail server, role address), the campaign's UTM tag, link tagging that rebuilds only changed `<a>` tags, and the open pixel's signature |
| `email_campaigns/audiences.py`, `mx.py`, `tracking.py` | Building an audience's list from every address field and filling its Email Group to exactly that list; the hand-written DNS MX check (no new package), cached in Redis; the signed open pixel (guest GET) and the website-only link tagger |
| `email_campaigns/sending.py`, `newsletter.py` | The ten-minute job that queues a share of each Sending campaign, re-checking consent; one email per person in the shell's campaign footer with `List-Unsubscribe` headers; the Newsletter extension (`extend_doctype_class`) with Approve, Start sending, Resume sending, Stop and a test to yourself. From v1.932.0 *Start sending* and every run take the approval back (Draft, or Paused once started) when what the approver saw has changed. All read the saved document |
| `email_campaigns/headers.py` | The `make_email_body_message` hook that adds `List-Unsubscribe` and `List-Unsubscribe-Post` to a campaign email (one recipient, no Cc, no Bcc). frappe runs it for every email the site sends, so it imports only frappe and `rules` (v1.932.0) |
| `email_campaigns/newsletter_guard.py` | Closes the newsletter app's own sign-up (`subscribe`, `confirm_subscription`: refusing overrides, originals sealed in `before_request`) and refuses a POST to its unsigned `/unsubscribe` page (a `page_renderer`) (v1.932.0) |
| `doctype/marketing_email_settings/` | Single: campaign sending on or off (off), emails per hour, the sending window, the automatic stop and the advertisement notice. System Manager writes; Marketing Manager reads |
| `doctype/campaign_recipient/` | One row per email a campaign tried to send: address, Contact or Lead, Account, and Queued / Sent / Failed / Stopped. The campaign's own record of who it has tried, because frappe deletes Email Queue rows after 30 days. From v1.932.0 also the first open, the open count and an unsubscribe through that email, shown in the Campaigns panel on Contact, Lead and Account (`public/js/email_campaigns/campaign_history.js`, `recipients.history`). Read-only; System Manager and Marketing Manager read |
| `doctype/campaign_audience/` | (v1.932.0) A saved recipe of who a campaign is for: Account types, business size, relationship (maintenance contract, finished Project, open Opportunity), Leads. *Check list* and *Fill Email Group* buttons; the audience owns one Email Group, filled again when a campaign sending to it starts. Newsletter Manager writes, Marketing Manager reads |

## The Marketing Performance page (v1.756.0)

The operations manager, 2026-10-29: Google Analytics 4 and Search Console merged into one marketing view, with inbound calls,
Google Business Profile, ad spend and social page stats beside them, on one page that replaces the GA4
Dashboard and the Marketing Dashboard widgets.

- **Nothing calls Google on a page load.** The page reads the daily tables; `web_sync.py` fills them at
  03:40 and the backfill fills the history. `api/analytics.get_ga4_data` / `get_gsc_data` stay only for the
  nightly 30-day `Marketing Web Snapshot`, which the KPI dashboards still read.
- **Inquiries are Opportunities**, sourced from `custom_lead_source`, plus first-time callers. Sapphire works
  in Opportunities (12 Leads against 108 Opportunities in the 180 days to 2026-10-29).
- **Calls** come from ERPNext's `Call Log` (Triton writes it): incoming per day by `creation`, because Triton
  writes `start_time` in UTC; first-time callers by the last ten digits of `from`; and a call *became an
  Opportunity* when one for its Customer or Contact (its Dynamic Links) was created within 30 days after it.
- **Roles** (`rules.views_for`): the page and its counts for the three marketing roles plus Sales Manager;
  money for System Manager, Sales Manager and Marketing Manager (never Marketing Team, the Social Post
  Performance precedent); the callers themselves for System Manager and Sales Manager. The new daily
  doctypes carry DocPerms for System Manager and Sales Manager only, like Ad Daily Metric: the marketing
  roles' DocPerms stay the publishing surface (`tests/test_marketing_approval.py`).
- **Ad spend and ROAS** read Ad Daily Metric and the Ad Spend ROAS report, so they stay empty, and say "not
  set up yet", until a platform is connected. The operations manager, 2026-10-29: "We haven't built out our marketing efforts
  yet", so every empty source reads as not set up, never as broken.
- **History is kept forever** (the operations manager, 2026-10-29: "let's make sure we are keeping a history"). No metric table
  is pruned; only Marketing Raw Payload keeps its retention. Each source is backfilled once, by itself, as
  far back as its API allows, and whatever a source cannot give back later (follower totals, the rating,
  each review) is snapshotted nightly from the day it is connected. The table of how far back each goes is
  in [the runbook](../../docs/marketing-connectors-runbook.md).

## Publishing (Phase 2)

Publishing is the first code in this module that writes to the outside world, arriving in a
module whose guarantee so far was "read-only". Three rules keep that guarantee true for
spend, and the first two are enforced by `tests/test_marketing_publishing.py`:

1. **Two switches, and approval on top.** An approved post may go out to a network only when
   `enabled` *and* that network's publishing switch are on (`publish/gate.py`). The ad
   switches play no part, so turning on Meta reporting does not bring Facebook publishing
   one checkbox closer. The gate is asked at send time, so switching a network off stops even
   posts already approved and scheduled. It never replaces approval (decision 9).
2. **No spend-capable scope, anywhere.** `core/constants.SPEND_CAPABLE_SCOPES` lists the OAuth
   scopes that can create, change or fund advertising. The build fails if one appears in any
   string in `marketing/`. The one a publisher would reach for is Meta's `pages_manage_ads`,
   which lets a post be **boosted** into paid spend. Google Ads' only scope is full access,
   and it stays confined to `core/constants.py`.
3. **Never the ad connectors' transport.** `core/client.py` refuses every Meta and LinkedIn
   POST by design and does not grow a write. Publishing has its own, `publish/client.py`,
   whose allowlist holds only the identity reads the Connect flow needs until the publishers
   (TASK-2026-01483 to 01485) add their writes. It never lists an ad endpoint, and each
   transport refuses the other's paths.

### Roles and approval

Since v1.514.0 (TASK-2026-01486), decided by the operations manager on 2026-09-22:

| Role | Can | Role profile |
|---|---|---|
| **Marketing Team** | Draft and edit posts, upload media, submit for approval, send back, cancel; read accounts, jobs and metrics. **Nothing outside this module**: no customers, invoices or financials | `Marketing` (it alone: what a marketing hire gets) |
| **Marketing Manager** | The same, plus **approve**, and resolve an Unconfirmed or Failed job | `Marketing Approvers` (a single-role add-on, like the PO profiles) |
| System Manager | Everything, including the credentials and switches, which neither marketing role can see. **Cannot approve** without Marketing Manager | n/a |

Approval is never by the post's author or its last editor, and only from a signed-in browser: an
API key, an OAuth token, a background job or the console is refused whatever roles it holds.
Triton's service account holds Marketing Manager, and this is what keeps it from approving. A
post edited after the approver opened it is refused too, so what is approved is what was reviewed.
Stopping is never gated like that: anyone who may edit a post may cancel it.

The Marketing department's dashboard gate (`api/kpi.py`, `DEPARTMENT_ROLES`) already names
Marketing Manager; the approver is the same role. A Campaign link on a post needs read access to
ERPNext's Campaign, which neither marketing role has: granting it would take a Custom DocPerm,
and that replaces Campaign's standard permissions wholesale.

### The /marketing app

Since v1.515.0 (TASK-2026-01487). A chrome-free page at `/marketing` for the calendar (month and
week, drag to reschedule), the composer (per-network preview and live checks), the media library
(with upload), the approval queue and each post's results. It is gated to the three roles above;
the endpoints are `publish/spa.py` and the front end is
[`public/js/marketing/`](../public/js/marketing/README.md), which documents its rules, what
enforces them, and what the bundle costs.

The publishing **connections** (v1.508.0) are separate from the ad ones: their own Connect,
their own fields (`meta_publishing_*`, `linkedin_publishing_*`, `youtube_publishing_*`, a
prefix set disjoint from the ads one) and their own token. Setup, lifetimes and troubleshooting
are in [the connectors runbook](../../docs/marketing-connectors-runbook.md#publishing-connections-phase-2).

## There is deliberately no `module_def/` here

Several older modules carry a `module_def/<name>.json`. **It does nothing**, and this one
does not have it. `module_def` is not in Frappe's `IMPORTABLE_DOCTYPES`, so the file is never
imported — and it would in any case have to be discovered by walking the very module folder
that the failure it appears to guard against is skipping.

On migrate, a `Module Def` row appears only as a side effect of `DocType.on_update` →
`make_module_and_roles`: it is a **consequence** of the DocType import, never a precondition
for it. What actually makes a new module install on an existing site is
[`setup/module_map.py`](../setup/module_map.py) on `before_migrate`, which rebuilds the
app → modules map that `sync_for()` iterates. That is already in place and covers this
module; see [`tests/test_module_installability.py`](../tests/test_module_installability.py),
which asserts it and which this module is automatically covered by.

## Why the names look like that

`Ad Daily Metric` is named `format:ADM-{campaign}-{metric_date}`, and `Ad Campaign` and
`Ad Account` are similarly derived from their natural keys. That is load-bearing rather than
cosmetic.

Platforms **revise spend and conversion figures for days that have already closed**, so a
correct connector re-pulls a trailing window on every run rather than only fetching
yesterday. With a hash or a serial name, that window would deposit a fresh set of rows every
night and every spend total downstream would drift upward for as long as nobody checked. A
deterministic name makes the re-pull an upsert against the primary key.

The key fields are therefore `set_only_once`: changing one would orphan every row already
filed under the old name.

Use `ad_daily_metric.upsert()` rather than a bare `insert()`. It is written as "update if
present" because restating is the normal path, not the exceptional one — and it catches
**both** `DuplicateEntryError` and `UniqueValidationError`, because Frappe raises the first
for a primary-key clash and the second for a non-primary unique index, and code that catches
only one of them treats "no exception" as "inserted cleanly" and quietly stops de-duplicating.

## The Single-defaults trap, and the two defences against it

**A `default` on a new field of a Single never reaches the row that already exists.** A
Single stores one row per field in `tabSingles`; `bench migrate` adds no row for a newly
declared field and `load_from_db` applies no defaults — they fire in `new_doc()`, on a fresh
install and never again.

Chat Settings hit this in v1.277.3 and its settings page became **unsaveable**: `validate`
refused the zeros the row had never been given, so opening the page and pressing Save
returned fifteen errors about fields nobody had touched. That Single no longer exists — it
went with the chat module in v1.426.0 — but the trap is a property of how Frappe stores a
Single, not of that feature, and this module is still standing in front of it. Note the
shape — saving a Single deletes and re-inserts every field row, so a page people use
self-heals on the next save. The ones that bite are the settings for **dormant** features,
where the first save is the one you need and the one that fails. This module is dormant by
design.

So two things ship together:

1. [`patches/backfill_marketing_settings_defaults.py`](../patches/backfill_marketing_settings_defaults.py)
   fills the missing rows. In `patches.txt` **and** on `after_migrate`, so a site whose Patch
   Log already carries the entry still gets it.
2. `MarketingSettings.validate` **coerces** a missing or non-positive dial back to its
   declared default instead of raising, so the page repairs itself and cannot brick.

Coercion applies **only to the positive-integer dials**, never to the `Check` fields. A dial
of `0` is meaningless — zero retries, zero-second timeout. A checkbox of `0` is somebody
deliberately switching a connector off, and restoring that to `1` would turn a platform back
on behind their back.

## What must never be written here

`Marketing Sync Log` and `Marketing Raw Payload` are readable by **Sales Manager**. No token,
no secret, no `Authorization` header may reach either — not in `error_message`, not in
`endpoint`, not in the archived body. This app has published private key material to a log
before, by letting a background job re-raise with frame locals intact.

## Registered in `hooks.py`

| Hook | Entry | Why |
|---|---|---|
| `after_migrate` | `backfill_marketing_settings_defaults` | Backstop for the Single-defaults trap above |
| `scheduler_events.cron` `"25 3 * * *"` | `core.tasks.nightly_ad_spend_sync` | The nightly pull (a thin shim; the work runs on `long`) |
| `scheduler_events.cron` `"35 3 * * *"` | `publish.tasks.maintain_publishing_tokens` | Daily upkeep of the publishing tokens, one rule per connection (v1.508.0) |
| `scheduler_events.cron` `"2-59/5 * * * *"` | `publish.sweeper.sweep_publish_jobs` | The outbox sweep, the timer for scheduled posts (v1.509.0). Returns at once while the module is off |
| `scheduler_events.cron` `"50 3 * * *"` | `publish.metrics_sync.nightly_social_metrics` | The engagement pull-back (v1.516.0): master switch, *Connected* only, something to read, then one job on `long` |
| `scheduler_events.cron` `"40 3 * * *"` | `performance.web_sync.nightly_web_sync` | GA4 + Search Console by day (v1.756.0); not gated by Marketing Settings; resumes a dropped backfill |
| `scheduler_events.cron` `"45 3 * * *"` | `gbp.sync.nightly_business_profile_sync` | Google Business Profile (v1.756.0): master switch AND `google_business_profile_enabled` |
| `scheduler_events.cron` `"55 3 * * *"` | `publish.page_stats.nightly_social_page_stats` | Social page stats (v1.756.0): master switch AND `social_page_stats_enabled` |
| `scheduler_events.daily` | `core.tasks.daily_prune` | Raw payloads past retention, and nothing else: every metric table and Ad Click is kept forever (v1.756.0) |

Credentials live on **Marketing Connections**, not on Marketing Settings: Settings is readable
by Sales Manager, and the rule above ("no secret on anything beyond System Manager") holds for
it too. The connectors are built against recorded-shape fixtures because API access is still
pending (Phase 0); replace fixture entries with real, redacted captures once a platform is
connected.

## Not here on purpose

- **Who made a Contact or Lead match a campaign audience.** A campaign's approval keeps the people it
  covered, and anyone who would now receive it beyond them takes the approval back (v1.932.0): a refill
  that picks up a CRM edit, a hand fill, someone added to a group. The re-approval names who joined, so
  the person approving again approves that list and the timeline says who did. What it does not judge
  is who edited the Contact, Lead, Account, contract, Project or Opportunity that brought someone in:
  many records feed a recipe and saves cascade (a Customer save re-saves its primary Contact), so a rule
  keyed on their last editor would refuse approvals for edits nobody made to the campaign. See
  "Re-approval" in [`docs/email-campaigns.md`](../../docs/email-campaigns.md).

- **`Marketing Spend` stays in `kpi_dashboards`.** It is retained for *offline* spend — trade
  shows, print, sponsorship — and is not superseded by `Ad Daily Metric`. Both roll into one
  report. It also remains the fallback if LinkedIn's Marketing Developer Platform access
  never clears.
- **Currency conversion.** Spend is stored exactly as the platform reports it, in the
  account's own currency. A rate applied at ingest cannot be corrected afterwards, and the
  reporting layer is where a rate belongs.
- **`utm_source` / `utm_medium` / `utm_campaign`.** Never write erpnext's own fields — the
  first is reserved for stray-Contact suppression and the other two are Links that would
  spawn junk taxonomy. Raw values live in the `custom_utm_*` Data fields, and
  `crm_enhancements.attribution._fill_blanks` is their single writer.
