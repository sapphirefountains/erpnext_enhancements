# The email design system

Every email this app sends renders through one layout, defined once, in this repo.
This page is the guide and the inventory: what the pieces are, how to add an email,
and every email the app can send.

Introduced in **v1.331.0**.

---

## Why it exists, and what the old problem actually was

The app emailed from three surfaces that shared no chrome, no palette and no layout:
13 Jinja templates, ~26 inline `frappe.sendmail` call sites, and 21 `Notification`
records. Two things are worth recording because both were counter-intuitive.

**The narrow centred card was self-inflicted.** Frappe wraps every
`sendmail(message=...)` in `frappe/templates/emails/standard.html`, whose container is

```jinja
width="{% if header or with_container %} 600 {% else %} 100% {% endif %}"
```

Neither `Notification.send_an_email` nor any caller in this app passes `header` or
`with_container`, so the framework container is **already 100% wide, with no card, no
padding and no masthead**. The 640px box came from a `max-width` div hand-written into
the message body. Nothing upstream needed overriding — the fix was to stop re-imposing
a container, and `tests/test_email_design.py` now fails the build if one comes back.

**The good-looking emails were the unmanaged ones.** Of the 21 `Notification` records,
13 had been built in the Desk UI and carried 2–5.7k characters of hand-copied
letterhead each; the six that *were* in git were plain text whose `\n` line breaks
collapsed into a single run-on paragraph in every mail client. The prettier half lived
only in the site database. All 19 live rules are now fixtured, and each body is
300–800 characters of *content*.

---

## The pieces

```
erpnext_enhancements/email_style.py                    the Python API and the palette
erpnext_enhancements/print_style.py                    the pillar records, shared with paper
erpnext_enhancements/templates/emails/_shell.html      the layout
erpnext_enhancements/templates/emails/_components.html the macros — the ONLY email markup
erpnext_enhancements/public/images/email/logo.png      the letterhead
erpnext_enhancements/tests/test_email_design.py        the guard
```

The markup exists **once**, in `_components.html`. `email_style.py` is a thin adapter
over those macros, reached through Jinja's own module API rather than reimplemented, so
there is no second copy of a `<td>` to drift. `email_style.py` is modelled on
`project_enhancements/contract_style.py` and diverges in one place: that module inlines
the logo as `<svg>` because its renderer is wkhtmltopdf, and **Gmail and Outlook strip
inline SVG**, so email uses a hosted `<img>`.

### Two rules that hold the whole thing together

1. **`_components.html` may not reference `frappe`.** Translated strings and absolute
   URLs arrive as arguments. This is what lets the guard suite render the macros under a
   vanilla `jinja2.Environment` with no frappe stub at all, and it is asserted.
2. **Frappe's Jinja env has no autoescape.** Every macro `|e`s its own *text* arguments,
   so a caller may hand it raw user input. **URLs are emitted unescaped on purpose** —
   entity-escaping a `get_url()` breaks the link — so `email_style.button()` runs them
   through `utils/url_safety.is_safe_url` first and degrades a rejected URL to plain
   text.

---

## Layout

Since **v1.494.0** the chrome is the *Pillar Stripe* concept from the design canvas the operations manager
picked on 2026-09-21, built from the Sapphire Fountains design system's own tokens. Top
to bottom: a stripe in the pillar's left-to-right gradient; the wordmark on white with
the pillar's name beside it; an eyebrow in the pillar's closing stop over a bold title in
deep-sea-blue; the body; a ruled footer with the tagline; a thinner stripe.

**Pillars.** The four things the company sells each own a colour — Service is
fresh-blue, Build bahama-blue, Design violet, Rent teal — and a mail that belongs to one
says so with `pillar="service"` (or `build`, `design`, `rent`) on `wrap()`, `render()` or
`ee_email()`. Everything else — an Error Log alert, a digest, anything internal — passes
nothing and takes the brand's dark navy band with no pillar word. The pillar records
live in `print_style.py` so paper and email cannot disagree; `email_style` imports them.
Today the customer-facing maintenance mail is Service and the contract, fountain-move
and e-sign mail is Build; sales and billing mail is neutral until a document can say
which pillar it is under.

**The campaign footer.** A marketing email (v1.931.0, [`docs/email-campaigns.md`](email-campaigns.md))
passes `campaign={"notice": ..., "unsubscribe_url": ...}` to `wrap()`. The footer then prints the
advertisement notice (left out for a recipient who opted in), keeps the postal address, and puts an
Unsubscribe link where every other email says "Automated notification". Those three are what
CAN-SPAM asks of a commercial email, and they live in `_shell.html` like the rest of the chrome, so
`test_email_design.py` holds the link to the same `class="btn"` rule as every other anchor.
`sending.render_for` refuses to queue an email whose wrapped HTML lacks its unsubscribe link,
because `wrap()` returns the bare body rather than raise.

Fluid `width:100%`, capped at `max-width:840px`. Full-bleed with comfortable gutters on
a phone; capped before body copy runs 1400px wide on a maximised desktop window. White
throughout — no tinted canvas, no border, no shadow, because a *card* is what made the
old emails read as a box, and because the design system separates with rules and
ground changes, never with a lifted card.

Two mechanics, both verified against this site rather than assumed:

- **Outlook's Word engine ignores `max-width`**, so an MSO ghost table pins the measure
  for Outlook only. Both halves of the conditional comment survive Premailer's lxml
  round-trip.
- **The `<style>` block is a progressive enhancement and nothing may depend on it.**
  Every element already carries correct inline padding and font-size at 320px. It earns
  its place for a different reason: `.ee-md` descendant rules are the only way to reach
  the attribute-less tag soup `md_to_html()` produces for the morning briefing, and
  Premailer inlines them onto the generated elements (verified:
  `<h2 id="heading" style="color:#00263E; font-size:18px">`). The `@media` block only
  tightens padding, stacks the fact table, and widens the button to the full column.
  The button rule has a trap: `.ee-btn` *is* the button's `<table>`, so it must stay a
  table. `display:block` on it drops table layout and the cell shrinks to the label;
  with the anchor at `width:100%` of that cell plus its inline 30px side padding, the
  label sat 30px right of center and ran 60px past a half-width fill in every email
  until v1.549.1. The anchor also needs `box-sizing:border-box` so that padding stays
  inside its width. `test_the_phone_button_fills_the_column_and_centers_its_label`
  pins all of it.

  **The `.ee-md` rules reach the component macros too, and that cuts both ways.** They
  are descendant selectors on the body cell, so `.ee-md table{width:100%}` and
  `.ee-md td{border-bottom:…;padding:9px 10px}` land on *every* table and td in the
  body, not only the generated ones. A macro that omits `width` on a table, or
  `padding`/`border` on a td, therefore does not get the browser default — it gets the
  markdown body's. `button()` omitted all three and shipped a 772×60 coloured bar
  wrapped around a 212×41 link: 19% of what looked like the button was the button, and
  clicking the colour did nothing (v1.331.2). **Declare `width` on every macro table
  and `padding` *and* `border` on every macro td**; `tests/test_email_design.py` fails
  the build otherwise.

---

## Type

**Email is set in the reader's own platform face, not in the design system's faces and
not in a look-alike of them.** Since 2026-09-24 every stack is

```
-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif
```

which is San Francisco on Apple devices, Segoe UI on Windows, Roboto on Android, and
Helvetica Neue or Arial anywhere else. Headings are the same stack at weight 700. Code
and machine output keep the monospace stack (`ui-monospace,SFMono-Regular,Menlo,Consolas,monospace`).
`system-ui` is left out on purpose: on a Windows machine set to a Chinese or Japanese
display language it resolves to that language's UI font rather than Segoe UI.

**Why not the brand faces.** The design system's faces are web fonts: Big Noodle Titling
for display, Lato for body. frappe inlines every email through premailer, whose
`_parse_style_rules` keeps `@media` rules and drops every other at-rule, `@font-face`
included (verified against premailer 3.10). So the old stacks never got the brand faces.
Headings fell to Arial Narrow bold, a condensed face that read squashed. Body copy fell
to Helvetica or Arial, because Lato is almost never installed. frappe's own stylesheet
meanwhile put its system stack on every `<td>`, so a single message mixed three faces.
The operations manager's call on 2026-09-24 was to stop chasing a similar font and use better-designed faces
that do not look squished. The platform UI faces are drawn for reading on screen at
exactly these sizes, and they are already installed on the reader's device.

**The display face could reach an inbox, and deliberately does not.** premailer leaves any
`<style data-premailer="ignore">` untouched, so an `@font-face` could be shipped through
that escape hatch. It is not used. Gmail ignores web fonts, so the brand face would reach
only some readers and everyone else would still get a fallback.

**Sizes are set for a normal-width face.** The old sizes were chosen for a condensed one.
Body, note and footer sizes are unchanged.

| Element | Size / line-height | Tracking |
|---|---|---|
| Title (`h1`) | 26px / 32px; 22px / 28px under 600px | −0.3px |
| `h()` and markdown `h1`/`h2` | 19px / 25px | −0.2px |
| Markdown `h3`/`h4` | 15px / 21px | — |
| Eyebrow and pillar name | 12px / 16px, uppercase | 1px |
| KPI value | 22px / 26px | −0.3px |
| Button label | 15px, bold | 0.5px |

**Declared once.** `SANS`, `MONO`, `MSO_SANS` and `MSO_MONO` are set at the top of
`_components.html`, and `_shell.html` imports them as `ee`. `tests/test_email_design.py`
fails the build on a literal stack in either file, on Big Noodle, Arial Narrow or Lato in
any email template, and on any `font-family` in a rendered message other than those four.

**Text cells name their face.** Premailer inlines frappe's `.body-table td{font-family:…}`
onto every `<td>` in the message, and only a declaration on the cell itself outranks it.
So the `kv()` and `table()` cells declare `SANS` themselves; before this change, fact tables
were set in frappe's stack while the paragraphs around them were in ours.

**Outlook gets its own rule.** Outlook's Word engine does not reliably walk a font stack.
Given a list whose first family it does not have, it can fall back to Times New Roman, and
`-apple-system` is never installed on Windows. So right after the main `<style>` the shell
emits an Outlook-only block:

```html
<!--[if mso]><style type="text/css">
body,table,td,th,div,p,span,a,li,h1,h2,h3,h4{font-family:'Segoe UI',Arial,sans-serif !important}
.ee-mono,pre,code{font-family:Consolas,'Courier New',monospace !important}
</style><![endif]-->
```

`code()` carries `class="ee-mono"` so it stays monospaced there. Premailer passes the block
through untouched. To lxml a conditional comment is a comment node, so no selector reaches
the `<style>` inside it; the ghost-table conditionals survive for the same reason, verified
on mail sent from this site. The block must come *after* the main `<style>`, because the
guard suite reads the `@media` block as running up to the first closing style tag.

---

## Palette

Every value is a token of the Sapphire Fountains design system, named beside it; the two
status colours the token set lacks come from the 2016 brand guide's supportive set, as
the design system directs. Contrast against white is computed by the guard suite, not
asserted in a comment.

| Token | Hex | Design-system name | Use | On white |
|---|---|---|---|---|
| `INK` | `#00263e` | deep-sea-blue | Titles, table rules | 15.6:1 |
| `BODY_INK` | `#363636` | ink-700 | Body copy | 12.1:1 |
| `MUTED` | `#363636` | ink-700 | Small print — the system has no muted grey; it is ink at 12–13px | 12.1:1 |
| `ACCENT` | `#00609c` | bahama-blue | Links, labels, sub-heads on the light ground | 6.7:1 |
| `SUCCESS` | `#316564` | teal-deep | Completed, submitted, paid | 6.6:1 |
| `WARNING` | `#363636` | ink-700 | Overdue, needs attention — ink text under a yellow rule; Gold `#8e7631` measures **4.39:1** and fails AA | 12.1:1 |
| `DANGER` | `#bd2e2b` | Red (supportive set) | Failed, error, out of range | 5.9:1 |
| `FRESH_BLUE` | `#00a0df` | fresh-blue | The primary button **fill** and the info rule. 3.0:1 as text — never text | — |
| `NAVY_900` | `#00111c` | navy-900 | The primary button **label** — 6.5:1 on fresh-blue, where off-white is 2.8:1 | — |
| `TEAL` / `YELLOW` | `#62cbc9` / `#ffb819` | teal / Yellow | Rules only (success, warning) — 1.8:1 and 1.7:1 as text | — |
| `RULE` | `#dadbdd` | border-100 | Hairlines — never carries text | — |
| `SURFACE` | `#f8f8f8` | off-white | The ground of a callout or KPI — never carries text | — |

The pillar stripe and the pillar word take the pillar's opening and closing stops from
`print_style.PILLARS`; those are not email-only colours and are guarded there.

**Three colours are banned and the build enforces it** — `tests/test_email_design.py`,
`BANNED_HEX`. `#00a0dd` is the brand blue and may never be a text colour or a text-bearing
background — 2.97:1. That rule did not start here: it was first enforced for the chat CSS by
`scripts/test_chat_source_rules.js`, which went with the chat module in v1.426.0, so the email
suite is now the only place it is checked. `#1E9E5A` (the old CTA green, 3.52:1 with
white text) and `#00A1DE` (the old link blue, 2.90:1) both failed AA and were carried
by all 13 hand-written Notification bodies.

Colour never carries meaning alone: Gmail and Outlook.com force-invert in dark mode, so
every `callout` states its severity in words too. For the same reason the logo ships as
an **opaque** PNG — those clients invert page colours but never image pixels, so a
transparent navy wordmark would go navy-on-dark and vanish.

---

## Components

All in `_components.html`, all available as `email_style.<name>()` in Python and as
`ee_<name>()` in a Notification body.

| Macro | For |
|---|---|
| `h(text)` | A sub-heading inside the body — the body face in bold, bahama-blue |
| `p(text)` | A paragraph. Escapes its argument |
| `rich(html)` | A paragraph carrying inline `<b>`/links. **Does not escape** — you must |
| `note(text)` / `note_rich(html)` | Small print |
| `prose(text)` | Human sentences containing newlines. Body font, no box |
| `code(text)` | Machine output — a traceback, a transcript, a backup log |
| `kv(rows)` | Label/value facts. `[(label, value), ...]` |
| `table(headers, rows)` | A data table. A cell may be `(url, label)` to link |
| `kpis(cards)` | Headline numbers. `[{"label", "value", "tone"}, ...]` |
| `callout(text, tone)` | A boxed aside |
| `bullets(items)` / `links(items)` | Lists |
| `button(url, label, tone)` | The CTA |
| `item(title, detail, url, label)` | A list row with its own compact button: a bold title, a line under it, the button at the right. For a list where each entry is its own destination (the My Work summary's assignments), not for one CTA. An empty `url` drops the button |
| `button_fallback(url)` | "If the button does not work…" — use it on anything a customer must reach |
| `pill(label, tone)` | A short status word |
| `signature(name, role, phones, url, url_label)` | A person's email signature: lines of text, no table and no logo (see [Personal email](#personal-email-templates-and-signatures)) |

Tones: `primary`, `success`, `warning`, `danger`, `info`. A tone is a rule along the top
of a callout or KPI and the edge of a pill, on the off-white ground; the ground itself
never changes colour. The button is the design system's control: sapphire fill,
`radius-10`, a bold label in capitals typed into the copy (`"VIEW THE REPORT"`), in
navy-900. A `danger` button takes the red fill with an off-white label.

**Every anchor the macros draw carries `class="btn"`, and that is frappe's opt-out, not a
style.** frappe's email stylesheet has
`.email-body a:not(.btn){color:$gray-900;font-weight:600;text-decoration:underline}`.
Premailer cannot inline a pseudo-class selector, so it leaves that rule in `<head>` and
marks every declaration in it `!important`. frappe calls premailer with
`strip_important=False`, so the `!important` stays, and a head `!important` beats a plain
inline style. So in every client that
honours a head stylesheet (Apple Mail, iOS Mail) the button label turned near-black,
semibold and underlined, and every link lost bahama-blue. `class="btn"` takes an anchor out
of that rule. The cost is frappe's own `.btn` rule, which has no pseudo-class, so premailer
*does* inline it onto the anchor: a grey fill, a 1px border, `4px 20px` padding, an `8px`
margin and 13px type. Premailer merges property by property and lets the element's own
inline declaration win (`merge_styles`), so each such anchor declares every property `.btn`
sets. `button()` spells them out; the text links in `links()`, `table()` and the shell's
footer use `LINK_RESET`. premailer 3.10 was run on the CTA with frappe's rules. With the
class but without `margin`, `border` and `background-color`, the anchor came out filled in
frappe's grey, with a matching `bgcolor` attribute, a border and an 8px margin. With them,
nothing of `.btn` survived except `border-color:transparent` on a zero-width border. The
guard suite checks that every such anchor declares all eleven properties.

Links this app does not draw itself — the `md_to_html()` output in the morning briefing,
and any `<a>` written into `rich()`, `note_rich()` or an HTML string handed to `wrap()` —
cannot carry the class, so the shell answers frappe's rule with one of its own:
`td.ee-md a:not(.btn){color:#00609c !important;font-weight:400 !important}`. Premailer
cannot inline it either (the `:not()`), so it stays as an `!important` rule in the shell's
own `<style>`, which sits in the body; only frappe's `email_css` leftovers reach `<head>`.
The `td` makes it one element more specific than `.email-body a:not(.btn)`, so it wins
wherever both apply, whichever order they land in — Apple Mail and the other clients that
honour a body `<style>`. **Gmail drops a `<style>` in the body, so this rule does not
reach it**; whether frappe's `<head>` rule does depends on Gmail's handling of `:not()`,
which has not been checked in a real inbox. If it does, markdown links in Gmail still
print near-black; moving the rule into an app `email_css` bundle (which premailer writes
to `<head>`) is the fix, and was deliberately left for a change of its own. Verified by
rendering the sample mail through premailer 3.10: the briefing's markdown link prints
bahama-blue at normal weight. It does not touch the button, whose anchor carries
`class="btn"`.

**`prose()` and `code()` are not interchangeable.** Four senders used to emit their whole
body as `<pre>`; two of them (offsite backup, call transcripts) really are machine
output, and two (status alerts, and the chat governance alert retired in v1.426.0) are
human sentences that merely contain newlines. The old `status_alerts` markup said so
itself with an inline `font-family:inherit` override on its `<pre>`.

**Tables are four columns or fewer.** Five does not fit a phone even stacked. Three
digests were trimmed to fit when they moved onto the system; if you need more columns,
link to the report instead.

---

## Personal email: templates and signatures

Everything above is mail **the app** sends. Since v1.923.0 there is also a small kit for mail a
**person** writes to a customer themselves, which is most customer mail: staff write from Gmail
(options P1, P2 and S1 of [`email-templates-plan.md`](email-templates-plan.md), picked on
2026-12-15). It is deliberately *not* the shell: a person's email carries no letterhead, no stripe
and no footer, because it is a letter from them, not a notification. It lives in
`email_library.py`.

**The template library.** Sixteen starter Email Templates (`email_library.STARTER_TEMPLATES`, seeded
once by `patches/seed_starter_email_templates.py`, insert-only), named by team ("Sales - Quote
follow-up", "Service - Your visit is scheduled") and scoped by `reference_doctype`, so the Desk
composer's **Email Template** picker offers only the ones that fit the open record. After the seed
they belong to whoever edits them in the Desk; only System Manager can, every Desk user can use them.

A template is rendered by frappe's `get_email_template` with **the record's fields as top-level
names**, so a template writes `{{ name }}` and `{{ valid_till }}`, not `doc.name`. These globals
supply what a record does not hold directly. Each returns text and never raises:

| Global | Gives |
|---|---|
| `ee_greeting_name(doctype, name)` | The first name of the record's contact (its Contact, else its Lead or Customer's primary contact, else its Project's), after a read check on the saved record; `there` otherwise |
| `ee_sender()` / `ee_sender("full")` | The person writing |
| `ee_sender_phone()` | Their Employee cell number, else their User mobile or phone, else empty |
| `ee_person(person, part="first")` | A member of staff on the record, a User (`technician`) or an Employee (`custom_project_owner`); empty when the field is |
| `ee_date(value, with_time=False)` | `Wednesday, March 3`; the year when it is not this year; ` at 2:30 PM` with `with_time` |
| `ee_project(project, number=None)` | (existing) `PRJ-00769 · Sample Plaza Fountain` |
| `ee_sign_off()` | (v1.926.0) The personal templates' sign-off, after the closing word and a `<br>`: the sender's full name, title and phone on separate lines, or their first name alone when the draft already carries their signature. Escaped |

**Rules for a personal template**, each checked by `tests/test_email_library.py`:

- **`use_html` off, plain markup in `response`**: paragraphs, lists, bold. With `use_html` on the
  composer turns its message box into an HTML code editor, and Gmail's composer drops layout anyway.
- **No `<`, `>` or `&` inside a Jinja tag, and never two spaces in a row.** `response` is a Text
  Editor. The Desk editor writes those three characters back as entities and every pair of spaces as
  ` &nbsp;` (`text_editor.js` `get_input_value`), so `{% if a > b %}` stops rendering the first time
  anyone edits the template. Quotes survive.
- **Escape free text from the record** (`{{ visit_notes|e }}`); the environment does not autoescape.
- **No price, phone number, address or person's name in the wording.** The repository is public; a
  gap only the sender can fill is written in square brackets, `[First time]`.

**The signature.** `signature()` draws a person's name, title and company, phones and the web
address as lines of text, from their User and Employee records. The **Email signature** button on a
person's own User form (`public/js/user_email_signature.js`) lets them fill what is missing, then
**Copy for Gmail** (rich text to the clipboard, pasted once into Gmail's signature box) or **Use in
ERPNext** (saves it as their own `email_signature`, which the Desk composer appends). Lines and no
table, because the Text Editor flattens a table and Gmail's signature box keeps only simple
formatting; no logo, because most clients show an image in a signature as an attachment or block it.
The server draws the HTML every time; the save endpoint takes only the typed values, and only for the
caller's own User.

**The templates in Gmail** (v1.924.0, option P2). The email capture add-on offers the same library
where staff actually write: **Reply with a template** on an open thread opens a Gmail reply draft
holding the template, and **Insert a template** in the compose window puts it at the cursor (and, if
ticked, sets the subject). ERPNext renders it, as the person, against a record of the thread's
Account: the Account's own Contacts, Opportunities, Quotations, Projects, unpaid Sales Invoices,
maintenance contracts and records, and Rental Bookings that the person can read, so one dropdown reads
"Sales - Your quote · SAL-QTN-0001: Fountain". A template appears in Gmail when its name is a team, a
spaced hyphen and a title, and `use_html` is off: that keeps ERPNext's stock templates and this app's
HTML ones out, and lets a manager add one in the Desk without a release. Nothing is stored and nothing
is sent; the person edits the draft and sends it, or does not. The code is
`crm_enhancements/addon_templates.py`; the setup is in
[`customer-email-capture.md`](customer-email-capture.md), section 7.

**Personal 1-on-1 templates** (v1.926.0). Four more, grouped as **Personal** in both pickers
(`email_library.PERSONAL_TEMPLATES`, seeded insert-only by `patches/seed_personal_email_templates.py`):
after a visit or call, checking in on a quote, a thank-you for a job, and finding a time to
visit. The operations manager asked for emails that read as a note from the person, not as a
mailing, so beyond the rules above each one is held, by `tests/test_email_library.py`, to the shape
of a letter: the greeting first; short paragraphs (45 words at most, 130 in all); and last the closing
word with the sender's own sign-off under it, `<p>Thanks,<br>{{ ee_sign_off() }}</p>`. One paragraph,
not two, so an empty sign-off (Administrator, or a user with no name) leaves no empty paragraph. The
quote and thank-you wording claims nothing the record may not bear out: Gmail offers draft Quotations
and Projects of any status, so neither says "the quote I sent" or "now that it is finished". Never a team or
company sign-off, and no bold, link or button. The sign-off says the person's full name, title and
phone, one per line, unless the draft will carry their signature anyway, so the two never say the
same thing twice:

| Where | Sign-off |
|---|---|
| Gmail, **Draft reply** | In full: a draft the add-on makes carries no Gmail signature |
| Gmail, **Insert** | As the person ticks **Sign with my title and phone** (on until they untick it; remembered in their own Apps Script user properties) |
| The Desk composer | First name alone when they have an ERPNext email signature, which the composer adds below the message; in full otherwise |

The first two travel as `sign_off` on the add-on's `render_template`, which sets
`frappe.flags.ee_sign_off` for that one render and clears it after, even when the render raises.

**Editing a template without HTML** (v1.933.0). The `/desk/email-editor` page edits any of these, and
any campaign, as the email it is: words, placeholders as chips, a campaign's pictures. Its preview of a
personal template is `addon_templates.render_record`, the same render the Gmail add-on inserts with.
See [`email-editor.md`](email-editor.md).

---

## Adding a new email

### A Jinja template

Body templates are **fragments**. They own content; the shell owns chrome. Keeping them
fragments is also what lets a sender hand the *unwrapped* body to `Notification Log` for
the desk bell panel while the wrapped one goes to the inbox.

```jinja
{# Context: doc, doc_url. NOTE: no autoescape — the macros escape their own args. #}
{% import "erpnext_enhancements/templates/emails/_components.html" as ee %}

{{ ee.p("The thing happened.") }}
{{ ee.kv([("Reference", doc.name), ("When", doc.creation)]) }}
{{ ee.button(doc_url, "Open it") }}
```

```python
from erpnext_enhancements import email_style

frappe.sendmail(
    recipients=[address],
    subject=subject,
    message=email_style.render(TEMPLATE, context, title=subject, eyebrow="Projects"),
)
```

### Python that already holds an HTML string

```python
frappe.sendmail(
    ...,
    message=email_style.wrap(body_html, title=subject, eyebrow="Operations"),
)
```

`wrap()` never raises — it returns the unwrapped body rather than taking a deliverable
email down with it. Pass `tagline=True` for customer-facing mail; it reads oddly under
an Error Log alert, so it is off by default. Pass `pillar="service"` (or `build`,
`design`, `rent`) when the mail belongs to one of the four pillars — see Layout — and
nothing when it does not.

### A `Notification` record

Bodies use the `ee_*` Jinja globals, **not** `{% extends %}`. `{% extends %}` does work
from a DB-stored string, but in a child template anything outside a `{% block %}` is
silently discarded, and a mistyped extends path raises inside `Notification.send()`'s
own `except`, which logs an Error Log and drops the email. Neither is survivable in a
field people edit through the Desk.

```jinja
{% set body %}
{{ ee_kv([("Task ID", doc.name), ("Project", ee_project(doc.get("project")))]) }}
{{ ee_doc_button(doc, "View the task") }}
{% endset %}
{{ ee_email(body, title=doc.subject, eyebrow="Projects · Task completed") }}
```

Use **`doc.get("field")`, never `doc.field`**. A Document raises `AttributeError` on a
missing field, and that becomes a silently dropped email. `ee_kv` renders `None` as an
em dash.

**Show a project by its name, never its number alone** (v1.903.0, the business owner's
ask). `ee_project(doc.get("project"))` is `PRJ-00769 · Sample Plaza Fountain`, and
`ee_project(doc.get("project"), doc.name)` puts a record named after the project in front:
`SRV-00769-2026-V004 · Sample Plaza Fountain`. Use it in the subject and the title as well
as the Project row. It falls back to the number when the name is blank or cannot be read, and
never raises. Python senders call `email_style.project_label(project, number=None)`, or
`email_style.project_labels(ids)` for a digest that lists many (one query).
`tests/test_email_project_names.py` fails the build on a Notification that reads
`doc.project` / `doc.get("project")` anywhere but inside `ee_project(...)`.

Then add the record to `fixtures/notification.json` **and** to the name filter in
`hooks.py`, with an explicit `"enabled": 1` — without it the fixture imports disabled and
is re-disabled on every migrate.

### Before you push

```bash
python -m pytest erpnext_enhancements/tests/test_email_design.py -q
python -m unittest erpnext_enhancements.tests.test_email_project_names
```

### Do not

- Add a `max-width` or `margin:0 auto` container to a body template.
- Use a colour that is not in `email_style.py`.
- Write a font stack into a template. Use `SANS` or `MONO` from `_components.html`.
- Add an `<a>` to a macro or the shell without `class="btn"` and every property frappe's
  `.btn` sets (see Components).
- Use `email_style.raw()` without a comment saying why. It exists for HTML this app did
  not generate — `Auto Email Report.get_report_content()` and pre-rendered feedback
  bodies — and the guard suite watches it.
- Put a logo `<img>` in a body. The shell owns the letterhead.

---

## Inventory

Every email the app can send. **Audience**: `customer` = leaves the company.

### Template-backed (`templates/emails/`)

| Email | Template | Trigger | Recipients | Audience |
|---|---|---|---|---|
| Fountain move — converted | `crm_enhancements/fountain_move_new.html` | Request converted | Opportunity owner + configured extras | staff |
| Fountain move — failed | `crm_enhancements/fountain_move_failed.html` | Conversion errored | as above | staff |
| Fountain move — duplicate | `crm_enhancements/fountain_move_duplicate.html` | Matched >1 party | as above | staff |
| Fountain move — daily digest | `crm_enhancements/fountain_move_digest.html` | `daily` scheduler | configured extras | staff |
| Fountain intake invite | `crm_enhancements/fountain_intake_invite.html` | Invite sent | the customer | **customer** |
| Contract signing invite | `project_enhancements/contract_signature_invite.html` | Send/resend for signature; reminders | the signer | **customer** |
| Contract signed copy | `project_enhancements/contract_signed_customer.html` | Signature completed | the signer | **customer** |
| Contract signing code | `project_enhancements/contract_signing_code.html` | "Email me a code" on `/contract-sign` (v1.833.0); sent straight after the commit, body replaced in the Email Queue once sent | the signer (the address on the request) | **customer** |
| Product ready for pickup | `product_fulfillment/ready_for_pickup.html` | **Email Ready for Pickup** on a draft Pickup at shop Delivery Note, once every unit passed its test (v1.829.0) | the customer contact | **customer** |
| Product shipped | `product_fulfillment/shipped.html` | A Carrier shipping Delivery Note is submitted; **Resend Shipped Email** (v1.829.0) | the customer contact | **customer** |
| Customer portal invitation | `portals/invite.html` | **Invite to customer portal** on a Contact, once Portal Access Settings › Invitations Open is ticked (v1.869.0). No sign-in key: it links to `/my-account` | the contact's email | **customer** |
| Trip booked | `travel/trip_booked.html` | `Travel Trip` → Booked | travelers + owner | staff |
| Traveler added | `travel/traveler_added.html` | Traveler added mid-trip | the traveler | staff |
| Trip closed unsettled | `travel/trip_closed.html` | Trip closed, claim not settled | the traveler | staff |
| Expense claim drafted | `travel/expense_claim_generated.html` | Draft claim created | the traveler | staff |
| Pre-travel itinerary | `travel/pre_travel_reminder.html` | Daily reminder; "Send Itinerary" button | the traveler | staff |
| Unclaimed expenses nudge | `travel/expense_nudge.html` | Daily post-trip sweep | the traveler | staff |
| Trip change alert | `travel/trip_changed.html` | A Booked / In Progress trip changed; cron `*/5`, 10 min after the last edit | only the people the change affects | staff |
| Visit review digest | `sapphire_maintenance/visit_review_digest.html` | A `Sapphire Maintenance Record` enters Pending Review, again on a resubmission; on submit where no workflow is active Settings → Visit Review Emails (seeded `service_repair@`) + the visit's technician (their copy) | staff |
| Visit sent back | `sapphire_maintenance/visit_review_digest.html` (the digest's body, `sent_back` audience: the reviewer's note first) | A reviewer presses Send back on the Visit Review page (v1.595.0) | the visit's technician | staff |
| Visit sign-off request | `sapphire_maintenance/visit_sign_off_request.html` (Service pillar; reply-to the Company's email) | The technician's Finish with "Email them a link to sign off" ticked, or the visit form's **Email Client to Sign Off** / **Re-send Sign-off Link** (v1.614.0, `sapphire_maintenance/sign_off.py`) | the one address entered (prefilled from the agreement's contact) | **customer** |
| Visit sign-off notice | `sapphire_maintenance/visit_sign_off_notice.html` (Service pillar) | A sign-off link goes to an address that is not on file for the visit's customer or site (v1.833.0, `sapphire_maintenance/sign_off.py`) | the Visit Review Emails list | staff |

All travel emails are gated by **Travel Settings → Send Travel Notifications**. The change
alert also needs **Send Change Alerts**, which is off until someone ticks it.

### Code-built (`frappe.sendmail`)

| Email | Source | Trigger | Audience |
|---|---|---|---|
| Morning briefing | `api/briefing.py` | cron `30 6 * * 1-5` | staff |
| My Work summary (each assignment an `item()` with its own button) | `task_enhancements/assignment_alerts.py` | cron `40 6 * * 1-5` | staff |
| Maintenance route digest | `api/maintenance_dispatch.py` | cron `0 6 * * *` | staff |
| Customer service report | `api/maintenance_workflow.py` | Record finalized (settings-gated) | **customer** |
| Call transcript / voicemail | `api/telephony.py` | Call analysed; voicemail left | staff |
| New project created | `crm_enhancements/api.py` | Closed-Won project creation | staff |
| Hand-off meeting invite | `crm_enhancements/handoff.py` | Meeting scheduled | staff |
| Commission report | `crm_enhancements/pay_period_reports.py` | Pay-period boundary | staff |
| Administrator login alert | `security_alerts.py` | `Activity Log` after_insert | staff |
| Offsite backup result | `offsite_backup/backup.py` | cron; watchdog | staff |
| Project start reminder | `project_enhancements/__init__.py` | `daily` | staff |
| Awaiting-signature digest | `project_enhancements/esign/tasks.py` | weekly | staff |
| Contract signed — staff | `project_enhancements/esign/lifecycle.py` | Signature completed | staff |
| Hand-off SLA digest | `process_steps.py` | cron `30 7 * * 5` | staff |
| Hand-off escalation | `status_alerts.py` | Overdue step / meeting | staff |
| Enhancement request update | `product_feedback/notify.py` | Status/decision change | staff |
| Training assigned / due / escalation / pass | `training/notifications.py` | Assignment; cron `15 7 * * *` | staff |
| Payment link | `stripe_payments/core/api.py` | Desk action | **customer** |
| Supplier return request (PDF attached; the items table is built from the return's lines) | `inventory_enhancements/supplier_returns.py` | Desk action: Send Return Request on a Supplier Return, after the person has seen the recipient and the message | **supplier** |
| Card declined / autopay paused | `stripe_payments/core/dunning.py` | `daily` dunning cycle | **customer** |
| Email campaign (one email per person, the campaign footer, `List-Unsubscribe` headers; v1.931.0) | `marketing/email_campaigns/sending.py` | cron `*/10 * * * *`, once a Marketing Manager approves the Newsletter and someone starts it | **customers and leads** |

### `Notification` records (`fixtures/notification.json`, 19)

All `channel: Email`, all `enabled: 1`, all fixtured as of v1.331.0.

| Notification | DocType | Event | Recipients |
|---|---|---|---|
| Task Completed | Task | Value Change `status` | `operations@` |
| New Lead Created | Lead | New | `sales@` |
| New Opportunity | Opportunity | New | `sales@` |
| Email Team on Opportunity Won | Opportunity | Save (→ Closed Won) | `operations@`, `billing@`, `production@`, `sales@` |
| New Project Created | Project | New | `billing@` |
| Project Type Change Alert | Project | Value Change `project_type` | `billing@`, `operations@` |
| New ToDo Created | ToDo | New | by document field ×4 |
| Remind Me Email | Reminder | Value Change `notified` | by document field |
| New Fiscal Year Created | Fiscal Year | New (auto_created) | `billing@` |
| Material Request Received | Material Request | Value Change `status` | `operations@`, `billing@`, `production@` |
| Material Request Submission | Material Request | Submit | `operations@`, `billing@` |
| Error Log | Error Log | New | role: System Manager |
| Integration Request | Integration Request | Save (Failed) | role: System Manager |
| Maintenance Review Needed | Sapphire Maintenance Record | Value Change | `operations@` |
| Maintenance Finalized | Sapphire Maintenance Record | Value Change | `billing@` (+ PDF) |
| Maintenance Reading Out of Range | Sapphire Maintenance Record | Submit | `service_repair@` |
| Maintenance Contract Renewal Due | Sapphire Maintenance Contract | Days Before ×30 | `operations@` |
| High Escalation Risk Call | Call Log | Value Change | `service_repair@` |
| Compliance Flag on Call | Call Log | Value Change | `service_repair@` |

**The fixture now sets these recipients on every migrate.** A hand edit in the Desk will
be reverted by the next migrate rather than persisting — see the note in
`patches/repoint_notifications_to_group_emails.py`.

### Deliberately outside the system

- **`notification_skip_email_types` is empty, and the empty list is the point.** It held
  `["Chat Message", "Chat Mention"]` from v1.267.0 until the chat module was retired in
  v1.426.0 ([ADR 0011](../decisions/adr/0011-retire-google-chat-and-coworker-chat.md)). The
  hook is kept, empty and annotated in `hooks.py`, because it is the only lever that stops a
  `Notification Log` type reaching email for **everybody** — it is consulted before the user's
  own Notification Settings, so unlike a per-user default it cannot be re-enabled by the first
  person who finds the checkbox. The next feature that fans out Notification Log rows will
  want it.
- **Stock ERPNext `Email Template` records** (7, e.g. Request For Quote, Leave Approval)
  are untouched framework defaults.
- **The personal starter templates** (16, v1.923.0, and 4 personal 1-on-1 ones, v1.926.0) carry no
  chrome on purpose: a person's email is not a notification. See [Personal email](#personal-email-templates-and-signatures).
