# The print design system

Every printed document this app composes shares one chrome, defined once, in
`erpnext_enhancements/print_style.py`. This page is the guide: what the chrome is, how a
format consumes it, and the three things about it that are not obvious.

Introduced in **v1.494.0** (the sales formats and the maintenance report), extended to every
other printed document in **v1.495.0**, alongside the matching email chrome
([email-design-system.md](email-design-system.md)). Both are the *Pillar Stripe* concept
the operations manager picked from the design canvas on 2026-09-21, built from the Sapphire Fountains design
system's own tokens.

---

## The look

Top to bottom, on white:

1. A **stripe** along the top edge in the pillar's left-to-right gradient — opening stop
   first, as the design system runs every pillar gradient — 12px tall.
2. The **wordmark** (the same 276×100 SVG the contracts inline) with our name, address and
   phone beside it. The address prefers the document's own company address and falls back
   to the constant in `enhancements_core/company_contact.py`; the phone *is* the constant.
3. An **eyebrow** naming the pillar and the document — `SERVICE · MAINTENANCE VISIT
   REPORT` — in the pillar's closing stop, over a **display-face title** in deep-sea-blue.
   A meta block at the right: number, date, status (and a red `DRAFT` / `CANCELLED` where it
   applies). **An eyebrow that only repeats the title is not printed** (v1.535.0): a neutral
   document has no pillar to name, so from v1.494.0 every sales and buying document printed
   `INVOICE` over `INVOICE`, the display face being all capitals. With a pillar, its name
   stays on its own.
4. A **facts row** under a deep-sea-blue rule: who, where, when. The party — the customer
   or supplier — is a block of name, address, `Attn:`, phone and email, drawn by
   `ps_party` (see *Content helpers and lookups* below).
5. **Sections** with display-face headings in bahama-blue and **ruled tables**: a 2px rule
   in the pillar's opening stop under the header row, hairlines between rows, no zebra
   fills, numbers right-aligned.
6. A running line — `Sapphire Fountains, LLC · 85 W 300 S …` — over a 5px closing stripe.

Square structure, no shadows, no rounded corners, no tinted cards. Separation is a rule
or a change of weight, which is the design system's rule and also what survives a
grayscale office printer.

## Pillars

| Key | Name | Opening stop (stripe, table rule) | Closing stop (eyebrow, small text) |
|---|---|---|---|
| `service` | SERVICE | fresh-blue `#00a0df` | fresh-blue-deep `#005779` |
| `build` | BUILD | bahama-blue `#00609c` | navy-800 `#002136` |
| `design` | DESIGN | violet `#b14fc5` | violet-deep `#55265f` |
| `rent` | RENT | teal `#62cbc9` | teal-deep `#316564` |
| `None` | — | deep-sea-blue `#00263e` → navy-900 `#00111c` | bahama-blue `#00609c` |

The closing stop is the one that carries small text; every one clears AA on white and
`tests/test_print_style.py` measures it. The opening stop is a fill and a rule only —
fresh-blue reads 3.0:1 as text, teal 1.8:1.

`None` is the brand's own dark band, for a document that belongs to the company rather
than to one pillar. **Sales documents take it.** A quotation can be for any of the four
pillars and nothing on the document says which, so Quotation, Sales Order and Sales
Invoice carry the neutral stripe rather than a guess. Deriving the pillar from the linked
project's value stream is the obvious next step and deliberately not this one. The
Maintenance Visit Report is Service. The six procurement documents take the neutral band
for the order's reason — a job can belong to any pillar — and each is its doctype's
**default** format (Property Setter fixtures), so the print view and the email composer open
on them. ERPNext's stock formats for those doctypes are disabled on every migrate
(`setup_print_formats.SUPERSEDED_PROCUREMENT_FORMATS`), as the order's three are.

**Since v1.535.0 the three sales formats are their doctypes' defaults too**, and Sales
Invoice has one designed format left — the only other choice in its dropdown is frappe's
generated "Standard", which is not a Print Format record, so no disable pass can remove it.
`SUPERSEDED_SALES_FORMATS` disables Sales Invoice Standard,
with Item Image, Return, Print, PD Format v2, Sales Auditing Voucher and the leftover Point of
Sale row (plus Sales Order PD v2), and keeps the three Regional formats disabled. Three of
those printed nothing at all — Sales Invoice Print lost its template in ERPNext v16.19 and
the two PD v2 formats belong to Print Designer, which is not installed — and the Sapphire
invoice now prints a return as a **Credit Note** itself, so ERPNext's return format has no
job left. Checked first on production: no Notification, Auto Repeat, POS Profile, statement
run, script or default referenced any of them. Quotation's and Sales Order's stock formats
are left enabled — not asked for, and they still render. A disable holds through a migrate
(`frappe/modules/import_file.py` keeps a standard format's `disabled` when it re-imports);
the pass re-runs every migrate because it is idempotent and re-disables anything an admin
turned back on.

## How a format consumes it

There are two doors, one implementation.

**A Python-composed format** (`enhancements_core/setup_sales_print_formats.py`) calls the
functions at `after_migrate` and bakes the chrome into the stored HTML:

```python
from erpnext_enhancements import print_style as ps

html = ps.page_open(None)
html += ps.letterhead(None, "QUOTATION", "Quotation", meta_html, "company_address_display")
html += ps.facts_open() + ps.fact("PREPARED FOR", party_html, width="40%") + ps.facts_close()
html += '<table …><thead><tr><th style="' + ps.th() + '">Item</th> …'
html += ps.section_title("Terms &amp; conditions") + …
html += ps.page_close(None)
```

**A Jinja fixture format** (`Maintenance Record Print` in `fixtures/print_format.json`)
reaches the same functions at print time through the `ps_*` Jinja globals registered in
`hooks.py`:

```jinja
{{ ps_page_open("service") }}
{{ ps_letterhead("service", "MAINTENANCE VISIT REPORT", "Maintenance Visit Report", meta) }}
{{ ps_facts_open() }}{{ ps_fact("CUSTOMER", customer_name | e) }}{{ ps_facts_close() }}
{{ ps_section_title("Water Chemistry") }}
<th style="{{ ps_th("service") }}">Reading</th> … <td style="{{ ps_td(true) }}">{{ row.reading_value }}</td>
{{ ps_page_close("service") }}
```

The globals are registered individually and prefixed, for the same reason the `ee_*`
email globals are: `get_jinja_hooks` exports every function of a module-valued entry into
the namespace of every Print Format and web template on the site, and a bare
`letterhead` or `pillar` there is not a trade worth making.

`print_style` imports no frappe. The four format modules compose at import time and the
bench-free suites `exec` them under a stub `frappe`; a top-level `import frappe` in this
module would break both. The two files it needs — the display font and the wordmark —
are read relative to `__file__`.

## Three things that are not obvious

**The font is a data URI, not a URL.** Print formats render server-side in Chromium
(`enhancements_core/setup_print_formats.ensure_chrome_pdf_generator` pins every format to
it). A `url(/assets/…)` would make every PDF depend on the worker reaching the site's own
public origin — one more thing to go wrong on a host whose PDF history is
[pdf-generation.md](pdf-generation.md). Base64 of the 13 KB woff2 in
`public/fonts/big_noodle_titling.woff2` is ~18 KB per document and depends on nothing;
wkhtmltopdf, still the fallback for report exports, takes a data-URI `@font-face` too.
The fallback stack is Arial Narrow, a condensed bold that reads as the same idea.

**The site's Letter Head is no longer rendered by any Python-composed format.**
`print_style.letterhead()` inlines the wordmark itself, so `{{ letter_head }}` — the site's
bare right-aligned logo — would put a second logo on the page. The sales, Purchase Order and
certificate suites now assert it is *absent*, having asserted its presence since the month
the Purchase Order format went out unbranded. The report sheets are the exception: the
report wrapper prints the Letter Head above them, so they draw no wordmark at all.

**Print-safe CSS only.** The letterhead, facts row and signature lines are
`display:table`; nothing is flex or grid, because the PDF backends on this host do not
lay those out and the format suites forbid them. The stripe is a `background-color`
*before* a `background-image: linear-gradient(...)`, so a renderer with no gradient
support still paints the pillar's flat colour.

**Cell geometry is inline `!important`, and it has to be (v1.535.0).** Frappe appends two
stylesheets to every print format, custom ones included: `templates/styles/standard.css`
sets `.print-format td, .print-format th {padding: 6px !important; vertical-align: top
!important}`, and this site's *Redesign* Print Style sets `padding: 10px !important` and
`border-bottom-width: 1px !important` on `th`. A stylesheet `!important` beats an
ordinary inline style, so until v1.535.0 none of `TH`/`TD`'s padding, bottom-aligned
headers or 2px header rule reached a page: rows printed at nearly twice the designed
height and a six-line invoice pushed its totals onto page 2. Only an inline `!important`
outranks a stylesheet one, so `TH`, `TD`, `TD_RIGHT` and the totals styles
(`TOTAL_LABEL`, `TOTAL_VALUE`, `GRAND`, `TOTAL_SPACER`, shared by every priced format)
carry it on padding, alignment and borders. Colour and weight are not forced by either
sheet and stay ordinary.

## Content helpers and lookups (v1.535.0)

What a value *looks like* on paper lives in `print_style` (frappe-free, `ps_*` globals);
where a value *comes from*, when the template cannot find it itself, lives in
`print_lookup.py` (frappe, also `ps_*` globals). Both are registered in `hooks.py`.

| Global | Does | Because |
|---|---|---|
| `ps_address(html)` | Trims the leading/trailing `<br>` | The `United States` Address Template ends every address with one, and the formats added another: a blank line under every address, and above our phone |
| `ps_qty(value)` | `1`, `2.5`, `-12`, `1,200` | `{{ row.qty }}` printed `1.0` on every line |
| `ps_rich(text)` | Markup passes through; plain text is escaped and keeps its line breaks | 1,657 of 6,148 invoice lines are plain text with newlines, which ran together as HTML |
| `ps_line(name, description)` | Bold item name, description under it only when it adds something | ERPNext copies the name into an empty description; printing both stutters |
| `ps_uom(uom)` | `Nos` → `ea` | "Nos" (ERPNext's "numbers") is on every sales line and means nothing to a customer |
| `ps_phone(value)` | Ten North American digits → `(801) 555-0100`; anything else as stored | Phones are stored as bare digits about as often as formatted |
| `ps_date(value)` / `ps_datetime(value)` / `ps_time(value)` | `10/14/2026`, `10/14/2026 2:00 PM`, `2:00 PM` (`utils.normalize`, form kit P3.4) | `frappe.format` follows System Settings and prints a 24-hour time; print, email, SMS and the Desk now share one date style. `test_print_style` fails on a print template that formats a date by hand |
| `ps_state(docstatus)` | Red `DRAFT` / `CANCELLED`, nothing when submitted | Frappe's Draft heading comes from macros a custom format never calls |
| `ps_party(doc)` | The party block: name, address, `Attn:`, phone, email | See below |
| `ps_rfq_suppliers(doc)` | One party block per supplier the RFQ is addressed to | An RFQ names its suppliers in a child table |
| `ps_charge_rows(doc)` / `ps_tax_rows(doc)` | Splits the taxes table into billable-expense lines and real tax | See below |

**The party block walks four records.** A document carries a snapshot of its party's
address and contact, but on this site it is mostly empty: `address_display` is on 17 of
230 Purchase Orders, and `contact_mobile` / `contact_email` are blank on every Purchase
Order and all but 12 of 1,629 Sales Invoices. The numbers exist — in this app's own
fields (`Contact.custom_email`, `custom_mobile_number`, `custom_phone_number`;
`Supplier.custom_phone_number` / `custom_email`; `Customer.custom_accounts_phone_number` /
`custom_accounts_email_address`), which ERPNext's `get_contact_details` never reads. So each
value takes the first of: the document, the Contact it names (else the party's primary
contact), the Address it prints, the party's own record. The address falls back to the
document's own Address link, then the party's primary address, rendered through the site's
template. `Attn:` is only ever the contact the document names. A phone or email the address
already prints is not printed twice. Every custom field is checked against the meta before
it is read, and any failure prints what the document itself carries rather than raising.

**The taxes table holds more than tax.** QuickBooks puts a billable expense on an invoice
as a line with no Item, and the sync books each as an `Actual` charge
(`quickbooks_online/core/mapping.py`, `_sales_passthrough_charges`): 1,030 rows on 155
invoices, booked to Cost of Goods Sold (the material) and Income (its markup). Printed as
taxes they sat under Subtotal, up to 98 deep. `ps_charge_rows` returns those — `Actual`
rows on a non-Tax account — and the sales formats print them as lines under **Billable
expenses**; `ps_tax_rows` returns the rest, labelled without the ` - SF` company suffix
and the ` - Inactive` marker QuickBooks' tax codes carry.

## What is on it, and what is not

| Document | Module | Pillar |
|---|---|---|
| Quotation, Sales Order, Sales Invoice | `enhancements_core/setup_sales_print_formats.py` | neutral |
| Purchase Order | `enhancements_core/setup_print_formats.py` | neutral |
| Material Request, Request for Quotation, Supplier Quotation, Purchase Receipt, Purchase Invoice | `enhancements_core/setup_procurement_print_formats.py` | neutral |
| Maintenance Record Print | `fixtures/print_format.json` via `ps_*` | Service |
| Contracts (all eight templates) | `project_enhancements/contract_style.py` + the `Project Contract Print` fixture CSS | by template: owner / architect / SOW / MSA → Build, maintenance → Service, rental → Rent, NDA and employee → neutral |
| Project Brief | `public/js/project_enhancements/project_brief.js` | the job's leading stream: Design, Build (and Products), Service, Events → Rent |
| Training Certificate | `training/setup_print_formats.py` | neutral |
| Trip Sheet (Travel Trip) | `travel_management/setup_print_formats.py` + `travel_management/print_formats/trip_sheet.html` | neutral |
| Crew Qualification Roster, Supplier Pickup List (report sheets) | the report's `.html` beside it | neutral, **without the wordmark** |
| Knowledge Article, and a version's preview | `knowledge_base/setup_print_formats.py` + `knowledge_base/document.py` | **none: the register's templates** (see below) |

**Contracts are a third door.** The chrome cannot go into the agreement body — a signed
contract prints its frozen `agreement_html` snapshot, and chrome inside it would never
reach one signed before it existed — so `contract_style.letterhead_html()` emits the
stripe, the wordmark, the pillar eyebrow *and* the `@font-face` inside the one
`.ct-letterhead` element the stylesheet already anchors on, and `wrap()` picks the
pillar from the document's `template_key`. The `Project Contract Print` fixture CSS
carries the rest (sans body, display-face titles and section heads, ruled tables, black
signature ink) and is published to all four surfaces by `_contract_css()`.

**The Project Brief is rendered in the browser**, so it carries a *copy* of the pillar
records and loads the wordmark and the font by raw `/assets` path — both files are
immutable by content, so the one-year cache on raw paths cannot serve a stale one.
`tests/test_print_style.py` holds the copy equal to `print_style.PILLARS`; the print window
waits for `document.fonts.ready` before it prints and forces `print-color-adjust: exact`
so the stripe survives the browser's print dialog.

**The report sheets are a fourth door, and they leave the wordmark out.** A report's
`.html` print sheet is compiled in the browser by frappe's microtemplate and framed by
`print_template.html`, which prints the chosen Letter Head *above* the sheet — so a
wordmark in the sheet would be a second logo. The sheets carry the stripe, the eyebrow, the
display-face title, ruled tables and the closing stripe, written as static CSS in the
tokens (a test holds every hex to the palette), with the font by relative `/assets` path:
the desk print window resolves it against the site and the PDF route makes it absolute in
`scrub_urls`. Microtemplate's two traps apply to the chrome too: no double brace anywhere
in the file, comments included, and no apostrophe in the markup, which is why the CSS
quotes its font names with double quotes.

**The Trip Sheet reads a Jinja global, not the document** (v1.548.0). Every money field on
Travel Trip is permlevel 0 and the Employee role may print a trip, so a template that read
`doc.*` would print costs on a crew member's copy. `trip_sheet.html` passes `doc` to
`ee_trip_sheet` (`api/travel.py`) and prints only what that returns: the cost total appears
only on a travel coordinator's whole-trip sheet printed in a web request, never on an emailed
copy (the email queue renders an attachment later as Administrator). It builds from the trip
as saved, loaded again by name, never from the `doc` it is handed, which the print view can
take as JSON from the browser. It tightens the chrome's cell padding to
`3px 6px` (a later `!important` in the same style attribute wins), prints the crew as one
facts row (`ps_facts_open(False)`) when everyone is on the trip's dates, and names only the
hotel on a check-in, whose address is under "Who to call": padding alone left a five-day,
four-person, two-hotel trip at two full pages and a third holding only the "Printed" line
and the footer. Measured in
headless Chrome, it now fits two Letter pages (2026-09-27; the travel README's *Layout* has
the numbers). Its links name `pdf_generator=chrome`, because v16's
`download_pdf` uses wkhtmltopdf when a request names no generator, whatever the format says.
It is Travel Trip's default print format, but not through a fixture as the sales and
procurement defaults are: `setup_print_formats._make_default` sets it after the upsert, once
the format exists, because a default naming a missing format makes the desk drop "Standard"
from the Print menu (see the travel README's *The Trip Sheet*). Standard stays selectable.

Everything the app prints is now on the chrome, with one deliberate exception.

**Knowledge base articles follow the company register's templates instead** (v1.569.0). An
article is a controlled document of the register (POL-0002 Policy, POL-0003 Process, POL-0004
SOP), and the operations manager asked for it to print, preview and show "as the templates in the google drive"
(2026-09-30). So `knowledge_base/document.py` draws the templates' own look (Arial, the sapphire
title, the grey owner-and-group row, numbered sections, the Revision History, the logo over the
Confidential line), and shares only `print_style.logo_svg` with the chrome. It keeps this
document's rules: print-safe CSS with no flex or grid, and cell geometry `!important` on
selectors more specific than `.print-format td`. See the knowledge base README, "The document:
print, preview and the form".

## Before you push

Each suite installs its own `frappe` stub, so run them one process at a time, as CI does:

```bash
python -m unittest erpnext_enhancements.tests.test_print_style -v
python -m unittest erpnext_enhancements.tests.test_print_lookup -v
python -m unittest erpnext_enhancements.tests.test_sales_print_formats -v
python -m unittest erpnext_enhancements.tests.test_purchase_order_print_formats -v
python -m unittest erpnext_enhancements.tests.test_procurement_print_formats -v
```

`test_print_style` renders the Maintenance Record Print fixture against sample records —
per-site and single-feature, signed and unsigned, with an out-of-range reading, with
every table empty — because nothing else compiles a fixture's html before a customer is
holding the PDF. The format suites render every Sapphire format with the real `ps_*`
helpers. The sales suite renders under `StrictUndefined`, against a document stub that
raises on a field the doctype lacks on production, and checks the sums: the Amount column
adds up to Subtotal, and Subtotal − Discount + taxes to the total — including a document
with no tax rows, whose discount ERPNext's own `before_print` flips negative before the
template sees it. Before v1.535.0 a discounted invoice subtracted its discount twice
(Subtotal printed `net_total`, which is already net of it) and nothing noticed. The
Purchase Order and procurement suites use Jinja's default `Undefined` against a
permissive stub, so they do not catch a template that reads a missing field.
