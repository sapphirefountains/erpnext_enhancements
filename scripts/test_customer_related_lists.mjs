#!/usr/bin/env node
/**
 * v1.876.5: the Customer form opens clean.
 *
 * Until then customer.js's `onload` filled the read-only Table MultiSelects custom_projects and
 * custom_opportunities with frm.clear_table / frm.add_child. frappe's add_child marks the form
 * dirty (frappe 16.61 create_new.js: `if (cur_frm && cur_frm.doc == parent_doc) cur_frm.dirty()`),
 * so every account with a Project or Opportunity opened as "Not Saved", and ERPNext's Create >
 * Quotation, Opportunity and Payment Entry (frappe.model.open_mapped_doc, which refuses a doc with
 * __unsaved) stopped with "You have unsaved changes in this form". The lists are now drawn into two
 * HTML fields and frm.doc is never touched.
 *
 * Runs the real customer.js in a vm over a stub of the frappe pieces it calls, then fires every
 * handler a form opening fires. The stub's add_child / clear_table / set_value / dirty do what
 * frappe 16.61's do to __unsaved (set_value only on a change, model.js), so the old file fails the
 * first check. Then: what the lists request and draw (links, escaping with 16.61's own escape_html,
 * the Opportunity name over its title, the 20-row limit and View all (always the List view, never
 * the user's last view, which can be a Kanban board), a silent request), the
 * loading, empty, failed and no-permission states, a fault in the lists that must not cost the
 * Create menu, a reply that lands after a move to another account, and a site that has not migrated
 * the fields yet.
 *
 * Then every Customer doctype_js file hooks.py lists, joined into one script and run in one
 * function scope the way frappe 16.61 does it (meta.py _add_code, script_manager.js
 * `new Function(__js)()`), over a permissive stub: a duplicate top-level name fails here, and so
 * does any Customer onload/refresh, in any of those files, that leaves the form dirty.
 *
 * Last, the fixtures: the two HTML fields exist and show, the two tables are hidden but still
 * there, and the field order holds the new fields beside them. Every name here is invented.
 *
 * Run: node scripts/test_customer_related_lists.mjs
 *      node scripts/test_customer_related_lists.mjs path/to/customer.js   (check another copy)
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(HERE, "..");
const APP = path.join(ROOT, "erpnext_enhancements");
const CUSTOMER_JS = path.join(APP, "public", "js", "customer.js");
const SCRIPT = process.argv[2] ? path.resolve(process.argv[2]) : CUSTOMER_JS;
const SOURCE = fs.readFileSync(SCRIPT, "utf8");

let passed = 0;
async function check(label, fn) {
	try {
		await fn();
		passed += 1;
	} catch (e) {
		console.error(`FAIL ${label}`);
		throw e;
	}
}

const settle = async () => {
	for (let i = 0; i < 10; i += 1) await new Promise((r) => setImmediate(r));
};

// ---- the stubbed frappe -----------------------------------------------------------------------

// frappe 16.61 utils.js escape_html (lines 234-247), verbatim in behaviour: `/` is NOT escaped.
function escape_html(txt) {
	if (txt == null) return "";
	const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#x60;", "=": "&#x3D;" };
	return String(txt).replace(/[&<>"'`=]/g, (c) => map[c] || c);
}

// frappe 16.61 utils.js get_form_link, route form only.
const get_form_link = (doctype, name) =>
	`/desk/${encodeURIComponent(doctype.toLowerCase().replace(/ /g, "-"))}/${encodeURIComponent(name)}`;

function make_world({ readable = ["Project", "Opportunity"], reply, can_read } = {}) {
	const handlers = {};
	const calls = [];
	const errors = [];
	const frappe = {
		ui: {
			form: {
				on(doctype, events) {
					(handlers[doctype] = handlers[doctype] || []).push(events);
				},
			},
		},
		model: { can_read: can_read || ((dt) => readable.includes(dt)) },
		utils: { escape_html, get_form_link },
		call(opts) {
			calls.push(opts);
			return reply(opts);
		},
		db: {
			// What the pre-v1.876.5 onload called; answers like the real one so that file reaches
			// its add_child calls (and fails on the dirty form, the bug itself).
			get_list(doctype, args) {
				calls.push({ legacy_get_list: true, args: Object.assign({ doctype }, args) });
				return Promise.resolve(reply({ args: Object.assign({ doctype }, args) })).then((r) => r.message);
			},
		},
		msgprint() {},
		show_alert() {},
		new_doc() {},
		defaults: { get_default: () => null },
	};
	const sandbox = {
		frappe,
		__: (s, args) => (args ? String(s).replace(/\{(\d+)\}/g, (m, i) => args[i]) : s),
		erpnext_enhancements: { render_comments_app() {}, telephony: {} },
		console: { log() {}, warn() {}, error: (...args) => errors.push(args) },
		Promise,
		URLSearchParams,
		encodeURIComponent,
	};
	vm.createContext(sandbox);
	vm.runInContext(SOURCE, sandbox, { filename: SCRIPT });
	return { handlers: handlers.Customer || [], calls, errors, sandbox };
}

function fake_wrapper() {
	return {
		_html: "",
		html(s) {
			this._html = String(s);
			return this;
		},
		empty() {
			this._html = "";
			return this;
		},
	};
}

function fake_button() {
	const b = { removeClass: () => b, addClass: () => b, html: () => b };
	return b;
}

// What a saved account looks like in the browser: the stale rows earlier saves stored in the two
// tables come with it from the server.
function make_frm(world, { name = "Lakeside Parks", is_new = false, with_fields = true } = {}) {
	const doc = {
		doctype: "Customer",
		name,
		customer_name: name,
		custom_projects: [{ doctype: "Accounts Project", name: "r1", project: "PRJ-00001", project_name: "Old pond" }],
		custom_opportunities: [{ doctype: "Accounts Opportunity", name: "r2", opportunity: "CRM-OPP-2025-00001", title: name }],
	};
	if (is_new) doc.__islocal = 1;
	const fields_dict = { connections_tab: {} };
	if (with_fields) {
		fields_dict.custom_projects_html = { $wrapper: fake_wrapper() };
		fields_dict.custom_opportunities_html = { $wrapper: fake_wrapper() };
	}
	const touched = [];
	const buttons = [];
	const frm = {
		doc,
		doctype: "Customer",
		fields_dict,
		// frappe's FormDashboard keeps its wrapper as `parent` (dashboard.js); the Campaigns panel
		// (public/js/email_campaigns/campaign_history.js, v1.932.0) clears and adds its section there.
		dashboard: { hide() {}, parent: { find: () => ({ remove() {} }) }, add_section() {} },
		is_new: () => !!frm.doc.__islocal,
		is_dirty: () => !!frm.doc.__unsaved,
		// These four do to __unsaved what frappe 16.61's do.
		dirty() {
			touched.push("dirty");
			frm.doc.__unsaved = 1;
		},
		add_child(field, values) {
			touched.push(`add_child:${field}`);
			const row = Object.assign({ doctype: "x", name: `new-${field}-${(frm.doc[field] || []).length}` }, values);
			(frm.doc[field] = frm.doc[field] || []).push(row);
			frm.dirty();
			return row;
		},
		clear_table(field) {
			touched.push(`clear_table:${field}`);
			frm.doc[field] = [];
		},
		set_value(field, value) {
			// model.js set_value: nothing happens unless the value changes (`doc[key] !== value`).
			if (typeof field === "object") {
				return Promise.all(Object.entries(field).map(([f, v]) => frm.set_value(f, v)));
			}
			touched.push(`set_value:${field}`);
			if (frm.doc[field] !== value) {
				frm.doc[field] = value;
				frm.dirty();
			}
			return Promise.resolve();
		},
		refresh_field() {},
		set_df_property() {},
		add_custom_button(label, action, group) {
			buttons.push(group ? `${group} > ${label}` : label);
			return fake_button();
		},
		trigger(event) {
			return run(world, frm, event);
		},
		touched,
		buttons,
	};
	return frm;
}

async function run(world, frm, event) {
	for (const events of world.handlers) {
		if (typeof events[event] === "function") await events[event](frm);
	}
}

// A form opening: setup, onload, refresh, onload_post_render, the way frappe 16.61 fires them.
async function open(world, frm) {
	for (const event of ["setup", "onload", "refresh", "onload_post_render"]) await run(world, frm, event);
	await settle();
}

const PROJECTS = [
	{ name: "PRJ-00410", project_name: "Lobby fountain", status: "Open" },
	{ name: "PRJ-00388", project_name: "Plaza <img src=x onerror=alert(1)>", status: "Completed" },
];
const OPPORTUNITIES = [
	{ name: "CRM-OPP-2026-00120", custom_opportunity_name: "Splash pad rebuild", title: "Lakeside Parks", status: "Open" },
	{ name: "CRM-OPP-2025-00007", custom_opportunity_name: null, title: "Lakeside Parks", status: "Lost" },
];

function replies(by_doctype) {
	return (opts) => Promise.resolve({ message: by_doctype[opts.args.doctype] || [] });
}

const html_of = (frm, field) => frm.fields_dict[field].$wrapper._html;
// Objects made inside the vm have its Object.prototype, which deepStrictEqual tells apart.
const plain = (value) => JSON.parse(JSON.stringify(value));

// ---- 1. the document is never touched ----------------------------------------------------------

await check("opening an account with Projects and Opportunities leaves the form clean", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS, Opportunity: OPPORTUNITIES }) });
	assert.ok(world.handlers.length >= 2, "customer.js registers its Customer handlers");
	const frm = make_frm(world);
	const before = JSON.parse(JSON.stringify(frm.doc));
	await open(world, frm);
	assert.equal(frm.doc.__unsaved, undefined, `the form was marked dirty: ${frm.touched.join(", ")}`);
	assert.deepEqual(
		frm.touched.filter((t) => /^(dirty|add_child|clear_table)/.test(t)),
		[],
		"no handler adds or clears rows or calls dirty()"
	);
	assert.deepEqual(plain(frm.doc), before, "the stored rows come back exactly as they were loaded");
	// A save after this sends the same rows back, so it neither writes nor wipes any.
	assert.ok(!world.calls.some((c) => c.legacy_get_list), "the lists settle on frappe.call's promise");
});

await check("the same holds on a second refresh, the one after a save", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS, Opportunity: OPPORTUNITIES }) });
	const frm = make_frm(world);
	await open(world, frm);
	await run(world, frm, "refresh");
	await settle();
	assert.equal(frm.doc.__unsaved, undefined);
});

// ---- 2. what the lists ask for and draw --------------------------------------------------------

await check("each list asks quietly for this account's records only, newest first, one past the limit", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS, Opportunity: OPPORTUNITIES }) });
	await open(world, make_frm(world));
	const by = Object.fromEntries(world.calls.filter((c) => !c.legacy_get_list).map((c) => [c.args.doctype, c]));
	assert.deepEqual(Object.keys(by).sort(), ["Opportunity", "Project"]);
	for (const c of Object.values(by)) {
		assert.equal(c.method, "frappe.desk.reportview.get_list");
		assert.equal(c.type, "GET");
		// A 417 (e.g. "Field not permitted in query") must not put frappe's dialog over the note.
		assert.equal(c.silent, true, "the request is silent");
		assert.equal(c.args.order_by, "creation desc");
		assert.equal(c.args.limit, 21);
	}
	assert.deepEqual(plain(by.Project.args.filters), { customer: "Lakeside Parks" });
	assert.deepEqual(plain(by.Opportunity.args.filters), { opportunity_from: "Customer", party_name: "Lakeside Parks" });
	assert.ok(by.Opportunity.args.fields.includes("custom_opportunity_name"));
});

await check("the lists link every record, escape every value, and name an Opportunity by its deal name", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS, Opportunity: OPPORTUNITIES }) });
	const frm = make_frm(world);
	await open(world, frm);
	const projects = html_of(frm, "custom_projects_html");
	const opps = html_of(frm, "custom_opportunities_html");
	assert.match(projects, />Projects</);
	assert.match(projects, /<a href="\/desk\/project\/PRJ-00410">Lobby fountain<\/a>/);
	assert.match(projects, /PRJ-00410 · Open/);
	assert.ok(!projects.includes("<img"), "a record value is never markup");
	assert.match(projects, /Plaza &lt;img src&#x3D;x onerror&#x3D;alert\(1\)&gt;/);
	assert.match(opps, />Opportunities</);
	assert.match(opps, />Splash pad rebuild<\/a>/);
	// No deal name: the title, as frappe's own link title falls back.
	assert.match(opps, /CRM-OPP-2025-00007">Lakeside Parks<\/a>/);
	assert.ok(!/View all/.test(projects + opps), "no View all under the limit");
});

await check("past 20 records a list shows 20 and a View all link to the filtered list", async () => {
	const many = Array.from({ length: 21 }, (_, i) => ({ name: `PRJ-${String(i).padStart(5, "0")}`, project_name: `Job ${i}` }));
	const world = make_world({ reply: replies({ Project: many, Opportunity: [] }) });
	const frm = make_frm(world, { name: "Lake & Sons" });
	await open(world, frm);
	const projects = html_of(frm, "custom_projects_html");
	assert.equal((projects.match(/<li /g) || []).length, 20);
	assert.ok(!projects.includes("Job 20"));
	assert.match(projects, /href="\/desk\/project\/view\/list\?customer&#x3D;Lake\+%26\+Sons">View all</);
	assert.match(html_of(frm, "custom_opportunities_html"), /No opportunities for this account yet\./);
});

// A bare /desk/<doctype> opens the user's last view of it. On a Kanban board the added filters show
// as unsaved board settings ("Not Saved"), which anyone allowed to edit the board could save onto
// it. Seen on TEST with Opportunity. Both View all links name the List view.
await check("both View all links open the plain List view, never the user's last view", async () => {
	const deals = Array.from({ length: 25 }, (_, i) => ({ name: `CRM-OPP-2026-${String(i).padStart(5, "0")}`, title: `Deal ${i}` }));
	const jobs = Array.from({ length: 21 }, (_, i) => ({ name: `PRJ-${String(i).padStart(5, "0")}`, project_name: `Job ${i}` }));
	const world = make_world({ reply: replies({ Project: jobs, Opportunity: deals }) });
	const frm = make_frm(world, { name: "Lake & Sons" });
	await open(world, frm);
	const hrefs = ["custom_projects_html", "custom_opportunities_html"].map((field) => {
		const match = html_of(frm, field).match(/<a class="small" href="([^"]*)">View all<\/a>/);
		assert.ok(match, `${field} has a View all link`);
		return match[1].replace(/&#x3D;/g, "=").replace(/&amp;/g, "&");
	});
	assert.deepEqual(hrefs, [
		"/desk/project/view/list?customer=Lake+%26+Sons",
		"/desk/opportunity/view/list?opportunity_from=Customer&party_name=Lake+%26+Sons",
	]);
	for (const href of hrefs) {
		assert.ok(!/\/view\/(kanban|report|calendar|gantt|dashboard|image|map)\b/.test(href), href);
	}
});

// ---- 3. loading, failure, permission, a new record, a site before migrate ----------------------

await check("a failed request says so instead of loading forever, and the form stays clean", async () => {
	const world = make_world({ reply: () => Promise.reject(new Error("504")) });
	const frm = make_frm(world);
	await open(world, frm);
	assert.match(html_of(frm, "custom_projects_html"), /could not be loaded/);
	assert.match(html_of(frm, "custom_opportunities_html"), /could not be loaded/);
	assert.equal(frm.doc.__unsaved, undefined);
});

await check("a fault in the lists still leaves the account its Create menu, and says so", async () => {
	const world = make_world({
		reply: replies({}),
		can_read: () => {
			throw new TypeError("boom");
		},
	});
	const frm = make_frm(world);
	await open(world, frm);
	for (const label of ["Contact", "Address", "Lead", "Prospect", "Opportunity", "Project"]) {
		assert.ok(frm.buttons.includes(`Create > ${label}`), `Create > ${label} is still added`);
	}
	assert.match(html_of(frm, "custom_projects_html"), /Projects<\/div>.*could not be loaded/);
	assert.match(html_of(frm, "custom_opportunities_html"), /Opportunities<\/div>.*could not be loaded/);
	assert.ok(world.errors.some((args) => String(args[1]).includes("boom")), "the fault is logged with console.error");
	assert.equal(frm.doc.__unsaved, undefined);
});

await check("a list the user may not read is left empty and never asked for", async () => {
	const world = make_world({ readable: ["Opportunity"], reply: replies({ Opportunity: OPPORTUNITIES }) });
	const frm = make_frm(world);
	await open(world, frm);
	assert.equal(html_of(frm, "custom_projects_html"), "");
	assert.deepEqual(world.calls.map((c) => c.args.doctype), ["Opportunity"]);
});

await check("a new account asks for nothing and shows nothing", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS }) });
	const frm = make_frm(world, { is_new: true });
	frm.fields_dict.custom_projects_html.$wrapper.html("left over");
	await open(world, frm);
	assert.equal(world.calls.length, 0);
	assert.equal(html_of(frm, "custom_projects_html"), "");
});

await check("a site that has not migrated the two fields yet opens without error or request", async () => {
	const world = make_world({ reply: replies({ Project: PROJECTS }) });
	const frm = make_frm(world, { with_fields: false });
	await open(world, frm);
	assert.equal(world.calls.length, 0);
	assert.equal(frm.doc.__unsaved, undefined);
	assert.deepEqual(world.errors, []);
});

await check("a reply that lands after a move to another account is dropped", async () => {
	const pending = [];
	const world = make_world({
		reply: (opts) => new Promise((resolve) => pending.push({ opts, resolve })),
	});
	const frm = make_frm(world, { name: "First Account" });
	await open(world, frm);
	assert.match(html_of(frm, "custom_projects_html"), /Loading/);
	// The same form moves to another record, as frappe does within one DocType.
	frm.doc = Object.assign({}, frm.doc, { name: "Second Account", customer_name: "Second Account" });
	await run(world, frm, "refresh");
	await settle();
	const reply_for = (customer, doctype, rows) =>
		pending
			.filter((p) => p.opts.args.doctype === doctype && Object.values(p.opts.args.filters).includes(customer))
			.forEach((p) => p.resolve({ message: rows }));
	reply_for("Second Account", "Project", [{ name: "PRJ-00200", project_name: "Second job" }]);
	await settle();
	reply_for("First Account", "Project", [{ name: "PRJ-00100", project_name: "First job" }]);
	await settle();
	const projects = html_of(frm, "custom_projects_html");
	assert.match(projects, /Second job/);
	assert.ok(!projects.includes("First job"), "the first account's late reply never draws");
	// Its Opportunities have not answered yet: still loading, not the first account's list.
	assert.match(html_of(frm, "custom_opportunities_html"), /Loading/);
});

// ---- 4. every Customer form script, joined as frappe joins them --------------------------------

// The doctype_js files hooks.py lists for Customer, in order. vue.global.js is left out: it is the
// vendored Vue build, which only defines window.Vue and registers no form handler.
function customer_doctype_js() {
	const hooks = fs.readFileSync(path.join(APP, "hooks.py"), "utf8");
	const block = hooks.match(/\n\t"Customer": \[([\s\S]*?)\n\t\],/);
	assert.ok(block, 'hooks.py has a doctype_js "Customer" list');
	const files = [...block[1].matchAll(/^\t\t"([^"]+\.js)",/gm)].map((m) => m[1]);
	assert.ok(files.includes("public/js/customer.js"), "customer.js is in the list");
	return files.filter((f) => !f.endsWith("vue.global.js"));
}

// A stand-in for anything the other scripts reach for that this test does not model: callable,
// constructible, indexable, empty when iterated or printed, and never a thenable (so `await` on it
// returns at once and `.then` on it throws, inside the handler that asked).
function anything(label = "stub") {
	const fn = function () {};
	return new Proxy(fn, {
		get(target, prop) {
			if (prop === Symbol.toPrimitive) return () => "";
			if (prop === Symbol.iterator) return function* () {};
			if (prop === "then" || typeof prop === "symbol") return undefined;
			if (prop === "length") return 0;
			if (prop === "toString" || prop === "valueOf") return () => "";
			return anything(`${label}.${prop}`);
		},
		apply: () => anything(`${label}()`),
		construct: () => anything(`new ${label}`),
	});
}

// A real object whose missing members are `anything`, except names starting with "_" (frappe's own
// flags, such as frm.__ee_utc_events_bound, read as unset).
function permissive(target, label) {
	return new Proxy(target, {
		get(t, prop) {
			if (prop in t) return t[prop];
			if (typeof prop === "symbol" || prop === "then" || String(prop).startsWith("_")) return undefined;
			return anything(`${label}.${String(prop)}`);
		},
	});
}

async function open_with_every_customer_script(customer_js_source) {
	const files = customer_doctype_js();
	const handlers = [];
	const threw = [];
	let current = null;
	const rows = { Project: PROJECTS, Opportunity: OPPORTUNITIES };
	const frappe = permissive(
		{
			ui: permissive(
				{
					form: permissive(
						{
							on(doctype, events) {
								if (doctype === "Customer") handlers.push({ file: current, events });
							},
						},
						"frappe.ui.form"
					),
				},
				"frappe.ui"
			),
			model: permissive({ can_read: () => true }, "frappe.model"),
			utils: permissive({ escape_html, get_form_link }, "frappe.utils"),
			call(opts) {
				const doctype = opts && opts.args && opts.args.doctype;
				const reply = Promise.resolve({ message: doctype in rows ? rows[doctype] : anything("message") });
				if (opts && typeof opts.callback === "function") reply.then(opts.callback).catch(() => {});
				return reply;
			},
			provide(dotted) {
				let obj = sandbox;
				for (const part of dotted.split(".")) {
					if (!Object.prototype.hasOwnProperty.call(obj, part) && !(obj[part] && obj[part].__ee_real)) {
						obj[part] = permissive({ __ee_real: true }, part);
					}
					obj = obj[part];
				}
				return obj;
			},
		},
		"frappe"
	);
	const sandbox = {
		frappe,
		__: (s) => s,
		console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
		window: permissive({}, "window"),
		document: anything("document"),
		$: anything("$"),
		jQuery: anything("jQuery"),
		Vue: anything("Vue"),
		locals: {},
		setTimeout: () => 0,
		clearTimeout() {},
		setInterval: () => 0,
		clearInterval() {},
		requestAnimationFrame: () => 0,
		Promise,
		URLSearchParams,
		encodeURIComponent,
		__ee_test_file(file) {
			current = file;
		},
	};
	sandbox.erpnext_enhancements = permissive({ __ee_real: true }, "erpnext_enhancements");
	vm.createContext(sandbox);

	// meta.py _add_code: each file after a comment naming it, then one sourceURL; the marker call
	// is this test's own, so a handler can be traced to its file.
	const joined = files
		.map((f) => {
			const source = f === "public/js/customer.js" ? customer_js_source : fs.readFileSync(path.join(APP, f), "utf8");
			return `\n\n/* Adding ${f} */\n\n__ee_test_file(${JSON.stringify(f)});\n${source}`;
		})
		.join("");
	// script_manager.js: `new Function(client_script)()`, one function scope for all of them.
	vm.runInContext(`(function () {${joined}\n\n//# sourceURL=customer__js\n})();`, sandbox, {
		filename: "customer__js",
	});

	const world = { handlers: [] };
	const base = make_frm(world);
	const frm = new Proxy(base, {
		get(t, prop) {
			if (prop in t) return t[prop];
			if (typeof prop === "symbol" || prop === "then" || String(prop).startsWith("_")) return undefined;
			return anything(`frm.${String(prop)}`);
		},
	});
	base.fields_dict = permissive(base.fields_dict, "frm.fields_dict");
	sandbox.cur_frm = frm;
	for (const event of ["setup", "onload", "refresh", "onload_post_render"]) {
		for (const { file, events } of handlers) {
			if (typeof events[event] !== "function") continue;
			try {
				await events[event](frm);
			} catch (e) {
				threw.push(`${file} ${event}: ${e && e.message}`);
			}
		}
	}
	await settle();
	return { files, handlers, threw, frm: base };
}

await check("every Customer form script, joined as frappe joins them, opens the form clean", async () => {
	const { files, handlers, threw, frm } = await open_with_every_customer_script(SOURCE);
	const registered = new Set(handlers.map((h) => h.file));
	for (const f of files.filter((f) => !f.endsWith("comments.js"))) {
		// comments.js only provides render_comments_app; every other file registers on Customer.
		assert.ok(registered.has(f), `${f} registers a Customer handler`);
	}
	assert.equal(frm.doc.__unsaved, undefined, `the form was marked dirty: ${frm.touched.join(", ")}`);
	assert.deepEqual(
		frm.touched.filter((t) => /^(dirty|add_child|clear_table)/.test(t)),
		[],
		"no Customer script adds or clears rows or calls dirty() as the form opens"
	);
	// customer.js's own handlers must run to the end over this stub too.
	assert.deepEqual(
		threw.filter((t) => t.startsWith("public/js/customer.js")),
		[],
		"customer.js's handlers run without throwing"
	);
	assert.match(frm.fields_dict.custom_projects_html.$wrapper._html, /Lobby fountain/);
	// A handler stopped early by this stub's limits is coverage lost, not a failure: say so.
	console.log(
		`  joined Customer scripts: ${handlers.length} handler sets from ${registered.size} files` +
			(threw.length ? `; stopped early (stub limits): ${threw.join("; ")}` : "; none stopped early")
	);
});

// ---- 5. the fixtures ---------------------------------------------------------------------------

await check("the fixtures add two shown HTML fields and hide, never delete, the two tables", async () => {
	const fields = JSON.parse(fs.readFileSync(path.join(APP, "fixtures", "custom_field.json"), "utf8"));
	const by = Object.fromEntries(fields.filter((f) => f.dt === "Customer").map((f) => [f.fieldname, f]));
	for (const [table, html] of [
		["custom_projects", "custom_projects_html"],
		["custom_opportunities", "custom_opportunities_html"],
	]) {
		assert.ok(by[table], `${table} stays in the fixtures (custom fields are hidden, never deleted)`);
		assert.equal(by[table].fieldtype, "Table MultiSelect");
		assert.equal(by[table].hidden, 1, `${table} is hidden`);
		assert.ok(by[html], `${html} exists`);
		assert.equal(by[html].fieldtype, "HTML");
		assert.equal(by[html].hidden, 0, `${html} shows`);
		assert.equal(by[html].insert_after, table);
	}
	const setters = JSON.parse(fs.readFileSync(path.join(APP, "fixtures", "property_setter.json"), "utf8"));
	const order = JSON.parse(setters.find((s) => s.name === "Customer-main-field_order").value);
	assert.equal(order[order.indexOf("custom_projects") + 1], "custom_projects_html");
	assert.equal(order[order.indexOf("custom_opportunities") + 1], "custom_opportunities_html");
});

console.log(`customer related lists: ${passed} checks passed`);
