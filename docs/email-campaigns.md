# Email campaigns

Marketing email from ERPNext, on the newsletter app's **Newsletter**, with consent, one-click
unsubscribe, paced sending and a second person's approval. Option M1 of
[`email-templates-plan.md`](email-templates-plan.md), part 1 (v1.923.0), with audience (a): people
the company already does business with, opt-out. Picked by the operations manager on 2026-12-15.

**Nothing sends until three things are true:** Marketing Email Settings has *Send campaigns* on
(it ships off), a Marketing Manager who did not write the campaign has approved it, and someone
has pressed *Start sending*. No email of any kind has been sent while building this.

Code: [`marketing/email_campaigns/`](../erpnext_enhancements/marketing/email_campaigns/).
Tests: `tests/test_email_campaigns.py` (bench-free, its own CI step) and the campaign footer test
in `tests/test_email_design.py`.

## What part 1 adds, and what part 2 will

| Part 1 (this) | Part 2 (next) |
|---|---|
| A "Marketing emails" consent field on Contact and Lead, with its date, source and IP | Campaign Audience: saved recipes that fill an Email Group (Account type, maintenance contract, recent Project, open Opportunity...) |
| One-click unsubscribe (`List-Unsubscribe`, RFC 8058) and a footer link to `/email-preferences` | A list check before the first send: syntax, the domain's mail servers, role addresses, duplicates |
| One email per person, with merge fields, in the shell's campaign footer | A per-recipient log, and a Campaigns panel on the Contact and the Account |
| A paced send: a set number an hour, inside a window, stopping itself on refusals | Opens through a signed pixel, shown as an indicator |
| Approve, Start sending, Stop, and a test to yourself on the Newsletter form | Clicks per campaign through Tracked Link |
| Marketing Email Settings | |

Until part 2, the audience is whatever Email Groups the Newsletter names, filled by hand or with
the Email Group's own *Import from*. Note that *Import from* reads `email_id` only, and most
customer Contacts keep their address in `custom_email`.

The Newsletter's own link tagging still runs: links to the company's own site get
`utm_source=Newsletter`, `utm_medium=email` and the Newsletter's *Campaign*, so GA4 and the
Marketing Performance page see visits from the email.

## How a campaign goes out

1. **Write it** as a Newsletter: subject, content (Rich Text, Markdown or HTML), From
   (*Sender Email*), *Reply-To*, *Pillar* and the Email Groups. Merge fields work in the subject and
   the content: `{{ first_name }}`, `{{ last_name }}`, `{{ full_name }}`, `{{ account_name }}`,
   `{{ email }}`. Write `{{ first_name or "there" }}` for a person with no first name on file. The
   shell's components work too (`{{ ee_button(url, "BOOK A VISIT") }}` and the rest).
2. **Send a test to me** (*Preview*). It goes to the address of the person pressing it, and to
   nobody else, at once, with "[Test]" in front of the subject. It is not part of the campaign and
   works while sending is switched off.
3. **Approve.** A Marketing Manager presses *Approve*. The rule is the Social Post rule
   (`marketing/publish/workflow.py`): from a signed-in browser (never an API key, token or job),
   never the author, never the person who made the latest change, and only for the version they
   opened. The approval records who, when and a fingerprint of everything reviewed: subject,
   content, sender, Reply-To, pillar, Email Groups and attachments. **Any later change to those
   takes the approval back** and the campaign returns to Draft.
4. **Start sending** (*Send*). Allowed only for an approved, unchanged campaign while *Send
   campaigns* is on. It counts who can receive it and marks the campaign *Sending*. It queues
   nothing itself. *Schedule sending* works too: the campaign starts at the first hourly check after
   that time, once approved.
5. **The ten-minute job** (`sending.queue_due_batches`) queues a sixth of *Emails per hour* each run,
   inside the sending window, across every campaign that is sending, oldest approval first. Each run
   works out who is still to get it from the database: the Email Groups' members, less anyone
   already queued, less anyone a Contact or Lead says no for. **Consent is checked at send time**, so
   a person who unsubscribes after the campaign starts is skipped. Because nothing waits in a
   background queue, a deploy (which empties Redis) loses no part of a send.
6. **Sent** when nobody is left to queue and nothing queued is still waiting.
7. **Stop sending** at any time. It asks why, deletes every queued email not yet sent, and marks the
   campaign *Stopped* for good. The job also stops a campaign by itself when the mail server refuses
   more than the settings' share of its emails, judged after the first *n*. A stopped campaign stays
   as a record of what went out; to send again, duplicate it (a copy starts as a Draft).

The status, approval and stop fields change only through these actions. While a campaign is
sending, sent or stopped, its content, sender and audience cannot be edited.

## One email per person

Each email is rendered for its one recipient and wrapped in the shell (`email_style.wrap`) with the
campaign's pillar, the tagline and the **campaign footer**: the advertisement notice, the postal
address, and an Unsubscribe link in place of "Automated notification". Merge values are escaped in
the content and plain in the subject. If the wrapped email lacks its unsubscribe link, it is not
queued at all.

It is queued with frappe's own unsubscribe footer off (`add_unsubscribe_link=0`), referencing the
Newsletter, one recipient per Email Queue row, and carries two headers:

```
List-Unsubscribe: <https://.../api/method/...unsubscribe.one_click?email=...&campaign=...&sig=...>
List-Unsubscribe-Post: List-Unsubscribe=One-Click
```

Gmail, Yahoo and Apple Mail show their own Unsubscribe button for these, which Gmail and Yahoo
require of bulk senders.

## Consent

Every Contact and Lead has **Marketing emails**: *Not asked*, *Subscribed* or *Unsubscribed*, with
*changed on*, *changed by* (Staff edit, Unsubscribed box, Unsubscribe page, One-click unsubscribe)
and, for the person's own unsubscribe, the IP address. Audience (a) is opt-out: *Not asked* gets
campaigns until the person says no.

- **It is kept in step with the stock Unsubscribed box**, which ERPNext's own Email Campaign reads.
  Changing the field sets the box; ticking the box sets Unsubscribed; unticking it goes back to Not
  asked (never to Subscribed). When the two disagree, the refusal wins.
- **An address is one person.** If any Contact or Lead holding the address says Unsubscribed, no
  campaign goes to it, whichever record the Email Group came from. Every address field counts:
  Contact `email_id`, `custom_email`, `custom_secondary_email_address` and the Contact Email table;
  Lead `email_id`, `custom_contact_email` and `custom_account_email`.
- **An unsubscribe sets all of them**, plus every Email Group Member for the address, and adds a line
  to each record's timeline.
- **It never writes frappe's global Email Unsubscribe.** That row stops every email frappe sends to
  the address, so it would also stop contracts, sign-off requests, payment links and visit notices.
  A campaign unsubscribe is about campaigns.
- **The advertisement line** ("This email is an advertisement...", set in the settings) goes to
  everyone except people marked *Subscribed*, as CAN-SPAM asks.

## The unsubscribe links

Both links carry the address, the campaign and an HMAC-SHA256 signature under the site's secret,
mixed with a purpose string so no other signature in frappe passes. They do not expire: CAN-SPAM
asks for at least 30 days, and an old link that still works costs nothing.

- **One-click** (`unsubscribe.one_click`, guest, POST only): the mail provider POSTs to it from its
  own servers. It unsubscribes at once. Rate limit 600 an hour per IP, generous on purpose: every
  Gmail user's unsubscribe arrives from Google's servers.
- **The footer link** opens `/email-preferences`, which changes nothing on opening, because mail
  filters open every link in a message to scan it. Its one button POSTs to `unsubscribe.confirm`
  (guest, POST only, 30 an hour per IP).

An altered or unsigned link writes nothing and says nothing about the address.

## Marketing Email Settings

| Field | Default | Range |
|---|---|---|
| Send campaigns | off | |
| Emails per hour | 200 | 1 to 2000 |
| Send from / until (hour, site time) | 8 / 18 | 0 to 23 / 1 to 24 |
| Stop above this share of refused emails | 5% | 1 to 50 |
| Judge after this many emails | 50 | 10 to 10000 |
| Advertisement notice | the line above | required |

System Manager writes it; Marketing Manager reads it. Nothing in the app writes a single value to
it, so a page that was never saved still sends at the declared pace. At the default rate, about
1,500 contacts take a little under eight hours, inside one working day.

## Before the first real campaign (the operations manager's steps)

None of these is done by this change.

1. **Roles.** Give *Newsletter Manager* to whoever writes campaigns, and to each approver (an
   approver needs to read the Newsletter). Give *Marketing Manager* to the approvers. Users with a
   Role Profile get roles only through a profile (see the Marketing and Marketing Approvers
   profiles), so this is a profile change.
2. **A From address for campaigns** with its own Email Account in ERPNext, through the same relay,
   and a monitored team mailbox for *Reply-To*. Bounces come back to the From mailbox, not to
   ERPNext.
3. **Check the postal address** in the shell's footer (`templates/emails/_shell.html`).
4. **Google Postmaster Tools** for the domain, to watch the spam rate (keep it under 0.1%).
5. **Fill an Email Group** with the first, small audience.
6. **Turn on** *Send campaigns* in Marketing Email Settings.
7. **Approve and start** each campaign. Each real send needs the operations manager's explicit OK.

## Checks still open

- Not run on a bench, and no email of any kind has been sent: the header hook, the queue rows and
  the `/email-preferences` page are covered by the bench-free suite only. The first check on TEST
  is a test to yourself, read in Gmail with *Show original* for the two headers.
- Gmail and Yahoo honour one-click only for authenticated mail (SPF and DKIM aligned with the From
  domain). That is the relay's and DNS's job, unchanged here.

## Traps worth knowing

- **`frm.call` posts the whole form.** frappe builds the controller from what the browser sent
  (`run_doc_method` with `docs`), so a method that trusted `self` would approve or send whatever the
  request carried. Every campaign action reloads the saved Newsletter first, and the form script
  calls by name (`dt`, `dn`). The status read is a module function, because `run_doc_method` also
  sends the document back and the form would take that copy in on every refresh.
- **frappe's `email_headers` cannot set `List-Unsubscribe`**: `EMail.add_headers` puts `X-` in front
  of every name. The headers are added by a `make_email_body_message` hook, only on an email the
  campaign flagged for exactly one recipient, and written through a header value Python's SMTP
  policy never folds or encodes (an encoded `List-Unsubscribe` is one no provider can read).
- **The Newsletter is extended, not overridden** (`extend_doctype_class`), so this app never
  imports the newsletter app and a site without it never loads the extension. Its Custom Fields are
  in `fixtures/custom_field_newsletter.json` for the same reason.
- **The Newsletter's own buttons still exist underneath.** The form script removes *Send a test
  email* and *Send now* and adds its own; the server methods behind both are replaced as well, so
  calling them directly gets the campaign rules too.
