#!/usr/bin/env node
/**
 * Browser Back / Forward on the Rental Planner (v1.563.0), run against a model of the router.
 *
 * Loads the REAL page script (asset_management/page/rental_planner/rental_planner.js) into a vm
 * context over a small fake Desk and session history, then clicks Next, the flow's own Back
 * button, and the browser's Back and Forward. Plain node, no runner, no npm install.
 *
 * The model follows Frappe v16's router where the page depends on it: set_route pushes the path
 * (or replaces it when frappe.route_flags.replace_route is set) and shows the page, which runs
 * on_page_show; a browser traversal lands on an entry and shows the page for it; Back from the
 * first entry leaves the page. jQuery is a recording stand-in: every element remembers its text
 * and its click handler, so a test clicks a button by its label. FieldGroup holds values the
 * test sets.
 *
 * The operations manager's rule: every screen of a multi-screen page is its own history entry, Back never loses
 * work, and Forward restores the screen.
 *
 * S3.6 (v1.656.0) adds the keyboard: `press` models Enter and Space as the browser handles them,
 * so a booking bar or a step that is only a clickable <div> fails here.
 *
 * Run: node scripts/test_rental_planner_history.js
 */

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { pathToFileURL } = require("url");

const SCRIPT = path.join(
	__dirname,
	"..",
	"erpnext_enhancements",
	"asset_management",
	"page",
	"rental_planner",
	"rental_planner.js"
);
const LOADER = path.join(__dirname, "..", "erpnext_enhancements", "public", "js", "sf_kit_loader.js");
const SF_BUNDLE = path.join(__dirname, "..", "erpnext_enhancements", "public", "js", "sf_kit.bundle.js");
let kitCopies = 0;

let checks = 0;
let failures = 0;
const tests = [];
const test = (name, fn) => tests.push({ name, fn });

function check(label, actual, expected) {
	checks += 1;
	const a = JSON.stringify(actual);
	const e = JSON.stringify(expected);
	if (a !== e) {
		failures += 1;
		console.log(`  FAIL ${label}\n    expected ${e}\n    actual   ${a}`);
	}
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
async function settle() {
	for (let i = 0; i < 6; i++) await tick();
}

// ------------------------------------------------------------------ fake jQuery

function makeJQuery(registry) {
	// `html` is the markup the element was made from and `attrs` what the page set on it, so a
	// keyboard check can tell a real <button> from a clickable <div> (S3.6).
	function element(html) {
		// `node` is what the real sf_kit is handed (el[0]): it writes its state panel into innerHTML,
		// then looks up the panel's one action button there, a fresh one per panel.
		const node = {
			innerHTML: "",
			// Focus moved here by the page (S3.6): the registry remembers which element has it.
			focus() {
				registry.focused = self;
			},
			querySelector(sel) {
				if (sel !== ".sf-state-action" || !node.innerHTML.includes("sf-state-action")) return null;
				if (node.actionFor !== node.innerHTML) {
					const button = { clicks: [], addEventListener: (type, fn) => type === "click" && button.clicks.push(fn) };
					node.action = button;
					node.actionFor = node.innerHTML;
				}
				return node.action;
			},
		};
		const state = { text: "", handlers: {}, value: "", node, html: typeof html === "string" ? html : "", attrs: {} };
		const self = new Proxy(function () {}, {
			get(_target, prop) {
				if (prop === "__state") return state;
				if (prop === "then") return undefined;
				if (prop === "jquery") return "3.7.1-stand-in";
				if (prop === "0") return node;
				if (prop === "text") {
					return (value) => {
						if (value === undefined) return state.text;
						state.text = String(value);
						return self;
					};
				}
				if (prop === "on") {
					return (events, fn) => {
						String(events)
							.split(/\s+/)
							.forEach((evt) => (state.handlers[evt] = fn));
						return self;
					};
				}
				if (prop === "val") {
					return (value) => {
						if (value === undefined) return state.value;
						state.value = value;
						return self;
					};
				}
				if (prop === "attr") {
					return (key, value) => {
						if (key && typeof key === "object") Object.assign(state.attrs, key);
						else if (value === undefined) return state.attrs[key];
						else state.attrs[key] = value;
						return self;
					};
				}
				if (prop === "get") return () => ({});
				if (prop === "offset") return () => ({ left: 0, top: 0 });
				if (prop === "prop") return (_k, v) => (v === undefined ? false : self);
				if (prop === "data") return () => undefined;
				if (prop === "find") return () => element();
				return () => self;
			},
		});
		registry.push(self);
		return self;
	}
	const $ = (html) => element(html);
	return $;
}

// ------------------------------------------------------------------ fake desk + history

function makeWorld() {
	const world = {
		entries: ["/desk/somewhere-else"],
		index: 0,
		session: new Map(),
		local: new Map(),
		requests: [],
		created: [],
		// Methods whose calls fail as a 500 would (v1.645.0: the board's error panel).
		down: new Set(),
		// Methods answered with this HTTP status and body instead (the real kit's quiet path only).
		replies: new Map(),
		confirmAnswer: true,
	};
	// An entry is its whole address; the route is its path, and the query is route options.
	world.path = () => world.entries[world.index].split("?")[0];
	world.search = () => {
		const q = world.entries[world.index].split("?")[1];
		return q ? `?${q}` : "";
	};
	world.route = () => world.path().replace(/^\/desk\//, "").split("/").filter(Boolean);
	return world;
}

// `options.kit`: the page gets the REAL sf_kit (desk.installKit() before the first show), whose
// quiet call is a fetch answered here; otherwise this fake frappe has no require, and the loader
// hands the page its plain stand-in.
function loadPage(world, options) {
	const opts = options || {};
	const registry = [];
	const $ = makeJQuery(registry);
	// Frappe's pageview creates the page wrapper as frappe.pages[name] before it evaluates the
	// script, and passes that same object to on_page_load / on_page_show.
	const pages = { "rental-planner": {} };
	const routeFlags = {};

	// The router's route(): parse() copies the address's query into frappe.route_options, merged
	// into what is there (set_route_options_from_url), then the page for the route is shown.
	const show = () => {
		if (!frappe.route_options) frappe.route_options = {};
		new URLSearchParams(world.search()).forEach((value, key) => {
			frappe.route_options[key] = value;
		});
		const route = world.route();
		const page = pages[route[0]];
		if (!page) return;
		if (!page.__loaded) {
			page.on_page_load(page);
			page.__loaded = true;
		}
		page.on_page_show(page);
	};

	class FieldGroup {
		constructor({ fields }) {
			this.fields = fields;
			this.values = {};
			this.fields_dict = new Proxy({}, { get: () => ({ $input: $() }) });
			world.fg = this;
		}
		make() {}
		set_values(values) {
			Object.assign(this.values, values);
		}
		set_value(key, value) {
			this.values[key] = value;
		}
		get_value(key) {
			return this.values[key];
		}
		get_values(ignoreErrors) {
			if (!ignoreErrors) {
				const missing = this.fields.filter((f) => f.reqd && !this.values[f.fieldname]);
				if (missing.length) return null;
			}
			return Object.assign({}, this.values);
		}
	}

	const storage = (map) => ({
		getItem: (k) => (map.has(k) ? map.get(k) : null),
		setItem: (k, v) => map.set(k, String(v)),
		removeItem: (k) => map.delete(k),
	});

	const addDays = (date, n) => {
		const d = new Date(`${date}T00:00:00Z`);
		d.setUTCDate(d.getUTCDate() + n);
		return d.toISOString().slice(0, 10);
	};

	const responders = {
		// The board's first day asked for is remembered in world.starts.
		"erpnext_enhancements.asset_management.rental_planner.get_timeline": (args) => {
			world.starts = (world.starts || []).concat(args.start || "");
			return (
				world.timeline || {
					start: "2026-10-01 00:00:00",
					days: 31,
					fountains: [],
					pools: [],
				}
			);
		},
		"erpnext_enhancements.asset_management.rental_availability.get_availability": () => ({
			fountains: [{ asset: "F-1", asset_name: "Tiered Fountain", item_code: "TF", available: true, conflicts: [] }],
			pools: [],
		}),
		"erpnext_enhancements.asset_management.rental_planner.create_rental": (args) => {
			world.created.push(args.data);
			return { name: "RNT-2026-00001", project: null };
		},
	};

	const frappe = {
		pages,
		route_flags: routeFlags,
		route_options: null,
		get_route: () => world.route(),
		// v16's set_route: a plain object among the parts becomes frappe.route_options (make_url),
		// and push_state pushes (or, with replace_route, replaces) only when the path or the query
		// differs from the address on screen, then routes. Before v16.50 the query is JSON-encoded,
		// quotes and all, and decides only whether to push: the PATH alone is pushed. From v16.50
		// (`opts.queryInUrl`, frappe PR #40040) a plain value is written as itself and the query is
		// pushed with the path.
		set_route(...args) {
			const route = Array.isArray(args[0]) ? args[0] : args;
			const parts = [];
			route.forEach((part) => {
				if (part && typeof part === "object") frappe.route_options = part;
				else parts.push(part);
			});
			const path = "/desk/" + parts.join("/");
			const encode = (v) => (opts.queryInUrl && (v === null || typeof v !== "object") ? String(v) : JSON.stringify(v));
			const query = Object.entries(frappe.route_options || {})
				.map(([k, v]) => `${k}=` + encodeURIComponent(encode(v)))
				.join("&");
			const search = query ? `?${query}` : "";
			if (world.path() !== path || world.search() !== search) {
				const target = opts.queryInUrl ? path + search : path;
				if (routeFlags.replace_route) {
					world.entries[world.index] = target;
				} else {
					world.entries = world.entries.slice(0, world.index + 1);
					world.entries.push(target);
					world.index += 1;
				}
				show();
			}
			return Promise.resolve();
		},
		call({ method, args }) {
			world.requests.push(method);
			if (world.down.has(method)) return Promise.reject({ status: 500 });
			const respond = responders[method];
			return Promise.resolve({ message: respond ? respond(args || {}) : null });
		},
		confirm(_message, yes, no) {
			(world.confirmAnswer ? yes : no)();
		},
		msgprint: (m) => (world.lastMessage = typeof m === "string" ? m : m.message),
		show_alert: () => {},
		ui: {
			make_app_page: () => ({
				main: $(),
				set_title: (t) => (world.title = t),
				clear_actions: () => {},
				set_primary_action: (label, fn) => (world.primary = { label, fn }),
				set_secondary_action: () => {},
			}),
			FieldGroup,
			form: {
				make_control: () => ({ set_value() {}, get_value: () => "" }),
				make_quick_entry: () => {},
			},
		},
		datetime: {
			get_today: () => "2026-10-01",
			add_days: addDays,
			str_to_user: (v) => String(v || ""),
			str_to_obj: (v) => new Date(String(v).replace(" ", "T")),
			get_day_diff: () => 0,
		},
		utils: { escape_html: (s) => s },
	};

	if (opts.kit) {
		frappe.session = { user: "planner@example.com" };
		frappe.require = (_paths, cb) => cb();
	}

	const reply = (status, body) => ({ status, text: () => Promise.resolve(JSON.stringify(body)) });
	const window = {
		frappe,
		// The real kit's quiet call: a fetch to /api/method/<method>, form-encoded.
		fetch(url) {
			const method = decodeURIComponent(String(url).split("/api/method/")[1].split("?")[0]);
			world.requests.push(method);
			if (world.down.has(method)) return Promise.resolve(reply(500, { exc_type: "Exception", exception: "Traceback" }));
			const answer = world.replies.get(method);
			if (answer) return Promise.resolve(reply(answer.status, answer.body));
			const respond = responders[method];
			return Promise.resolve(reply(200, { message: respond ? respond({}) : null }));
		},
		sessionStorage: storage(world.session),
		localStorage: storage(world.local),
		// The browser's session history: a page's own push adds an entry and a replace rewrites the
		// one on screen, neither of them routing (no popstate fires for either).
		history: {
			state: null,
			back() {
				world.pendingTraversal = -1;
			},
			pushState(_state, _title, url) {
				world.entries = world.entries.slice(0, world.index + 1);
				world.entries.push(String(url));
				world.index += 1;
				world.pushes = (world.pushes || 0) + 1;
			},
			replaceState(_state, _title, url) {
				world.entries[world.index] = String(url);
			},
		},
		location: {
			get pathname() {
				return world.path();
			},
			get search() {
				return world.search();
			},
		},
	};

	const context = {
		frappe,
		window,
		document: { getElementById: () => null, head: {}, createTextNode: (t) => t },
		$,
		__: (text, args) => (args ? text.replace(/\{(\d+)\}/g, (_m, i) => args[i]) : text),
		moment: (d) => ({ format: () => "2026-10-01", add: () => ({ toDate: () => new Date(d) }) }),
		format_currency: (v) => String(v),
		console,
	};
	vm.createContext(context);
	// The global bundle's sf_kit loader (window.sf_kit_ready), as the Desk boots with it. This fake
	// frappe has no require, so pages get the loader's plain stand-in.
	vm.runInContext(fs.readFileSync(LOADER, "utf8"), context, { filename: LOADER });
	vm.runInContext(fs.readFileSync(SCRIPT, "utf8"), context, { filename: SCRIPT });

	const desk = {
		world,
		registry,
		frappe,
		show,
		// The real sf_kit.bundle.js installed on this page's window (a fresh copy of the module per
		// page, so it installs again).
		async installKit() {
			globalThis.window = window;
			// Signed in: the kit reads a 401/403 with no user_id cookie as a lapsed session.
			context.document.cookie = "sid=abc; user_id=planner%40example.com";
			globalThis.document = context.document;
			await import(pathToFileURL(SF_BUNDLE).href + `?planner=${++kitCopies}`);
		},
		planner: () => pages["rental-planner"].rental_planner,
		open(pathname) {
			world.entries = world.entries.slice(0, world.index + 1);
			world.entries.push(pathname);
			world.index += 1;
			show();
		},
		async back() {
			if (world.index === 0) return;
			world.index -= 1;
			show();
			await settle();
		},
		async forward() {
			if (world.index >= world.entries.length - 1) return;
			world.index += 1;
			show();
			await settle();
		},
		// The page's own history.back() lands like the browser's.
		async flush() {
			await settle();
			if (world.pendingTraversal) {
				world.pendingTraversal = 0;
				await desk.back();
			}
			await settle();
		},
		async click(label) {
			const el = [...registry].reverse().find((e) => e.__state.text === label && e.__state.handlers.click);
			if (!el) throw new Error(`no clickable "${label}"`);
			el.__state.handlers.click({ preventDefault() {}, stopPropagation() {} });
			await desk.flush();
		},
		// Enter or Space on an element, as the browser handles it (S3.6): a <button> turns the key
		// into its own click; anything else is reachable only with role="button", tabindex="0"
		// and a keydown handler of its own. Throws when the element has no keyboard path.
		async press(el, key) {
			const s = el.__state;
			// A key's click on a button has detail 0; a mouse click's is 1 or more.
			const event = { key, detail: 0, preventDefault() {}, stopPropagation() {} };
			if (/^<button\b[^>]*\btype="button"/.test(s.html) && s.handlers.click) {
				s.handlers.click(event);
			} else if (/role="button"/.test(s.html) && /tabindex="0"/.test(s.html) && s.handlers.keydown) {
				s.handlers.keydown(event);
			} else {
				throw new Error(`no keyboard path to ${s.html || "an element"} "${s.text}"`);
			}
			await desk.flush();
		},
		// Elements made with this class: whole class names only, so rp-bar is not rp-bar-text.
		made: (cls) => registry.filter((e) => new RegExp(`class="(?:[^"]*\\s)?${cls}[\\s"]`).test(e.__state.html)),
		here: () => world.entries[world.index],
		length: () => world.entries.length,
	};
	return desk;
}

async function throughDates(desk) {
	desk.world.fg.values = {
		delivery_datetime: "2026-10-03 09:00:00",
		takedown_datetime: "2026-10-04 17:00:00",
		event_name: "Gala",
	};
	await desk.click("Next: Fountains");
}

// ------------------------------------------------------------------ scenarios

test("New Rental is an entry; Back returns to the board", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner");
	await settle();
	check("board title", desk.world.title, "Rental Planner");
	desk.world.primary.fn();
	await desk.flush();
	check("on step 1", desk.here(), "/desk/rental-planner/new/dates");
	await desk.back();
	check("Back to the board", desk.here(), "/desk/rental-planner");
	check("board shown again", desk.world.title, "Rental Planner");
});

test("Each Next is an entry; Back and Forward walk the steps", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(desk);
	check("on step 2", desk.here(), "/desk/rental-planner/new/fountains");
	await desk.back();
	check("Back to step 1", desk.here(), "/desk/rental-planner/new/dates");
	check("dates kept", desk.world.fg.values.event_name, "Gala");
	await desk.forward();
	check("Forward to step 2", desk.here(), "/desk/rental-planner/new/fountains");
});

test("The flow's Back button steps back through history, adding no entry", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(desk);
	const before = desk.length();
	await desk.click("Back");
	check("on step 1", desk.here(), "/desk/rental-planner/new/dates");
	check("no new entry", desk.length(), before);
	await desk.forward();
	check("Forward still reaches step 2", desk.here(), "/desk/rental-planner/new/fountains");
});

test("A step whose earlier steps are unfinished is corrected in place", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner/new/review");
	await settle();
	check("corrected to step 1", desk.here(), "/desk/rental-planner/new/dates");
	check("no extra entry", desk.length(), 2);
	await desk.back();
	check("Back leaves the page", desk.here(), "/desk/somewhere-else");
});

test("A reload keeps the draft and the step", async () => {
	const world = makeWorld();
	const first = loadPage(world);
	first.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(first);
	// Pick a fountain on step 2 by writing the draft as the checkbox does.
	first.planner().draft.fountains.push({ asset: "F-1", asset_name: "Tiered Fountain", rate: 0 });
	first.planner().save_draft();
	const reloaded = loadPage(world);
	reloaded.show();
	await settle();
	check("still on step 2", reloaded.here(), "/desk/rental-planner/new/fountains");
	check("fountain kept", reloaded.planner().draft.fountains.length, 1);
	check("dates kept", reloaded.planner().draft.event_name, "Gala");
});

test("After booking, Back cannot resubmit the old draft", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(desk);
	desk.planner().draft.fountains.push({ asset: "F-1", asset_name: "Tiered Fountain", rate: 0 });
	await desk.click("Next: Customer");
	check("on step 3", desk.here(), "/desk/rental-planner/new/customer");
	desk.world.fg.values = { customer: "CUST-1", create_project: 1 };
	await desk.click("Next: Review");
	check("on step 4", desk.here(), "/desk/rental-planner/new/review");
	await desk.click("Place Hold");
	check("one booking created", desk.world.created.length, 1);
	check("as a hold", desk.world.created[0].status, "Tentative");
	check("confirmation shown", desk.world.title, "Rental Booked");
	await desk.back();
	check("Back from the confirmation lands on step 1, not a filled step 3", desk.here(), "/desk/rental-planner/new/dates");
	check("draft cleared", desk.planner().draft.fountains.length, 0);
	check("still one booking", desk.world.created.length, 1);
});

test("A board that failed to load says so, and Try again loads it in place", async () => {
	const timeline = "erpnext_enhancements.asset_management.rental_planner.get_timeline";
	const world = makeWorld();
	world.down.add(timeline);
	const desk = loadPage(world);
	desk.open("/desk/rental-planner");
	await settle();
	const shown = (text) => desk.registry.some((e) => e.__state.text === text);
	check("one request", world.requests.filter((m) => m === timeline).length, 1);
	check("the error is on the board", shown("Could not load the fleet."), true);
	const entries = desk.length();
	world.down.delete(timeline);
	await desk.click("Try again");
	check("Try again asked again", world.requests.filter((m) => m === timeline).length, 2);
	check("the board drew what came back", shown("No fountains are marked Available for Event Rental yet. Tick it on each fleet Asset."), true);
	check("no history entry for a retry", [desk.here(), desk.length()], ["/desk/rental-planner", entries]);
});

// The REAL sf_kit (v1.645.0): the board's panels drawn by the kit's own state.render, its failures
// in the kit's own rejection shape. A page that reads the kit wrong fails here.
test("Real kit: a failed board is the kit's error panel, Try again loads it, and a 403 is no access", async () => {
	const timeline = "erpnext_enhancements.asset_management.rental_planner.get_timeline";
	const world = makeWorld();
	world.down.add(timeline);
	const desk = loadPage(world, { kit: true });
	await desk.installKit();
	desk.open("/desk/rental-planner");
	await settle();
	const panel = desk.planner().$timeline[0];
	check("the kit's error panel", [panel.innerHTML.includes("sf-state--error"), panel.innerHTML.includes("Could not load the fleet.")], [true, true]);
	check("the kit's sentence, never the exception", [panel.innerHTML.includes("The server could not finish this request."), panel.innerHTML.includes("Traceback")], [true, false]);
	check("frappe put up no message", world.lastMessage, undefined);
	const entries = desk.length();
	world.down.delete(timeline);
	panel.querySelector(".sf-state-action").clicks.forEach((fn) => fn({ preventDefault() {} }));
	await settle();
	check("Try again asked again", world.requests.filter((m) => m === timeline).length, 2);
	const shown = (text) => desk.registry.some((e) => e.__state.text === text);
	check("the board drew what came back", shown("No fountains are marked Available for Event Rental yet. Tick it on each fleet Asset."), true);
	check("no history entry for a retry", [desk.here(), desk.length()], ["/desk/rental-planner", entries]);

	const refused = makeWorld();
	refused.replies.set(timeline, {
		status: 403,
		body: { exc_type: "PermissionError", _server_messages: JSON.stringify([JSON.stringify({ message: "Not permitted to read Asset." })]) },
	});
	const other = loadPage(refused, { kit: true });
	await other.installKit();
	other.open("/desk/rental-planner");
	await settle();
	const denied = other.planner().$timeline[0].innerHTML;
	check("no access", [denied.includes("sf-state--no-access"), denied.includes("You do not have access to the rental fleet.")], [true, true]);
	check("with the server's words", denied.includes("Not permitted to read Asset."), true);
});

test("Starting over after a started draft asks first", async () => {
	const world = makeWorld();
	world.confirmAnswer = false; // "No" = start over
	const desk = loadPage(world);
	desk.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(desk);
	desk.open("/desk/rental-planner");
	await settle();
	desk.world.primary.fn();
	await desk.flush();
	check("fresh draft", desk.planner().draft.delivery_datetime, undefined);
	check("on step 1", desk.here(), "/desk/rental-planner/new/dates");
});

// S3.6 (v1.656.0): the board's booking bars and the wizard's step rail answer the keyboard.
function boardWithBars() {
	const world = makeWorld();
	world.timeline = {
		start: "2026-10-01 00:00:00",
		days: 31,
		fountains: [
			{
				asset: "F-1",
				asset_name: "Tiered Fountain",
				item_code: "TF",
				bars: [
					{ kind: "rental", label: "Gala", status: "Confirmed", from: "2026-10-03", to: "2026-10-05", doctype: "Rental Booking", name: "RNT-2026-00007" },
					{ kind: "prep", from: "2026-10-02", to: "2026-10-03", doctype: "Rental Booking", name: "RNT-2026-00007" },
				],
			},
		],
		pools: [],
	};
	return world;
}

test("Keyboard: a booking bar is a real button, and Enter opens its booking as a click does", async () => {
	const desk = loadPage(boardWithBars());
	desk.open("/desk/rental-planner");
	await settle();
	const bars = desk.made("rp-bar");
	check("two bars drawn", bars.length, 2);
	check("each is a <button type=button>", bars.map((b) => /^<button type="button"/.test(b.__state.html)), [true, true]);
	const [rental, prep] = bars;
	check("the rental bar is named for a screen reader", rental.__state.attrs["aria-label"], "Gala, Confirmed, 2026-10-03 – 2026-10-05, RNT-2026-00007");
	check("the prep bar, which draws no text, is named too", prep.__state.attrs["aria-label"], "Prep, 2026-10-02 – 2026-10-03, RNT-2026-00007");
	const entries = desk.length();
	await desk.press(rental, "Enter");
	check("Enter opened the booking", desk.here(), "/desk/Form/Rental Booking/RNT-2026-00007");
	check("as one history entry, like a click", desk.length(), entries + 1);
	await desk.back();
	check("Back returns to the board", desk.here(), "/desk/rental-planner");
	await desk.press(desk.made("rp-bar")[1], " ");
	check("Space on the prep bar opens it too", desk.here(), "/desk/Form/Rental Booking/RNT-2026-00007");
});

test("Keyboard: the board's ‹ › buttons carry a label, not only a glyph", async () => {
	const desk = loadPage(boardWithBars());
	desk.open("/desk/rental-planner");
	await settle();
	const nav = desk.registry.filter((e) => e.__state.text === "‹" || e.__state.text === "›");
	check("both drawn", nav.length, 2);
	check("labelled", nav.map((e) => e.__state.attrs["aria-label"]), ["Earlier", "Later"]);
});

test("Keyboard: a finished step on the rail is a button; the current one is marked, not clickable", async () => {
	const desk = loadPage(makeWorld());
	desk.open("/desk/rental-planner/new/dates");
	await settle();
	await throughDates(desk);
	check("on step 2", desk.here(), "/desk/rental-planner/new/fountains");
	const steps = desk.made("rp-step").slice(-4);
	const [dates, fountains] = steps;
	check("the rail's first step", dates.__state.text, "1. When and where");
	check("step 1 is a button", /^<button type="button"/.test(dates.__state.html), true);
	check("step 2 is the current step", [fountains.__state.attrs["aria-current"], fountains.__state.handlers.click], ["step", undefined]);
	let refused = false;
	try {
		await desk.press(steps[3], "Enter");
	} catch (error) {
		refused = true;
	}
	check("a step not reached yet is not a control", refused, true);
	desk.registry.focused = null;
	await desk.press(dates, "Enter");
	check("Enter on step 1 goes back to it", desk.here(), "/desk/rental-planner/new/dates");
	const heading = desk.registry.focused;
	check("and focus is on the step's heading, not dropped to <body>", Boolean(heading) && heading.__state.attrs.tabindex, "-1");
	// A mouse click (detail 1) leaves focus where the browser puts it.
	await throughDates(desk);
	const again = desk.made("rp-step").slice(-4)[0];
	desk.registry.focused = null;
	again.__state.handlers.click({ detail: 1, preventDefault() {}, stopPropagation() {} });
	await desk.flush();
	check("a mouse click on step 1 goes back to it too", desk.here(), "/desk/rental-planner/new/dates");
	check("without moving focus", desk.registry.focused, null);
});

// The board's dates in its address (v1.662.0): ?start=YYYY-MM-DD, bare for today. Each runs under
// the router before v16.50 (the path alone is pushed) and after (the query goes with it).
const BOARD = "/desk/rental-planner";
[
	["v16 before 50", {}],
	["v16.50+", { queryInUrl: true }],
].forEach(([router, options]) => {
	test(`Board dates (${router}): a pasted ?start= opens those dates; a reload keeps them`, async () => {
		const world = makeWorld();
		const desk = loadPage(world, options);
		desk.open(`${BOARD}?start=2026-11-02`);
		await settle();
		check("those dates", [desk.planner().board_start, world.starts], ["2026-11-02", ["2026-11-02"]]);
		check("the address untouched, no entry added", [desk.here(), desk.length()], [`${BOARD}?start=2026-11-02`, 2]);
		check("route_options consumed", desk.frappe.route_options, null);
		const reloaded = loadPage(world, options);
		reloaded.show();
		await settle();
		check("a reload: the same dates", reloaded.planner().board_start, "2026-11-02");
	});

	test(`Board dates (${router}): ‹ › and Today are entries; Back and Forward walk them`, async () => {
		const world = makeWorld();
		const desk = loadPage(world, options);
		desk.open(BOARD);
		await settle();
		check("today, on the bare address", [desk.planner().board_start, desk.here()], ["2026-10-01", BOARD]);
		await desk.click("›");
		check("›: its own entry", [desk.here(), desk.length(), desk.planner().board_start], [`${BOARD}?start=2026-10-15`, 3, "2026-10-15"]);
		await desk.click("›");
		check("› again", [desk.here(), desk.length()], [`${BOARD}?start=2026-10-29`, 4]);
		await desk.back();
		check("Back: the dates before, drawn again", [desk.planner().board_start, desk.here(), world.starts.slice(-1)[0]], ["2026-10-15", `${BOARD}?start=2026-10-15`, "2026-10-15"]);
		await desk.back();
		check("Back: today", [desk.planner().board_start, desk.here()], ["2026-10-01", BOARD]);
		await desk.forward();
		check("Forward", [desk.planner().board_start, desk.here()], ["2026-10-15", `${BOARD}?start=2026-10-15`]);
		await desk.click("‹");
		check("‹ back to today is the bare address, as an entry", [desk.here(), desk.length()], [BOARD, 4]);
		await desk.click("Today");
		check("Today on today adds nothing", desk.length(), 4);
	});

	test(`Board dates (${router}): a malformed start, or today's, is today, corrected in place`, async () => {
		for (const bad of ["2026-13-01", "nope", "2026-10-1", "2026-10-01"]) {
			const world = makeWorld();
			const desk = loadPage(world, options);
			desk.open(`${BOARD}?start=${bad}`);
			await settle();
			check(`?start=${bad}: today, quietly`, [desk.planner().board_start, world.lastMessage], ["2026-10-01", undefined]);
			check(`?start=${bad}: the bare address, no entry`, [desk.here(), desk.length()], [BOARD, 2]);
		}
	});

	test(`Board dates (${router}): another page's route options open those dates and reach the address`, async () => {
		const world = makeWorld();
		const desk = loadPage(world, options);
		desk.frappe.set_route("rental-planner", { start: "2026-12-01" });
		await settle();
		check("those dates", [desk.planner().board_start, desk.here()], ["2026-12-01", `${BOARD}?start=2026-12-01`]);
		check("route_options consumed", desk.frappe.route_options, null);
		desk.frappe.set_route("somewhere-else");
		desk.frappe.set_route("rental-planner");
		await settle();
		check("a later plain route replays nothing: today", [desk.planner().board_start, desk.here()], ["2026-10-01", BOARD]);
	});

	test(`Board dates (${router}): the flow returns to the board at the dates it left`, async () => {
		const world = makeWorld();
		const desk = loadPage(world, options);
		desk.open(BOARD);
		await settle();
		await desk.click("›");
		desk.world.primary.fn(); // New Rental
		await desk.flush();
		check("on step 1", desk.here(), "/desk/rental-planner/new/dates");
		await desk.click("Back to Planner");
		check("the flow's Back steps back onto those dates", [desk.here(), desk.planner().board_start], [`${BOARD}?start=2026-10-15`, "2026-10-15"]);
		desk.world.primary.fn();
		await desk.flush();
		await throughDates(desk);
		desk.planner().draft.fountains.push({ asset: "F-1", asset_name: "Tiered Fountain", rate: 0 });
		await desk.click("Next: Customer");
		desk.world.fg.values = { customer: "CUST-1", create_project: 1 };
		await desk.click("Next: Review");
		await desk.click("Place Hold");
		await desk.click("Back to Planner");
		check("from the booked screen: a new entry at those dates", [desk.here(), desk.planner().board_start], [`${BOARD}?start=2026-10-15`, "2026-10-15"]);
		check("route_options consumed", desk.frappe.route_options, null);
	});
});

(async () => {
	for (const { name, fn } of tests) {
		const before = failures;
		try {
			await fn();
		} catch (error) {
			failures += 1;
			console.log(`  ERROR ${error && error.stack}`);
		}
		console.log(`${failures === before ? "ok  " : "FAIL"} ${name}`);
	}
	if (failures) {
		console.log(`\n${failures} of ${checks} checks failed`);
		process.exit(1);
	}
	console.log(`\nall ${checks} checks passed`);
})();
