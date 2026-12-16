# Email campaigns

Marketing email from ERPNext, on the newsletter app's **Newsletter**, with consent, one-click
unsubscribe, paced sending and a second person's approval. Option M1 of
[`email-templates-plan.md`](email-templates-plan.md), parts 1 (v1.931.0) and 2 (v1.932.0), with
audience (a): people the company already does business with, opt-out. Picked by the operations
manager on 2026-12-15.

**Nothing sends until three things are true:** Marketing Email Settings has *Send campaigns* on
(it ships off), a Marketing Manager who did not write the campaign has approved it, and someone
has pressed *Start sending*. No email of any kind has been sent while building this.

Code: [`marketing/email_campaigns/`](../erpnext_enhancements/marketing/email_campaigns/).
Tests: `tests/test_email_campaigns.py` (bench-free) and the campaign footer test in
`tests/test_email_design.py`. CI runs the suite in its own pytest step at the end of
`unit-tests-2` in `.github/workflows/ci-suites.yml`.

## What the two parts add

| Part 1 (v1.931.0) | Part 2 (v1.932.0) |
|---|---|
| A "Marketing emails" consent field on Contact and Lead, with its date, source and IP | Campaign Audience: saved recipes that fill an Email Group (Account type, business size, maintenance contract, finished Project, open Opportunity, Leads) |
| One-click unsubscribe (`List-Unsubscribe`, RFC 8058) and a footer link to `/email-preferences` | A list check on every fill: staff, blocked domains, suppliers, disabled Contacts, refusals, broken addresses, domains with no mail server, role addresses |
| One email per person, with merge fields, in the shell's campaign footer | A Campaigns panel on the Contact, Lead and Account, from the log |
| A paced send: a set number an hour, inside a window, stopping itself on refusals | Opens through a signed pixel, shown as an indicator |
| Approve, Start sending, Stop, and a test to yourself on the Newsletter form | Clicks per campaign through Tracked Link |
| Marketing Email Settings | |
| Campaign Recipient: one row per email, the campaign's record of who it has tried | The row also records the first open, the open count and an unsubscribe through that email |

A campaign still sends to Email Groups. An audience owns one Email Group and fills it; a group can
also be filled by hand or with its own *Import from*, which reads `email_id` only and so misses most
customer Contacts (they keep their address in `custom_email`).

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
   never the author, never the person who made the latest change, never the person who created or
   last saved one of its audiences, never anyone who added or changed people in one of its Email
   Groups (a fill stamps whoever pressed it on each person it adds), and only for the version they
   opened. The approval records who, when, **the people it would go to at that moment** (*Approved
   for*, one address to a line) and a fingerprint of everything reviewed: subject, content, sender,
   Reply-To, pillar, UTM Campaign, Email Groups and attachments; the recipe of every audience that
   fills one of its groups; and the email as it would be put together, for a placeholder person,
   with the sending Email Account's sender settings and footer. **Any later change the approver did
   not see takes the approval back** (see [Re-approval](#re-approval)). The confirm box says how many
   people the approval covers, and a campaign that nobody on its groups can receive yet cannot be
   approved: fill its audience first (*Fill Email Group* on the audience), so the approver sees the
   list it will go to. Who created a campaign cannot be changed by a save, because it decides who
   may approve it.
4. **Start sending** (*Send*). Allowed only for an approved, unchanged campaign while *Send
   campaigns* is on. It locks the campaign, reads it again and checks it as stored, so an edit saved
   a moment earlier is what it judges. It fills the audiences' groups again from their recipes, then
   compares who would now receive it with who the approval covered. Anyone new takes the approval
   back, and the campaign waits as a Draft for a fresh approval instead of starting. Otherwise it
   counts who can receive it and marks the campaign *Sending*. It queues nothing itself. **There is
   no scheduled send**: the newsletter app's *Schedule sending* is removed from the form and refused
   on save, and its hourly run clears any schedule it finds. A campaign starts only when someone
   presses *Start sending*.
5. **The ten-minute job** (`sending.queue_due_batches`) queues a sixth of *Emails per hour* each run,
   inside the sending window, across every campaign that is sending, oldest approval first. Each run
   works out who is still to get it from the database: the Email Groups' members, less anyone the
   campaign has already tried (its Campaign Recipient rows), less anyone a Contact or Lead says no
   for. **Consent is checked at send time**, so a person who unsubscribes after the campaign starts
   is skipped. Because nothing waits in a background queue, a deploy (which empties Redis) loses no
   part of a send. Before it queues anything, each run checks the approval again, and a campaign
   whose approval no longer holds is **Paused**: it queues nothing until a Marketing Manager
   approves it again and someone presses *Resume sending*.
6. **Sent** when nobody is left to queue and nothing queued is still waiting.
7. **Stop sending** at any time while it is sending or paused. It asks why, deletes every queued
   email not yet sent, and marks the campaign *Stopped* for good. The job also stops a campaign by
   itself when the mail server refuses more than the settings' share of its emails, judged after the
   first *n*, or when its Email Account starts copying every email to an "Always BCC" address. A
   stopped campaign stays as a record of what went out; to send again, duplicate it (a copy starts
   as a Draft).

The status, approval and stop fields change only through these actions. Once a campaign has
started sending (Sending, Paused, approved again to resume, Sent or Stopped), its content, sender
and audience cannot be edited.

## Re-approval

An approval holds only for what the approver saw. **After a campaign is approved, any change they did
not see takes the approval back**, and the campaign needs a fresh approval before it can start or
carry on. Nothing goes out in between. The person who approves again follows the same rule as the
first approval, so whoever made the change cannot approve it.

What takes an approval back:

| What changed | How it is found |
|---|---|
| The campaign itself: subject, content, sender, Reply-To, pillar, UTM Campaign, Email Groups or attachments | The approval fingerprint's `content` part, on every save, at *Start sending* and on every run. Once a campaign has started, these cannot be edited at all |
| An audience recipe: one that fills one of its groups is edited, added or deleted | The fingerprint's `audiences` part, at *Start sending* and on every run |
| How its email is put together: the email design (`_shell.html`), the advertisement notice in Marketing Email Settings, which Email Account sends it, that account's sender name and address settings, Reply-To addresses or footer, the footer address and standard-footer defaults, and any other Newsletter field the content prints through `{{ doc.<field> }}` | The fingerprint's `render` part: a sample email for a placeholder person, hashed with the account's sender settings (`sending.render_fingerprint`), at *Start sending* and on every run |
| **Anyone the approval did not cover who would now receive it** | `rules.joined_since_approval` against *Approved for*, at *Start sending* (after the refill) and on every run. It covers a refill that picks up a CRM edit (a new Lead, a changed Contact address, a new maintenance contract), a hand *Fill Email Group*, an *Import from*, someone added to a group by hand or by a sign-up form, a member's address edited, and someone who refused and has since agreed |
| The approver adds or changes people in one of its groups, or saves one of its audiences | `sending.approver_conflicts`, at *Start sending* and on every run. Someone else must approve it |

People leaving never take an approval back: a removal, an unsubscribe or a refusal only shrinks the
list. Neither does a deploy (the logo's cache token is left out of the sample), a change to the
unsubscribe signing secret, or an update to frappe's own email wrapper. **The schedule cannot change**,
because a scheduled send is refused outright. The pace and window in Marketing Email Settings are not
part of an approval: they are the site's delivery policy and change only when, not what or to whom.

What happens then:

- **Not started yet** (Approved): the campaign goes back to **Draft**. At *Start sending* the timeline
  note says it was not started and why, with the refill's counts ("Refilled from its audiences: *n*
  added and *m* removed since their last fill").
- **Sending**: the run queues nothing and marks it **Paused**, with a timeline note saying why. Emails
  already queued go out; the rest wait.
- **Paused, approved again**: the campaign is *Approved* with its sending record kept. *Resume sending*
  carries on with the people still to get it, without filling the groups again, and nobody already
  tried is tried twice. A change before the resume pauses it again.

What the person approving again sees: the form's intro line gives the status and the reason ("Its last
approval was taken back: …", or "Paused, and its approval taken back: …" with the sent and failed
counts and how many people are still to get it), and the *Why it needs approving again* field holds
the same reason. When new people are the reason, it names them, up to ten addresses and "and *n*
more". The intro also says how many people an approval covers now, and the confirm box repeats it.
*Approve* is refused if who it would go to changes while they read (the form sends back the
fingerprint and list it was drawn with), so they approve the list they saw. The timeline note records
it: "Approved again by …, for the *n* people still to get it."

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

## The recipient log

Every email the campaign tries to send gets a **Campaign Recipient** row first: the address, the
Contact or Lead and the Account it belongs to, and what became of it. Queued, then Sent or Failed as
its Email Queue row finishes (the ten-minute job moves them on). Failed at once when ERPNext would not
queue it, and Stopped when a stop deleted it unsent. The form's status line counts these rows.

The row is the campaign's memory of who it has tried, and an address with a row is never tried again.
The Email Queue cannot be that memory:

- frappe deletes Email Queue rows after 30 days, so a campaign that read "who is left" from the queue
  would send to everyone again once they were cleared (say, after sending was off for a month);
- frappe queues nothing at all for some addresses (one on its global unsubscribe list, one ending in
  `.invalid`, one it cannot read), and such an address would stay "to do" for ever and keep the
  campaign from finishing.

The rows are read-only. System Manager can list and export them; Marketing Manager can list them.

From v1.932.0 each row also holds *Opened on* and *Open count* (from the pixel, see below) and
*Unsubscribed on*, when the person unsubscribed through that email's link. The Contact, Lead and
Account forms show their rows in a **Campaigns** panel: a Contact's or Lead's rows are the ones
naming it and the ones sent to any address it holds, so an email that went to the address before the
record existed shows too; an Account's are the rows naming it. The panel shows only to someone who
can read the Campaign Recipient log (System Manager, Marketing Manager) as well as the record, because
its rows name every campaign's subject and recipient. The panel replaces the Communication per email frappe would otherwise put on each
timeline.

## Audiences

A **Campaign Audience** is a saved recipe of who a campaign is for. It fills its own Email Group
(named after the audience; an existing group of that name is never taken over), and a campaign picks
it by that group. An audience fills only that group. Its Email Group field is written by its first
fill and by nothing else: a save that sets, changes or clears it is refused (frappe lets an API update
or a Data Import write a read-only field, and a group of the audience's own name may be someone
else's), and a fill refuses any group but its own, because a fill deletes every member the recipe
does not find and would empty, say, a website sign-up list. The group is filled again when someone presses *Start sending* (campaigns are never
scheduled), so the campaign goes to the people the recipe finds that day. The refill runs under the
campaign's row lock, after the approval check; if it fails, *Start sending* shows the error and the
campaign does not start. Consent is checked again for each address as it is queued either way.
**The approval covers each audience's recipe and the people it finds.** The fingerprint a Marketing
Manager approves holds the recipe of every audience that fills one of the campaign's Email Groups
(`audiences.reviewed`), and the approval keeps the list of people the campaign would go to at that
moment (*Approved for*). Change a recipe, or add or delete such an audience, and the approval is taken
back. So is anyone joining the list after it: the refill at *Start sending* finding someone new
because a Contact, Lead, Account, contract, Project or Opportunity changed, a hand fill, an import,
someone added by hand or by a sign-up form, an edited member address. Each run sends only to people
the approval covered (`sending.outstanding`, through the Newsletter's own `get_recipients`, compared
with *Approved for*), with consent checked for them as for everyone, and pauses the campaign before
it queues anything for someone it did not cover. See [Re-approval](#re-approval). *Start sending* and
every run also ask the approval rule's audience and Email Group half again of the person who approved
(`sending.approver_conflicts`): a campaign whose approver has since added or changed people in one of
its groups, or saved one of its audiences, goes back to Draft (at the start) or is paused (while
sending) for someone else to approve. Edit an audience that an approved campaign uses only when that
campaign should go back for approval. *Approve* checks the recipes and the list as the form was given
them when it was drawn: the form sends that fingerprint back, and an audience saved or a person added
while the approver was reading (neither touches the Newsletter, so the Newsletter's own version cannot
show it) refuses the approval until the form is reloaded. The Draft line names the audiences whose
recipes the approval covers and how many people it would cover. The person who created an audience, or saved it last,
cannot approve a campaign that sends to it, as they cannot approve one they wrote: the recipe
decides who receives it, and a Newsletter Manager may edit one. *Check list* and *Fill Email Group*
record their counts without changing who saved it last, so pressing them to see an audience's size
does not count; *Fill Email Group* does put the person who pressed it on everyone it adds, and that
person cannot approve a campaign that sends to the group. The refill at *Start sending* puts the
audience's creator and last editor on the people it adds instead: the approved recipe chose them, and
the approver, who usually presses *Start sending*, would otherwise pause their own campaign at its
first run. (Anyone the refill adds that the approval did not cover still takes it back, as above.) Only members who would receive the campaign count, so marking someone unsubscribed by hand is not
a change. A save cannot change who added a member (`audiences.keep_member_owner`, on every Email Group
Member) or who created an audience: frappe writes `owner` from the request on an update, and a
row handed to a colleague and saved once more by someone else would name neither of the people who
decided it. *Fill Email Group* is refused while a campaign is sending to the group: anyone new it
found would pause the campaign at its next run, and a fill by that campaign's approver would send it
to someone else to approve (*Check list* still answers). A paused campaign's groups can be filled, so
the list is current before it is approved again. **An Email Group that a campaign not yet
finished sends to, or that an audience fills, cannot be renamed or merged** (`audiences.keep_campaign_groups`,
`before_rename` on Email Group): frappe moves every member of a merged group into the other with no
validate and keeps who added each, so a sign-up list merged into a sending campaign's group would go
out with its next run unseen, and a renamed audience group can no longer be filled. **An audience is
not deleted while a campaign that has not finished sending sends to its group** (Draft, Approved,
Sending or Paused): the group and the people in it would
stay, with the recipe and its editors gone from the approval. Remove the group from the campaign
first, or delete the audience once the campaign is sent or stopped. Newsletter Manager and System Manager
make and fill audiences; Marketing Manager can read them. A recipe that can find nobody (no Account
type ticked, neither Accounts nor Leads included) is refused when it is saved.

| Choice | What it does |
|---|---|
| Include Account contacts | Contacts linked to an Account (Customer) that is not disabled |
| Relationship | Any Account, an active maintenance contract, a finished Project (Completed, Invoiced or Paid), either of those, or an open Opportunity (not Lost or Closed Won, nor ERPNext's own Converted or Closed, which its Quotation flow can still write) |
| Project finished within (years) | 0 = any time, up to 100. A number counts only Projects with an end date (actual, else expected). On 2026-12-15, 100 of 581 finished Projects had one, so a number leaves most out |
| Business size | Any (including never assessed), Small or larger, Medium or larger, Large. On 2026-12-15, 1,280 of 1,840 Accounts had no size, so any choice but Any leaves most out |
| Account types | Commercial, Residential, Partnership; for Leads too, by their account type. All three ticked also takes in records with no type. On 2026-12-15, 209 of 226 Leads had no type, so unticking any type leaves most Leads out |
| Include Leads | Open Leads (not Converted, Lost Quotation or Do Not Contact), or all but Do Not Contact |
| Leave out role addresses | accounts@, billing@, info@ and the like (on by default) |

Addresses come from every field that holds one: Contact `email_id`, `custom_email`,
`custom_secondary_email_address` and the Contact Email table; Lead `email_id`,
`custom_contact_email` and `custom_account_email`. The Email Group's own *Import from* reads
`email_id` only and misses most customer Contacts.

**Always left out**, in this order (an address is counted under the first that applies):
1. staff: every enabled System User, and the internal domains in Email Capture Settings;
2. the block list in Email Capture Settings;
3. supplier contacts (a Contact linked to a Supplier);
4. disabled Contacts (`custom_disabled`);
5. anyone who refused campaigns (see *Consent*: a Contact or Lead, an unsubscribed member of any
   Email Group, frappe's Email Unsubscribe list), or is marked unsubscribed in the audience's own
   Email Group. A fill never deletes that member's row: it is what keeps the next fill from adding
   them back, however they were unsubscribed;
6. any address an earlier campaign email failed to (a Failed row in the log). frappe keeps no bounce
   record for mail sent over SMTP, so a bounce that comes back later as a message is not counted;
7. **the list check:** a broken address, a domain with no mail server, then role addresses.

*Check list* shows the count, what was left out and why, and the first ten people, and changes no
group. *Fill Email Group* does the same and makes the group hold exactly that list.

### The mail-server check

For each domain, ERPNext asks DNS from its own server: an MX record means yes; a null MX (the
domain says it takes no mail) or no such domain means no; no MX but the domain resolves means yes
(mail falls back to it). A domain that does not answer within 20 seconds in all is "not checked"
and its addresses stay in. When a campaign starts, all its audiences share 8 seconds, because the
start is a web request; past that a domain is answered from the cache or not checked. Answers are cached for a week (a "no" for a day). Only domain names
are sent, to the server's own resolver, with no new Python package.

## Opens and clicks

- **Opens.** Each email carries a 1×1 image whose address names its Campaign Recipient row, signed
  under the site secret. The first fetch sets *Opened on*; each fetch adds to *Open count*. **Opens
  are an indicator, not a fact**: mail filters and privacy features fetch images on delivery (93%
  of this site's tracked email reads as opened), and a reader who blocks images never fires it.
  Judge campaigns by clicks and replies.
- **Clicks, per campaign.** Every link in the content to the company's website gets
  `utm_source=newsletter`, `utm_medium=email` and `utm_campaign`, through the Tracked Link code. The
  campaign tag is the Newsletter's *Campaign* when set, else its subject without merge fields. GA4
  and the Marketing Performance page count the visits, and `utm_medium=email` already makes a web
  lead's source "Email Campaign". A link the author tagged is left as written, and links to this
  ERPNext site are not tagged (GA4 never sees them). There is no per-person click tracking and no
  redirect.
- **The Campaigns panel.** The Contact, Lead and Account forms show the campaign emails the record
  was sent: status, dates, opened (indicator) and unsubscribed (see *The recipient log*). The
  Newsletter's status line counts opens and unsubscribes too.
- **A test send carries no pixel** and writes no row.


## Consent

Every Contact and Lead has **Marketing emails**: *Not asked*, *Subscribed* or *Unsubscribed*, with
*changed on*, *changed by* (Staff edit, Unsubscribed box, Data Import, Unsubscribe page, One-click
unsubscribe) and, for the person's own unsubscribe, the IP address. Audience (a) is opt-out: *Not
asked* gets campaigns until the person says no.

- **Only the person can take back their own unsubscribe, and only the person can subscribe.** A
  save or a Data Import that would clear an unsubscribe made from the unsubscribe page or the
  one-click button is refused, and so is one that sets *Subscribed*. Staff can still undo a refusal
  staff made. *Subscribed* matters because it drops the advertisement line. There is no way to
  re-subscribe yet; when there is, it will be the person's own act.
- **The date, source and IP are written only by a change of consent**, never from the form or a
  sheet: a save that leaves the consent alone keeps them as stored. The source is what tells a
  person's own unsubscribe from a staff one.

- **It is kept in step with the stock Unsubscribed box**, which ERPNext's own Email Campaign reads.
  Changing the field sets the box; ticking the box sets Unsubscribed; unticking it goes back to Not
  asked (never to Subscribed). When the two disagree, the refusal wins.
- **An address is one person.** If any Contact or Lead holding the address says Unsubscribed, no
  campaign goes to it, whichever record the Email Group came from. Every address field counts:
  Contact `email_id`, `custom_email`, `custom_secondary_email_address` and the Contact Email table;
  Lead `email_id`, `custom_contact_email` and `custom_account_email`.
- **Other lists count too.** An unsubscribed Email Group Member row in *any* group, and an Email
  Unsubscribe row that is global or was made for a Newsletter or an Email Group, refuse the address
  as well. That is where the refusal of an address with no Contact or Lead lives.
- **Addresses are compared trimmed and lower-cased on both sides.** MariaDB ignores case and
  trailing spaces in a comparison, never leading ones, so a stored " pat@example.com" was missed.
- **An unsubscribe sets all of them**, plus every Email Group Member for the address, and adds a line
  to each record's timeline. A record staff had already unsubscribed is relabelled as the person's
  own.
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

**The newsletter app's own doors are closed** (`newsletter_guard.py`, v1.932.0). Both reach the same
Email Groups a campaign sends to, and neither asks who is calling:

- **Its sign-up.** The guest method `subscribe` emails "Confirm Your Email" to any address it is
  given, and the link's `confirm_subscription` adds the address to whichever Email Group the link
  names, creating the group if it is missing. Both are overridden with functions that refuse
  (`override_whitelisted_methods`), and the originals are taken off frappe's whitelist before every
  request, so no second dotted name reaches them either. Neither stand-in is guest-callable. With
  re-approval, a stranger joining a sending campaign's group would otherwise pause it at every run.
  Campaigns go to people the company already works with, and no sign-up form uses these: prod had
  no Email Group at all on 2026-12-15.
- **Its `/unsubscribe` page.** A POST with `user_email` and group names marks those Email Group
  Member rows unsubscribed with no signature, and a member row unsubscribed in any group refuses
  the address for every campaign (`consent.refusals_elsewhere`). So a POST that would render that page
  is answered 403 (a `page_renderer`, matched as frappe's own `TemplatePage` resolves the address, so
  `/unsubscribe/` and `/unsubscribe.html` are caught too). Its GET still shows the form. Nothing this
  app sends links to it.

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

## Editing a campaign without HTML

From v1.933.0 a campaign can be written and changed in the email editor (`/desk/email-editor`, or
**Edit in the email editor** on the Newsletter form): inside its shell, with pictures uploaded as public,
re-encoded files and a preview that is *Send a test to me*'s render without the send. A campaign that
that has started sending (Sending, Paused, approved again to resume, Sent or Stopped) opens read-only,
and a change to an approved one takes its approval back.
See [`email-editor.md`](email-editor.md).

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
5. **Make a Campaign Audience** for the first, small campaign, press *Check list* and read what it
   leaves out and why, then *Fill Email Group*. Or fill an Email Group by hand.
6. **Turn on** *Send campaigns* in Marketing Email Settings.
7. **Approve and start** each campaign. Each real send needs the operations manager's explicit OK.

## Checks still open

- Not run on a bench, and no email of any kind has been sent: the header hook, the queue rows and
  the `/email-preferences` page are covered by the bench-free suite only. The first check on TEST
  is a test to yourself, read in Gmail with *Show original* for the two headers.
- Gmail and Yahoo honour one-click only for authenticated mail (SPF and DKIM aligned with the From
  domain). That is the relay's and DNS's job, unchanged here.
- Part 2 is not run on a bench either. Unchecked live: the audience SQL against prod's tables, the
  DNS lookup from the VM (it reads `/etc/resolv.conf`; with no answer every domain is "not checked"
  and stays in), the pixel through Gmail's image proxy, and the Campaigns panel on the three forms.
  The first check on TEST is *Check list* on a small audience.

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
- **The newsletter app's progress poller is replaced too.** It stopped polling only when sent plus
  failed reached the recipient count, which a stopped campaign, or one that finished short because
  people unsubscribed mid-send, never does. `frm.events` keeps the last handler registered for a
  name, and this app's form script loads after the newsletter app's, so its two handlers win.
- **A sending run and a Stop never overlap.** Each commits, then locks the Newsletter's row with
  `select ... for update` before reading anything else. MariaDB keeps a transaction's snapshot from
  its first plain read, so a read before the lock wait would miss what the other side committed.
- **The hourly scheduled send never sends and never raises.** An approved, scheduled campaign would
  start itself with nobody there, so the run clears the schedule and leaves a timeline note. A
  raise would make the newsletter app reset `email_sent`, log an error and try again next hour.
- **Start sending and every run check the approval again.** *Start sending* locks and re-reads the
  campaign before it checks anything; a save that comes after it waits for the lock, finds *Sending*,
  and is refused. Each ten-minute run compares the fingerprint and the list again before it queues
  anything, and pauses the campaign if either moved.
- **Taking an approval back is a write, not a raise.** At *Start sending* the campaign goes back to
  Draft (or stays Paused) with a timeline note, and the press reports why instead of starting: a raise
  would roll the change of status back too and leave the campaign approved for something nobody
  approved. The write leaves `modified` and `modified_by` alone, so whoever pressed *Start sending*
  can still approve it.
- **The approval's list is who would receive it, not who is on its groups.** *Approved for* is what
  `sending.outstanding` returned at the approval: members with a usable address, less anyone already
  tried and anyone who said no. Someone who refused and has since agreed is therefore new, and takes
  the approval back; someone who leaves or unsubscribes is not. On a paused campaign the list is the
  people still to get it, so *Resume sending* never sends to anyone a second time.
- **A re-approval shows who joined; it does not say who brought them in.** Who a recipe finds depends
  on Contacts, Leads, Accounts, maintenance contracts, Projects and Opportunities, which many people
  edit, and a save often cascades (saving a Customer re-saves its primary Contact), so the rule does
  not judge who last touched those records. What it does is make every new person visible: the reason
  names them, the person approving again approves that list, and the timeline records who did. The
  *Start sending* note still counts what the refill added and removed since the audiences' last fill.
- **The approval covers the email around the content, minus what changes on its own.** The sample
  render behind the `render` part is a placeholder person with a placeholder unsubscribe link and no
  open pixel; the logo's `?v=` token is swapped out, because every deploy changes it; and the fields
  the campaign's own actions write are blanked for `{{ doc.<field> }}`. Without those, every deploy
  and every status change would pause every campaign. frappe's own `standard.html` wrapper is not
  part of it, so a framework update does not pause sends either. Content that cannot render
  fingerprints as such rather than raising, so a broken template never blocks a save.
- **Start sending and every run check the approver again.** Approving refuses anyone who wrote or
  last saved one of the campaign's audiences, or added or changed people in one of its Email Groups;
  nothing stops them doing either afterwards. So the same check is asked again of the person who
  approved, after the refill at the start and before every run, and the campaign goes back to Draft
  or is paused for someone else to approve.
- **A campaign does not send through an Email Account with an "Always BCC" address.** frappe
  copies every email the account sends to that address, and the copy is the very message the person
  got: their own signed Unsubscribe link and one-click headers included, so pressing Unsubscribe in
  that mailbox would unsubscribe the customer. *Start sending* refuses while it is set, and a run
  stops a sending campaign if it is set later (`sending.copied_to`, which asks frappe's own
  `EmailAccount.find_outgoing` for the campaign's sender). Prod's account has none (checked
  2026-12-15). *Send a test to me* still goes, but without the one-click headers when the account
  copies it (`headers.add_list_unsubscribe` adds them only to an email with no Cc and no Bcc): in
  that mailbox they would let whoever reads it unsubscribe the tester for good. Its footer link
  still goes, because that opens a page that asks first.
- **The one-click hook runs for every email the site sends.** frappe calls `make_email_body_message`
  hooks for invoices, password resets and everything else, and its queue catches nothing an import
  error there would raise. So `headers.py` imports only frappe and the pure `rules`, and the suite
  fails if it imports anything else from the campaign package.
- **A doctype JSON's `modified` must move forward when fields are added.** `bench migrate` skips a
  doctype file that is not newer than the database's copy, so new fields with an older stamp never
  arrive. Campaign Recipient's stamp went past part 1's for that reason.
- **The link tagger replaces the newsletter app's `add_source`.** That one tags only links to this
  ERPNext site, which GA4 never sees. A link the author already tagged is left as written, the rule
  social posts follow (`publish/tracking.has_utm`).
- **The mail-server check is hand-written DNS** (`mx.py`): dnspython is not a frappe dependency and
  the deploy cannot install packages. A reply cut short, or flagged truncated with no MX in it,
  counts as "not checked", never as "no mail server".
- **`frm.dashboard.add_section` returns the section's body, not the section**, and frappe never resets
  form handlers. The Campaigns panel finds its section by class to replace it, and registers its
  handlers once for all three doctypes.
- **A subject or content that looks like a file name is refused on save.** frappe 16.63.2's
  `render_template` asks `guess_is_path` before it looks at `is_path`: one line, with a dot, whose
  last part is `html`, `txt`, `md`, `json` or one of five other template endings, is taken for the
  name of a file in an app. "Our spring menu.txt" as a subject would fail every run. Save refuses it
  (`rules.file_name_problems`); one stored before that rule is rendered as text, with a line break
  added that the subject loses again (`sending._render`).
- **Who wrote it is compared without case or surrounding spaces**, in the approval check as in the
  rule that keeps the creator fixed (`rules._person`). The rule lets a save store the creator
  re-spelled, so an exact comparison would have taken the author for someone else.
- **Unsubscribing marks a group member row stored with spaces around the address**, as the consent
  lookups match it (`lower(trim(email))`). SQL `TRIM` takes off spaces only; tabs and line breaks
  around an address are not matched (prod has none, checked 2026-12-15).
- **`/email-preferences` passes its data as `ep`, not `boot`.** frappe's web pages put their own
  `boot` in the context before `get_context` runs, and `base.html` reads it for the page language,
  `frappe.boot` and `frappe.sys_defaults`.
