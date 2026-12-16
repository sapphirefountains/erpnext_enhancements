# `www/` — standalone web pages (Time Kiosk, Wall Display, traveler itinerary, feedback, marketing, Stock Scan)

Several standalone web pages live here, separate from the heavy desk app:

- the **Time Kiosk** at **`/kiosk`** — installable PWA for technicians, chrome-free (most of this README);
- the **Wall Display** at **`/wall`** — read-only project/TV dashboard, chrome-free (see below);
- the **traveler itinerary** at **`/itinerary`** — chrome-free, and since v1.549.0 a home-screen app that still opens offline, with its own service worker scoped to `/itinerary` (see [its section below](#itinerary--traveler-itinerary-page));
- the **travel guidelines** at **`/travel_guidelines`** — the company travel policy document, login-gated, standard website chrome (`travel_guidelines.py` + `.html`; static content with "In the system" callouts mapping each policy rule to the Travel Management flows). Linked from the Travel workspace shortcut, the `/itinerary` footer, and the trip-booked/traveler-added emails.
- the **email preferences page** at **`/email-preferences`** (v1.931.0) — public, opened from the
  Unsubscribe link in a campaign email's footer (`email_preferences.py` + `email-preferences.html`).
  Opening it changes nothing, because mail filters open every link to scan it; its one button
  POSTs to `marketing/email_campaigns/unsubscribe.confirm`. The link's signature is the only
  authority. See [`docs/email-campaigns.md`](../../docs/email-campaigns.md).
- the **fountain move intake form** at **`/fountain-move`** — the public, guest-accessible Cactus & Tropicals intake form (`fountain_move.py` + `fountain-move.html`; note the underscored controller — see [Controller filenames](#controller-filenames-hyphens-are-silently-fatal)). See [its section below](#fountain-move--public-intake-form).
- the capture widget's recorder (`capture.bundle.js`, WI-079 slice 2) is included by exactly
  five templates here: `kiosk.html`, `feedback.html`, `itinerary.html`,
  `travel_guidelines.html` and `stock-scan.html`. Each sets `window.EE_CAPTURE` (surface, user,
  CSRF token, the panel's hashed URL) first in its script block. Two have no floating launcher
  (`launcher: false`) and draw their own "Report a problem" instead: the kiosk in its Settings
  tab, Stock Scan in its header (the button would sit on Scan). No other page loads any capture
  code, and `tests/test_feedback_capture_surface.py` fails the build if one does, or if a page
  without the launcher has no door of its own
  ([`public/README.md`](../public/README.md), `capture/`);
- the **feedback SPA** at **`/feedback`** — employee bug/feature intake and the reviewer's
  queue ([ADR 0010](../../decisions/adr/0010-employee-feedback-to-tasks.md)), chrome-free and
  login-gated (`feedback.py` + `feedback.html`; front end in
  [`public/js/feedback/`](../public/README.md), server surface in
  [`api/feedback.py`](../api/README.md)).

  **It serves a whole URL subtree** (so does `/marketing`, below, the same way). `hooks.py` carries
  `website_route_rules = [{"from_route": "/feedback/<path:feedback_path>", "to_route": "feedback"}]`,
  so a hard refresh at `/feedback/request/ER-YYYY-NNNNN` — the URL every notification this
  feature sends links to — renders this same shell and the bundle routes itself from
  `location`. The server does not parse the path: a server that parses it is a second router
  to keep in step with the first. (The rule list held a second entry, `/chat/<path:chat_path>`,
  until [ADR 0011](../../decisions/adr/0011-retire-google-chat-and-coworker-chat.md) retired
  the chat SPA in v1.426.0; both notes here were learned on it.)

  **The `website_404` trap comes with that rule.** Loading a deep link *before* the rule
  shipped caches that URL in Frappe's `website_404` cache until Redis is flushed. A full
  deploy FLUSHDBs Redis and clears it; a hotfix without a restart does not. Do not advertise
  the route before the deploy carrying it has landed.

  **There is deliberately no feature gate in the controller.** It ships live: anybody who can
  sign in can file. `Product Feedback Settings.paused` stops new *submissions* and is enforced
  in `api.feedback.submit_request`, not here — pausing intake should still let people read what
  they already filed and let a reviewer finish the queue, and a page that 404'd on pause would
  take both away.
- the **marketing app** at **`/marketing`** (TASK-2026-01487, v1.515.0): the calendar, composer,
  media library and approval queue for social posts, chrome-free (`marketing.py` +
  `marketing.html`; front end in [`public/js/marketing/`](../public/js/marketing/README.md),
  server surface in `marketing/publish/spa.py` and `approval.py`). A second
  `website_route_rules` entry, `/marketing/<path:marketing_path>`, serves the subtree exactly as
  `/feedback`'s does, with the same `website_404` trap. **Unlike `/feedback` it is gated:** a
  signed-out visitor is sent to log in and back to the same path, and a signed-in one without
  Marketing Team, Marketing Manager or System Manager gets a 403. There is no "publishing is off"
  gate: writing and approving posts while publishing is switched off is how the team gets ready.
- the **Stock Scan page** at **`/stock-scan`** (v1.521.0): scan the QR label on a location,
  then take parts, receive stock or put it away with − / + and Save. Chrome-free, phone-first,
  gated to the stock roles (`stock_scan.py` + `stock-scan.html`; front end in
  [`public/js/stock_scan/`](../public/README.md), server surface in
  [`api/stock_scan.py`](../api/README.md)). **A query string, not a route rule** — see
  [its section below](#stock-scan--the-stock-scan-page).
- the **warehouse QR labels** at **`/warehouse-labels`** (v1.521.0): a printable sheet of those
  labels, one per stock-holding warehouse, server-rendered (`warehouse_labels.py` +
  `warehouse-labels.html`). See [its section below](#warehouse-labels--printable-qr-labels) —
  it has print settings that are not optional.
- the **rack QR sheet** at **`/rack-qr-sheet`** (v1.831.0): one printed page per rack, every shelf's
  Stock Scan code with its position, to hang beside a rack (`rack_qr_sheet.py` + `rack-qr-sheet.html`).
  See [its section below](#rack-qr-sheet--one-printed-page-per-rack-v18330).
- the **customer's account home** at **`/my-account`** (portals step 1, v1.869.0): the portal home since then (Portal Settings `default_portal_home`), so an emailed sign-in link lands here. A guest is sent to `/login?redirect-to=/my-account`, staff to the Desk (`/` resolves to the portal home for every user). A customer sees their own submitted invoices (from Accounts' cut-off, with PDFs and a link to `/pay`), orders, maintenance visits and rentals; no projects yet. Server-rendered, no script and no form (`my_account.py` + `my-account.html`; the data is `portals/customer.py`, see [its README](../portals/README.md)). Since portals S1 an account linked only to a Supplier goes on to `/supplier`, and one that is both gets a Quote Requests link;
- the **supplier's quote requests** at **`/supplier`** (portals step S1): the submitted Requests for Quotation sent to the signed-in account's Suppliers (found through Contact links), and `?rfq=` opens one with an answer form: a price on every line, an optional lead time and note per line, an optional quote reference and "prices good until" date. Sending it posts once to `portals.supplier.answer_request`, which makes one draft Supplier Quotation for purchasing to review. A guest is sent to sign in (query kept), staff to the Desk; a request that is not theirs reads like one that does not exist. `supplier.py` + `supplier.html`, CSRF token set by the controller; the data and every rule are in `portals/supplier.py` (see [its README](../portals/README.md));
- the **customer rental portal** at **`/rentals`** (v1.565.0): the signed-in customer's rentals, with `?booking=` opening one (schedule, what is booked, invoices paid on `/pay`, site-prep and change-request forms). Login-gated: a guest is sent to `/login?redirect-to=` this page, query kept. Every lookup is ownership-checked in `asset_management/rental_portal.py` (`rentals.py` + `rentals.html`);
- the **public rental request form** at **`/rent-a-fountain`** (v1.565.0): guest-accessible, 404s unless `Rental Settings.public_request_form` is ticked, with Turnstile and a honeypot; submits through `asset_management/rental_requests.submit_request` (`rent_a_fountain.py` — note the underscored controller — + `rent-a-fountain.html`);
- **the customer portal's look** (custom pages S6a, v1.679.0; `/my-account` joined in v1.869.0): `/pay`, `/pay-card`, `/rentals` and `/rent-a-fountain` replace the website navbar with one shared nav bar (`templates/includes/sf_portal_nav.html`: Pay Invoices, My Rentals, Rent a Fountain while the form is on, Sign in/out, and never a Desk link), link `sf_tokens.bundle.css` then `sf_portal.bundle.css` through `bundled_asset`, and are pinned light (`templates/includes/sf_portal_light.html`). Presentation only: `tests/test_customer_portal_polish.py` pins each page's inline script by SHA-256, so a change to the payment code cannot ride along with a style change;
- the **Review Room** at **`/review`** (WI-079 slice 5, ADR 0016): the design review app, a full-screen website page rather than a Desk page. Staff only — a signed-out visitor is sent to log in and back, a Website User is refused. A third `website_route_rules` entry, `/review/<path:review_path>`, serves the subtree as `/feedback`'s does, so a hard refresh at a deep link renders the same shell (`review.py` + `review.html`; server surface in `api/design_review.py`);
- the **training preview workbench** at **`/training_preview`**: a dev-only harness that boots the real learner `TR.Player` against a canned in-memory transport, for checking states that are hard to reach (completion, quiz review, empty catalog). Restricted to System Manager, Training Manager and Training Author, plus any developer-mode site; everyone else gets a 404. Not a learner surface and never linked from one (`training_preview.py` + `training_preview.html`).

This folder is each app's *shell* (page controller, HTML, service worker where applicable); front-end logic lives in [`public/js/kiosk/`](../public/README.md#kiosk-pwa-front-end) / `public/js/wall/` / `public/js/travel/` and the server endpoints in [`api/`](../api/README.md).

## Controller filenames: hyphens are silently fatal

Frappe locates a page's controller from the **template's** basename, replacing
hyphens with underscores (`frappe/website/page_renderers/template_page.py`):

```
www/stripe-return.html   ->  frappe imports  www/stripe_return.py
```

A controller named `stripe-return.py` is therefore **never imported**, and its
`get_context()` never runs. Nothing raises. The template still renders — just with
every context variable undefined, silently taking whichever branch that implies.

**This is not hypothetical: `www/stripe-return.py` never executed until v1.159.10.**
Every Stripe Checkout return, including cancellations, rendered "Thank you! Your
payment is being processed", because `outcome` was undefined so `outcome == "cancel"`
was false. A customer who deliberately cancelled was told their payment was going
through.

The **route** comes from the template, so a hyphenated URL is perfectly fine — the
public path stayed `/stripe-return` through the fix. Only the `.py` needs
underscores. An earlier revision of this README claimed the opposite (that a
hyphenated route required a hyphenated filename); that was wrong, and it is what
let the bug survive review.

`scripts/check_www_controllers.py` enforces this in CI so it cannot regress.

## Wall Display (`/wall`)

A 24/7 wall/TV portfolio display ported from Triton's DashboardView: morning briefing band (today's tasks / overdue / today's schedule), auto-rotating per-project task-completion carousel (top-10 ranked projects, SVG donut), Open-Meteo weather chip. Dark, flat, perf-lite by construction (no backdrop-filter/animations — Pi-friendly).

```
www/wall.py             controller — guest→login redirect, staff-role gate, boot payload
www/wall.html           chrome-free shell — injects WALL_BOOT/WALL_BUILD, loads wall.css/app.js (?v= busted)
www/wall-sw.js          service worker — kiosk-sw minus the geo queue: offline shell + last-good data
public/js/wall/app.js   vanilla renderer: band, carousel, donut, weather, clock
public/css/wall/wall.css
api/task_dashboard.py    get_wall_dashboard_data (task-dashboard payload + task_stats + settings + deploy_version)
```

- **Auth**: sign the TV in once with a dedicated user holding only the **Wall Display** role (`patches/seed_wall_display_role`, `desk_access = 0`). The data endpoint role-gates then fetches permission-free, exactly like the Task Dashboard block. A 401/403 on refresh reloads the page, which bounces through `/login?redirect-to=/wall`. Raise `session_expiry` in System Settings so the Pi isn't re-logging in weekly.
- **Deploy pickup, two belts**: (1) the SW is registered as `/wall-sw.js?v=<deploy token>` and re-checked every 60s; a new worker taking control reloads the page immediately (nothing to protect on a display). (2) Every data refresh carries the server's `deploy_version`; a mismatch with `WALL_BUILD` reloads even if the SW never installed.
- **Its `activate` deletes only its own older caches** (`wall-display-<old token>`, v1.549.0). It used to delete every cache on the site but its own, which also wiped the kiosk's shell and the traveler itinerary's offline copy on any browser that opened `/wall`. `tests/test_kiosk_service_worker.py` pins the prefix check for both root-scope workers.
- **Settings** (ERPNext Enhancements Settings → Wall / TV Display): rotation seconds, data refresh seconds, weather toggle + coordinates/label (defaults: Bountiful UT).
- **Donut semantics**: `Completed` + `Invoiced` count as done; `Canceled`/`Cancelled`/`Template` are in neither slice.

## `/stock-scan` — the Stock Scan page

The phone page a warehouse QR label opens: the items at that location, a − / + stepper, Save,
**Scan next**. What each save posts, and why, is in
[`inventory_enhancements/README.md`](../inventory_enhancements/README.md#the-stock-scan-page);
this section is the shell.

```
www/stock-scan.html               chrome-free shell — theme script first, bundled css, capture recorder, boot payload, bundled js
www/stock_scan.py                 controller — guest → login (query kept), role gate, boot via api.stock_scan.boot_payload
public/js/stock_scan.bundle.js    entry: mounts StockScanApp on #ee-stock-scan-root
public/js/stock_scan/             app.js (state machine), nav.js (Back/Forward, pure), scanner.js, transport.js, logic.js (pure), ui.js, dom.js, lib/jsQR
public/css/stock_scan.bundle.css  --ss-* tokens: light, then two identical dark blocks
api/stock_scan.py                 every endpoint the page calls (transport.js's M map)
inventory_enhancements/bin_assignments.py   Move to… / Remove from this bin / the Boneyard (transport.js's BIN map, v1.692.0)
```

- **The shell is the `/feedback` one.** It extends `templates/web.html` with the chrome blocks
  emptied, loads its CSS and JS through `bundled_asset()` (content-hashed — a raw `/assets` path
  is served year-immutable, so an edit never reaches a phone that already cached it), and hands
  the boot over as `window.EE_STOCK_SCAN_BOOT` (`| tojson`). `no_cache = 1`: the render carries
  the caller's name and recent saves. The theme script (`localStorage.ee_ss_theme`) runs first in
  `head_include`, before the stylesheet, as the kiosk's does. No Vue, no `frappe.*` and no
  `innerHTML` under `public/js/stock_scan/`: item, supplier and job names are data.
- **The gate.** A signed-out visitor goes to `/login?redirect-to=<full path>`, and `full_path`
  keeps the query string — a technician whose session lapsed scans a bin, logs in, and lands on
  that bin. Signed in without a stock role (`stock_scan_rules.SCAN_ROLES`) is a 403. The scanned
  location is resolved server-side into the boot (`boot_payload`), so the first screen costs no
  second round trip on a warehouse's phone signal.
- **Why a query string (`?w=`), not a path.** A path would need a `website_route_rules` entry and
  bring the `website_404` trap described under `/feedback` above — and these URLs are *printed*:
  stuck on shelves months ahead and scanned whenever, including in the minutes before a deploy
  that would have added the rule. A query string needs no rule at all. The keys (`w`, `item`,
  `loc`) stay clear of the request keys Frappe consumes before a page sees them — `sid`,
  `csrf_token`, `cmd`, `usr`, `pwd`.
- **The URL never changes while the page runs, but Back and Forward work.** iOS Safari asks for
  camera permission again when the URL changes, so a page that routed would re-prompt at every
  bin. Navigation is an in-memory back stack, and every view has a visible back link; `nav.js`
  mirrors it into browser history entries that carry **no URL** — every call is
  `pushState(state, "")` / `replaceState(state, "")`, nothing else in the client may call either,
  and `tests/test_stock_scan_surface.py` fails the build on a third argument. The rules:
  - the document's first screen is stamped onto the entry the phone opened (`replaceState`), so
    Back from it leaves the page as it always did — nothing traps Back;
  - a screen the person asked for is a new entry; one the page opened by itself (a scanned bin
    holding one item) replaces the entry it came from. Push only from a tap: Chrome's Back
    button skips an entry a page added without a user tap, and a camera read is not a tap;
  - a sheet (the camera is one) pushes one **marker** entry inside the tap that opens it, so
    the phone's Back closes the sheet instead of leaving the screen. A sheet closed from its ×
    steps back off its marker; one that closed into a navigation (a scan, a search pick) hands
    the marker's entry to the screen that lands. Sheets opened over a sheet (the camera or the
    location search over **Move to…**, v1.692.0) share its one marker, so Back closes the stack;
    a save that takes an item off its bin returns to the bin's list by stepping back onto it or
    replacing the item's entry, never by pushing one;
  - screens live in memory, keyed by an id in `history.state`; item and supplier names never go
    into `history.state`, which browsers write to disk. An entry the page did not write (a
    reload's, the report form's) is never restored from: the page stays put and re-stamps it.

  A reload still returns to the location in the URL — the label the phone's camera app opened —
  not to the last bin scanned in the page. **The off switch is a settings box, no deploy
  needed:** Inventory Scanner Settings → "Turn Off Browser Back on Stock Scan"
  (`stock_scan_disable_browser_back`, v1.534.0). Ticked, the boot sends
  `settings.browser_history: 0`, the page writes none of its **own** entries (screens and sheet
  markers) and runs on its in-memory stack alone, as before; and the template sets
  `EE_CAPTURE.history: false`, so the report form pushes no entry either
  (`capture/panel.js` `wantsHistoryEntry`). It is the fix if an iPhone ever re-prompts for the
  camera because of an entry. `BROWSER_HISTORY` in `app.js` is the same switch for the page's
  own entries as a one-line code change. Check on a real iPhone (Safari and a home-screen
  install): open a label, scan three bins in the page, Back twice, Forward once, scan again —
  one camera prompt in total; then open "Report a problem", Back out of it, and scan again.
- **"Report a problem"** (the capture panel, WI-079) is a header button on every view, beside the
  job chip. The template sets `launcher: false` because the floating launcher would sit on Scan;
  `app.js` opens the panel through the `window.ee_capture` global as surface `web` (the bundle may
  not import the recorder) and says what to do if it does not open. The panel pushes and removes
  its **own** history entry and answers the phone's Back itself ("Discard this report?"), so the
  page adds no marker for it and ignores `popstate` while it is open. Opening it drops a lookup
  still loading, whose screen would otherwise land under the form, and from the tap until the
  form closes the page opens no sheet and starts no navigation (`reportBusy`): the form
  downloads on first use, and a camera opened under it on a slow connection would keep
  decoding, navigate under the form and take the letters typed into it. What a report carries from
  here: the path `/stock-scan` (never the `?w=` query), the recorder's scrubbed rings, and
  `registerCaptureState` codes and counts — view, warehouse, item code, stack depth, sheets open,
  whether a store run is open and how many lines it has — no names, quantities, suppliers, prices
  or jobs. The page is never sent a stock cost; since v1.536.0 it shows store-run prices the
  technician typed, and those stay out of a report.
- **"Bought on a store run"** (v1.536.0; what it posts is in
  [`inventory_enhancements/README.md`](../inventory_enhancements/README.md#bought-on-a-store-run-v15350)).
  `boot.store_run` carries the stores (one per `store_key`, the newest usable Supplier), the
  reasons, the quick-item groups and units, two permissions and the runs still open today; it is
  `None` where store runs are not set up, and then the page is exactly as before. `boot.now` is the
  site's clock: another person's run is offered only while its last line is under three hours old
  by it (`logic.runOffered`), never by the phone's own clock or zone. The non-stock item card's
  *Bought it on a store run* and search's *Not in ERPNext?* ask *Which store run?* when one is open
  (the person's current run first, then *A different store run*), so a trip is one run. A run whose
  every line was undone reopens as a new run's header, prefilled to correct; *Finish* says "Check
  the receipt total" when it is well above the lines plus tax, and a joined run's header shows the
  lines so far against the receipt. Each line
  carries the page's own day (`page_today`), so a page left open overnight is told to reload. The **run
  sheet** is a full-height sheet like Move: a new run's header (store, today or yesterday, the
  receipt photo, the total with tax, the receipt number — drawn once; a store or day tap redraws
  only its own buttons, and a photo landing only its own field), then the line (item or quick item, how
  many, price each before tax, why, the job or "No job: safety or shop"). The **receipt photo** is
  shrunk on the phone (`dom.shrinkPhoto`, 1,600 px JPEG) and sent at once through
  `transport.upload` (XHR for progress; a 403 there can only be a lapsed session and says so);
  there is no `capture` attribute, so a photo already taken can be picked. The **run id** is
  minted once per new run and kept on the app with the header typed so far until a line posts, so
  a retry or a reopened sheet is the same save. The **run bar** sits at the top of every view while
  this phone's run is open; `localStorage` (`ee-ss-store-run:<user>`) holds only which run is
  current and which were finished here — lose it and the run is still offered on the next +.
- **The camera.** `getUserMedia` needs https. The browser's `BarcodeDetector` is used only
  where `getSupportedFormats()` lists `qr_code` (Chrome on Android); everywhere else — every
  iPhone — the vendored **jsQR** decodes frames drawn to a canvas at most 480 px wide, about
  five times a second. jsQR is loaded once, by a plain `<script>`, from `decoder_url` in the
  boot — **not** bundled, because esbuild would inline 130 KB into every page load for the
  Android phones that never need it; a raw `/assets` path is safe for it because the version is
  in the filename and the file is never edited. jsQR folds the options it is given into its
  module defaults, so every call passes the same ones. Every camera track is stopped on close,
  on a hit, when the page is hidden and on `pagehide` — a live track keeps the iOS capture
  indicator lit. The **Type a code** box is also where a Bluetooth or USB scanner gun's
  keystrokes and Enter land. The Desk count page (`inventory_scanner_audit`) got the same jsQR
  fallback in the same release, through `frappe.require`.
- **A retried save does not post twice.** The page mints a `client_ref` per intended save and
  resends the same one after a network failure or timeout, a proxy 502/503/504, or a 409 (the
  same reference still being posted by an earlier attempt) — `logic.mayHaveSaved` — so the
  server returns the first save instead of making a second; any other refusal (nothing saved)
  or a change to what the save would post (`logic.saveKey`: quantity, item, location, order
  line, job) mints a fresh one. Walking to another screen and back keeps it. The server half is
  in the inventory README.
- **Tests** (bench-free): `tests/test_stock_scan_surface.py` (the endpoint surface, the shell,
  the controller, the two-argument history rule, the Back and report wiring),
  `tests/test_stock_scan_theme.py` (the three-way theme, cloned from the kiosk's) and
  `scripts/test_stock_scan_client.mjs` (the pure `logic.js`, the transport's error extraction
  against the same parse vectors as the Python rules, `nav.js` driven against a fake session
  history that refuses any call with a URL, and the real `app.js` on a small fake DOM for the
  report form's sequences: nothing opens or navigates under it while it loads or is open).

## `/rack-qr-sheet` — one printed page per rack (v1.831.0)

`rack-qr-sheet.html` + `rack_qr_sheet.py` (underscore, so Frappe imports it). Every shelf's Stock Scan
code with its position, Shelf 1 at the top, one Letter page per rack, to laminate and hang beside a
rack whose shelves cannot take a sticker. `?w=<group>` (repeatable); a group whose Warehouse Map box is
a Room prints each rack in it. Server-rendered, `no_cache`, the labels page's roles and login
redirect; the only script prints. The Warehouse form's **Rack QR Sheet** button opens it. The rules
are `inventory_enhancements/rack_sheet_rules.py`; see the inventory README's *The rack QR sheet*.

## `/warehouse-labels` — printable QR labels

A sheet of QR labels, one per warehouse that can hold stock (a leaf, not disabled, not
Transit), each encoding that warehouse's `/stock-scan?w=` URL. Server-rendered: every QR code
is an inline SVG drawn by `inventory_enhancements/qr_svg.py`, so what prints is exactly what the
preview shows and nothing needs a script to put a code on paper. The small inline script only
paginates — leaves the first `skip` cells blank on a part-used sheet, drops locations unticked
in the list — and calls `window.print()`.

- **Who and what.** Signed-out visitors go to log in and come back; signed in, the stock roles
  plus Item Manager (`stock_scan_rules.LABEL_ROLES`). Query: `under=<group warehouse>` (only the
  locations beneath it — the group Warehouse form's **Print QR Labels**), `w=<name>` repeatable
  (exactly these — a location's **QR Label** button; wins over `under`),
  `size=avery-5160|avery-5163|thermal-2x1`, `skip=<n>`.
- **Print settings are part of the product.** Print from desktop Chrome or Edge (only Chromium
  honours `@page` size reliably). **Scale 100%** ("Actual size" / Custom 100 — not "Default" or
  "Fit to printable area"), **Margins None**, headers and footers off. The sheet geometry
  already carries the label stock's own margins (`stock_scan_rules.LABEL_PRESETS`), so any
  margin the browser adds shifts every label off its die-cut. For a label printer, define a
  2 × 1 in stock in the printer driver and pick it as the paper size.
- **The Bootstrap print trap, and why "Default" scale is wrong.** Frappe's website stylesheet
  compiles the whole of Bootstrap 4.6.2 (`frappe/public/scss/website/index.scss`), and
  Bootstrap's print partial — `$enable-print-styles` defaults on and Frappe never turns it off —
  adds, inside `@media print`, `@page { size: a3 }` and `min-width: 992px !important` on both
  `body` and `.container`. The page's own `@page` comes later in the cascade and wins the paper
  size. The `min-width` does not lose on its own: a 992 px minimum on an 8.5 in (816 px) page is
  wider than the paper, and at "Default" scale Chrome shrinks the whole sheet to fit that width
  (816 / 992 — roughly 82% on Letter; worse on a 2 in thermal label), so every label misses its
  die-cut. A www page that prints exact geometry has to reset `min-width: 0 !important` on
  `body` and `.container` in its print CSS, and still says Scale 100% next to the Print button.

---

The rest of this README covers the **Time Kiosk**.

## How the pieces fit

```
www/kiosk.py                 Frappe web-page controller — auth gate + boot payload
www/kiosk.html               chrome-free app shell — inline theme script, manifest, css, the seven scripts
www/kiosk-sw.js              service worker (root scope) — precache, offline, IndexedDB geo queue, Background Sync, stats
www/kiosk-manifest.json      PWA web manifest — name, icons, minimal-ui/standalone display, light-palette colours

public/css/kiosk/kiosk.css   the whole visual layer: --tk-* tokens (light + two identical dark blocks), hero, tabs, sheets
public/js/kiosk/ui.js        KioskUI — theme, bottom sheets (ask / askText), toasts, node builder, formatting
public/js/kiosk/geo.js       KioskGeo — watchPosition + heartbeat + anchorFix, fix_source, diagnostics, SW stats
public/js/kiosk/myday.js     My Day tab — 14-day strip, the day's intervals, correction requests
public/js/kiosk/photos.js    Photos tab — own job photos by day and job, range chips, full-screen viewer
public/js/kiosk/map.js       Map tab — own trail on Google Maps (shared EEGoogleMaps loader), theme-aware
public/js/kiosk/settings.js  Settings tab — theme control, tracking diagnostics + fix-it guide, install, refresh
public/js/kiosk/app.js       state machine, the Clock tab, every clock-event sheet, photo queue, SW loop, tab bar
api/time_kiosk.py            get_kiosk_bootstrap, log_time, get_my_day, get_shift_summary, log_geolocation_batch, …
api/kiosk_photos.py          get_my_photos, photo_thumbnail (the Photos tab; outside the worker's api.time_kiosk prefix)
```

- **`kiosk.py`** — `get_context()` is an auth gate (guests redirect to `/login?redirect-to=/kiosk`); for signed-in users it calls `api.time_kiosk.get_kiosk_bootstrap()` and passes `boot_json` (employee / current interval / settings / CSRF, printed through `utils.script_json`), `csrf_token`, and `deploy_version` (the per-deploy cache-bust token — mtime of `sites/assets/assets.json`, i.e. new on every `bench build`; app-version fallback) to the template. `no_cache = 1` forces a fresh per-user render.
- **`kiosk.html`** — extends `templates/web.html` but renders chrome-free. The first thing in `head_include` is an inline theme script (below), **before** the stylesheet; then the manifest, theme-color / Apple / standalone meta, touch icon, `css/kiosk/kiosk.css`, and at the end of the body the seven scripts in order `ui.js`, `geo.js`, `myday.js`, `photos.js`, `map.js`, `settings.js`, `app.js` — every mutable asset URL carries `?v={{ deploy_version }}` because raw `/assets` are served with a 1-year immutable Cache-Control (icons stay unversioned: content never changes); injects the boot payload as `window.KIOSK_BOOT` / `window.KIOSK_CSRF` / `window.KIOSK_BUILD`. `app.js` renders into `#kiosk-root` and registers the service worker as `/kiosk-sw.js?v=<KIOSK_BUILD>`. Every js/css URL here must also be in the worker's `PRECACHE` — `tests/test_kiosk_frontend.py` checks both directions, and that every `api.time_kiosk.<name>` the scripts dial is a whitelisted def.
- **`kiosk-sw.js`** — root-scope service worker:
  - **install** → precache the app shell (`PRECACHE`, with `cache: 'reload'` + the `?v=` suffix so the immutable HTTP cache can't feed stale bytes) + `skipWaiting`.
  - **activate** → delete this worker's own older caches (names starting `time-kiosk-` other than `CACHE`) + `clients.claim`. Before v1.549.0 it deleted every cache on the site but its own, which wiped the traveler itinerary's offline copy (`itinerary-sw.js`) at every deploy on any phone that also opened `/kiosk`; `tests/test_kiosk_service_worker.py` pins the prefix check now.
  - **fetch** → network-first for `/kiosk` navigations (cached-shell fallback); network-first with last-good fallback for the kiosk's own GET APIs, **kept per person** (below); only a real page is kept for `/kiosk`; cache-first-with-background-refresh for **exactly the `PRECACHE` list** (the kiosk's shell + the manifest) and nothing else — it is a root-scope worker, and `tests/test_kiosk_service_worker.py` pins that it never answers for the app's asset root. The shared Google Maps loader is deliberately **not** precached (see Map below).
  - **what it keeps, for whom, and when it forgets** (v1.753.2) → until then every `api.time_kiosk.*` GET was kept under its URL alone, so on a shared phone the next technician, offline, saw the last one's My Day, history, correction requests and Map trail, and the kept `/kiosk` page (which carries its person's boot payload) outlived every sign-out. Now, following the itinerary's pattern:
    - **The offline marker** (`workforce/kiosk_offline.py`): `kiosk.py` sets the `ee_kiosk_key` cookie (an HMAC of the user, never the email; 30 days, `Path=/`, `SameSite=Lax`, readable by the page) and puts the same key in the boot as `offline_key`. Every sign-out removes it (`on_logout`), and so does a sign-in as anybody else (`on_login`), by any route: the password form, `POST /` with `cmd=login`, and the GET ones, `login_via_google` (how Sapphire signs in) and `login_via_key`, which all reach `post_login`.
    - **The page decides** (`app.js`): a page whose `offline_key` is not the cookie's (a kept copy served offline after its person signed out, or after their session ran out and somebody else signed in) draws nothing of theirs, shows **Signed out**, and posts `forget` to the worker. Every kiosk call names the marker in `X-Kiosk-Key` while the cookie still holds it, and nothing otherwise.
    - **The worker keeps per marker** (a `__kiosk_key` parameter on the cache key, never sent to the server), and only when the server's echo of `X-Kiosk-Key` (`after_request`, `kiosk_offline.stamp_response`) names the same person: a stale window claiming Pat while the session is Sam's keeps nothing. Offline it replays only the answer kept for the marker the asking page names; a call that names nobody is neither kept nor replayed. Keeping an answer for somebody new deletes everybody else's.
    - **Forgetting.** A **sign-out** (desk's `POST /api/method/logout`, the `/logout` page's `POST /` with `X-Frappe-CMD: logout`, `web_logout`, `/api/v2/method/logout`, or Settings → **Sign out**) is passed through and answered unchanged. Before passing it on, the worker uploads what is queued, while the session that owns it still exists (at most 5 seconds). Only when the server **accepted** the sign-out does it delete every kept answer and the kept page, then post `signed-out` to open `/kiosk` windows, which reload into the sign-in page. A sign-out never deletes queued location points: any the upload could not send wait for their own person (below). A sign-out that failed (no signal, a server error) leaves the session and the marker alive, so nothing is deleted. A `/kiosk` load answered with a redirect (only a Guest is redirected) forgets the answers and the page, not the queued points. An **epoch** makes sure nothing fetched before a forget is kept after it, and only a real (200) page is ever kept.
    - **Queued points carry their person, and wait for them.** `geo.js` tags each point with the marker. The worker uploads only the points of the person whose kiosk has the phone now (the `owner` the page last sent in `config`), sent as `offline_key`; everybody else's stay queued, untouched and still tagged, and go up the next time their own person's kiosk configures the worker. **The operations manager decided this on 2026-10-27: "Keep them until the previous person signs in again, then upload them."** There is no expiry. They never leave the phone under anybody else's session, and if the worker is wrong about who has the phone, `log_geolocation_batch` refuses a batch for anybody but the session's user (`other_person`, a transient reject, so the points stay queued) as the backstop. A `config` also sends what that person left queued, so kept points go up when they come back, not only once they next clock in. **The one drop is a phone out of storage**: when IndexedDB refuses a new point (`QuotaExceededError`, which browsers report as the transaction aborting at commit after the put request itself succeeded, so a point is only counted as stored on the transaction's `oncomplete`), the oldest tenth of the queue goes, oldest first by timestamp, and the new point is stored. Reads go through the `owner` index (a flush reads one person's points, a count counts them), so points left by somebody who never comes back do not slow every new point down; Settings' **Queued points** and the sign-out dialog count only the asking person's points (plus any with no marker), never the previous person's. Points queued before v1.753.2 carry no marker and upload as before.
    - **Settings → Sign out** asks first (warning when still clocked in: signing out does not clock out; and saying how many location points and photos have not uploaded yet: points stay on the phone for their person, photos should be left to finish), posts `/api/method/logout`, then reloads; the installed app has no address bar, so this is its only way to hand the phone over. The marker's `Secure` flag follows the request's scheme, as frappe's own cookies do, so a cookie set over plain http is never dropped and the kiosk never refuses itself.
    - **What it is not:** a lock. Any script on the site could send any `X-Kiosk-Key`, and anyone with the phone's developer tools can read Cache Storage. The echo check and the deletes are the control. Answers and the page live in `CACHE`, so a deploy still drops them.
    - **Not covered**: an iPhone home-screen app keeps its own cookies and storage apart from Safari, so a sign-out in Safari does not reach it (it stays signed in there too; Settings → Sign out works inside it). A session that merely **expires**, or is ended elsewhere (*Logout All Sessions*, a password change), sends the phone nothing: offline it still opens that person's kept kiosk until somebody signs in on it or `/kiosk` loads with a signal and is sent to the login page.
    - `scripts/test_kiosk_sw_cache.js` runs the real worker over a stand-in phone and server (every sign-in route, expiry, sign-outs, races, the location queue, a deploy); `scripts/test_kiosk_history.js` runs the page's refusal in the real `app.js`; `tests/test_kiosk_offline.py` covers the marker module, and `tests/test_kiosk_service_worker.py` runs the first harness and pins the seams.
  - **geo queue** → the page posts `config` / `enqueue` / `flush` messages; points persist in IndexedDB (`TimeKioskDB` v3, store `GeoQueue` keyed by `client_id` with an `owner` index, the person's offline marker or `''` for none; v3 gives every older point `owner: ''` in its upgrade; plus a `Meta` kv store for `csrf_token` / `max_batch_size` / `owner`, whose kiosk has the phone), then upload in batches (default 50) to `api.time_kiosk.log_geolocation_batch`. Each point carries `fix_source` (`Watch` / `Heartbeat` / `Catch-up`; `Background` is accepted for a native shell's fixes) and the `client_id` `geo.js` minted when it buffered the point, which is what makes a resend harmless: the server stores a given `client_id` once and returns a repeat in `accepted` without writing it again (v1.907.0; before that the id was sent and ignored, so a retried batch was stored twice). The server echoes `accepted` / `rejected[].client_id`; accepted and permanently-rejected (`invalid_coords`, `low_accuracy`) points are deleted, transient ones stay queued. A failed flush registers a **Background Sync** (`flush-geo`) that re-runs on reconnect.
  - **stats** → a `{type:'stats'}` message with a `MessageChannel` port is answered with `{queued: n}` (how many points are still in IndexedDB) — the Settings tab's "Queued points" line, via `KioskGeo.queuedCount()`.
- **`kiosk-manifest.json`** (JSON, no comments) — `name`/`short_name` "Time Kiosk", `id`/`start_url`/`scope` = `/kiosk`, `display: standalone` with `display_override: ["minimal-ui"]` (Chromium installs get native back/forward/refresh chrome, which walks the kiosk's tabs and sheets — see Views below; on iOS the app runs standalone — there is no in-app back/forward bar any more, the app is single-page with a tab bar, and **Refresh app** lives in Settings), `orientation: portrait-primary`, `theme_color` and `background_color` = the light `--tk-bg` (`tests/test_kiosk_theme.py` pins them to the stylesheet). Icons list **PNGs first** (192, 512, maskable-512) then SVGs — the PNGs satisfy Chrome/Edge installability (see CHANGELOG 0.3.0).

## Theme — light / dark / system

Three modes, **system** the default, chosen in the Settings tab and stored in `localStorage.tk_theme`. The mode is expressed as `<html data-theme="light|dark">`; the attribute is **absent** for system, and `kiosk.css`'s dark palette then follows `prefers-color-scheme`. Mechanics:

- The inline `<script>` at the top of `kiosk.html`'s `head_include` reads the key in a `try/catch` (storage throws in some embedded contexts) and sets or removes the attribute **before the stylesheet is parsed**, so the first paint is already the right palette.
- `kiosk.css` declares every `--tk-*` token in `:root` (light), then again in `@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {…} }` and in `:root[data-theme="dark"] {…}` — two **identical** dark blocks, because a media block and a plain rule cannot share one declaration list. `body` has an explicit background. Same three-way mechanism as `css/training/player.css` (its header explains why honouring only the media query is a bug).
- `KioskUI.theme` (`ui.js`) owns every later change and rewrites `<meta name="theme-color">` from the computed `--tk-bg` on each change **and** on a `matchMedia('(prefers-color-scheme: dark)')` change while in system mode, so the browser chrome never disagrees with the page. The Map tab listens to the same event and re-applies `EEGoogleMaps.mapOptions()`.
- `tests/test_kiosk_theme.py` fails the build if the two dark blocks drift, if a light token has no dark twin (and is not on its allow-list of non-colour tokens), if the theme script does not precede the stylesheet, or if the manifest colours stop matching the palette.

## Views, sheets, diagnostics

Bottom tab bar **Clock · My Day · Photos · Map · Settings**; everything is one page, and every interruption is a `KioskUI` bottom sheet (focus-trapped, `aria-modal`, Escape / backdrop close) — there is no `window.confirm` / `prompt` / `alert` anywhere under `public/js/kiosk/` (`tests/test_kiosk_frontend.py`).

**Browser Back and Forward** walk the tabs and close sheets (`KioskUI.nav`, `ui.js` "History"), and the URL never changes. Every history call is two-argument, because iOS Safari asks for camera and location again when the URL changes and `kiosk-sw.js` serves the offline shell for the exact path `/kiosk`. So a reload lands on Clock, as before. A tab tap pushes one entry, from the tap itself. An open stack of sheets adds one more entry, and each Back closes the top sheet through `close('dismiss')`, the same path Escape takes. Every gate reads that as cancel, so Back on the review sheet, the photo gate or "Why no photo?" posts nothing. The clock state (idle / working / break / day complete) is never an entry, so Back cannot undo or repeat a clock action. The entry the page loads into is replaced, never pushed, so Back from it still leaves the page. A sheet closed from the UI, or replaced by the next one in the same burst, leaves no entry behind: its entry goes with one `history.back()`, and the `popstate` that causes is counted off rather than read as a Back. "Report a problem" pushes and answers its own entry (`capture/panel.js`), and the kiosk leaves `popstate` alone while `ee_capture.isOpen()`. Any entry that is not the kiosk's own is re-stamped with the screen as it is, never interpreted. That covers the panel's leftover entry and entries left by an earlier load of the page. It also covers a kiosk entry the person reached while the panel had the `popstate`, such as a jump several entries back with the panel open. Only a tap adds an entry. Under Chrome's history intervention each push uses up the activation of the tap before it. A push made without one marks every entry of the page skippable, and the next Back then leaves the app from wherever it is. So the kiosk pushes a tab entry only for a tab tap, and when the screen and its entry disagree for any other reason it re-stamps the entry. When Back closes the top of two stacked sheets, the marker's re-push spends the tap that stacked the second sheet. A stack three deep, a `dismissible: false` sheet refusing Back, or a sheet opened by a timer would push without a tap, and none exists today. `scripts/test_kiosk_history.js` drives all of this against the real scripts, with a fake history that models the intervention and counts every push made without a tap. `tests/test_kiosk_frontend.py` runs it. **The off switch is a settings box, no deploy needed:** Time Kiosk Settings → "Turn Off Browser Back in the Kiosk" (`disable_browser_back`, v1.534.0). Ticked, `app.js` never starts `KioskUI.nav` (no `popstate` listener, so sheets push nothing either) and `kiosk.py` hands the report panel `EE_CAPTURE.history: false`, so Back leaves the kiosk again, as before. It exists for iPhones: if one asks for location or camera permission again after a Back, tick it.

- **Clock** — a state-coloured hero (idle / working green / break amber / day complete blue) with the wall clock, elapsed time, project, activity pill, photo count and a tracking chip whose text is reason-specific (`off | ready | on | denied | unavailable | insecure | hidden`). Idle: project picker as a full-screen sheet with **Recent** (`recent_projects`), **Nearest** (by the device's last fix, distance badge) and **All** (search by title or PRJ-#); task picker; activity chips; note; the nearby-visit suggestion card and Today's Visits as before. **Clock In** takes an anchor fix (`KioskGeo.anchorFix` — high accuracy, up to 3 attempts inside ~15 s, never fails) and, when the project has site coordinates, `radius_m > 0`, the fix is outside it and `Time Kiosk Settings.offsite_warn` is on, shows the off-site sheet ("You're 3.2 km from …") before posting `log_time` with `offsite_acknowledged: 1`. **Pause** opens the break sheet (15 / 30 / 45 / 60 / custom / no timer → `break_minutes`); the Break view counts down from `planned_break_minutes` and vibrates/beeps once at zero (in-app only). **Switch** → attachments nudge → picker → confirm sheet → photo gate → maintenance warning (only when leaving the project) → anchor + off-site check → `log_time Switch`. **Clock Out** → `get_shift_summary` review sheet → Confirm → maintenance warning → photo gate (+ skip reason) → attachments nudge → anchor → `log_time Stop` → the **Day complete** screen with "Start another job". Photos/attachments and the maintenance-form link work exactly as before (see `app.js` for the register-before-upload photo queue).
- **My Day** — `get_my_history` (14-day strip, zero days included) and `get_my_day` (totals, one row per interval with tracking-health / off-site / auto-closed / corrected / break / photo badges). A row opens a detail sheet with **Request a correction** (Adjust Times / Change Project / Missed Clock-Out); "Missed an entry?" files a Missed Entry; both go to `submit_correction_request`. The employee's requests (`get_my_correction_requests`) list with status, cancellable while Requested (`cancel_correction_request`).
- **Photos** (v1.752.0) — the job photos the signed-in technician has taken, from `api/kiosk_photos.py`. The operations manager's picks (2026-10-27): a tab of its own, the **last 7 days** by default, grouped by **day** and then by **job** (project, task, clock-in to clock-out), **own photos only**, **view only**. Chips for Today / 7 days / 30 days / All, plus a date picker for one day. Ten jobs load at a time and **Load more** fetches the next ten; a job is never split across pages. A tile is the server's 360 px JPEG (`photo_thumbnail`: only an image on the caller's own job, a missing File and somebody else's both a 404; only JPEG, PNG, GIF and BMP, with size limits read from the header before anything is decoded (60 MP for a JPEG's header, 16 MP for a progressive one, 16 MP for whatever is actually decoded), so a small file cannot decode to a huge image; WebP gets the plain tile; EXIF orientation applied; cached by the browser `private` with `Vary: Cookie`, under a URL that changes with the file's content hash); a tap opens the full photo in a full-screen sheet through Frappe's permission-checked file URL (`/private/files/…?fid=<File>`), with ‹ › buttons, a swipe or the arrow keys to step through every photo on screen, and **Open full size** for pinch-zoom. The viewer is one sheet, so Back closes it and stepping pushes nothing (`scripts/test_kiosk_history.js`). A photo row still Pending or Failed with no File behind it shows as "N not uploaded yet" on its job ("yet": it may still be uploading from that phone). The tab needs a connection and says so: the endpoints are deliberately **outside** `api.time_kiosk.`, whose GET answers `kiosk-sw.js` keeps for offline. When the tab was built it kept them by URL alone, so a shared phone would have shown one technician's list to the next; since v1.753.2 it keeps them per person (see `kiosk-sw.js` above), and the worker still keeps no photo list or thumbnail at all. Where the photos are stored, and why both Clock-tab buttons are covered, is in the module docstring.
- **Map** — own trail for a chosen day (`get_my_trail`): one polyline per interval, fixes as symbols (Low Accuracy hollow), start/end rings, site geofence circles. **Google Maps** since v1.482.0; Leaflet is gone, with no fallback renderer. The shell loads `js/global_enhancements/google_maps_loader.js` before `map.js` — the one place this app injects the Maps API. It is the single documented exception to "every shell asset is precached": the worker is root-scope and may only answer for the kiosk's own shell, so it must not cache an asset the desk serves too. That costs nothing, because the loader's only job is to fetch the Maps API, which is third-party and uncacheable — a device offline enough to be missing it could not draw a map anyway. `tests/test_kiosk_frontend.py` holds the exemption in a named set and fails if it ever names a file the shell does not load. Offline the tab still says "The map needs a connection"; an unset API key gets its own message, because telling a technician to check their signal when the real problem is a blank setting wastes their afternoon. Light/dark come from `EEGoogleMaps.mapOptions()` — a cloud Map ID when set, a legacy `styles` array when not.
- **Settings** — theme segmented control; tracking diagnostics from `KioskGeo.getDiagnostics()` (status with reason, permission, last fix age + accuracy, wake lock, secure context, installed vs browser tab, online) refreshed every 5 s, queued points (SW `stats`) and queued photos (the localStorage photo queue), a per-platform **fix-it guide** sheet (iOS: Settings → Privacy & Security → Location Services → Safari Websites → While Using + Precise; keep the app on screen; Low Power Mode pauses GPS. Android Chrome: site permissions → Location → Allow + Precise; battery → Unrestricted; keep the screen on), Re-check permission, Send queued now; install (`beforeinstallprompt` where offered, Share → Add to Home Screen on iOS); **Refresh app** (SW update check + reload); version (`KIOSK_BUILD`); the consent text.

## Cache versioning — automatic per deploy

The asset cache **versions itself**; only the IndexedDB schema is still bumped by hand:

- `CACHE = 'time-kiosk-' + VERSION` — `VERSION` is the `?v=` query of the worker's own registration URL, which `app.js` sets to `window.KIOSK_BUILD` (= `kiosk.py::get_deploy_version`, the mtime of `sites/assets/assets.json` — new on every `bench build`). A deploy is therefore a new SW script URL → the browser installs the new worker → `activate` deletes the kiosk's older `time-kiosk-` caches (and no other worker's). The same `?v=` token is appended to the shell's asset URLs (busting the 1-year-immutable `/assets` HTTP cache) and precaching fetches with `cache: 'reload'`. **No manual bump needed** for shell/asset/manifest changes — deploying is the bump. `app.js` additionally calls `registration.update()` on foreground + hourly, and reloads the page once (deferred until the app is hidden) when an updated worker takes control, so even a never-relaunched kiosk converges on the current deploy; Settings → **Refresh app** does the same on demand. A new script under `public/js/kiosk/` has to be added to `PRECACHE` **and** loaded by `kiosk.html` — `tests/test_kiosk_frontend.py` refuses either half on its own.
- `DB_VERSION` — the IndexedDB schema version (bump only on schema changes; it does **not** rotate per deploy).

## `/itinerary` — traveler itinerary page

Mobile-friendly, day-by-day trip view for travelers (flights with tap-to-copy PNRs, hotel confirmations, agenda stops with POI maps, "Open in Maps" deep links and each place's own notes, and each booking's files — a boarding pass a tap away at the gate). Follows the kiosk shell pattern. **Everyone's trips** (v1.556.0, the operations manager: "anyone can see anyone's trips", on the itinerary pages only): `?view=trips` lists every trip (`api/travel.get_all_trips`, staff = the Employee role or a coordinator; Guests and Website Users are refused) under *On the road now*, *Coming up* and *Earlier trips*. Each row is a link to `?trip=<name>`, its own history entry, so Back returns to the list, and an *All trips* chip leads there. A trip someone is not on opens *limited*: the plan, crew and contacts, but no confirmation numbers, files or sheet links (a PNR and a surname are enough to change someone's flight), with a note saying so. The desk Travel Trip list, form and Report view are unchanged and row-scoped, because money is permlevel 0 there. The phone keeps the person's own trips ahead of colleagues' in its saved copies. **Place notes** (v1.553.0): a stop's place (Travel POI) sends its Notes with the answer (`poi.notes`: parking, the gate code, site access), and the stop's card draws them under a small "Place notes" label after the visit's own notes, as text with the line breaks kept; notes longer than four lines or 200 characters start shut on their first line and open with a tap, which is not a history entry. The day map's marker popup carries them too, and so does the copy saved for offline, with no extra request. Since v1.549.0 it is also a home-screen app that opens offline, with its own service worker scoped to `/itinerary` ([Offline](#offline-the-itinerary-on-the-phone), below); it queues nothing, since the page only reads:

```
www/itinerary.py               controller — guest → /login redirect; boot payload (employee, trips, csrf, user), escaped for an inline script (`utils/script_json.py`)
www/itinerary.html             chrome-free shell — every asset URL carries ?v={{ deploy_version }}; links the manifest and touch icon
www/itinerary-sw.js            service worker (scope /itinerary) — the kept page, its css + js, each person's files
www/itinerary-manifest.json    home-screen app — "Sapphire Itinerary", start_url + scope /itinerary, standalone, the kiosk's icons
public/js/travel/itinerary.js  vanilla-JS UI (trip switcher, person picker, day chips, typed cards, lazy Leaflet maps,
                               the Documents screen and the picture viewer, the Contacts card, "Print / save as PDF",
                               the IndexedDB copy of each answer and the offline banner)
public/css/travel/itinerary.css --ti-* palette + prefers-color-scheme dark (no desk data-theme on web pages)
api/travel.py                  get_itinerary_bootstrap, get_my_trips, get_trip_itinerary (trip, as_employee)
```

**Whose itinerary.** The address is `/itinerary?trip=<name>&as=<employee|crew>` (v1.546.0). `as` is one crew member's view — their bookings and their own confirmation numbers, exactly what their own `/itinerary` shows — or `crew` for the whole crew, where a shared booking appears once and lists each person with their own number. Without `as` the page shows the default: your own view on a trip you travel on, else the whole crew. The picker under the trip header offers "Me" (when you are on the trip), "Whole crew" and each person by name. Anyone who can read the trip may view any crew member (the operations manager's rule, 2026-09-26: crew, owner and coordinators alike); none of these views carries money. `as` is a Python keyword, so the page sends it as `as_employee`.

**Documents and the viewer** (v1.547.0). The trip's files are Trip Document rows, entered on Plan a Trip ([Trip files](../travel_management/README.md#trip-files)). Every booking card (flight, check-in, check-out, ride, shipment) lists its files from the answer's `documents` as tap targets at least 48px tall: the kind's icon, the title, then the kind, who it is for (on the whole-crew view) and "Picture" or the file type. A **picture** is a real link whose plain tap opens the viewer; Ctrl-click and a long press still get the browser's own menu. Anything else — a PDF — is a plain link that opens in a new tab (`rel=noopener`), which on a phone is its own viewer; never an iframe (iOS shows only a PDF's first page in one) and no `download` attribute. Only a site path or an http(s) address becomes a link. The **Documents** screen (`&view=docs`, the "Day by day | Documents (N)" tabs under the person picker, shown when there are files and always on the Documents screen itself) lists every file that person can see: "For the whole trip" first, then each booking's under its name, grouped by the file's `group` (two rooms at one hotel are two bookings). Two bookings with one name — four rooms at one hotel, one adult to a room — are told apart from each file's `booking_people` and `booking_dates`: by who is on each on the whole crew's list ("Hampton Inn · Pat"), by when on one person's (a split stay), and the viewer's line under a picture's name says the same. An empty list says whose it is ("No files for you on this trip yet.", "No files for Sam on this trip yet."); only the whole crew's says the trip has none, since one person's leaves out what is not theirs. The **viewer** (`&file=<Trip Document name>`) is a full-screen dialog drawn into `<body>`, outside `#itinerary-root`, so a redraw never closes it: the picture fit to the screen on a white ground (a transparent barcode stays readable), Close and "Open original", `role=dialog` + `aria-modal`, the page behind `inert`, focus kept inside and returned to the tapped link. A picture the browser cannot draw (HEIC, anywhere but Safari) says so and leaves "Open original". The server decides which files are in the answer (one person: theirs, and the ones for everyone on the whole trip or on a booking they are on; the whole crew: all of them), and no receipt is ever sent — a booking row's own Receipt is money, and a Trip Document naming one (frappe reuses a URL for the same content) is left out. That per-person list is what the page shows, not access control: a private file follows frappe's File permission, which defers to read access on the trip. On the whole-crew view a room's guest reads "guest · Mon, Sep 28 – Tue, Sep 29" from the member's `guest` and own dates. Since v1.548.0 a file address with a backslash anywhere in it is not made a link either (`linkable`): a browser reads "/\host" as "//host", another site.

**Contacts and the trip sheet** (v1.548.0). A **Contacts** card sits at the top of the trip, under the person picker, from the answer's `contacts` ([Who to call](../travel_management/README.md#who-to-call-the-contacts-card)). It starts **shut** (the operations manager, 2026-09-27): its button is one line, "Contacts & emergency · travel desk, booked by, trip lead, site, 2 hotels, 911", naming only the parts the card has, 911 always last, and it wraps on a narrow phone rather than cutting 911 off with an ellipsis. Open, it is a red "Call 911", then the office travel desk, who booked the trip, the trip lead, the job site's contact (with directions to its address) and each of the person shown's hotels with "Urgent care nearby" and "Directions". A part the answer leaves out, or sends with nobody named and nothing to call, email or find (a travel desk with no phone or email, a job site with only the job's name), gets no row and no word in the line; a booker, trip lead or site contact known only by name is still listed, with no link, as the sheet, the email and Plan a Trip list them (most trip leads have no work cell on file). An answer with no `contacts` (an older server) draws no card. The server never sends a crew member's own phone, email, address, next of kin or health details, so the page has none to show. Everything is drawn as text; links are made in three builders only: `telHref` (digits and a leading +; an extension or a note beside the number is left off, and a number spelled in letters is shown, never dialed — the same rule as Plan a Trip's and the server's), `mailHref` (only a plain address, so nothing can carry `?cc=` past it) and `webHref` (https only, opened in a new tab with `noopener`). The card opens and shuts in place with its button — no redraw, no history entry, focus stays on the button, `aria-expanded` says which, `aria-controls` names the rows — and this browser remembers it **open** for that trip, so a trip someone opened stays open (`localStorage` key `ti-contacts-open:<trip>`, written only while open, every access inside a try, and for the page's life when storage is blocked). **"Print / save as PDF"**, under the Day by day / Documents tabs, opens the Trip Sheet for the person shown (`my_sheet_url`, else the whole trip's `sheet_url`) in a new tab, the phone's own PDF viewer; the line under it says whose it is ("Your trip sheet", "Sam's trip sheet", "The whole trip"). Only a `linkable` address becomes the link, and it writes no history. The server sends no address while the site has no Trip Sheet format (frappe would print Standard, costs included, in its place), and then there is no link.

Security model: the employee is derived from the session (never client-supplied); `get_trip_itinerary` is permission-gated and the Travel Trip hooks scope it to owner/crew/coordinators, and it refuses (`ValidationError`, HTTP 417) an `as_employee` who is not on the crew. The refusal is always the same sentence, "That person is not on this trip.", and nobody is looked up to write it. Naming a known Employee told anyone who could read one trip the name behind any Employee id. A filter dict in a JSON body also turned that lookup into a permission-free yes/no question about any Employee field. The argument is annotated `str`, so v16's whitelist type check refuses a dict or a list before the function runs. The boot lists the trips the person travels on plus the ones they own and are not on (`mine: false`, drawn with a "Not traveling" note), the latter through `frappe.get_list` so the permission hooks apply. That query only runs for someone who can read Travel Trip at all. For anyone else, `get_list` raises instead of returning nothing, which turned the whole page into Frappe's "Not Permitted" page. A `?trip=` outside that list is still requested and the server decides. `itinerary.py` prints the boot through `utils.script_json.script_json` (`<`, `>` and `&` as `\u` escapes), because the template prints it `| safe` and `frappe.as_json` leaves `<` alone, so a trip purpose containing `</script>` would end the script block early. `itinerary.py` imports `get_deploy_version` from `kiosk.py` — same cache-bust token, do not duplicate it.

**Back and Forward walk the trips and the people.** What is on screen is in the address as `?trip=<name>&as=<who>` (a query string on the same path, so no route rule; `trip` and `as` are clear of the keys Frappe consumes). A trip chip tap or a person pick pushes one entry, from the tap itself; a trip chip drops `as`, so another trip opens on its default view. Back / Forward arrive as `popstate`, which loads that entry's trip and person and pushes nothing: `loadTrip` never writes history, and its race guard drops a response — or an error — unless the trip **and** the person are still the ones on screen. At boot a missing `?trip=` is *replaced* with the default trip (one they travel on: current, else next, else first), never pushed, so Back from it leaves the page — or the home-screen app — as before. A refusal also replaces, never pushes (`loadFailed`). A 403 or 404 falls back to the default trip, or says "You don't have access to this trip, or it no longer exists." when there is none. A 417 while a person was named (someone not on the crew) falls back to the trip's default view. Any other refusal shows its error and leaves the address alone. A 400 for a stale CSRF token (the page kept on the phone, from an older session) is not a refusal: the page reads a fresh token from its own address once and asks again, and failing that treats it as no answer (below). One exception: when the page itself pushed the refused entry and the fallback is the entry behind it (a chip tapped from the default trip, a person picked from the default view), it steps back with `history.back()`. Replacing it would leave two identical entries in a row, and a Back that does nothing. Each pushed entry records the view it was pushed from in `history.state.itin_from` for this check. Being signed out since the page loaded is not a refusal, although frappe answers it with the same 403, as Guest. The page tells it apart by `session_expired` in the answer, or by the `user_id` cookie being Guest or gone. It keeps the entry and shows "Your session has expired" with a sign-in link back to this address. Before, it rewrote the address and told a traveler they had no access to their own trip. While "Report a problem" is open, a refusal writes no history at all, because the entry on top is the panel's. The fallback is only shown, and once the panel closes, `popstate` asks for the address's trip again. A reload, Back from `/travel_guidelines` and a login all keep the trip and person: `itinerary.py` sends a signed-out visitor to `/login?redirect-to=<full path>`, encoded whole (as Stock Scan does). "Report a problem" pushes and answers its own entry (`capture/panel.js`), and the page leaves `popstate` alone while `ee_capture.isOpen()`, then shows whatever trip the entry the panel left it on names. The trip emails and calendar invites link to `/itinerary?trip=<name>`. "Today" is the phone's own date, not the UTC one (after 5 PM in Arizona the Today badge used to sit on tomorrow). `scripts/test_web_flow_history.js` drives the real `itinerary.js` over a fake history; `tests/test_travel_planner.py` runs it.

**Back and Forward walk the screens and the pictures too** (v1.547.0). The address is `?trip=<name>&as=<who>&view=docs&file=<document>`, always rebuilt in that order, and there is still exactly one `pushState(`, inside `writeTripEntry`. Four taps push: a trip chip (drops `as`, `view` and `file`: another trip opens on its default view, day by day), a person pick (keeps the screen), a screen tab, and a picture. Back / Forward on the same trip and person only redraw the screen or the viewer and fetch nothing. "Day by day", the viewer's Close and Escape go `history.back()` when the entry behind is exactly where they lead (`samePlace` against `history.state.itin_from`, which now records `view` and `file` too), so no copy of that screen is left in between; a viewer opened straight from a link (a shared `&file=`) has nothing of the page's behind it, so Close replaces the entry without `file` instead of leaving the page. A reload lands on the screen and reopens the picture. A `file` the answer does not list for that person, or that names a PDF, is not opened and nothing is written; the next entry drops it. A 417 fallback keeps the Documents screen; a 403/404 fallback opens the other trip day by day. The viewer and the tabs do nothing while "Report a problem" is open, Escape included. The page's own footer (the travel guidelines link) is spared by the chrome-hiding CSS (`footer:not(.ti-footer)`): the bare `footer` selector had hidden it since v1.15.0.

### Offline: the itinerary on the phone

v1.549.0 (the operations manager, 2026-09-26: confirmation numbers and boarding passes must still open in airplane mode or at a job site with no signal). Two halves, and each can be missing without breaking the page: with no IndexedDB, no service worker, or either one throwing or refusing, `/itinerary` behaves exactly as before.

- **The answers: `itinerary.js`, in IndexedDB.** Database `sapphire-itinerary`, store `answers`, key `<user>|<trip>|<as>` (`as` is `''` for the default view), value `{user, key, trip, as, answer, saved_at}`, where `key` is the offline marker it was saved under (below); a second store, `trips`, keeps the boot's trip list per user, with its `key`, which the pruning reads. Every `get_trip_itinerary` answer that lands is saved, but only while the phone holds the marker the page was drawn with. After the first save of a page load, the person's own trips (`mine`) that are in progress or start within 14 days are saved ahead, one request at a time (one saved less than an hour ago is not asked for again), and each one's picture and PDF addresses (this site's `/files/` and `/private/files/` only, at most 20 per trip) are handed to the worker to keep. At boot the page removes everything saved under any marker but the phone's (every other person's, and this person's under an old one), and this person's answers for a trip no longer in their list once they are 7 days old, keeping at most 40; with no marker on the phone at all, it removes everything.
- **No usable answer shows the saved copy.** `api()` marks as `unreachable` (`noAnswer`): a `fetch` rejection (no signal); the gateway's **502, 503 or 504**, which is what a deploy restarting the bench answers (the maintenance window's 503 is frappe's own `SessionStopped`, and counts too), and which the worker already treats as no answer for the page; a **200 whose body was cut off** (it used to be drawn as an empty trip, "Invalid Date – Invalid Date", and saved over the good copy); and a **stale CSRF token** that one refresh could not replace. A refusal (403, 404, 417), frappe's own 500 and any other 4xx are answers, handled as they always were. An answer is drawn and saved only when it names the trip asked for (`isAnswerFor`). `loadTrip` then draws the copy saved for that same trip, person and view where the answer would have been, under "You're offline — showing your itinerary as saved Fri, Sep 25, 7:05 PM." (`role=status`; "The server isn't answering right now — …" for the gateway, "Can't reach the server — …" for a cut-off body). **One bar of signal**: with no answer after 6 seconds (`ANSWER_WAIT_MS`, the worker's own wait for the page), the saved copy is drawn too, under "Can't reach the server — …", while the request carries on; when it lands, its answer replaces the copy where it stands. With nothing saved it goes on loading rather than say anything untrue. "Me" is the default view's answer, so offline, with nothing saved under the person's own id, the saved default copy is shown when it is theirs (`viewing`). It writes no history, the capture panel is unaffected, and an `online` event quietly swaps in a fresh answer. With nothing saved for that view it says "You're offline, and this itinerary isn't saved on this phone yet." in the place of "Loading trip…", and an `online` event asks for it again (so does it after the plain "Could not load the trip" of a phone that keeps nothing). A map tapped offline says "Map unavailable" where it can be seen, and the next tap tries Leaflet again.
- **Only ever to the person it was saved for: the offline marker.** A phone can be shared, and the kept page carries the boot of whoever opened it. frappe's `user_id` cookie cannot say who is signed in offline: it is a *session* cookie, so a home-screen app started again has dropped it whether or not anybody signed out, and "no cookie" had to count as still signed in. After a sign-out, the next person to open the app with no signal could see the last person's itinerary. So the page has a cookie of its own, `ee_itinerary_key` (`travel_management/itinerary_offline.py`):
  - **Set** by `itinerary.py` every time it draws the page for a signed-in person, and put in the boot as `offline_key`: 30 days from that visit, `Path=/`, `SameSite=Lax`, `Secure` on https, **not** HttpOnly (the page reads it with no server to ask; it never writes it).
  - **Its value** is `HMAC-SHA256(site encryption key, context + user)`, 64 hex characters: the same for one person every time, never their email, not reversible without the site's key.
  - **Deleted** by the `on_logout` hook on every sign-out through frappe (`/api/method/logout`, which the desk's menu and the website's `/logout` both call, `web_logout`, `/api/v2/method/logout`), and by the `on_login` hook when anybody else signs in on that browser: a session that merely **expires** runs no hook, so the marker stays (it is still that person's phone), and the next sign-in by someone else takes it.
  - **Read** by `itinerary.js`, which saves only under it, names the worker's files cache after it, and offline shows a saved copy only while the marker is present and is the one the copy was saved with. **Missing or different**, nothing saved is shown, the page says "Sign in to see your itinerary." with a sign-in link, and everything saved goes: the answers and trip lists, and a `purge` to the worker for the files and the kept page. `user_id` still counts too: when it names somebody else, or is "Guest" (a session that ran out), nothing saved is shown, and the copy is kept for its person; when it names somebody else and the phone is online, the page says "This page was saved for someone else." and offers a Reload, which draws their own page. The refusal is never a dead end: the next answer the server gives for this session (Back or Forward with a signal, after signing in again) lifts it. A page drawn with no marker at all (the server could not make one) has nothing saved to show or refuse, so offline it only says it is offline.
  - **At boot**, a page drawn for somebody other than `user_id` is refused, and a page drawn with another marker than the phone's (the kept page, from before a sign-out) draws nothing of its boot, neither the trip list nor the name, until the server answers; an answer puts the page back to what it always was, and one that says nobody is signed in refuses it.
  - **What it is not**: a credential (the server never reads it to answer anything, so a copied marker opens nothing) or a lock (anyone with the browser's developer tools can read IndexedDB whatever the cookie says). It is the rule the page follows so the next person to pick up a shared phone is not shown the last one's trip.
  - **What it does not cover**: an **iPhone home-screen app keeps its own cookies apart from Safari**, so signing out in Safari leaves the installed app signed in, marker included, online and offline, until someone signs in or out inside the app; `/itinerary` hides frappe's navbar and has no sign-out of its own. Android's Chrome-installed app shares Chrome's cookies, so a sign-out in Chrome reaches it. Sessions ended from elsewhere (a password change's "log out of all sessions", *Logout All Sessions*, a user disabled or deleted, `deny_multiple_sessions`) send nothing to the phone, which keeps its marker until someone signs in on it. A user disabled or deleted from the desk runs `on_logout` inside the administrator's request, so it is the administrator's marker that goes: their own saved copy on that browser does not open offline until they next open `/itinerary` with a signal. Signing out with no signal, or clearing cookies by hand, are the browser's business.
  - `Path=/`, not `/itinerary`: frappe v16's `CookieManager` has no path argument (it sets and deletes at werkzeug's `/`), and the logout and login requests that must see the cookie are not under `/itinerary`.
- **The worker: `www/itinerary-sw.js`, scope `/itinerary`, never `/`.** The kiosk's and the wall's workers are registered at `/`, and a registration is keyed by its scope, so a second root worker would replace the kiosk's, geolocation queue and all. `itinerary.js` registers it as `/itinerary-sw.js?v=<ITIN_BUILD>` with `{scope: '/itinerary'}`, only when `'serviceWorker' in navigator`. Its caches all start `itinerary-`:
  - `itinerary-shell-<deploy>`: the page, kept under the one key `/itinerary` whatever its query (the query only says which trip, person, screen and picture to draw), network first (the navigation preload's answer, turned on at `activate`, so an online open never waits for the worker to start) with the kept page when there is no answer within 6 seconds or a 5xx; and `itinerary.css` / `itinerary.js` at their `?v=` addresses, kept copy first. Only the page itself is kept as the page: text/html marked `X-Page-Name: itinerary`, which frappe's website renderer puts on every page it draws (`isThePage`). A `?cmd=` navigation is frappe's API answering at this address with JSON before it looks at the path, so it passes straight through: one tapped `/itinerary?cmd=…` link used to replace the kept page with `{"message": …}`. Install precaches both and fetches the page itself, so a first visit is enough — **for the files as well**, because the page sends its messages to the worker `register()` answered with, once it runs, and never through `navigator.serviceWorker.ready`: on a phone that already has the kiosk's (or the wall's) worker at `/`, `ready` on the first visit is the kiosk's registration, which dropped every message and kept no boarding pass until a second visit. `activate` carries the page forward from the previous deploy's shell when install could not fetch it, then deletes **only** its own older `itinerary-shell-` caches.
  - `itinerary-files-<key>`: the files the page asked it to keep, for one signed-in person, named after their offline marker (never their email), not versioned, so a deploy keeps them. A kept file is fetched from the network when it answers within 4 seconds, else the kept copy answers; a file never kept goes straight to the network. At most 40 per message, 150 per person, none over 25 MB.
  - Only a 200 from this site that was not redirected is kept (a signed-out request goes to `/login`, and the login page kept as "the itinerary" would be worse than nothing), and a response that is kept and returned is cloned first. A private file writes an Access Log row each time it is fetched, so one already kept is not fetched again.
  - Messages from the page: `{type: 'user', key}` deletes every other files cache (sent at boot with the phone's marker); `{type: 'cache-files', key, urls}` fetches and keeps same-origin file addresses; `{type: 'purge'}` deletes every files cache and the kept page, sent at boot when the phone holds no marker, and offline when it holds none or not the one the page was drawn with. Anything that is not a marker (an email, Guest, nothing) names no files cache and touches none. The worker does not read cookies, so it never decides who is signed in: the page does, and tells it. A sign-out happens outside `/itinerary`, so until `/itinerary` is next opened the previous person's kept page and files stay on the phone, never shown.
  - It is served by frappe as a Jinja template (`www/*.js` goes through TemplatePage), so it must never contain a double brace or a Jinja tag, comments included.
- **A PDF offline.** A link's own new tab is outside `/itinerary`, where the worker cannot answer. Offline, a PDF tap or a picture's "Open original" opens a tab at the tap and puts the phone's copy in it as a blob URL; when it is not saved the link says "This file isn't saved on this phone. It opens once you're back online." Pictures open in the page's own viewer and need none of this. **Not verified on an iPhone home-screen app**, where `window.open` leaves the app's storage context and a `blob:` address made in the app may not open; if it does not, the fix is to serve the kept file at an address inside the worker's scope (`/itinerary-file?u=…`) and navigate there.
- **What is not kept.** Only `itinerary.css` and `itinerary.js` are precached. Hashed bundles (`capture.bundle.js`, frappe's website CSS and JS) are not, so offline the page is styled by `itinerary.css` alone, and "Report a problem" and the Leaflet maps need a connection.
- **The home-screen app.** `itinerary-manifest.json` (JSON, no comments; the kiosk manifest's shape): "Sapphire Itinerary" / "Itinerary", `id`, `start_url` and `scope` `/itinerary`, `display: standalone` with `display_override: ["minimal-ui"]` as the kiosk has (native Back and Forward walk the page's history entries), and the kiosk's Sapphire icons. `itinerary.html` links it, `?v=` busted, with an apple-touch-icon; the capture recorder is still the first script.
- **Tests.** `tests/test_itinerary_service_worker.py` (its own CI step) reads the worker comment-stripped, like the kiosk's suite, pins what `itinerary.js` promises about the marker, and runs the worker once in node over a stand-in Cache Storage and network. `scripts/test_web_flow_history.js`'s "/itinerary offline" sections run the real `itinerary.js` with a fake IndexedDB and service worker: the saved copy drawn with no history write, the other-user refusal and its way out, the marker present, missing and somebody else's (at boot, offline, and changed in another tab), nothing at all happening without them, and no usable answer (a cut-off body, the gateway's 502/503/504, one bar of signal, a stale CSRF token), "Me" offline, a view never saved asked again online, the kiosk's worker at `/` on the first visit, and a map retried after a failed load. `tests/test_travel_planner.py` runs `itinerary.py`'s `get_context` (the marker set for a signed-in person, never for a guest) and `itinerary_offline.py` itself over a stand-in `frappe` whose cookie manager has v16's signature; `tests/test_hooks_integrity.py` pins the two hooks and that neither can raise.

## Customer pages: `/pay-card`, `/contract-sign` and `/visit-sign-off` — Back and Forward

All are public-facing (`/pay-card` login-gated to portal customers, `/contract-sign` and `/visit-sign-off` bearer links) and none carries capture code (`tests/test_feedback_capture_surface.py`).

- **`/visit-sign-off`** (v1.614.0; `visit_sign_off.py` + `visit-sign-off.html`, `public/js/visit_sign_off/`, `public/css/visit_sign_off/`, raw `/assets` files with `?v={{ deploy_version }}` like `/contract-sign`): a client who was not on site signs off a maintenance visit from the emailed link (`sapphire_maintenance/sign_off.py`). One screen, **no history entry**: Sign swaps the form for a thank-you in place. `noindex`, `referrer no-referrer`, `no_cache`; the controller hands the session's existing CSRF token to the script and never mints one. `scripts/test_web_flow_history.js visit-sign-off` drives it; `tests/test_visit_sign_off.py` runs it.

- **`/pay-card`** (`pay_card.py` + `pay-card.html`): the review step is a history entry of its own (`pushState(state, "")`, so `?invoice=` never changes), the phone's Back returns to the card step, and Forward shows the review again until the card changes. It reaches the server over `fetch` (`/api/method/…` with the CSRF token), never `frappe.call`, whose website build calls back on a 200 only and never calls `error()` — which is how a declined card once left Pay stuck on "Please wait…". A definite failure (the server refused or Stripe declined — a 4xx naming its `exc_type`) spends its quote and returns to the card step with the server's message; a refusal for the invoice rather than the card (`PaymentBlocked`: another payment settling, the invoice paid or credited) reloads instead, so the render says why and no live card form sits beside "already being processed" — except its subclasses `LinkStillOpen` and `AttemptUnreleased` (an earlier attempt Stripe would not confirm canceled), which a render cannot show, so the form stays and says why; a session the page no longer has (a stale CSRF token, or a sign-in that expired or ended elsewhere) reloads as well, for a new token or the login page; **no answer is never a failure** — a dropped connection, a 5xx, a timeout, 3-D Secure ending in anything but a card or request error may have charged the card, so the page holds Pay and reloads for the server's verdict instead of showing a card form. A paid invoice — or one with nothing left to pay, one whose payment is still settling, one with a Stripe payment already received, one whose card payment is waiting on the payer's bank, one whose charge nobody has an answer for yet, one with a bank debit waiting on the account's verification, or one held by an off-session card attempt Stripe would not confirm canceled — renders "paid" (only when ERPNext says Paid) / "nothing left to pay" / "being processed" / "received" / "waiting for your bank's approval — you can pay again in about N minutes" / "we could not yet confirm it — please do not pay again" / "waiting for your bank account to be verified" / "could not be released just now — try again in a few minutes", with a link back to `/pay` instead of a card form; only "being processed" promises to show as paid once it clears. Renders wait at most a few seconds per Stripe lookup and read a failed one as not yet confirmed. **`/stripe-return`** (`stripe_return.py` + `stripe-return.html`) says what the ledger row says now, not what the address says: received, being processed, not yet confirmed (do not pay again for now; if it did not go through we will email you, or you will find the invoice ready to pay again — including an attempt poll_pending has found but not seen complete), or did not go through (nothing was charged). The Stripe README's [card page section](../stripe_payments/README.md#the-card-page-pay-card-back-and-forward) and [one invoice, one payment](../stripe_payments/README.md#one-invoice-one-payment) have the rules and why. Its list page, **`/pay`** (`pay.py` + `pay.html`), offers Card and Bank exactly where the endpoints behind them would accept a payment (`card_element.invoice_payment_blocks`, the same short-timeout, read-only verdict, which also reads the invoice an amended one was made from): any verdict hides both — "Payment received — please contact us", "Waiting for bank approval…" or "Processing…". Its Bank button expires any Checkout link already sent for the invoice before it opens a new one.
- **`/contract-sign`** (`contract_sign.py` + `contract-sign.html`, `public/js/contract_sign/`): **no history entry, deliberately** — the executed form must never come back, so signing and declining both swap in place. (Declining used to reload, and because a decline retires the link, the reload said "This link isn't available".) "Save a card" is a real navigation to Stripe, and Back from Stripe reloads the link into "Already signed". That notice now offers the enrolment again: `contract_sign.js` keeps the Stripe link this tab was handed in `sessionStorage` (filed under a fingerprint of the ref, never the ref; gone with the tab), and shows it only while `_autopay_resumable` says the enrolment was started and has not finished. Nothing is minted or fetched from the link alone, so a forwarded link still cannot open a card enrolment (`esign.portal._signed_session`). A copy restored from the back-forward cache re-enables "Save a card". Since v1.833.0 signing starts with a code emailed to the address on the request (`esign.portal.send_signing_code` / `verify_signing_code`, rules in `esign/email_code.py`): until it is entered the agreement is shown with the signer's address masked and the form is hidden, and a right code swaps in the agreement as stored, in place, with no history entry. When the bot-check widget fails to load or errors, the page opens the session with no token and goes on to the code step (the server records "Unavailable" and applies the same code limits). `scripts/test_web_flow_history.js` drives it; `tests/test_contract_esign.py` runs it; `tests/test_esign_email_code.py` runs the code's server half.

**"View invoice (PDF)"** is on `/pay` under every invoice's name, whatever the row's payment
state, and on `/pay-card` beside the invoice header, on the card form and on every settled state.
It is not on "not available", which names no invoice, and not on `/pay` while Stripe Settings is
switched off: that page then says online payments are unavailable and lists no invoices at all.
The endpoint itself does not look at the switch. Both pages link to
`stripe_payments.core.api.portal_invoice_pdf?invoice=<name>` with `target="_blank"
rel="noopener"`: a new tab, so the phone's PDF viewer opens it and the list, or a card already
typed in, stays where it was. It is a plain link, not a `frappe.call`, and the endpoint checks
ownership again. The Stripe README's
[invoice PDF section](../stripe_payments/README.md#the-invoice-pdf-on-pay-and-pay-card) has the
rules.

## `sync_time_kiosk.py`

A **standalone** async tool (at the repo root, `../../sync_time_kiosk.py`) that consolidates Time Kiosk **Job Intervals → Timesheets** over the ERPNext REST API (httpx). Per batch: fetch ≤100 Completed/Pending intervals → aggregate by **(employee, project, date)** summing `end − start − total_paused_seconds` (clamped ≥0) into hours → append a `time_log` to that employee's existing **Draft** Timesheet for the date (idempotent dup-check) or create one → rebuild the Timesheet `note` from the day's descriptions → mark sources `Synced`, or bump `sync_attempts` and set `Failed` after 3 tries. Concurrency is bounded (`Semaphore(5)`); transient errors / HTTP 503 are retried with exponential backoff.

**Invocation: manual / external, NOT scheduled.** It is **not** referenced in `hooks.py`; it talks REST (not the ORM) and reads `sync_status` / `sync_attempts` on Job Interval. Run one batch with `python sync_time_kiosk.py`; schedule externally (cron) to run repeatedly. Config via env: `ERPNEXT_URL`, `API_KEY`, `API_SECRET`. Tested by `../../test_sync_time_kiosk.py` (34 tests, `httpx` mocked).

> ERPNext also ships an in-app Timesheet sync (the README's "Timesheet Sync" feature) — `sync_time_kiosk.py` is the out-of-process alternative for environments that prefer an external cron.

## Gotchas

- **Background Sync is unsupported on iOS** — the worker degrades to page-driven flush (on every `enqueue`/`flush`/app-resume); `ensureSync()` swallows the unsupported case.
- Reliable tracking requires the app **in the foreground** (browsers suspend timers and revoke geolocation when backgrounded) and the site served over **HTTPS** (localhost exempt).

## The two training routes are redirects, not pages

`training.py` and `training_analytics.py` render nothing. The learner player is a Desk
Page (`training/page/learn/`) and the manager dashboard is another
(`training/page/training_insights/`); both website routes survive only so that existing
links keep working.

`/training` is the one that matters: six senders have emailed it since v1.208.0 —
assignment and due/escalation digests, answered questions, sign-off requests, graded
submissions, evaluation invites — and those messages are still in inboxes. Deleting the
route would 404 all of them.

Neither redirects unconditionally. A user with no desk access sent to `/desk` gets a login
page, which is a worse answer than a sentence, so both render one paragraph for that case.

**`/training_certificate` is not one of these and must not become one.** It is the only
guest-reachable training surface: an external auditor scans the code printed on a
certificate, and it deliberately prints initials and dates only.
`tests/test_training_certificates.py` fails the build if that route learns to redirect
into the Desk, or if the code branch stops being answered before the Guest check.
