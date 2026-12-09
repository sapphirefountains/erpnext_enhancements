#!/usr/bin/env node
/**
 * The AI Pending Action form's plain-words card and Open buttons, executed rather than grepped
 * (v1.895.0).
 *
 * What it holds:
 *
 * - the form asks pending_action_view.get_card_view for the card with a GET, and puts the HTML
 *   the server built into the card field's wrapper directly, never through set_value or
 *   df.options, which the HTML control runs through frappe.render, a template engine;
 * - an answer that lands after a newer refresh, or for another record, is dropped;
 * - a failed request (any outcome of the returned promise, a timeout included) says the card
 *   could not load and opens the Details section, and never leaves "Loading..." behind;
 * - one record made or changed gets a primary "Open ..." toolbar button, its label escaped,
 *   routed from the DocType and name; several get none (the card lists them);
 * - Confirm & Execute, Cancel Action and Show Hidden Values are drawn exactly as before, and
 *   the confirm question escapes the headline it now prefers;
 * - the list's row button opens an executed record, and never a delete, a batch or a card that
 *   has not run; its tooltip is escaped, quotes included;
 * - the list opens on the session user's own cards, and only someone who can read every card
 *   gets the "Show everyone's" / "Show only mine" button, which toggles that one filter.
 *
 * Frappe runs a doctype's form and list scripts inside `new Function(source)()`. This does the
 * same, with a stub `frappe` and `__`.
 *
 * Run: node scripts/test_ai_pending_action_form.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DOCTYPE_DIR = path.join(HERE, "..", "erpnext_enhancements", "ai_governance", "doctype", "ai_pending_action");
const FORM_JS = path.join(DOCTYPE_DIR, "ai_pending_action.js");
const LIST_JS = path.join(DOCTYPE_DIR, "ai_pending_action_list.js");
const METHOD = "erpnext_enhancements.assistant_tools.pending_action_view.get_card_view";
const EVIL = `<img src=x onerror="alert('pwned')">`;

const tests = [];
function test(name, fn) {
	tests.push([name, fn]);
}

function escape_html(value) {
	return String(value)
		.replace(/&/g, "&amp;")
		.replace(/</g, "&lt;")
		.replace(/>/g, "&gt;")
		.replace(/"/g, "&quot;")
		.replace(/'/g, "&#39;");
}

function translate(text, args) {
	let out = String(text);
	(args || []).forEach((arg, i) => {
		out = out.split(`{${i}}`).join(String(arg));
	});
	return out;
}

// A deferred the test settles by hand, standing in for the jqXHR frappe.call returns.
function deferred() {
	let resolve, reject;
	const promise = new Promise((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

function make_env() {
	const env = { calls: [], routes: [], confirms: [], handlers: null, settings: {} };
	env.frappe = {
		session: { user: "pm@example.com" },
		user_roles: [],
		utils: { escape_html },
		call(opts) {
			const d = deferred();
			env.calls.push({ opts, d });
			return d.promise;
		},
		set_route(route) {
			env.routes.push(route);
		},
		confirm(message, yes) {
			env.confirms.push({ message, yes });
		},
		show_alert() {},
		msgprint() {},
		ui: {
			form: {
				on(doctype, handlers) {
					assert.equal(doctype, "AI Pending Action");
					env.handlers = handlers;
				},
			},
		},
		listview_settings: env.settings,
	};
	return env;
}

function load(file, env) {
	const source = fs.readFileSync(file, "utf8");
	return new Function("frappe", "__", `${source}`)(env.frappe, translate);
}

function load_list_helpers(env) {
	const source = fs.readFileSync(LIST_JS, "utf8");
	const names = "open_route, open_description, can_read_all, shows_only_mine, mine_filter, update_whose_button";
	return new Function("frappe", "__", "$", "document", `${source}\n;return { ${names} };`)(
		env.frappe,
		translate,
		() => ({}),
		{ body: { contains: () => true } }
	);
}

// A wrapper that records what was put into it.
function wrapper() {
	return {
		content: "",
		html(value) {
			this.content = value;
			return this;
		},
	};
}

function make_frm(doc, extra = {}) {
	const section = { collapsed: true, collapse(hide) { this.collapsed = hide; } };
	const card = { $wrapper: wrapper(), set_value() { throw new Error("set_value must not be used"); }, df: {} };
	const frm = {
		doc: Object.assign({ name: "AI-PA-2026-00001", status: "Executed", summary: "s", tool_name: "create_document", risk: "Low" }, doc),
		buttons: [],
		reloads: 0,
		fields_dict: { card_view: card, details_section: section },
		is_new: () => false,
		add_custom_button(label, action, group) {
			const button = { label, action, group, classes: [] };
			button.addClass = (c) => {
				button.classes.push(c);
				return button;
			};
			this.buttons.push(button);
			return button;
		},
		reload_doc() {
			this.reloads += 1;
		},
	};
	return Object.assign(frm, extra);
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

function view_with_links(links, extra = {}) {
	return Object.assign(
		{
			headline: "Create a Task “Fix pump”",
			html: '<div class="ee-apa-view">card</div>',
			outcome: { links },
		},
		extra
	);
}

const ONE_LINK = [{ doctype: "Task", name: "TASK-1", label: "Open Task TASK-1", route: ["Form", "Task", "TASK-1"] }];

// ------------------------------------------------------------------ the card

test("asks for the card with a GET by its dotted path, and only for a saved card", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	assert.equal(env.calls.length, 1);
	const { opts } = env.calls[0];
	assert.equal(opts.method, METHOD);
	assert.equal(opts.type, "GET");
	assert.deepEqual(opts.args, { name: "AI-PA-2026-00001" });

	const fresh = make_frm({});
	fresh.is_new = () => true;
	env.handlers.refresh(fresh);
	assert.equal(env.calls.length, 1, "a new, unsaved card asks for nothing");
});

test("puts the server's HTML into the wrapper as it came, never through set_value", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	assert.match(frm.fields_dict.card_view.$wrapper.content, /Loading/);
	const html = '<div class="ee-apa-view">{{ frappe.boot }} &lt;b&gt;</div>';
	env.calls[0].d.resolve({ message: view_with_links([], { html }) });
	await flush();
	assert.equal(frm.fields_dict.card_view.$wrapper.content, html);
	assert.equal(frm.fields_dict.card_view.df.options, undefined, "df.options is rendered as a template");
	const source = fs.readFileSync(FORM_JS, "utf8");
	assert.doesNotMatch(source, /card_view[^;]*\.set_value\(/);
	assert.doesNotMatch(source, /df\.options\s*=/);
});

test("one record: a primary Open button with an escaped label, routed from DocType and name", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	const evil = [{ doctype: "Task", name: EVIL, label: `Open Task ${EVIL}`, route: ["Form", "Task", EVIL] }];
	env.calls[0].d.resolve({ message: view_with_links(evil) });
	await flush();
	assert.equal(frm.buttons.length, 1);
	const [button] = frm.buttons;
	assert.ok(button.classes.includes("btn-primary"));
	assert.ok(!button.label.includes("<img"), button.label);
	assert.ok(button.label.includes("&lt;img"), button.label);
	button.action();
	assert.deepEqual(env.routes, [["Form", "Task", EVIL]]);
});

test("several records, or none: no toolbar button (the card lists them)", async () => {
	for (const links of [[], [...ONE_LINK, { doctype: "Task", name: "TASK-2", label: "Open Task TASK-2", route: ["Form", "Task", "TASK-2"] }]]) {
		const env = make_env();
		load(FORM_JS, env);
		const frm = make_frm({});
		env.handlers.refresh(frm);
		env.calls[0].d.resolve({ message: view_with_links(links) });
		await flush();
		assert.equal(frm.buttons.length, 0, `links: ${links.length}`);
	}
});

test("a link without a three-part route draws no button", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	env.calls[0].d.resolve({ message: view_with_links([{ label: "Open", route: "/desk/task/TASK-1" }]) });
	await flush();
	assert.equal(frm.buttons.length, 0);
});

test("an answer that lands after a newer refresh is dropped", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	env.handlers.refresh(frm);
	env.calls[1].d.resolve({ message: view_with_links([], { html: "<p>new</p>" }) });
	await flush();
	env.calls[0].d.resolve({ message: view_with_links(ONE_LINK, { html: "<p>old</p>" }) });
	await flush();
	assert.equal(frm.fields_dict.card_view.$wrapper.content, "<p>new</p>");
	assert.equal(frm.buttons.length, 0);
});

test("an answer for a record the form has moved off is dropped", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	frm.doc.name = "AI-PA-2026-00002";
	env.calls[0].d.resolve({ message: view_with_links(ONE_LINK, { html: "<p>other</p>" }) });
	await flush();
	assert.equal(frm.buttons.length, 0);
	assert.notEqual(frm.fields_dict.card_view.$wrapper.content, "<p>other</p>");
});

test("a failed request says so and opens Details, whatever the failure", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({});
	env.handlers.refresh(frm);
	env.calls[0].d.reject({ status: 504 });
	await flush();
	assert.match(frm.fields_dict.card_view.$wrapper.content, /could not be loaded/);
	assert.equal(frm.fields_dict.details_section.collapsed, false);
	assert.equal(frm.buttons.length, 0);
});

test("a form without the card field (a tab older than the deploy) still works", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({ status: "Pending", requested_by: "pm@example.com" });
	frm.fields_dict = {};
	env.handlers.refresh(frm);
	assert.equal(env.calls.length, 0);
	assert.deepEqual(
		frm.buttons.map((b) => b.label),
		["Confirm & Execute", "Cancel Action"]
	);
});

// ------------------------------------------------------------------ the decision buttons

test("a Pending card still gets exactly the buttons it had, for the same people", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const mine = make_frm({ status: "Pending", requested_by: "pm@example.com", sealed_arguments: "*****" });
	env.handlers.refresh(mine);
	assert.deepEqual(
		mine.buttons.map((b) => [b.label, b.group || null]),
		[
			["Show Hidden Values", "View"],
			["Confirm & Execute", null],
			["Cancel Action", null],
		]
	);
	assert.ok(mine.buttons[1].classes.includes("btn-primary"));

	const theirs = make_frm({ status: "Pending", requested_by: "someone@example.com" });
	env.handlers.refresh(theirs);
	assert.equal(theirs.buttons.length, 0, "someone else's card gets no decision buttons");
});

test("Confirm still calls confirm_action, and its question escapes the card's headline", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({ status: "Pending", requested_by: "pm@example.com", summary: "plain summary" });
	env.handlers.refresh(frm);
	env.calls[0].d.resolve({ message: view_with_links([], { headline: `Create a Task “${EVIL}”` }) });
	await flush();
	frm.buttons.find((b) => b.label === "Confirm & Execute").action();
	const [{ message, yes }] = env.confirms;
	assert.ok(!message.includes("<img"), message);
	assert.ok(message.includes("&lt;img"), message);
	yes();
	const last = env.calls[env.calls.length - 1].opts;
	assert.equal(last.method, "erpnext_enhancements.assistant_tools.gating_api.confirm_action");
	assert.deepEqual(last.args, { name: "AI-PA-2026-00001" });
	assert.equal(last.type, undefined, "confirm stays a POST");
});

test("before the card loads, the confirm question falls back to the stored summary", async () => {
	const env = make_env();
	load(FORM_JS, env);
	const frm = make_frm({ status: "Pending", requested_by: "pm@example.com", summary: `x ${EVIL}` });
	env.handlers.refresh(frm);
	frm.buttons.find((b) => b.label === "Confirm & Execute").action();
	assert.ok(env.confirms[0].message.includes("x &lt;img"), env.confirms[0].message);
});

// ------------------------------------------------------------------ the list's row button

test("the list's Open button: executed records only, never a create, a delete, a batch or an unrun card", () => {
	const env = make_env();
	const h = load_list_helpers(env);
	const done = { status: "Executed", tool_name: "update_document", target_doctype: "Task", target_name: "TASK-1" };
	assert.deepEqual(h.open_route(done), ["Form", "Task", "TASK-1"]);
	assert.equal(h.open_route({ ...done, status: "Pending" }), null);
	assert.equal(h.open_route({ ...done, status: "Failed" }), null);
	assert.equal(h.open_route({ ...done, tool_name: "delete_document" }), null);
	// A create's target_name can be a stray `name` argument FAC ignored; its form opens the result.
	assert.equal(h.open_route({ ...done, tool_name: "create_document" }), null);
	assert.equal(h.open_route({ ...done, target_name: "" }), null, "a batch names no single record");
	assert.equal(h.open_route({ ...done, target_doctype: null }), null);
	assert.equal(h.open_route(null), null);
});

test("the list's Open button escapes its tooltip, quotes included, and routes on click", () => {
	const env = make_env();
	load(LIST_JS, env);
	const h = load_list_helpers(env);
	const doc = { status: "Executed", tool_name: "update_document", target_doctype: "Task", target_name: `"><svg onload=alert(1)>` };
	const tip = h.open_description(doc);
	assert.ok(!tip.includes('"'), tip);
	assert.ok(!tip.includes("<svg"), tip);
	const button = env.settings["AI Pending Action"].button;
	assert.equal(button.show(doc), true);
	assert.equal(button.show({ ...doc, status: "Pending" }), false);
	assert.ok(!button.get_label(doc).includes("<"));
	button.action(doc);
	assert.deepEqual(env.routes, [["Form", "Task", doc.target_name]]);
	const fields = env.settings["AI Pending Action"].add_fields;
	for (const field of ["target_doctype", "target_name", "status", "tool_name"]) {
		assert.ok(fields.includes(field), field);
	}
});

// ------------------------------------------------------------------ whose cards the list shows

function fake_whose_listview(filters) {
	const listview = {
		doctype: "AI Pending Action",
		added_buttons: [],
		filter_area: {
			current: filters,
			get() {
				return this.current;
			},
			remove(fieldname) {
				this.current = this.current.filter((f) => f[1] !== fieldname);
				return Promise.resolve();
			},
			add(more) {
				this.current = this.current.concat(more);
				return Promise.resolve();
			},
		},
		page: {
			menu: null,
			add_inner_button(label, action) {
				const button = {
					label,
					action,
					shown: "",
					0: {},
					text(value) {
						this.shown = value;
						return this;
					},
				};
				listview.added_buttons.push(button);
				return button;
			},
		},
	};
	return listview;
}

test("the list opens on the session user's own cards", () => {
	const env = make_env();
	load(LIST_JS, env);
	assert.deepEqual(env.settings["AI Pending Action"].filters, [["requested_by", "=", "pm@example.com"]]);
});

test("only System Managers and AI Auditors get the toggle", () => {
	const env = make_env();
	const h = load_list_helpers(env);
	assert.equal(h.can_read_all(["System Manager"]), true);
	assert.equal(h.can_read_all(["AI Auditor", "Employee"]), true);
	assert.equal(h.can_read_all(["Employee", "Projects User"]), false);
	assert.equal(h.can_read_all(null), false);

	env.frappe.user_roles = ["Employee"];
	const listview = fake_whose_listview([]);
	h.update_whose_button(listview);
	assert.equal(listview.added_buttons.length, 0);
});

test("the toggle flips only the requested_by filter, and its text follows", async () => {
	const env = make_env();
	env.frappe.user_roles = ["System Manager"];
	const h = load_list_helpers(env);
	const mine = h.mine_filter("AI Pending Action", "pm@example.com");
	assert.deepEqual(mine, ["AI Pending Action", "requested_by", "=", "pm@example.com"]);
	assert.equal(h.shows_only_mine([mine], "pm@example.com"), true);
	assert.equal(
		h.shows_only_mine([["AI Pending Action", "requested_by", "=", "other@example.com"]], "pm@example.com"),
		false
	);

	const status = ["AI Pending Action", "status", "=", "Pending"];
	const listview = fake_whose_listview([mine, status]);
	h.update_whose_button(listview);
	assert.equal(listview.added_buttons.length, 1);
	const [button] = listview.added_buttons;
	assert.equal(button.shown, "Show everyone's");

	await button.action();
	assert.deepEqual(listview.filter_area.current, [status], "only the one filter goes");
	assert.equal(button.shown, "Show only mine");

	await button.action();
	assert.equal(h.shows_only_mine(listview.filter_area.current, "pm@example.com"), true);
	assert.equal(button.shown, "Show everyone's");
	assert.equal(listview.added_buttons.length, 1, "the button is made once");
});

// ------------------------------------------------------------------ run

let failed = 0;
for (const [name, fn] of tests) {
	try {
		await fn();
		console.log(`ok - ${name}`);
	} catch (error) {
		failed += 1;
		console.log(`not ok - ${name}`);
		console.log(error && error.stack ? error.stack : error);
	}
}
console.log(`\n${tests.length - failed}/${tests.length} passed`);
if (failed) process.exit(1);
