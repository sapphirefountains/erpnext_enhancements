// Bin Manager (v1.693.0, ER-2026-1320545, TASK-2026-02827): one bin's items on a PC, without
// scanning. The stock lead picks a bin and sees every item there with its quantity, and from there
// changes a quantity (a Stock Reconciliation: a count correction, never a Material Issue), moves an
// item to another bin, unassigns it (with stock still there: Move or Send to boneyard first), adds
// an existing item, or creates a new one already on the bin. Every save writes a Stock Scan Log row
// and can be undone from the page, as on /stock-scan, whose endpoints this calls:
//
//   bin_assignments.set_count / move_to / send_to_boneyard / unassign / assign   (PR 1, v1.689.0)
//   bin_assignments.create_and_assign, bin_assignments.manager_boot             (this page)
//   bin_assignments.create_item                     (v1.894.0, New item with no bin chosen)
//   api.stock_scan.get_location / get_recent / search_items / check_new_item / undo
//
// NEW ITEM (v1.894.0, the operations manager, 2026-12-09: "We need an add item to the database button in the
// BIN Manager"; Option A) is on every screen, beside the tabs, and on a bin beside Add existing item. The bin
// is optional: opened at a bin it starts on that bin, anywhere else on none. With a bin the save is
// create_and_assign as before; with none, create_item makes the Item alone. A create onto another bin opens
// that bin (one history entry), and on the bin the new item's count opens straight away, as a second dialog
// the person may close.
//
// The decisions (routes, which buttons show, the make-home box, each request) are pure:
// public/js/bin_manager/logic.js, and the screen state and server calls are the controller,
// public/js/bin_manager/controller.js, both in bin_manager.bundle.js (window.sf_bin_manager) and run
// under node by scripts/test_bin_manager.mjs. This file draws and wires.
//
// SCREENS, each its own history entry (never break Back/Forward):
//
//   /desk/bin-manager               the picker: every bin, filterable, with its counts
//   /desk/bin-manager/<warehouse>   one bin: its items, the actions, and this bin's recent saves
//   /desk/bin-manager?warehouse=X   a deep link: opens X in place of the picker entry
//
// and since v1.812.0 (the operations manager, 2026-11-12: "more filters and different views... by Project which items
// are at the Job Site"):
//
//   /desk/bin-manager/by-project             the jobs with material on the Project Shelf or at a site
//   /desk/bin-manager/by-project/<project>   one job: its shelf and its site, and moves between them
//   /desk/bin-manager/job-sites              every job site with its job, item count and value
//   /desk/bin-manager/problems               assigned but empty, stock with no assignment, stock still
//                                            held for a finished job
//
// The four tabs are routes, so each is one history entry. The picker's FILTERS (what is typed, the
// kind of place, a job, an item, a quick filter) are written into the picker's own address in place
// (?kind=job_site&project=PRJ-00597, history.replaceState): a filter is never a history entry, and
// Back from a bin lands on the picker as it was left, read back out of the address like a deep link.
// What each view shows is public/js/bin_manager/views.js; its numbers are bin_views.py's.
//
// Picking a bin is one frappe.set_route; Back is the browser's and lands on the picker; Forward lands
// on the bin. Dialogs (frappe.ui.Dialog) push nothing, and the router closes an open one on any route
// change (router.set_history -> frappe.ui.hide_open_dialog), so Back with a dialog open closes it and
// returns to the picker. frappe.route_options is read on every show (the address's query lands there
// too since v16.50), never location.search.
//
// WHO SEES WHAT comes from the server (manager_boot), never a role list here: assign, unassign, keep,
// boneyard, new item and "make it the item's bin" need the bin-assignment gate (can_manage); a count
// needs Stock Reconciliation create and submit (can_count); a move needs Stock Entry create and
// submit (can_move); New item needs Item create too. The boneyard is read by the server from
// Inventory Scanner Settings: the page never reads a Settings Single. A refusal is the server's own
// sentence, shown inline in the dialog that asked.
//
// Every request goes through sf_kit.call(..., { quiet: true }), so Frappe's own dialogs never cover
// the page. The CSS is this folder's bin_manager.css, every selector under .bm- (a Desk Page's
// stylesheet is global once loaded).

frappe.pages["bin-manager"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Bin Manager"),
		single_column: true,
	});
	wrapper.bin_manager = new BinManagerPage(page, wrapper);
};

frappe.pages["bin-manager"].on_page_show = function (wrapper) {
	if (wrapper.bin_manager) wrapper.bin_manager.route_changed();
};

const BM_ASSETS = ["sf_kit.bundle.js", "sf_kit.bundle.css", "bin_manager.bundle.js"];
// The reorder boxes (v1.725.0): asked for apart from the page's own files, and optional. A page whose
// copy of them did not load shows no Reorder column and works as before.
const BM_REORDER_ASSETS = ["reorder_levels.bundle.js", "reorder_levels.bundle.css"];
// The person's own switch for the Reorder column (TASK-2026-02920): off until they turn it on, and kept for
// good in the same per-user store as the planners' saved views (api/planner_views_prefs.py).
const BM_REORDER_PREF = "erpnext_enhancements.api.planner_views_prefs.set_show_reorder";
const BM_PAGE = "bin-manager";
// The Reorder Board (v1.730.0): buyers pick reorders from it now that ERPNext no longer raises them on its own, and
// a bin or a count is where a shortage is seen. The link shows only to the roles that may open that page
// (BOARD_ROLES in inventory_enhancements/reorder_board.py, which tests/test_bin_manager.py pins this list to). The
// page is gated on the server too: this only keeps a link that ends in "no permission" off the screen. The check is
// the Desk's own (frappe.user), never a read of a Settings Single.
const BM_BOARD_ROUTE = "reorder-board";
// The Warehouse Map (v1.818.0): the same roles as this page, so the link is shown to everyone here.
const BM_MAP_ROUTE = "warehouse-map";
const BM_BOARD_ROLES = ["Purchase Manager", "Purchase User", "Stock Manager", "System Manager"];
// The Warehouse Transactions report (v1.831.0): a bin's movements, a job's, or the picker's job or item. Shown
// only to a person the Desk says may open the report (frappe.boot.allowed_reports, the same dict the Desk's
// own report links are built from), and only when the bundle has transactions_route (an older copy in a tab
// open across a deploy draws the page without the link). The route is the pure module's.
const BM_TRANSACTIONS_REPORT = "Warehouse Transactions";
const BM_SEARCH_DELAY_MS = 250;
// A count at the Project Shelf names its jobs (v1.843.0): drawn only from a bundle at this level or newer
// (bin_manager.bundle.js VERSION), so a tab holding an older copy across the deploy counts as it always did
// and the server's default names the jobs. scripts/test_bin_manager.mjs holds the two numbers equal.
// 5 since v1.856.0: the shelf is a set of locations (the bays), and the count's split is drawn at every one.
// The bundle has moved past it since; scripts/test_bin_manager.mjs holds it at or below the bundle's VERSION.
const BM_SPLIT_LEVEL = 5;
// New item from every screen, the bin optional (v1.894.0): the dialog saves through the controller's
// create_item, which a copy of the bundle below this level does not have. Such a copy (a tab open across the
// deploy) keeps the bin's own New item as it was, and every other screen says to reload instead of drawing a
// button that would throw. scripts/test_bin_manager.mjs holds this at or below the bundle's VERSION.
const BM_CREATE_LEVEL = 6;
// Add item here and Used on the job (v1.937.0, ER-2026-1360795): the Project Shelf, the boneyard and a job site
// get a door of their own, saved through /stock-scan's add, move_here and take. A copy of the bundle below this
// level (a tab open across the deploy) draws neither button, and the bin works as it did.
// scripts/test_bin_manager.mjs holds this equal to the bundle's VERSION.
const BM_ADD_LEVEL = 7;

class BinManagerPage {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.$root = $('<div class="bm-app"></div>').appendTo(page.main);
		this.sf = null;
		this.bm = null;
		this.ctl = null;
		this.drawn = "";
		this._route_timer = null;
		this.reorder = null; // the reorder editor (public/js/reorder_levels), once its bundle is here
		this.reorder_for = null; // the location object the editor last read the rules for
		this.reorder_pref = null; // the person's switch once they have used it here; until then the boot's
		this.reorder_saving = false; // a request storing the switch is in flight (remember_reorder sends one at a time)
		this.reorder_want = null; // the latest choice to store
		this.redraw_after_blur = false; // a table redraw is waiting for a reorder box to be left
		// v16's frappe.require calls back even when a file failed to load (assets.js "resolve even on
		// error"), so both globals are checked; a page without them says so instead of waiting.
		this.ready = new Promise((resolve) => frappe.require(BM_ASSETS, resolve)).then(() => {
			this.sf = window.sf_kit && window.sf_kit.state ? window.sf_kit : null;
			// `views` came with v1.812.0: a copy of the bundle without it cannot draw this page.
			this.bm = window.sf_bin_manager && window.sf_bin_manager.Controller && window.sf_bin_manager.views ? window.sf_bin_manager : null;
			if (this.sf && this.bm) this.ctl = new this.bm.Controller(this.env());
		});
		// The reorder boxes are not part of `ready`: the bins draw as soon as the page's own files are here, and
		// the Reorder column joins them when its bundle arrives (a slow or failed bundle holds nothing up).
		this.ready.then(() => this.load_reorder_bundle());
		page.set_secondary_action(__("Refresh"), () => this.ctl && this.ctl.refresh(), "refresh");
		this.bind();
		// A bay, shelf or bin made on the Warehouse Map (v1.820.0) is one this page has not read: its list of
		// bins is read again the next time the list is shown, as after one of this page's own saves.
		$(document).on("sf-warehouses-changed", () => {
			if (this.ctl && this.ctl.state) this.ctl.state.boot_stale = true;
		});
	}

	env() {
		return {
			call: (method, args, opts) => this.sf.call(method, args, opts),
			get_route: () => frappe.get_route(),
			set_route: (route, replace) => {
				// A filter still waiting to be written belongs to the entry being left.
				this.flush_query();
				if (replace) frappe.route_flags.replace_route = true;
				frappe.set_route(route);
				// Read by push_state, which has already run; left set, the next screen would replace too.
				delete frappe.route_flags.replace_route;
			},
			route_options: () => frappe.route_options,
			clear_route_options: () => {
				frappe.route_options = null;
			},
			history_state: () => window.history.state,
			tag_state: (tag) => {
				try {
					window.history.replaceState(Object.assign({}, window.history.state, tag), "");
				} catch (e) {
					// Untagged: "All bins" pushes the picker instead of stepping back, and Back still works.
				}
			},
			history_back: () => {
				this.flush_query();
				window.history.back();
			},
			replace_query: (query) => this.replace_query(query),
			render: () => this.render(),
			now: () => Date.now(),
			random: () => Math.random(),
		};
	}

	// The picker's filters into its own address, in place: no history entry. A moment later rather than
	// at once, because typing in the search box changes them on every key and Safari refuses more than
	// 100 history writes in 30 seconds. Only ever written onto the picker's own address.
	replace_query(query) {
		this._query = query;
		clearTimeout(this._query_timer);
		this._query_timer = setTimeout(() => this.flush_query(), 250);
	}

	flush_query() {
		clearTimeout(this._query_timer);
		this._query_timer = null;
		if (this._query === undefined || this._query === null) return;
		const query = this._query;
		this._query = null;
		const route = frappe.get_route() || [];
		if (route[0] !== BM_PAGE || route.length !== 1) return;
		// Written, never read: the filters come in through frappe.route_options (controller.show), which
		// the router fills from the address on every route change.
		try {
			window.history.replaceState(window.history.state, "", window.location.pathname + query + window.location.hash);
		} catch (e) {
			// The filters still work; only the address is a step behind.
		}
	}

	// The reorder boxes (v1.725.0): the shared editor, once its bundle has arrived, wired to this page's
	// root. Everything about them is optional: with no bundle there is no Reorder column.
	load_reorder_bundle() {
		new Promise((resolve) => {
			try {
				frappe.require(BM_REORDER_ASSETS, resolve);
			} catch (e) {
				resolve();
			}
		}).then(() => {
			this.start_reorder();
			// The bin or picker already on screen is drawn again, now with the column.
			if (this.reorder) this.render();
		});
	}

	start_reorder() {
		const ro = window.sf_reorder && window.sf_reorder.version >= 1 ? window.sf_reorder : null;
		if (!ro || !this.sf) return;
		try {
			this.reorder = new ro.ReorderEditor({
				call: (method, args, opts) => this.sf.call(method, args, opts),
				read: (code) => ro.read_boxes(this.$root[0], code),
				paint: (code, force) => this.paint_reorder(code, force),
				paint_all: () => this.paint_reorder(null),
				later: (fn, ms) => setTimeout(fn, ms),
				tr: (text) => __(text),
				confirm: (text, yes, no) => frappe.confirm(text, yes, no),
			});
			ro.bind(this.$root[0], this.reorder);
		} catch (e) {
			this.reorder = null;
		}
	}

	paint_reorder(code, force) {
		const ro = window.sf_reorder;
		if (!ro || !this.reorder) return;
		ro.paint(this.$root[0], this.reorder, (v) => this.esc(v), (t) => __(t), code, document.activeElement, !!force, this.reorder_labels());
	}

	// The items on screen, by code, for the boxes' accessible names.
	reorder_labels() {
		const loc = this.ctl && this.ctl.state.location;
		const out = {};
		((loc && loc.items) || []).forEach((r) => {
			out[r.item_code] = r.item_name;
		});
		return out;
	}

	// The rules are read once per list of items on screen: a new location object (a bin opened, a save
	// that reloaded it) is a new list, and the same one drawn again is not asked about twice.
	// Whether the Reorder column is on: the editor is here, and the person turned it on (this visit, or at
	// some earlier one: manager_boot says). Off by default, and off whenever the preference could not be read.
	reorder_shown() {
		if (!this.reorder) return false;
		if (this.reorder_pref !== null) return this.reorder_pref;
		const boot = this.ctl && this.ctl.state.boot;
		return !!(boot && boot.show_reorder === true);
	}

	// The switch in the bin's toolbar. The rules are read the first time they are shown, never before.
	toggle_reorder() {
		if (!this.reorder) return;
		const on = !this.reorder_shown();
		this.reorder_pref = on;
		// Nothing is reset: the rules are read when the boxes are first shown for this list (sync_reorder), and
		// showing them again for the same list needs no second read; a save reloads the list, which reads again.
		this.render();
		this.$root.find(".bm-reorder-toggle").trigger("focus");
		this.remember_reorder(on);
	}

	// Stores the switch. Quick taps must not leave the store disagreeing with the screen: replies can arrive out of
	// order, so only one request is in flight, and when it settles the latest choice is sent if it differs from
	// what was just sent. The last tap wins on screen and in the store.
	remember_reorder(on) {
		if (!this.sf) return;
		this.reorder_want = on;
		if (this.reorder_saving) return;
		this.reorder_saving = true;
		const send = () => {
			const sent = this.reorder_want;
			let failed = false;
			return this.sf.call(BM_REORDER_PREF, { screen: "bin_manager", value: sent ? 1 : 0 }, { quiet: true }).then(
				() => {},
				() => {
					failed = true;
				}
			).then(() => {
				if (this.reorder_want !== sent) return send();
				this.reorder_saving = false;
				if (failed) frappe.show_alert({ message: __("Could not save that choice for next time."), indicator: "orange" }, 6);
			});
		};
		send();
	}

	sync_reorder(loc) {
		if (!this.reorder_shown() || !loc || this.reorder_for === loc) return;
		this.reorder_for = loc;
		this.reorder.load(loc.warehouse, (loc.items || []).map((r) => r.item_code));
	}

	showing() {
		return (frappe.get_route() || [])[0] === BM_PAGE;
	}

	// Whether this person may open the Reorder Board. Anything unreadable is "no": a missing link is a lesser
	// fault than one that leads to a refusal.
	can_open_board() {
		try {
			return BM_BOARD_ROLES.some((role) => !!(frappe.user && frappe.user.has_role(role)));
		} catch (e) {
			return false;
		}
	}

	// Whether the Warehouse Map's doors are shown (v1.818.0): a map exists (the boot's flag), or, for
	// the tab only, this person may create one. Anything unreadable is "no".
	map_offered(or_can_create) {
		try {
			if (frappe.boot && frappe.boot.ee_warehouse_map) return true;
			return !!(or_can_create && frappe.model && frappe.model.can_create("Warehouse Floor Map"));
		} catch (e) {
			return false;
		}
	}

	// Whether this person may open the Warehouse Transactions report, and this copy of the bundle can route there.
	// Anything unreadable is "no".
	can_open_transactions() {
		try {
			const allowed = frappe.boot && frappe.boot.allowed_reports;
			return !!(
				allowed &&
				Object.prototype.hasOwnProperty.call(allowed, BM_TRANSACTIONS_REPORT) &&
				this.bm &&
				typeof this.bm.transactions_route === "function"
			);
		} catch (e) {
			return false;
		}
	}

	// The link to the report, or nothing. One frappe.set_route, its own history entry: Back lands here again.
	transactions_link() {
		if (!this.can_open_transactions()) return "";
		return `<button type="button" class="btn btn-sm btn-default bm-transactions-link" data-act="transactions"
			title="${this.esc(__("Every stock movement here and who made it (Warehouse Transactions)"))}">${this.esc(__("Movements"))}</button>`;
	}

	open_transactions() {
		if (!this.can_open_transactions()) return;
		const st = this.ctl.state;
		const t = st.target || {};
		// One job opens from the day its first stock moved (bin_views.project_view's movements_since).
		const held = t.screen === "project" && st.project && st.project.project === t.project ? st.project.data : null;
		let today = "";
		try {
			today = frappe.datetime && typeof frappe.datetime.get_today === "function" ? frappe.datetime.get_today() : "";
		} catch (e) {
			today = "";
		}
		frappe.set_route(...this.bm.transactions_route(t, st.filters, { since: held ? held.movements_since : null, today }));
	}

	// The link to the Reorder Board, or nothing. One frappe.set_route: the board is its own history entry, so
	// Back lands here again (on this bin, when it was one).
	board_link() {
		if (!this.can_open_board()) return "";
		return `<button type="button" class="btn btn-sm btn-default bm-board-link" data-act="reorder-board">${this.esc(
			__("Reorder Board")
		)}</button>`;
	}

	// One show per task: a replace followed by a push fires on_page_show twice.
	route_changed() {
		if (this._route_timer) return;
		this._route_timer = setTimeout(() => {
			this._route_timer = null;
			this.ready.then(() => {
				if (!this.showing()) return;
				if (!this.ctl) {
					this.broken();
					return;
				}
				this.ctl.show();
			});
		}, 0);
	}

	broken() {
		this.drawn = "";
		this.$root.html(
			`<div class="bm-broken">${frappe.utils.escape_html(
				__("The Bin Manager could not load its files. Reload the page to try again.")
			)}</div>`
		);
	}

	esc(value) {
		return this.sf.esc(value);
	}

	// For a name that goes into frappe's own HTML: a dialog title (Dialog.set_title is .html()), a
	// field's label or description. Item, warehouse and bin names are data, never markup.
	safe(value) {
		return frappe.utils.escape_html(value === null || value === undefined ? "" : String(value));
	}

	// ------------------------------------------------------------------ clicks

	bind() {
		this.$root.on("click", "[data-act]", (e) => {
			e.preventDefault();
			if (!this.ctl) return;
			const el = e.currentTarget;
			const act = el.getAttribute("data-act");
			const code = el.getAttribute("data-item");
			const row = code ? this.row(code) : null;
			if (act === "bin") this.ctl.open_bin(el.getAttribute("data-bin"));
			else if (act === "leave") this.ctl.leave_bin();
			else if (act === "tab") this.ctl.open_tab(el.getAttribute("data-tab"));
			else if (act === "kind") this.ctl.set_filters({ kind: el.getAttribute("data-kind") || "" });
			else if (act === "quick") {
				// A second click on the one that is on turns it off.
				const quick = el.getAttribute("data-quick") || "";
				this.ctl.set_filters({ quick: this.ctl.state.filters.quick === quick ? "" : quick });
			} else if (act === "clear-filters") {
				this.ctl.clear_filters();
				this.$root.find(".bm-filter").val("");
			} else if (act === "item-filter") this.item_filter_dialog();
			else if (act === "item-clear") this.ctl.set_filters({ item: "" });
			else if (act === "project") this.ctl.open_project(el.getAttribute("data-project"));
			else if (act === "leave-project") this.ctl.leave_project();
			else if (act === "project-move") {
				const moving = this.project_row(el.getAttribute("data-section"), code, el.getAttribute("data-warehouse"));
				if (moving) this.project_move_dialog(el.getAttribute("data-move"), moving);
			}
			else if (act === "undo") this.undo(el.getAttribute("data-log"), el);
			else if (act === "retry") this.ctl.refresh();
			else if (act === "reorder-toggle") this.toggle_reorder();
			else if (act === "reorder-board") frappe.set_route(BM_BOARD_ROUTE);
			else if (act === "transactions") this.open_transactions();
			else if (act === "open-map") frappe.set_route(BM_MAP_ROUTE);
			// "Show on map" on a bin: the map page asks the server which map and box show it.
			else if (act === "show-on-map") frappe.set_route(BM_MAP_ROUTE, { w: this.ctl.state.target.warehouse });
			else if (act === "add") this.add_dialog();
			else if (act === "add_here") this.add_here_dialog();
			else if (act === "create") this.create_dialog();
			else if (row && act === "count") this.count_dialog(row);
			else if (row && act === "whose") this.whose_dialog(row);
			else if (row && act === "move") this.move_dialog(row);
			else if (row && act === "boneyard") this.boneyard_dialog(row);
			else if (row && act === "unassign") this.unassign_dialog(row);
			else if (row && act === "keep") this.keep(row, el);
			else if (row && act === "take") this.take_dialog(row);
		});
		// A table redraw that waited for a reorder box (draw_items): run it once focus has left the boxes.
		this.$root.on("focusout", ".ro-input", () => {
			setTimeout(() => {
				const active = document.activeElement;
				if (!this.redraw_after_blur || (active && active.classList && active.classList.contains("ro-input"))) return;
				this.redraw_after_blur = false;
				this.render();
			}, 0);
		});
		this.$root.on("input", ".bm-filter", (e) => {
			if (!this.ctl) return;
			this.ctl.set_filters({ q: e.currentTarget.value });
		});
		this.$root.on("keydown", ".bm-filter", (e) => {
			if (e.key !== "Enter" || !this.ctl) return;
			const bins = this.ctl.shown_bins();
			if (bins.length === 1) this.ctl.open_bin(bins[0].warehouse);
		});
		this.$root.on("change", ".bm-project-filter", (e) => {
			if (!this.ctl) return;
			// Left first, so the redraw the change causes is not held back by the box it came from.
			const value = e.currentTarget.value;
			e.currentTarget.blur();
			this.ctl.set_filters({ project: value });
		});
		this.$root.on("input", ".bm-project-search", (e) => {
			if (!this.ctl) return;
			this.ctl.state.project_filter = e.currentTarget.value;
			this.draw_projects();
		});
		this.$root.on("keydown", ".bm-project-search", (e) => {
			if (e.key !== "Enter" || !this.ctl) return;
			const rows = this.bm.views.filter_projects(this.ctl.state.projects || [], this.ctl.state.project_filter);
			if (rows.length === 1) this.ctl.open_project(rows[0].project);
		});
	}

	row(code) {
		const loc = this.ctl.state.location;
		return ((loc && loc.items) || []).find((r) => r.item_code === code) || null;
	}

	boot_bins() {
		const boot = this.ctl.state.boot;
		return (boot && boot.bins) || [];
	}

	perms() {
		return this.ctl.perms();
	}

	here() {
		const t = this.ctl.state.target;
		return t && t.screen === "bin" ? t.warehouse : null;
	}

	// ------------------------------------------------------------------ drawing

	render() {
		if (!this.ctl || !this.showing()) return;
		const t = this.ctl.state.target;
		if (!t) return;
		if (t.screen === "picker") this.render_picker();
		else if (t.screen === "projects") this.render_projects();
		else if (t.screen === "project") this.render_project();
		else if (t.screen === "sites") this.render_sites();
		else if (t.screen === "problems") this.render_problems();
		else this.render_bin();
	}

	failed(el, err, retry, title) {
		err = err || {};
		if (err.session_expired) {
			return this.sf.state.render(el, "error", {
				title: __("You have been signed out."),
				body: __("Reload the page to sign in again."),
				action_label: __("Reload"),
				on_action: () => window.location.reload(),
			});
		}
		if (err.status === 403) {
			return this.sf.state.render(el, "no-access", { title: __("You do not have access to the Bin Manager."), body: err.message });
		}
		return this.sf.state.render(el, "error", { title, body: err.message, on_action: retry });
	}

	render_picker() {
		this.page.set_title(__("Bin Manager"));
		if (this.drawn !== "picker") {
			this.drawn = "picker";
			this.$root.html(`
				<div class="bm-picker">
					${this.tabs_html()}
					<div class="bm-toolbar">
						<input type="search" class="form-control bm-filter" autocomplete="off"
							placeholder="${this.esc(__("Find a bin: type part of its name"))}"
							aria-label="${this.esc(__("Find a bin"))}">
						${this.board_link()}
						${this.transactions_link()}
					</div>
					<div class="bm-filters"></div>
					<div class="bm-list"></div>
				</div>`);
			this.$root.find(".bm-filter").val(this.ctl.state.filter || "");
			setTimeout(() => this.$root.find(".bm-filter").trigger("focus"), 0);
		}
		// The box follows the filters when they changed without it (Back onto a filtered picker, Clear),
		// and is left alone while it is being typed in.
		const box = this.$root.find(".bm-filter")[0];
		if (box && document.activeElement !== box && box.value !== (this.ctl.state.filter || "")) box.value = this.ctl.state.filter || "";
		this.draw_new_button();
		this.draw_filters();
		this.draw_bins();
	}

	draw_bins() {
		const list = this.$root.find(".bm-list")[0];
		if (!list) return;
		const st = this.ctl.state;
		if (!st.boot) {
			if (st.boot_error) this.failed(list, st.boot_error, () => this.ctl.load_boot(true), __("Could not load the bins."));
			else this.sf.state.render(list, "loading", { title: __("Loading the bins…") });
			return;
		}
		// The item filter waits for its answer: which places hold the item is the server's to say.
		const item = st.item;
		if (st.filters.item && item && item.error) {
			this.failed(list, item.error, () => this.ctl.load_item(), __("Could not find where that item is."));
			return;
		}
		if (st.filters.item && (!item || item.loading)) {
			this.sf.state.render(list, "loading", { title: __("Finding where that item is…") });
			return;
		}
		const bins = this.ctl.shown_bins();
		if (!bins.length) {
			const v = this.bm.views;
			const what = v.describe_filters(st.filters, st.boot.bins || [], item && item.data);
			const not_stock = st.filters.item && item && item.data && item.data.is_stock_item === false;
			this.sf.state.render(list, "empty", {
				title: not_stock
					? __("{0} is not kept in stock, so it is at no bin.", [item.data.item_name])
					: v.has_filters(st.filters)
					? __("No place matches: {0}.", [what])
					: __("There are no bins yet."),
			});
			return;
		}
		const parts = this.bm.group_bins(bins).map((group) => {
			const items = group.bins.map((b) => this.bin_row_html(b)).join("");
			const title = group.trail ? `<h3 class="bm-group-title">${this.esc(group.trail)}</h3>` : "";
			return `<section class="bm-group">${title}<ul class="bm-bins">${items}</ul></section>`;
		});
		list.innerHTML = parts.join("");
	}

	render_bin() {
		const st = this.ctl.state;
		const warehouse = st.target.warehouse;
		const loc = st.location && st.location.warehouse === warehouse ? st.location : null;
		this.page.set_title(loc ? loc.warehouse_name : __("Bin Manager"));
		if (this.drawn !== `bin:${warehouse}`) {
			this.drawn = `bin:${warehouse}`;
			this.$root.html(`
				<div class="bm-binview">
					<div class="bm-head">
						<button type="button" class="btn btn-default btn-sm bm-back" data-act="leave">← ${this.esc(this.back_label())}</button>
						<div class="bm-title">
							<h2 class="bm-name"></h2>
							<div class="bm-trail"></div>
						</div>
						<div class="bm-bin-actions"></div>
					</div>
					<div class="bm-notice"></div>
					<div class="bm-items"></div>
					<section class="bm-recent" aria-label="${this.esc(__("Recent saves on this bin"))}">
						<h3 class="bm-section-title">${this.esc(__("Your recent saves on this bin"))}</h3>
						<div class="bm-recent-list"></div>
					</section>
				</div>`);
		}
		const perms = this.perms();
		this.$root.find(".bm-name").text(loc ? loc.warehouse_name : warehouse);
		this.$root.find(".bm-trail").text(loc ? loc.trail || "" : "");
		const actions = st.boot ? this.bm.bin_actions(perms, warehouse) : [];
		// Add item here (v1.937.0), where nothing is put on as an item's bin: from a bundle at BM_ADD_LEVEL.
		if (st.boot && this.add_ready()) actions.push(...this.bm.here_actions(perms, warehouse, this.ctl.place(warehouse)));
		const shown = this.reorder_shown();
		const toggle = this.reorder
			? ` <button type="button" class="btn btn-sm btn-default bm-reorder-toggle" data-act="reorder-toggle" aria-pressed="${shown}">${this.esc(
					shown ? __("Hide reorder levels") : __("Show reorder levels")
			  )}</button>`
			: "";
		this.$root.find(".bm-bin-actions").html(
			actions
				.map(
					(a) =>
						`<button type="button" class="btn btn-sm ${a === "add" || a === "add_here" ? "btn-primary" : "btn-default"}" data-act="${a}">${this.esc(
							__(this.bm.ACTION_LABELS[a])
						)}</button>`
				)
				.join(" ") +
				toggle +
				(this.board_link() ? ` ${this.board_link()}` : "") +
				(this.transactions_link() ? ` ${this.transactions_link()}` : "") +
				(this.map_offered(false)
					? ` <button type="button" class="btn btn-sm btn-default bm-map-link" data-act="show-on-map">${this.esc(__("Show on map"))}</button>`
					: "")
		);
		this.draw_notice();
		this.draw_items(loc);
		this.sync_reorder(loc);
		this.draw_recent();
		// After a New item onto this bin: its count, once this bin's fresh list holds it (v1.894.0).
		const fresh = this.create_ready() ? this.ctl.take_count_next() : null;
		if (fresh) setTimeout(() => this.count_dialog(fresh, true), 0);
	}

	// Where the bin's back button goes: the screen that opened it.
	back_label() {
		const from = this.ctl.came_from();
		if (from === "sites") return __("Job sites");
		if (from === "problems") return __("Problems");
		if (from === "project") return __("Back to the job");
		return __("All bins");
	}

	draw_notice() {
		const box = this.$root.find(".bm-notice");
		const notice = this.ctl.state.notice;
		if (!notice || !notice.message) {
			box.empty();
			return;
		}
		const log = notice.log;
		const undo =
			log && log.status === "Posted" && log.can_undo
				? ` <button type="button" class="btn btn-xs btn-default" data-act="undo" data-log="${this.esc(log.name)}">${this.esc(__("Undo"))}</button>`
				: "";
		const tone = notice.error ? "bm-notice-box--error" : "";
		box.html(`<div class="bm-notice-box ${tone}" role="${notice.error ? "alert" : "status"}">${this.esc(notice.message)}${undo}</div>`);
	}

	draw_items(loc) {
		const el = this.$root.find(".bm-items")[0];
		// A redraw replaces the table, and with it a reorder box being typed in: it waits until the box is
		// left (the focusout handler in bind() draws it then), so nothing on screen goes stale.
		const active = document.activeElement;
		if (this.reorder && el && active && active.classList && active.classList.contains("ro-input") && el.contains(active)) {
			this.redraw_after_blur = true;
			return;
		}
		this.redraw_after_blur = false;
		const st = this.ctl.state;
		if (!loc) {
			if (st.location_error) this.failed(el, st.location_error, () => this.ctl.load_location(), __("Could not load this bin."));
			else this.sf.state.render(el, "loading", { title: __("Loading the bin…") });
			return;
		}
		const perms = this.perms();
		const warehouse = loc.warehouse;
		// Used on the job (v1.937.0) is offered by the kind of place this is: from a bundle at BM_ADD_LEVEL.
		const place = this.add_ready() ? this.ctl.place(warehouse) : undefined;
		const notes = [];
		if (perms.boneyard && perms.boneyard === warehouse) {
			notes.push(__("This is the boneyard: stock here lists because it is on hand, and nothing is assigned to it."));
		}
		if (loc.truncated) notes.push(__("This bin lists more items than the page shows. Search with Add existing item to find one."));
		const note = notes.map((n) => `<p class="bm-note">${this.esc(n)}</p>`).join("");
		if (!loc.items || !loc.items.length) {
			el.innerHTML = note + this.sf.state.html("empty", { title: __("Nothing is on this bin yet.") });
			return;
		}
		const rows = loc.items
			.map((r) => {
				const chips = this.bm
					.why_listed(r)
					.map((w) => this.sf.chip(__(w.label), w.tone))
					.join(" ");
				const buttons = st.boot
					? this.bm
							.row_actions(r, perms, warehouse, place)
							.map(
								(a) =>
									`<button type="button" class="btn btn-xs btn-default" data-act="${a}" data-item="${this.esc(r.item_code)}">${this.esc(
										__(this.bm.ACTION_LABELS[a])
									)}</button>`
							)
							.join(" ")
					: "";
				return `<tr>
					<td class="bm-item">${this.item_cell(r, perms)}</td>
					<td class="bm-qty">${this.esc(this.bm.amount(r.on_hand, r.stock_uom))}</td>
					${this.reorder_shown() ? `<td class="bm-reorder">${window.sf_reorder.cell_html((v) => this.esc(v), (t) => __(t), this.reorder.view(r.item_code), r.item_code, r.item_name)}</td>` : ""}
					<td class="bm-why">${chips}</td>
					<td class="bm-row-actions">${buttons}</td>
				</tr>`;
			})
			.join("");
		el.innerHTML = `${note}<table class="bm-table">
			<thead><tr>
				<th scope="col">${this.esc(__("Item"))}</th>
				<th scope="col" class="bm-qty">${this.esc(__("On hand"))}</th>
				${this.reorder_shown() ? `<th scope="col">${this.esc(__("Reorder"))}</th>` : ""}
				<th scope="col">${this.esc(__("Listed because"))}</th>
				<th scope="col"><span class="bm-sr">${this.esc(__("Actions"))}</span></th>
			</tr></thead>
			<tbody>${rows}</tbody>
		</table>`;
	}

	// The item's name and code, as one link to its Item record where the person may open Items (TASK-2026-02918).
	// A real anchor to the Desk form, so the Desk's own link handling routes it in place with a history entry
	// (Back returns to the bin), Ctrl/Cmd/middle click opens a new tab, and the keyboard reaches it. The href is
	// frappe.utils.get_form_link (/desk/item/<encoded code>, never /app, which is a full page load on v16); the
	// text is escaped like every other cell. It sits outside every [data-act], so it triggers no row action.
	item_cell(r, perms) {
		const text = `<span class="bm-item-name">${this.esc(r.item_name)}</span><span class="bm-item-code">${this.esc(r.item_code)}</span>`;
		if (perms && perms.can_open_items === false) return `<div class="bm-item-plain">${text}</div>`;
		const href = frappe.utils.get_form_link("Item", r.item_code);
		return `<a class="bm-item-link" href="${this.esc(href)}" title="${this.esc(__("Open the Item"))}">${text}</a>`;
	}

	draw_recent() {
		const el = this.$root.find(".bm-recent-list")[0];
		if (!el) return;
		const rows = this.bm.bin_recent(this.ctl.state.recent, this.here());
		if (!rows.length) {
			el.innerHTML = `<p class="bm-muted">${this.esc(__("Nothing yet. Every change you make here is listed, and can be undone for a while."))}</p>`;
			return;
		}
		el.innerHTML = `<ul class="bm-recent-rows">${rows
			.map((r) => {
				const when = r.posted_at ? frappe.datetime.comment_when(r.posted_at) : "";
				const status =
					r.status === "Undone"
						? this.sf.chip(__("Undone"), "neutral")
						: r.can_undo
						? `<button type="button" class="btn btn-xs btn-default" data-act="undo" data-log="${this.esc(r.name)}">${this.esc(__("Undo"))}</button>`
						: `<span class="bm-muted" title="${this.esc(r.undo_refusal || "")}">${this.esc(__("Can't undo"))}</span>`;
				return `<li class="bm-recent-row"><span class="bm-recent-what">${this.esc(this.bm.describe_log(r))}</span>
					<span class="bm-recent-when">${when}</span> ${status}</li>`;
			})
			.join("")}</ul>`;
	}

	// ------------------------------------------------------------------ the views beyond one bin (v1.812.0)

	// The tabs across the top of every screen but a bin and one job. Each is a route, so a tab is one
	// frappe.set_route and one history entry.
	tabs_html() {
		const on = this.bm.tab_of(this.ctl.state.target);
		const tabs = this.bm.TABS.map((t) => {
			const count = t.screen === "problems" && this.problem_count() ? ` <span class="bm-tab-count">${this.esc(this.problem_count())}</span>` : "";
			return `<button type="button" class="bm-tab ${t.screen === on ? "is-on" : ""}" role="tab" aria-selected="${t.screen === on}"
				data-act="tab" data-tab="${this.esc(t.screen)}">${this.esc(__(t.label))}${count}</button>`;
		}).join("");
		// The Warehouse Map (v1.818.0) is its own page (inventory_enhancements/page/warehouse_map), drawn
		// with these same tabs, so from here it reads as one more view. One frappe.set_route: its own
		// history entry, and Back lands here again.
		// Offered once a map exists (frappe.boot.ee_warehouse_map, boot.py), and before that only to
		// someone who may draw the first one: a tab that leads to "There is no map yet" helps nobody else.
		const map = this.map_offered(true)
			? `<button type="button" class="bm-tab" role="tab" aria-selected="false" data-act="open-map">${this.esc(__("Map"))}</button>`
			: "";
		// New item sits beside the tabs, outside the tablist (v1.894.0): drawn by draw_new_button on every render,
		// since who may create is the boot's to say and the boot may come after the screen.
		return `<div class="bm-tabbar">
			<div class="bm-tabs" role="tablist" aria-label="${this.esc(__("Bin Manager views"))}">${tabs}${map}</div>
			<div class="bm-new-slot"></div>
		</div>`;
	}

	// New item beside the tabs (v1.894.0), for the people a bin offers it to: the bin-assignment gate and Item
	// create (logic.can_create, from the boot). From a copy of the bundle below BM_CREATE_LEVEL, a note to
	// reload instead.
	draw_new_button() {
		const slot = this.$root.find(".bm-new-slot");
		const perms = this.perms();
		if (!this.ctl.state.boot || !perms.can_manage || !perms.can_create_items) {
			slot.html("");
			return;
		}
		slot.html(
			this.create_ready()
				? `<button type="button" class="btn btn-sm btn-primary bm-new-item" data-act="create">${this.esc(__("New item"))}</button>`
				: `<span class="bm-muted">${this.esc(__("Reload this page to add new items from here."))}</span>`
		);
	}

	// Whether the bundle this tab holds has Add item here and Used on the job (BM_ADD_LEVEL).
	add_ready() {
		return (
			!!this.bm &&
			!!this.ctl &&
			Number(this.bm.version) >= BM_ADD_LEVEL &&
			typeof this.bm.here_actions === "function" &&
			typeof this.ctl.item_here === "function"
		);
	}

	// Whether the bundle this tab holds can make New item from any screen (BM_CREATE_LEVEL).
	create_ready() {
		return (
			!!this.bm &&
			!!this.ctl &&
			Number(this.bm.version) >= BM_CREATE_LEVEL &&
			typeof this.bm.create_bins === "function" &&
			typeof this.ctl.create_item === "function"
		);
	}

	// How many problems the last read found, once the Problems view has been opened this visit.
	problem_count() {
		const held = this.ctl.state.problems;
		return held && held.data ? this.bm.views.problem_total(held.data) : 0;
	}

	money(value) {
		try {
			if (typeof format_currency === "function") return format_currency(value);
		} catch (e) {
			// The plain formatter below.
		}
		return this.bm.views.money(value);
	}

	// The picker's filters, under its search box: the kinds of place, the quick filters, a job, an item.
	// Drawn again on every change; the search box above is not, so typing is never interrupted.
	draw_filters() {
		const el = this.$root.find(".bm-filters")[0];
		if (!el) return;
		const st = this.ctl.state;
		const v = this.bm.views;
		const bins = this.boot_bins();
		if (!st.boot) {
			el.innerHTML = "";
			return;
		}
		// A select being used is left alone: replacing it would close its list under the pointer.
		const active = document.activeElement;
		if (active && active.classList && active.classList.contains("bm-project-filter") && el.contains(active)) return;
		const f = st.filters;
		const chip = (act, attr, key, label, count, on) =>
			`<button type="button" class="bm-chipbtn ${on ? "is-on" : ""}" aria-pressed="${on}" data-act="${act}" ${attr}="${this.esc(key)}">${this.esc(
				label
			)}${count === null ? "" : ` <span class="bm-chip-count">${this.esc(count)}</span>`}</button>`;
		const kinds = v.kind_options(bins);
		const kind_row =
			kinds.length > 1
				? `<div class="bm-chiprow" role="group" aria-label="${this.esc(__("Kind of place"))}">${chip("kind", "data-kind", "", __("All"), bins.length, !f.kind)}${kinds
						.map((k) => chip("kind", "data-kind", k.key, __(k.label), k.count, f.kind === k.key))
						.join("")}</div>`
				: "";
		const quick_row = `<div class="bm-chiprow" role="group" aria-label="${this.esc(__("Quick filters"))}">${v.QUICK.map((q) =>
			chip("quick", "data-quick", q.key, __(q.label), null, f.quick === q.key)
		).join("")}</div>`;
		const jobs = v.project_options(bins);
		// A job the address names stays in the list even when it has no site, so the box says what is filtering.
		if (f.project && !jobs.some((j) => j.project === f.project)) jobs.push({ project: f.project, project_name: f.project, customer: "" });
		const job_box = jobs.length
			? `<label class="bm-filterbox">${this.esc(__("Job"))}
				<select class="form-control input-xs bm-project-filter" aria-label="${this.esc(__("Show one job's site"))}">
					<option value="">${this.esc(__("Any job"))}</option>
					${jobs
						.map((j) => `<option value="${this.esc(j.project)}" ${j.project === f.project ? "selected" : ""}>${this.esc(v.project_label(j))}</option>`)
						.join("")}
				</select></label>`
			: "";
		const item = st.item;
		const item_name = (item && item.data && item.data.item_name) || f.item;
		const item_box = f.item
			? `<span class="bm-filterbox bm-item-on">${this.esc(__("Item"))} <b>${this.esc(item_name)}</b>
				<button type="button" class="btn btn-xs btn-default" data-act="item-clear" aria-label="${this.esc(__("Stop filtering by this item"))}">✕</button></span>`
			: `<button type="button" class="btn btn-xs btn-default" data-act="item-filter">${this.esc(__("Filter by item…"))}</button>`;
		const clear = v.has_filters(f) ? `<button type="button" class="btn btn-xs btn-default" data-act="clear-filters">${this.esc(__("Clear filters"))}</button>` : "";
		const shown = this.ctl.shown_bins().length;
		const count = v.has_filters(f) ? __("{0} of {1} places", [shown, bins.length]) : __("{0} places", [bins.length]);
		const job_link = f.project
			? `<button type="button" class="btn btn-xs btn-default" data-act="project" data-project="${this.esc(f.project)}">${this.esc(
					__("See this job's shelf and site")
			  )}</button>`
			: "";
		el.innerHTML = `${kind_row}${quick_row}<div class="bm-filterrow">${job_box}${item_box}${job_link}${clear}<span class="bm-count" aria-live="polite">${this.esc(
			count
		)}</span></div>`;
	}

	// One row of the picker: the place, what kind it is when that is not a plain shop bin, whose site it is,
	// and its counts (with what the filtered item is doing there first).
	bin_row_html(b) {
		const v = this.bm.views;
		const kind = v.bin_kind(b);
		const tones = { project_shelf: "service", job_site: "good", boneyard: "warn", vehicle: "neutral" };
		const labels = { project_shelf: __("Project Shelf"), job_site: __("Job site"), boneyard: __("Boneyard"), vehicle: __("Vehicle") };
		const chip = labels[kind] ? this.sf.chip(labels[kind], tones[kind]) : "";
		const job = b.project ? `<span class="bm-bin-job">${this.esc(v.project_label(b))}</span>` : "";
		const done = b.project_closed ? this.sf.chip(__("Job finished"), "warn") : "";
		const item = this.ctl.state.item;
		const location = item && item.data && this.ctl.state.filters.item ? item.data.locations[b.warehouse] : null;
		return `<li><button type="button" class="bm-bin" data-act="bin" data-bin="${this.esc(b.warehouse)}">
			<span class="bm-bin-name">${this.esc(b.warehouse_name)}</span> ${chip} ${done} ${job}
			<span class="bm-bin-counts">${this.esc(v.bin_summary(b, location))}</span>
		</button></li>`;
	}

	// "Filter by item…": find an item, then show only the places that hold it or have it assigned.
	item_filter_dialog() {
		let timer = null;
		let seq = 0;
		const d = new frappe.ui.Dialog({
			title: __("Show the places for one item"),
			fields: [
				{ fieldtype: "Data", fieldname: "query", label: __("Find the item"), placeholder: __("Part number, name or barcode") },
				{ fieldtype: "HTML", fieldname: "results" },
			],
		});
		const results = d.fields_dict.results.$wrapper;
		const search = () => {
			const query = (d.get_value("query") || "").trim();
			const mine = ++seq;
			if (!query) {
				results.empty();
				return;
			}
			results.html(`<p class="bm-muted">${this.esc(__("Searching…"))}</p>`);
			this.ctl.search_items(query).then(
				(rows) => {
					if (mine !== seq) return;
					rows = rows || [];
					results.html(
						rows.length
							? `<ul class="bm-pick-list">${rows
									.map(
										(r) =>
											`<li><button type="button" class="bm-pick" data-bm-item="${this.esc(r.item_code)}">${this.esc(r.item_name)}
											<span class="bm-muted">${this.esc(r.item_code)}</span></button></li>`
									)
									.join("")}</ul>`
							: `<p class="bm-muted">${this.esc(__("No item matches."))}${this.no_match_create()}</p>`
					);
				},
				(err) => {
					if (mine === seq) results.html(`<p class="bm-dialog-msg">${this.esc((err && err.message) || "")}</p>`);
				}
			);
		};
		d.fields_dict.query.$input.on("input", () => {
			clearTimeout(timer);
			timer = setTimeout(search, BM_SEARCH_DELAY_MS);
		});
		results.on("click", "[data-bm-item]", (e) => {
			const code = e.currentTarget.getAttribute("data-bm-item");
			d.hide();
			this.ctl.set_filters({ item: code });
		});
		results.on("click", "[data-bm-new]", () => {
			const query = (d.get_value("query") || "").trim();
			d.hide();
			this.create_dialog(this.bm.create_prefill(query));
		});
		d.show();
		return d;
	}

	// ---- By project: the jobs that have material somewhere

	render_projects() {
		this.page.set_title(__("Bin Manager"));
		if (this.drawn !== "projects") {
			this.drawn = "projects";
			this.$root.html(`
				<div class="bm-view">
					${this.tabs_html()}
					<div class="bm-toolbar">
						<input type="search" class="form-control bm-project-search" autocomplete="off"
							placeholder="${this.esc(__("Find a job: type part of its name or customer"))}"
							aria-label="${this.esc(__("Find a job"))}">
					</div>
					<p class="bm-note">${this.esc(__("Jobs with material on the Project Shelf or at a job site. Pick one to see both, and to move items between them."))}</p>
					<div class="bm-list"></div>
				</div>`);
			this.$root.find(".bm-project-search").val(this.ctl.state.project_filter || "");
		}
		this.draw_new_button();
		this.draw_projects();
	}

	draw_projects() {
		const list = this.$root.find(".bm-list")[0];
		if (!list) return;
		const st = this.ctl.state;
		if (!st.projects) {
			if (st.projects_error) this.failed(list, st.projects_error, () => this.ctl.load_projects(), __("Could not load the jobs."));
			else this.sf.state.render(list, "loading", { title: __("Loading the jobs…") });
			return;
		}
		const v = this.bm.views;
		const rows = v.filter_projects(st.projects, st.project_filter);
		if (!rows.length) {
			this.sf.state.render(list, "empty", {
				title: st.project_filter ? __("No job matches {0}.", [st.project_filter]) : __("No job has material on the Project Shelf or at a job site yet."),
			});
			return;
		}
		list.innerHTML = `<ul class="bm-bins bm-jobs">${rows
			.map(
				(r) => `<li><button type="button" class="bm-bin" data-act="project" data-project="${this.esc(r.project)}">
					<span class="bm-bin-name">${this.esc(v.project_label(r))}</span> ${r.closed ? this.sf.chip(__("Job finished"), "warn") : ""}
					<span class="bm-bin-job">${this.esc(r.project)}</span>
					<span class="bm-bin-counts">${this.esc(v.project_counts_text(r))}</span>
				</button></li>`
			)
			.join("")}</ul>`;
	}

	// ---- By project: one job's Project Shelf and job site, side by side

	render_project() {
		const st = this.ctl.state;
		const project = st.target.project;
		const held = st.project && st.project.project === project ? st.project : null;
		const data = held && held.data;
		this.page.set_title(data ? data.project.project_name : __("Bin Manager"));
		if (this.drawn !== `project:${project}`) {
			this.drawn = `project:${project}`;
			this.$root.html(`
				<div class="bm-view bm-projectview">
					<div class="bm-head">
						<button type="button" class="btn btn-default btn-sm bm-back" data-act="leave-project">← ${this.esc(__("All jobs"))}</button>
						<div class="bm-title">
							<h2 class="bm-name"></h2>
							<div class="bm-trail"></div>
						</div>
						<div class="bm-bin-actions bm-project-actions">${this.transactions_link()}</div>
					</div>
					<div class="bm-notice"></div>
					<div class="bm-project-body"></div>
				</div>`);
		}
		this.$root.find(".bm-name").text(data ? data.project.project_name : project);
		const sub = data ? [data.project.project, data.project.customer, data.project.status].filter(Boolean).join(" · ") : "";
		this.$root.find(".bm-trail").text(sub);
		this.draw_notice();
		const body = this.$root.find(".bm-project-body")[0];
		if (!data) {
			if (held && held.error) this.failed(body, held.error, () => this.ctl.load_project(), __("Could not load this job."));
			else this.sf.state.render(body, "loading", { title: __("Loading the job…") });
			return;
		}
		const sections = this.bm.views.project_sections(data, this.perms());
		const parts = [];
		if (data.project.closed) parts.push(`<p class="bm-note">${this.esc(__("This job is finished. What is still held for it can be brought back to a shelf."))}</p>`);
		if (sections.shelf) parts.push(this.project_section_html(sections.shelf));
		else parts.push(`<p class="bm-note">${this.esc(__("No Project Shelf is set up yet, so there is nothing to show for the shelf."))}</p>`);
		if (sections.site) parts.push(this.project_section_html(sections.site));
		else {
			parts.push(
				`<section class="bm-section"><h3 class="bm-section-title">${this.esc(__("At the job site"))}</h3><p class="bm-muted">${this.esc(
					data.send_refusal || __("This job has no site yet. It is opened the first time something is sent to it.")
				)}</p></section>`
			);
		}
		body.innerHTML = parts.join("");
	}

	project_section_html(section) {
		const priced = section.rows.some((r) => r.value !== null && r.value !== undefined);
		const open = `<button type="button" class="btn btn-xs btn-default" data-act="bin" data-bin="${this.esc(section.warehouse)}">${this.esc(
			__("Open {0}", [section.warehouse_name])
		)}</button>`;
		const blocked =
			(section.blocked ? `<p class="bm-muted">${this.esc(section.blocked)}</p>` : "") +
			(section.note ? `<p class="bm-note">${this.esc(__(section.note))}</p>` : "");
		if (!section.rows.length) {
			return `<section class="bm-section"><h3 class="bm-section-title">${this.esc(__(section.title))} ${open}</h3>${blocked}<p class="bm-muted">${this.esc(
				__(section.empty)
			)}</p></section>`;
		}
		const rows = section.rows
			.map((r) => {
				const button = section.move
					? `<button type="button" class="btn btn-xs btn-default" data-act="project-move" data-move="${this.esc(section.move.key)}"
						data-section="${this.esc(section.key)}" data-item="${this.esc(r.item_code)}" data-warehouse="${this.esc(r.warehouse || "")}">${this.esc(
							__(section.move.label)
					  )}</button>`
					: "";
				// The bay a shelf row is in, when it is not the shelf's own warehouse (v1.856.0).
				const bay =
					r.warehouse && r.warehouse !== section.warehouse
						? ` <span class="bm-muted">${this.esc(__("in {0}", [this.safe(r.warehouse_name || r.warehouse)]))}</span>`
						: "";
				return `<tr>
					<td class="bm-item">${this.item_cell(r, this.perms())}</td>
					<td class="bm-qty">${this.esc(this.bm.amount(r.on_hand, r.stock_uom))}${bay}${
					r.recorded ? ` <span class="bm-muted">${this.esc(__("of {0} on record", [this.bm.plain(r.recorded)]))}</span>` : ""
				}</td>
					${priced ? `<td class="bm-qty">${r.value === null || r.value === undefined ? "" : this.esc(this.money(r.value))}</td>` : ""}
					<td class="bm-row-actions">${button}</td>
				</tr>`;
			})
			.join("");
		return `<section class="bm-section"><h3 class="bm-section-title">${this.esc(__(section.title))} ${open}</h3>${blocked}
			<table class="bm-table">
				<thead><tr>
					<th scope="col">${this.esc(__("Item"))}</th>
					<th scope="col" class="bm-qty">${this.esc(__("Quantity"))}</th>
					${priced ? `<th scope="col" class="bm-qty">${this.esc(__("Value"))}</th>` : ""}
					<th scope="col"><span class="bm-sr">${this.esc(__("Actions"))}</span></th>
				</tr></thead>
				<tbody>${rows}</tbody>
			</table></section>`;
	}

	// The row a By project button names: its section's, by item code and (v1.856.0) the bay it is in, since a
	// job's share of one item can be laid over two bays. A row from an older bundle names no bay.
	project_row(section_key, code, warehouse) {
		const held = this.ctl.state.project;
		const sections = this.bm.views.project_sections(held && held.data, this.perms());
		const section = sections[section_key];
		if (!section) return null;
		const rows = section.rows.filter((r) => r.item_code === code);
		return rows.find((r) => !warehouse || !r.warehouse || r.warehouse === warehouse) || rows[0] || null;
	}

	// "Send to job site" / "Bring back to the shelf": the page's ordinary Move, between the two places.
	project_move_dialog(direction, row) {
		const held = this.ctl.state.project;
		const move = this.bm.views.project_move(direction, held && held.data, row);
		if (!move || !row) return;
		const to_site = direction === "to_site";
		const here = this.bm.amount(row.on_hand, row.stock_uom);
		// Which bay it is sent from, when the shelf has several (v1.856.0).
		const bay = to_site && row.warehouse_name && row.warehouse !== (held && held.data && held.data.shelf && held.data.shelf.warehouse)
			? " " + __("They are taken from {0}.", [row.warehouse_name])
			: "";
		const about = to_site
			? move.needs_site
				? __("{0} on the Project Shelf for this job. This job has no site yet: sending opens it.", [here]) + bay
				: __("{0} on the Project Shelf for this job.", [here]) + bay
			: __("{0} at the job site.", [here]);
		this.save_dialog({
			kind: "move",
			row,
			title: to_site ? __("Send {0} to the job site", [this.safe(row.item_name)]) : __("Bring {0} back to the Project Shelf", [this.safe(row.item_name)]),
			primary_label: to_site ? __("Send") : __("Bring back"),
			fields: [
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("Quantity ({0})", [this.safe(row.stock_uom)]),
					default: row.on_hand,
					reqd: 1,
					description: this.safe(about),
				},
			],
			values: (d, picked) => ({ qty: picked && picked.qty !== undefined ? picked.qty : d.get_value("qty") }),
			submit: (given, ref) => this.ctl.project_submit(direction, row, given, ref),
		});
	}

	// ---- Job sites: every site with its job, item count and value

	render_sites() {
		this.page.set_title(__("Bin Manager"));
		if (this.drawn !== "sites") {
			this.drawn = "sites";
			this.$root.html(`<div class="bm-view">${this.tabs_html()}<div class="bm-list"></div></div>`);
		}
		this.draw_new_button();
		const list = this.$root.find(".bm-list")[0];
		const st = this.ctl.state;
		if (!st.boot) {
			if (st.boot_error) this.failed(list, st.boot_error, () => this.ctl.load_boot(true), __("Could not load the job sites."));
			else this.sf.state.render(list, "loading", { title: __("Loading the job sites…") });
			return;
		}
		const v = this.bm.views;
		const rows = v.site_rows(st.boot.bins || []);
		if (!rows.length) {
			this.sf.state.render(list, "empty", {
				title: __("There are no job sites yet."),
				body: __("A job's site is opened the first time something is sent to the job: from By project here, or Move to… then A job site in Stock Scan."),
			});
			return;
		}
		const totals = v.site_totals(rows);
		const priced = totals.value !== null;
		const body = rows
			.map((r) => {
				const flag = v.site_flag(r);
				const job = r.project
					? `<button type="button" class="bm-linkbtn" data-act="project" data-project="${this.esc(r.project)}">${this.esc(r.project_name)}</button>`
					: `<span class="bm-muted">${this.esc(__("No job"))}</span>`;
				return `<tr>
					<td><button type="button" class="bm-linkbtn" data-act="bin" data-bin="${this.esc(r.warehouse)}">${this.esc(r.warehouse_name)}</button></td>
					<td>${job} ${flag && r.project ? this.sf.chip(__(flag.label), flag.tone) : ""}</td>
					<td>${this.esc(r.customer)}</td>
					<td class="bm-qty">${this.esc(r.items)}</td>
					${priced ? `<td class="bm-qty">${r.value === null ? "" : this.esc(this.money(r.value))}</td>` : ""}
				</tr>`;
			})
			.join("");
		list.innerHTML = `<table class="bm-table bm-sites">
			<thead><tr>
				<th scope="col">${this.esc(__("Job site"))}</th>
				<th scope="col">${this.esc(__("Job"))}</th>
				<th scope="col">${this.esc(__("Customer"))}</th>
				<th scope="col" class="bm-qty">${this.esc(__("Items"))}</th>
				${priced ? `<th scope="col" class="bm-qty">${this.esc(__("Value"))}</th>` : ""}
			</tr></thead>
			<tbody>${body}</tbody>
			<tfoot><tr>
				<th scope="row" colspan="3">${this.esc(__("{0} job sites", [totals.sites]))}</th>
				<td class="bm-qty">${this.esc(totals.items)}</td>
				${priced ? `<td class="bm-qty">${this.esc(this.money(totals.value))}</td>` : ""}
			</tr></tfoot>
		</table>`;
	}

	// ---- Problems: where the records and the shelves disagree

	render_problems() {
		this.page.set_title(__("Bin Manager"));
		if (this.drawn !== "problems") {
			this.drawn = "problems";
			this.$root.html(`<div class="bm-view">${this.tabs_html()}<div class="bm-list"></div></div>`);
		}
		this.draw_new_button();
		const list = this.$root.find(".bm-list")[0];
		const held = this.ctl.state.problems;
		if (!held || !held.data) {
			if (held && held.error) this.failed(list, held.error, () => this.ctl.load_problems(), __("Could not load the problems."));
			else this.sf.state.render(list, "loading", { title: __("Checking the bins…") });
			return;
		}
		const sections = this.bm.views.problem_sections(held.data);
		if (!sections.some((s) => s.total)) {
			this.sf.state.render(list, "empty", { title: __("Nothing to fix. Every assigned bin has stock and every item on hand has a bin.") });
			return;
		}
		list.innerHTML = sections
			.map((s) => {
				const head = `<h3 class="bm-section-title">${this.esc(__(s.title))} <span class="bm-tab-count">${this.esc(s.total)}</span></h3>`;
				if (!s.total) return `<section class="bm-section">${head}<p class="bm-muted">${this.esc(__("None."))}</p></section>`;
				const by_job = s.by === "job";
				const rows = s.rows
					.map((r) => {
						const where = by_job
							? `<button type="button" class="bm-linkbtn" data-act="project" data-project="${this.esc(r.project)}">${this.esc(r.project_name || r.project)}</button>
								<span class="bm-muted">${this.esc(r.status || "")}</span>`
							: `<button type="button" class="bm-linkbtn" data-act="bin" data-bin="${this.esc(r.warehouse)}">${this.esc(r.warehouse_name || r.warehouse)}</button>`;
						const qty = r.qty === undefined || r.qty === null ? "" : this.esc(this.bm.amount(r.qty, r.stock_uom));
						return `<tr>
							<td>${where}</td>
							<td class="bm-item">${this.item_cell(r, this.perms())}</td>
							<td class="bm-qty">${qty}</td>
						</tr>`;
					})
					.join("");
				const cut = s.truncated ? `<p class="bm-note">${this.esc(__("Showing the first {0} of {1}.", [s.rows.length, s.total]))}</p>` : "";
				return `<section class="bm-section">${head}<p class="bm-muted">${this.esc(__(s.hint))}</p>
					<table class="bm-table">
						<thead><tr>
							<th scope="col">${this.esc(by_job ? __("Job") : __("Place"))}</th>
							<th scope="col">${this.esc(__("Item"))}</th>
							<th scope="col" class="bm-qty">${this.esc(__("On hand"))}</th>
						</tr></thead>
						<tbody>${rows}</tbody>
					</table>${cut}</section>`;
			})
			.join("");
		// The tab's count is part of the skeleton, drawn before the answer came.
		const tab = this.$root.find('.bm-tab[data-tab="problems"]');
		if (tab.length && !tab.find(".bm-tab-count").length) tab.append(` <span class="bm-tab-count">${this.esc(this.problem_count())}</span>`);
	}

	// ------------------------------------------------------------------ saves without a dialog

	undo(log, el) {
		if (!log) return;
		if (el) el.disabled = true;
		this.ctl.undo(log).catch((err) => {
			this.ctl.state.notice = { message: err.message || __("Could not undo."), error: true };
			this.render();
		});
	}

	// "Keep on this bin": one click, undoable from the notice. Its reference is the controller's
	// (quick): the same one again after a dropped reply, so a second click cannot save twice.
	keep(row, el) {
		if (el) el.disabled = true;
		this.ctl.quick("keep", row, {}).catch((err) => {
			this.ctl.state.notice = { message: err.message || __("Could not save."), error: true };
			this.render();
		});
	}

	// ------------------------------------------------------------------ dialogs

	// A dialog whose primary action is one save. Its reference is minted when it opens and sent again
	// on a retry the server may already have saved (logic.keep_ref); a refusal is shown inside it.
	//
	// THE VALUES ARE THE ARGUMENT, NEVER A SECOND READING (TASK-2026-02912, "rejects 0 as a valid
	// quantity"). Frappe's primary button reads the dialog once (FieldGroup.get_values) and passes the
	// result to the action; and while it reads, a required field whose value is falsy (`!f.value`: a typed
	// 0) is refreshed, which sets the box from `me.value || null` and so BLANKS the 0. A page that calls
	// get_values()/get_value() again then finds no quantity and says "Enter the quantity you counted,
	// 0 or more." to a person who just typed 0. So the action uses `picked`, and puts a refused 0 back in
	// its box (restore_zeros) so the person sees what they typed.
	// `kind` is the save's kind, or (Add item here, v1.937.0) a function of the values that names it: the person's
	// answer to "Where did these come from?" decides which save it is.
	save_dialog({ kind, row, title, fields, primary_label, values, on_build, submit }) {
		let ref = this.ctl.new_ref();
		let busy = false;
		const d = new frappe.ui.Dialog({
			title,
			fields: [{ fieldtype: "HTML", fieldname: "bm_msg" }].concat(fields || []),
			primary_action_label: primary_label,
			primary_action: (picked) => {
				if (busy) return;
				busy = true;
				this.dialog_message(d, "");
				const button = d.get_primary_btn();
				button.prop("disabled", true);
				const given = values ? values(d, picked) : picked || d.get_values(true) || {};
				const act = typeof kind === "function" ? kind(given) : kind;
				// `submit` is a save the controller makes another way (By project's moves): same promise.
				(submit ? submit(given, ref) : this.ctl.submit(act, row, given, ref)).then(
					(out) => {
						busy = false;
						button.prop("disabled", false);
						// Not a save: the order line being received has no price (v1.937.0, the question /stock-scan asks).
						if (out && out.prompt && out.prompt.needs_order_price) {
							if ("order_rate" in given || given.no_charge) {
								this.dialog_message(d, __("The order still has no price for this item. Ask purchasing to put one on it."));
								return;
							}
							d.hide();
							this.order_price_dialog(act, row, given, out.prompt);
							return;
						}
						// Not a save: the server asked what one unit costs (an item ERPNext has no cost for).
						if (out && out.prompt) {
							// Asked again after a price was sent: say so here, rather than closing and reopening.
							if ("rate" in given) {
								this.dialog_message(d, __("The server still has no cost for this item. Ask a Stock Manager to set its Valuation Rate."));
								return;
							}
							d.hide();
							this.cost_dialog(act, row, given, out.prompt);
							return;
						}
						d.hide();
						// A toast as well as the notice above the list: the dialog is gone and the row has changed.
						if (out && out.message) frappe.show_alert({ message: this.safe(out.message), indicator: "green" }, 6);
					},
					(err) => {
						busy = false;
						button.prop("disabled", false);
						if (!err.keep_ref) ref = this.ctl.new_ref();
						this.restore_zeros(d, picked);
						this.dialog_message(d, err.message || __("The server refused this request."));
					}
				);
			},
		});
		if (on_build) on_build(d);
		d.show();
		return d;
	}

	// "What does one cost?" (TASK-2026-02914): a count up from an empty bin for an item with no cost on
	// record. ERPNext would refuse the Stock Reconciliation, so the server posted nothing and asked. The
	// dialog pre-fills its suggestion with where it came from, says the cost is of ONE stock unit, and
	// counts again with `rate`. The box is not `reqd` (Frappe blanks a required 0 while reading it, see
	// save_dialog), and logic.check_values refuses a blank, a zero, a negative and a cost above the cap in
	// words, inside the dialog.
	cost_dialog(kind, row, given, prompt) {
		// A count is "count in"; stock added with no record (Add item here, v1.937.0) is an add, which is reviewed.
		const copy = this.bm.costPromptText(prompt, given.qty, kind === "count" ? "count in" : "add");
		this.save_dialog({
			kind,
			row,
			title: this.safe(copy.title),
			primary_label: copy.button,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "bm_cost_text",
					options: `<p>${this.esc(copy.lead)}</p><p class="bm-muted">${this.esc(copy.per)}</p><p class="bm-muted">${this.esc(copy.hint)}</p><p class="bm-muted">${this.esc(copy.note)}</p>`,
				},
				{ fieldtype: "Float", fieldname: "rate", label: this.safe(copy.label), default: copy.value === "" ? undefined : Number(copy.value) },
			],
			// Frappe's Float hands back null for a blank box and leaves it out of `picked`: the key is always
			// set, so logic.check_values asks for the cost instead of the count going out without one.
			values: (d, picked) => {
				const rate = picked && picked.rate !== undefined ? picked.rate : d.get_value("rate");
				return Object.assign({}, given, { rate: rate === undefined ? null : rate, max_value: prompt.max_value });
			},
		});
	}

	// Frappe blanked every required box holding a 0 while it read the dialog (see save_dialog): put the
	// zeros back, so a refusal does not also empty the box.
	restore_zeros(d, picked) {
		Object.keys(picked || {}).forEach((name) => {
			if (picked[name] === 0 && d.fields_dict[name]) d.set_value(name, 0);
		});
	}

	dialog_message(d, text) {
		const field = d.fields_dict.bm_msg;
		if (!field) return;
		field.$wrapper.html(text ? `<div class="bm-dialog-msg" role="alert">${this.esc(text)}</div>` : "");
	}

	// `fresh`: opened straight after New item put the item on this bin (v1.894.0), so it says why it opened and
	// that closing it is fine.
	count_dialog(row, fresh) {
		// At the Project Shelf the count says whose the change was (v1.843.0): a split under the quantity, read
		// from the server each time the quantity settles, which the person may change.
		const at_shelf = this.split_ready() && this.bm.count_names_jobs(this.perms(), this.here());
		let split = null;
		this.save_dialog({
			kind: "count",
			row,
			title: __("Change the quantity of {0}", [this.safe(row.item_name)]),
			primary_label: __("Save count"),
			values: at_shelf ? (d, picked) => Object.assign({}, picked || {}, split && split.jobs() ? { jobs: split.jobs() } : {}) : undefined,
			on_build: at_shelf
				? (d) => {
						split = this.split_editor(d, row);
						let timer = null;
						// Only the latest question's answer is drawn: replies can come back out of order, and an
						// older one would show the split for a quantity no longer in the box.
						let asked = 0;
						const ask = () => {
							const mine = ++asked;
							const qty = Number(d.fields_dict.qty.$input.val());
							if (!Number.isFinite(qty) || qty < 0) return split.clear();
							this.ctl.count_plan(row.item_code, qty).then((plan) => {
								if (mine === asked) split.show(plan && plan.shelf ? plan : null);
							});
						};
						d.fields_dict.qty.$input.on("input change", () => {
							clearTimeout(timer);
							timer = setTimeout(ask, BM_SEARCH_DELAY_MS);
						});
				  }
				: undefined,
			fields: (fresh
				? [
						{
							fieldtype: "HTML",
							fieldname: "bm_fresh",
							options: `<p class="bm-note">${this.esc(
								__("{0} is new on this bin. Count how many are here now and save, or close this to count it later.", [row.item_name])
							)}</p>`,
						},
				  ]
				: []
			).concat([
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("Counted quantity ({0})", [this.safe(row.stock_uom)]),
					default: row.on_hand,
					reqd: 1,
					description: __(
						"The system shows {0}. Saving posts a Stock Reconciliation: a count correction, not parts used, so it charges no job and can go up as well as down.",
						[this.safe(this.bm.amount(row.on_hand, row.stock_uom))]
					),
				},
			]).concat(at_shelf ? [{ fieldtype: "HTML", fieldname: "bm_split" }] : []),
		});
	}

	// Whether the bundle this tab holds can draw a count's split (BM_SPLIT_LEVEL).
	split_ready() {
		return !!this.bm && Number(this.bm.version) >= BM_SPLIT_LEVEL && typeof this.bm.split_from_plan === "function";
	}

	// "Change whose" (v1.843.0): say again whose the item's latest count at the Project Shelf was. Changes no
	// stock and no GL, only the Project Shelf Tags that name the count's jobs.
	whose_dialog(row) {
		if (!this.split_ready()) return;
		this.ctl.count_whose(row.item_code).then(
			(answer) => {
				const count = answer && answer.count;
				if (!count) {
					frappe.msgprint(__("{0} has not been counted on the Project Shelf, so there is no count to change.", [this.safe(row.item_name)]));
					return;
				}
				let split = null;
				this.save_dialog({
					kind: "whose",
					row,
					title: __("Whose was the count of {0}?", [this.safe(row.item_name)]),
					primary_label: __("Save"),
					values: () => ({ voucher_no: count.voucher_no, change: count.change, jobs: split.jobs() || {} }),
					on_build: (d) => {
						split = this.split_editor(d, row);
						split.show(count);
					},
					fields: [
						{
							fieldtype: "HTML",
							fieldname: "bm_whose_head",
							options: `<p class="bm-muted">${this.esc(
								__("{0}, counted {1}. Changing whose it was changes no stock and charges no job: it only keeps each job's share of the shelf true.", [
									count.voucher_no,
									count.posting_date || "",
								])
							)}</p>`,
						},
						{ fieldtype: "HTML", fieldname: "bm_split" },
					],
				});
			},
			(err) => frappe.msgprint((err && err.message) || __("Could not read the item's count."))
		);
	}

	// The split box: one line per job that holds the item on the shelf (what it holds, and its share of the
	// change), a line for no job, and for a count up a search to give found units to another job. Starts on the
	// plan's own shares (the server's default, or a count's current split). `jobs()` is { project: qty }, ""
	// for no job, or null while there is nothing to split.
	split_editor(d, row) {
		const wrap = d.fields_dict.bm_split.$wrapper;
		const state = { plan: null, jobs: {}, extra: [] };
		let timer = null;
		let seq = 0;
		const uom = row.stock_uom;
		const number = (v) => {
			const n = Number(v);
			return Number.isFinite(n) ? n : 0;
		};
		const line = (key, label, held) => `<tr>
				<td>${this.esc(label)}</td>
				<td class="bm-qty">${held === null ? "" : this.esc(this.bm.amount(held, uom))}</td>
				<td><input type="number" min="0" step="any" class="form-control input-xs bm-split-qty" data-bm-split="${this.esc(key)}"
					value="${this.esc(this.bm.plain(state.jobs[key] || 0))}" aria-label="${this.esc(__("Share of {0}", [label]))}"></td>
			</tr>`;
		const total = () => {
			const plan = state.plan;
			const want = Math.abs(number(plan && plan.change));
			const have = this.bm.split_total(state.jobs);
			const ok = Math.abs(have - want) <= this.bm.TOLERANCE;
			wrap.find(".bm-split-total").html(
				this.esc(__("Shares: {0} of {1}", [this.bm.amount(have, uom), this.bm.amount(want, uom)]))
			).toggleClass("bm-dialog-msg", !ok);
		};
		const draw = () => {
			const plan = state.plan;
			const change = number(plan && plan.change);
			if (!plan || Math.abs(change) <= this.bm.TOLERANCE) {
				wrap.html("");
				return;
			}
			const up = change > 0;
			const rows = (plan.rows || []).map((r) => line(r.project, r.project_name || r.project, number(r.holds)));
			state.extra.forEach((j) => rows.push(line(j.project, j.project_name || j.project, null)));
			if (up || number(plan.unclaimed) > this.bm.TOLERANCE || number(plan.no_job) > this.bm.TOLERANCE) {
				rows.push(line("", __("No job"), up ? null : number(plan.unclaimed)));
			}
			const note = plan.choice
				? `<p class="bm-muted">${this.esc(
						up
							? __("Several jobs hold this item, so the found units start under no job. Give them to the job they were bought for.")
							: __("Several jobs hold this item. The shares start on the oldest delivery first; change them if the missing units were another job's.")
				  )}</p>`
				: "";
			const search = up
				? `<input type="search" class="form-control bm-split-search" autocomplete="off"
						placeholder="${this.esc(__("Another job: type part of its name"))}" aria-label="${this.esc(__("Find a job"))}">
					<div class="bm-split-results"></div>`
				: "";
			wrap.html(`<div class="bm-jobpick">
				<p class="bm-preview-head">${this.esc(__(this.bm.split_question(change, uom)))}</p>
				<p class="bm-muted">${this.esc(__("The count charges no job either way. Naming the job keeps each job's share of the Project Shelf true."))}</p>
				${note}
				<table class="table table-condensed bm-split"><thead><tr>
					<th>${this.esc(__("Job"))}</th><th>${this.esc(__("On the shelf"))}</th><th>${this.esc(up ? __("Found") : __("Counted off"))}</th>
				</tr></thead><tbody>${rows.join("")}</tbody></table>
				<p class="bm-split-total"></p>
				${search}
			</div>`);
			total();
		};
		wrap.on("input change", ".bm-split-qty", (e) => {
			state.jobs[e.currentTarget.getAttribute("data-bm-split")] = number(e.currentTarget.value);
			total();
		});
		wrap.on("input", ".bm-split-search", (e) => {
			const query = String(e.currentTarget.value || "").trim();
			clearTimeout(timer);
			timer = setTimeout(() => {
				const mine = ++seq;
				const results = wrap.find(".bm-split-results");
				if (!query) return results.html("");
				this.ctl.search_jobs(query).then(
					(found) => {
						if (mine !== seq) return;
						const known = new Set([...(state.plan.rows || []).map((r) => r.project), ...state.extra.map((j) => j.project)]);
						const offer = (found || []).filter((j) => !known.has(j.project));
						results.html(
							offer.length
								? `<ul class="bm-pick-list">${offer
										.map((j) => `<li><button type="button" class="bm-pick" data-bm-split-add="${this.esc(j.project)}"
											data-bm-split-name="${this.esc(j.project_name || j.project)}">${this.esc(j.project_name || j.project)}</button></li>`)
										.join("")}</ul>`
								: `<p class="bm-muted">${this.esc(__("No job matches."))}</p>`
						);
					},
					() => mine === seq && results.html("")
				);
			}, BM_SEARCH_DELAY_MS);
		});
		wrap.on("click", "[data-bm-split-add]", (e) => {
			const project = e.currentTarget.getAttribute("data-bm-split-add");
			state.extra.push({ project, project_name: e.currentTarget.getAttribute("data-bm-split-name") || project });
			if (!(project in state.jobs)) state.jobs[project] = 0;
			draw();
		});
		return {
			show: (plan) => {
				state.plan = plan;
				state.extra = [];
				state.jobs = plan ? this.bm.split_from_plan(plan) : {};
				draw();
			},
			clear: () => {
				state.plan = null;
				state.jobs = {};
				draw();
			},
			jobs: () => {
				const change = state.plan ? Number(state.plan.change) || 0 : 0;
				if (!state.plan || Math.abs(change) <= this.bm.TOLERANCE) return null;
				const out = {};
				Object.keys(state.jobs).forEach((key) => {
					const qty = number(state.jobs[key]);
					if (qty > this.bm.TOLERANCE) out[key] = qty;
				});
				return out;
			},
		};
	}

	// "Which job?" in a Move or Send to boneyard dialog (v1.812.0, for the Project Shelf's v1.804.0).
	// Everything on the Project Shelf belongs to a job, and whose it is is read from the job on each
	// stock ledger row, so a move onto or off the shelf has to name one or the shelf's by-project
	// numbers drift. `rule` says when (logic.shelf_move): "off" lists the jobs that hold the item
	// there and starts on the only one when the server says those jobs account for every unit of it
	// (shelf_jobs_exact); otherwise, and always for "onto", the person picks, by name if need be.
	// With no rule the picker draws nothing and gives no job: the dialog is the one it always was.
	//
	// Drawn into an HTML field, whose wrapper always exists (a Data field that starts hidden has no
	// input to listen on: see move_dialog). The search box is drawn once per question and only the
	// results under it are replaced, so typing is never interrupted.
	// `opts` (v1.937.0, Add item here and Used on the job): `why`, the line under the question; `holders`, whether a
	// take lists the jobs that hold the item on the shelf; `sites_only`, a search of the jobs that keep a site only.
	job_picker(d, row, opts) {
		const o = opts || {};
		const wrap = d.fields_dict.bm_job.$wrapper;
		const state = { rule: null, chosen: null, jobs: [], loaded: false, loading: false };
		// The rules that start from the jobs holding the item on the shelf: a move off it, and a take there.
		const holders = (rule) => rule === "off" || (rule === "take" && !!o.holders);
		const chosen_label = () => {
			const words = this.bm.JOB_CHOSEN && this.bm.JOB_CHOSEN[state.rule];
			if (words) return __(words);
			return state.rule === "off" ? __("Bought for") : __("Set aside for");
		};
		const names = {};
		let timer = null;
		let seq = 0;
		const remember = (jobs) => (jobs || []).forEach((j) => (names[j.project] = j.project_name || j.project));
		const list = (jobs, label) =>
			`<ul class="bm-pick-list">${jobs
				.map((j) => `<li><button type="button" class="bm-pick" data-bm-job="${this.esc(j.project)}">${this.esc(label(j))}</button></li>`)
				.join("")}</ul>`;
		const draw = () => {
			if (!state.rule) {
				wrap.html("");
				return;
			}
			if (state.chosen) {
				wrap.html(
					`<div class="bm-chosen">${this.esc(chosen_label())} <b>${this.esc(
						names[state.chosen] || state.chosen
					)}</b> <button type="button" class="btn btn-xs btn-default" data-bm-job-change="1">${this.esc(__("Change"))}</button></div>`
				);
				return;
			}
			let held = "";
			if (holders(state.rule)) {
				if (state.loading) held = `<p class="bm-muted">${this.esc(__("Finding the jobs that hold it…"))}</p>`;
				else if (state.jobs.length) held = list(state.jobs, (j) => this.bm.job_label(j, row.stock_uom));
				else held = `<p class="bm-muted">${this.esc(__("No job is on record for this item on the shelf. Find the job by name."))}</p>`;
			}
			wrap.html(
				`<div class="bm-jobpick"><p class="bm-preview-head">${this.esc(__(this.bm.JOB_QUESTIONS[state.rule]))}</p>
				<p class="bm-muted">${this.esc(o.why || __("Everything on the Project Shelf belongs to a job, so this move names it."))}</p>
				${held}
				<input type="search" class="form-control bm-job-search" autocomplete="off"
					placeholder="${this.esc(__("Find a job: type part of its name"))}" aria-label="${this.esc(__("Find a job"))}">
				<div class="bm-job-results"></div></div>`
			);
		};
		let load_seq = 0;
		const load = () => {
			state.loading = true;
			const mine = ++load_seq;
			this.ctl.shelf_jobs(row.item_code).then((answer) => {
				if (mine !== load_seq) return;
				state.loading = false;
				state.loaded = true;
				state.jobs = answer.jobs || [];
				remember(state.jobs);
				if (answer.preselect && !state.chosen) state.chosen = answer.preselect.project;
				draw();
			});
		};
		const search = (query) => {
			const mine = ++seq;
			const results = wrap.find(".bm-job-results");
			if (!query) {
				results.html("");
				return;
			}
			results.html(`<p class="bm-muted">${this.esc(__("Searching…"))}</p>`);
			this.ctl.search_jobs(query, !!o.sites_only).then(
				(rows) => {
					if (mine !== seq) return;
					rows = rows || [];
					remember(rows);
					results.html(
						rows.length
							? list(rows, (j) => (j.customer ? `${j.project_name || j.project} · ${j.customer}` : j.project_name || j.project))
							: `<p class="bm-muted">${this.esc(__("No job matches."))}</p>`
					);
				},
				(err) => {
					if (mine === seq) results.html(`<p class="bm-dialog-msg">${this.esc((err && err.message) || "")}</p>`);
				}
			);
		};
		wrap.on("click", "[data-bm-job]", (e) => {
			state.chosen = e.currentTarget.getAttribute("data-bm-job");
			draw();
		});
		wrap.on("click", "[data-bm-job-change]", () => {
			state.chosen = null;
			draw();
		});
		wrap.on("input", ".bm-job-search", (e) => {
			const query = String(e.currentTarget.value || "").trim();
			clearTimeout(timer);
			timer = setTimeout(() => search(query), BM_SEARCH_DELAY_MS);
		});
		return {
			set_rule: (rule) => {
				if (rule === state.rule) return;
				state.rule = rule || null;
				if (holders(state.rule) && !state.loaded && !state.loading) load();
				draw();
			},
			rule: () => state.rule,
			project: () => (state.rule && state.chosen ? state.chosen : ""),
			// Another item was picked (Add item here): the jobs that held the last one are not this one's.
			reset: () => {
				load_seq += 1;
				state.rule = null;
				state.chosen = null;
				state.jobs = [];
				state.loaded = false;
				state.loading = false;
				draw();
			},
		};
	}

	boneyard_dialog(row) {
		const perms = this.perms();
		let picker = null;
		this.save_dialog({
			kind: "boneyard",
			row,
			title: __("Send {0} to the boneyard", [this.safe(row.item_name)]),
			primary_label: __("Send to boneyard"),
			// From the Project Shelf the trip names the job the stock was bought for (job_picker).
			values: (d, picked) => Object.assign({}, picked || {}, { project: picker.project(), job_rule: picker.rule() }),
			on_build: (d) => {
				picker = this.job_picker(d, row);
				picker.set_rule(this.ctl.job_rule(this.here(), perms.boneyard));
			},
			fields: [
				{ fieldtype: "HTML", fieldname: "bm_job" },
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("Quantity ({0})", [this.safe(row.stock_uom)]),
					default: row.on_hand,
					reqd: 1,
					description: __("Moves the stock to {0}. If that empties this bin, the item comes off it.", [this.safe(perms.boneyard_name)]),
				},
			],
		});
	}

	move_dialog(row) {
		const perms = this.perms();
		let chosen = null;
		let make_home = this.bm.make_home_after_qty(null, row.on_hand, row.on_hand);
		// "Make <bin> this item's bin" starts hidden, and Frappe builds a control's input only while the control
		// is shown (ControlBaseInput.refresh_input: make_input() is inside `if (disp_status != "None")`, and a
		// hidden df is "None"). So its $input does not exist when the dialog is built, and listening on it then
		// threw, which stopped the dialog from ever opening: the Move button did nothing (TASK-2026-02919,
		// the purchasing agent's report, on every release since v1.693.0). The listener is attached the first time the box
		// is shown, once its input exists. A programmatic set_value does not fire a DOM `change`, so only the
		// person's own tick counts as touching it.
		let home_bound = false;
		const bind_home = (d) => {
			const input = d.fields_dict.make_home.$input;
			if (home_bound || !input) return;
			home_bound = true;
			input.on("change", () => {
				make_home = this.bm.make_home_touched(input.prop("checked"));
			});
		};
		// "Which job?" when the move is onto or off the Project Shelf (job_picker); decided again each
		// time the destination changes, since a job site needs none.
		let picker = null;
		const sync_job = () => picker && picker.set_rule(this.ctl.job_rule(this.here(), chosen && chosen.warehouse));
		const sync_home = (d) => {
			const offered = this.bm.make_home_offered(perms, chosen && chosen.warehouse, chosen && this.bm.views.bin_kind(chosen));
			d.set_df_property("make_home", "hidden", offered ? 0 : 1);
			if (!offered) return;
			bind_home(d);
			d.set_df_property("make_home", "label", __("Make {0} this item's bin", [this.safe(chosen.warehouse_name)]));
			if (!!d.get_value("make_home") !== make_home.value) d.set_value("make_home", make_home.value ? 1 : 0);
		};
		const draw_dest = (d) => {
			const wrap = d.fields_dict.dest_list.$wrapper;
			if (chosen) {
				wrap.html(
					`<div class="bm-chosen">${this.esc(__("Moving to"))} <b>${this.esc(chosen.warehouse_name)}</b>
					<button type="button" class="btn btn-xs btn-default" data-bm-change="1">${this.esc(__("Change"))}</button></div>`
				);
				return;
			}
			const list = this.ctl.destinations(d.get_value("dest_search") || "");
			wrap.html(
				list.length
					? `<ul class="bm-pick-list">${list
							.map(
								(b) =>
									`<li><button type="button" class="bm-pick" data-bm-dest="${this.esc(b.warehouse)}">${this.esc(b.warehouse_name)}
									<span class="bm-muted">${this.esc(b.trail || "")}</span></button></li>`
							)
							.join("")}</ul>`
					: `<p class="bm-muted">${this.esc(__("No other bin matches."))}</p>`
			);
		};
		this.save_dialog({
			kind: "move",
			row,
			title: __("Move {0}", [this.safe(row.item_name)]),
			primary_label: __("Move"),
			fields: [
				{ fieldtype: "Data", fieldname: "dest_search", label: __("Move to bin"), placeholder: __("Type part of a bin's name") },
				{ fieldtype: "HTML", fieldname: "dest_list" },
				{ fieldtype: "HTML", fieldname: "bm_job" },
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("Quantity ({0})", [this.safe(row.stock_uom)]),
					default: row.on_hand,
					reqd: 1,
					description: __("{0} here.", [this.safe(this.bm.amount(row.on_hand, row.stock_uom))]),
				},
				{
					fieldtype: "Check",
					fieldname: "make_home",
					label: __("Make the destination this item's bin"),
					hidden: 1,
					description: __("Ticked when everything here moves. Stock left behind keeps this bin's claim on the item."),
				},
			],
			values: (d, picked) => ({
				to_warehouse: chosen && chosen.warehouse,
				qty: picked && picked.qty !== undefined ? picked.qty : d.get_value("qty"),
				make_home:
					this.bm.make_home_offered(perms, chosen && chosen.warehouse, chosen && this.bm.views.bin_kind(chosen)) && !!d.get_value("make_home"),
				project: picker.project(),
				job_rule: picker.rule(),
			}),
			on_build: (d) => {
				picker = this.job_picker(d, row);
				d.fields_dict.dest_search.$input.on("input", () => draw_dest(d));
				d.fields_dict.dest_list.$wrapper.on("click", "[data-bm-dest]", (e) => {
					const name = e.currentTarget.getAttribute("data-bm-dest");
					// The full list, never the capped one on screen: a bin past the first 30 is still a bin.
					chosen = this.ctl.bin(name);
					draw_dest(d);
					sync_home(d);
					sync_job();
				});
				d.fields_dict.dest_list.$wrapper.on("click", "[data-bm-change]", () => {
					chosen = null;
					draw_dest(d);
					sync_home(d);
					sync_job();
					d.fields_dict.dest_search.$input.trigger("focus");
				});
				// The box is decided again on every change of quantity, until the person touches it.
				d.fields_dict.qty.$input.on("input change", () => {
					make_home = this.bm.make_home_after_qty(make_home, d.fields_dict.qty.$input.val(), row.on_hand);
					sync_home(d);
				});
				draw_dest(d);
				sync_home(d);
				sync_job();
			},
		});
	}

	unassign_dialog(row) {
		const perms = this.perms();
		const where = (this.ctl.state.location && this.ctl.state.location.warehouse_name) || this.here();
		const plan = this.bm.unassign_plan(row, perms, this.here());
		if (plan.direct) {
			this.save_dialog({
				kind: "unassign",
				row,
				title: __("Unassign {0}", [this.safe(row.item_name)]),
				primary_label: __("Unassign"),
				fields: [
					{
						fieldtype: "HTML",
						fieldname: "bm_text",
						options: `<p>${this.esc(
							__("Take {0} off {1}? Nothing is on hand here, so no stock moves. You can undo it.", [row.item_name, where])
						)}</p>`,
					},
				],
			});
			return;
		}
		// Stock is still here, and unassign refuses that: first empty the bin, by Move or the boneyard.
		const d = new frappe.ui.Dialog({
			title: __("Unassign {0}", [this.safe(row.item_name)]),
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "bm_text",
					options: `<p>${this.esc(
						__("{0} is still on hand here. Move it to another bin or send it to the boneyard first; when this bin is empty the item comes off it.", [
							this.bm.amount(row.on_hand, row.stock_uom),
						])
					)}</p>
					<div class="bm-choices">${plan.options
						.map(
							(a) =>
								`<button type="button" class="btn btn-sm btn-default" data-bm-next="${a}">${this.esc(__(this.bm.ACTION_LABELS[a]))}…</button>`
						)
						.join(" ")}</div>
					${plan.options.length ? "" : `<p class="bm-muted">${this.esc(__("You cannot move stock. Ask a Stock Manager."))}</p>`}`,
				},
			],
		});
		d.fields_dict.bm_text.$wrapper.on("click", "[data-bm-next]", (e) => {
			const next = e.currentTarget.getAttribute("data-bm-next");
			d.hide();
			if (next === "move") this.move_dialog(row);
			else if (next === "boneyard") this.boneyard_dialog(row);
		});
		d.show();
	}

	// ------------------------------------------------------------------ Add item here (v1.937.0, ER-2026-1360795)

	// The Project Shelf, the boneyard and a job site take no item as its bin, so Add existing item and New item (an
	// assign) are not offered there. This is their door. Step one finds the item, or makes it with New item; step
	// two asks where these came from, and the answer decides the document (logic.add_sources): a transfer from
	// where it is recorded, a receipt on its purchase order, or a Material Receipt at the cost on record for stock
	// on no record, which a stock manager reviews and which needs a one-line reason. Then how many, and a job where
	// the place needs one (logic.add_job_rule). One dialog whose steps are drawn in place, so it adds no history
	// entry. `start` is { item_code, fresh } when New item has just made the item: it is on no record anywhere.
	add_here_dialog(start) {
		const here = this.here();
		if (!here) return null;
		const place = this.ctl.place(here);
		if (this.bm.needs_job_site(place)) return this.site_dialog();
		const perms = this.perms();
		const state = { item: null, fresh: false, loading: false, error: "", sources: [], source: null, choice: null };
		// What the job picker reads: the item picked, once there is one.
		const row = { item_code: "", stock_uom: "" };
		let picker = null;
		let timer = null;
		let seq = 0;
		let item_seq = 0;
		const source = () => state.sources.find((s) => s.key === state.source) || null;
		const choice = () => {
			const s = source();
			return s && state.choice ? s.choices.find((c) => c.value === state.choice) || null : null;
		};
		const usable = () => !!state.item && !state.loading && !state.error;
		// Whether the person has said enough to be asked how many.
		const answered = () => {
			const s = source();
			return usable() && !!s && (s.key === "found" || !!choice());
		};
		const job_rule = () =>
			this.bm.add_job_rule(state.source, place, state.source === "move_here" && state.choice ? this.ctl.job_rule(state.choice, here) : null);
		const sync = (d) => {
			const ready = answered();
			d.set_df_property("qty", "hidden", ready ? 0 : 1);
			d.set_df_property("note", "hidden", ready && state.source === "found" ? 0 : 1);
			if (state.item && state.item.stock_uom) d.set_df_property("qty", "label", __("How many ({0})", [this.safe(state.item.stock_uom)]));
			picker.set_rule(ready ? job_rule() : null);
			const s = source();
			d.get_primary_btn().text(__(s ? s.button : "Add"));
		};
		const search = (d, query) => {
			const results = d.fields_dict.bm_item.$wrapper.find(".bm-add-results");
			const mine = ++seq;
			if (!query) {
				results.html("");
				return;
			}
			results.html(`<p class="bm-muted">${this.esc(__("Searching…"))}</p>`);
			this.ctl.search_items(query).then(
				(rows) => {
					if (mine !== seq) return;
					rows = rows || [];
					const create = perms.can_manage && perms.can_create_items && this.create_ready()
						? ` <button type="button" class="btn btn-xs btn-default" data-bm-add-new="1">${this.esc(__("Create it as a new item"))}</button>`
						: "";
					if (!rows.length) {
						results.html(`<p class="bm-muted">${this.esc(__("No item matches."))}${create}</p>`);
						return;
					}
					results.html(
						`<ul class="bm-pick-list">${rows
							.map((r) => {
								const stocked = !!r.is_stock_item;
								const there = r.on_hand_here ? __("{0} here", [this.bm.plain(r.on_hand_here)]) : "";
								return `<li><button type="button" class="bm-pick" data-bm-item="${this.esc(r.item_code)}" ${stocked ? "" : "disabled"}>
									${this.esc(r.item_name)} <span class="bm-muted">${this.esc(r.item_code)}${
									stocked ? (there ? ` · ${this.esc(there)}` : "") : ` · ${this.esc(__("not kept in stock"))}`
								}</span></button></li>`;
							})
							.join("")}</ul>`
					);
				},
				(err) => {
					if (mine === seq) results.html(`<p class="bm-dialog-msg">${this.esc((err && err.message) || "")}</p>`);
				}
			);
		};
		const draw_item = (d) => {
			const wrap = d.fields_dict.bm_item.$wrapper;
			if (!state.item) {
				const create = perms.can_manage && perms.can_create_items && this.create_ready()
					? `<p class="bm-muted">${this.esc(__("Not in ERPNext yet?"))} <button type="button" class="btn btn-xs btn-default" data-bm-add-new="1">${this.esc(__("New item"))}</button></p>`
					: "";
				wrap.html(
					`<p class="bm-preview-head">${this.esc(__("Which item?"))}</p>
					<input type="search" class="form-control bm-add-search" autocomplete="off"
						placeholder="${this.esc(__("Part number, name or barcode"))}" aria-label="${this.esc(__("Find the item"))}">
					<div class="bm-add-results"></div>${create}`
				);
				return;
			}
			const it = state.item;
			let status = "";
			if (state.loading) status = `<p class="bm-muted">${this.esc(__("Reading where it is…"))}</p>`;
			else if (state.error) status = `<p class="bm-dialog-msg" role="alert">${this.esc(state.error)}</p>`;
			wrap.html(
				`<div class="bm-chosen">${this.esc(__("Adding"))} <b>${this.esc(it.item_name || it.item_code)}</b>
				<span class="bm-muted">${this.esc(it.item_code)}</span>
				<button type="button" class="btn btn-xs btn-default" data-bm-item-change="1">${this.esc(__("Change"))}</button></div>${status}`
			);
		};
		const draw_sources = (d) => {
			const wrap = d.fields_dict.bm_source.$wrapper;
			if (!usable()) {
				wrap.html("");
				return;
			}
			const s = source();
			if (!s) {
				wrap.html(
					`<p class="bm-preview-head">${this.esc(__("Where did these come from?"))}</p><ul class="bm-pick-list">${state.sources
						.map(
							(x) => `<li><button type="button" class="bm-pick" data-bm-source="${this.esc(x.key)}" ${x.enabled ? "" : "disabled"}>${this.esc(
								__(x.label)
							)}${x.why ? ` <span class="bm-muted">${this.esc(__(x.why))}</span>` : ""}</button></li>`
						)
						.join("")}</ul>`
				);
				return;
			}
			// A source with no other open answer (a new item's "Not on any record") cannot be changed.
			const others = state.sources.filter((x) => x.enabled && x.key !== s.key).length;
			const change = others
				? ` <button type="button" class="btn btn-xs btn-default" data-bm-source-change="1">${this.esc(__("Change"))}</button>`
				: "";
			let html = `<div class="bm-chosen">${this.esc(__(s.label))}${change}</div>`;
			if (s.key !== "found") {
				const c = choice();
				const question = s.key === "move_here" ? __("Moved from where?") : __("Which order?");
				if (c) {
					html += `<div class="bm-chosen">${this.esc(c.label)} <button type="button" class="btn btn-xs btn-default" data-bm-choice-change="1">${this.esc(
						__("Change")
					)}</button></div>`;
				} else {
					html += `<p class="bm-preview-head">${this.esc(question)}</p><ul class="bm-pick-list">${s.choices
						.map(
							(x) => `<li><button type="button" class="bm-pick" data-bm-choice="${this.esc(x.value)}" ${x.enabled ? "" : "disabled"}>${this.esc(
								x.label
							)}${x.why ? ` <span class="bm-muted">${this.esc(__(x.why))}</span>` : ""}</button></li>`
						)
						.join("")}</ul>`;
				}
			} else {
				html += `<p class="bm-muted">${this.esc(
					__("Added at the cost on record, and flagged for a stock manager to review. If it was bought on a purchase order, receive it on the order instead.")
				)}</p>`;
			}
			wrap.html(html);
		};
		const redraw = (d) => {
			draw_item(d);
			draw_sources(d);
			sync(d);
		};
		const pick_item = (d, code, fresh) => {
			state.item = { item_code: code, item_name: code, stock_uom: "" };
			state.fresh = !!fresh;
			state.loading = true;
			state.error = "";
			state.sources = [];
			state.source = null;
			state.choice = null;
			row.item_code = code;
			row.stock_uom = "";
			picker.reset();
			d.set_value("qty", null);
			const mine = ++item_seq;
			redraw(d);
			this.ctl.item_here(code).then(
				(it) => {
					if (mine !== item_seq) return;
					state.loading = false;
					if (!it) state.error = __("There is no item {0}.", [code]);
					else if (it.blocked) state.error = it.blocked;
					else if (!Number(it.is_stock_item)) state.error = __("{0} is not kept in stock, so it can't be added to a place.", [it.item_name || code]);
					if (it) state.item = it;
					if (!state.error) {
						row.stock_uom = it.stock_uom;
						state.sources = this.bm.add_sources(it, perms, place, state.fresh);
						// The one open answer is chosen for them: a new item is on no record anywhere.
						const open = state.sources.filter((x) => x.enabled);
						if (state.fresh && open.length === 1) state.source = open[0].key;
						if (!open.length) state.error = __("Nothing can be added here for it: {0}", [state.sources.map((x) => __(x.why)).join(" ")]);
					}
					redraw(d);
				},
				(err) => {
					if (mine !== item_seq) return;
					state.loading = false;
					state.error = (err && err.message) || __("Could not read the item.");
					redraw(d);
				}
			);
		};
		const name = place ? (this.ctl.bin(here) || {}).warehouse_name || here : here;
		const d = this.save_dialog({
			kind: (given) => given.kind,
			row: null,
			title: __("Add an item to {0}", [this.safe(name)]),
			primary_label: __("Add"),
			fields: [
				{ fieldtype: "HTML", fieldname: "bm_item" },
				{ fieldtype: "HTML", fieldname: "bm_source" },
				{ fieldtype: "HTML", fieldname: "bm_job" },
				{ fieldtype: "Float", fieldname: "qty", label: __("How many"), hidden: 1 },
				{
					fieldtype: "Data",
					fieldname: "note",
					label: __("Why are these here?"),
					hidden: 1,
					description: __("One line for the stock manager who reviews it, for example: left over from the job, found in the van."),
				},
			],
			values: (dialog, picked) => {
				const s = source();
				const c = choice();
				const out = {
					kind: s ? s.key : "add_here",
					item_code: usable() ? state.item.item_code : "",
					stock_uom: state.item ? state.item.stock_uom : "",
					qty: picked && picked.qty !== undefined ? picked.qty : dialog.get_value("qty"),
					job_rule: picker.rule(),
					project: picker.project(),
				};
				if (s && s.key === "move_here") Object.assign(out, { source: c ? c.value : "", max: c ? c.qty : null });
				if (s && s.key === "receive") out.purchase_order_item = c ? c.value : "";
				if (s && s.key === "found") out.note = (picked && picked.note) || dialog.get_value("note") || "";
				return out;
			},
			on_build: (dialog) => {
				picker = this.job_picker(dialog, row, { holders: false });
				const item = dialog.fields_dict.bm_item.$wrapper;
				item.on("input", ".bm-add-search", (e) => {
					const query = String(e.currentTarget.value || "").trim();
					clearTimeout(timer);
					timer = setTimeout(() => search(dialog, query), BM_SEARCH_DELAY_MS);
				});
				item.on("click", "[data-bm-item]", (e) => pick_item(dialog, e.currentTarget.getAttribute("data-bm-item"), false));
				item.on("click", "[data-bm-item-change]", () => {
					item_seq += 1;
					state.item = null;
					state.loading = false;
					state.error = "";
					state.sources = [];
					state.source = null;
					state.choice = null;
					picker.reset();
					redraw(dialog);
				});
				// New item, then back here with it: what was typed goes into its boxes (logic.create_prefill).
				item.on("click", "[data-bm-add-new]", () => {
					const box = item.find(".bm-add-search");
					const typed = String((box && box.val && box.val()) || "").trim();
					dialog.hide();
					this.create_dialog(this.bm.create_prefill(typed), (code) => this.add_here_dialog({ item_code: code, fresh: true }));
				});
				const sources = dialog.fields_dict.bm_source.$wrapper;
				sources.on("click", "[data-bm-source]", (e) => {
					state.source = e.currentTarget.getAttribute("data-bm-source");
					state.choice = null;
					redraw(dialog);
				});
				sources.on("click", "[data-bm-source-change]", () => {
					state.source = null;
					state.choice = null;
					redraw(dialog);
				});
				sources.on("click", "[data-bm-choice]", (e) => {
					state.choice = e.currentTarget.getAttribute("data-bm-choice");
					const c = choice();
					// All of it to start with: what is free to move there, or what is still to come on the order.
					if (c && c.qty > 0) dialog.set_value("qty", c.qty);
					redraw(dialog);
				});
				sources.on("click", "[data-bm-choice-change]", () => {
					state.choice = null;
					redraw(dialog);
				});
				if (start && start.item_code) pick_item(dialog, start.item_code, !!start.fresh);
				else redraw(dialog);
			},
		});
		return d;
	}

	// Add item here at a job site with no job of its own (v1.937.0; production's hand-made Job Site - SF). Stock
	// there is charged to no job, so the items are added at the job's own site instead: the person names the job,
	// its site opens (Controller.open_site), and what is at this site can be brought over from it with Moved here.
	site_dialog() {
		const here = this.here();
		const name = (this.ctl.bin(here) || {}).warehouse_name || here;
		let picker = null;
		return this.save_dialog({
			kind: "site",
			row: null,
			title: __("Add items for a job"),
			primary_label: __("Open the job's site"),
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "bm_site_text",
					options: `<p>${this.esc(__("{0} has no job of its own, so stock added here is charged to no job.", [name]))}</p>
						<p class="bm-muted">${this.esc(
							__("Pick the job these are for. Its own site opens, and you add the items there. What is here already can be brought over from {0}.", [name])
						)}</p>`,
				},
				{ fieldtype: "HTML", fieldname: "bm_job" },
			],
			values: () => ({ project: picker.project() }),
			submit: (given) => this.ctl.open_site(given.project),
			on_build: (d) => {
				picker = this.job_picker(d, { item_code: "", stock_uom: "" }, {
					sites_only: true,
					why: __("Only the jobs that keep material on site are listed."),
				});
				picker.set_rule("site");
			},
		});
	}

	// Used on the job (v1.937.0): a take (api.stock_scan.take, a Material Issue) from the Project Shelf or a job site.
	// At a job's site it is charged to that job (job_site_rules.site_take_project), so nothing is asked; at the
	// shelf, and at a site with no job of its own, the person names the job (logic.take_rule), and at the shelf the
	// jobs that hold the item are listed first.
	take_dialog(row) {
		const here = this.here();
		const place = this.ctl.place(here);
		const rule = this.bm.take_rule(place);
		const at_shelf = !!place && place.kind === "shelf";
		const charged =
			place && place.kind === "site" && place.project
				? __("Charged to {0}, the job this site is for.", [this.safe(place.project_name)])
				: __("Posts a Material Issue from here, charged to the job.");
		let picker = null;
		return this.save_dialog({
			kind: "take",
			row,
			title: __("Used on the job: {0}", [this.safe(row.item_name)]),
			primary_label: __("Used on the job"),
			values: (d, picked) => Object.assign({}, picked || {}, { project: picker.project(), job_rule: picker.rule() }),
			on_build: (d) => {
				picker = this.job_picker(d, row, {
					holders: at_shelf,
					why: at_shelf
						? __("Everything on the Project Shelf belongs to a job, so the take names the job it was used on.")
						: __("This job site has no job of its own, so the take names the job it was used on."),
				});
				picker.set_rule(rule);
			},
			fields: [
				{ fieldtype: "HTML", fieldname: "bm_job" },
				{
					fieldtype: "Float",
					fieldname: "qty",
					label: __("How many were used ({0})", [this.safe(row.stock_uom)]),
					description: charged,
				},
			],
		});
	}

	// "What did one cost?" for an order line with no price (v1.937.0), asked as /stock-scan asks it
	// (logic.orderPriceText): a person who may price the order types the price of one unit in the ORDER's unit, or
	// says it was free and why; one who may only mark it free can do that or stop; one who can do neither is told
	// that purchasing was asked, and nothing is received.
	order_price_dialog(kind, row, given, prompt) {
		const copy = this.bm.orderPriceText(prompt, given.qty);
		const text = (extra) =>
			`<p>${this.esc(copy.lead)}</p>${extra}<p class="bm-muted">${this.esc(copy.note)}</p>`;
		if (!prompt.can_price && !prompt.can_mark_free) {
			const d = new frappe.ui.Dialog({
				title: this.safe(copy.title),
				fields: [{ fieldtype: "HTML", fieldname: "bm_price_text", options: text(`<p>${this.esc(copy.cannot)}</p>`) }],
				primary_action_label: copy.stop,
				primary_action: () => d.hide(),
			});
			d.show();
			return d;
		}
		const fields = [
			{
				fieldtype: "HTML",
				fieldname: "bm_price_text",
				options: text(prompt.can_price ? `<p class="bm-muted">${this.esc(copy.per)}</p>` : `<p>${this.esc(copy.cannot)}</p>`),
			},
		];
		if (prompt.can_price) fields.push({ fieldtype: "Data", fieldname: "order_rate", label: this.safe(copy.label) });
		if (prompt.can_mark_free) {
			fields.push(
				{ fieldtype: "Check", fieldname: "no_charge", label: this.safe(copy.free), default: prompt.can_price ? 0 : 1 },
				{ fieldtype: "Data", fieldname: "no_charge_reason", label: this.safe(copy.reasonLabel), description: this.safe(copy.reasonHint) }
			);
		}
		return this.save_dialog({
			kind,
			row,
			title: this.safe(copy.title),
			primary_label: prompt.can_price ? copy.button : copy.free,
			fields,
			// Free, with its reason; else the price, whose key is always set so a blank box is asked for, not sent.
			values: (d, picked) => {
				const p = picked || {};
				const free = !prompt.can_price || !!(p.no_charge !== undefined ? p.no_charge : d.get_value("no_charge"));
				const out = Object.assign({}, given, { order_uom: prompt.uom });
				if (free) Object.assign(out, { no_charge: 1, no_charge_reason: p.no_charge_reason || d.get_value("no_charge_reason") || "" });
				else out.order_rate = p.order_rate !== undefined ? p.order_rate : d.get_value("order_rate");
				return out;
			},
		});
	}

	add_dialog() {
		let timer = null;
		let seq = 0;
		const d = this.save_dialog({
			kind: "add",
			row: null,
			title: __("Add an existing item to this bin"),
			primary_label: __("Add"),
			fields: [
				{ fieldtype: "Data", fieldname: "query", label: __("Find the item"), placeholder: __("Part number, name or barcode") },
				{ fieldtype: "HTML", fieldname: "results" },
				{ fieldtype: "Data", fieldname: "item_code", label: __("Item"), read_only: 1 },
			],
			values: (dialog) => ({ item_code: dialog.get_value("item_code") }),
			on_build: (dialog) => {
				const results = dialog.fields_dict.results.$wrapper;
				const search = () => {
					const query = (dialog.get_value("query") || "").trim();
					const mine = ++seq;
					if (!query) {
						results.empty();
						return;
					}
					results.html(`<p class="bm-muted">${this.esc(__("Searching…"))}</p>`);
					this.ctl.search_items(query).then(
						(rows) => {
							if (mine !== seq) return;
							rows = rows || [];
							if (!rows.length) {
								results.html(`<p class="bm-muted">${this.esc(__("No item matches."))}${this.no_match_create()}</p>`);
								return;
							}
							results.html(
								`<ul class="bm-pick-list">${rows
									.map((r) => {
										const usable = !!r.is_stock_item;
										const here = r.on_hand_here ? __("{0} here", [this.bm.plain(r.on_hand_here)]) : "";
										return `<li><button type="button" class="bm-pick" data-bm-item="${this.esc(r.item_code)}" ${usable ? "" : "disabled"}>
											${this.esc(r.item_name)} <span class="bm-muted">${this.esc(r.item_code)}${
											usable ? (here ? ` · ${this.esc(here)}` : "") : ` · ${this.esc(__("not kept in stock"))}`
										}</span></button></li>`;
									})
									.join("")}</ul>`
							);
						},
						(err) => {
							if (mine === seq) results.html(`<p class="bm-dialog-msg">${this.esc(err.message || "")}</p>`);
						}
					);
				};
				dialog.fields_dict.query.$input.on("input", () => {
					clearTimeout(timer);
					timer = setTimeout(search, BM_SEARCH_DELAY_MS);
				});
				results.on("click", "[data-bm-item]", (e) => {
					dialog.set_value("item_code", e.currentTarget.getAttribute("data-bm-item"));
				});
				results.on("click", "[data-bm-new]", () => {
					const query = (dialog.get_value("query") || "").trim();
					dialog.hide();
					this.create_dialog(this.bm.create_prefill(query));
				});
			},
		});
		return d;
	}

	// What a search that found nothing offers (v1.894.0): New item, with what was typed in its boxes, to the people
	// who may create one. From an older copy of the bundle, the words it always had.
	no_match_create() {
		const perms = this.perms();
		if (!perms.can_manage || !perms.can_create_items) return "";
		// An older copy offers New item only on a bin, so only there does it point to the button.
		if (!this.create_ready()) return this.here() ? ` ${this.esc(__("Use New item to create it."))}` : "";
		return ` <button type="button" class="btn btn-xs btn-default" data-bm-new="1">${this.esc(__("Create it as a new item"))}</button>`;
	}

	// New item (v1.894.0, Option A): from every screen, the bin optional. Opened at a bin an item may be put on, it
	// starts on that bin; anywhere else on none, and a bin is found by typing part of its name (never the boneyard,
	// the Project Shelf or a job site: logic.create_bins). The checks are the server's either way: check_new_item
	// while typing, then the save's own, the naming guard included. `prefill` is what a search that found nothing
	// carries in (logic.create_prefill).
	//
	// A try whose reply never came (logic.keep_ref) may have saved, so the item and its bin are fixed from then on
	// (lock): a changed bin would send the next try down the other path, and a changed code or name would make a
	// second Item on the bin-less path, which has no client_ref.
	//
	// From a copy of the bundle below BM_CREATE_LEVEL it is the bin's own dialog it always was: this bin, no choice,
	// saved through submit("create").
	//
	// `then` (v1.937.0): called with the new item's code once it is created, by Add item here, which carries on
	// with it.
	create_dialog(prefill, then) {
		const boot = this.ctl.state.boot || {};
		const ready = this.create_ready();
		const here = this.here();
		const start = ready ? this.bm.create_start(this.perms(), this.ctl.state.target) : here;
		if (!ready && !start) return;
		const named = (warehouse) => (warehouse ? this.ctl.bin(warehouse) || { warehouse, warehouse_name: warehouse } : null);
		let bin = named(start);
		let locked = false;
		let last = null; // the preview's latest answer, drawn again when the bin changes
		let timer = null;
		let seq = 0;
		const p = prefill || {};
		const uoms = boot.uoms || [];
		const label = () => (bin ? __("Create and add") : __("Create item"));
		// "Add this one instead" adds to the bin on screen, so it is offered only when that is the bin chosen.
		const instead_ok = () => !!bin && bin.warehouse === here;
		// The bin line, and under it the bins that match what is typed, whether or not one is chosen: picking one
		// replaces the choice. `query` overrides the box (a pick clears it).
		const draw_bin = (d, query) => {
			const wrap = d.fields_dict.bin_list.$wrapper;
			const typed = locked ? "" : String(query === undefined ? d.get_value("bin_search") || "" : query).trim();
			let head = "";
			if (bin) {
				const none = locked
					? ""
					: ` <button type="button" class="btn btn-xs btn-default" data-bm-change="1">${this.esc(__("No bin"))}</button>`;
				head = `<div class="bm-chosen">${this.esc(__("Goes on"))} <b>${this.esc(bin.warehouse_name)}</b>${none}</div>`;
			} else if (locked) {
				head = `<p class="bm-muted">${this.esc(__("On no bin, as the first try was sent."))}</p>`;
			} else if (!typed) {
				head = `<p class="bm-muted">${this.esc(
					__("On no bin: the item is created on its own, and you add it to its bin later. To put it on one now, type part of the bin's name.")
				)}</p>`;
			}
			let found = "";
			if (typed) {
				const list = this.bm.create_bins(this.boot_bins(), this.perms(), typed).filter((b) => !bin || b.warehouse !== bin.warehouse);
				found = list.length
					? `<ul class="bm-pick-list">${list
							.map(
								(b) =>
									`<li><button type="button" class="bm-pick" data-bm-bin="${this.esc(b.warehouse)}">${this.esc(b.warehouse_name)}
									<span class="bm-muted">${this.esc(b.trail || "")}</span></button></li>`
							)
							.join("")}</ul>`
					: `<p class="bm-muted">${this.esc(__("No bin matches. A new item can go on a bin, never the boneyard, the Project Shelf or a job site."))}</p>`;
			}
			wrap.html(head + found);
			d.get_primary_btn().text(label());
			if (last) this.draw_preview(d, last, instead_ok());
		};
		// A try whose reply never came may have saved: from then on the item and its bin stay exactly as they were
		// sent. On the bin-less path there is no client_ref, so a changed code or name sent again would make a second
		// Item rather than find the first.
		const lock = (d) => {
			locked = true;
			["item_code", "item_name", "item_group", "stock_uom", "bin_search"].forEach((field) => d.set_df_property(field, "read_only", 1));
			draw_bin(d);
		};
		// `dialog` is read only by the save's catch, after a click, by which time it is set.
		const dialog = this.save_dialog({
			kind: "create",
			row: null,
			title: ready ? __("New item") : __("New item on this bin"),
			primary_label: label(),
			fields: [
				{
					fieldtype: "Data",
					fieldname: "item_code",
					label: __("Part or model number"),
					reqd: 1,
					default: p.item_code,
					description: __("Exactly as printed on the part or its box."),
				},
				{
					fieldtype: "Data",
					fieldname: "item_name",
					label: __("Name"),
					reqd: 1,
					default: p.item_name,
					description: __("What it is, for example FITTING, ELBOW, PVC, 2 IN."),
				},
				{ fieldtype: "Select", fieldname: "item_group", label: __("Group"), options: [""].concat(boot.item_groups || []), reqd: 1 },
				{ fieldtype: "Select", fieldname: "stock_uom", label: __("Unit"), options: uoms, default: uoms[0], reqd: 1 },
				{ fieldtype: "HTML", fieldname: "preview" },
			].concat(
				ready
					? [
							{ fieldtype: "Data", fieldname: "bin_search", label: __("Put it on a bin (optional)"), placeholder: __("Type part of a bin's name") },
							{ fieldtype: "HTML", fieldname: "bin_list" },
					  ]
					: []
			),
			values: (d) =>
				Object.assign(
					{
						item_code: d.get_value("item_code"),
						item_name: d.get_value("item_name"),
						item_group: d.get_value("item_group"),
						stock_uom: d.get_value("stock_uom"),
					},
					ready ? { warehouse: bin ? bin.warehouse : "" } : {}
				),
			// A reply that never came may have saved: from then on the bin stays as it was sent.
			submit: ready
				? (given, ref) =>
						this.ctl.create_item(given, ref).then(
							(out) => {
								const code = (out && out.result && out.result.item_code) || String(given.item_code || "").trim();
								if (then && code) setTimeout(() => then(code), 0);
								return out;
							},
							(err) => {
								if (err && err.keep_ref && err.error && !locked) lock(dialog);
								return Promise.reject(err);
							}
						)
				: undefined,
			on_build: (d) => {
				const preview = d.fields_dict.preview.$wrapper;
				const check = () => {
					const values = {
						item_code: d.get_value("item_code"),
						item_name: d.get_value("item_name"),
						item_group: d.get_value("item_group"),
						stock_uom: d.get_value("stock_uom"),
					};
					if (!values.item_code && !values.item_name) {
						last = null;
						preview.empty();
						d.get_primary_btn().prop("disabled", false);
						return;
					}
					const mine = ++seq;
					this.ctl.check_new_item(values).then(
						(out) => {
							if (mine !== seq) return;
							last = out || {};
							this.draw_preview(d, last, instead_ok());
						},
						() => {
							// The preview is advice: the naming guard still judges the Item when it is created.
							if (mine === seq) {
								last = null;
								preview.empty();
							}
						}
					);
				};
				const later = () => {
					clearTimeout(timer);
					timer = setTimeout(check, BM_SEARCH_DELAY_MS);
				};
				d.fields_dict.item_code.$input.on("input", later);
				d.fields_dict.item_name.$input.on("input", later);
				preview.on("click", "[data-bm-instead]", (e) => {
					const code = e.currentTarget.getAttribute("data-bm-instead");
					d.hide();
					this.ctl.quick("add", null, { item_code: code }).catch((err) => {
						this.ctl.state.notice = { message: err.message || __("Could not save."), error: true };
						this.render();
					});
				});
				preview.on("click", "[data-bm-group]", (e) => d.set_value("item_group", e.currentTarget.getAttribute("data-bm-group")));
				if (ready) {
					d.fields_dict.bin_search.$input.on("input", () => draw_bin(d));
					const list = d.fields_dict.bin_list.$wrapper;
					list.on("click", "[data-bm-bin]", (e) => {
						if (locked) return;
						// The full list, never the capped one on screen.
						bin = named(e.currentTarget.getAttribute("data-bm-bin"));
						d.set_value("bin_search", "");
						draw_bin(d, "");
					});
					list.on("click", "[data-bm-change]", () => {
						if (locked) return;
						bin = null;
						draw_bin(d);
						d.fields_dict.bin_search.$input.trigger("focus");
					});
					draw_bin(d);
				}
				// Carried in from a search that found nothing: its preview at once.
				if (p.item_code || p.item_name) check();
			},
		});
		return dialog;
	}

	// api.stock_scan.check_new_item's answer: already here, what the naming guard will refuse, what
	// is like it, and advice. An existing or usable similar item can be added instead, to the bin on
	// screen, when that is where the new item was going (`instead_ok`; v1.894.0).
	draw_preview(d, out, instead_ok) {
		const parts = [];
		const instead = (row) =>
			instead_ok !== false && row.usable && row.stocked
				? ` <button type="button" class="btn btn-xs btn-default" data-bm-instead="${this.esc(row.item_code)}">${this.esc(__("Add this one instead"))}</button>`
				: row.refusal
				? ` <span class="bm-muted">${this.esc(row.refusal)}</span>`
				: "";
		if (out.exists) {
			parts.push(`<p class="bm-dialog-msg">${this.esc(__("{0} is already in ERPNext.", [out.exists.item_code]))}${instead(out.exists)}</p>`);
		}
		if (out.blocking && out.blocking.length) {
			const head = out.will_refuse ? __("Creating it will be refused:") : __("From {0} this will be refused:", [out.refuse_from || ""]);
			parts.push(
				`<div class="bm-dialog-msg"><p>${this.esc(head)}</p><ul>${out.blocking.map((f) => `<li>${this.esc(f.message)}</li>`).join("")}</ul></div>`
			);
		}
		if (out.similar && out.similar.length) {
			parts.push(
				`<p class="bm-preview-head">${this.esc(__("Already in ERPNext and alike:"))}</p><ul class="bm-similar">${out.similar
					.map((s) => `<li>${this.esc(s.item_name)} <span class="bm-muted">${this.esc(s.item_code)}</span>${instead(s)}</li>`)
					.join("")}</ul>`
			);
		}
		if (out.suggested_group && !d.get_value("item_group")) {
			parts.push(
				`<p class="bm-muted">${this.esc(__("Items like it are in {0}.", [out.suggested_group]))}
				<button type="button" class="btn btn-xs btn-default" data-bm-group="${this.esc(out.suggested_group)}">${this.esc(__("Use it"))}</button></p>`
			);
		}
		if (out.advice && out.advice.length) {
			parts.push(`<ul class="bm-advice">${out.advice.map((f) => `<li>${this.esc(f.message)}</li>`).join("")}</ul>`);
		}
		d.fields_dict.preview.$wrapper.html(parts.join(""));
		d.get_primary_btn().prop("disabled", !!(out.exists || out.will_refuse));
	}
}
