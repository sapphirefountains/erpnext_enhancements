/*
 * Bin Manager (v1.693.0): the page's state and its server calls, with no DOM. The page script hands
 * it an `env` and draws whatever `state` says each time `env.render()` is called; the node harness
 * (scripts/test_bin_manager.mjs) hands it a model of the v16 router instead.
 *
 *   env.call(method, args, opts)   sf_kit.call(..., { quiet: true }): a promise of r.message that
 *                                  rejects { status, message, exc_type, session_expired }
 *   env.get_route()                frappe.get_route()
 *   env.set_route(route, replace)  frappe.set_route, with frappe.route_flags.replace_route for a replace
 *   env.route_options()            frappe.route_options (the address's query lands there too)
 *   env.clear_route_options()      frappe.route_options = null
 *   env.history_state() / env.tag_state(obj) / env.history_back()
 *   env.replace_query(query)       the address's query, in place (history.replaceState): no entry
 *   env.render()                   draw `state`
 *   env.now() / env.random()       for client_ref
 *
 * HISTORY. The picker and each bin are routes, so frappe owns history: picking a bin is one
 * set_route (one entry), Back is the browser's and lands on the picker through on_page_show, and
 * Forward lands on the bin the same way. Nothing else here routes: a save, an undo, a refresh or a
 * dialog changes `state` and redraws. The bin entry this page pushed is tagged (history.state
 * bm_from), so the page's own "All bins" steps back through it instead of stacking a second picker
 * entry; a bin opened from a link has no tag, and "All bins" then pushes the picker.
 *
 * VIEWS AND FILTERS (v1.812.0). By project, one job, Job sites and Problems are routes too, so
 * each is a history entry like the picker and a bin. The picker's FILTERS are not: they are
 * written into the picker's own address in place (env.replace_query), so typing or ticking a
 * filter never adds an entry, and Back from a bin lands on the picker with its filters, read
 * back out of the address like any deep link. The address is the truth: a picker address with
 * no query is a picker with no filters.
 *
 * NEW ITEM (v1.894.0) is offered on every screen, the bin optional (create_item). A create onto a
 * bin other than the one on screen opens that bin: one set_route, one entry, so Back returns to the
 * screen the dialog was opened on. The save's notice is carried across that one route change
 * (carry_notice), and the new item's count is offered on the bin once its list holds the item
 * (count_next, take_count_next).
 *
 * ADD ITEM HERE (v1.937.0, ER-2026-1360795) is a save like any other (submit), with the kind the person's
 * answer to "Where did these come from?" names. Its reads are item_here (the item at the place on screen: where
 * else it is, its open order lines) and, at a job site with no job of its own, open_site, which opens the job's
 * own site and goes to it: one set_route, one entry, the notice carried across as New item's is.
 */

import * as logic from "./logic.js";
import * as views from "./views.js";

export class Controller {
	constructor(env) {
		this.env = env;
		this.state = {
			target: null,
			boot: null,
			boot_error: null,
			boot_stale: false,
			location: null,
			location_error: null,
			loading_location: false,
			recent: [],
			notice: null,
			// The picker's filters (views.default_filters). `filter` is what is typed, kept beside
			// them under its old name.
			filter: "",
			filters: views.default_filters(),
			// The item filter's answer: { item_code, loading, error, data } or null.
			item: null,
			// By project: the list of jobs, what is typed over it, and one job's two places.
			projects: null,
			projects_error: null,
			project_filter: "",
			project: null, // { project, loading, error, data }
			// Problems: { loading, error, data }.
			problems: null,
			// New item (v1.894.0): the notice of a create onto another bin, kept for the route change to
			// that bin ({ key, notice }); and the item whose count opens once that bin's list holds it
			// ({ warehouse, item_code, seq, loaded }).
			carry_notice: null,
			count_next: null,
		};
		this.boot_loading = null;
		this.location_seq = 0;
		this.item_seq = 0;
		this.project_seq = 0;
		this.problems_seq = 0;
	}

	perms() {
		// The bin on screen's read too: it says for itself whether it is the Project Shelf or a job site.
		return logic.permissions(this.state.boot, this.state.location);
	}

	new_ref() {
		return logic.client_ref(this.env.now(), this.env.random());
	}

	// ------------------------------------------------------------------ routing

	// Every on_page_show: read the route, and a deep link's route options once.
	show() {
		const target = logic.parse_route(this.env.get_route());
		if (!target) return false;
		// Copied before they are cleared: the picker's filters are read out of the same options.
		const raw = logic.copy_route_options(this.env.route_options());
		const opts = logic.read_route_options(raw);
		if (opts.any) this.env.clear_route_options();
		if (target.screen === "picker" && opts.warehouse) {
			// /desk/bin-manager?warehouse=X: the bin, in place of the picker entry that asked for it.
			this.go({ screen: "bin", warehouse: opts.warehouse }, true);
			return true;
		}
		if (target.screen === "picker") {
			// The address is the truth: its query is the filters, and a bare address is none.
			const filters = opts.any ? views.read_filters(raw) : views.default_filters();
			if (filters.item !== this.state.filters.item) this.state.item = null;
			this.state.filters = filters;
			this.state.filter = filters.q;
		}
		const changed = !this.state.target || logic.route_key(this.state.target) !== logic.route_key(target);
		this.state.target = target;
		const carry = this.state.carry_notice;
		this.state.carry_notice = null;
		if (changed) {
			// A New item's notice survives the one route change it caused, and nothing else.
			this.state.notice = carry && carry.key === logic.route_key(target) ? carry.notice : null;
			const next = this.state.count_next;
			if (next && !(target.screen === "bin" && target.warehouse === next.warehouse)) this.state.count_next = null;
			if (target.screen === "bin" && (!this.state.location || this.state.location.warehouse !== target.warehouse)) {
				this.state.location = null;
			}
			this.state.location_error = null;
			if (target.screen === "project" && (!this.state.project || this.state.project.project !== target.project)) {
				this.state.project = { project: target.project, loading: true, error: null, data: null };
			}
		}
		this.env.render();
		// The bins, and for the picker and Job sites a fresh copy once a save has made them stale.
		this.load_boot(this.state.boot_stale && (target.screen === "picker" || target.screen === "sites"));
		if (target.screen === "bin") {
			this.load_location();
			this.load_recent();
		} else if (target.screen === "picker") {
			if (this.state.filters.item && !this.state.item) this.load_item();
		} else if (target.screen === "projects") {
			this.load_projects();
		} else if (target.screen === "project") {
			this.load_project();
			this.load_recent();
		} else if (target.screen === "problems") {
			this.load_problems();
		}
		return true;
	}

	// One screen change: a new history entry, or (replace) in place of the one on screen.
	go(target, replace) {
		const now = this.state.target;
		if (now && logic.route_key(now) === logic.route_key(target) && !replace) return false;
		this.env.clear_route_options();
		this.env.set_route(logic.build_route(target), !!replace);
		return true;
	}

	// A bin, from whichever screen listed it. The entry is tagged with that screen, so the bin's
	// way back steps back through it instead of stacking a second copy.
	open_bin(warehouse) {
		if (!warehouse) return false;
		const from = (this.state.target && this.state.target.screen) || "picker";
		const pushed = this.go({ screen: "bin", warehouse }, false);
		if (pushed && from !== "bin") this.env.tag_state({ bm_from: from });
		return pushed;
	}

	// Where the bin on screen was opened from ("picker", "sites", "problems", "project"), or null
	// for one opened by a link.
	came_from() {
		const state = this.env.history_state() || {};
		return typeof state.bm_from === "string" && state.bm_from ? state.bm_from : null;
	}

	// The bin's way back: through the entry this page pushed, else the picker as a new entry.
	leave_bin() {
		if (this.came_from()) {
			this.env.history_back();
			return;
		}
		this.go({ screen: "picker" }, false);
	}

	// A tab across the top: one screen change, one history entry.
	open_tab(screen) {
		return this.go({ screen }, false);
	}

	open_project(project) {
		if (!project) return false;
		const from_list = !!this.state.target && this.state.target.screen === "projects";
		const pushed = this.go({ screen: "project", project }, false);
		if (pushed && from_list) this.env.tag_state({ bm_from: "projects" });
		return pushed;
	}

	// "All jobs": back through the entry this page pushed, else the list as a new entry.
	leave_project() {
		if (this.came_from() === "projects") {
			this.env.history_back();
			return;
		}
		this.go({ screen: "projects" }, false);
	}

	set_filter(text) {
		this.set_filters({ q: String(text || "") });
	}

	// One or more of the picker's filters. Written into the address in place: never a history entry.
	set_filters(patch) {
		const next = Object.assign({}, this.state.filters, patch || {});
		const item_changed = next.item !== this.state.filters.item;
		this.state.filters = next;
		this.state.filter = next.q;
		if (item_changed) this.state.item = null;
		if (this.env.replace_query && this.state.target && this.state.target.screen === "picker") {
			this.env.replace_query(views.filters_query(next));
		}
		this.env.render();
		if (item_changed && next.item) this.load_item();
	}

	clear_filters() {
		this.set_filters(views.default_filters());
	}

	set_project_filter(text) {
		this.state.project_filter = String(text || "");
		this.env.render();
	}

	// The bins the picker shows: the boot's, through the filters.
	shown_bins() {
		const bins = (this.state.boot && this.state.boot.bins) || [];
		const item = this.state.item;
		return views.apply_filters(bins, this.state.filters, item && item.data ? item.data.locations : null);
	}

	// ------------------------------------------------------------------ loading

	load_boot(force) {
		if (this.boot_loading) return this.boot_loading;
		if (this.state.boot && !force) return Promise.resolve(this.state.boot);
		this.boot_loading = this.env
			.call(logic.READS.boot, {}, { quiet: true, method: "GET" })
			.then(
				(boot) => {
					this.state.boot = boot || { bins: [] };
					this.state.boot_error = null;
					this.state.boot_stale = false;
				},
				(err) => {
					if (!this.state.boot) this.state.boot_error = err || {};
				}
			)
			.then(() => {
				this.boot_loading = null;
				this.env.render();
				return this.state.boot;
			});
		return this.boot_loading;
	}

	load_location() {
		const target = this.state.target;
		if (!target || target.screen !== "bin") return Promise.resolve(null);
		const warehouse = target.warehouse;
		const seq = ++this.location_seq;
		this.state.loading_location = true;
		// The first read of the bin after a New item onto it is the one that can hold the item.
		const next = this.state.count_next;
		if (next && next.warehouse === warehouse && next.seq === null) next.seq = seq;
		return this.env.call(logic.READS.location, { warehouse }, { quiet: true }).then(
			(location) => {
				if (seq !== this.location_seq) return null;
				this.state.loading_location = false;
				this.state.location = location;
				this.state.location_error = null;
				const waiting = this.state.count_next;
				if (waiting && waiting.seq === seq) waiting.loaded = true;
				this.env.render();
				return location;
			},
			(err) => {
				if (seq !== this.location_seq) return null;
				this.state.loading_location = false;
				this.state.location_error = err || {};
				this.env.render();
				return null;
			}
		);
	}

	load_recent() {
		return this.env.call(logic.READS.recent, {}, { quiet: true }).then(
			(rows) => {
				this.state.recent = Array.isArray(rows) ? rows : [];
				this.env.render();
			},
			() => {
				// The list is a convenience: the items still show, and a later save fills it.
			}
		);
	}

	// The item filter's answer: where the item is on hand and where it is assigned.
	load_item() {
		const item_code = this.state.filters.item;
		if (!item_code) return Promise.resolve(null);
		const seq = ++this.item_seq;
		this.state.item = { item_code, loading: true, error: null, data: null };
		this.env.render();
		return this.env.call(logic.READS.item_locations, { item_code }, { quiet: true, method: "GET" }).then(
			(data) => {
				if (seq !== this.item_seq) return null;
				this.state.item = { item_code, loading: false, error: null, data: data || { locations: {} } };
				this.env.render();
				return data;
			},
			(err) => {
				if (seq !== this.item_seq) return null;
				this.state.item = { item_code, loading: false, error: err || {}, data: null };
				this.env.render();
				return null;
			}
		);
	}

	load_projects() {
		return this.env.call(logic.READS.project_index, {}, { quiet: true, method: "GET" }).then(
			(rows) => {
				this.state.projects = Array.isArray(rows) ? rows : [];
				this.state.projects_error = null;
				this.env.render();
			},
			(err) => {
				if (!this.state.projects) this.state.projects_error = err || {};
				this.env.render();
			}
		);
	}

	load_project() {
		const target = this.state.target;
		if (!target || target.screen !== "project") return Promise.resolve(null);
		const project = target.project;
		const seq = ++this.project_seq;
		const held = this.state.project && this.state.project.project === project ? this.state.project.data : null;
		this.state.project = { project, loading: true, error: null, data: held };
		return this.env.call(logic.READS.project_view, { project }, { quiet: true, method: "GET" }).then(
			(data) => {
				if (seq !== this.project_seq) return null;
				this.state.project = { project, loading: false, error: null, data };
				this.env.render();
				return data;
			},
			(err) => {
				if (seq !== this.project_seq) return null;
				this.state.project = { project, loading: false, error: err || {}, data: null };
				this.env.render();
				return null;
			}
		);
	}

	load_problems() {
		const seq = ++this.problems_seq;
		const held = this.state.problems ? this.state.problems.data : null;
		this.state.problems = { loading: true, error: null, data: held };
		return this.env.call(logic.READS.problems, {}, { quiet: true, method: "GET" }).then(
			(data) => {
				if (seq !== this.problems_seq) return null;
				this.state.problems = { loading: false, error: null, data: data || {} };
				this.env.render();
				return data;
			},
			(err) => {
				if (seq !== this.problems_seq) return null;
				this.state.problems = { loading: false, error: err || {}, data: null };
				this.env.render();
				return null;
			}
		);
	}

	refresh() {
		const screen = this.state.target && this.state.target.screen;
		if (screen === "bin") {
			this.load_location();
			this.load_recent();
		} else if (screen === "projects") this.load_projects();
		else if (screen === "project") this.load_project();
		else if (screen === "problems") this.load_problems();
		else if (screen === "picker" && this.state.filters.item) this.load_item();
		return this.load_boot(true);
	}

	// ------------------------------------------------------------------ reads for the dialogs

	search_items(query) {
		const warehouse = this.state.target && this.state.target.warehouse;
		return this.env.call(logic.READS.search_items, { query, warehouse }, { quiet: true });
	}

	check_new_item(values) {
		const v = values || {};
		return this.env.call(
			logic.READS.check_new_item,
			{ item_code: v.item_code || "", item_name: v.item_name || "", item_group: v.item_group || "", stock_uom: v.stock_uom || "" },
			{ quiet: true }
		);
	}

	// What kind of place a bin is for Add item here and Used on the job (logic.here_place): the shelf, a site
	// (with its job, or none) or the boneyard; null for any other.
	place(warehouse) {
		return logic.here_place(this.perms(), warehouse, this.bin(warehouse), this.state.location);
	}

	// The item at the bin on screen (api.stock_scan.get_item): where else it is on hand and its open order
	// lines, the sources Add item here offers.
	item_here(item_code) {
		const warehouse = this.state.target && this.state.target.warehouse;
		return this.env.call(logic.READS.item, { item_code, warehouse }, { quiet: true });
	}

	// Whether a place is a job's site (the boot says each bin's kind).
	is_site(warehouse) {
		const bin = this.bin(warehouse);
		return !!bin && views.bin_kind(bin) === views.KIND_SITE;
	}

	// Whether a move between two places must name a job: "off", "onto" or null (logic.shelf_move).
	job_rule(from_warehouse, to_warehouse) {
		const p = this.perms();
		const shelf = Array.isArray(p.shelves) && p.shelves.length ? p.shelves : p.shelf;
		return logic.shelf_move(shelf, from_warehouse, to_warehouse, (w) => this.is_site(w));
	}

	// The jobs that hold an item on the Project Shelf, and whether they account for all of it:
	// { jobs, preselect }. A read that fails answers with no jobs, and the person finds one by name.
	shelf_jobs(item_code) {
		const warehouse = this.perms().shelf;
		if (!warehouse || !item_code) return Promise.resolve({ jobs: [], preselect: null });
		return this.env.call(logic.READS.item, { item_code, warehouse }, { quiet: true }).then(
			(answer) => ({ jobs: logic.job_choices(answer), preselect: logic.job_preselect(answer) }),
			() => ({ jobs: [], preselect: null })
		);
	}

	// Who a count of an item at the Project Shelf would belong to (v1.843.0, bin_assignments.count_plan):
	// { shelf, before, change, rows: [{ project, project_name, holds, short, qty }], no_job, unclaimed,
	// choice }. A read that fails answers { shelf: false }, and the dialog counts without a split (the
	// server's own default then names the jobs).
	count_plan(item_code, qty) {
		const warehouse = this.state.target && this.state.target.warehouse;
		if (!warehouse || !item_code) return Promise.resolve({ shelf: false });
		return this.env.call(logic.READS.count_plan, { item_code, warehouse, qty }, { quiet: true }).then(
			(answer) => answer || { shelf: false },
			() => ({ shelf: false })
		);
	}

	// The item's latest count at the Project Shelf and whose it was (bin_assignments.count_whose): { count }.
	count_whose(item_code) {
		return this.env.call(logic.READS.count_whose, { item_code }, { quiet: true });
	}

	// Jobs by name, for a move onto the shelf or a job the shelf's list does not show. `sites_only`: only the
	// jobs of a type that keeps material on site (Inventory Scanner Settings), for a job's own site.
	search_jobs(query, sites_only) {
		const args = sites_only ? { query, job_sites_only: 1 } : { query };
		return this.env.call(logic.READS.search_projects, args, { quiet: true });
	}

	destinations(query) {
		const bins = (this.state.boot && this.state.boot.bins) || [];
		return logic.destinations(bins, this.state.target && this.state.target.warehouse, query);
	}

	// ------------------------------------------------------------------ saves

	// One save from a dialog. Resolves { message, result }; rejects { message, keep_ref }, the
	// dialog showing the message inline and sending the same reference again only when keep_ref.
	// Resolves { prompt } instead when the server asked for a unit cost (logic.isCostPrompt) or, for a receipt
	// on an order line with no price, for the order's price (logic.isOrderPricePrompt, v1.937.0): nothing was
	// saved, so nothing is reported, listed or reloaded, and the page asks and submits again.
	submit(kind, row, values, ref) {
		// The place the row is at: the bin on screen, or the one a view's row names (By project
		// lists rows of two places on one screen).
		const warehouse = (values && values.from_warehouse) || (this.state.target && this.state.target.warehouse);
		const problem = logic.check_values(kind, row, values, warehouse);
		if (problem) return Promise.reject({ message: problem, keep_ref: true });
		let req;
		try {
			req = logic.request(kind, warehouse, row, values, ref);
		} catch (e) {
			return Promise.reject({ message: String(e && e.message), keep_ref: false });
		}
		return this.env.call(req.method, req.args, { quiet: true }).then(
			(result) => {
				if (logic.isCostPrompt(result) || logic.isOrderPricePrompt(result)) return { prompt: result, message: "" };
				// The row changes now; saved() reads the list again and that is the truth. Not for a repeated save
				// (the server returned a save it had already made): the list may have been read since.
				if (!(result && result.repeated)) logic.apply_local(kind, row, values);
				return this.saved(result);
			},
			(err) => Promise.reject({ message: (err && err.message) || "", keep_ref: logic.keep_ref(err), error: err })
		);
	}

	// A save with no dialog of its own (Keep on this bin, a preview's "Add this one instead"). Its
	// reference is kept per action, bin and item until the save lands or is refused, exactly as a
	// dialog keeps its own: after a dropped reply (status 0, 409) the next click must send the SAME
	// reference, so the server answers with the first save instead of "already on this bin".
	quick(kind, row, values) {
		const warehouse = this.state.target && this.state.target.warehouse;
		const item_code = (row && row.item_code) || (values && values.item_code) || "";
		const key = `${kind}|${warehouse}|${item_code}`;
		if (!this.quick_refs) this.quick_refs = new Map();
		if (!this.quick_refs.has(key)) this.quick_refs.set(key, this.new_ref());
		return this.submit(kind, row, values || {}, this.quick_refs.get(key)).then(
			(done) => {
				this.quick_refs.delete(key);
				return done;
			},
			(err) => {
				if (!err || !err.keep_ref) this.quick_refs.delete(key);
				return Promise.reject(err);
			}
		);
	}

	// Every bin, uncapped: a clicked destination is looked up here, never in a filtered or capped
	// list (logic.destinations shows the first 30 that match what is typed).
	bin(warehouse) {
		const bins = (this.state.boot && this.state.boot.bins) || [];
		return bins.find((b) => b.warehouse === warehouse) || null;
	}

	undo(log_name) {
		return this.submit("undo", null, { log: log_name }, null);
	}

	/**
	 * By project: move a row between the Project Shelf and the job's site. `direction` is
	 * "to_site" or "to_shelf" (views.project_move). The transfer is the page's ordinary Move
	 * (bin_assignments.move_to), so it is logged, carries the job, and can be undone; nothing is
	 * ever made an item's bin from here. The page sends no `project` either way: one end of the
	 * move is always the job's site, and the site names its job.
	 *
	 * A job with no site yet has it opened first (api.stock_scan.job_site, which refuses what
	 * the move itself would refuse). Opening a site posts no stock, so a failure there saved
	 * nothing and the next try may use a fresh reference.
	 */
	project_submit(direction, row, values, ref) {
		const held = this.state.project;
		const move = views.project_move(direction, held && held.data, row);
		if (!move) return Promise.reject({ message: "That move cannot be made from here.", keep_ref: false });
		// No job is sent, in either direction: a move to or from a job site takes its job from
		// the site, as the one-bin view's Move already does. The server checks a job it is SENT
		// before the site's own job wins, so sending the one on screen could only add a refusal
		// the site alone would not give (a finished job's leftovers on the way back, a job the
		// caller may not name on the way out).
		const send = (to_warehouse) =>
			this.submit(
				"move",
				row,
				{ qty: (values || {}).qty, to_warehouse, from_warehouse: move.from_warehouse, make_home: false },
				ref
			);
		if (!move.needs_site) return send(move.to_warehouse);
		return this.env.call(logic.OPEN_SITE, { project: held.project }, { quiet: true }).then(
			(site) => {
				if (!site || !site.warehouse) return Promise.reject({ message: "The job site could not be opened.", keep_ref: false });
				// Remembered at once: a retry of the move must not open the site a second time.
				if (this.state.project && this.state.project.data && !this.state.project.data.site) {
					this.state.project.data.site = { warehouse: site.warehouse, warehouse_name: site.warehouse_name, items: [], disabled: false };
				}
				this.state.boot_stale = true;
				return send(site.warehouse);
			},
			(err) => Promise.reject({ message: (err && err.message) || "", keep_ref: false, error: err })
		);
	}

	/**
	 * Add item here at a job site with no job of its own (v1.937.0): stock there is charged to nobody, so the
	 * items are added at the job's own site instead. Opens it (api.stock_scan.job_site, which refuses a job that
	 * has finished, and creates the site the first time) and goes to it, with a notice saying how to bring over
	 * what is at the site with no job. Opening a site posts no stock: a failure saved nothing.
	 */
	open_site(project) {
		const job = String(project || "").trim();
		if (!job) return Promise.reject({ message: logic.JOB_REFUSALS.site, keep_ref: true });
		const from = this.state.target && this.state.target.warehouse;
		return this.env.call(logic.OPEN_SITE, { project: job }, { quiet: true }).then(
			(site) => {
				if (!site || !site.warehouse) return Promise.reject({ message: "The job site could not be opened.", keep_ref: false });
				const name = site.warehouse_name || site.warehouse;
				const left = from ? (this.bin(from) || {}).warehouse_name || from : "";
				const message = left
					? `This is ${name}. Add the items here; to bring what is at ${left}, use Add item here and pick Moved here from another location.`
					: `This is ${name}. Add the items here.`;
				this.state.boot_stale = true;
				this.state.carry_notice = { key: logic.route_key({ screen: "bin", warehouse: site.warehouse }), notice: { message, log: null } };
				this.open_bin(site.warehouse);
				// A site opened just now is not in the bins yet: the Move dialog's list needs it.
				this.load_boot(true);
				return { message: "", result: site };
			},
			(err) => Promise.reject({ message: (err && err.message) || "", keep_ref: false, error: err })
		);
	}

	/**
	 * New item, from any screen, the bin optional (v1.894.0). `values.warehouse` is the bin the item goes
	 * on, or "" for none. With a bin it is the bin's own save, as it always was (create_and_assign: a log
	 * row, undoable, sent with the dialog's client_ref); with none, bin_assignments.create_item makes the
	 * Item alone, with the same checks, and a resend finds the Item its first request made. Resolves
	 * { message, result, warehouse }; rejects { message, keep_ref } as submit does.
	 */
	create_item(values, ref) {
		const v = values || {};
		const warehouse = String(v.warehouse || "").trim();
		const problem = logic.check_values(warehouse ? "create" : "create_item", null, v, warehouse);
		if (problem) return Promise.reject({ message: problem, keep_ref: true });
		const req = logic.create_request(warehouse, v, ref);
		return this.env.call(req.method, req.args, { quiet: true }).then(
			(result) => this.created(warehouse, v, result || {}),
			(err) => Promise.reject({ message: (err && err.message) || "", keep_ref: logic.keep_ref(err), error: err })
		);
	}

	// After a New item: its log row in the list, the bins read again next time, and (on a bin) its count
	// waiting for the bin's fresh list. A bin other than the one on screen is opened, with the notice.
	created(warehouse, values, r) {
		if (r.log && r.log.name) this.state.recent = logic.merge_recent(this.state.recent, r.log);
		this.state.boot_stale = true;
		const notice = { message: r.message || "", log: r.log || null };
		const item_code = (r.log && r.log.item_code) || r.item_code || String(values.item_code || "").trim();
		this.state.count_next = warehouse ? { warehouse, item_code, seq: null, loaded: false } : null;
		const t = this.state.target;
		const on_it = !!t && t.screen === "bin" && t.warehouse === warehouse;
		if (warehouse && !on_it) {
			this.state.carry_notice = { key: logic.route_key({ screen: "bin", warehouse }), notice };
			this.open_bin(warehouse);
		} else {
			this.state.notice = notice;
			this.env.render();
			if (on_it) this.load_location();
		}
		return { message: r.message || "", result: r, warehouse };
	}

	// The new item's row, once, when the bin's first read after the create has landed and holds it, for a
	// person who may count; else null. Taken once: a redraw does not open the count again.
	take_count_next() {
		const next = this.state.count_next;
		const loc = this.state.location;
		if (!next || !next.loaded || !loc || loc.warehouse !== next.warehouse) return null;
		this.state.count_next = null;
		if (!this.perms().can_count) return null;
		return (loc.items || []).find((r) => r && r.item_code === next.item_code) || null;
	}

	saved(result) {
		const r = result || {};
		if (r.log && r.log.name) this.state.recent = logic.merge_recent(this.state.recent, r.log);
		this.state.notice = { message: r.message || "", log: r.log || null };
		this.state.boot_stale = true;
		this.env.render();
		if (this.state.target && this.state.target.screen === "project") this.load_project();
		else this.load_location();
		return { message: r.message || "", result: r };
	}
}
