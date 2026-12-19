/*
 * Bin Manager (v1.693.0, ER-2026-1320545): the page's pure decisions, no DOM and no frappe, so
 * scripts/test_bin_manager.mjs runs them under node. The page script draws and wires
 * (inventory_enhancements/page/bin_manager/bin_manager.js); controller.js holds the screen state
 * and the server calls; this file decides.
 *
 *   routes          /desk/bin-manager is the picker, /desk/bin-manager/<warehouse> one bin. Each is
 *                   its own history entry. ?warehouse=<name> on the bare route (frappe.route_options,
 *                   since v16.50 also in the address) opens that bin in place of the picker.
 *                   Since v1.812.0 three more screens have a route of their own:
 *                   /desk/bin-manager/by-project (and /by-project/<project>), /job-sites and
 *                   /problems. What each shows is views.js.
 *   actions         which buttons a row shows, from what the server said the caller may do
 *                   (manager_boot: can_manage, can_count, can_move, can_create_items, the boneyard)
 *   make-home       "Make <bin> this item's bin" is ticked when the whole quantity on hand moves,
 *                   and decided again on every change of quantity until the person touches it
 *   requests        each action's endpoint and arguments, every write with its client_ref
 *
 * The endpoints are the ones /stock-scan already calls, plus bin_assignments.create_and_assign
 * and bin_assignments.manager_boot, which this page added, and (v1.894.0) bin_assignments.create_item,
 * New item with no bin chosen.
 *
 * ADD ITEM HERE (v1.937.0, ER-2026-1360795) is the door at the places nothing is put on as an item's bin:
 * the Project Shelf, the boneyard and a job site. It saves through /stock-scan's own add, move_here and take,
 * so each is the document the phone page would post, logged and undoable alike.
 */

// The unit-cost question (TASK-2026-02914): the same pure pieces /stock-scan asks it with, so the two
// screens word it, check it and cap it alike. A count up from an empty bin, for an item ERPNext has
// no cost for, is answered with {needs_valuation_rate: true, ...} instead of a save.
export { MAX_UNIT_COST, costPromptText, isCostPrompt, unitCostProblem } from "../stock_scan/logic.js";
// The order-price question (v1.809.0 on /stock-scan): a receipt on an order line with no price. Add item here
// (v1.937.0) receives on order lines too, so it asks the same question in the same words.
export { isOrderPricePrompt, orderPriceProblem, orderPriceText } from "../stock_scan/logic.js";
import { orderPriceProblem, unitCostProblem } from "../stock_scan/logic.js";

export const PAGE = "bin-manager";
export const BA = "erpnext_enhancements.inventory_enhancements.bin_assignments.";
export const SCAN = "erpnext_enhancements.api.stock_scan.";
export const VIEWS = "erpnext_enhancements.inventory_enhancements.bin_views.";

// stock_scan_rules.TOLERANCE: what counts as "nothing left".
export const TOLERANCE = 1e-6;

// The page's reads.
export const READS = {
	boot: BA + "manager_boot",
	location: SCAN + "get_location",
	recent: SCAN + "get_recent",
	search_items: SCAN + "search_items",
	check_new_item: SCAN + "check_new_item",
	// The views beyond one bin (v1.812.0, inventory_enhancements/bin_views.py): all reads.
	item_locations: VIEWS + "item_locations",
	project_index: VIEWS + "project_index",
	project_view: VIEWS + "project_view",
	problems: VIEWS + "problems",
	// For a move onto or off the Project Shelf: the jobs that hold an item there (get_item's
	// shelf_jobs and shelf_jobs_exact, the Project Shelf's v1.804.0), and a job found by name.
	item: SCAN + "get_item",
	search_projects: SCAN + "search_projects",
	// A count at the Project Shelf names its jobs (v1.843.0): who the change would belong to, and an
	// item's latest count there with whose it was (for Change whose).
	count_plan: BA + "count_plan",
	count_whose: BA + "count_whose",
};

// Opens a job's site warehouse the first time something is sent to the job (v1.801.0). The By
// project view calls it before a move to a job that has no site yet.
export const OPEN_SITE = SCAN + "job_site";

// The kinds of save, each one endpoint. "keep" and "add" are both an assign: "keep" puts an item
// already listed here on the bin (an undecided or default-only row), "add" one found by search.
export const ENDPOINTS = {
	count: BA + "set_count",
	move: BA + "move_to",
	boneyard: BA + "send_to_boneyard",
	unassign: BA + "unassign",
	keep: BA + "assign",
	add: BA + "assign",
	create: BA + "create_and_assign",
	// New item with no bin chosen (v1.894.0): the Item alone. No log row (a Stock Scan Log needs a
	// warehouse), so no client_ref: a resend finds the Item its first request made.
	create_item: BA + "create_item",
	whose: BA + "change_whose",
	undo: SCAN + "undo",
	// Add item here (v1.937.0): where the stock came from decides the document. Moved here is a transfer
	// (move_here); delivered on an order is a Purchase Receipt on its line (add); on no record is a Material
	// Receipt at the cost on record, flagged for review (add, without_po). "Used on the job" is a take.
	move_here: SCAN + "move_here",
	receive: SCAN + "add",
	found: SCAN + "add",
	take: SCAN + "take",
};

export const ACTION_LABELS = {
	count: "Change quantity",
	move: "Move",
	keep: "Keep on this bin",
	boneyard: "Send to boneyard",
	unassign: "Unassign",
	add: "Add existing item",
	create: "New item",
	whose: "Change whose",
	add_here: "Add item here",
	take: "Used on the job",
};

// ------------------------------------------------------------------ routes

// The screens with a word of their own after the page's name. A warehouse's docname ends in
// its company's abbreviation ("Bin A1-1-1 - SF"), so none can be one of these words; a bin is
// every other second segment, as it always was.
export const SEGMENT_PROJECTS = "by-project";
export const SEGMENT_SITES = "job-sites";
export const SEGMENT_PROBLEMS = "problems";

// The tabs across the top, in order. A bin belongs to Bins and one job to By project.
export const TABS = [
	{ screen: "picker", label: "Bins" },
	{ screen: "projects", label: "By project" },
	{ screen: "sites", label: "Job sites" },
	{ screen: "problems", label: "Problems" },
];

export function tab_of(target) {
	const screen = target && target.screen;
	if (screen === "bin") return "picker";
	if (screen === "project") return "projects";
	return TABS.some((t) => t.screen === screen) ? screen : "picker";
}

// The screen a route names, or null when it is not this page's.
export function parse_route(route) {
	const parts = Array.isArray(route) ? route : [];
	if (parts[0] !== PAGE) return null;
	const first = typeof parts[1] === "string" ? parts[1].trim() : "";
	if (!first) return { screen: "picker" };
	if (first === SEGMENT_PROJECTS) {
		const project = typeof parts[2] === "string" ? parts[2].trim() : "";
		return project ? { screen: "project", project } : { screen: "projects" };
	}
	if (first === SEGMENT_SITES) return { screen: "sites" };
	if (first === SEGMENT_PROBLEMS) return { screen: "problems" };
	return { screen: "bin", warehouse: first };
}

export function build_route(target) {
	const t = target || {};
	if (t.screen === "bin" && t.warehouse) return [PAGE, t.warehouse];
	if (t.screen === "project" && t.project) return [PAGE, SEGMENT_PROJECTS, t.project];
	if (t.screen === "projects") return [PAGE, SEGMENT_PROJECTS];
	if (t.screen === "sites") return [PAGE, SEGMENT_SITES];
	if (t.screen === "problems") return [PAGE, SEGMENT_PROBLEMS];
	return [PAGE];
}

export function route_key(target) {
	return build_route(target).join("/");
}

// The Warehouse Transactions report (v1.831.0, the 2026-11-19 operations review: "reach it from the Bin
// Manager"). The route that opens it for what is on screen: a bin's movements, a job's (its Project
// filter: rows carrying the job and everything at its site), or from the picker the job or item the
// picker is filtered to. Every filter this page can set is sent, blank unless this screen names it:
// the report keeps its filters while the tab is open (query_report.js set_route_filters sets only the
// ones named), so a person filtered to on a last visit would otherwise silently narrow this link.
//
// The dates: a job opens from the day its first stock moved (project_view's movements_since) to today,
// so parts moved six weeks ago are not hidden behind the report's default 30 days. A bin and the picker
// leave the dates alone: the report shows them, and a range somebody chose is not stale. `extra` is
// { since, today }; without `since` (no movement yet, or an older server) the dates are left alone too.
export const TRANSACTIONS_REPORT = "Warehouse Transactions";

export function transactions_route(target, filters, extra) {
	const t = target || {};
	const f = filters || {};
	const x = extra || {};
	const options = { view: "Movements", item_code: "", warehouse: "", project: "", user: "", kind: "" };
	if (t.screen === "bin" && t.warehouse) options.warehouse = t.warehouse;
	else if (t.screen === "project" && t.project) {
		options.project = t.project;
		if (x.since) {
			options.from_date = String(x.since).slice(0, 10);
			if (x.today) options.to_date = String(x.today).slice(0, 10);
		}
	}
	else if (t.screen === "picker") {
		if (f.project) options.project = String(f.project);
		if (f.item) options.item_code = String(f.item);
	}
	return ["query-report", TRANSACTIONS_REPORT, options];
}

// What a deep link carried in frappe.route_options (the address's query, or a set_route object):
// `warehouse` opens that bin, `q` fills the picker's filter. Anything else is ignored.
export function read_route_options(options) {
	const opts = options && typeof options === "object" ? options : {};
	const text = (value) => (value === undefined || value === null ? "" : String(value).trim());
	const out = { warehouse: text(opts.warehouse), q: text(opts.q) };
	out.any = Object.keys(opts).length > 0;
	return out;
}

// A copy of the route options, taken before they are cleared: the picker's filters are read out
// of it (views.read_filters).
export function copy_route_options(options) {
	return options && typeof options === "object" ? Object.assign({}, options) : {};
}

// ------------------------------------------------------------------ saves

// A save's reference: unique per save, the same on a retry (api.stock_scan._CLIENT_REF).
export function client_ref(now, random) {
	const time = Math.floor(Number(now) || 0).toString(36);
	const tail = Math.floor((Number(random) || 0) * 36 ** 8)
		.toString(36)
		.padStart(8, "0");
	return `bm-${time}-${tail}`;
}

export const CLIENT_REF = /^[A-Za-z0-9._:-]{8,80}$/;

// Whether a failed save keeps its reference for the next try. A reply that never arrived (status
// 0) or "still being recorded" (409, DuplicateEntryError) may have saved: the next tap must send
// the same reference, so the server answers with the first save instead of posting a second. Any
// other refusal saved nothing, and a fresh reference is safe.
export function keep_ref(err) {
	const e = err || {};
	return !e.status || e.status === 409 || e.exc_type === "DuplicateEntryError";
}

function number(value) {
	if (value === null || value === undefined) return NaN;
	const text = String(value).trim();
	if (!text) return NaN;
	return Number(text);
}

export function plain(value) {
	const n = Number(value) || 0;
	return String(Math.round(n * 1000) / 1000);
}

export function amount(qty, uom) {
	return `${plain(qty)} ${uom || ""}`.trim();
}

// A sentence when the values cannot be sent, or null. The server checks all of it again and says
// why in its own words; this only catches what does not need a round trip.
export function check_values(kind, row, values, current) {
	const v = values || {};
	if (kind === "whose") {
		if (!v.voucher_no) return "There is no count of this item on the Project Shelf to change.";
		return split_problem(v.jobs, v.change);
	}
	if (kind === "count") {
		const qty = number(v.qty);
		if (!Number.isFinite(qty) || qty < 0) return "Enter the quantity you counted, 0 or more.";
		if (row && Math.abs(qty - (Number(row.on_hand) || 0)) <= TOLERANCE) {
			return "That is what the system already shows.";
		}
		// At the Project Shelf the shares of the change must add up to it (v1.843.0).
		if (v.jobs) {
			const problem = split_problem(v.jobs, qty - (Number(row && row.on_hand) || 0));
			if (problem) return problem;
		}
		// A unit cost, when the server asked for one (the key is there, and Frappe's own Float hands back null
		// for a blank box, so null is checked too): a positive number, within the caps.
		if ("rate" in v) {
			const cost = unitCostProblem(v.rate === null || v.rate === undefined ? "" : v.rate, row && row.stock_uom, qty, v.max_value);
			if (cost.problem) return cost.problem;
		}
		return null;
	}
	if (kind === "move" || kind === "boneyard") {
		const qty = number(v.qty);
		const on_hand = Number(row && row.on_hand) || 0;
		if (!Number.isFinite(qty) || qty <= 0) return "Enter how many to move, more than 0.";
		if (qty > on_hand + TOLERANCE) return `Only ${amount(on_hand, row && row.stock_uom)} is here.`;
		if (kind === "move") {
			if (!v.to_warehouse) return "Pick the bin to move it to.";
			if (v.to_warehouse === current) return "Pick a different bin.";
		}
		// A move onto or off the Project Shelf names its job (shelf_move says when).
		if (v.job_rule && JOB_REFUSALS[v.job_rule] && !String(v.project || "").trim()) return JOB_REFUSALS[v.job_rule];
		return null;
	}
	if (kind === "add_here") return v.item_code ? "Say where these came from." : "Pick an item.";
	if (kind === "move_here" || kind === "receive" || kind === "found") return add_problem(kind, v);
	if (kind === "take") {
		const qty = number(v.qty);
		const on_hand = Number(row && row.on_hand) || 0;
		if (!Number.isFinite(qty) || qty <= 0) return "Enter how many were used, more than 0.";
		if (qty > on_hand + TOLERANCE) return `Only ${amount(on_hand, row && row.stock_uom)} is here.`;
		if (v.job_rule && JOB_REFUSALS[v.job_rule] && !String(v.project || "").trim()) return JOB_REFUSALS[v.job_rule];
		return null;
	}
	if (kind === "add" && !(v.item_code || (row && row.item_code))) return "Pick an item.";
	if (kind === "create" || kind === "create_item") {
		for (const [field, words] of [
			["item_code", "Enter the part or model number."],
			["item_name", "Enter a name for the item."],
			["item_group", "Choose a group."],
			["stock_uom", "Choose a unit."],
		]) {
			if (!String(v[field] || "").trim()) return words;
		}
	}
	return null;
}

// Whether a box holds something (Frappe hands back null for a blank Float).
function given(value) {
	return value !== null && value !== undefined && String(value).trim() !== "";
}

// The server call a save makes: { method, args }. Every write carries its client_ref; Undo is
// keyed on the log row it reverses.
export function request(kind, warehouse, row, values, ref) {
	const v = values || {};
	const item_code = (row && row.item_code) || v.item_code;
	const method = ENDPOINTS[kind];
	if (!method) throw new Error(`unknown action ${kind}`);
	if (kind === "undo") return { method, args: { log: v.log } };
	if (kind === "whose") return { method, args: { item_code, voucher_no: v.voucher_no, jobs: JSON.stringify(v.jobs || {}) } };
	if (kind === "count") {
		const args = { item_code, warehouse, qty: number(v.qty), client_ref: ref };
		// Whose the change at the Project Shelf was (v1.843.0). Sent only from the shelf's dialog.
		if (v.jobs) args.jobs = JSON.stringify(v.jobs);
		// Sent only with a unit cost the person gave when asked; the server uses it only for an item with none.
		if ("rate" in v && v.rate !== null && v.rate !== undefined && String(v.rate).trim() !== "") args.rate = unitCostProblem(v.rate).rate;
		return { method, args };
	}
	// The job a move onto or off the Project Shelf is for. Sent only when there is one: on a site
	// whose move_to takes no project, no dialog ever gives one, and the request is the one it was.
	const project = String(v.project || "").trim();
	if (kind === "move") {
		const args = {
			item_code,
			// `warehouse` is the place the row is at: the bin on screen, or (By project) the
			// shelf or the site the row was listed under.
			from_warehouse: warehouse,
			to_warehouse: v.to_warehouse,
			qty: number(v.qty),
			client_ref: ref,
			make_home: v.make_home ? 1 : 0,
		};
		if (project) args.project = project;
		return { method, args };
	}
	if (kind === "boneyard") {
		const args = { item_code, from_warehouse: warehouse, qty: number(v.qty), client_ref: ref };
		if (project) args.project = project;
		return { method, args };
	}
	// Add item here (v1.937.0). `warehouse` is the place on screen, where the stock arrives; a move's source is
	// `source`, never from_warehouse, which the controller reads as the place a row is at.
	if (kind === "move_here") {
		const args = { item_code, warehouse, from_warehouse: v.source, qty: number(v.qty), client_ref: ref };
		if (project) args.project = project;
		return { method, args };
	}
	if (kind === "receive") {
		const args = { item_code, warehouse, qty: number(v.qty), client_ref: ref, purchase_order_item: v.purchase_order_item };
		// The answer to the order-price question, when it was asked: free with a reason, or the price of one unit.
		if (v.no_charge) {
			args.no_charge = 1;
			args.no_charge_reason = String(v.no_charge_reason || "").trim();
		} else if (given(v.order_rate)) {
			args.order_rate = orderPriceProblem(v.order_rate).rate;
		}
		return { method, args };
	}
	if (kind === "found") {
		const args = { item_code, warehouse, qty: number(v.qty), client_ref: ref, without_po: 1, note: String(v.note || "").trim() };
		if (project) args.project = project;
		if ("rate" in v && given(v.rate)) args.rate = unitCostProblem(v.rate).rate;
		return { method, args };
	}
	if (kind === "take") {
		const args = { item_code, warehouse, qty: number(v.qty), client_ref: ref };
		if (project) args.project = project;
		return { method, args };
	}
	if (kind === "create_item") {
		return {
			method,
			args: {
				item_code: String(v.item_code || "").trim(),
				item_name: String(v.item_name || "").trim(),
				item_group: v.item_group || "",
				stock_uom: v.stock_uom || "",
			},
		};
	}
	if (kind === "create") {
		return {
			method,
			args: {
				warehouse,
				client_ref: ref,
				item_code: String(v.item_code || "").trim(),
				item_name: String(v.item_name || "").trim(),
				item_group: v.item_group || "",
				stock_uom: v.stock_uom || "",
			},
		};
	}
	// unassign, keep, add
	return { method, args: { item_code, warehouse, client_ref: ref } };
}

// ------------------------------------------------------------------ who sees what

// The kinds of place nothing is ever put on as an item's bin, besides the boneyard: the Project Shelf
// (v1.817.0) and a job site (v1.801.0). The server refuses both (bin_assignments._assignable_location).
export const NOT_BIN_KINDS = ["project_shelf", "job_site"];

// Those places by name. Read from the kind the boot gives each bin (bin_views.decorate), which counts every
// job site the server refuses, the hand-made one with no job included. The bin on screen also answers for
// itself (get_location's project_shelf and job_site), for a boot whose kinds could not be read.
function not_bins(boot, location) {
	const b = boot || {};
	const out = (Array.isArray(b.bins) ? b.bins : [])
		.filter((bin) => bin && bin.warehouse && NOT_BIN_KINDS.includes(bin.kind))
		.map((bin) => bin.warehouse);
	out.push(...shelf_list(b));
	const loc = location || {};
	if (loc.warehouse && (loc.project_shelf || loc.job_site)) out.push(loc.warehouse);
	return out;
}

// Every location of the Project Shelf the boot names (v1.856.0): shelf_warehouses, the bays under a ticked
// group included, and shelf_warehouse, the one a boot from before the list names.
function shelf_list(boot) {
	const b = boot || {};
	const out = (Array.isArray(b.shelf_warehouses) ? b.shelf_warehouses : []).filter((w) => !!w);
	if (b.shelf_warehouse && !out.includes(b.shelf_warehouse)) out.push(b.shelf_warehouse);
	return out;
}

// Whether `warehouse` is on the shelf: `shelf` is one name or a list of them.
function on_shelf(shelf, warehouse) {
	if (!shelf || !warehouse) return false;
	return Array.isArray(shelf) ? shelf.includes(warehouse) : shelf === warehouse;
}

// What the caller may do, from manager_boot. Missing means no. `location` is the bin on screen's read, or
// nothing.
export function permissions(boot, location) {
	const b = boot || {};
	return {
		can_manage: !!b.can_manage,
		can_count: !!b.can_count,
		can_move: !!b.can_move,
		can_create_items: !!b.can_create_items,
		// Purchase Receipt create and submit (v1.937.0): Add item here's "Delivered on a purchase order".
		can_receive: !!b.can_receive,
		// Whether an item's name links to its Item record: Item read. A boot that does not say is "yes".
		can_open_items: b.can_open_items !== false,
		boneyard: b.boneyard_warehouse || null,
		boneyard_name: b.boneyard_name || b.boneyard_warehouse || null,
		// The Project Shelf, when a move onto or off it names its job on this site
		// (bin_views.shelf_job_moves): else null, and the page moves stock as it always did. `shelves` is
		// every location of it (v1.856.0, the bays), the list a move's rule is asked against.
		shelf: b.shelf_job_moves === true && b.shelf_warehouse ? b.shelf_warehouse : null,
		shelves: b.shelf_job_moves === true ? shelf_list(b) : [],
		// The Project Shelf's locations, when a count there names its jobs (v1.843.0,
		// bin_assignments.count_plan): else null, and a count is the one it always was.
		shelf_counts: b.shelf_count_jobs === true && shelf_list(b).length ? shelf_list(b) : null,
		// The Project Shelf and the job sites: nothing is put on them (assignable).
		not_bins: not_bins(b, location),
	};
}

// Whether an item may be put on `warehouse`: not the boneyard, the Project Shelf or a job site. Keep on this
// bin, Add existing item and New item are all an assign, and the server refuses each one at those places, so
// the page does not offer them there.
export function assignable(perms, warehouse) {
	const p = perms || {};
	if (!warehouse) return false;
	if (p.boneyard && p.boneyard === warehouse) return false;
	return !(Array.isArray(p.not_bins) && p.not_bins.includes(warehouse));
}

// ------------------------------------------------------------------ whose a count is (v1.843.0)

// A count at the Project Shelf is a Stock Reconciliation, which has no job, so the page says whose the
// change was: a share per job (and "" for the part that is no job's), adding up to the change. The
// server works out the default (bin_assignments.count_plan, project_shelf_rules.count_split) and checks
// the person's split again; these only draw it and catch what needs no round trip.

// Whether a count at `warehouse` names its jobs: any location of the Project Shelf (v1.856.0, every bay).
export function count_names_jobs(perms, warehouse) {
	const p = perms || {};
	return on_shelf(p.shelf_counts, warehouse);
}

// The split a plan starts on: { project: qty } with "" for no job, from the server's default (or a
// count's current shares). Shares of nothing are left out.
export function split_from_plan(plan) {
	const out = {};
	((plan && plan.rows) || []).forEach((row) => {
		const qty = Number(row.qty) || 0;
		if (qty > TOLERANCE) out[row.project] = qty;
	});
	const none = Number(plan && plan.no_job) || 0;
	if (none > TOLERANCE) out[""] = none;
	return out;
}

export function split_total(jobs) {
	return Object.values(jobs || {}).reduce((sum, qty) => sum + (Number(qty) || 0), 0);
}

// A sentence when a split cannot be sent, or null: a share below nothing, or shares that do not add up to
// the change. What each job holds is the server's to check.
export function split_problem(jobs, change) {
	const values = Object.values(jobs || {}).map((qty) => Number(qty));
	if (values.some((qty) => !Number.isFinite(qty) || qty < 0)) return "Each share is a number, 0 or more.";
	const want = Math.abs(Number(change) || 0);
	const total = split_total(jobs);
	if (Math.abs(total - want) > TOLERANCE) return `The shares add up to ${plain(total)}; the count changes the shelf by ${plain(want)}.`;
	return null;
}

// The heading over the split: a count down takes units off the shelf, a count up finds some.
export function split_question(change, uom) {
	const n = Number(change) || 0;
	if (n < -TOLERANCE) return `This count takes ${amount(-n, uom)} off the Project Shelf. Whose were they?`;
	if (n > TOLERANCE) return `This count finds ${amount(n, uom)} more on the Project Shelf. Whose are they?`;
	return "";
}

// ------------------------------------------------------------------ the Project Shelf's job

// Everything on the Project Shelf belongs to a job, and whose it is is read from the job on each
// stock ledger row. So a move onto or off the shelf must carry the job, or the shelf's by-project
// numbers drift (the Project Shelf's v1.804.0; the server refuses a move that needs one and has none).

// What the dialog asks, and what it says when the answer is missing.
export const JOB_QUESTIONS = {
	off: "Which job were these bought for?",
	onto: "Which job are these being set aside for?",
	// Add item here and Used on the job (v1.937.0).
	found: "Which job are these for?",
	take: "Which job were these used on?",
	site: "Which job are these for?",
};
export const JOB_REFUSALS = {
	off: "Pick the job these were bought for.",
	onto: "Pick the job these are being set aside for.",
	found: "Pick the job these are for.",
	take: "Pick the job these were used on.",
	site: "Pick the job these are for.",
};
// The line a chosen job is shown on: "Bought for Water Wall".
export const JOB_CHOSEN = {
	off: "Bought for",
	onto: "Set aside for",
	found: "For",
	take: "Used on",
	site: "For",
};

/**
 * Whether a move must name a job: "off" (leaving the shelf for a bin or the boneyard), "onto"
 * (going onto the shelf from a bin), or null.
 *
 * `shelf` is permissions(boot).shelves (every location of the shelf, v1.856.0) or .shelf (one name):
 * empty or null on a site that does not ask, and then nothing ever does. `is_site(warehouse)` says
 * whether a place is a job's site. A move between the shelf and a job site names nothing: the site
 * already says whose it is. Nor does a move between two locations of the shelf (one bay to another):
 * the stock stays on the shelf, and whose it is does not change. With the destination not picked yet,
 * a move off the shelf asks (it is dropped again if a site or another bay is then picked).
 */
export function shelf_move(shelf, from_warehouse, to_warehouse, is_site) {
	if (!shelf || (Array.isArray(shelf) && !shelf.length)) return null;
	const site = typeof is_site === "function" ? is_site : () => false;
	if (on_shelf(shelf, from_warehouse)) {
		if (on_shelf(shelf, to_warehouse)) return null;
		return to_warehouse && site(to_warehouse) ? null : "off";
	}
	if (on_shelf(shelf, to_warehouse)) return site(from_warehouse) ? null : "onto";
	return null;
}

// The jobs that hold an item on the shelf, from get_item's answer: [{ project, project_name, qty }].
export function job_choices(answer) {
	const jobs = answer && Array.isArray(answer.shelf_jobs) ? answer.shelf_jobs : [];
	return jobs
		.filter((j) => j && j.project)
		.map((j) => ({ project: j.project, project_name: j.project_name || j.project, qty: Number(j.qty) || 0 }));
}

// The job to start on, or null: the only job that holds the item, and only when the server says
// those jobs account for every unit of it (shelf_jobs_exact). Where they do not, part of what is
// there has no job on record, and hanging it on the one job that has a tag would be a guess.
export function job_preselect(answer) {
	const jobs = job_choices(answer);
	return answer && answer.shelf_jobs_exact === true && jobs.length === 1 ? jobs[0] : null;
}

// A job in a list: "Water Wall · 4 here".
export function job_label(job, uom) {
	const j = job || {};
	const name = j.project_name || j.project || "";
	return Number(j.qty) > TOLERANCE ? `${name} · ${amount(j.qty, uom)} here` : name;
}

// What a save has already done to the row on screen, before the list is read again (the read follows and is
// the truth): a move or a boneyard trip takes the quantity off, a count sets it. Mutates and returns the row
// the page holds, so the list's identity (and with it the reorder boxes' read) does not change.
export function apply_local(kind, row, values) {
	if (!row) return row;
	const qty = number((values || {}).qty);
	if (!Number.isFinite(qty)) return row;
	const on_hand = Number(row.on_hand) || 0;
	if (kind === "move" || kind === "boneyard" || kind === "take") row.on_hand = Math.max(on_hand - qty, 0);
	else if (kind === "count") row.on_hand = Math.max(qty, 0);
	return row;
}

// The buttons a row shows, in order. `warehouse` is the bin on screen; `place` is here_place's answer for it
// (v1.937.0), which a page from before it does not pass, and then no row offers a take.
//   count     Stock Reconciliation create + submit (set_count posts one as the user)
//   whose     the same, at the Project Shelf when a count there names its jobs (change_whose)
//   move      Stock Entry create + submit, and something here to move
//   keep      the module gate, for an item listed here that is not on the bin, at a place items may be
//             put on (assignable: not the boneyard, the Project Shelf or a job site)
//   boneyard  the module gate, a transfer, a boneyard set, something here, and not the boneyard
//   unassign  the module gate, for an item this bin holds by rule, default or nobody's decision
//   take      "Used on the job" (v1.937.0): Stock Entry create + submit, something here, at the Project Shelf or
//             a job site that is not a finished job's (a take there is charged to that job, and refused)
export function row_actions(row, perms, warehouse, place) {
	const p = perms || {};
	const r = row || {};
	const here = Number(r.on_hand) > TOLERANCE;
	const is_boneyard = !!p.boneyard && p.boneyard === warehouse;
	const out = [];
	if (p.can_count) out.push("count");
	// Say again whose the item's latest count at the Project Shelf was (v1.843.0).
	if (p.can_count && count_names_jobs(p, warehouse)) out.push("whose");
	if (p.can_move && here) out.push("move");
	if (p.can_manage && !r.assigned && assignable(p, warehouse)) out.push("keep");
	if (p.can_manage && p.can_move && p.boneyard && !is_boneyard && here) out.push("boneyard");
	if (p.can_manage && (r.assigned || r.is_default || r.undecided)) out.push("unassign");
	if (p.can_move && here && place && !place.closed && (place.kind === "shelf" || place.kind === "site")) out.push("take");
	return out;
}

// The bin's own buttons: add an existing item, or create one and put it here. None where nothing is put on
// a bin (assignable).
export function bin_actions(perms, warehouse) {
	const p = perms || {};
	if (!p.can_manage || !assignable(p, warehouse)) return [];
	return p.can_create_items ? ["add", "create"] : ["add"];
}

// ------------------------------------------------------------------ New item, from any screen (v1.894.0)

// The operations manager's ask (2026-12-09, "an add item to the database button in the BIN Manager"), Option A:
// New item on every screen, the bin optional. Most new items are made before anyone knows their bin, and
// until now New item lived only inside a bin, and needed that bin.

// Whether New item is offered: the bin-assignment gate and Item create, exactly as at a bin (bin_actions).
export function can_create(perms) {
	const p = perms || {};
	return !!(p.can_manage && p.can_create_items);
}

// The bin New item starts on: the bin on screen when an item may be put on it, else none ("").
export function create_start(perms, target) {
	const t = target || {};
	return t.screen === "bin" && assignable(perms, t.warehouse) ? t.warehouse : "";
}

// The bins New item may put the item on, for what is typed: never the boneyard, the Project Shelf or a job
// site (assignable), the first `limit` (30). Nothing is listed until something is typed: no bin is a choice.
export function create_bins(bins, perms, query, limit) {
	if (!String(query || "").trim()) return [];
	return filter_bins(bins, query)
		.filter((b) => b && b.warehouse && !b.is_boneyard && assignable(perms, b.warehouse))
		.slice(0, limit || 30);
}

// The save New item makes: the bin's own (create_and_assign, with its client_ref) when a bin was chosen, else
// the Item alone (create_item).
export function create_request(warehouse, values, ref) {
	return warehouse ? request("create", warehouse, null, values, ref) : request("create_item", null, null, values, ref);
}

// What a search that found nothing puts in New item's boxes: a single word reads as a part or model number,
// anything with a space as the item's name. Either can be changed in the dialog.
export function create_prefill(query) {
	const text = String(query || "").trim();
	if (!text) return {};
	return /\s/.test(text) ? { item_name: text } : { item_code: text };
}

// ------------------------------------------------------------------ Add item here (v1.937.0)

// The purchasing lead's ask (ER-2026-1360795): add an item at the Project Shelf, the boneyard and a job site.
// Add existing item and New item are an assign, which those places refuse (assignable), so they had no way in
// here. Stock arrives at them three ways, each a different document, and the dialog asks which
// (ADD_SOURCES). Every save is /stock-scan's own (add, move_here), so it is logged and undoable the same way.

// The answers to "Where did these come from?".
export const ADD_SOURCES = [
	{ key: "move_here", label: "Moved here from another location", button: "Move here" },
	{ key: "receive", label: "Delivered on a purchase order not yet received", button: "Receive" },
	{ key: "found", label: "Not on any record", button: "Add" },
];

// The longest reason "Not on any record" takes: stock_scan_rules.ADD_REASON_MAX, one line for the reviewer.
export const ADD_NOTE_MAX = 140;

/**
 * What kind of place `warehouse` is, for Add item here and Used on the job: { warehouse, kind, project,
 * project_name, closed } with kind "shelf", "site" or "boneyard", or null for any other place. `bin` is the boot's row for it
 * (bin_views.decorate gives every job site its kind, and a job's site its project); `location` is the bin's own
 * read, which answers for a site opened since the boot was read (get_location's job_site and project_shelf).
 * A site with no job of its own (production's hand-made Job Site - SF) has project null.
 */
export function here_place(perms, warehouse, bin, location) {
	const p = perms || {};
	const b = bin || {};
	const loc = location && location.warehouse === warehouse ? location : {};
	if (!warehouse) return null;
	if (p.boneyard && p.boneyard === warehouse) return { warehouse, kind: "boneyard", project: null, project_name: null, closed: false };
	if (b.kind === "project_shelf" || loc.project_shelf) return { warehouse, kind: "shelf", project: null, project_name: null, closed: false };
	const site = loc.job_site && loc.job_site.project ? loc.job_site : null;
	if (b.kind === "job_site" || site) {
		const project = b.project || (site && site.project) || null;
		const project_name = project ? b.project_name || (site && site.project_name) || project : null;
		return { warehouse, kind: "site", project, project_name, closed: !!b.project_closed };
	}
	return null;
}

// The bin's door: Add item here, at a place nothing is put on as an item's bin (assignable is false: the Project
// Shelf, the boneyard, a job site), for a caller who may post a transfer or a receipt. Not at a finished job's
// site: nothing more goes there (job_sites.refuse_send).
export function here_actions(perms, warehouse, place) {
	const p = perms || {};
	if (!warehouse || assignable(p, warehouse)) return [];
	if (place && place.closed) return [];
	return p.can_move || p.can_receive ? ["add_here"] : [];
}

// Whether the door adds at this place, or first opens a job's own site: a job site with no job of its own is
// charged to nobody, so its stock is added at the job's site instead (the person names the job).
export function needs_job_site(place) {
	return !!place && place.kind === "site" && !place.project;
}

/**
 * The answers to "Where did these come from?" for the item picked: get_item's answer at the place on screen.
 * Each is { key, label, button, enabled, why, choices }, a choice being { value, label, qty, enabled, why, ...}.
 *   move_here  the places it is on hand elsewhere (get_item's `elsewhere`), each a source to transfer from,
 *              with what is free to move there (`available`). Stock Entry create + submit (can_move).
 *   receive    its open purchase order lines (`open_orders`), each with what is still to come, in the stock
 *              unit. Purchase Receipt create + submit (can_receive). At a job's site a line bought for another
 *              job is shown and refused (stock_scan_rules.site_receipt_clash): the site's takes are its job's.
 *   found      on no record: a Material Receipt at the cost on record, flagged for review (can_move).
 * A brand-new item (`fresh`: just made with New item) is on no record anywhere, so "found" is all it gets.
 */
export function add_sources(item, perms, place, fresh) {
	const p = perms || {};
	const it = item || {};
	const uom = it.stock_uom || "";
	const here = place && place.warehouse;
	const site_job = place && place.kind === "site" ? place.project : null;
	const places = (Array.isArray(it.elsewhere) ? it.elsewhere : [])
		.filter((e) => e && e.warehouse && e.warehouse !== here)
		.map((e) => {
			const free = Number(e.available !== undefined && e.available !== null ? e.available : e.on_hand) || 0;
			const where = e.job_site ? " (job site)" : e.project_shelf ? " (Project Shelf)" : "";
			return {
				value: e.warehouse,
				label: `${e.warehouse_name || e.warehouse}${where} · ${amount(free, uom)}`,
				qty: free,
				enabled: free > TOLERANCE,
				why: free > TOLERANCE ? "" : "All of it is reserved there.",
			};
		});
	const lines = (Array.isArray(it.open_orders) ? it.open_orders : [])
		.filter((l) => l && l.purchase_order_item)
		.map((l) => {
			const to_come = Number(l.pending_stock_qty) || 0;
			const job = l.project_name || l.project;
			const other = !!(site_job && l.project && l.project !== site_job);
			const bits = [l.purchase_order, l.supplier_name || l.supplier, `${amount(to_come, uom)} to come`];
			if (job) bits.push(`for ${job}`);
			else if (l.for_project_shelf) bits.push("for the Project Shelf");
			return {
				value: l.purchase_order_item,
				label: bits.filter(Boolean).join(" · "),
				qty: to_come,
				project: l.project || null,
				enabled: !other && to_come > TOLERANCE,
				why: other ? `Ordered for ${job}: receive it in the shop or at that job's site.` : "",
			};
		});
	const source = (key, enabled, why, choices) => {
		const s = ADD_SOURCES.find((x) => x.key === key);
		return { key, label: s.label, button: s.button, enabled, why: enabled ? "" : why, choices };
	};
	const found = source("found", !!p.can_move, "You can't post stock entries.", []);
	if (fresh) return [found];
	return [
		source(
			"move_here",
			!!p.can_move && places.some((c) => c.enabled),
			p.can_move ? "It is on hand nowhere else." : "You can't post stock entries.",
			places
		),
		source(
			"receive",
			!!p.can_receive && lines.some((c) => c.enabled),
			!p.can_receive ? "You can't receive purchase orders." : lines.length ? "None of its open orders can be received here." : "There is no open purchase order for it.",
			lines
		),
		found,
	];
}

/**
 * The job question a source asks at `place` (here_place): "onto" or "off" for a move onto or off the Project
 * Shelf (`move_rule`, the controller's job_rule between the source and here), "found" for stock on no record at
 * the shelf (everything on it is a job's), else null. A receipt carries its order line's job, and a job's site
 * names its own, so neither asks.
 */
export function add_job_rule(source, place, move_rule) {
	if (source === "move_here") return move_rule || null;
	if (source === "found") return place && place.kind === "shelf" ? "found" : null;
	return null;
}

// The job question Used on the job asks: at the Project Shelf, and at a job site with no job of its own. At a
// job's site the take is that job's (job_site_rules.site_take_project), so nothing is asked.
export function take_rule(place) {
	if (!place) return null;
	if (place.kind === "shelf") return "take";
	return place.kind === "site" && !place.project ? "take" : null;
}

// What check_values says about an Add item here save, or null.
function add_problem(kind, v) {
	if (!v.item_code) return "Pick an item.";
	const qty = number(v.qty);
	const uom = v.stock_uom;
	if (kind === "move_here" && !v.source) return "Pick where it was moved from.";
	if (kind === "receive" && !v.purchase_order_item) return "Pick the purchase order it came on.";
	if (!Number.isFinite(qty) || qty <= 0) return "Enter how many, more than 0.";
	if (kind === "move_here" && given(v.max) && qty > Number(v.max) + TOLERANCE) return `Only ${amount(v.max, uom)} can be moved from there.`;
	if (kind === "found") {
		const note = String(v.note || "").trim();
		if (!note) return "Say why these are here, in one line for the reviewer.";
		if (note.length > ADD_NOTE_MAX) return `Keep the reason to one line (${ADD_NOTE_MAX} characters).`;
	}
	if (v.job_rule && JOB_REFUSALS[v.job_rule] && !String(v.project || "").trim()) return JOB_REFUSALS[v.job_rule];
	// The answers to the server's questions, once asked: the order's price, or a unit cost.
	if (kind === "receive" && v.no_charge) {
		if (!String(v.no_charge_reason || "").trim()) return "Say why it was free.";
	} else if (kind === "receive" && "order_rate" in v) {
		const price = orderPriceProblem(v.order_rate, v.order_uom);
		if (price.problem) return price.problem;
	}
	if (kind === "found" && "rate" in v) {
		const cost = unitCostProblem(given(v.rate) ? v.rate : "", uom, qty, v.max_value);
		if (cost.problem) return cost.problem;
	}
	return null;
}

// Unassign is refused while stock is here (stock_scan_rules.unassign_refusal), so with stock it
// first offers what empties the bin: Move, and Send to boneyard when that is set up.
export function unassign_plan(row, perms, warehouse) {
	const on_hand = Number(row && row.on_hand) || 0;
	if (on_hand <= TOLERANCE) return { direct: true, options: [] };
	const offered = row_actions(row, perms, warehouse).filter((a) => a === "move" || a === "boneyard");
	return { direct: false, options: offered };
}

// Why a row is listed here, as short labels (api.stock_scan._items_at's reasons).
export function why_listed(row) {
	const r = row || {};
	const out = [];
	if (r.assigned) out.push({ key: "assigned", label: "On this bin", tone: "good" });
	if (r.is_default) out.push({ key: "default", label: "Default bin", tone: "service" });
	if (Number(r.on_order) > TOLERANCE) out.push({ key: "on_order", label: `${plain(r.on_order)} on order`, tone: "warn" });
	if (r.undecided) out.push({ key: "undecided", label: "Not decided", tone: "warn" });
	if (!r.assigned && !r.is_default && !r.undecided && Number(r.on_hand) > TOLERANCE) {
		out.push({ key: "stock_only", label: "Stock only", tone: "neutral" });
	}
	return out;
}

// ------------------------------------------------------------------ make it the item's bin

// Ticked when the move takes everything on hand: the item lives where its stock went. A partial
// move leaves stock behind, which keeps this bin's claim on it (bin_assignments._plan_source).
export function make_home_default(qty, on_hand) {
	const q = number(qty);
	const have = Number(on_hand) || 0;
	return have > TOLERANCE && Number.isFinite(q) && q >= have - TOLERANCE;
}

// The box's state after the quantity changes: decided again until the person has touched it.
export function make_home_after_qty(state, qty, on_hand) {
	if (state && state.touched) return state;
	return { touched: false, value: make_home_default(qty, on_hand) };
}

export function make_home_touched(value) {
	return { touched: true, value: !!value };
}

// Whether the box shows at all: it changes assignments (the module gate), and nothing is ever
// assigned to the boneyard (bin_assignments._refuse_boneyard).
export function make_home_offered(perms, to_warehouse, to_kind) {
	const p = perms || {};
	// Nor to the Project Shelf or a job site: nothing is kept at either as an item's bin, and the
	// server refuses both as a home.
	if (to_kind === "project_shelf" || to_kind === "job_site") return false;
	return !!p.can_manage && !!to_warehouse && to_warehouse !== p.boneyard;
}

// ------------------------------------------------------------------ the picker and lists

function words(text) {
	return String(text || "")
		.toLowerCase()
		.split(/\s+/)
		.filter(Boolean);
}

// Bins whose name or trail holds every word typed.
export function filter_bins(bins, query) {
	const want = words(query);
	const list = Array.isArray(bins) ? bins : [];
	if (!want.length) return list.slice();
	return list.filter((b) => {
		const hay = `${b.warehouse_name || ""} ${b.trail || ""} ${b.warehouse || ""}`.toLowerCase();
		return want.every((w) => hay.includes(w));
	});
}

// The picker's sections: bins under the same parent together, in the order they first appear.
export function group_bins(bins) {
	const groups = [];
	const by = new Map();
	for (const b of bins || []) {
		const key = b.trail || "";
		if (!by.has(key)) {
			const group = { trail: key, bins: [] };
			by.set(key, group);
			groups.push(group);
		}
		by.get(key).bins.push(b);
	}
	return groups;
}

// Where Move can send an item: every other bin, filtered by what is typed, the first `limit`.
export function destinations(bins, current, query, limit) {
	return filter_bins(bins, query)
		.filter((b) => b.warehouse !== current)
		.slice(0, limit || 30);
}

// This bin's saves among the caller's recent ones: to it, or out of it.
export function bin_recent(recent, warehouse) {
	return (recent || []).filter((r) => r && (r.warehouse === warehouse || r.from_warehouse === warehouse));
}

// A save's log row at the top of the list, replacing an older copy of itself (an undo).
export function merge_recent(recent, row) {
	if (!row || !row.name) return (recent || []).slice();
	return [row].concat((recent || []).filter((r) => r && r.name !== row.name));
}

// A recent row in words: what was done, for the list under the items.
export function describe_log(row) {
	const r = row || {};
	const what = r.item_name || r.item_code || "";
	const qty = amount(r.qty, r.stock_uom);
	switch (r.action) {
		case "Assign":
			return r.created_item ? `New item ${what}, put on ${r.warehouse_name}` : `Put ${what} on ${r.warehouse_name}`;
		case "Unassign":
			return `Took ${what} off ${r.warehouse_name}`;
		case "Move To":
			return `Moved ${qty} of ${what} to ${r.warehouse_name}${r.moved_home ? " (its bin now)" : ""}`;
		case "Boneyard":
			return `Sent ${qty} of ${what} to the boneyard`;
		case "Count":
			return `Counted ${qty} of ${what} (was ${amount(r.qty_before, r.stock_uom)})`;
		case "Move":
			return `Moved ${qty} of ${what} here`;
		case "Take":
			return `Took ${qty} of ${what}`;
		case "Add Without PO":
			return `Added ${qty} of ${what} here (on no record)`;
		case "Receive":
			return `Received ${qty} of ${what}${r.purchase_order ? ` on ${r.purchase_order}` : ""}`;
		default:
			return `${r.action || "Saved"}: ${qty} of ${what}`;
	}
}
