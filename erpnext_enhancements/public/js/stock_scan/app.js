/**
 * The Stock Scan page (`/stock-scan`): scan a location label, see what is kept there, take
 * parts out or put stock in with − / + and Save, scan the next label.
 *
 * Who holds this phone: a technician with parts in one hand, or a receiver with a box, in a
 * dim warehouse on a weak signal. So: big targets, few words, an answer on every tap, and
 * every error says what to do next. Plain DOM and no framework: this is a website route, and
 * none of Desk's client libraries are loaded on it.
 *
 * VIEWS. `start` → `location` → `item` (an item at a location, with the stepper), plus `free`
 * (an item found by search with no location open: "Where is it?"). Navigation is an in-memory
 * back stack, mirrored into browser history entries that carry NO URL (nav.js), so the phone's
 * Back and Forward walk the screens and Back closes a sheet first. The URL itself never
 * changes — no URL argument, no hash: iOS Safari asks for camera permission again whenever the
 * URL changes, and the camera is used on every shelf. `BROWSER_HISTORY` switches the mirror off.
 *
 * "Report a problem" (the capture panel, WI-079) opens from the header on every view. The panel
 * owns its own history entry and its own Back; this page stands aside while it is open.
 *
 * STORE RUNS (v1.536.0, POL-0602 §4.7-4.8): "Bought on a store run" on + records a part bought
 * at a walk-in counter — one line per save, a submitted Purchase Receipt with no PO — with the
 * store, the price, the reason, the job and the receipt photo; a run id ties one trip's lines
 * together and the run bar keeps it in view while the technician scans the next bin. A part
 * not in ERPNext gets a quick Item, its name checked live against the naming rules with the
 * nearest existing items shown first. `boot.store_run` is null wherever that is not set up, and
 * then none of it appears.
 *
 * BIN ASSIGNMENTS (v1.692.0, server side `inventory_enhancements/bin_assignments.py`): on an item
 * at a bin, **Move to…** pushes stock out to another location (anyone who can take stock; the
 * "Make <there> this item's bin" box only with `boot.can_manage`), and **Remove from this bin**
 * takes the item off the bin's list (only with `can_manage`), offering Move to… or Send to the
 * Boneyard first while stock is still recorded there. Both are sheets like every other, so the
 * phone's Back closes them, and their saves land in Recent with Undo like every other save.
 *
 * SAVES post immediately (submitted vouchers) and can be undone for a while. Each intended
 * save carries a `client_ref`; a retry after no answer reuses it (for `RETRY_WINDOW_MS`), so
 * the server returns the first save instead of posting twice (`logic.saveKey` /
 * `logic.mayHaveSaved` / `logic.keptRef`). A save's answer belongs to the view that sent it:
 * if the person has moved on by the time it arrives, a failure is raised as a toast naming the
 * item rather than written into whatever is on screen now (`post`).
 */

import { BIN, M, RET, call, upload } from "./transport.js";
import {
	MAX_QTY,
	REASON_ONLY_THIS_JOB,
	boughtLabel,
	clampChange,
	describeChange,
	formatWhen,
	jobExpired,
	keptRef,
	logHeadline,
	makeHomeDefault,
	mapUrl,
	mayHaveSaved,
	moveJobMode,
	mintRef,
	mintRunId,
	money,
	ordersAtStore,
	costPromptText,
	isCostPrompt,
	isOrderPricePrompt,
	orderPriceProblem,
	orderPriceText,
	parseQty,
	plain,
	reasonWarning,
	receiptCheck,
	rememberedJob,
	reopenedDraft,
	reportAvailable,
	runIsOpen,
	runOffered,
	runSummary,
	saveKey,
	shelfJobsText,
	soleShelfJob,
	splitPlaces,
	takeNeedsJob,
	takeProject,
	saveLabel,
	scanFailure,
	shortDate,
	siteTimeMs,
	suggestedReason,
	undoQuestion,
	unitCostProblem,
	validPrice,
	validTotal,
} from "./logic.js";
import { append, button, el, fill, glyph, icon, img, input, select, shrinkPhoto, thumb } from "./dom.js";
import {
	ask,
	busy,
	buzz,
	closeAllSheets,
	mountToasts,
	onSheetChange,
	readTheme,
	setTheme,
	sheet,
	sheetDepth,
	syncThemeMeta,
	toast,
	whenNoSheets,
} from "./ui.js";
import { openScanner } from "./scanner.js";
import { NavHistory } from "./nav.js";

/**
 * Browser Back/Forward (nav.js). `false` turns off the page's OWN history entries — screens and
 * sheet markers — and puts it back on its in-memory stack alone (NavHistory with no history
 * object does nothing). The switch people actually use is the "Turn Off Browser Back on Stock
 * Scan" box in Inventory Scanner Settings, which reaches the page as `settings.browser_history`
 * = 0 and does the same without a deploy, if an iPhone ever re-prompts for the camera. The
 * report form pushes an entry of its own while it is open; the template hands the same setting
 * to capture/panel.js as `EE_CAPTURE.history` (`wantsHistoryEntry`), so the box turns off both.
 */
const BROWSER_HISTORY = true;

const JOB_KEY = "ee_ss_job";
const RECENT_LIMIT = 12;
const SEARCH_DEBOUNCE_MS = 250;
const START = { name: "start" };
const STILL_SAVING = "Your last save is still going through. Try again in a moment.";
const REPEATED = "That save was already recorded — nothing new was posted. Tap Save again to record another.";
/** How a store run's wrong receipt total is put right: its receipts are submitted, so they are undone and recorded again. */
const RESTART_RUN =
	"If the total is wrong, undo the run's lines (under Recent, on the start screen) and record them again: the run then asks for its receipt again, filled in to correct. Past the undo window, tell Purchasing.";

/** The only cure for a lost session or a stale CSRF token (`StockScanCallError.needsReload`). */
const RELOAD = { label: "Reload", onClick: () => window.location.reload() };

function needsReload(error) {
	return !!(
		error &&
		(error.needsReload || error.signedOut || error.status === 401 || error.excType === "CSRFTokenError" || error.excType === "SessionExpired")
	);
}

/**
 * An error line with room for one way out ("Reload"): the stepper's and the Move sheet's.
 * `show(text, action)`; an empty `text` hides it.
 */
/**
 * Why something is going back to a supplier: `supplier_return_rules.REASONS`, in its order.
 * `tests/test_supplier_returns.py` holds the two lists equal.
 */
const RETURN_REASONS = ["Wrong item", "Damaged", "Defective", "Not needed", "Over-shipped", "Other"];

function errorLine(className) {
	const text = el("span", "ee-ss-error-text");
	let onAction = null;
	const act = button("", "ee-ss-btn ee-ss-btn-outline ee-ss-error-action", () => {
		if (onAction) onAction();
	});
	act.hidden = true;
	const node = append(el("div", className), text, act);
	node.setAttribute("role", "alert");
	node.hidden = true;
	return {
		node,
		show(message, action) {
			text.textContent = message || "";
			node.hidden = !message;
			onAction = message && action ? action.onClick : null;
			act.textContent = onAction ? action.label : "";
			act.hidden = !onAction;
		},
	};
}

// ---------------------------------------------------------------------------
// The job picked for this run, remembered on this phone for one shift — and only for the
// person who picked it. Phones get handed on; the next person's takes must not be charged to
// a job they never chose (and may not even be able to see).
// ---------------------------------------------------------------------------

function readJob(user) {
	try {
		const raw = window.localStorage.getItem(JOB_KEY);
		if (!raw) return null;
		const job = rememberedJob(JSON.parse(raw), user);
		if (job) return job;
		// Lapsed, or somebody else's: nobody's job now.
		window.localStorage.removeItem(JOB_KEY);
	} catch (e) {
		/* storage blocked or garbled: no job */
	}
	return null;
}

function writeJob(job) {
	try {
		if (job) window.localStorage.setItem(JOB_KEY, JSON.stringify(job));
		else window.localStorage.removeItem(JOB_KEY);
	} catch (e) {
		/* storage blocked: the job still holds until the page reloads */
	}
}

// ---------------------------------------------------------------------------
// Store runs (v1.536.0): which run this phone is adding to, and which it has finished. Only
// markers live here. The runs themselves come from the server (boot.store_run.open_runs and
// every store-run save's `run`), so a cleared or blocked storage loses nothing but the bar:
// the run is still offered as "Add to your … run" when + is pressed.
// ---------------------------------------------------------------------------

const RUN_KEY_PREFIX = "ee-ss-store-run:";

function readRunState(user) {
	const empty = { current: null, finished: [] };
	try {
		const raw = window.localStorage.getItem(RUN_KEY_PREFIX + (user || ""));
		if (!raw) return empty;
		const value = JSON.parse(raw) || {};
		return {
			current: typeof value.current === "string" ? value.current : null,
			finished: Array.isArray(value.finished) ? value.finished.filter((id) => typeof id === "string").slice(-20) : [],
		};
	} catch (e) {
		return empty;
	}
}

function writeRunState(user, state) {
	try {
		window.localStorage.setItem(RUN_KEY_PREFIX + (user || ""), JSON.stringify(state));
	} catch (e) {
		/* storage blocked: the bar holds until the page reloads, and the run is still offered */
	}
}

/** A form row: a caption over its control. `group` for a set of buttons, which a <label> must not wrap. */
function field(caption, control, note, group) {
	const node = el(group ? "div" : "label", "ee-ss-field");
	const title = el("span", "ee-ss-field-label", caption);
	if (group && control && control.setAttribute) control.setAttribute("aria-label", caption);
	return append(node, title, control, note || null);
}

/** One option of a set that behaves like radio buttons (a store, a day). */
function choiceButton(label, on, onClick) {
	const node = button(label, `ee-ss-choice${on ? " is-on" : ""}`, onClick);
	node.setAttribute("role", "radio");
	node.setAttribute("aria-checked", on ? "true" : "false");
	return node;
}

function firstName(full) {
	return String(full || "").trim().split(/\s+/)[0] || "someone";
}

/** "Bin A1-1-1 · 12 on hand" pieces for a place an item is recorded. */
function placeAmount(place, uom) {
	const onHand = `${plain(place.on_hand)} ${uom || ""}`.trim();
	if (place.available !== undefined && place.available !== null && place.available < place.on_hand) {
		return `${onHand} on hand · ${plain(Math.max(place.available, 0))} free`;
	}
	return `${onHand} on hand`;
}

export class StockScanApp {
	constructor(root, boot) {
		this.root = root;
		this.boot = boot || {};
		this.settings = Object.assign({ require_project_for_take: 0, undo_window_minutes: 0, browser_history: 1 }, this.boot.settings || {});
		this.recent = Array.isArray(this.boot.recent) ? this.boot.recent.slice(0, RECENT_LIMIT) : [];
		this.recentAt = Date.now();
		this.view = START;
		this.back = [];
		this.change = 0;
		// saveKey -> {ref, at}, for every save that got no answer (or a 409) and may have posted:
		// repeating that same save within RETRY_WINDOW_MS, here or after walking elsewhere, must
		// send the same ref. After that the same numbers are a new save (`keptRef`).
		this.pending = new Map();
		// One save at a time. `savingView` is the view that sent it: only that view shows
		// "Saving…", and only that view may be told inline how it went.
		this.saving = false;
		this.savingView = null;
		this.seq = 0; // bumps on every navigation; an answer for an older one is dropped
		this.loads = 0;
		this.job = readJob(this.boot.user);
		this.scanner = null;
		this.startMessage = "";
		this.wedge = "";
		this.wedgeAt = 0;
		this.stepper = null;
		const history = BROWSER_HISTORY && this.settings.browser_history !== 0 ? window.history : null;
		this.nav = new NavHistory(history, mintRef(), { busy: () => this.loads > 0 });
		this.report = null; // the capture panel's handle while it is open
		this.reportWanted = false; // "Report a problem" tapped, the panel still on its way
		this.reportLoading = false; // capture.open() asked and not answered yet (Back may have unwanted it)
		// "Bought on a store run" (v1.536.0): null unless a store is flagged and the fields exist.
		const storeRun = this.boot.store_run;
		this.storeRun = storeRun && Array.isArray(storeRun.suppliers) && storeRun.suppliers.length ? storeRun : null;
		this.runs = this.storeRun && Array.isArray(this.storeRun.open_runs) ? this.storeRun.open_runs.slice() : [];
		this.runState = readRunState(this.boot.user);
		// The site's clock at boot, and when that was here: `siteNow()` for how long ago another
		// person's run was last added to, without the phone's own clock or zone.
		this.bootNow = siteTimeMs(this.boot.now);
		this.bootAt = Date.now();
		// The run not saved yet: its id is minted once and kept with its photo and header until a
		// line posts, so a retry after no answer (or reopening the sheet) sends the SAME run id.
		this.newRun = null;
		// The last line's reason and job, offered again on the next line of the same run.
		this.lastLine = null;
		this.runBar = null;
	}

	// -----------------------------------------------------------------------
	// Shell
	// -----------------------------------------------------------------------

	mount() {
		const root = this.root;
		fill(root);
		root.setAttribute("aria-busy", "false");

		this.progress = el("div", "ee-ss-progress");
		this.progress.setAttribute("aria-hidden", "true");
		this.titleEl = el("div", "ee-ss-top-title", "Stock Scan");
		this.jobChip = button("", "ee-ss-job-chip", () => this.pickJob());
		// "Report a problem" (the capture panel, WI-079), in the header on every view: the floating
		// launcher would sit on Scan. Hidden when the recorder is not on the page or the viewer is
		// not a System User (the server checks again).
		this.reportBtn = button([icon("report"), el("span", "ee-ss-top-btn-text", "Report")], "ee-ss-top-btn", () => this.openReport());
		this.reportBtn.setAttribute("aria-label", "Report a problem");
		this.reportBtn.setAttribute("aria-haspopup", "dialog");
		this.reportBtn.hidden = !reportAvailable(window.ee_capture, document.cookie);
		this.top = append(el("header", "ee-ss-top"), this.titleEl, this.jobChip, this.reportBtn, this.progress);

		this.main = el("main", "ee-ss-main");
		// The open store run on this phone, above every view while it lasts (render keeps it first).
		this.runBar = el("div", "ee-ss-runbar");
		this.runBar.setAttribute("role", "status");
		this.runBar.hidden = true;

		this.scanLabel = el("span", null, "Scan");
		this.scanBtn = button([icon("scan"), this.scanLabel], "ee-ss-btn ee-ss-btn-primary ee-ss-bar-scan", () => this.scan());
		this.searchBtn = button([icon("search"), el("span", null, "Search")], "ee-ss-btn ee-ss-btn-outline ee-ss-bar-search", () =>
			this.openSearch()
		);
		const bar = append(el("nav", "ee-ss-bar"), this.scanBtn, this.searchBtn);
		bar.setAttribute("aria-label", "Scan or search");

		append(root, this.top, this.main, bar);
		mountToasts();
		this.renderJobChip();
		this.renderRunBar();
		syncThemeMeta();
		try {
			const dark = window.matchMedia("(prefers-color-scheme: dark)");
			const onScheme = () => syncThemeMeta();
			if (dark.addEventListener) dark.addEventListener("change", onScheme);
			else if (dark.addListener) dark.addListener(onScheme);
		} catch (e) {
			/* no matchMedia: the meta keeps its first color */
		}
		document.addEventListener("keydown", (ev) => this.onWedgeKey(ev));

		onSheetChange((opened) => (opened ? this.nav.overlayOpened() : this.nav.overlayClosed()));
		window.addEventListener("popstate", (ev) => this.onPopState(ev.state));
		// Back from another page restored this one whole (bfcache): check the entry anyway.
		window.addEventListener("pageshow", (ev) => {
			if (ev.persisted) this.onPopState(window.history.state);
		});
		this.registerCaptureState();

		// The first screen is stamped onto the entry the phone opened (replaceState, nav.js), so
		// Back from it leaves the page as it always has.
		this.openInitial(this.boot.initial);
	}

	/** The label the phone's own camera opened, resolved server-side into the boot payload. */
	openInitial(initial) {
		const code = window.location.href;
		if (initial && initial.kind === "location" && initial.location) {
			this.showLocation(initial.location, { code, scanned: true });
		} else if (initial && initial.kind === "item" && initial.item) {
			this.showItem(initial.item, { code });
		} else {
			if (initial && initial.kind === "unknown") this.startMessage = initial.message || "";
			this.enter(START, "root");
		}
	}

	setLoading(on) {
		this.loads = Math.max(0, this.loads + (on ? 1 : -1));
		this.root.classList.toggle("is-loading", this.loads > 0);
		this.root.setAttribute("aria-busy", this.loads > 0 ? "true" : "false");
		// A sheet that closed into a navigation keeps its marker until that navigation lands (nav.js).
		if (!this.loads) this.nav.settled();
	}

	renderJobChip() {
		const label = this.job ? `Job: ${this.job.project_name || this.job.project}` : "No job";
		fill(this.jobChip, icon("job"), el("span", "ee-ss-job-chip-text", label));
		this.jobChip.classList.toggle("is-set", !!this.job);
		this.jobChip.setAttribute("aria-label", this.job ? `${label}. Change job` : "No job. Pick a job");
	}

	/** Where the person is standing, as far as the page knows: the open location, if any. */
	here() {
		const v = this.view;
		if (v.name === "location") {
			const loc = v.location || v.stub;
			return loc ? { warehouse: loc.warehouse, warehouse_name: loc.warehouse_name } : null;
		}
		if (v.name === "item" && v.item.warehouse) {
			return { warehouse: v.item.warehouse, warehouse_name: v.item.warehouse_name || v.item.warehouse };
		}
		return null;
	}

	// -----------------------------------------------------------------------
	// Navigation
	// -----------------------------------------------------------------------

	/**
	 * Show `view`. `mode`: "push" keeps the current view to come back to, "replace" swaps it,
	 * "root" makes Start the only way back. Anything half-typed on the old view is dropped.
	 *
	 * `this.pending` is deliberately NOT cleared here. Its refs belong to saves that got no
	 * answer and may have posted; each is keyed by everything its save would post (`saveKey`),
	 * so a different save can never reuse one, while walking away and coming back to repeat
	 * the SAME save gets the first one back from the server instead of posting it twice. Each
	 * is kept for `RETRY_WINDOW_MS` only (`keptRef`), so the same numbers much later are a new
	 * save rather than an "already saved" that posts nothing.
	 *
	 * `entry`: the browser history entry the view gets (nav.js). "push" (the default) for every
	 * screen the person asked for, "replace" for one the page opened by itself. The document's
	 * first screen, and one reached from a sheet or the camera, replace whatever `entry` says.
	 */
	enter(view, mode, entry) {
		if (mode === "push") this.back.push(this.view);
		else if (mode === "root") this.back = view.name === "start" ? [] : [START];
		this.view = view;
		this.change = 0;
		this.nav.screen(this.snapshot(), entry || "push");
		this.render(true);
	}

	/** What a history entry remembers of a screen. Kept in memory by nav.js, never in `history.state`. */
	snapshot() {
		return { view: this.view, back: this.back.slice() };
	}

	goBack() {
		if (this.reportBusy()) return;
		const parent = this.back[this.back.length - 1] || START;
		if (this.nav.behindIs(parent, this.back.slice(0, -1))) {
			// The entry behind this one IS the parent: step back onto it, so this link and the
			// phone's Back walk the same list. popstate draws it (onPopState). A lookup still
			// loading must not land in the meantime.
			++this.seq;
			this.nav.back();
			return;
		}
		// Otherwise (a scan made Start the parent, a shelf was put in between, history is off)
		// go up as a NEW entry, so the phone's Back still retraces the steps actually taken.
		this.back.pop();
		this.show(parent, this.back, "push");
	}

	/** Put a remembered view back: the back link, Back, Forward. What it showed may be stale. */
	show(view, back, entry) {
		++this.seq;
		this.view = view;
		this.back = back.slice();
		this.change = 0;
		if (entry) this.nav.screen(this.snapshot(), entry);
		this.render(true);
		// What was on screen before may be stale: a save just changed its numbers.
		this.refreshView(view);
	}

	/** The browser moved to another entry: Back, Forward, our own nav.back(), or a bfcache restore. */
	onPopState(state) {
		// The report form pushed that entry and answers Back itself (capture/panel.js): it asks
		// before throwing a typed report away. Nothing here moves while it is open.
		if (this.reportOpen()) return;
		const step = this.nav.popped(state);
		// Back while a lookup started from the camera or a search was loading: never mind it.
		if (step.cancel) ++this.seq;
		// Back closes what covers the page, as its × would. The browser already stepped off the
		// marker, so nothing here steps back again.
		if (step.close) closeAllSheets();
		if (step.snap) this.show(step.snap.view, step.snap.back);
		// Back or Forward while the report form was still on its way: never mind it either.
		if (step.snap || step.close) this.reportWanted = false;
	}

	backLabel() {
		const prev = this.back[this.back.length - 1];
		if (!prev || prev.name === "start") return "Start";
		if (prev.name === "location") {
			const loc = prev.location || prev.stub;
			return `All items at ${loc ? loc.warehouse_name : "this location"}`;
		}
		if (prev.name === "free") return "Where is it?";
		if (prev.name === "item") return prev.item.item_name;
		return "Back";
	}

	/** Re-read a view from the server and redraw it if it is still the one on screen. */
	async refreshView(view) {
		const seq = this.seq;
		try {
			if (view.name === "location") {
				const target = view.location || view.stub;
				const fresh = await call(M.LOCATION, { warehouse: target.warehouse });
				if (seq !== this.seq || this.view !== view) return;
				view.location = fresh;
				this.render(false);
			} else if (view.name === "item" || view.name === "free") {
				const fresh = await call(M.ITEM, { item_code: view.item.item_code, warehouse: view.item.warehouse || undefined });
				// The view's own save in flight will hand back fresher numbers than these.
				if (seq !== this.seq || this.view !== view || this.savingHere()) return;
				view.item = fresh;
				this.change = clampChange(this.change, fresh.available);
				this.render(false);
			} else if (view.name === "start" && Date.now() - this.recentAt > 30000) {
				this.refreshRecent();
			}
		} catch (e) {
			if (seq !== this.seq || this.view !== view) return;
			if (view.name === "location" && !view.location) {
				this.fail(e, { retry: () => this.refreshView(view) });
			}
			// Otherwise the numbers on screen are the last known ones; the next save re-checks them.
		}
	}

	/** A location payload: Start > location. A scanned bin holding one item opens that item. */
	showLocation(location, opts) {
		const o = opts || {};
		const view = { name: "location", location, scannedCode: o.code || "" };
		this.enter(view, "root");
		const items = location.items || [];
		if (o.scanned && items.length === 1) {
			// Opened FOR the person: the item takes over this location's history entry, so the
			// phone's Back does not stop on a list they never looked at, and no entry is added
			// without a tap (nav.js).
			this.openItem(items[0].item_code, location.warehouse, { code: o.code, auto: true });
		}
	}

	/**
	 * An item payload. At a location it sits on top of that location (so its back link reads
	 * "All items at …"); without one it is "Where is it?".
	 *
	 * `opts.auto`: the page opened it by itself (a scanned bin holding one item), so it replaces
	 * the current history entry. Otherwise it is a new entry, even where the in-page stack
	 * swaps: after a camera scan the marker's entry is on top and a new one is taken anyway, so
	 * the scanner gun and the camera build the same history — and the phone's Back is
	 * chronological, "the item I just looked at".
	 */
	showItem(item, opts) {
		const o = opts || {};
		const entry = o.auto ? "replace" : "push";
		if (!item.warehouse) {
			this.enter({ name: "free", item, scannedCode: o.code || "" }, "root", entry);
			return;
		}
		const view = { name: "item", item, scannedCode: o.code || "" };
		const cur = this.view;
		if (cur.name === "item" && cur.item.warehouse === item.warehouse) {
			// The next item on the same shelf: swap it in, keep the way back to the shelf.
			this.enter(view, "replace", entry);
			return;
		}
		const curLoc = cur.name === "location" ? cur.location || cur.stub : null;
		this.back.push(cur);
		if (!curLoc || curLoc.warehouse !== item.warehouse) {
			// Reached from somewhere else (Recent, search, "Where is it?"): put the shelf itself
			// in between, loaded when someone goes back to it.
			this.back.push({
				name: "location",
				location: null,
				stub: { warehouse: item.warehouse, warehouse_name: item.warehouse_name || item.warehouse },
			});
		}
		this.enter(view, "replace", entry);
	}

	/** Fetch an item (at `warehouse` when given) and show it. `row` shows a spinner meanwhile. */
	async openItem(itemCode, warehouse, opts) {
		if (this.reportBusy()) return;
		const o = opts || {};
		const seq = ++this.seq;
		if (o.row) o.row.classList.add("is-loading");
		this.setLoading(true);
		try {
			const item = await call(M.ITEM, { item_code: itemCode, warehouse: warehouse || undefined });
			if (seq !== this.seq) return;
			this.showItem(item, { code: o.code, auto: o.auto });
		} catch (e) {
			if (seq === this.seq) this.fail(e, { retry: () => this.openItem(itemCode, warehouse, o) });
		} finally {
			this.setLoading(false);
			if (o.row) o.row.classList.remove("is-loading");
		}
	}

	async openLocation(warehouse, opts) {
		if (this.reportBusy()) return;
		const seq = ++this.seq;
		this.setLoading(true);
		try {
			const location = await call(M.LOCATION, { warehouse });
			if (seq === this.seq) this.showLocation(location, opts);
		} catch (e) {
			if (seq === this.seq) this.fail(e, { retry: () => this.openLocation(warehouse, opts) });
		} finally {
			this.setLoading(false);
		}
	}

	/**
	 * A failed read: say it, and offer the one thing that helps — Reload when the session is
	 * gone (a retry would fail the same way forever), else Try again. `opts.text` overrides
	 * the error's own sentence.
	 */
	fail(error, opts) {
		const o = opts || {};
		const text = o.text || (error && error.message) || "Something went wrong. Try again.";
		if (needsReload(error)) toast(text, { kind: "error", actionLabel: RELOAD.label, onAction: RELOAD.onClick });
		else if (o.retry) toast(text, { kind: "error", actionLabel: "Try again", onAction: o.retry });
		else toast(text, { kind: "error" });
	}

	// -----------------------------------------------------------------------
	// Scanning
	// -----------------------------------------------------------------------

	scan() {
		if (this.scanner || this.reportBusy()) return;
		closeAllSheets();
		this.scanner = openScanner({
			decoderUrl: this.boot.decoder_url,
			onCode: (code) => {
				this.scanner = null;
				this.resolve(code, { scanned: true });
			},
			onClose: () => {
				this.scanner = null;
			},
		});
	}

	/**
	 * Look a scanned or typed code up, in the context of where the person is standing. The
	 * server's `resolve` decides what the code is; the page never acts on its own reading.
	 *
	 * Returns the server's answer, or `null` when a newer lookup or navigation took over. With
	 * `opts.quiet` (the Search sheet, which has its own status line) a failed call comes back
	 * as `{kind: "error", message}` instead of a toast — a toast would sit hidden BEHIND the
	 * full-height sheet while the sheet said "Nothing matches".
	 */
	async resolve(code, opts) {
		if (this.reportBusy()) return null;
		const o = opts || {};
		const here = this.here();
		const seq = ++this.seq;
		this.setLoading(true);
		try {
			const res = await call(M.RESOLVE, { code, warehouse: here ? here.warehouse : undefined });
			if (seq !== this.seq) return null;
			if (res && res.kind === "location") this.showLocation(res.location, { code, scanned: !!o.scanned });
			else if (res && res.kind === "item") this.showItem(res.item, { code });
			else if (!o.quiet) {
				toast((res && res.message) || "Nothing matches that code.", {
					kind: "error",
					actionLabel: "Scan again",
					onAction: () => this.scan(),
				});
			}
			return res;
		} catch (e) {
			if (seq !== this.seq) return null;
			// No answer to act on, so at least say WHICH label failed:
			// "Couldn't open Bin B1-2-10 - SF: …", read with parseScan, the twin of the server's
			// parse_scan (`logic.scanFailure`). Naming it is all the page's own reading is for.
			const message = scanFailure(code, e && e.message);
			if (o.quiet) return { kind: "error", message, error: e };
			this.fail(e, { text: message, retry: () => this.resolve(code, o) });
			return null;
		} finally {
			this.setLoading(false);
		}
	}

	/**
	 * A Bluetooth/USB scanner gun types the code and presses Enter, far faster than a person.
	 * Outside any text box, a burst like that ending in Enter is a scan.
	 */
	onWedgeKey(ev) {
		if (sheetDepth() || this.scanner || this.reportBusy() || ev.ctrlKey || ev.metaKey || ev.altKey) return;
		const t = ev.target;
		if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
		const now = Date.now();
		if (ev.key === "Enter") {
			const burst = this.wedge;
			this.wedge = "";
			if (burst.length >= 3 && now - this.wedgeAt < 120) {
				ev.preventDefault();
				this.resolve(burst, { scanned: true });
			}
			return;
		}
		if (ev.key && ev.key.length === 1) {
			if (now - this.wedgeAt > 60) this.wedge = "";
			this.wedge += ev.key;
			this.wedgeAt = now;
		}
	}

	// -----------------------------------------------------------------------
	// Drawing
	// -----------------------------------------------------------------------

	render(navigated) {
		const v = this.view;
		const here = this.here();
		this.titleEl.textContent = here ? here.warehouse_name : "Stock Scan";
		this.scanLabel.textContent = v.name === "start" ? "Scan" : "Scan next";
		this.stepper = null;
		let node;
		if (v.name === "location") node = this.renderLocation(v);
		else if (v.name === "item") node = this.renderItem(v);
		else if (v.name === "free") node = this.renderFree(v);
		else node = this.renderStart();
		fill(this.main, this.runBar, node);
		if (navigated) {
			window.scrollTo(0, 0);
			const heading = this.main.querySelector("h1, h2");
			if (heading) {
				heading.tabIndex = -1;
				try {
					heading.focus({ preventScroll: true });
				} catch (e) {
					/* focus is best effort */
				}
			}
		}
	}

	backLink() {
		return button([icon("back"), el("span", null, this.backLabel())], "ee-ss-back", () => this.goBack());
	}

	// --- Start ---------------------------------------------------------------------------

	renderStart() {
		const view = el("section", "ee-ss-view ee-ss-start");
		const heading = el("h1", "ee-ss-sr-only", "Stock Scan");
		const hero = button(
			[icon("scan", "ee-ss-hero-icon"), el("span", "ee-ss-hero-text", "Scan a location label")],
			"ee-ss-btn ee-ss-btn-primary ee-ss-hero",
			() => this.scan()
		);
		const find = button([icon("search"), el("span", null, "Item or location")], "ee-ss-searchbox", () => this.openSearch());
		append(view, heading, hero, find);
		if (this.startMessage) {
			const alert = el("p", "ee-ss-alert", this.startMessage);
			alert.setAttribute("role", "alert");
			view.appendChild(alert);
		}
		append(view, this.renderRecent(), this.renderThemeSwitch());
		return view;
	}

	renderRecent() {
		const box = el("section", "ee-ss-recent");
		box.appendChild(el("h2", "ee-ss-section-title", "Recent"));
		if (!this.recent.length) {
			box.appendChild(el("p", "ee-ss-note", "Your saves will show here, each with Undo for a few minutes."));
			return box;
		}
		const list = el("ul", "ee-ss-recent-list");
		for (const log of this.recent) list.appendChild(this.recentRow(log));
		box.appendChild(list);
		return box;
	}

	recentRow(log) {
		const undone = log.status !== "Posted";
		const row = el("li", `ee-ss-recent-row${undone ? " is-undone" : ""}`);
		// Move To and Boneyard (v1.692.0) move stock like Move here; taking an item off a bin, putting
		// it on one or recounting it moves none, and gets a mark of its own.
		const moved = log.action === "Move" || log.action === "Move To" || log.action === "Boneyard";
		const binMarks = { Unassign: "×", Assign: "+", Count: "=" };
		const kind = log.action === "Take" ? "take" : moved ? "move" : binMarks[log.action] ? "bin" : "add";
		const mark = glyph(
			kind === "take" ? "−" : kind === "move" ? "→" : kind === "bin" ? binMarks[log.action] : "+",
			`ee-ss-recent-mark is-${kind}`
		);
		// A store run names the store it came from: "Home Depot → Bin A1".
		const where =
			moved
				? `${log.from_warehouse_name} → ${log.warehouse_name}`
				: log.action === "Store Run" && log.supplier
					? `${log.supplier} → ${log.warehouse_name}`
					: log.warehouse_name;
		const when = formatWhen(log.posted_at, this.boot.today);
		const open = button(
			[
				el("span", "ee-ss-row-title", `${logHeadline(log)} · ${log.item_name}`),
				el("span", "ee-ss-row-sub", [where, when, log.project].filter(Boolean).join(" · ")),
			],
			"ee-ss-recent-main",
			() => this.openItem(log.item_code, log.warehouse, { row })
		);
		append(row, mark, open);
		if (undone) {
			append(row, append(el("span", "ee-ss-pill is-undone"), glyph("↺"), el("span", null, "Undone")));
		} else if (log.can_undo) {
			append(row, button([icon("undo"), el("span", null, "Undo")], "ee-ss-undo-btn", () => this.confirmUndo(log)));
		} else if (log.needs_review) {
			append(row, append(el("span", "ee-ss-pill is-review"), glyph("⚑"), el("span", null, "Review")));
		}
		return row;
	}

	async refreshRecent() {
		try {
			const rows = await call(M.RECENT, {});
			this.recent = Array.isArray(rows) ? rows.slice(0, RECENT_LIMIT) : [];
			this.recentAt = Date.now();
			if (this.view.name === "start") this.render(false);
		} catch (e) {
			/* Recent is a convenience; the list on screen stays as it was */
		}
	}

	renderThemeSwitch() {
		const wrap = el("div", "ee-ss-theme");
		wrap.setAttribute("role", "group");
		wrap.setAttribute("aria-label", "Screen colors");
		wrap.appendChild(el("span", "ee-ss-theme-label", "Screen"));
		const current = readTheme();
		for (const [mode, label] of [
			["system", "Auto"],
			["light", "Light"],
			["dark", "Dark"],
		]) {
			const opt = button(label, `ee-ss-theme-opt${current === mode ? " is-on" : ""}`, () => {
				setTheme(mode);
				this.render(false);
			});
			opt.setAttribute("aria-pressed", current === mode ? "true" : "false");
			wrap.appendChild(opt);
		}
		return wrap;
	}

	// --- Location -----------------------------------------------------------------------

	renderLocation(v) {
		const view = el("section", "ee-ss-view");
		const loc = v.location;
		const head = v.location || v.stub;
		append(view, this.backLink(), el("h1", "ee-ss-h1", head.warehouse_name));
		if (loc && loc.trail) view.appendChild(el("p", "ee-ss-trail", loc.trail));
		if (loc && loc.job_site) view.appendChild(this.siteNote(loc.job_site));
		if (loc && loc.project_shelf) view.appendChild(this.shelfNote());
		// A job's site is not in the building, so the map has nothing to show for it.
		if (loc && !loc.job_site) append(view, this.mapLink({ w: loc.warehouse }, "Show this place on the map"));
		if (!loc) {
			view.appendChild(el("p", "ee-ss-note ee-ss-loading-note", "Loading what is kept here…"));
			return view;
		}
		const items = loc.items || [];
		if (!items.length) {
			const empty = append(
				el("div", "ee-ss-empty"),
				el("p", "ee-ss-empty-text", "Nothing is recorded here yet."),
				button([glyph("+"), el("span", null, "Add an item here")], "ee-ss-btn ee-ss-btn-add is-lg", () =>
					this.openSearch({ addHere: true })
				)
			);
			view.appendChild(empty);
			return view;
		}
		const list = el("ul", "ee-ss-list");
		for (const item of items) {
			const li = el("li");
			// Why an item with nothing here still lists (v1.692.0): stock on its way to this bin, or
			// a pair nobody has put on the bin or taken off it yet. The search list's quiet badge.
			const sub = append(el("span", "ee-ss-row-sub"), item.item_code);
			if (item.on_order > 0) append(sub, " ", el("span", "ee-ss-badge", "on order"));
			if (item.undecided) append(sub, " ", el("span", "ee-ss-badge", "not assigned"));
			// On the Project Shelf (v1.817.0): the jobs the item is held for, from the ledger.
			const heldFor = loc.project_shelf ? shelfJobsText(item.jobs) : "";
			if (heldFor) append(sub, " · ", `for ${heldFor}`);
			else if (loc.project_shelf && item.on_hand > 0) append(sub, " ", el("span", "ee-ss-badge", "no job on record"));
			const row = button(
				[
					thumb(item),
					append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", item.item_name), sub),
					append(
						el("span", `ee-ss-row-qty${item.on_hand > 0 ? "" : " is-zero"}`),
						el("strong", null, plain(item.on_hand)),
						el("span", null, item.stock_uom)
					),
				],
				"ee-ss-row",
				() => this.openItem(item.item_code, loc.warehouse, { code: v.scannedCode, row })
			);
			li.appendChild(row);
			list.appendChild(li);
		}
		view.appendChild(list);
		if (loc.truncated) {
			view.appendChild(el("p", "ee-ss-note", `Showing the first ${items.length} items. Use Search to find the rest.`));
		}
		view.appendChild(
			button([glyph("+"), el("span", null, "Add another item here")], "ee-ss-linkbtn", () => this.openSearch({ addHere: true }))
		);
		return view;
	}

	/**
	 * "Show on map" (v1.818.0): a link to the Warehouse Map (a Desk page) on a location or an
	 * item, or nothing when the site has no map (`settings.warehouse_map`). A real link in a NEW
	 * tab, never a route of this page: the run's job, its draft and the camera's permission all
	 * live in this tab, and the phone's Back from the map closes that tab and lands here as it was.
	 */
	mapLink(target, words) {
		const url = this.settings.warehouse_map ? mapUrl(target) : "";
		if (!url) return null;
		const node = el("a", "ee-ss-linkbtn ee-ss-map-link", words);
		node.setAttribute("href", url);
		node.setAttribute("target", "_blank");
		node.setAttribute("rel", "noopener");
		return node;
	}

	// --- Item at a location -------------------------------------------------------------

	itemHeader(item) {
		const text = append(el("div", "ee-ss-item-text"), el("h2", "ee-ss-item-name", item.item_name), el("p", "ee-ss-item-code", item.item_code));
		if (item.description) text.appendChild(el("p", "ee-ss-item-desc", item.description));
		return append(el("div", "ee-ss-item-head"), thumb(item, "lg"), text);
	}

	renderItem(v) {
		const item = v.item;
		const view = el("section", "ee-ss-view ee-ss-item");
		append(view, this.backLink(), this.itemHeader(item));

		const onHand = append(
			el("div", "ee-ss-onhand"),
			el("span", "ee-ss-onhand-label", "On hand here"),
			append(el("span", "ee-ss-onhand-qty"), el("strong", null, plain(item.on_hand)), el("span", null, ` ${item.stock_uom}`))
		);
		if (item.available !== null && item.available < item.on_hand) {
			onHand.appendChild(
				el("span", "ee-ss-onhand-sub", `${plain(Math.max(item.available, 0))} free · ${plain(item.on_hand - item.available)} reserved`)
			);
		}
		view.appendChild(onHand);
		if (item.job_site) view.appendChild(this.siteNote(item.job_site));
		if (item.project_shelf) {
			view.appendChild(this.shelfNote());
			const heldFor = shelfJobsText(item.shelf_jobs, 6);
			if (heldFor) view.appendChild(el("p", "ee-ss-also ee-ss-also-shelf", `Held here for: ${heldFor}`));
			else if (item.on_hand > 0) view.appendChild(el("p", "ee-ss-also ee-ss-also-shelf", "No job is on record for what is here. Say which job when you move or take it."));
		}

		if (item.blocked) {
			const notice = el("p", "ee-ss-notice", item.blocked);
			notice.setAttribute("role", "note");
			view.appendChild(notice);
			// Not kept in stock, but a part the crew does buy at a counter (most tools and
			// consumables are): the store run is still recorded, with no stock added.
			if (item.store_run_ok && this.storeRunReady()) {
				view.appendChild(
					button([glyph("+"), el("span", null, "Bought it on a store run")], "ee-ss-btn ee-ss-btn-add is-lg ee-ss-nonstock-run", () =>
						this.startStoreRun({ v, item, qty: 1 })
					)
				);
			}
		} else {
			view.appendChild(this.buildStepper(item));
			// Both directions of a move, side by side, right under Save (v1.692.0). Move to… sits
			// here rather than further down because the stock lead's history shows receipts
			// ("Not on a purchase order") recorded where a move was meant.
			const moves = [];
			if (this.canMoveOut(item)) {
				moves.push(
					button([icon("moveOut"), el("span", null, "Move to…")], "ee-ss-btn ee-ss-btn-outline ee-ss-moveto-btn", () => this.openMoveTo())
				);
			}
			if (item.elsewhere && item.elsewhere.length) {
				moves.push(
					button([icon("move"), el("span", null, "Move here from…")], "ee-ss-btn ee-ss-btn-outline ee-ss-move-btn", () => this.openMove())
				);
			}
			if (moves.length) view.appendChild(append(el("div", `ee-ss-move-row${moves.length > 1 ? " is-two" : ""}`), ...moves));
		}
		// Stock on a job site is that job's (v1.801.0): named apart, never under "Also at".
		const places = splitPlaces(item.elsewhere);
		const placesText = (list) => {
			const shown = list.slice(0, 3).map((p) => `${p.warehouse_name} (${plain(p.on_hand)})`);
			return `${shown.join(", ")}${list.length > 3 ? `, and ${list.length - 3} more` : ""}`;
		};
		if (places.shop.length) view.appendChild(el("p", "ee-ss-also", `Also at: ${placesText(places.shop)}`));
		// On the Project Shelf (v1.817.0): in the building, bought for a job. Named with its jobs.
		for (const place of places.shelf) {
			const heldFor = shelfJobsText(place.jobs);
			view.appendChild(
				el(
					"p",
					"ee-ss-also ee-ss-also-shelf",
					`On ${place.warehouse_name}, bought for a job: ${plain(place.on_hand)}${heldFor ? ` (${heldFor})` : ""}`
				)
			);
		}
		if (places.sites.length) {
			view.appendChild(el("p", "ee-ss-also ee-ss-also-sites", `On job sites, not in the shop: ${placesText(places.sites)}`));
		}
		append(view, this.mapLink({ item: item.item_code }, "Show where this is on the map"));
		if (this.canRemove(item)) {
			view.appendChild(
				button([icon("close"), el("span", null, "Remove from this bin")], "ee-ss-linkbtn ee-ss-remove-btn", () => this.openRemove())
			);
		}
		if (this.canReturn(item)) {
			view.appendChild(
				button([icon("moveOut"), el("span", null, "Return to supplier")], "ee-ss-linkbtn ee-ss-return-btn", () => this.openReturn())
			);
		}
		this.updateStepper();
		return view;
	}

	// --- Supplier Returns (v1.807.0): Return to supplier ---------------------------------------

	/** May start a Supplier Return (`api.stock_scan._can_return`: create on the DocType). */
	canReturn(item) {
		return !!(this.boot.can_return && item && item.item_code);
	}

	/**
	 * Return to supplier: start a Draft Supplier Return for this item from the shelf, so nobody
	 * retypes the line. Two sheets, one after the other like Remove → Move to…: which receipt it
	 * came in on (the newest receipts that still have some of it to return), then how many, why,
	 * and what is wrong with it. `RET.START` saves the Draft and nothing else: no stock moves
	 * here (that is the Purchase Return, made on the Desk when the item is sent back) and no email
	 * goes (purchasing sends the request from the return's form). So there is no undo and no
	 * Stock Scan Log row; the toast names the return.
	 */
	async openReturn() {
		if (this.reportBusy()) return;
		const v = this.view;
		const item = v.item;
		if (v.name !== "item" || !this.canReturn(item)) return;
		const error = errorLine("ee-ss-field-error");
		const note = el("p", "ee-ss-sheet-text", "Looking for the receipts this item came in on…");
		const list = el("ul", "ee-ss-list");
		let closed = false;
		const handle = sheet({
			title: "Return to supplier",
			body: append(el("div", "ee-ss-return"), note, list, error.node),
			onClose: () => {
				closed = true;
			},
			actions: [{ label: "Cancel", kind: "ghost" }],
		});
		let data;
		try {
			data = await call(RET.CHOICES, { item_code: item.item_code });
		} catch (e) {
			if (!closed) {
				note.textContent = "";
				error.show((e && e.message) || "Could not load the receipts. Close this and try again.");
			}
			return;
		}
		if (closed) return;
		const receipts = (data && data.receipts) || [];
		if (!data || !data.allowed) {
			note.textContent = "You can't start a supplier return. Ask purchasing to start it.";
			return;
		}
		if (!receipts.length) {
			note.textContent = `No receipt has any ${item.item_name} left to return. It was never received on a purchase order, or it has all been returned already.`;
			return;
		}
		note.textContent = `Which receipt did this ${item.item_name} come in on?`;
		for (const receipt of receipts) {
			for (const line of receipt.lines || []) {
				const sub = [receipt.name, line.purchase_order, `up to ${plain(line.returnable)} ${line.uom || ""}`.trim()]
					.filter(Boolean)
					.join(" · ");
				const row = button(
					[
						append(
							el("span", "ee-ss-row-main"),
							el("span", "ee-ss-row-title", `${receipt.supplier_name || receipt.supplier} · ${receipt.posting_date}`),
							el("span", "ee-ss-row-sub", sub)
						),
						icon("next", "ee-ss-row-go"),
					],
					"ee-ss-row ee-ss-order",
					() => {
						handle.close("action");
						this.askReturn(item, receipt, line);
					}
				);
				list.appendChild(append(el("li"), row));
			}
		}
	}

	/** The second sheet: how many, why, and the state it is in. */
	askReturn(item, receipt, line) {
		const most = Math.max(Number(line.returnable) || 0, 0);
		const qty = input({ inputmode: "decimal", value: plain(Math.min(1, most)), label: "How many are going back", enterkeyhint: "next" });
		const reason = select([["", "Pick a reason"], ...RETURN_REASONS], "", "Reason");
		const notes = document.createElement("textarea");
		notes.className = "ee-ss-input ee-ss-return-notes";
		notes.rows = 3;
		notes.setAttribute("aria-label", "What is wrong with it");
		notes.placeholder = "What is wrong with it, and the state it is in";
		const error = errorLine("ee-ss-field-error");
		let closed = false;
		sheet({
			title: `Return ${item.item_name}`,
			body: append(
				el("div", "ee-ss-return"),
				el("p", "ee-ss-sheet-text", `From ${receipt.supplier_name || receipt.supplier}, receipt ${receipt.name}. Up to ${plain(most)} ${line.uom || ""} can go back.`),
				el("p", "ee-ss-note", "How many"),
				qty,
				el("p", "ee-ss-note", "Reason"),
				reason,
				notes,
				el("p", "ee-ss-note", "This starts the return. Purchasing sends the request to the supplier. Keep the item aside until then."),
				error.node
			),
			initialFocus: qty,
			onClose: () => {
				closed = true;
			},
			actions: [
				{
					label: "Start return",
					kind: "primary",
					large: true,
					close: false,
					onClick: async (h, btn) => {
						const amount = Number(String(qty.value || "").trim());
						if (!(amount > 0)) return error.show("Enter how many are going back.");
						if (amount > most + 1e-9) return error.show(`Only ${plain(most)} can go back on this receipt.`);
						if (!reason.value) return error.show("Pick a reason.");
						if (reason.value === "Other" && !notes.value.trim()) return error.show("The reason is Other, so say what is wrong.");
						error.show("");
						busy(btn, true, "Starting…");
						try {
							const made = await call(RET.START, {
								purchase_receipt_item: line.purchase_receipt_item,
								qty: amount,
								reason: reason.value,
								condition_notes: notes.value.trim(),
							});
							if (!closed) h.close("action");
							toast(`Return ${(made && made.name) || ""} started. Purchasing sends the request to the supplier.`, { kind: "ok" });
						} catch (e) {
							busy(btn, false);
							if (!closed) error.show((e && e.message) || "Could not start the return. Try again.");
						}
						return false;
					},
				},
				{ label: "Cancel", kind: "ghost" },
			],
		});
	}

	// --- Bin assignments (v1.692.0): Move to…, Remove from this bin ---------------------------

	/**
	 * May put items on bins and take them off: one of the page's roles and read on Item, the
	 * owner's 2026-10-14 gate (`api.stock_scan._can_manage`; `bin_assignments.require_manage`
	 * refuses the same people on the server, so this only hides what would be refused).
	 */
	canManage() {
		return !!this.boot.can_manage;
	}

	/** Where "Send to the Boneyard" moves stock (Inventory Scanner Settings), or null: no button. */
	boneyard() {
		return this.settings.boneyard_warehouse || null;
	}

	/** Whether Move to… offers "A job site" (v1.801.0): the Job Sites warehouse is set up. */
	jobSites() {
		return !!Number(this.settings.job_sites);
	}

	/**
	 * The line a job's site carries, on its own screen and on an item opened there: whose site
	 * it is, and what a take here does. `site` is the server's `{project, project_name}`.
	 */
	siteNote(site) {
		const note = el("p", "ee-ss-note ee-ss-site-note", `Job site for ${site.project_name || site.project}. Parts taken here are charged to this job.`);
		note.setAttribute("role", "note");
		return note;
	}

	/** What the Project Shelf is called (Inventory Scanner Settings), for a sentence. */
	shelfName() {
		return this.settings.project_shelf_name || "the Project Shelf";
	}

	/** The line the Project Shelf carries, on its own screen and on an item opened there (v1.817.0). */
	shelfNote() {
		const note = el("p", "ee-ss-note ee-ss-shelf-note", "Parts here were bought for a job. They are not counted as shop stock, and a take here names the job.");
		note.setAttribute("role", "note");
		return note;
	}

	/**
	 * The job a move onto or off the Project Shelf carries (v1.817.0), as a block for a move
	 * sheet. Whose stock is on the shelf is read from the job on each movement, so a move that
	 * releases stock to a bin says which job it was bought for ("off"), and a move that sets
	 * stock aside on the shelf says which job it is for ("onto"). `set(mode, jobs)` shows the
	 * question, or hides it for a move that asks nothing; `value()` is the job picked.
	 *
	 * "off" lists the jobs that hold the item on the shelf (`jobs`) and starts on the only one
	 * when there is only one AND those jobs account for every unit there (`exact`): where they
	 * do not, part of what is on the shelf has no job on record, so nothing is picked for the
	 * person. "onto" starts on the run's job, when one is picked. Either can pick any other
	 * job; that pick is this move's alone and is not remembered as the run's job.
	 */
	shelfJobLine(onChange) {
		const box = el("div", "ee-ss-shelf-job");
		box.hidden = true;
		let mode = "";
		let jobs = [];
		let picked = null;
		const pick = (job) => {
			picked = job && job.project ? { project: job.project, project_name: job.project_name || job.project } : null;
			draw();
			if (onChange) onChange();
		};
		const draw = () => {
			fill(box);
			box.hidden = !mode;
			if (!mode) return;
			box.appendChild(el("h3", "ee-ss-group-title", mode === "off" ? "Bought for which job?" : "Set aside for which job?"));
			const list = el("ul", "ee-ss-list");
			const offered = jobs.slice();
			if (picked && !offered.some((job) => job.project === picked.project)) offered.unshift(picked);
			for (const job of offered) {
				const current = !!(picked && picked.project === job.project);
				const sub = Number(job.qty) > 0 ? `${plain(job.qty)} here for this job · ${job.project}` : job.project;
				const row = button(
					[
						append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", job.project_name || job.project), el("span", "ee-ss-row-sub", sub)),
						current ? glyph("✓", "ee-ss-row-check") : null,
					],
					`ee-ss-row${current ? " is-current" : ""}`,
					() => pick(job)
				);
				row.setAttribute("aria-pressed", current ? "true" : "false");
				list.appendChild(append(el("li"), row));
			}
			box.appendChild(list);
			box.appendChild(
				button(offered.length ? "Another job…" : "Pick the job…", "ee-ss-linkbtn ee-ss-shelf-job-other", () =>
					this.pickJob({ reason: "shelf", onPick: (job) => pick(job) })
				)
			);
		};
		return {
			node: box,
			mode: () => mode,
			value: () => (mode && picked ? picked.project : undefined),
			set: (nextMode, nextJobs, exact) => {
				const held = (Array.isArray(nextJobs) ? nextJobs : []).filter((job) => job && job.project && Number(job.qty) > 0);
				if (nextMode === mode) return;
				mode = nextMode || "";
				jobs = mode === "off" ? held : [];
				picked = null;
				if (mode === "off") picked = soleShelfJob(held, exact);
				else if (mode === "onto" && this.job) picked = { project: this.job.project, project_name: this.job.project_name || this.job.project };
				draw();
			},
		};
	}

	/**
	 * Move to… is a plain stock movement: `bin_assignments.move_to` without make-home needs only
	 * Stock Entry create and submit, exactly as a take or Move here does, and the page shows those
	 * to everyone too. So it shows wherever stock here is free to move; only its "Make … this
	 * item's bin" box (the module gate on the server) waits for `can_manage`.
	 */
	canMoveOut(item) {
		return !!(item && item.warehouse && !item.blocked && Math.max(Number(item.available) || 0, 0) > 0);
	}

	/** The row the bin's own list drew for this item, when that list is the screen under it. */
	listedHere(item) {
		for (let i = this.back.length - 1; i >= 0; i -= 1) {
			const v = this.back[i];
			if (v.name !== "location" || !v.location || v.location.warehouse !== item.warehouse) continue;
			return (v.location.items || []).find((row) => row.item_code === item.item_code) || null;
		}
		return null;
	}

	/**
	 * Remove from this bin: only with `can_manage`, and only where there is something to take off
	 * — the item is on the bin (`assigned`), this is its default warehouse (`is_default`), nobody
	 * has decided on the pair yet (`undecided`), or stock is recorded here: the reasons
	 * `unassign` accepts. The item card carries all three (also when it was reached from Recent
	 * or "Where is it?"); the bin's own list row, when it is the screen underneath, is read too in
	 * case the card is older. A blocked item with stock cannot be moved by this page, so it would
	 * be offered only moves the server refuses.
	 */
	canRemove(item) {
		if (!this.canManage() || !item || !item.warehouse) return false;
		// A job site is nobody's bin (v1.801.0): there is nothing to take the item off.
		if (item.job_site) return false;
		// Nor is the Project Shelf (v1.817.0): parts wait there for their job.
		if (item.project_shelf) return false;
		const stocked = (Number(item.on_hand) || 0) > 0;
		if (item.blocked && stocked) return false;
		const why = (row) => !!(row && (row.assigned || row.is_default || row.undecided));
		return stocked || why(item) || why(this.listedHere(item));
	}

	/**
	 * Move to… (TASK-2026-02740): push stock OUT of this bin, the mirror of Move here. One sheet:
	 * how many (all that is free here, by default), where to (scan its label, find it, or one of
	 * the places the item is already), and — with `can_manage` — "Make <there> this item's bin",
	 * ticked while the quantity is everything on hand here (`makeHomeDefault`) until the person
	 * touches it. The camera and the location search open OVER this sheet and hand the place
	 * back to it; the one history marker covers the stack, so the phone's Back closes it all.
	 */
	openMoveTo() {
		if (this.reportBusy()) return;
		const v = this.view;
		const item = v.item;
		if (v.name !== "item" || !this.canMoveOut(item)) return;
		const uom = item.stock_uom;
		const here = item.warehouse_name || item.warehouse;
		const onHand = Math.max(Number(item.on_hand) || 0, 0);
		const free = Math.min(Math.max(Number(item.available) || 0, 0), MAX_QTY);
		const manage = this.canManage();
		const boneyard = this.boneyard();
		let handle = null;
		let goBtn = null;
		// A Move in flight outlives its sheet if the person closes it; its answer then goes to a
		// toast (`post`), not to an error line nobody can see.
		let closed = false;
		let dest = null; // {warehouse, warehouse_name, trail}
		let touched = false; // the person set the box: the quantity no longer decides it
		let lookups = 0; // a scanned label's answer for an earlier scan, or a closed sheet, is dropped

		const field = input({
			className: "ee-ss-input ee-ss-qty-input",
			inputmode: item.whole_number ? "numeric" : "decimal",
			enterkeyhint: "done",
			label: "How many to move",
			value: plain(free),
		});
		const current = () => parseQty(field.value, item.whole_number, uom);
		const step = (delta) => {
			const r = current();
			field.value = plain(Math.min(Math.max((r.qty || 0) + delta, 1), free));
			relabel();
		};
		const less = button("−", "ee-ss-mini-step", () => step(-1));
		less.setAttribute("aria-label", "One less");
		const more = button("+", "ee-ss-mini-step", () => step(1));
		more.setAttribute("aria-label", "One more");

		const home = input({ type: "checkbox", className: "ee-ss-home-check-input" });
		const homeText = el("span", "ee-ss-home-check-text");
		const homeRow = append(el("label", "ee-ss-home-check"), home, homeText);
		const homeNote = el("p", "ee-ss-note ee-ss-home-check-note");
		const destBox = el("div", "ee-ss-dest");
		const status = el("p", "ee-ss-search-status");
		status.setAttribute("role", "status");
		const setStatus = (text, isError) => {
			status.textContent = text || "";
			status.classList.toggle("is-error", !!isError);
		};
		const error = errorLine("ee-ss-field-error");
		const showError = (text, action) => error.show(text, action);
		// The job the move carries when one end is the Project Shelf (v1.817.0); hidden otherwise.
		const jobLine = this.shelfJobLine(() => showError(""));

		/** The box: shown with `can_manage` once a place is picked, never for the boneyard. */
		const refreshHome = () => {
			const r = current();
			const offered = !!(manage && dest && dest.warehouse !== boneyard && !dest.job_site && !dest.project_shelf);
			homeRow.hidden = !offered;
			if (!offered) home.checked = false;
			else if (!touched) home.checked = makeHomeDefault(r.qty, onHand);
			homeText.textContent = dest ? `Make ${dest.warehouse_name} this item's bin` : "";
			let note = "";
			if (offered && home.checked) {
				const left = r.qty ? onHand - r.qty : onHand;
				// The server's rule (`bin_assignments._plan_source`): the old bin lets go only when emptied.
				note =
					left > 1e-9
						? `${plain(left)} ${uom} stay at ${here}, so ${here} stays its bin too.`
						: `${item.item_name} comes off ${here}.`;
			} else if (manage && dest && dest.warehouse === boneyard) {
				note = "The Boneyard is never an item's bin.";
			} else if (dest && dest.job_site) {
				note = "It leaves the shop's stock and waits at the job. It is charged to the job when it is taken there.";
			} else if (dest && dest.project_shelf && item.project_shelf) {
				note = `It stays on the Project Shelf, at ${dest.warehouse_name}. Whose it is does not change.`;
			} else if (dest && dest.project_shelf) {
				note = `It leaves the shop's stock and waits on ${dest.warehouse_name} for its job.`;
			} else if (dest && item.project_shelf) {
				note = "It goes back into the shop's stock, and comes off that job's count.";
			}
			homeNote.textContent = note;
			homeNote.hidden = !note;
		};
		/** The button names the move as typed now; held while a save is in flight ("Saving…"). */
		const drawGo = () => {
			const r = current();
			if (goBtn && !this.saving) {
				fill(
					goBtn,
					icon("moveOut"),
					el("span", null, dest ? `Move ${r.qty ? `${plain(r.qty)} ` : ""}to ${dest.warehouse_name}` : "Pick where it goes first")
				);
				goBtn.disabled = !dest;
			}
		};
		const relabel = () => {
			drawGo();
			refreshHome();
			jobLine.set(dest ? moveJobMode(item, dest) : "", item.shelf_jobs, item.shelf_jobs_exact);
			showError("");
		};
		const choose = (place) => {
			if (closed || !place || !place.warehouse) return;
			if (place.warehouse === item.warehouse) {
				setStatus(`That is ${here}, where it is now. Pick where it goes.`, true);
				return;
			}
			dest = {
				warehouse: place.warehouse,
				warehouse_name: place.warehouse_name || place.warehouse,
				trail: place.trail || "",
				job_site: !!place.job_site,
				project_shelf: !!place.project_shelf,
			};
			drawDest();
			relabel();
		};
		/**
		 * "A job site" (v1.801.0): pick the job, and the server answers with that job's own site
		 * warehouse, opening it if this is the first thing sent there. From here it is a place
		 * like any other and the move is the same `BIN.MOVE_TO`.
		 */
		const pickSite = () => {
			if (this.reportBusy() || closed) return;
			setStatus("");
			this.pickJob({
				reason: "job_site",
				onPick: async (job) => {
					const mine = ++lookups;
					setStatus("Opening the job site…");
					try {
						const res = await call(M.JOB_SITE, { project: job.project });
						if (mine !== lookups || closed) return;
						setStatus("");
						choose(res);
					} catch (e) {
						if (mine !== lookups || closed) return;
						setStatus("");
						const text = (e && e.message) || "Could not open that job site. Try again.";
						if (needsReload(e)) showError(text, RELOAD);
						else showError(text);
					}
				},
			});
		};
		const lookUp = async (code) => {
			const mine = ++lookups;
			setStatus("Looking up…");
			try {
				// No `warehouse`: an item code typed here is not a reading of this bin's item.
				const res = await call(M.RESOLVE, { code });
				if (mine !== lookups || closed) return;
				if (res && res.kind === "location" && res.location) {
					setStatus("");
					choose(res.location);
				} else if (res && res.kind === "item") {
					setStatus("That is an item's label. Scan the label on the location it goes to.", true);
				} else {
					setStatus((res && res.message) || "Nothing matches that code.", true);
				}
			} catch (e) {
				if (mine !== lookups || closed) return;
				setStatus("");
				const text = scanFailure(code, e && e.message);
				if (needsReload(e)) showError(text, RELOAD);
				else showError(text);
			}
		};
		const scanDest = () => {
			if (this.reportBusy() || closed) return;
			setStatus("");
			openScanner({ decoderUrl: this.boot.decoder_url, onCode: (code) => lookUp(code) });
		};
		const findDest = () => {
			if (closed) return;
			setStatus("");
			this.openSearch({ locationsOnly: true, onLocation: (row) => choose(row) });
		};
		const drawDest = () => {
			if (dest) {
				fill(
					destBox,
					append(
						el("div", "ee-ss-row is-current ee-ss-dest-pick"),
						icon("pin", "ee-ss-row-icon"),
						append(
							el("span", "ee-ss-row-main"),
							el("span", "ee-ss-row-title", dest.warehouse_name),
							dest.trail ? el("span", "ee-ss-row-sub", dest.trail) : null
						)
					),
					button("Pick another place", "ee-ss-linkbtn ee-ss-dest-change", () => {
						dest = null;
						setStatus("");
						drawDest();
						relabel();
					})
				);
				return;
			}
			const ways = append(
				el("div", "ee-ss-dest-ways"),
				button([icon("scan"), el("span", null, "Scan its label")], "ee-ss-btn ee-ss-btn-primary ee-ss-dest-scan", scanDest),
				button([icon("search"), el("span", null, "Find a location")], "ee-ss-btn ee-ss-btn-outline ee-ss-dest-find", findDest)
			);
			// Sending material to a job (v1.801.0). Not from a job site itself: stock there
			// goes back to a shelf, or is taken.
			if (this.jobSites() && !item.job_site) {
				ways.appendChild(button([icon("job"), el("span", null, "A job site")], "ee-ss-btn ee-ss-btn-outline ee-ss-dest-site", pickSite));
			}
			fill(destBox, ways, status);
			// The places the item is recorded already: consolidating into one is the common move.
			const known = (item.elsewhere || []).filter((p) => p.warehouse && p.warehouse !== item.warehouse);
			if (known.length) {
				destBox.appendChild(el("h3", "ee-ss-group-title", "Or where it is already"));
				const list = el("ul", "ee-ss-list");
				for (const place of known) {
					const row = button(
						[
							icon("pin", "ee-ss-row-icon"),
							append(
								el("span", "ee-ss-row-main"),
								el("span", "ee-ss-row-title", place.warehouse_name),
								el("span", "ee-ss-row-sub", placeAmount(place, uom))
							),
							icon("next", "ee-ss-row-go"),
						],
						"ee-ss-row",
						() => choose(place)
					);
					list.appendChild(append(el("li"), row));
				}
				destBox.appendChild(list);
			}
		};
		const go = () => {
			const r = current();
			if (!dest) return showError("Scan or pick where it goes first.");
			if (r.problem) return showError(r.problem);
			if (r.qty > free + 1e-9) {
				return showError(
					free < onHand
						? `Only ${plain(free)} of the ${plain(onHand)} ${uom} here are free to move; the rest are reserved.`
						: `Only ${plain(free)} ${uom} can be moved from ${here}.`
				);
			}
			if (jobLine.mode() && !jobLine.value()) {
				return showError(jobLine.mode() === "off" ? "Pick the job these were bought for." : "Pick the job these are being set aside for.");
			}
			this.post(
				v,
				BIN.MOVE_TO,
				{
					action: "move_to",
					item_code: item.item_code,
					from_warehouse: item.warehouse,
					to_warehouse: dest.warehouse,
					qty: r.qty,
					make_home: !homeRow.hidden && home.checked ? 1 : 0,
					project: jobLine.value(),
				},
				{
					button: goBtn,
					showError,
					isOpen: () => !closed,
					onDone: () => handle.close("action"),
					keepChange: true,
					after: (result) => this.afterMoveOut(v, result),
				}
			).then(() => {
				// A refusal or no answer leaves the sheet open, and `busy` put back the label the
				// button had when the save began: name the move as it is typed now, keeping the error.
				if (!closed) drawGo();
			});
		};

		home.addEventListener("change", () => {
			touched = true;
			refreshHome();
		});
		field.addEventListener("input", relabel);
		field.addEventListener("keydown", (ev) => {
			if (ev.key === "Enter") {
				ev.preventDefault();
				go();
			}
		});

		const intro =
			free < onHand
				? `${plain(onHand)} ${uom} at ${here}, ${plain(free)} free to move. How many are you moving?`
				: `${plain(onHand)} ${uom} at ${here}. How many are you moving?`;
		handle = sheet({
			title: "Move to…",
			className: "ee-ss-moveto-sheet",
			body: (body) =>
				append(
					body,
					el("p", "ee-ss-sheet-text", intro),
					append(el("div", "ee-ss-qty-row"), less, field, more, el("span", "ee-ss-qty-unit", uom)),
					el("h3", "ee-ss-group-title", "To"),
					destBox,
					homeRow,
					homeNote,
					jobLine.node,
					error.node
				),
			actions: [],
			onClose: () => {
				closed = true;
				lookups += 1;
			},
		});
		[goBtn] = handle.setActions([
			{ label: "Pick where it goes first", kind: "primary", large: true, close: false, disabled: true, onClick: () => go() },
			{ label: "Cancel", kind: "ghost" },
		]);
		drawDest();
		relabel();
	}

	/**
	 * A Move to… or a boneyard trip went through. The result's item is the destination's, so the
	 * bin on screen is re-read; and when the save took the item off this bin (it emptied it, with
	 * make-home or to the boneyard: `source_kept === false`) the person is taken back to the bin's
	 * list, which no longer has it.
	 */
	afterMoveOut(v, result) {
		const log = (result && result.log) || {};
		if (this.view !== v) return;
		if (log.source_kept === false) this.leaveItem(v);
		else this.refreshView(v);
	}

	/**
	 * Back to the bin's list after the item came off it. Waits until no sheet is open
	 * (`whenNoSheets`: the save may land while the person has opened another sheet or the camera,
	 * whose marker is the current entry, and the list must not be written over it under an open
	 * sheet) and the closed sheets' marker has been stepped back over (`whenQuiet`), then walks the
	 * history the back link would: onto the list's own entry when it is the one behind, else
	 * REPLACING this entry with the list — never a new entry, so the phone's Back from the list
	 * does not land on an item that is no longer there. If the person has gone elsewhere by then,
	 * nothing moves.
	 */
	leaveItem(v) {
		const walk = () => {
			// A sheet that closed into a lookup (a scan, a search pick) is taking the person elsewhere:
			// its marker belongs to the screen that lands, so neither it nor this view is ours to move.
			// (Asked a tick after the last sheet closed: the camera starts its lookup just after.)
			if (this.view !== v || this.loads || sheetDepth()) return;
			this.nav.whenQuiet(() => {
				if (this.view !== v || this.reportBusy() || sheetDepth()) return;
				const parent = this.back[this.back.length - 1] || START;
				if (this.nav.behindIs(parent, this.back.slice(0, -1))) {
					this.goBack();
					return;
				}
				this.back.pop();
				this.show(parent, this.back, "replace");
			});
		};
		// The usual case, the save's own sheet just closed and nothing else is open: now, while the
		// closed sheet's marker is still waiting to be stepped back over.
		if (!sheetDepth()) walk();
		else whenNoSheets(() => setTimeout(walk, 0));
	}

	/**
	 * Remove from this bin (TASK-2026-02741). With nothing recorded here: one tap posts
	 * `unassign` and the bin's list drops the item. With stock here the server refuses that, so the
	 * sheet offers what to do with the stock first, each said plainly: Move to… (anywhere; ticking
	 * "Make … this item's bin" with everything moved takes it off this bin), or — when a Boneyard is
	 * set in Inventory Scanner Settings — Send to the Boneyard, which moves everything free here
	 * there and takes the item off this bin.
	 */
	openRemove() {
		if (this.reportBusy()) return;
		const v = this.view;
		const item = v.item;
		if (v.name !== "item" || !this.canRemove(item)) return;
		const here = item.warehouse_name || item.warehouse;
		const uom = item.stock_uom;
		const onHand = Math.max(Number(item.on_hand) || 0, 0);
		const free = Math.min(Math.max(Number(item.available) || 0, 0), MAX_QTY);
		const boneyard = this.boneyard();
		const error = errorLine("ee-ss-field-error");
		const showError = (text, action) => error.show(text, action);
		let closed = false;
		const onClose = () => {
			closed = true;
		};

		if (onHand <= 1e-9) {
			sheet({
				title: `Remove from ${here}`,
				body: append(
					el("div", "ee-ss-remove"),
					el("p", "ee-ss-sheet-text", `Take ${item.item_name} off ${here}? It stops being listed here. No stock moves, and you can undo it.`),
					error.node
				),
				onClose,
				actions: [
					{
						label: `Remove from ${here}`,
						kind: "primary",
						large: true,
						close: false,
						onClick: (h, btn) =>
							this.post(
								v,
								BIN.UNASSIGN,
								{ action: "unassign", item_code: item.item_code, warehouse: item.warehouse },
								{ button: btn, showError, isOpen: () => !closed, onDone: () => h.close("action"), after: () => this.leaveItem(v) }
							),
					},
					{ label: "Cancel", kind: "ghost" },
				],
			});
			return;
		}

		// Every way out of this sheet: while the Boneyard trip is posting, none may be tapped (a
		// Move to… opened meanwhile would be a second save on the same stock).
		const rows = [];
		const enable = (on) => {
			for (const r of rows) r.disabled = !on || free <= 0;
		};
		const option = (title, sub, onClick) => {
			const row = button(
				[append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", title), el("span", "ee-ss-row-sub", sub)), icon("next", "ee-ss-row-go")],
				"ee-ss-row ee-ss-order",
				() => onClick(row)
			);
			row.disabled = free <= 0;
			rows.push(row);
			return append(el("li"), row);
		};
		// The server takes the item off this bin only when the move empties it
		// (`bin_assignments._plan_source`), and reserved stock cannot move: promise that only when
		// everything here is free.
		const empties = free >= onHand - 1e-9;
		const reserved = `${plain(onHand - free)} ${uom}`;
		sheet({
			title: `Remove from ${here}`,
			onClose,
			body: (body, handle) => {
				body.appendChild(
					el(
						"p",
						"ee-ss-sheet-text",
						`${plain(onHand)} ${uom} of ${item.item_name} ${onHand === 1 ? "is" : "are"} still recorded at ${here}. Move ${onHand === 1 ? "it" : "them"} out first:`
					)
				);
				const list = el("ul", "ee-ss-list");
				list.appendChild(
					option(
						"Move to…",
						empties
							? `Pick the location they go to. Moving all ${plain(free)} there and making it this item's bin takes ${item.item_name} off ${here}.`
							: `Pick the location they go to. ${reserved} here are reserved and stay, so ${item.item_name} stays on ${here} until they are used.`,
						() => {
							handle.close("action");
							this.openMoveTo();
						}
					)
				);
				if (boneyard && boneyard !== item.warehouse) {
					list.appendChild(
						option(
							"Send to the Boneyard",
							empties
								? `Moves all ${plain(free)} ${uom} to the Boneyard and takes ${item.item_name} off ${here}. Undo puts them back.`
								: `Moves the ${plain(free)} ${uom} free here to the Boneyard. ${reserved} are reserved and stay, so ${item.item_name} stays on ${here}. Undo puts them back.`,
							(row) => {
								enable(false);
								this.post(
									v,
									BIN.BONEYARD,
									{ action: "boneyard", item_code: item.item_code, from_warehouse: item.warehouse, qty: free },
									{
										button: row,
										showError,
										isOpen: () => !closed,
										onDone: () => handle.close("action"),
										keepChange: true,
										after: (result) => this.afterMoveOut(v, result),
									}
								).then(() => {
									if (!closed) enable(true);
								});
							}
						)
					);
				}
				body.appendChild(list);
				if (free <= 0) {
					body.appendChild(el("p", "ee-ss-note", `All ${plain(onHand)} ${uom} here are reserved, so none can be moved yet.`));
				}
				body.appendChild(error.node);
			},
			actions: [{ label: "Cancel", kind: "ghost" }],
		});
	}

	buildStepper(item) {
		const minus = button("−", "ee-ss-step ee-ss-step-minus", () => this.nudge(-1));
		minus.setAttribute("aria-label", "One less");
		const plus = button("+", "ee-ss-step ee-ss-step-plus", () => this.nudge(1));
		plus.setAttribute("aria-label", "One more");
		const value = button("0", "ee-ss-step-value", () => this.askQuantity());
		const hint = el("p", "ee-ss-step-hint");
		hint.setAttribute("aria-live", "polite");
		const note = el("p", "ee-ss-step-note");
		const error = errorLine("ee-ss-save-error");
		const save = button("Save", "ee-ss-btn ee-ss-save", () => this.save());
		this.stepper = { minus, plus, value, hint, note, error, save };
		return append(
			el("div", "ee-ss-stepper-box"),
			append(el("div", "ee-ss-stepper"), minus, value, plus),
			hint,
			note,
			error.node,
			save
		);
	}

	/** Whether the save in flight was sent from the view on screen now. */
	savingHere() {
		return this.saving && this.savingView === this.view;
	}

	/**
	 * Redraw the stepper in place: rebuilding the view on every tap would flicker and lose focus.
	 *
	 * Only the view that sent the save in flight shows "Saving…" and holds its stepper still.
	 * Any other view (the person scanned on before the answer came) can dial, but its Save waits
	 * — one save at a time — under its own label, with a note saying why.
	 */
	updateStepper() {
		const s = this.stepper;
		const v = this.view;
		if (!s || v.name !== "item") return;
		const item = v.item;
		const available = Math.max(item.available || 0, 0);
		const c = this.change;
		const d = describeChange(c, item.stock_uom, item.on_hand);
		const mine = this.savingHere();
		const waiting = this.saving && !mine;

		s.value.textContent = c < 0 ? `−${plain(-c)}` : c > 0 ? `+${plain(c)}` : "0";
		s.value.className = `ee-ss-step-value${c < 0 ? " is-take" : c > 0 ? " is-add" : ""}${s.value.textContent.length > 4 ? " is-long" : ""}`;
		s.value.setAttribute("aria-label", `${d.verb === "none" ? "No change" : d.label}. Tap to type a number`);
		s.minus.disabled = mine || c <= -available + 1e-9;
		s.plus.disabled = mine || c >= MAX_QTY;
		s.value.disabled = mine;

		const uom = item.stock_uom || "";
		if (d.verb === "take") s.hint.textContent = `Taking ${plain(-c)} → ${plain(d.after)} left`;
		else if (d.verb === "add") s.hint.textContent = `Adding ${plain(c)} → ${plain(d.after)} here`;
		else s.hint.textContent = available > 0 ? "Tap − to take, + to add" : "Tap + to add";

		let note = "";
		if (waiting) {
			note = "Your last save is still going through…";
		} else if (available <= 0 && (item.on_hand || 0) > 0) {
			note = `All ${plain(item.on_hand)} ${uom} here are reserved.`;
		} else if (available <= 0) {
			note = item.elsewhere && item.elsewhere.length ? "None recorded here. If it is on this shelf, use Move here." : "None recorded here.";
		} else if (c < 0 && c <= -available + 1e-9) {
			note = `Only ${plain(available)} ${uom} here.`;
		}
		s.note.textContent = note;
		s.note.hidden = !note;

		// Undo any earlier "Saving…" first (it keeps the label it replaced), then draw.
		busy(s.save, false);
		fill(
			s.save,
			...(d.verb === "take" ? [glyph("−"), el("span", null, d.label)] : d.verb === "add" ? [glyph("+"), el("span", null, d.label)] : [el("span", null, "Save")])
		);
		s.save.className = `ee-ss-btn ee-ss-save${d.verb === "take" ? " ee-ss-btn-take" : d.verb === "add" ? " ee-ss-btn-add" : ""}`;
		s.save.disabled = this.saving || d.verb === "none";
		if (mine) busy(s.save, true, "Saving…");
	}

	nudge(delta) {
		this.setChange(this.change + delta);
	}

	setChange(value) {
		const item = this.view.item;
		this.change = clampChange(value, item ? item.available : 0);
		this.showSaveError("");
		this.updateStepper();
	}

	/** The stepper's error line; `action` ({label, onClick}) adds its one way out. */
	showSaveError(text, action) {
		const s = this.stepper;
		if (!s) return;
		s.error.show(text, action);
	}

	/** "How many?" — for a box of 200 nobody taps + two hundred times. */
	askQuantity() {
		const item = this.view.item;
		if (!item || this.savingHere() || this.reportBusy()) return;
		const available = Math.max(item.available || 0, 0);
		const field = input({
			className: "ee-ss-input ee-ss-qty-input",
			inputmode: item.whole_number ? "numeric" : "decimal",
			enterkeyhint: "done",
			label: "How many?",
			value: this.change ? plain(Math.abs(this.change)) : "",
		});
		const error = el("p", "ee-ss-field-error");
		error.setAttribute("role", "alert");
		error.hidden = true;
		const say = (text) => {
			error.textContent = text;
			error.hidden = !text;
			if (text) field.focus();
		};
		const read = () => {
			const r = parseQty(field.value, item.whole_number, item.stock_uom);
			if (r.problem) say(r.problem);
			return r.qty;
		};
		const take = () => {
			const qty = read();
			if (qty === null) return false;
			if (qty > available + 1e-9) {
				say(
					available > 0
						? `Only ${plain(available)} ${item.stock_uom} here.`
						: (item.on_hand || 0) > 0
							? `All ${plain(item.on_hand)} ${item.stock_uom} here are reserved.`
							: "None recorded here to take."
				);
				return false;
			}
			this.setChange(-qty);
			return true;
		};
		const add = () => {
			const qty = read();
			if (qty === null) return false;
			this.setChange(qty);
			return true;
		};
		const handle = sheet({
			title: "How many?",
			className: "ee-ss-qty-sheet",
			initialFocus: field,
			body: append(
				el("div", "ee-ss-qty"),
				append(el("div", "ee-ss-qty-row"), field, el("span", "ee-ss-qty-unit", item.stock_uom)),
				el("p", "ee-ss-note", `${plain(item.on_hand)} ${item.stock_uom} here now.`),
				error
			),
			actions: [
				{ label: "Take", glyph: "−", kind: "take", disabled: available <= 0, onClick: take },
				{ label: "Add", glyph: "+", kind: "add", onClick: add },
				{ label: "Cancel", kind: "ghost" },
			],
		});
		field.addEventListener("keydown", (ev) => {
			if (ev.key !== "Enter") return;
			ev.preventDefault();
			// Done on the keyboard keeps the direction already chosen; with none chosen, ask.
			let done = false;
			if (this.change < 0) done = take();
			else if (this.change > 0) done = add();
			else say("Tap Take or Add.");
			if (done) handle.close("action");
		});
	}

	// -----------------------------------------------------------------------
	// Saving
	// -----------------------------------------------------------------------

	save() {
		const v = this.view;
		if (v.name !== "item" || this.reportBusy()) return;
		if (this.saving) {
			// Save is disabled meanwhile; this is a take continuing after the job picker.
			toast(STILL_SAVING, { kind: "info" });
			return;
		}
		const item = v.item;
		const d = describeChange(this.change, item.stock_uom, item.on_hand);
		if (d.verb === "none") return;
		const qty = Math.abs(this.change);
		this.expireJob();
		if (d.verb === "take") {
			// At a job site the take is that job's (v1.801.0): no picker, whatever the chip says.
			const project = takeProject(item, this.job);
			// On the Project Shelf every take names its job (v1.817.0), whatever the setting says.
			if (takeNeedsJob(item, this.settings.require_project_for_take, project)) {
				this.pickJob({ reason: "take", then: () => this.save() });
				return;
			}
			this.post(v, M.TAKE, {
				action: "take",
				item_code: item.item_code,
				warehouse: item.warehouse,
				qty,
				project,
				scanned_code: v.scannedCode || undefined,
			});
			return;
		}
		// Not on the Project Shelf (v1.817.0): a store run's receipt names no job, and the server
		// refuses one there.
		const storeRun = this.storeRunReady() && item.store_run_ok !== false && !item.project_shelf;
		const hasOrders = !!(item.open_orders && item.open_orders.length);
		if (item.project_shelf && !this.job && !hasOrders) {
			// Stock added to the shelf with no order says which job it is for.
			this.pickJob({ reason: "take", then: () => this.save() });
			return;
		}
		if (hasOrders || this.job || storeRun) this.askWhereFrom(v, qty);
		else this.confirmWithoutOrder(v, qty);
	}

	/**
	 * "Where did these come from?" — each open order line FIRST (a planned pickup recorded as a
	 * store run would leave its order open and be received twice); then, where store runs are
	 * on, "Add to your <store> run" for each run still open today (anyone's: two people on one
	 * trip is one run) and "Bought on a store run"; then, only while a job is picked, "Returned
	 * from <job>"; then "Not on a purchase order" (found, or not from a job).
	 *
	 * The job goes on an add ONLY when the person says the parts came back from it:
	 * `api/stock_scan.add` books a without-PO add that names a job as a RETURN from that job
	 * (offset to the account a take charges, so the job's cost nets out), and one without a job
	 * as found or unplanned stock. Sending the run's job with every add would credit found
	 * stock to whatever job happened to be picked.
	 */
	askWhereFrom(v, qty) {
		const item = v.item;
		const uom = item.stock_uom;
		const job = this.job;
		const orders = item.open_orders || [];
		const storeRun = this.storeRunReady() && item.store_run_ok !== false && !item.project_shelf;
		const runs = storeRun ? this.offeredRuns().slice(0, 3) : [];
		const send = (extra) =>
			this.post(
				v,
				M.ADD,
				Object.assign(
					{ action: "add", item_code: item.item_code, warehouse: item.warehouse, qty, scanned_code: v.scannedCode || undefined },
					extra
				)
			);
		const choice = (handle, title, sub, extra) =>
			append(
				el("li"),
				button(
					[append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", title), el("span", "ee-ss-row-sub", sub)), icon("next", "ee-ss-row-go")],
					"ee-ss-row ee-ss-order",
					() => {
						handle.close("action");
						send(extra);
					}
				)
			);
		sheet({
			title: "Where did these come from?",
			body: (body, handle) => {
				body.appendChild(
					el(
						"p",
						"ee-ss-sheet-text",
						orders.length
							? `Adding ${plain(qty)} ${uom} of ${item.item_name}.`
							: `No open purchase order for ${item.item_name}. Adding ${plain(qty)} ${uom}.`
					)
				);
				const list = el("ul", "ee-ss-list");
				for (const line of orders) {
					const ordered = Number(line.ordered_qty || 0) * Number(line.conversion_factor || 1);
					const due = shortDate(line.expected_delivery_date || line.schedule_date);
					const parts = [
						el("span", "ee-ss-row-title", `${line.purchase_order} · ${line.supplier_name || line.supplier}`),
						el("span", "ee-ss-row-sub", `${plain(line.pending_stock_qty)} of ${plain(ordered)} ${uom} still to come${due ? ` · due ${due}` : ""}`),
					];
					// Whose order it is, and where it was ordered for (v1.817.0). The bin on screen still
					// decides where this receipt goes: scanning a bin means "put it here".
					if (line.project_name) parts.push(el("span", "ee-ss-row-sub", `For ${line.project_name}`));
					if (line.for_project_shelf && !item.project_shelf) {
						parts.push(
							el("span", "ee-ss-row-sub", `Ordered for ${line.project_shelf_name || this.shelfName()}. Receiving it here puts it at ${item.warehouse_name || "this location"} instead.`)
						);
					}
					if (qty > line.pending_stock_qty + 1e-9) {
						parts.push(el("span", "ee-ss-row-warn", `More than is still to come on this order.`));
					}
					const row = button([append(el("span", "ee-ss-row-main"), ...parts), icon("next", "ee-ss-row-go")], "ee-ss-row ee-ss-order", () => {
						handle.close("action");
						send({ purchase_order_item: line.purchase_order_item });
					});
					list.appendChild(append(el("li"), row));
				}
				if (storeRun) {
					const open = (run) => {
						handle.close("action");
						this.openStoreRun({ v, item, qty, run });
					};
					for (const row of this.runRows(runs, open)) list.appendChild(row);
					list.appendChild(this.runChoice("Bought on a store run", `${this.storeNames()} · with the receipt photo`, () => open(null)));
				}
				if (job) {
					list.appendChild(
						item.project_shelf
							? choice(handle, `For ${job.project_name || job.project}`, `Not on a purchase order · held here for this job · ${job.project}`, {
									without_po: 1,
									project: job.project,
								})
							: choice(handle, `Returned from ${job.project_name || job.project}`, `Parts back from this job · ${job.project}`, {
									without_po: 1,
									project: job.project,
								})
					);
				}
				// Nothing lands on the Project Shelf without a job (v1.817.0), so there is no "found" choice there.
				if (!item.project_shelf) list.appendChild(choice(handle, "Not on a purchase order", "Found, or not from a job", { without_po: 1 }));
				body.appendChild(list);
				if (item.project_shelf && !job) {
					body.appendChild(el("p", "ee-ss-note", "To add parts here that are not on an order, pick their job at the top of the page first."));
				}
				body.appendChild(el("p", "ee-ss-note", "Anything added without a purchase order is reviewed: store runs by Purchasing, the rest by a stock manager."));
			},
			actions: [{ label: "Cancel", kind: "ghost" }],
		});
	}

	/** No open order and no job picked: found or unplanned stock, so no job goes with it. */
	async confirmWithoutOrder(v, qty) {
		const item = v.item;
		const ok = await ask({
			title: "Not on a purchase order",
			body: `No open purchase order for ${item.item_name}. Add ${plain(qty)} ${item.stock_uom} without one? A stock manager will review it.`,
			ok: `Add ${plain(qty)} without one`,
			okKind: "add",
			okGlyph: "+",
		});
		if (!ok || this.view !== v) return;
		this.post(v, M.ADD, {
			action: "add",
			item_code: item.item_code,
			warehouse: item.warehouse,
			qty,
			without_po: 1,
			scanned_code: v.scannedCode || undefined,
		});
	}

	/**
	 * Post one save. `args.action` names it for the idempotency key and is not sent.
	 *
	 * `ui` is the Move sheet's `{button, showError, isOpen, onDone, keepChange}`; without one the
	 * save belongs to the item view `v` and its stepper. The answer belongs to whoever sent the
	 * save. If the person has moved on before it arrives — Scan next, Back, Search, the Move
	 * sheet closed — a failure is NOT written into whatever is on screen now, where it would
	 * vanish on the next render or land under a different item: it is raised as a toast naming
	 * the item, held until no sheet covers it (`whenNoSheets`), with Try again (same reference)
	 * after no answer, Open after a refusal, Reload when signed out.
	 */
	async post(v, method, args, ui) {
		const sheetUi = ui && ui.showError ? ui : null;
		if (this.saving) {
			if (sheetUi) sheetUi.showError(STILL_SAVING);
			else toast(STILL_SAVING, { kind: "info" });
			return;
		}
		const { action, ...body } = args;
		const key = saveKey(Object.assign({ action }, body));
		const kept = keptRef(this.pending.get(key), Date.now());
		if (!kept) this.pending.delete(key);
		// One reference for the life of the "what does one cost?" sheet (`ui.ref`): a changed price after a
		// reply that never came would otherwise be a new save, and a save that did reach the server would
		// post twice. The server answers any resend of a reference with the first save.
		const ref = (ui && ui.ref) || kept || mintRef();
		body.client_ref = ref;
		const keepChange = !!(ui && ui.keepChange);

		// Where this save's own error line is still on screen, if anywhere.
		const onStepper = () => !sheetUi && this.view === v && !!this.stepper;
		const inSheet = () => !!sheetUi && (!sheetUi.isOpen || sheetUi.isOpen());
		if (inSheet()) sheetUi.showError("");
		else if (onStepper()) this.showSaveError("");
		this.saving = true;
		this.savingView = v;
		if (sheetUi) busy(sheetUi.button, true, "Saving…");
		this.updateStepper();
		try {
			const result = await call(method, body);
			// Saved (or handed back as already saved): the same save again is a new one.
			this.pending.delete(key);
			this.saving = false;
			this.savingView = null;
			if (sheetUi) busy(sheetUi.button, false);
			if (isCostPrompt(result)) {
				// Not a save: the item has no cost on record, ERPNext would refuse the posting, and the server
				// has posted nothing. Ask what one costs and send this save again with the answer.
				this.updateStepper();
				// Asked again after a price was sent: the server is not taking it. Say so in the sheet that
				// sent it rather than stacking another question on it.
				if (sheetUi) sheetUi.showError("The server still has no cost for this item. Ask a stock manager to set its Valuation Rate.");
				else this.askUnitCost(v, method, args, result, ref);
				return;
			}
			if (isOrderPricePrompt(result)) {
				// Not a save either (v1.809.0): the order line has no price, a stock item can't be received
				// without one, and the server has posted nothing. Ask, and send this save again with the answer.
				this.updateStepper();
				if (sheetUi) sheetUi.showError(result.why || "That order line still has no price. Ask purchasing to put it on the order.");
				else this.askOrderPrice(v, method, args, result, ref);
				return;
			}
			if (ui && ui.onDone) ui.onDone();
			this.afterSave(v, result, keepChange);
			// A store-run line has more to do once it is in (the run bar, the item at its bin,
			// "take them to the job now?"). Caught on its own: a failure there is not the save's,
			// and must never be reported as "did not save".
			if (ui && ui.after) {
				try {
					ui.after(result);
				} catch (err) {
					/* the save is in; what follows is a convenience */
				}
			}
		} catch (e) {
			this.saving = false;
			this.savingView = null;
			if (sheetUi) busy(sheetUi.button, false);
			const retry = mayHaveSaved(e && e.status);
			// Nothing was saved after a refusal, so the next tap is a new save. After no answer
			// it may have been, so a tap within the retry window repeats this one and the server
			// dedupes it.
			if (retry) this.pending.set(key, { ref, at: Date.now() });
			else this.pending.delete(key);
			const text = (e && e.message) || "That did not save. Try again.";
			const line = needsReload(e) ? [text, RELOAD] : [retry ? `${text} Tapping again will not save it twice.` : text];
			if (inSheet()) {
				sheetUi.showError(...line);
			} else {
				// The item view underneath still gets the sentence if it is the one on screen; but
				// a sheet over it (the camera, a search) may be about to replace it, so unless the
				// view is plainly in front of the person the toast says it too.
				if (onStepper()) this.showSaveError(...line);
				if (!onStepper() || sheetDepth()) {
					const again = retry ? () => this.post(v, method, args, { keepChange, after: ui && ui.after }) : null;
					this.saveFailedElsewhere(v, args, e, text, again);
				}
			}
			this.updateStepper();
		}
	}

	/**
	 * "What does one cost?" (TASK-2026-02914). The server answered an add with `needs_valuation_rate`
	 * (`isCostPrompt`): the item has no cost on record. The sheet pre-fills the server's suggestion with
	 * where it came from, says it is the cost of ONE stock unit, and sends the same save again with
	 * `rate`. Enter submits; the button is off while the save is out (`post` busies it), so a second tap
	 * cannot post twice, and the retry has a reference of its own (`saveKey` covers `rate`), the same
	 * on every resend of the same price. A refusal (a cost above the cap, no permission) shows inside
	 * the sheet; Cancel and Back leave nothing posted. A sheet is already a history marker (nav.js).
	 */
	askUnitCost(v, method, args, prompt, ref) {
		const copy = costPromptText(prompt, args.qty, "add");
		const error = errorLine("ee-ss-field-error");
		let closed = false;
		let posting = false;
		const field = input({
			className: "ee-ss-input ee-ss-cost-input",
			type: "text",
			inputmode: "decimal",
			enterkeyhint: "done",
			value: copy.value,
			label: copy.label,
		});
		const submit = (h, btn) => {
			if (posting) return false;
			const answer = unitCostProblem(field.value, prompt.uom, args.qty, prompt.max_value);
			if (answer.problem) {
				error.show(answer.problem);
				field.focus();
				return false;
			}
			posting = true;
			this.post(v, method, Object.assign({}, args, { rate: answer.rate }), {
				button: btn,
				ref,
				// `post` clears the line when it starts (""), and speaks only when it fails: a failure frees the button.
				showError: (text, action) => {
					if (text) posting = false;
					error.show(text, action);
				},
				isOpen: () => !closed,
				onDone: () => h.close("action"),
			});
			return false;
		};
		const h = sheet({
			title: copy.title,
			onClose: () => {
				closed = true;
			},
			body: append(
				el("div", "ee-ss-cost"),
				el("p", "ee-ss-sheet-text", copy.lead),
				el("label", "ee-ss-field-label", copy.label),
				field,
				el("p", "ee-ss-note", copy.per),
				el("p", "ee-ss-note", copy.hint),
				error.node,
				el("p", "ee-ss-note", copy.note)
			),
			initialFocus: field,
		});
		const [addBtn] = h.setActions([
			{ label: copy.button, kind: "add", large: true, close: false, onClick: (handle, btn) => submit(handle, btn) },
			{ label: "Cancel", kind: "ghost" },
		]);
		field.addEventListener("keydown", (event) => {
			if (event.key !== "Enter") return;
			event.preventDefault();
			if (addBtn && !addBtn.disabled) submit(h, addBtn);
		});
		field.select && field.select();
	}

	/**
	 * "What did one cost?" (v1.809.0). The server answered a receive with `needs_order_price`
	 * (`isOrderPricePrompt`): the order line is a stock item's and has no price, and the receipt would be
	 * refused. What the sheet offers depends on who is holding the phone, and the server says which:
	 *   - may price the order (`can_price`): a price box, sent as `order_rate` (per unit of the ORDER's
	 *     UOM), which the server puts on the order;
	 *   - may mark a line free (`can_mark_free`): "It was free" with a reason, sent as `no_charge` and
	 *     `no_charge_reason`;
	 *   - neither: no box and no button but OK. Nothing is received, and the server has already left
	 *     purchasing a ToDo (`asked`). This person is never told to mark anything free.
	 * Stop (or OK) posts nothing. Built like `askUnitCost`: one reference for the life of the sheet, the
	 * button off while the save is out, a refusal shown inside the sheet. A sheet is already a history
	 * marker (nav.js).
	 */
	askOrderPrice(v, method, args, prompt, ref) {
		const copy = orderPriceText(prompt, args.qty);
		const error = errorLine("ee-ss-field-error");
		const canPrice = !!prompt.can_price;
		const canFree = !!prompt.can_mark_free;
		const reasonRequired = prompt.reason_required !== false;
		let closed = false;
		let posting = false;
		const field = input({
			className: "ee-ss-input ee-ss-cost-input",
			type: "text",
			inputmode: "decimal",
			enterkeyhint: "done",
			value: "",
			label: copy.label,
		});
		const reasonField = input({
			className: "ee-ss-input",
			type: "text",
			enterkeyhint: "done",
			value: "",
			label: copy.reasonLabel,
		});
		const send = (h, btn, extra) => {
			if (posting) return false;
			posting = true;
			this.post(v, method, Object.assign({}, args, extra), {
				button: btn,
				ref,
				showError: (text, action) => {
					if (text) posting = false;
					error.show(text, action);
				},
				isOpen: () => !closed,
				onDone: () => h.close("action"),
			});
			return false;
		};
		const submit = (h, btn) => {
			if (posting) return false;
			const answer = orderPriceProblem(field.value, prompt.uom);
			if (answer.problem) {
				error.show(answer.problem);
				field.focus();
				return false;
			}
			return send(h, btn, { order_rate: answer.rate });
		};
		const free = (h, btn) => {
			if (posting) return false;
			const reason = String(reasonField.value || "").trim();
			if (reasonRequired && !reason) {
				error.show(copy.reasonMissing);
				reasonField.focus();
				return false;
			}
			return send(h, btn, { no_charge: 1, no_charge_reason: reason || undefined });
		};
		const body = append(el("div", "ee-ss-cost"), el("p", "ee-ss-sheet-text", copy.lead));
		if (canPrice) append(body, el("label", "ee-ss-field-label", copy.label), field, el("p", "ee-ss-note", copy.per));
		else append(body, el("p", "ee-ss-note", copy.cannot));
		if (canFree) append(body, el("label", "ee-ss-field-label", copy.reasonLabel), reasonField, el("p", "ee-ss-note", copy.reasonHint));
		append(body, error.node, el("p", "ee-ss-note", copy.note));
		const h = sheet({
			title: copy.title,
			onClose: () => {
				closed = true;
			},
			body,
			initialFocus: canPrice ? field : "sheet",
		});
		const actions = [];
		if (canPrice) {
			actions.push({ label: copy.button, kind: "add", large: true, close: false, onClick: (handle, btn) => submit(handle, btn) });
		}
		if (canFree) {
			actions.push({ label: copy.free, kind: "outline", close: false, onClick: (handle, btn) => free(handle, btn) });
		}
		actions.push({ label: copy.stop, kind: "ghost" });
		const buttons = h.setActions(actions);
		if (canPrice) {
			field.addEventListener("keydown", (event) => {
				if (event.key !== "Enter") return;
				event.preventDefault();
				if (buttons[0] && !buttons[0].disabled) submit(h, buttons[0]);
			});
		}
	}

	/**
	 * A save failed after the person moved on from the view that sent it: say so wherever they
	 * are now, naming the item — "Take 3 Each of Widget did not save: …" — with the one thing
	 * that helps. Held until no sheet covers the toast.
	 */
	saveFailedElsewhere(v, args, error, text, again) {
		const viewItem = (v && v.item) || {};
		// The save's own item: a store-run line may be for a new item, or for one picked in its
		// sheet, while the view that sent it shows a location or another item.
		const created = args.new_item || null;
		const item = created ? {} : !args.item_code || viewItem.item_code === args.item_code ? viewItem : { item_code: args.item_code };
		const name = created ? created.item_name || created.item_code : item.item_name || item.item_code;
		const what = saveLabel(args.action, args.qty, created ? created.stock_uom : item.stock_uom, name);
		const opts = { kind: "error", ms: 15000 };
		let message = `${what} did not save: ${text}`;
		if (needsReload(error)) {
			Object.assign(opts, { actionLabel: RELOAD.label, onAction: RELOAD.onClick });
		} else if (again) {
			message = `${what} may not have saved: ${text} Try again will not save it twice.`;
			Object.assign(opts, { actionLabel: "Try again", onAction: again });
		} else if (item.item_code && item.warehouse) {
			Object.assign(opts, { actionLabel: "Open", onAction: () => this.openItem(item.item_code, item.warehouse, { code: v.scannedCode }) });
		}
		whenNoSheets(() => toast(message, opts));
	}

	/**
	 * A save went through. `keepChange`: the save was a Move, not the stepper's own Save, so a
	 * quantity already dialled on the stepper stays (within what is now available).
	 *
	 * `result.repeated`: the server already had a save with this reference and posted nothing
	 * new. Usually that is the retry of a save whose answer was lost, and the earlier attempt
	 * did the work — but it may be a person who meant a second, identical save. So it is said
	 * as exactly that, and the dialled change stays: the reference is spent (`pending` dropped
	 * it above), so tapping Save again posts a genuinely new save.
	 */
	afterSave(v, result, keepChange) {
		const log = result && result.log;
		const repeated = !!(result && result.repeated === true);
		if (log) {
			this.recent = [log].concat(this.recent.filter((r) => r.name !== log.name)).slice(0, RECENT_LIMIT);
		}
		const fresh = result && result.item;
		const cur = this.view;
		if (fresh && cur.name === "item" && cur.item.warehouse === fresh.warehouse && cur.item.item_code === fresh.item_code) {
			// The view that saved — or the same item reached again since — gets the new numbers.
			// A change dialled on a different view than the one that saved is the person's own.
			cur.item = fresh;
			this.change = cur === v && !keepChange && !repeated ? 0 : clampChange(this.change, fresh.available);
			this.render(false);
		} else {
			this.updateStepper();
		}
		const undo = log && log.can_undo ? { actionLabel: "Undo", onAction: () => this.confirmUndo(log) } : {};
		if (repeated) toast(REPEATED, Object.assign({ kind: "info", ms: 9000 }, undo));
		else toast((result && result.message) || "Saved.", Object.assign({ kind: "ok" }, undo));
		buzz(40);
		// The next thing is almost always the next shelf: draw the eye to Scan next.
		this.scanBtn.classList.remove("is-pulse");
		void this.scanBtn.offsetWidth;
		this.scanBtn.classList.add("is-pulse");
	}

	// --- Move here ------------------------------------------------------------------------

	/** Put-away: bring stock recorded somewhere else (today, mostly Stores) onto this shelf. */
	openMove() {
		const v = this.view;
		const item = v.item;
		if (!item || !item.elsewhere || !item.elsewhere.length || this.reportBusy()) return;
		const uom = item.stock_uom;
		let handle = null;
		// A Move in flight outlives its sheet if the person closes it; its answer then goes to a
		// toast (`post`), not to an error line nobody can see.
		let closed = false;

		const chooseSource = (body) => {
			handle.setTitle("Move here from…");
			fill(body, el("p", "ee-ss-sheet-text", `Where is ${item.item_name} recorded now?`));
			const list = el("ul", "ee-ss-list");
			for (const place of item.elsewhere) {
				const free = Math.max(place.available || 0, 0);
				const row = button(
					[
						icon("pin", "ee-ss-row-icon"),
						append(
							el("span", "ee-ss-row-main"),
							el("span", "ee-ss-row-title", place.warehouse_name),
							el("span", "ee-ss-row-sub", free > 0 ? placeAmount(place, uom) : `${plain(place.on_hand)} ${uom} on hand, all reserved`)
						),
						icon("next", "ee-ss-row-go"),
					],
					"ee-ss-row",
					() => chooseQty(body, place)
				);
				row.disabled = free <= 0;
				list.appendChild(append(el("li"), row));
			}
			body.appendChild(list);
			handle.setActions([{ label: "Cancel", kind: "ghost" }]);
		};

		const chooseQty = (body, place) => {
			const free = Math.min(Math.max(place.available || 0, 0), MAX_QTY);
			handle.setTitle(`From ${place.warehouse_name}`);
			const field = input({
				className: "ee-ss-input ee-ss-qty-input",
				inputmode: item.whole_number ? "numeric" : "decimal",
				enterkeyhint: "done",
				label: "How many to move",
				value: plain(free),
			});
			const error = errorLine("ee-ss-field-error");
			const showError = (text, action) => error.show(text, action);
			const current = () => parseQty(field.value, item.whole_number, uom);
			const step = (delta) => {
				const r = current();
				const next = Math.min(Math.max((r.qty || 0) + delta, 1), free);
				field.value = plain(next);
				relabel();
			};
			const less = button("−", "ee-ss-mini-step", () => step(-1));
			less.setAttribute("aria-label", "One less");
			const more = button("+", "ee-ss-mini-step", () => step(1));
			more.setAttribute("aria-label", "One more");
			// The job the move carries when one end is the Project Shelf (v1.817.0); hidden otherwise.
			const jobLine = this.shelfJobLine(() => showError(""));
			jobLine.set(moveJobMode(place, item), place.jobs, place.jobs_exact);
			fill(
				body,
				el("p", "ee-ss-sheet-text", `${placeAmount(place, uom)} there. How many are on this shelf now?`),
				append(el("div", "ee-ss-qty-row"), less, field, more, el("span", "ee-ss-qty-unit", uom)),
				jobLine.node,
				error.node
			);
			const go = () => {
				const r = current();
				if (r.problem) return showError(r.problem);
				if (r.qty > free + 1e-9) return showError(`Only ${plain(free)} ${uom} can be moved from ${place.warehouse_name}.`);
				if (jobLine.mode() && !jobLine.value()) {
					return showError(jobLine.mode() === "off" ? "Pick the job these were bought for." : "Pick the job these are being set aside for.");
				}
				this.post(
					v,
					M.MOVE,
					{
						action: "move",
						item_code: item.item_code,
						warehouse: item.warehouse,
						from_warehouse: place.warehouse,
						qty: r.qty,
						project: jobLine.value(),
						scanned_code: v.scannedCode || undefined,
					},
					{ button: moveBtn(), showError, isOpen: () => !closed, onDone: () => handle.close("action"), keepChange: true }
				);
			};
			const moveBtn = () => handle.el.querySelector(".ee-ss-sheet-foot .ee-ss-btn-primary");
			const relabel = () => {
				const r = current();
				const btn = moveBtn();
				if (btn && !this.saving) fill(btn, icon("move"), el("span", null, r.qty ? `Move ${plain(r.qty)} here` : "Move here"));
				showError("");
			};
			handle.setActions([
				{ label: "Move here", kind: "primary", large: true, close: false, onClick: go },
				{ label: "Back", kind: "ghost", close: false, onClick: () => chooseSource(body) },
			]);
			field.addEventListener("input", relabel);
			field.addEventListener("keydown", (ev) => {
				if (ev.key === "Enter") {
					ev.preventDefault();
					go();
				}
			});
			relabel();
		};

		handle = sheet({
			title: "Move here from…",
			body: (body) => body,
			actions: [],
			onClose: () => {
				closed = true;
			},
		});
		chooseSource(handle.body);
	}

	// --- Undo ---------------------------------------------------------------------------

	async confirmUndo(log) {
		if (this.reportBusy()) return;
		const ok = await ask({ title: "Undo this?", body: undoQuestion(log), ok: "Undo it", okKind: "primary" });
		if (ok) this.undo(log);
	}

	async undo(log) {
		this.setLoading(true);
		try {
			const result = await call(M.UNDO, { log: log.name });
			const fresh = result && result.log;
			if (fresh) this.recent = this.recent.map((r) => (r.name === fresh.name ? fresh : r));
			// A store-run line: its run's count and total change (the rest of the run stays).
			if (result && result.run) this.noteRun(result.run);
			toast((result && result.message) || "Undone.", { kind: "ok" });
			buzz(30);
			this.afterUndo(fresh || log, result && result.item);
		} catch (e) {
			this.fail(e);
			// The server knows whether this can still be undone; the page's copy may be stale.
			if (!mayHaveSaved(e && e.status)) this.refreshRecent();
		} finally {
			this.setLoading(false);
		}
	}

	/** Redraw whatever on screen the undone save touched. */
	afterUndo(log, item) {
		const v = this.view;
		const places = [log.warehouse, log.from_warehouse].filter(Boolean);
		if (v.name === "item" && places.indexOf(v.item.warehouse) !== -1) {
			if (item && item.item_code === v.item.item_code && item.warehouse === v.item.warehouse && !this.savingHere()) {
				v.item = item;
				this.change = clampChange(this.change, item.available);
				this.render(false);
			} else if (v.item.item_code === log.item_code) {
				this.refreshView(v);
			}
		} else if (v.name === "location" && v.location && places.indexOf(v.location.warehouse) !== -1) {
			this.refreshView(v);
		} else if (v.name === "free" && v.item.item_code === log.item_code) {
			// "Where is it?" lists the item's quantities per location; the undo just changed one.
			this.refreshView(v);
		} else if (v.name === "start") {
			this.render(false);
		}
	}

	// -----------------------------------------------------------------------
	// The job for this run
	// -----------------------------------------------------------------------

	expireJob() {
		if (this.job && jobExpired(this.job.saved_at)) {
			this.job = null;
			writeJob(null);
			this.renderJobChip();
		}
	}

	setJob(job) {
		// Stamped with who picked it: `readJob` hands it back to that person only.
		this.job = job
			? {
					project: job.project,
					project_name: job.project_name,
					customer: job.customer || "",
					saved_at: Date.now(),
					user: this.boot.user || "",
				}
			: null;
		writeJob(this.job);
		this.renderJobChip();
	}

	/**
	 * Pick the job parts are taken for. `opts.then` continues a take that needed one.
	 * `opts.reason` "store_run": a store-run line's job, where "No job" is the line's own choice
	 * ("No job: safety or shop"), so the picker offers jobs only.
	 * `opts.reason` "job_site" (v1.801.0): Move to…'s "A job site". The pick goes to
	 * `opts.onPick` and is NOT remembered as the run's job: sending pipe to one job says nothing
	 * about which job the next take is for. Only jobs that keep material on site are listed.
	 * `opts.reason` "shelf" (v1.817.0): the job a move onto or off the Project Shelf carries.
	 * Like "job_site" the pick goes to `opts.onPick` and is not remembered; every open job is listed.
	 */
	pickJob(opts) {
		if (this.reportBusy()) return;
		const o = opts || {};
		const forSite = o.reason === "job_site";
		const forShelf = o.reason === "shelf";
		const required = o.reason === "take" || o.reason === "store_run" || forSite || forShelf;
		const search = input({ placeholder: "Search jobs", label: "Search jobs", enterkeyhint: "search", type: "search" });
		const status = el("p", "ee-ss-search-status");
		status.setAttribute("role", "status");
		const list = el("ul", "ee-ss-list");
		let handle = null;
		let seq = 0;
		let timer = null;

		const choose = (job) => {
			if (forSite || forShelf) {
				handle.close("action");
				if (job && o.onPick) o.onPick(job);
				return;
			}
			this.setJob(job);
			handle.close("action");
			if (job && o.then) o.then();
			else if (!job && required) toast("Pick the job these parts are for, then tap Take again.", { kind: "info" });
		};

		const draw = (rows, query) => {
			fill(list);
			const none = button(
				[glyph("✕", "ee-ss-row-icon"), append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", "No job"), el("span", "ee-ss-row-sub", "Parts are not for a job"))],
				`ee-ss-row${this.job ? "" : " is-current"}`,
				() => choose(null)
			);
			if (!required) list.appendChild(append(el("li"), none));
			for (const row of rows) {
				const current = !forSite && !forShelf && this.job && this.job.project === row.project;
				const b = button(
					[
						append(
							el("span", "ee-ss-row-main"),
							el("span", "ee-ss-row-title", row.project_name),
							el("span", "ee-ss-row-sub", [row.customer, row.project].filter(Boolean).join(" · "))
						),
						current ? glyph("✓", "ee-ss-row-check") : null,
					],
					`ee-ss-row${current ? " is-current" : ""}`,
					() => choose(row)
				);
				if (current) b.setAttribute("aria-current", "true");
				list.appendChild(append(el("li"), b));
			}
			if (!rows.length && forSite) {
				status.textContent = query
					? `No job that keeps material on site matches "${query}".`
					: "No open job keeps material on site. To use parts on another job, pick the job at the top and take them.";
			} else if (!rows.length) {
				status.textContent = query ? `No job matches "${query}".` : "You can't see any jobs. Ask a manager to give you access.";
			} else {
				status.textContent = "";
			}
		};

		const load = async (query) => {
			const mine = ++seq;
			status.textContent = "Loading jobs…";
			try {
				const rows = await call(M.SEARCH_PROJECTS, forSite ? { query, job_sites_only: 1 } : { query });
				if (mine === seq) draw(Array.isArray(rows) ? rows : [], query);
			} catch (e) {
				if (mine === seq) status.textContent = e.message || "Could not load jobs. Try again.";
			}
		};

		search.addEventListener("input", () => {
			if (timer) clearTimeout(timer);
			timer = setTimeout(() => load(search.value.trim()), SEARCH_DEBOUNCE_MS);
		});

		handle = sheet({
			title: forSite ? "Which job is it going to?" : forShelf ? "Which job?" : o.reason === "store_run" ? "Which job were these bought for?" : required ? "Which job are these parts for?" : "Which job?",
			full: true,
			// Do not raise the keyboard over the list: most runs pick a recent job with one tap.
			initialFocus: "sheet",
			body: (body) => append(body, append(el("div", "ee-ss-search-field"), search), status, list),
			onClose: () => {
				if (timer) clearTimeout(timer);
				seq += 1;
			},
		});
		load("");
	}

	// -----------------------------------------------------------------------
	// Store runs: "Bought on a store run" (v1.536.0, POL-0602 §4.7-4.8)
	//
	// One save is one line: a submitted Purchase Receipt with no PO, posted at once with its own
	// Undo, like every other save here. A run id ties the lines of one trip together; the lines
	// may go to different bins, so the run bar stays up while the technician scans the next bin,
	// opens the item and presses + ("Add to your … run"). There is no cart to lose when the phone
	// drops the tab.
	// -----------------------------------------------------------------------

	/** Store runs are on here: a flagged store, the receipt fields, and create + submit on a receipt. */
	storeRunReady() {
		return !!(this.storeRun && this.storeRun.can_record);
	}

	/** Runs still taking lines today, anyone's, the one this phone is adding to first. */
	openRuns() {
		const current = this.runState.current;
		return this.runs
			.filter((r) => runIsOpen(r, this.boot.today) && this.runState.finished.indexOf(r.run) === -1)
			.sort((a, b) => (a.run === current ? -1 : b.run === current ? 1 : 0));
	}

	/** The site's clock now (`boot.now` plus the time since the page loaded), or null. */
	siteNow() {
		return this.bootNow === null ? null : this.bootNow + (Date.now() - this.bootAt);
	}

	/**
	 * The open runs the page offers as "Add to …": the person's own, and another person's only
	 * while its last line is under three hours old (`logic.runOffered`). Finish is stored on the
	 * starter's phone only, so this is what keeps a second trip that afternoon off the first.
	 * This phone's current run is always offered: the run bar is still telling the person to add
	 * to it, and dropping it would split one trip into two runs.
	 */
	offeredRuns() {
		const now = this.siteNow();
		const current = this.runState.current;
		return this.openRuns().filter((r) => r.run === current || runOffered(r, this.boot.user, now));
	}

	/** "Home Depot, Lowe's…": the stores, for a new run's row. */
	storeNames() {
		const names = this.storeRun.suppliers.map((s) => s.supplier_name);
		return `${names.slice(0, 2).join(", ")}${names.length > 2 ? "…" : ""}`;
	}

	/** One row of a "which run?" list. */
	runChoice(title, sub, onPick) {
		return append(
			el("li"),
			button(
				[append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", title), el("span", "ee-ss-row-sub", sub)), icon("next", "ee-ss-row-go")],
				"ee-ss-row ee-ss-order ee-ss-run-choice",
				onPick
			)
		);
	}

	/** "Add to your Home Depot run" / "Add to Sam's Home Depot run" rows, this phone's run first. */
	runRows(runs, onPick) {
		return runs.map((run) => {
			const mine = run.started_by === this.boot.user;
			const title = mine ? `Add to your ${run.supplier_name} run` : `Add to ${firstName(run.started_by_name)}'s ${run.supplier_name} run`;
			const lines = Number(run.lines || 0);
			const sub = lines
				? [`${lines} ${lines === 1 ? "item" : "items"}`, formatWhen(run.last_at, this.boot.today)].filter(Boolean).join(" · ")
				: "Every line undone · start it again, the receipt open to correct";
			return this.runChoice(title, sub, () => onPick(run));
		});
	}

	/**
	 * The doors that start from an item card or a search rather than + → Save — a non-stock item's
	 * "Bought it on a store run" and "Not in ERPNext?" — ask the same question + → Save does:
	 * the open runs first (this phone's current one at the top), then "A different store run".
	 * Without it every such part started a run of its own, and one trip split into several: the
	 * store, day, photo and total typed again, and the KPI counting a trip per split.
	 * With no run to offer it goes straight to a new one.
	 */
	startStoreRun(ctx) {
		if (this.reportBusy() || !this.storeRunReady()) return;
		const c = ctx || {};
		const runs = this.offeredRuns().slice(0, 3);
		// No bin, no line: openStoreRun says so before anything is asked.
		if (!runs.length || !(c.warehouse || (c.item && c.item.warehouse))) {
			this.openStoreRun(Object.assign({}, ctx, { run: null }));
			return;
		}
		sheet({
			title: "Which store run?",
			body: (body, handle) => {
				const open = (run) => {
					handle.close("action");
					this.openStoreRun(Object.assign({}, ctx, { run }));
				};
				const list = el("ul", "ee-ss-list");
				for (const row of this.runRows(runs, open)) list.appendChild(row);
				list.appendChild(this.runChoice("A different store run", `${this.storeNames()} · with its own receipt photo`, () => open(null)));
				body.appendChild(list);
			},
			actions: [{ label: "Cancel", kind: "ghost" }],
		});
	}

	/** The run this phone is adding to, while it is open and not finished here. */
	currentRun() {
		const id = this.runState.current;
		if (!id || this.runState.finished.indexOf(id) !== -1) return null;
		const run = this.runs.find((r) => r.run === id);
		return run && runIsOpen(run, this.boot.today) ? run : null;
	}

	/** Keep the server's latest word on a run (every store-run save and undo returns it). */
	noteRun(run) {
		if (!run || !run.run) return;
		const at = this.runs.findIndex((r) => r.run === run.run);
		if (at === -1) this.runs.unshift(run);
		else this.runs[at] = run;
		this.runs = this.runs.slice(0, 12);
		this.renderRunBar();
	}

	setCurrentRun(id) {
		this.runState = { current: id || null, finished: this.runState.finished.slice() };
		writeRunState(this.boot.user, this.runState);
		this.renderRunBar();
	}

	/** "Home Depot run · 2 items · $14.91 before tax   [Finish]", above every view while a run is open. */
	renderRunBar() {
		const bar = this.runBar;
		if (!bar) return;
		const run = this.currentRun();
		fill(bar);
		bar.hidden = !run;
		if (!run) return;
		const sub = Number(run.lines) > 0
			? `Receipt ${money(run.receipt_total)} with tax · press + on an item to add to it`
			: "Every line undone · press + on an item to start it again, the receipt open to correct";
		append(
			bar,
			append(el("div", "ee-ss-runbar-text"), el("span", "ee-ss-runbar-title", runSummary(run)), el("span", "ee-ss-runbar-sub", sub)),
			button("Finish", "ee-ss-btn ee-ss-btn-outline ee-ss-runbar-finish", () => this.finishRun())
		);
	}

	/** "Not in ERPNext?": the run sheet with a quick Item instead of an item, into this location — on an open run when there is one (`startStoreRun`). */
	openQuickItem(opts) {
		if (this.reportBusy()) return;
		const o = opts || {};
		this.startStoreRun({ warehouse: o.warehouse, warehouse_name: o.warehouse_name, qty: 1, newItem: { item_name: o.name || "" } });
	}

	/**
	 * The run sheet: one line of a store run. `ctx`: `{v, item, qty, run, warehouse,
	 * warehouse_name, newItem}` — `run` to add to an open run (its header comes from the server
	 * and is shown on one line), none to start one; `item` an Item payload, or `newItem` for the
	 * quick-item form.
	 *
	 * A new run's header is the store, the day bought, the receipt photo (required, sent as soon
	 * as it is taken), its total with tax (required) and its number (optional). The line is the
	 * item, how many, the price each before tax, why, and the job — or an explicit "No job: safety
	 * or shop", so a blank is a decision (POL-0602 §4.7 asks for the job). The reason starts from
	 * the item: a stocked item (one with a reorder rule) "was out", anything else is "not
	 * something we stock", and a contradiction is pointed out, not refused.
	 *
	 * A run's header is its first Posted line's (`api.stock_scan._run_head`). A run whose every
	 * line was undone (`lines` 0) has none left, so it opens as a new run's header under the same
	 * run id, prefilled with what it had (`logic.reopenedDraft`): that is how a mistyped receipt
	 * total is corrected. Finish says "Check the receipt total" when the total is well above what
	 * the lines plus tax could come to (`logic.receiptCheck`); a joined run's header shows only the
	 * lines so far against the receipt.
	 */
	openStoreRun(ctx) {
		if (this.reportBusy() || !this.storeRunReady()) return;
		const c = ctx || {};
		const v = c.v || this.view;
		const cfg = this.storeRun;
		const today = this.boot.today;
		const warehouse = c.warehouse || (c.item && c.item.warehouse) || null;
		if (!warehouse) {
			toast("Scan the bin these went into, then record the store run from there.", { kind: "info" });
			return;
		}
		const chosen = c.run && runIsOpen(c.run, today) ? c.run : null;
		// Every line undone: the run starts again, its old header prefilled to correct.
		const emptied = !!chosen && !(Number(chosen.lines) > 0);
		const run = emptied ? null : chosen;
		if (emptied && !(this.newRun && this.newRun.run === chosen.run)) {
			this.newRun = reopenedDraft(chosen, today);
		} else if (!run && !emptied && (!this.newRun || this.newRun.reopened)) {
			// A new run. A reopened run's draft is that run's, not a new one's.
			this.newRun = { run: mintRunId(), supplier: "", bought: "today", photo: "", receipt_number: "", receipt_total: "" };
		}
		const draft = run ? null : this.newRun;
		const runId = run ? run.run : draft.run;
		const last = this.lastLine && this.lastLine.run === runId ? this.lastLine : null;
		const uoms = cfg.uoms && cfg.uoms.length ? cfg.uoms : ["Unit"];
		const groups = cfg.item_groups || [];
		const s = {
			item: c.item || null,
			newItem: c.item
				? null
				: {
						item_code: "",
						item_name: (c.newItem && c.newItem.item_name) || "",
						item_group: groups[0] || "",
						stock_uom: uoms[0],
						groupTouched: false,
					},
			check: null,
			checkedKey: null,
			checkSeq: 0,
			checking: false,
			checkAgain: false,
			checkTimer: null,
			reason: last && last.reason === REASON_ONLY_THIS_JOB ? last.reason : suggestedReason(c.item ? c.item.reorder_level : 0, !c.item, c.item ? c.item.has_reorder_rule : undefined),
			reasonTouched: false,
			job: last ? last.job : this.job ? { project: this.job.project, project_name: this.job.project_name } : null,
			noJob: last ? !!last.noJob : false,
			linePhoto: "",
			uploading: false,
		};
		let handle = null;
		let closed = false;
		let quick = null;

		const headBox = el("div", "ee-ss-run-head");
		const itemTitle = el("h3", "ee-ss-section-title");
		const itemBox = el("div", "ee-ss-run-item");
		const hintBox = el("div", "ee-ss-run-hints");
		const reasonBox = el("div", "ee-ss-run-reasons");
		const jobBox = el("div", "ee-ss-run-job");
		const unitLabel = el("span", "ee-ss-qty-unit");
		const qtyField = input({
			className: "ee-ss-input ee-ss-run-qty",
			inputmode: "decimal",
			enterkeyhint: "next",
			label: "How many",
			value: plain(c.qty || 1),
		});
		const priceField = input({ inputmode: "decimal", enterkeyhint: "done", label: "Price each, before tax, as on the receipt", placeholder: "4.97" });
		const error = errorLine("ee-ss-field-error");
		const showError = (text, action) => error.show(text, action);
		const saveBtn = () => (handle ? handle.el.querySelector(".ee-ss-sheet-foot .ee-ss-btn-primary") : null);
		const blockedByCheck = () => !!(s.newItem && s.check && (s.check.exists || s.check.will_refuse));
		const refreshSave = () => {
			const btn = saveBtn();
			if (btn && !this.saving) btn.disabled = s.uploading || blockedByCheck();
		};
		const unit = () => (s.item ? s.item.stock_uom : s.newItem.stock_uom);
		const storeOf = () => {
			const id = run ? run.supplier : draft.supplier;
			if (!id) return null;
			return cfg.suppliers.find((x) => x.supplier === id) || { supplier: id, supplier_name: (run && run.supplier_name) || id };
		};
		const jobOf = () => (this.job ? { project: this.job.project, project_name: this.job.project_name } : null);

		// --- the receipt photo: shrunk, then sent at once, so Save is not a 5 MB upload ---------
		// When the photo is in, only this field is redrawn (swapped for a fresh picker in place):
		// a receipt total being typed meanwhile keeps its field, and the phone its keyboard. The
		// store and day buttons redraw only themselves, so a tap there leaves the progress bar be.
		const photoPicker = (label, current, onDone, afterDone) => {
			const wrap = el("div", "ee-ss-photo");
			// No `capture`: a phone then offers the camera AND the photo library, so a receipt
			// photographed in the store, or last night, can be used.
			const file = input({ type: "file", accept: "image/*", className: "ee-ss-file", label });
			file.hidden = true;
			const url = current();
			const status = el("p", "ee-ss-note ee-ss-photo-status");
			status.setAttribute("role", "status");
			const meter = el("div", "ee-ss-upload");
			const level = el("span", "ee-ss-upload-fill");
			meter.appendChild(level);
			meter.hidden = true;
			const pick = button(
				[icon("camera"), el("span", null, url ? "Retake" : label)],
				`ee-ss-btn ${url ? "ee-ss-btn-outline" : "ee-ss-btn-primary"} ee-ss-photo-btn`,
				() => {
					if (!s.uploading) file.click();
				}
			);
			file.addEventListener("change", async () => {
				const chosen = file.files && file.files[0];
				if (!chosen) return;
				s.uploading = true;
				pick.disabled = true;
				meter.hidden = false;
				level.style.width = "0%";
				status.textContent = "Getting the photo ready…";
				refreshSave();
				try {
					const small = await shrinkPhoto(chosen);
					status.textContent = "Sending the photo…";
					const res = await upload(small, (share) => {
						level.style.width = `${Math.round(share * 100)}%`;
					});
					onDone(res.file_url);
					status.textContent = "";
					if (!closed && wrap.parentNode) {
						const parent = wrap.parentNode;
						parent.insertBefore(photoPicker(label, current, onDone, afterDone), wrap);
						parent.removeChild(wrap);
					}
					if (!closed && afterDone) afterDone();
				} catch (e) {
					const text = (e && e.message) || "The photo did not go through. Try again.";
					status.textContent = text;
					if (needsReload(e)) showError(text, RELOAD);
				} finally {
					s.uploading = false;
					pick.disabled = false;
					meter.hidden = true;
					try {
						file.value = "";
					} catch (err) {
						/* some browsers refuse; the next choice still fires change */
					}
					refreshSave();
				}
			});
			const shot = url ? img(url, "ee-ss-photo-thumb") : null;
			append(wrap, file, shot, append(el("div", "ee-ss-photo-side"), url ? el("span", "ee-ss-photo-ok", "Receipt photo ✓") : null, pick), meter, status);
			return wrap;
		};

		// --- the header: a new run's, or the run's on one line ----------------------------------
		// Drawn once per sheet. Only the parts a tap changes redraw: the store buttons, the day
		// buttons, and the photo field once its upload is in.
		const drawHead = () => {
			fill(headBox);
			if (run) {
				const line = el("p", "ee-ss-run-line");
				const drawLine = () => {
					const photo = s.linePhoto || run.receipt_photo;
					const whose = run.started_by && run.started_by !== this.boot.user ? ` · ${firstName(run.started_by_name)}'s run` : "";
					line.textContent = `${run.supplier_name} · ${boughtLabel(run.bought, today)} · receipt ${photo ? "✓" : "missing"} · ${money(run.receipt_total)} with tax${whose}`;
				};
				drawLine();
				// Progress, not a warning: mid-run the lines are nearly always short of the receipt.
				// The "Check the receipt total" warning belongs to Finish, where it means something.
				append(
					headBox,
					line,
					el("p", "ee-ss-run-progress", `Lines so far: ${money(run.amount)} before tax, of a ${money(run.receipt_total)} receipt.`),
					photoPicker("Another photo (a long receipt)", () => s.linePhoto, (url) => (s.linePhoto = url), drawLine)
				);
				return;
			}
			const stores = el("div", "ee-ss-choices");
			stores.setAttribute("role", "radiogroup");
			const drawStores = () => {
				fill(stores);
				for (const store of cfg.suppliers) {
					stores.appendChild(
						choiceButton(store.supplier_name, draft.supplier === store.supplier, () => {
							draft.supplier = store.supplier;
							showError("");
							drawStores();
							drawHints();
						})
					);
				}
			};
			const days = el("div", "ee-ss-choices is-two");
			days.setAttribute("role", "radiogroup");
			const dayNote = el("div", "ee-ss-day-note");
			const drawDays = () => {
				fill(days);
				fill(dayNote);
				for (const [value, label] of [
					["today", "Today"],
					["yesterday", "Yesterday"],
				]) {
					days.appendChild(
						choiceButton(label, draft.bought === value, () => {
							draft.bought = value;
							drawDays();
						})
					);
				}
				if (draft.bought === "yesterday") {
					dayNote.appendChild(el("p", "ee-ss-note", "The policy asks for the same day, so the log notes it was recorded late."));
				}
			};
			drawStores();
			drawDays();
			const total = input({ inputmode: "decimal", label: "Receipt total, tax included", placeholder: "23.41", value: draft.receipt_total });
			total.addEventListener("input", () => {
				draft.receipt_total = total.value;
				showError("");
			});
			const number = input({ label: "Receipt number", placeholder: "Optional", value: draft.receipt_number, maxlength: 140 });
			number.addEventListener("input", () => {
				draft.receipt_number = number.value;
			});
			append(
				headBox,
				draft.reopened
					? el("p", "ee-ss-notice", "Every line of this run was undone. Check the receipt below, correct what was wrong, and record the lines again.")
					: null,
				field("Store", stores, null, true),
				field("Bought", days, dayNote, true),
				field("Receipt photo", photoPicker("Take the receipt photo", () => draft.photo, (url) => (draft.photo = url)), null, true),
				field("Receipt total, tax included", total),
				field("Receipt number (optional)", number)
			);
		};

		// --- the item: a summary, or the quick-item form --------------------------------------
		const drawItem = () => {
			fill(itemBox);
			itemTitle.textContent = s.item ? "What was bought" : "A part not in ERPNext";
			if (s.item) {
				const it = s.item;
				const text = append(el("div", "ee-ss-item-text"), el("h3", "ee-ss-item-name", it.item_name), el("p", "ee-ss-item-code", it.item_code));
				if (!it.is_stock_item) text.appendChild(el("span", "ee-ss-badge", "not a stock item"));
				append(itemBox, append(el("div", "ee-ss-item-head is-compact"), thumb(it), text));
				if (!it.is_stock_item) {
					itemBox.appendChild(el("p", "ee-ss-note", "Not kept in stock: the receipt records the purchase, and no stock is added."));
				}
				return;
			}
			itemBox.appendChild(quick ? quick.node : buildQuick());
		};

		const buildQuick = () => {
			const ni = s.newItem;
			const code = input({ label: "Part or model number", placeholder: "As printed on the package", value: ni.item_code, maxlength: 140 });
			const name = input({ label: "Name", placeholder: "e.g. ELBOW, 90, SOC, PVC, 2 IN", value: ni.item_name, maxlength: 140 });
			code.setAttribute("autocapitalize", "characters");
			name.setAttribute("autocapitalize", "characters");
			const group = select(groups, ni.item_group, "Group");
			const uom = select(uoms, ni.stock_uom, "Unit");
			const results = el("div", "ee-ss-check");
			results.setAttribute("aria-live", "polite");
			code.addEventListener("input", () => {
				ni.item_code = code.value;
				showError("");
				scheduleCheck();
			});
			name.addEventListener("input", () => {
				ni.item_name = name.value;
				showError("");
				scheduleCheck();
			});
			code.addEventListener("blur", () => runCheck());
			name.addEventListener("blur", () => runCheck());
			group.addEventListener("change", () => {
				ni.item_group = group.value;
				ni.groupTouched = true;
			});
			uom.addEventListener("change", () => {
				ni.stock_uom = uom.value;
				unitLabel.textContent = uom.value;
			});
			const node = append(
				el("div", "ee-ss-quick"),
				el("p", "ee-ss-sheet-text", "Not in ERPNext yet. Describe it once; Purchasing reviews every new item."),
				field(
					"Part or model number, exactly as printed",
					code,
					el("p", "ee-ss-note", "The manufacturer's number from the package. If there is none, the store's SKU from the receipt.")
				),
				field("Name", name),
				field("Group", group),
				field("Unit", uom, el("p", "ee-ss-note", "Fixed once saved: ERPNext can't change an item's unit after stock moves.")),
				results
			);
			quick = { node, code, name, group, results };
			if (ni.item_name) scheduleCheck();
			return node;
		};

		// --- the live name check: 500 ms after typing stops, and on leaving a field ------------
		const scheduleCheck = () => {
			if (s.checkTimer) clearTimeout(s.checkTimer);
			s.checkTimer = setTimeout(() => runCheck(), 500);
		};
		const runCheck = async () => {
			if (s.checkTimer) {
				clearTimeout(s.checkTimer);
				s.checkTimer = null;
			}
			const ni = s.newItem;
			if (!ni || closed) return;
			const key = JSON.stringify([ni.item_code.trim(), ni.item_name.trim()]);
			if (key === s.checkedKey) return;
			// One request at a time; a change made meanwhile is checked when it answers.
			if (s.checking) {
				s.checkAgain = true;
				return;
			}
			if (!ni.item_code.trim() && !ni.item_name.trim()) {
				s.check = null;
				s.checkedKey = key;
				drawCheck();
				refreshSave();
				return;
			}
			s.checking = true;
			const mine = ++s.checkSeq;
			try {
				const res = await call(M.CHECK_NEW_ITEM, {
					item_code: ni.item_code.trim(),
					item_name: ni.item_name.trim() || undefined,
					item_group: ni.item_group || undefined,
					stock_uom: ni.stock_uom || undefined,
				});
				if (mine === s.checkSeq && !closed && s.newItem === ni) {
					s.check = res || null;
					s.checkedKey = key;
					const suggested = res && res.suggested_group;
					if (suggested && !ni.groupTouched && groups.indexOf(suggested) !== -1 && quick) {
						ni.item_group = suggested;
						quick.group.value = suggested;
					}
					drawCheck();
				}
			} catch (e) {
				if (mine === s.checkSeq && !closed && s.newItem === ni) {
					s.check = { checked: false, error: (e && e.message) || "no answer" };
					s.checkedKey = null;
					drawCheck();
				}
			} finally {
				s.checking = false;
				refreshSave();
				if (s.checkAgain && !closed) {
					s.checkAgain = false;
					runCheck();
				}
			}
		};

		const useExisting = async (code) => {
			showError("");
			try {
				const found = await call(M.ITEM, { item_code: code, warehouse });
				if (closed) return;
				s.item = found;
				s.newItem = null;
				s.check = null;
				quick = null;
				if (!s.reasonTouched) s.reason = suggestedReason(found.reorder_level, false, found.has_reorder_rule);
				drawItem();
				drawHints();
				drawQty();
				drawReason();
				refreshSave();
			} catch (e) {
				showError((e && e.message) || "Could not open that item.", needsReload(e) ? RELOAD : undefined);
			}
		};

		const similarRow = (row) => {
			const li = el("li", "ee-ss-similar");
			append(
				li,
				append(
					el("span", "ee-ss-row-main"),
					el("span", "ee-ss-row-title", row.item_name),
					el("span", "ee-ss-row-sub", [row.item_code, row.item_group, row.stocked ? "" : "not a stock item"].filter(Boolean).join(" · "))
				)
			);
			if (row.usable) {
				li.appendChild(
					button(row.stocked ? "Use this one" : "Record against it (not stocked)", "ee-ss-btn ee-ss-btn-outline ee-ss-similar-use", () =>
						useExisting(row.item_code)
					)
				);
			} else {
				li.appendChild(el("p", "ee-ss-note", row.refusal || "This one can't be used here."));
			}
			return li;
		};

		const drawCheck = () => {
			if (!quick) return;
			const box = quick.results;
			fill(box);
			const res = s.check;
			if (!res) return;
			if (res.error) {
				box.appendChild(el("p", "ee-ss-note", `Couldn't check the name (${res.error}). You can still save: the naming check runs on save.`));
				return;
			}
			if (!res.checked) box.appendChild(el("p", "ee-ss-note", "Couldn't check the name; you can still save."));
			if (res.similar && res.similar.length) {
				box.appendChild(el("h4", "ee-ss-group-title", "Is it one of these?"));
				box.appendChild(append(el("ul", "ee-ss-list ee-ss-similar-list"), ...res.similar.map(similarRow)));
			}
			if (res.exists) {
				const ex = res.exists;
				const line = append(el("div", "ee-ss-notice ee-ss-exists"), el("p", null, `Already in ERPNext: ${ex.item_name} (${ex.item_code}).`));
				if (ex.usable) {
					line.appendChild(button(ex.stocked ? "Use it" : "Record against it (not stocked)", "ee-ss-btn ee-ss-btn-outline", () => useExisting(ex.item_code)));
				} else if (ex.refusal) {
					line.appendChild(el("p", "ee-ss-note", ex.refusal));
				}
				box.appendChild(line);
			}
			for (const finding of res.blocking || []) {
				const now = !!res.will_refuse;
				const when = now ? "This will be refused" : `From ${shortDate(res.refuse_from) || "October 1"} this will be refused`;
				box.appendChild(el("p", now ? "ee-ss-alert" : "ee-ss-notice", `${when}: ${finding.message}`));
			}
			if (res.advice && res.advice.length) {
				const tips = el("details", "ee-ss-advice");
				tips.appendChild(el("summary", null, `${res.advice.length} naming ${res.advice.length === 1 ? "tip" : "tips"}`));
				tips.appendChild(append(el("ul", "ee-ss-advice-list"), ...res.advice.map((a) => el("li", null, a.message))));
				box.appendChild(tips);
			}
		};

		// --- what to check before buying: stock elsewhere, and an order at this store ----------
		const receiveOnOrder = (line) => {
			const q = parseQty(qtyField.value, !!s.item.whole_number, s.item.stock_uom);
			if (q.problem) return showError(q.problem);
			handle.close("action");
			this.post(v, M.ADD, {
				action: "add",
				item_code: s.item.item_code,
				warehouse,
				qty: q.qty,
				purchase_order_item: line.purchase_order_item,
				scanned_code: (v && v.scannedCode) || undefined,
			});
			return undefined;
		};
		const drawHints = () => {
			fill(hintBox);
			const it = s.item;
			if (!it) return;
			// Not a job site (v1.801.0): stock there is that job's, not somewhere to look first.
			const where = splitPlaces(it.elsewhere).shop.filter((p) => Number(p.on_hand) > 0);
			if (where.length && it.is_stock_item) {
				const more = where.length > 1 ? `, and ${where.length - 1} more ${where.length === 2 ? "place" : "places"}` : "";
				hintBox.appendChild(el("p", "ee-ss-notice", `ERPNext shows ${plain(where[0].on_hand)} at ${where[0].warehouse_name}${more}. Check there before buying more.`));
			}
			const store = storeOf();
			const lines = store ? ordersAtStore(it, store) : [];
			if (lines.length && it.warehouse === warehouse) {
				const line = lines[0];
				append(
					hintBox,
					append(
						el("div", "ee-ss-notice ee-ss-po-warning"),
						el(
							"p",
							null,
							`${line.purchase_order} has ${plain(line.pending_stock_qty)} ${it.stock_uom} of these on order from ${line.supplier_name || line.supplier}. If this is that pickup, receive it on the order, or it will be received twice.`
						),
						button(`Receive on ${line.purchase_order}`, "ee-ss-btn ee-ss-btn-outline", () => receiveOnOrder(line))
					)
				);
			}
		};

		const drawQty = () => {
			unitLabel.textContent = unit() || "";
			qtyField.setAttribute("inputmode", s.item && s.item.whole_number ? "numeric" : "decimal");
		};

		// --- why, and for which job -----------------------------------------------------------
		const drawReason = () => {
			fill(reasonBox);
			const group = el("div", "ee-ss-reasons");
			group.setAttribute("role", "radiogroup");
			group.setAttribute("aria-label", "Why were these bought?");
			for (const r of cfg.reasons || []) {
				const on = s.reason === r.value;
				const row = button(
					[append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", r.value), el("span", "ee-ss-row-sub", r.hint)), on ? glyph("✓", "ee-ss-row-check") : null],
					`ee-ss-row ee-ss-reason${on ? " is-current" : ""}`,
					() => {
						s.reason = r.value;
						s.reasonTouched = true;
						if (r.value === REASON_ONLY_THIS_JOB) s.noJob = false;
						showError("");
						drawReason();
						drawJob();
					}
				);
				row.setAttribute("role", "radio");
				row.setAttribute("aria-checked", on ? "true" : "false");
				group.appendChild(row);
			}
			reasonBox.appendChild(group);
			const warning = reasonWarning(s.reason, s.item ? s.item.reorder_level : 0, !s.item, s.item ? s.item.has_reorder_rule : undefined);
			if (warning) reasonBox.appendChild(el("p", "ee-ss-notice", warning));
		};

		const drawJob = () => {
			fill(jobBox);
			const only = s.reason === REASON_ONLY_THIS_JOB;
			if (only) s.noJob = false;
			const said = s.job ? `Job: ${s.job.project_name || s.job.project}` : s.noJob ? "No job: safety or shop" : "No job chosen yet";
			const pick = button([icon("job"), el("span", null, s.job ? "Change the job" : "Pick the job")], "ee-ss-btn ee-ss-btn-outline", () =>
				this.pickJob({
					reason: "store_run",
					then: () => {
						s.job = jobOf();
						s.noJob = false;
						showError("");
						drawJob();
					},
				})
			);
			append(jobBox, el("p", `ee-ss-run-job-state${s.job || s.noJob ? " is-set" : ""}`, said), pick);
			if (only) {
				jobBox.appendChild(el("p", "ee-ss-note", "Bought only for this job, so the job is needed."));
			} else {
				const none = button("No job: safety or shop", `ee-ss-btn ee-ss-btn-ghost ee-ss-nojob${s.noJob ? " is-on" : ""}`, () => {
					s.noJob = true;
					s.job = null;
					showError("");
					drawJob();
				});
				none.setAttribute("aria-pressed", s.noJob ? "true" : "false");
				jobBox.appendChild(none);
			}
		};

		// --- Save to the run -------------------------------------------------------------------
		const go = () => {
			showError("");
			if (s.uploading) return showError("Wait for the photo to finish sending.");
			const store = storeOf();
			if (!store) return showError("Pick the store.");
			const photo = run ? s.linePhoto || run.receipt_photo : draft.photo;
			if (!photo) return showError("Take the receipt photo first.");
			let total = null;
			if (!run) {
				const t = validTotal(draft.receipt_total);
				if (t.problem) return showError(t.problem);
				total = t.total;
			}
			let itemArgs;
			let uom;
			if (s.item) {
				itemArgs = { item_code: s.item.item_code };
				uom = s.item.stock_uom;
			} else {
				const ni = s.newItem;
				if (!ni.item_code.trim()) return showError("Enter the part or model number, exactly as printed.");
				if (!ni.item_name.trim()) return showError("Enter a name for the item.");
				if (s.check && s.check.exists) return showError(`${s.check.exists.item_code} is already in ERPNext. Use it instead.`);
				if (s.check && s.check.will_refuse) return showError("This part number or name would be refused. Change it first.");
				itemArgs = {
					new_item: { item_code: ni.item_code.trim(), item_name: ni.item_name.trim(), item_group: ni.item_group, stock_uom: ni.stock_uom },
				};
				uom = ni.stock_uom;
			}
			const q = parseQty(qtyField.value, !!(s.item && s.item.whole_number), uom);
			if (q.problem) return showError(q.problem);
			const price = validPrice(priceField.value);
			if (price.problem) return showError(price.problem);
			if (!s.reason) return showError("Pick why these were bought.");
			if (!s.job && (s.reason === REASON_ONLY_THIS_JOB || !s.noJob)) {
				// No job and no "No job" decision: ask for the job rather than refuse the tap.
				this.pickJob({
					reason: "store_run",
					then: () => {
						s.job = jobOf();
						s.noJob = false;
						drawJob();
					},
				});
				return undefined;
			}
			const job = s.job;
			const noJob = !job;
			const args = Object.assign(
				{
					action: "store_run",
					run: runId,
					supplier: store.supplier,
					warehouse,
					qty: q.qty,
					rate: price.rate,
					reason: s.reason,
					receipt_photo: photo,
					bought: run ? (boughtLabel(run.bought, today) === "yesterday" ? "yesterday" : "today") : draft.bought,
					receipt_number: run ? run.receipt_number || undefined : (draft.receipt_number || "").trim() || undefined,
					receipt_total: run ? run.receipt_total : total,
					project: job ? job.project : undefined,
					no_job: noJob ? 1 : 0,
					scanned_code: (v && v.scannedCode) || undefined,
					// The page's own day: a page left open overnight is told to reload (`_stale_page`).
					page_today: today || undefined,
				},
				itemArgs
			);
			this.post(v, M.STORE_RUN, args, {
				button: saveBtn(),
				showError,
				isOpen: () => !closed,
				onDone: () => handle.close("action"),
				after: (result) => this.afterStoreRun(args, result, { job, noJob }),
			});
			return undefined;
		};

		const reopenedStore = draft && draft.reopened ? storeOf() : null;
		handle = sheet({
			title: run ? `Add to the ${run.supplier_name} run` : reopenedStore ? `Start the ${reopenedStore.supplier_name} run again` : "Bought on a store run",
			full: true,
			className: "ee-ss-run-sheet",
			initialFocus: "sheet",
			body: (body) =>
				append(
					body,
					headBox,
					itemTitle,
					itemBox,
					hintBox,
					field("How many", append(el("div", "ee-ss-qty-row"), qtyField, unitLabel)),
					field("Price each, before tax, as on the receipt", priceField),
					el("h3", "ee-ss-section-title", "Why"),
					reasonBox,
					el("h3", "ee-ss-section-title", "Job"),
					jobBox,
					el("p", "ee-ss-note", `Location: ${c.warehouse_name || (c.item && c.item.warehouse_name) || warehouse}`),
					error.node
				),
			actions: [
				{ label: "Save to the run", kind: "primary", large: true, close: false, onClick: go },
				{ label: "Cancel", kind: "ghost" },
			],
			onClose: () => {
				closed = true;
				if (s.checkTimer) clearTimeout(s.checkTimer);
				s.checkSeq += 1;
			},
		});
		drawHead();
		drawItem();
		drawHints();
		drawQty();
		drawReason();
		drawJob();
		refreshSave();
	}

	/**
	 * A store-run line is in. The run becomes this phone's current one (the bar), the next line
	 * of it starts from this one's reason and job, and a save made from a location or a search
	 * goes on to the item at its bin with its new on-hand. "Only for this job" then offers to
	 * take the parts to the job now, which is the default: left in the bin, parts that went to
	 * the job would read as shelf stock.
	 */
	afterStoreRun(args, result, line) {
		const run = result && result.run;
		if (run) {
			if (this.newRun && this.newRun.run === run.run) this.newRun = null;
			this.noteRun(run);
			this.setCurrentRun(run.run);
		}
		this.lastLine = { run: args.run, reason: args.reason, job: (line && line.job) || null, noJob: !!(line && line.noJob) };
		const fresh = result && result.item;
		const cur = this.view;
		const onIt = !!fresh && cur.name === "item" && cur.item.item_code === fresh.item_code && cur.item.warehouse === fresh.warehouse;
		if (fresh && fresh.warehouse && !onIt) this.showItem(fresh);
		const posted = result && !result.repeated && result.log && result.log.status === "Posted";
		if (posted && args.reason === REASON_ONLY_THIS_JOB && args.project && fresh && fresh.is_stock_item) {
			this.offerTakeNow(args, fresh, line && line.job);
		}
	}

	/** "Take 3 Unit to <job> now?" after a line bought only for that job. Take is the default. */
	async offerTakeNow(args, item, job) {
		if (this.reportBusy()) return;
		const name = (job && (job.project_name || job.project)) || args.project;
		const amount = `${plain(args.qty)} ${item.stock_uom || ""}`.trim();
		const ok = await ask({
			title: `Take ${amount} to ${name} now?`,
			body: "They were bought only for this job. Taking them now charges them to it; left in the bin they would read as stock on the shelf.",
			ok: "Take them now",
			okKind: "take",
			okGlyph: "−",
			cancel: "Leave them in the bin",
		});
		if (!ok) return;
		const cur = this.view;
		const target = cur.name === "item" && cur.item.item_code === item.item_code && cur.item.warehouse === item.warehouse ? cur : { name: "item", item };
		this.post(target, M.TAKE, {
			action: "take",
			item_code: item.item_code,
			warehouse: item.warehouse,
			qty: args.qty,
			project: args.project,
		});
	}

	/** The run bar's Finish: what was recorded, against the paper total, and where the receipt goes. */
	finishRun() {
		if (this.reportBusy()) return;
		const run = this.currentRun();
		if (!run) return;
		const mine = this.recent.filter((r) => r.store_run === run.run && r.status === "Posted");
		sheet({
			title: `Finish the ${run.supplier_name} run`,
			body: (body) => {
				if (mine.length) {
					body.appendChild(
						append(
							el("ul", "ee-ss-run-lines"),
							...mine.map((r) => el("li", null, `${logHeadline(r)} · ${r.item_name}${r.rate ? ` · ${money(r.rate)} each` : ""}`))
						)
					);
				}
				const lines = Number(run.lines || 0);
				const gap = Number(run.receipt_total || 0) - Number(run.amount || 0);
				// Well above the lines plus tax: a line not recorded yet, or a mistyped total, which
				// would otherwise sit on every receipt of the run and in the KPI as said.
				const check = receiptCheck(run.receipt_total, run.amount);
				append(
					body,
					el("p", "ee-ss-sheet-text", `${lines} ${lines === 1 ? "line" : "lines"} recorded, ${money(run.amount)} before tax.`),
					el("p", "ee-ss-sheet-text", `Receipt total with tax: ${money(run.receipt_total)}.`),
					check
						? append(
								el("div", "ee-ss-notice ee-ss-receipt-check"),
								el("p", null, `Check the receipt total. ${money(run.receipt_total)} is more than these lines with tax: ${money(run.amount)} before tax is about ${money(check.low)}–${money(check.high)} with tax.`),
								el("p", null, `If something on the receipt is not recorded yet, tap Keep adding and add it. ${RESTART_RUN}`)
							)
						: gap > 0.005
							? el("p", "ee-ss-note", `The difference, ${money(gap)}, is the tax and anything on the receipt not recorded yet.`)
							: null,
					gap < -0.005 ? el("p", "ee-ss-notice", "The lines add up to more than the receipt total. Check the prices, or tell Purchasing.") : null,
					el("p", "ee-ss-notice", "Hand the paper receipt to Accounting within 2 business days (POL-0602 §4.7).")
				);
			},
			actions: [
				{ label: "Done", kind: "primary", large: true, onClick: () => this.markRunFinished(run.run) },
				{ label: "Keep adding", kind: "ghost" },
			],
		});
	}

	markRunFinished(id) {
		const finished = this.runState.finished.indexOf(id) === -1 ? this.runState.finished.concat([id]).slice(-20) : this.runState.finished;
		this.runState = { current: this.runState.current === id ? null : this.runState.current, finished };
		writeRunState(this.boot.user, this.runState);
		this.renderRunBar();
		toast("Run finished. Don't forget the paper receipt.", { kind: "ok" });
	}

	// -----------------------------------------------------------------------
	// Report a problem (the capture panel, WI-079)
	// -----------------------------------------------------------------------

	/**
	 * Open the capture panel over whatever is on screen, as the kiosk's Settings row does
	 * (`kiosk/settings.js`). Through the `window.ee_capture` global only: this bundle may not
	 * import the recorder (tests/test_feedback_capture_surface.py).
	 *
	 * The panel pushes and removes its OWN history entry and answers the phone's Back itself —
	 * "Discard this report?" before a typed report is thrown away — so this page adds no marker
	 * for it and stands aside while it is open (`onPopState`). Two things are settled first:
	 *  - a lookup still loading is dropped: its screen would be drawn under the form, and its
	 *    history entry pushed on top of the form's own;
	 *  - a sheet's marker still waiting for that lookup is stepped back over (`nav.whenQuiet`),
	 *    so the form's entry sits on a screen of ours.
	 * And from the tap until the form has closed, the page opens nothing and goes nowhere
	 * (`reportBusy`): the form downloads on first use, and on a slow connection the page is
	 * still there to tap in the meantime.
	 */
	openReport() {
		if (this.report || this.reportWanted || sheetDepth() || this.scanner) return;
		const capture = window.ee_capture;
		if (!capture || typeof capture.open !== "function") {
			// The recorder never loaded (the button is hidden then; this is its Try again).
			toast("The report form is not on this page. Reload the page, then try again.", {
				kind: "error",
				actionLabel: RELOAD.label,
				onAction: RELOAD.onClick,
			});
			return;
		}
		this.reportWanted = true;
		++this.seq;
		this.reportBtn.setAttribute("aria-busy", "true");
		// Back un-wanted an earlier tap's form while it was still loading: that one is wanted
		// again. A second open() would be answered with the same panel, and the first answer,
		// no longer wanted, would close it.
		if (this.reportLoading) return;
		this.reportLoading = true;
		const settle = () => {
			const wanted = this.reportWanted;
			this.reportWanted = false;
			this.reportLoading = false;
			this.reportBtn.removeAttribute("aria-busy");
			return wanted;
		};
		this.nav.whenQuiet(() => {
			if (!this.reportWanted) {
				settle();
				return;
			}
			let opening;
			try {
				// open() reports a failed load by rejecting; a throw is caught the same way.
				opening = Promise.resolve(capture.open({ surface: "web" }));
			} catch (e) {
				opening = Promise.reject(e);
			}
			opening.then(
				(handle) => {
					const wanted = settle();
					if (!handle) return;
					if (!wanted || sheetDepth() || this.scanner) {
						// Not to be kept: Back was pressed while it loaded, or a sheet or the camera
						// opened under it after all (every door here checks `reportBusy`, so one that
						// forgot to). A sheet under the form keeps its keys — the camera's code box
						// takes every letter typed into the form — and its marker sits under the
						// form's entry. Closing the form removes that entry again (capture/panel.js)
						// and leaves the sheet, its marker and the screen exactly as they were.
						if (typeof handle.close === "function") handle.close();
						return;
					}
					this.report = handle;
					const done = () => {
						if (this.report === handle) this.report = null;
					};
					if (handle.closed && typeof handle.closed.then === "function") handle.closed.then(done, done);
					else done();
				},
				() => {
					if (settle()) this.reportFailed();
				}
			);
		});
	}

	/** The form did not open: say what to do, with the one thing that helps. */
	reportFailed() {
		toast("The report form did not open. Check your signal, then tap Try again.", {
			kind: "error",
			actionLabel: "Try again",
			onAction: () => this.openReport(),
		});
	}

	/** The report form is open over the page, so Back is its to answer (capture/panel.js). */
	reportOpen() {
		try {
			const capture = window.ee_capture;
			if (capture && typeof capture.isOpen === "function") return !!capture.isOpen();
		} catch (e) {
			/* a broken recorder is a closed form */
		}
		return !!this.report;
	}

	/**
	 * The report form is on its way or open, so the page opens no sheet and starts no
	 * navigation: every door on it checks this (the scanner gun's `onWedgeKey` included). Under
	 * the form, a sheet would keep acting on keys — the camera moves focus into its code box on
	 * every letter, Escape and Tab reach the sheet — and a screen that landed would write its
	 * history entry where the form's own is. Back while it loads still works (`onPopState`) and
	 * un-wants it.
	 */
	reportBusy() {
		return this.reportWanted || this.reportOpen();
	}

	/**
	 * What a report from this page says about it, beside the recorder's own rings: codes and
	 * counts only. No item or supplier names, quantities or jobs — a report is read by people
	 * who never saw the shelf, and the page has no cost or price to leak.
	 */
	registerCaptureState() {
		try {
			const capture = window.ee_capture;
			if (!capture || typeof capture.registerCaptureState !== "function") return;
			capture.registerCaptureState(() => {
				const v = this.view;
				const here = this.here();
				return {
					stock_scan: {
						view: v.name,
						warehouse: here ? here.warehouse : null,
						item_code: v.item ? v.item.item_code : null,
						back_depth: this.back.length,
						history_entries: this.nav.trail.length,
						sheets_open: sheetDepth(),
						saving: this.saving,
						retries_kept: this.pending.size,
						job_picked: !!this.job,
						// A store run on this phone: open or not, and how many lines. Never the store
						// or a price: a report is read by people who never saw the receipt.
						run_open: !!this.currentRun(),
						run_lines: this.currentRun() ? Number(this.currentRun().lines || 0) : 0,
						build: this.boot.build || null,
					},
				};
			});
		} catch (e) {
			/* a report is a convenience; the page is not */
		}
	}

	// -----------------------------------------------------------------------
	// Search
	// -----------------------------------------------------------------------

	/**
	 * One search box. With a location open it finds items there (and their quantity here);
	 * with none it finds locations and items. `opts.addHere` is the "Add an item here" door.
	 * `opts.locationsOnly` + `opts.onLocation` pick a location for "Where is it?".
	 */
	openSearch(opts) {
		if (this.reportBusy()) return;
		const o = opts || {};
		const here = o.locationsOnly ? null : this.here();
		const wantLocations = !here;
		const wantItems = !o.locationsOnly;
		const field = input({
			placeholder: o.locationsOnly ? "Location name" : here ? "Item name or code" : "Item or location",
			label: "Search",
			enterkeyhint: "search",
			type: "search",
		});
		const status = el("p", "ee-ss-search-status", "Type a few letters.");
		status.setAttribute("role", "status");
		const setStatus = (text, isError) => {
			status.textContent = text || "";
			status.classList.toggle("is-error", !!isError);
		};
		const results = el("div", "ee-ss-results");
		let handle = null;
		let seq = 0;
		let timer = null;
		let lastItems = [];

		const pickItem = (row) => {
			handle.close("action");
			if (here) this.openItem(row.item_code, here.warehouse, {});
			else this.openItem(row.item_code, null, {});
		};
		const pickLocation = (row) => {
			handle.close("action");
			if (o.onLocation) o.onLocation(row);
			else this.openLocation(row.warehouse, {});
		};

		const itemRow = (row) => {
			const qty = here ? row.on_hand_here : row.on_hand_total;
			const sub = append(el("span", "ee-ss-row-sub"), row.item_code);
			if (!row.is_stock_item) append(sub, " ", el("span", "ee-ss-badge", "not tracked"));
			// The total is the shop's (v1.801.0); what is out on jobs is said beside it.
			if (!here && Number(row.on_job_sites) > 0) append(sub, " ", el("span", "ee-ss-badge", `${plain(row.on_job_sites)} on job sites`));
			// ... and what is on the Project Shelf, bought for a job (v1.817.0).
			if (!here && Number(row.on_project_shelf) > 0) append(sub, " ", el("span", "ee-ss-badge", `${plain(row.on_project_shelf)} for jobs`));
			return append(
				el("li"),
				button(
					[
						thumb(row),
						append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", row.item_name), sub),
						row.is_stock_item
							? append(el("span", `ee-ss-row-qty${qty > 0 ? "" : " is-zero"}`), el("strong", null, plain(qty || 0)), el("span", null, here ? "here" : "on hand"))
							: null,
					],
					"ee-ss-row",
					() => pickItem(row)
				)
			);
		};
		// "Add an item here" with store runs on: a part that is not in ERPNext at all is recorded
		// as bought on a store run, with a quick Item (POL-0602 §4.8). Offered under the results
		// and when nothing matches, never before a search: search first, so no duplicate is made.
		const newItemDoor = (query) => {
			if (!(o.addHere && here && this.storeRunReady())) return null;
			if (!this.storeRun.can_create_items) {
				return el("p", "ee-ss-note", "Not in ERPNext? Ask Purchasing to add it, then record the purchase here.");
			}
			return button([glyph("+"), el("span", null, "Not in ERPNext? Record it as bought on a store run")], "ee-ss-linkbtn ee-ss-newitem-door", () => {
				handle.close("action");
				this.openQuickItem({ warehouse: here.warehouse, warehouse_name: here.warehouse_name, name: query });
			});
		};
		const locationRow = (row) =>
			append(
				el("li"),
				button(
					[
						icon("pin", "ee-ss-row-icon"),
						append(el("span", "ee-ss-row-main"), el("span", "ee-ss-row-title", row.warehouse_name), row.trail ? el("span", "ee-ss-row-sub", row.trail) : null),
						icon("next", "ee-ss-row-go"),
					],
					"ee-ss-row",
					() => pickLocation(row)
				)
			);

		const run = async (query) => {
			const mine = ++seq;
			if (!query) {
				fill(results);
				setStatus("Type a few letters.");
				return;
			}
			setStatus("Searching…");
			try {
				const [locations, items] = await Promise.all([
					wantLocations ? call(M.SEARCH_LOCATIONS, { query }) : Promise.resolve([]),
					wantItems ? call(M.SEARCH_ITEMS, { query, warehouse: here ? here.warehouse : undefined }) : Promise.resolve([]),
				]);
				if (mine !== seq) return;
				lastItems = items || [];
				fill(results);
				if (locations && locations.length) {
					if (wantItems) results.appendChild(el("h3", "ee-ss-group-title", "Locations"));
					results.appendChild(append(el("ul", "ee-ss-list"), ...locations.map(locationRow)));
				}
				if (lastItems.length) {
					if (wantLocations) results.appendChild(el("h3", "ee-ss-group-title", "Items"));
					results.appendChild(append(el("ul", "ee-ss-list"), ...lastItems.map(itemRow)));
				}
				const door = newItemDoor(query);
				if (door) results.appendChild(door);
				setStatus((locations && locations.length) || lastItems.length ? "" : `Nothing matches "${query}".`);
			} catch (e) {
				if (mine === seq) setStatus((e && e.message) || "Search failed. Try again.", true);
			}
		};

		field.addEventListener("input", () => {
			if (timer) clearTimeout(timer);
			timer = setTimeout(() => run(field.value.trim()), SEARCH_DEBOUNCE_MS);
		});
		field.addEventListener("keydown", async (ev) => {
			if (ev.key !== "Enter") return;
			ev.preventDefault();
			// Enter answers now. A search still waiting out its debounce must not fire afterwards
			// and write over what Enter found.
			if (timer) clearTimeout(timer);
			timer = null;
			const query = field.value.trim();
			if (!query) return;
			// An exact code typed or wedged in goes straight there, like a scan.
			const exact = lastItems.find((r) => String(r.item_code).toLowerCase() === query.toLowerCase());
			if (exact && !o.locationsOnly) {
				pickItem(exact);
				return;
			}
			if (o.locationsOnly) {
				run(query);
				return;
			}
			seq += 1; // ... nor may a search already in flight
			setStatus("Looking up…");
			const res = await this.resolve(query, { quiet: true });
			if (!res) {
				// A newer lookup or a navigation took over; do not leave "Looking up…" behind.
				if (status.textContent === "Looking up…") setStatus("");
				return;
			}
			if (res.kind === "location" || res.kind === "item") handle.close("action");
			// No answer at all (no signal, signed out, a crash) is said as that, never as "no match".
			else if (res.kind === "error") setStatus(res.message, true);
			else setStatus(res.message || `Nothing matches "${query}".`);
		});

		handle = sheet({
			title: o.locationsOnly ? "Which location?" : o.addHere && here ? `Add an item to ${here.warehouse_name}` : here ? `Find an item at ${here.warehouse_name}` : "Search",
			full: true,
			initialFocus: field,
			body: (body) => append(body, append(el("div", "ee-ss-search-field"), field), status, results),
			onClose: () => {
				if (timer) clearTimeout(timer);
				seq += 1;
			},
		});
	}

	// --- Item with no location: "Where is it?" -------------------------------------------

	renderFree(v) {
		const item = v.item;
		const view = el("section", "ee-ss-view ee-ss-item");
		append(view, this.backLink(), this.itemHeader(item));
		if (item.blocked) {
			const notice = el("p", "ee-ss-notice", item.blocked);
			notice.setAttribute("role", "note");
			view.appendChild(notice);
			return view;
		}
		view.appendChild(el("h3", "ee-ss-section-title", "Where is it?"));
		const places = item.elsewhere || [];
		if (places.length) {
			const list = el("ul", "ee-ss-list");
			for (const place of places) {
				const row = button(
					[
						icon("pin", "ee-ss-row-icon"),
						append(
							el("span", "ee-ss-row-main"),
							el("span", "ee-ss-row-title", place.warehouse_name),
							el("span", "ee-ss-row-sub", placeAmount(place, item.stock_uom)),
							// Not the shop's (v1.817.0): bought for a job, and which.
							place.project_shelf ? el("span", "ee-ss-row-sub", `Bought for a job${shelfJobsText(place.jobs) ? `: ${shelfJobsText(place.jobs)}` : ""}`) : null
						),
						icon("next", "ee-ss-row-go"),
					],
					"ee-ss-row",
					() => this.openItem(item.item_code, place.warehouse, { code: v.scannedCode, row })
				);
				list.appendChild(append(el("li"), row));
			}
			view.appendChild(list);
		} else {
			view.appendChild(el("p", "ee-ss-note", "None on hand anywhere yet."));
		}
		view.appendChild(
			button([icon("pin"), el("span", null, "Another location…")], "ee-ss-btn ee-ss-btn-outline", () =>
				this.openSearch({
					locationsOnly: true,
					onLocation: (loc) => this.openItem(item.item_code, loc.warehouse, { code: v.scannedCode }),
				})
			)
		);
		return view;
	}
}
