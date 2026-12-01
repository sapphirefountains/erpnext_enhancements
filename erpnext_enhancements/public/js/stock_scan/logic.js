/**
 * The Stock Scan page's pure rules. **No DOM, no `window`, no `fetch` — at import or anywhere.**
 *
 * `scripts/test_stock_scan_client.mjs` imports this file straight into node, so everything a
 * test should pin lives here: what a scanned code means, how quantities read, when the stepper
 * stops, what the Save button says, and the save's idempotency key. `app.js` holds state and
 * draws; it asks this module every question with a right answer.
 *
 * `parseScan` is the one function with a twin, and the twin is the one that decides.
 * `inventory_enhancements/stock_scan_rules.parse_scan` reads every scan on the server: `app.js`
 * sends the raw text to `resolve` and never acts on its own reading of it. The page uses
 * `parseScan` for one thing only — naming what was scanned in the error it shows when the
 * server could not answer (`scanFailure`: "Couldn't open Bin B1-2-10 - SF: …"). The two are kept
 * identical by `tests/data/stock_scan_parse_vectors.json`, which both test suites read, so the
 * name in that sentence is the one the server would have looked up. Python's `urlsplit` /
 * `parse_qs` / `unquote_plus` / `str.strip` are reproduced here step for step rather than
 * approximated with `new URL()`, which disagrees with them on relative paths, `+`, bad `%`
 * escapes and whitespace.
 */

/** The page every warehouse label points at (`www/stock-scan.html`). */
export const SCAN_ROUTE = "/stock-scan";

/** Query keys a label may carry, in the order `parseScan` tries them (`stock_scan_rules.QUERY_KINDS`). */
export const QUERY_KINDS = [
	["w", "warehouse"],
	["item", "item"],
	["loc", "storage_location"],
];

/** The most one save may move (`stock_scan_rules.MAX_QTY`). A thumb on a key, not a business rule. */
export const MAX_QTY = 100000;

/** What the server accepts as a `client_ref` (`api/stock_scan.py::_CLIENT_REF`). */
export const CLIENT_REF_RE = /^[A-Za-z0-9._:-]{8,80}$/;

/** A job picked for a run is forgotten after a shift, so tomorrow's parts are not charged to today's job. */
export const JOB_TTL_MS = 12 * 60 * 60 * 1000;

/**
 * How long a save that got no answer keeps its `client_ref` for a retry. Tapping again inside
 * this window repeats THAT save (the server hands back the first one if it posted); after it,
 * the same numbers are a new save and get a new reference. The server keeps every reference
 * forever, so without a limit an identical save an hour later would be answered "already
 * saved" and never posted.
 */
export const RETRY_WINDOW_MS = 10 * 60 * 1000;

const EPSILON = 1e-9;

// ---------------------------------------------------------------------------
// Python's str.strip(), exactly
// ---------------------------------------------------------------------------

// Python's whitespace set, which is not JavaScript's: it includes the ASCII separators
// \x1c-\x1f (a GS1 barcode carries \x1d) and U+0085, and excludes U+FEFF. `trim()` would make
// the page and the server disagree about a code a scanner gun padded.
const PY_SPACE_LEAD = /^[\t\n\x0b\x0c\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/;
const PY_SPACE_TRAIL = /[\t\n\x0b\x0c\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/;

function pyStrip(text) {
	return String(text).replace(PY_SPACE_LEAD, "").replace(PY_SPACE_TRAIL, "");
}

// ---------------------------------------------------------------------------
// urllib.parse, the parts parse_scan uses (Python 3.12 semantics)
// ---------------------------------------------------------------------------

function decodeUtf8(bytes) {
	// `ignoreBOM: true` keeps a leading U+FEFF, as Python's "utf-8" codec does; the default
	// would silently drop it. Bad bytes become U+FFFD in both, like errors="replace".
	if (typeof TextDecoder !== "undefined") {
		return new TextDecoder("utf-8", { ignoreBOM: true }).decode(new Uint8Array(bytes));
	}
	let encoded = "";
	for (const b of bytes) encoded += "%" + (b < 16 ? "0" : "") + b.toString(16);
	try {
		return decodeURIComponent(encoded);
	} catch (e) {
		return String.fromCharCode.apply(null, bytes);
	}
}

/** `urllib.parse.unquote`: only ASCII runs are unescaped; a bad `%` stays literal. */
function unquote(text) {
	if (text.indexOf("%") === -1) return text;
	return text.replace(/[\x00-\x7f]+/g, (run) => {
		const bytes = [];
		for (let i = 0; i < run.length; i++) {
			const pair = run.substr(i + 1, 2);
			if (run[i] === "%" && /^[0-9A-Fa-f]{2}$/.test(pair)) {
				bytes.push(parseInt(pair, 16));
				i += 2;
			} else {
				bytes.push(run.charCodeAt(i));
			}
		}
		return decodeUtf8(bytes);
	});
}

function unquotePlus(text) {
	return unquote(text.replace(/\+/g, " "));
}

/** `parse_qs(query, keep_blank_values=False)`: a Map of name -> [values], blanks dropped. */
function parseQs(query) {
	const out = new Map();
	if (!query) return out;
	for (const field of query.split("&")) {
		const eq = field.indexOf("=");
		// No "=", or nothing after it: parse_qs drops the field, so `w=&item=X` is an item.
		if (!field || eq === -1 || eq === field.length - 1) continue;
		const name = unquotePlus(field.slice(0, eq));
		const value = unquotePlus(field.slice(eq + 1));
		if (!out.has(name)) out.set(name, []);
		out.get(name).push(value);
	}
	return out;
}

/** `urlsplit(text)` reduced to `{path, query}`, or `null` where Python would raise ValueError. */
function urlSplit(text) {
	let url = text.replace(/^[\x00-\x20]+/, "").replace(/[\t\r\n]/g, "");
	const colon = url.indexOf(":");
	if (colon > 0 && /^[A-Za-z]$/.test(url[0]) && /^[A-Za-z0-9+.-]+$/.test(url.slice(0, colon))) {
		url = url.slice(colon + 1);
	}
	if (url.slice(0, 2) === "//") {
		let end = url.length;
		for (const mark of "/?#") {
			const at = url.indexOf(mark, 2);
			if (at >= 0) end = Math.min(end, at);
		}
		const netloc = url.slice(2, end);
		url = url.slice(end);
		if (!netlocIsValid(netloc)) return null;
	}
	const hash = url.indexOf("#");
	if (hash !== -1) url = url.slice(0, hash);
	const mark = url.indexOf("?");
	return mark === -1 ? { path: url, query: "" } : { path: url.slice(0, mark), query: url.slice(mark + 1) };
}

function netlocIsValid(netloc) {
	const open = netloc.indexOf("[") !== -1;
	const close = netloc.indexOf("]") !== -1;
	if (open !== close) return false;
	if (open) {
		// A bracketed host must be an IP literal; Python checks it with `ipaddress`. Close enough
		// for a label, which never carries one.
		const host = netloc.slice(netloc.lastIndexOf("@") + 1);
		const inner = /^\[([^\]]*)\](:.*)?$/.exec(host);
		if (!inner || !(/^[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*$/.test(inner[1]) || /^v[0-9A-Fa-f]+\..+$/.test(inner[1]))) {
			return false;
		}
	}
	// `_checknetloc`: a non-ASCII host that NFKC-normalizes into URL punctuation is refused.
	if (/[^\x00-\x7f]/.test(netloc) && typeof netloc.normalize === "function") {
		const bare = netloc.replace(/[@:#?]/g, "");
		const folded = bare.normalize("NFKC");
		if (folded !== bare && /[/?#@:]/.test(folded)) return false;
	}
	return true;
}

// ---------------------------------------------------------------------------
// What was scanned
// ---------------------------------------------------------------------------

/**
 * Classify scanned or typed text as `{kind, value}` — `stock_scan_rules.parse_scan`, exactly.
 *
 * `kind` is `"warehouse"`, `"item"` or `"storage_location"` for one of this page's own URLs
 * (any host: a label printed on the test site must still work on production), `"text"` for
 * anything else — a bare code the server looks up — and `""` for blank input. A URL to some
 * other page is text, never followed: a swapped sticker must not become a redirect.
 */
export function parseScan(raw) {
	const text = pyStrip(raw === null || raw === undefined ? "" : raw);
	if (!text) return { kind: "", value: "" };
	const lowered = text.toLowerCase();
	if (lowered.indexOf("://") !== -1 || lowered.startsWith(SCAN_ROUTE)) {
		const parts = urlSplit(text);
		if (parts && parts.path.replace(/\/+$/, "").toLowerCase().endsWith(SCAN_ROUTE)) {
			const query = parseQs(parts.query);
			for (const [key, kind] of QUERY_KINDS) {
				const values = query.get(key);
				// Only the FIRST value of a key counts, blank or not — as in Python.
				if (values && values.length && pyStrip(values[0])) return { kind, value: pyStrip(values[0]) };
			}
		}
	}
	return { kind: "text", value: text };
}

/**
 * The sentence for a scan the server could not answer (no signal, a timeout, a crash):
 * "Couldn't open Bin B1-2-10 - SF: <reason>", or `Couldn't look up "<text>": <reason>` for
 * something that is not one of this page's labels. The only place the page reads a label
 * itself — whether the scan opens anything is always the server's call.
 */
export function scanFailure(raw, reason) {
	const why = String(reason === null || reason === undefined ? "" : reason).trim() || "Something went wrong. Try again.";
	const scan = parseScan(raw);
	if (!scan.value) return why;
	const name = scan.value.length > 60 ? `${scan.value.slice(0, 59)}…` : scan.value;
	return scan.kind === "text" ? `Couldn't look up "${name}": ${why}` : `Couldn't open ${name}: ${why}`;
}

// ---------------------------------------------------------------------------
// Quantities
// ---------------------------------------------------------------------------

function toNumber(value) {
	if (value === null || value === undefined || value === "" || typeof value === "boolean") {
		return value === true ? 1 : value === false ? 0 : null;
	}
	const n = typeof value === "number" ? value : Number(String(value).trim());
	return Number.isFinite(n) ? n : null;
}

/** Six decimal places at most, so 0.1 + 0.2 never prints as 0.30000000000000004. */
function round6(n) {
	return Math.round(n * 1e6) / 1e6 || 0;
}

/** A quantity for a sentence: `3` not `3.0`, `2.5` stays `2.5` (`stock_scan_rules.plain`). */
export function plain(value) {
	const n = toNumber(value);
	if (n === null) return value === null || value === undefined ? "" : String(value);
	if (Math.abs(n - Math.round(n)) <= EPSILON) return String(Math.round(n) || 0);
	return n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

/**
 * Keep the stepper's change between "everything available here" and `max`.
 * The floor is `-max(available, 0)`: a location the system shows empty cannot be taken from.
 */
export function clampChange(value, available, max = MAX_QTY) {
	const v = toNumber(value) || 0;
	const floor = -Math.max(toNumber(available) || 0, 0);
	return round6(Math.min(Math.max(v, floor), toNumber(max) === null ? MAX_QTY : toNumber(max)));
}

/**
 * What a pending change means: `{verb, label, after}`. `label` is the Save button's text and
 * `after` the on-hand figure once it is saved (`null` when there is no change or no figure).
 *
 * `uom` is accepted so every caller hands over the same three facts; the label stays
 * unit-free because the Save button is narrow at 320 px and the unit is printed just above it.
 */
export function describeChange(change, uom, onHand) {
	const c = toNumber(change) || 0;
	if (Math.abs(c) <= EPSILON) return { verb: "none", label: "Save", after: null };
	const have = toNumber(onHand);
	const after = have === null ? null : round6(have + c);
	if (c < 0) return { verb: "take", label: `Take ${plain(-c)}`, after };
	return { verb: "add", label: `Add ${plain(c)}`, after };
}

/**
 * A quantity typed into the "How many?" sheet: `{qty, problem}`, `qty` always positive.
 * Commas are read as thousands separators (the site is American English).
 */
export function parseQty(text, wholeNumber, uom) {
	const cleaned = String(text === null || text === undefined ? "" : text).replace(/[\s,]/g, "");
	if (!cleaned) return { qty: null, problem: "Enter a number." };
	if (!/^\d*\.?\d+$|^\d+\.$/.test(cleaned)) return { qty: null, problem: "Numbers only, like 3 or 2.5." };
	const qty = Number(cleaned);
	if (!(qty > EPSILON)) return { qty: null, problem: "Enter more than zero." };
	if (qty > MAX_QTY) return { qty: null, problem: `${plain(qty)} is more than one save can move.` };
	if (wholeNumber && Math.abs(qty - Math.round(qty)) > EPSILON) {
		return { qty: null, problem: `${uom || "This unit"} is counted in whole numbers.` };
	}
	return { qty: round6(qty), problem: null };
}

// ---------------------------------------------------------------------------
// Saving: idempotency
// ---------------------------------------------------------------------------

/**
 * A fresh `client_ref`: `ss-<time>-<random>`. Not `crypto.randomUUID()` — older Android
 * handsets in the field do not have it (the kiosk learned this first).
 */
export function mintRef(now, random) {
	const rand = typeof random === "function" ? random : Math.random;
	const time = Number.isFinite(now) ? now : Date.now();
	let tail = "";
	for (let i = 0; i < 6 && tail.length < 10; i++) tail += rand().toString(36).slice(2);
	tail = (tail + "0000000000").slice(0, 10);
	return `ss-${Math.floor(time).toString(36)}-${tail}`;
}

/**
 * Whether a failed save may have reached the server, so the retry must carry the SAME
 * `client_ref` (the server then returns the first save instead of posting a second).
 *
 * Status 0 is a dropped connection or our own timeout. 502/503/504 come from the proxy in
 * front of Frappe, which may have given up on a request the app went on to commit — so they
 * count too. 409 is `api/stock_scan.py` saying this very reference is still being posted by an
 * earlier request (a retry that arrived while the first attempt was still submitting): that
 * first attempt is about to commit, so a fresh reference on the next tap would post it twice.
 * Any other refusal (4xx) or crash (500) rolled back: nothing was saved.
 */
export function mayHaveSaved(status) {
	return status === 0 || status === 409 || status === 502 || status === 503 || status === 504;
}

/**
 * The identity of one intended save. Same key → same `client_ref`; any change to what would
 * be posted (quantity, item, place, order line, job) is a different save and gets a new one.
 */
export function saveKey(parts) {
	const p = parts || {};
	return JSON.stringify([
		p.action || "",
		p.item_code || "",
		p.warehouse || "",
		p.from_warehouse || "",
		p.purchase_order_item || "",
		p.without_po ? 1 : 0,
		p.project || "",
		plain(p.qty),
		// A store-run line (v1.536.0): the run, the store, the price, the reason, the receipt and
		// its day, the job decision and a new item's code are all part of what it posts.
		p.run || "",
		p.supplier || "",
		plain(p.rate),
		p.reason || "",
		p.receipt_photo || "",
		p.bought || "",
		p.receipt_number || "",
		plain(p.receipt_total),
		p.no_job ? 1 : 0,
		(p.new_item && p.new_item.item_code) || "",
		// Move to… (v1.692.0): where the stock goes, and whether that becomes the item's bin. A
		// move to another bin, or the same move with the box changed, is a different save.
		p.to_warehouse || "",
		p.make_home ? 1 : 0,
	]);
}

/**
 * The reference a retry may send again, or `null` to mint a fresh one. `entry` is what the
 * page kept after a save got no answer: `{ref, at}` (`at` = when that attempt failed). Only
 * inside `RETRY_WINDOW_MS` is the next identical save the same save; a stamp from the future
 * (the phone's clock was changed) is not trusted either.
 */
export function keptRef(entry, nowMs) {
	if (!entry || typeof entry.ref !== "string" || !CLIENT_REF_RE.test(entry.ref)) return null;
	const at = toNumber(entry.at);
	if (at === null || at <= 0) return null;
	const now = toNumber(nowMs) === null ? Date.now() : toNumber(nowMs);
	const age = now - at;
	return age <= RETRY_WINDOW_MS && age >= -5 * 60 * 1000 ? entry.ref : null;
}

/** What a save was, for a message raised after the person has moved on: "Take 3 Each of Widget". */
export function saveLabel(action, qty, uom, itemName) {
	// Taking an item off a bin moves no stock, so it has no amount to name.
	if (action === "unassign") return `Remove ${itemName || "this item"} from the bin`;
	const verb =
		action === "take"
			? "Take"
			: action === "move" || action === "move_to"
				? "Move"
				: action === "boneyard"
					? "Send"
					: action === "store_run"
						? "Record buying"
						: "Add";
	const amount = `${plain(qty)} ${uom || ""}`.trim();
	return `${verb} ${amount} of ${itemName || "this item"}${action === "boneyard" ? " to the Boneyard" : ""}`;
}

/**
 * Move to… (v1.692.0): should "Make <destination> this item's bin" start ticked? Yes when the
 * move takes everything on hand at the bin, no for a partial move. That is the server's own
 * rule (`bin_assignments._plan_source`): a make-home move takes the item off its old bin only
 * when the move empties it, so a partial move with the box ticked leaves the item on BOTH bins.
 * Re-applied whenever the quantity changes, until the person touches the box themselves.
 */
export function makeHomeDefault(qty, onHand) {
	const q = Number(qty);
	const have = Number(onHand);
	return Number.isFinite(q) && Number.isFinite(have) && have > 0 && q > 0 && q >= have - 1e-9;
}

// ---------------------------------------------------------------------------
// Job sites (v1.801.0)
// ---------------------------------------------------------------------------

/**
 * The places an item is on hand, split into the shop's and the job sites'. Material sent to a
 * job sits in that job's own site warehouse (`inventory_enhancements/job_sites.py`), and the
 * server marks each such place `job_site`. The page names the two apart: stock on a job site
 * can be brought back, but it is not stock the shop has, and "Also at: Job Site …" under an
 * empty shelf would send somebody to buy nothing while a job goes short.
 *
 * The Project Shelf (v1.817.0, `project_shelf`) is the third kind: in the building, and
 * bought for a job. It is never one of the shop's places either.
 */
export function splitPlaces(places) {
	const shop = [];
	const shelf = [];
	const sites = [];
	for (const place of Array.isArray(places) ? places : []) {
		if (!place) continue;
		(place.project_shelf ? shelf : place.job_site ? sites : shop).push(place);
	}
	return { shop, shelf, sites };
}

/**
 * "Show on map" (v1.818.0): the Warehouse Map page's address for a location (`w`) or an item
 * (`item`). The map is a Desk page; its own server call decides which map and box to show.
 * Nothing to point at is no link ("").
 */
export function mapUrl(target) {
	const t = target || {};
	const w = typeof t.w === "string" ? t.w.trim() : "";
	const item = typeof t.item === "string" ? t.item.trim() : "";
	if (w) return `/desk/warehouse-map?w=${encodeURIComponent(w)}`;
	if (item) return `/desk/warehouse-map?item=${encodeURIComponent(item)}`;
	return "";
}

/**
 * The job a take is charged to. At a job site it is that site's own job, whatever job the
 * chip at the top remembers from earlier in the shift; the server applies the same rule
 * (`job_site_rules.site_take_project`), so this only keeps the page from asking for a job
 * the take already has. Elsewhere it is the picked job, or none.
 */
export function takeProject(item, job) {
	const site = item && item.job_site;
	if (site && site.project) return site.project;
	return job && job.project ? job.project : undefined;
}

// ---------------------------------------------------------------------------
// The Project Shelf (v1.817.0)
// ---------------------------------------------------------------------------

/**
 * Whether a take must name a job before it is sent: always at the Project Shelf (every unit
 * there belongs to one), elsewhere when the setting says so. Never when the take already has
 * one (`project`: the run's job, or a job site's own). The server refuses the same takes
 * (`project_shelf_rules.take_needs_job`); this keeps the page from sending one it would refuse.
 */
export function takeNeedsJob(item, requireSetting, project) {
	if (project) return false;
	return !!(Number(requireSetting) || (item && item.project_shelf));
}

/**
 * The question a move asks about its job, from its two ends (each `{project_shelf, job_site}`):
 * "off" when stock leaves the Project Shelf for a bin (which job was it bought for), "onto"
 * when stock is set aside on the shelf (which job is it for), "" when the move asks nothing.
 * A move between the shelf and a job site asks nothing: the site's job is the answer. Nor does a
 * move between two locations of the shelf (v1.856.0, one bay to another): the stock stays on the
 * shelf and whose it is does not change. The server's rule is `project_shelf_rules.move_project`.
 */
export function moveJobMode(source, destination) {
	if (!source || !destination) return "";
	if (source.project_shelf && destination.project_shelf) return "";
	if (source.project_shelf && !destination.job_site) return "off";
	if (destination.project_shelf && !source.job_site) return "onto";
	return "";
}

/** The jobs that really hold an item on the shelf: a job and a quantity above zero. */
function heldJobs(jobs) {
	return (Array.isArray(jobs) ? jobs : []).filter((job) => job && job.project && Number(job.qty) > 0);
}

/**
 * The job a move off the shelf starts on: the one job that holds the item there, or null when
 * the person has to say. That is when none or several hold it, and also when `exact` is not
 * true: the jobs then do not account for every unit on the shelf (a count, a move with no job
 * on it), so hanging what is there on the one job that has a tag would be a guess. The server
 * applies the same test when the page sends no job (`project_shelf_rules.item_exact`).
 */
export function soleShelfJob(jobs, exact) {
	const held = heldJobs(jobs);
	if (exact !== true || held.length !== 1) return null;
	return { project: held[0].project, project_name: held[0].project_name || held[0].project };
}

/** "Water Wall (3), Lobby (2), and 1 more": the jobs that hold an item on the shelf. "" for none. */
export function shelfJobsText(jobs, max = 3) {
	const held = heldJobs(jobs);
	if (!held.length) return "";
	const shown = held.slice(0, max).map((job) => `${job.project_name || job.project} (${plain(job.qty)})`);
	return `${shown.join(", ")}${held.length > max ? `, and ${held.length - max} more` : ""}`;
}

// ---------------------------------------------------------------------------
// Store runs (v1.536.0): "Bought on a store run"
// ---------------------------------------------------------------------------

/** The reasons, as stored (`stock_scan_rules.STORE_RUN_REASONS`). */
export const REASON_OUT_OF_STOCK = "A stocked item was out";
export const REASON_NOT_STOCKED = "Not something we stock";
export const REASON_ONLY_THIS_JOB = "Only for this job";

/** The dearest one part a counter sells (`stock_scan_rules.MAX_UNIT_PRICE`): a barcode typed into the price, not a rule. */
export const MAX_UNIT_PRICE = 100000;
export const MAX_RECEIPT_TOTAL = 1000000;

/**
 * A run id: `sr-<time>-<random>`, the client_ref shape with its own prefix. Minted ONCE per new
 * run and kept with the pending save, because it is part of `saveKey`: a retry that minted a
 * second id would be a different save with a fresh client_ref, and post the line twice.
 */
export function mintRunId(now, random) {
	return `sr-${mintRef(now, random).slice(3)}`;
}

/** "Lowes" and "Lowe's" are one store (`stock_scan_rules.store_key`). */
export function storeKey(name) {
	return String(name || "")
		.toLowerCase()
		.replace(/[^a-z0-9]/g, "");
}

function moneyNumber(text) {
	const cleaned = String(text === null || text === undefined ? "" : text).replace(/[\s,$]/g, "");
	if (!cleaned) return null;
	if (!/^\d*\.?\d+$|^\d+\.$/.test(cleaned)) return NaN;
	return Number(cleaned);
}

/** "$4.97"; four places when a unit price needs them ("$0.4970"). `stock_scan_rules.money`. */
export function money(value) {
	const n = toNumber(value);
	if (n === null) return "";
	const cents = n * 100;
	const places = Math.abs(cents - Math.round(cents)) > 1e-6 ? 4 : 2;
	return `$${n.toLocaleString("en-US", { minimumFractionDigits: places, maximumFractionDigits: places })}`;
}

/** The price each, before tax, typed on the page: `{rate, problem}` (`stock_scan_rules.check_price`). */
export function validPrice(text) {
	const n = moneyNumber(text);
	if (n === null) return { rate: null, problem: "Enter the price each, before tax, as it is on the receipt." };
	if (Number.isNaN(n)) return { rate: null, problem: "Numbers only, like 4.97." };
	if (!(n > EPSILON)) return { rate: null, problem: "The price must be more than zero." };
	if (n > MAX_UNIT_PRICE) return { rate: null, problem: `${money(n)} each is more than a counter sells anything for. Check the price.` };
	return { rate: n, problem: null };
}

/** The receipt's total, tax included: `{total, problem}` (`stock_scan_rules.check_receipt_total`). */
export function validTotal(text) {
	const n = moneyNumber(text);
	if (n === null) return { total: null, problem: "Enter the receipt's total, tax included." };
	if (Number.isNaN(n)) return { total: null, problem: "Numbers only, like 23.41." };
	if (!(n > EPSILON)) return { total: null, problem: "The receipt total must be more than zero." };
	if (n > MAX_RECEIPT_TOTAL) return { total: null, problem: `${money(n)} is more than one receipt. Check the total.` };
	return { total: n, problem: null };
}

/**
 * Whether a run still takes lines: on the day it was started (`stock_scan_rules.run_is_open`),
 * by anyone. `today` is the site's date from the boot. The server decides again on every save.
 */
export function runIsOpen(run, today) {
	if (!run || typeof run !== "object" || !run.run) return false;
	if (run.open === false) return false;
	return !!today && String(run.started_on || "").slice(0, 10) === String(today).slice(0, 10);
}

/** How long after its last line another person's run is still offered as "Add to ‹name›'s run". */
export const OTHERS_RUN_HOURS = 3;

/**
 * A server time ("2026-09-24 10:42:00.123456", the site's own clock and zone) as milliseconds
 * on one scale, or null. Read as UTC fields on purpose: only differences between two such
 * times are ever taken, so the phone's zone never enters into it.
 */
export function siteTimeMs(value) {
	const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(value || ""));
	if (!m) return null;
	return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] || 0));
}

/**
 * Whether the page offers "Add to …" for an open run. The person's own runs, always (an emptied
 * one included: it reopens with its header to correct). Another person's only while it has a
 * line and that line is under OTHERS_RUN_HOURS old by the site's clock (`siteNowMs`, from
 * `boot.now` plus the time since the page loaded): Finish is kept on the starter's phone only,
 * so without this a second trip to the same store that afternoon would be one tap from being
 * added to the morning's run — its receipt, its total — and the KPI would merge the two trips.
 * No clock, no offer: starting a new run is the safe side. The server takes a line for any run
 * all day; this is only what the page puts under the thumb.
 */
export function runOffered(run, user, siteNowMs) {
	if (!run || !run.run) return false;
	if (run.started_by && run.started_by === user) return true;
	if (!(Number(run.lines) > 0)) return false;
	const last = siteTimeMs(run.last_at);
	if (last === null || typeof siteNowMs !== "number" || !Number.isFinite(siteNowMs)) return false;
	return siteNowMs - last <= OTHERS_RUN_HOURS * 3600 * 1000;
}

/**
 * The new-run header for a run whose every line was undone (`lines` 0): its old store, day,
 * photo, total and number, to correct and record again under the same run id. The server takes
 * a run's header from its first Posted line, so with none left the next line's header is the
 * run's (`api.stock_scan._run_head`).
 */
export function reopenedDraft(run, today) {
	const r = run || {};
	const total = Number(r.receipt_total);
	return {
		run: r.run,
		supplier: r.supplier || "",
		bought: boughtLabel(r.bought, today) === "yesterday" ? "yesterday" : "today",
		photo: r.receipt_photo || "",
		receipt_number: r.receipt_number || "",
		receipt_total: total > 0 ? String(total) : "",
		reopened: true,
	};
}

/** A receipt total more than this much above the lines is flagged: the KPI's own band (metrics.STORE_RUN_TAX_ALLOWANCE). */
export const RECEIPT_CHECK_ABOVE = 0.15;
/** Utah's combined sales tax, roughly: the band the page shows as "about $X–$Y with tax". */
export const TAX_BAND = [0.06, 0.09];

/**
 * `{low, high}` — the lines plus tax — when a run's receipt total is more than
 * RECEIPT_CHECK_ABOVE above what its lines cost before tax, else null. A mistyped total (234.10
 * for 23.41) rides on every receipt of the run and into the KPI, so Finish says "Check the
 * receipt total". Only Finish: mid-run it nearly always means lines still to come, so the joined
 * run's header shows progress instead. Nothing recorded yet, nothing to compare.
 */
export function receiptCheck(total, amount) {
	const t = toNumber(total);
	const a = toNumber(amount);
	if (t === null || a === null || !(a > EPSILON)) return null;
	if (t <= a * (1 + RECEIPT_CHECK_ABOVE) + 0.05) return null;
	const round = (n) => Math.round(n * 100) / 100;
	return { low: round(a * (1 + TAX_BAND[0])), high: round(a * (1 + TAX_BAND[1])) };
}

/** "Home Depot run · 2 items · $14.91 before tax" — the run bar and the "Add to…" rows. */
export function runSummary(run) {
	const r = run || {};
	const lines = Number(r.lines || 0);
	const parts = [`${r.supplier_name || r.supplier || "Store"} run`, `${lines} ${lines === 1 ? "item" : "items"}`];
	if (Number(r.amount) > 0) parts.push(`${money(r.amount)} before tax`);
	return parts.join(" · ");
}

/** "Today" / "Yesterday" / "Sep 21" for a run's day bought. */
export function boughtLabel(bought, today) {
	const day = String(bought || "").slice(0, 10);
	if (!day) return "";
	if (today && day === String(today).slice(0, 10)) return "today";
	const t = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(today || ""));
	if (t) {
		const prev = new Date(Date.UTC(Number(t[1]), Number(t[2]) - 1, Number(t[3]) - 1)).toISOString().slice(0, 10);
		if (day === prev) return "yesterday";
	}
	return shortDate(day);
}

/**
 * Whether an item is a stocked item: it has a reorder rule (the KPI's own definition). The server
 * says so in `has_reorder_rule` (v1.732.0: a rule that reorders at 0 is a rule, though its level is
 * 0). A payload without it, an older one, falls back to the level being above 0.
 */
export function stockedItem(reorderLevel, hasRule) {
	if (hasRule !== undefined && hasRule !== null) return !!Number(hasRule);
	return Number(reorderLevel) > 0;
}

/**
 * The reason to start on. A stocked item (`stockedItem`) bought at a counter means "A stocked item
 * was out"; anything else, a new item included, is "Not something we stock".
 */
export function suggestedReason(reorderLevel, isNewItem, hasRule) {
	return !isNewItem && stockedItem(reorderLevel, hasRule) ? REASON_OUT_OF_STOCK : REASON_NOT_STOCKED;
}

/**
 * A reason that contradicts the item, or `null`. Purchasing raises a minimum on "A stocked item
 * was out" and considers the kit on "Not something we stock", so a wrong one sends them the
 * wrong way. A warning, never a refusal: the technician may know better.
 */
export function reasonWarning(reason, reorderLevel, isNewItem, hasRule) {
	const level = Number(reorderLevel) || 0;
	const stocked = stockedItem(reorderLevel, hasRule);
	if (reason === REASON_NOT_STOCKED && !isNewItem && stocked) {
		return level > 0
			? `ERPNext keeps a minimum of ${plain(level)} of this item, so it is a stocked item. "${REASON_OUT_OF_STOCK}" is probably the reason.`
			: `ERPNext reorders this item when it runs out, so it is a stocked item. "${REASON_OUT_OF_STOCK}" is probably the reason.`;
	}
	if (reason === REASON_OUT_OF_STOCK && (isNewItem || !stocked)) {
		return isNewItem
			? `A new item is not stocked yet. "${REASON_NOT_STOCKED}" is probably the reason.`
			: `This item has no minimum in ERPNext, so it is not a stocked item yet. "${REASON_NOT_STOCKED}" is probably the reason.`;
	}
	return null;
}

/** The item's open purchase-order lines at the chosen store: a store run for one is the pickup. */
export function ordersAtStore(item, store) {
	const key = storeKey(store && (store.supplier_name || store.supplier));
	const alt = storeKey(store && store.supplier);
	if (!key) return [];
	return ((item && item.open_orders) || []).filter((line) => {
		const k1 = storeKey(line.supplier_name);
		const k2 = storeKey(line.supplier);
		return k1 === key || k2 === key || k1 === alt || k2 === alt;
	});
}

// ---------------------------------------------------------------------------
// Images, jobs, words
// ---------------------------------------------------------------------------

/**
 * Whether an Item's `image` may go in an `<img src>`: a same-origin path (`/files/…`,
 * `/private/files/…`) or an https URL. Never `data:`, `javascript:`, plain http (mixed
 * content), or a protocol-relative `//host` — and never a string with a tab, newline or
 * backslash, which URL parsers strip or read as `/`, turning `/\host` into `//host`.
 */
export function isSafeImage(src) {
	if (typeof src !== "string" || !src) return false;
	if (/[\x00-\x1f\x7f\\]/.test(src)) return false;
	if (/^https:\/\/./i.test(src)) return true;
	return src[0] === "/" && src[1] !== "/";
}

/** Whether a job picked at `savedAtMs` has lapsed: older than 12 h, or stamped in the future. */
export function jobExpired(savedAtMs, nowMs) {
	const saved = toNumber(savedAtMs);
	if (saved === null || saved <= 0) return true;
	const now = toNumber(nowMs) === null ? Date.now() : toNumber(nowMs);
	return now - saved > JOB_TTL_MS || saved - now > 5 * 60 * 1000;
}

/**
 * The job remembered on this phone, if it is still this person's: stored by `user`, not
 * lapsed. A phone handed to the next person on a shift must not charge their takes to the
 * job somebody else picked (the stored job carries who picked it; one without is nobody's).
 */
export function rememberedJob(stored, user, nowMs) {
	if (!stored || typeof stored !== "object" || !stored.project) return null;
	if (!user || stored.user !== user) return null;
	return jobExpired(stored.saved_at, nowMs) ? null : stored;
}

/** Up to two letters for an item with no picture: "Ball Valve 2in" → "BV". */
export function initials(name) {
	const words = String(name || "").match(/[A-Za-z0-9]+/g) || [];
	const letters = words.slice(0, 2).map((w) => w[0].toUpperCase()).join("");
	return letters || "?";
}

/**
 * "2:14 PM" for a save made today, "Sep 21" before that. `posted_at` is the site's wall-clock
 * time as text; it is read as text, never through `Date`, so a phone in another time zone
 * cannot shift it.
 */
export function formatWhen(postedAt, today) {
	const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(postedAt || ""));
	if (!m) return "";
	const [, y, mo, d, hh, mm] = m;
	if (today && String(today).slice(0, 10) === `${y}-${mo}-${d}`) {
		const h = Number(hh);
		return `${h % 12 || 12}:${mm} ${h < 12 ? "AM" : "PM"}`;
	}
	const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
	return `${months[Number(mo) - 1] || mo} ${Number(d)}`;
}

/** "Sep 30" for a `YYYY-MM-DD` date, or "". */
export function shortDate(value) {
	const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ""));
	if (!m) return "";
	const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
	return `${months[Number(m[2]) - 1] || m[2]} ${Number(m[3])}`;
}

/** What a saved row did, in a few words: "Took 3 Unit". */
export function logHeadline(log) {
	const amount = `${plain(log && log.qty)} ${(log && log.stock_uom) || ""}`.trim();
	switch (log && log.action) {
		case "Take":
			return `Took ${amount}`;
		case "Receive":
			return `Received ${amount}`;
		case "Add Without PO":
			// With a job it was parts coming back from that job (`api/stock_scan.add`).
			return log.project ? `Returned ${amount}` : `Added ${amount}`;
		case "Move":
			return `Moved ${amount}`;
		case "Store Run":
			return `Bought ${amount}`;
		// Bin assignments (v1.692.0 on this page; logged since v1.689.0).
		case "Move To":
			return `Moved ${amount}`;
		case "Boneyard":
			return `Boneyard ${amount}`;
		case "Unassign":
			return "Off the bin";
		case "Assign":
			return "On the bin";
		case "Count":
			return `Counted ${amount}`;
		default:
			return amount;
	}
}

/**
 * Draw "Report a problem"? The capture recorder is on the page (`window.ee_capture`) and Frappe's
 * login cookie says System User — the same cookie test as capture/launcher.js, which this bundle
 * may not import. Only a hint: the server checks again on submit.
 */
export function reportAvailable(capture, cookie) {
	return !!(capture && typeof capture.open === "function") && /(?:^|;\s*)system_user=yes(?:;|$)/.test(String(cookie || ""));
}

/** The Undo confirmation: "Undo: took 3 Unit of Widget from Bin A1-3-1?" */
export function undoQuestion(log) {
	const l = log || {};
	const amount = `${plain(l.qty)} ${l.stock_uom || ""}`.trim();
	const item = l.item_name || l.item_code || "this item";
	const here = l.warehouse_name || l.warehouse || "this location";
	switch (l.action) {
		case "Take":
			return `Undo: took ${amount} of ${item} from ${here}?`;
		case "Receive":
			return `Undo: received ${amount} of ${item} into ${here}${l.purchase_order ? ` on ${l.purchase_order}` : ""}?`;
		case "Add Without PO":
			return l.project
				? `Undo: returned ${amount} of ${item} to ${here} from ${l.project}?`
				: `Undo: added ${amount} of ${item} to ${here}?`;
		case "Move":
			return `Undo: moved ${amount} of ${item} from ${l.from_warehouse_name || l.from_warehouse || "another location"} to ${here}?`;
		case "Store Run": {
			// One line is one receipt: undoing it cancels that receipt and leaves the rest of the run.
			let text = `Undo buying ${amount} of ${item} at ${l.supplier || "the store"}? Its receipt is canceled.`;
			if (l.created_item) text += " The new item stays for Purchasing to review.";
			if (l.store_run_reason === REASON_ONLY_THIS_JOB && !l.non_stock_item) {
				text += " If you already took them to the job, undo that take first.";
			}
			return text;
		}
		// Bin assignments (v1.692.0). `warehouse` is where the stock went (the destination, the
		// boneyard) or the bin itself; `from_warehouse` the bin it left.
		case "Move To": {
			const from = l.from_warehouse_name || l.from_warehouse || "its old bin";
			const text = `Undo: moved ${amount} of ${item} from ${from} to ${here}?`;
			// Undo restores exactly the rules the move changed (`bin_assignments.restore`).
			return l.moved_home ? `${text} Its bins go back to how they were.` : text;
		}
		case "Boneyard": {
			const from = l.from_warehouse_name || l.from_warehouse || "its bin";
			// `source_kept === false`: the trip emptied the bin and took the item off it.
			return `Undo: sent ${amount} of ${item} from ${from} to the Boneyard?${l.source_kept === false ? ` It goes back on ${from}.` : ""}`;
		}
		case "Unassign":
			return `Undo: took ${item} off ${here}? It goes back on that bin.`;
		case "Assign":
			return `Undo: put ${item} on ${here}?`;
		case "Count":
			return `Undo: counted ${amount} of ${item} at ${here}? The count goes back to what it was.`;
		default:
			return `Undo this save of ${amount} of ${item}?`;
	}
}


// ---------------------------------------------------------------------------
// The unit cost an item with none on record is asked for (TASK-2026-02914)
// ---------------------------------------------------------------------------

/** The most one unit may be said to cost: `stock_scan_rules.MAX_UNIT_COST`, which a test holds equal. */
export const MAX_UNIT_COST = 100000;

/** The most one add or count may put in at a typed cost, quantity times cost: `stock_scan_rules.MAX_ADD_VALUE`. */
export const MAX_ADD_VALUE = 25000;

/**
 * Whether a save's answer is not a save but the question "what does one cost?": `add` (and the Bin
 * Manager's count) answer `{needs_valuation_rate: true, ...}` for an item ERPNext would refuse to post
 * for want of a cost. Nothing was posted, and nothing may be reported as saved.
 */
export function isCostPrompt(result) {
	return !!(result && typeof result === "object" && result.needs_valuation_rate === true);
}

/**
 * Whether a save's answer is the question "what did one cost?" for an order line with no price
 * (v1.809.0): `add` answers `{needs_order_price: true, ...}` when the line being received is a stock
 * item's and its order has no price on it. Nothing was posted.
 */
export function isOrderPricePrompt(result) {
	return !!(result && typeof result === "object" && result.needs_order_price === true);
}

/**
 * What the person typed as the price of one unit on the order: `{rate}` or `{problem}`. The same
 * reading of a number as `unitCostProblem`, without the cap on a without-order add: this is the
 * order's own price. At most MAX_UNIT_PRICE (above), which `receipt_price_rules.MAX_UNIT_PRICE`
 * equals; the server checks it again (`receipt_price_rules.checked_price`).
 */
export function orderPriceProblem(text, uom) {
	const per = uom ? ` per ${uom}` : "";
	const raw = String(text === null || text === undefined ? "" : text).trim();
	if (!raw) return { problem: `Enter the price${per}.` };
	if (raw.includes(",") && !/^\d{1,3}(,\d{3})+(\.\d*)?$/.test(raw)) {
		return { problem: `Enter the price${per} as a number, like 12.50.` };
	}
	const plainText = raw.replace(/,/g, "");
	if (!/^(\d+\.?\d*|\.\d+)$/.test(plainText)) return { problem: `Enter the price${per} as a number, like 12.50.` };
	const rate = Number(plainText);
	if (!Number.isFinite(rate) || rate < 0.005) return { problem: `The price${per} must be more than 0.` };
	if (rate > MAX_UNIT_PRICE) {
		return { problem: `A price${per} above ${MAX_UNIT_PRICE.toLocaleString("en-US")} is not right. Check the number.` };
	}
	return { rate: Math.round(rate * 1e6) / 1e6 };
}

/**
 * The words of that question, from the server's payload. Three people (`receipt_price_rules`): one who
 * may price the order, one who may only mark the line free, and one who can do neither. For the last
 * the server has already asked purchasing (`asked`, their names) and the sheet only says so.
 */
export function orderPriceText(prompt, qty) {
	const p = prompt || {};
	const uom = p.uom || "unit";
	const name = p.item_name || p.item_code || "this item";
	const order = p.purchase_order || "the purchase order";
	const asked = Array.isArray(p.asked) ? p.asked.filter(Boolean) : [];
	const stuck = !p.can_price && !p.can_mark_free;
	const who = asked.length > 1 ? `${asked.slice(0, -1).join(", ")} and ${asked[asked.length - 1]}` : asked[0];
	const askedLine = asked.length
		? `${who} ${asked.length === 1 ? "has" : "have"} been asked to put the price on the order.`
		: "Tell purchasing it needs a price.";
	let note;
	if (p.can_price) {
		note = `The price is put on ${order}, and the ${qty === undefined || qty === "" ? "goods are" : `${plain(qty)} you counted are`} received at it.`;
	} else if (p.can_mark_free) {
		note = "If it was not free, stop: purchasing has to put the price on the order first.";
	} else {
		note = `Nothing was received. ${askedLine} Set it aside and receive it once the order has a price.`;
	}
	return {
		title: stuck ? "This one can't be received yet" : "What did one cost?",
		lead: `${order} has no price for ${name}. Stock comes in at the price on the order, so it can't be received without one.`,
		label: `Price per ${uom}`,
		per: `Enter what ONE ${uom} cost, not the total. It is on the packing slip or the invoice.`,
		cannot: p.why || `You can't set prices on ${order}. Purchasing can.`,
		reasonLabel: "Why was it free?",
		reasonHint: "A free sample, a warranty replacement.",
		reasonMissing: "Say why it was free.",
		note,
		button: "Receive at this price",
		free: "It was free",
		stop: stuck ? "OK" : "Stop",
	};
}

/**
 * What the person typed as a unit cost: `{rate}` or `{problem}`. A positive number, at most
 * MAX_UNIT_COST; the server checks it again (`check_unit_cost`). Thousands commas are allowed
 * ("1,250.50"), and a comma used as a decimal ("2,5") is refused rather than read as 25. With the
 * quantity being added (`qty`), the total may not be more than `maxValue` (the server's MAX_ADD_VALUE,
 * which it sends with its question): saying an unpriced item is worth that much is for a purchase order or
 * a stock manager. The server checks all of it again.
 */
export function unitCostProblem(text, uom, qty, maxValue) {
	const per = uom ? ` per ${uom}` : "";
	const raw = String(text === null || text === undefined ? "" : text).trim();
	if (!raw) return { problem: `Enter the unit cost${per}.` };
	if (raw.includes(",") && !/^\d{1,3}(,\d{3})+(\.\d*)?$/.test(raw)) {
		return { problem: `Enter the unit cost${per} as a number, like 12.50.` };
	}
	const plainText = raw.replace(/,/g, "");
	if (!/^(\d+\.?\d*|\.\d+)$/.test(plainText)) return { problem: `Enter the unit cost${per} as a number, like 12.50.` };
	const rate = Number(plainText);
	if (!Number.isFinite(rate) || rate <= 0) return { problem: `The unit cost${per} must be more than 0.` };
	if (rate > MAX_UNIT_COST) {
		return { problem: `A unit cost${per} above ${MAX_UNIT_COST.toLocaleString("en-US")} is not right. Check the number.` };
	}
	const limit = Number(maxValue) > 0 ? Number(maxValue) : MAX_ADD_VALUE;
	const count = Number(qty);
	if (Number.isFinite(count) && count > 0 && count * rate > limit + 1e-9) {
		return {
			problem: `${plain(count)} at ${plain(rate)} each is ${(count * rate).toLocaleString("en-US", { maximumFractionDigits: 2 })} of stock, and one add may put in at most ${limit.toLocaleString("en-US")}. Receive it on its purchase order, or ask a Stock Manager to post it in the Desk.`,
		};
	}
	return { rate: Math.round(rate * 1e6) / 1e6 };
}

/**
 * The words of the question, from the server's payload. `qty` is what is being added or counted
 * (a number or text); `verb` is "add" or "count in". The cost is per stock unit, said twice, because it
 * sets the value of the stock in the books.
 */
export function costPromptText(prompt, qty, verb) {
	const p = prompt || {};
	const uom = p.uom || "unit";
	const name = p.item_name || p.item_code || "this item";
	const hint = p.suggestion
		? `Suggested: ${plain(p.suggestion)} per ${uom}, from ${p.source || "an earlier price"}. Change it if that is not right.`
		: "There is no earlier price on file for it. Ask the office if you are not sure.";
	return {
		title: "What does one cost?",
		lead: `No cost is on record for ${name}, and ERPNext needs one to ${verb || "add"} ${qty === undefined || qty === "" ? "it" : `${plain(qty)} ${uom}`}.`,
		label: `Unit cost per ${uom}`,
		per: `Enter what ONE ${uom} costs, not the total.`,
		hint,
		// A count is not flagged for review (only an add without a purchase order is), so it does not say so.
		note:
			verb === "count in"
				? "It is used for this one count only. The item's price is not changed."
				: "It is used for this one addition only. The item's price is not changed, and a stock manager reviews it.",
		value: p.suggestion ? plain(p.suggestion) : "",
		button: verb === "count in" ? "Count with this cost" : "Add with this cost",
	};
}
