#!/usr/bin/env node
/**
 * v1.889.0: the Quotes overview, drawn (Opportunity and Project section, Estimate dialog).
 *
 *   1. public/js/estimating/quotes_overview_view.js, the pure drawing: every row's cells, the estimate
 *      groups, amounts hidden, an accepted row marked, "worked out, not recorded" said, and everything the
 *      server sends escaped (a recipient, a lost reason and a name are page text, never markup).
 *   2. public/js/quotes_overview.bundle.js, the Desk half, over a stub frappe and DOM: it draws into the
 *      HTML field's wrapper, never writes to the record (the doc is a recording proxy: a write marks a
 *      form "Not Saved" and blocks ERPNext's Create menu, v1.876.5), drops a reply that is no longer the
 *      newest, collapses an empty section and opens a full one, hides the section from a viewer who may
 *      not read Quotations, and says "reload" when the stylesheet did not load.
 *   3. The three form scripts: each REQUIRED_QUOTES_LEVEL equals the bundle's VERSION (a tab open across
 *      a deploy can pair a new form script with an old bundle, CLAUDE.md), each binds the right DocType,
 *      and none of them writes to the record.
 *   4. The stylesheet: --sf-* tokens only, no literal colour, no shadow, the sentinel the bundle probes.
 *
 * Run: node scripts/test_quotes_overview.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "..", "erpnext_enhancements");
const read = (rel) => fs.readFileSync(path.join(APP, rel), "utf8");
const url = (rel) => pathToFileURL(path.join(APP, rel)).href;

let passed = 0;
async function test(name, fn) {
	try {
		await fn();
		passed += 1;
	} catch (e) {
		console.error(`FAIL: ${name}`);
		throw e;
	}
}

// ------------------------------------------------------------------------------------------- stubs

let probe_ok = true;
const calls = [];
let pending = [];
const writes = [];

globalThis.window = globalThis;
globalThis.__ = (text, args) => String(text).replace(/\{(\d+)\}/g, (m, i) => (args && args[i] != null ? args[i] : m));
globalThis.document = {
	createElement: () => ({ style: {}, remove() {} }),
	body: { appendChild() {} },
};
globalThis.getComputedStyle = () => ({ getPropertyValue: () => (probe_ok ? " 1" : "") });
globalThis.frappe = {
	model: { can_read: () => frappe.__can_read !== false },
	utils: {
		get_form_link: (dt, name) => `/app/${dt.toLowerCase()}/${encodeURIComponent(name)}`,
		escape_html: (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"),
	},
	datetime: { str_to_user: (v) => `user:${v}` },
	call: (opts) => {
		calls.push(opts);
		return new Promise((resolve, reject) => pending.push({ opts, resolve, reject }));
	},
};
globalThis.format_currency = (v, c) => `${c || ""} ${Number(v).toFixed(2)}`;

const view = await import(url("public/js/estimating/quotes_overview_view.js"));
const bundle_module = await import(url("public/js/quotes_overview.bundle.js"));
const bundle = globalThis.sf_quotes_overview;

const h = {
	link: (dt, name) => `<a href="/app/${dt.toLowerCase()}/${name}">${name}</a>`,
	date: (v) => `d:${v}`,
	when: (v) => `w:${v}`,
	money: (v, c) => `${c} ${Number(v).toFixed(2)}`,
};

function row(name, extra = {}) {
	return Object.assign(
		{
			name,
			status: { key: "open", label: "Open", tone: "neutral", detail: "" },
			docstatus: 1,
			grand_total: 1500,
			currency: "USD",
			valid_till: "2027-01-01",
			customer_name: "Test Customer",
			estimate: { name: "EST-1", revision: 2, status: "Issued", can_open: true },
			issued_by: "Sam Estimator",
			issued_on: "2026-12-01 09:00:00",
			sent: { state: "sent", label: "Emailed", last_on: "2026-12-02 10:00:00", to: ["buyer@example.test"], count: 1, entries: [] },
			response: { state: "none", kind: "", label: "No answer on record", on: null, by: null, note: "", recorded: false },
			flags: [],
		},
		extra
	);
}

function payload(rows, extra = {}) {
	const groups = [];
	for (const r of rows) {
		const key = r.estimate ? r.estimate.name : null;
		let g = groups.find((x) => x.estimate === key);
		if (!g) {
			g = { estimate: key, revision: r.estimate ? r.estimate.revision : null, estimate_status: r.estimate ? r.estimate.status : null, can_open: !!(r.estimate && r.estimate.can_open), rows: [] };
			groups.push(g);
		}
		g.rows.push(r);
	}
	return Object.assign({ rows, groups, show_amounts: true, truncated: false, max: 100, summary: { total: rows.length, emailed: 1, accepted: [], rejected: [], warnings: [] } }, extra);
}

// ------------------------------------------------------------------------------------- the drawing

await test("a row shows number, status, total, validity, issuer, sent and answer", () => {
	const html = view.render(payload([row("QTN-1")]), h);
	for (const text of ["QTN-1", "Open", "USD 1500.00", "d:2027-01-01", "Sam Estimator", "w:2026-12-01 09:00:00", "Emailed", "buyer@example.test", "No answer on record"]) {
		assert.ok(html.includes(text), `missing ${text}`);
	}
	assert.ok(html.includes("Estimate <a"), "the estimate group links to the estimate");
	assert.ok(html.includes("revision 2"));
});

await test("an estimate the viewer cannot open is a name, not a link", () => {
	const r = row("QTN-1", { estimate: { name: "EST-9", revision: 1, status: "Issued", can_open: false } });
	const html = view.render(payload([r]), h);
	assert.ok(html.includes("EST-9") && !html.includes('href="/app/estimate/EST-9"'));
});

await test("amounts hidden: a dash and a note, never a number", () => {
	const html = view.render(payload([row("QTN-1", { grand_total: null })], { show_amounts: false }), h);
	assert.ok(!html.includes("1500") && html.includes("—") && html.includes("Amounts are hidden"));
});

await test("an accepted, submitted row is marked; a draft or canceled one is muted", () => {
	const accepted = row("QTN-1", { response: { state: "accepted", kind: "sales_order", label: "Ordered", on: "2026-12-05", by: null, note: "Sales Order SO-1", recorded: true } });
	const draft = row("QTN-2", { docstatus: 0, status: { key: "draft", label: "Draft", tone: "neutral", detail: "" } });
	const html = view.render(payload([accepted, draft]), h);
	assert.match(html, /sf-qo-row sf-qo-row--accepted" data-quotation="QTN-1"/);
	assert.match(html, /sf-qo-row sf-qo-row--muted" data-quotation="QTN-2"/);
	assert.ok(html.includes("sf-chip--good"));
});

await test("an answer worked out rather than recorded says so", () => {
	const r = row("QTN-1", { response: { state: "accepted", kind: "contract_schedule", label: "Contract schedule built from it", on: null, by: null, note: "SOV-1", recorded: false } });
	assert.ok(view.render(payload([r]), h).includes("not recorded by anyone"));
	const rec = row("QTN-1", { response: { state: "accepted", kind: "customer", label: "Accepted by the customer", on: null, by: "Pat Buyer", note: "", recorded: true } });
	assert.ok(!view.render(payload([rec]), h).includes("not recorded by anyone"));
});

await test("a failed email is a danger chip; more than three recipients are folded", () => {
	const r = row("QTN-1", { sent: { state: "failed", label: "Email failed", last_on: "2026-12-02 10:00:00", to: ["a@x.test", "b@x.test", "c@x.test", "d@x.test", "e@x.test"], count: 2, entries: [] } });
	const html = view.render(payload([r]), h);
	assert.ok(html.includes("sf-chip--danger") && html.includes("+2 more") && html.includes("2 emails in all"));
	assert.ok(html.includes('title="a@x.test, b@x.test, c@x.test, d@x.test, e@x.test"'));
});

await test("everything the server sent is escaped", () => {
	const evil = '<img src=x onerror="alert(1)">';
	const r = row("QTN-1", {
		customer_name: evil,
		issued_by: evil,
		flags: [evil],
		status: { key: "lost", label: "Lost", tone: "danger", detail: evil },
		sent: { state: "sent", label: "Emailed", last_on: null, to: [evil], count: 1, entries: [], note: evil },
		response: { state: "rejected", kind: "lost", label: "Marked lost", on: null, by: evil, note: evil, recorded: true },
	});
	const html = view.render(payload([r], { summary: { total: 1, emailed: 1, accepted: [evil], rejected: [evil], warnings: [evil] } }), h);
	assert.ok(!html.includes("<img"), "markup escaped");
	assert.ok(html.includes("&lt;img"));
});

await test("no quotations, and a failure, are plain sentences", () => {
	assert.ok(view.render(payload([]), h).includes("No quotations yet."));
	assert.ok(view.failed_html().includes("could not be loaded"));
});

await test("quotations with no estimate sit in a group of their own", () => {
	const html = view.render(payload([row("QTN-1"), row("QTN-2", { estimate: null })]), h);
	assert.ok(html.includes("Not from an estimate"));
});

await test("two accepted quotations: the warning is on the page", () => {
	const html = view.render(payload([row("QTN-1")], { summary: { total: 2, emailed: 2, accepted: ["QTN-1", "QTN-2"], rejected: [], warnings: ["2 quotations show as accepted (QTN-1, QTN-2). Check which one the customer agreed to."] } }), h);
	assert.ok(html.includes("sf-qo-warn") && html.includes("Accepted: QTN-1, QTN-2"));
});

// ------------------------------------------------------------------------------------- the Desk half

function make_form(doctype = "Opportunity", name = "OPP-1", is_new = false) {
	writes.length = 0;
	const doc = new Proxy(
		{ name, doctype },
		{
			set(t, k, v) {
				writes.push(`set ${String(k)}`);
				t[k] = v;
				return true;
			},
			defineProperty(t, k, d) {
				writes.push(`define ${String(k)}`);
				return Reflect.defineProperty(t, k, d);
			},
			deleteProperty(t, k) {
				writes.push(`delete ${String(k)}`);
				return delete t[k];
			},
		}
	);
	const wrapper = { html_: "", html(v) { this.html_ = v; return this; }, empty() { this.html_ = ""; return this; } };
	const section = { collapsed: null, collapse(hide) { this.collapsed = hide; } };
	const frm = {
		doctype,
		doc,
		is_new: () => is_new,
		fields_dict: { custom_quotes_html: { $wrapper: wrapper }, custom_quotes_section: section },
		shown: null,
		toggle_display(field, show) { this.shown = show; },
		set_value() { writes.push("set_value"); },
		dirty() { writes.push("dirty"); },
		add_child() { writes.push("add_child"); },
		clear_table() { writes.push("clear_table"); },
	};
	return { frm, wrapper, section };
}

const tick = () => new Promise((r) => setTimeout(r, 0));

await test("mount fetches the right method, draws, opens the section and never writes", async () => {
	pending = [];
	const { frm, wrapper, section } = make_form("Opportunity", "OPP-1");
	assert.equal(bundle.mount(frm, "custom_quotes_html", "custom_quotes_section"), true);
	assert.equal(pending.length, 1);
	assert.equal(pending[0].opts.method, "erpnext_enhancements.estimating.quotes_overview.for_opportunity");
	assert.equal(pending[0].opts.type, "GET");
	assert.equal(pending[0].opts.silent, true);
	assert.deepEqual(pending[0].opts.args, { opportunity: "OPP-1" });
	assert.ok(wrapper.html_.includes("Loading"));
	pending[0].resolve({ message: payload([row("QTN-1")]) });
	await tick();
	assert.ok(wrapper.html_.includes("QTN-1"));
	assert.equal(section.collapsed, false, "a section with quotations is open");
	assert.equal(frm.shown, true);
	assert.deepEqual(writes, [], "the record was never written");
});

await test("a Project form asks for the project's overview", () => {
	pending = [];
	const { frm } = make_form("Project", "PRJ-1");
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	assert.equal(pending[0].opts.method, "erpnext_enhancements.estimating.quotes_overview.for_project");
	assert.deepEqual(pending[0].opts.args, { project: "PRJ-1" });
});

await test("an empty overview collapses the section", async () => {
	pending = [];
	const { frm, section } = make_form();
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	pending[0].resolve({ message: payload([]) });
	await tick();
	assert.equal(section.collapsed, true);
});

await test("a reply that is no longer the newest is dropped", async () => {
	pending = [];
	const { frm, wrapper } = make_form();
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	pending[1].resolve({ message: payload([row("QTN-NEW")]) });
	await tick();
	pending[0].resolve({ message: payload([row("QTN-OLD")]) });
	await tick();
	assert.ok(wrapper.html_.includes("QTN-NEW") && !wrapper.html_.includes("QTN-OLD"));
});

await test("a reply for a record the form has moved off is dropped", async () => {
	pending = [];
	const { frm, wrapper } = make_form("Opportunity", "OPP-1");
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	frm.doc.name = "OPP-2";
	pending[0].resolve({ message: payload([row("QTN-OF-OPP-1")]) });
	await tick();
	assert.ok(!wrapper.html_.includes("QTN-OF-OPP-1"));
});

await test("a failed request is one sentence in the panel, not a dialog", async () => {
	pending = [];
	const { frm, wrapper } = make_form();
	bundle.mount(frm, "custom_quotes_html", "custom_quotes_section");
	pending[0].reject(new Error("417"));
	await tick();
	assert.ok(wrapper.html_.includes("could not be loaded"));
	assert.equal(calls.at(-1).silent, true);
});

await test("a viewer who may not read Quotations sees no section and no request is made", () => {
	pending = [];
	frappe.__can_read = false;
	const { frm, wrapper } = make_form();
	assert.equal(bundle.mount(frm, "custom_quotes_html", "custom_quotes_section"), false);
	assert.equal(frm.shown, false);
	assert.equal(wrapper.html_, "");
	assert.equal(pending.length, 0);
	frappe.__can_read = true;
});

await test("a new record draws nothing", () => {
	pending = [];
	const { frm } = make_form("Opportunity", "new-opportunity-1", true);
	assert.equal(bundle.mount(frm, "custom_quotes_html", "custom_quotes_section"), false);
	assert.equal(pending.length, 0);
});

await test("a stylesheet that did not load says reload and requests nothing", () => {
	pending = [];
	probe_ok = false;
	const { frm, wrapper } = make_form();
	assert.equal(bundle.mount(frm, "custom_quotes_html", "custom_quotes_section"), false);
	assert.ok(wrapper.html_.includes("Reload"));
	assert.equal(pending.length, 0);
	probe_ok = true;
});

await test("a form without the field is left alone", () => {
	const { frm } = make_form();
	delete frm.fields_dict.custom_quotes_html;
	assert.equal(bundle.mount(frm, "custom_quotes_html", "custom_quotes_section"), false);
});

// ------------------------------------------------------------------------------- the form scripts

const bundle_version = Number(read("public/js/quotes_overview.bundle.js").match(/const VERSION = (\d+);/)[1]);
const FORMS = [
	["public/js/estimating/opportunity_quotes.js", "Opportunity", "OPPORTUNITY_REQUIRED_QUOTES_LEVEL"],
	["public/js/estimating/project_quotes.js", "Project", "PROJECT_REQUIRED_QUOTES_LEVEL"],
	["public/js/estimating/estimate_quotes.js", "Estimate", "ESTIMATE_REQUIRED_QUOTES_LEVEL"],
];

await test("every form script requires the bundle's level and binds its own DocType", () => {
	for (const [file, doctype, constant] of FORMS) {
		const src = read(file);
		const level = Number(src.match(new RegExp(`const ${constant} = (\\d+);`))[1]);
		assert.equal(level, bundle_version, `${file}: ${constant} must equal the bundle's VERSION`);
		assert.ok(src.includes(`frappe.ui.form.on("${doctype}"`), `${file} binds ${doctype}`);
		assert.ok(!/\b(set_value|add_child|clear_table|\.dirty\()/.test(src), `${file} must not write to the record`);
		assert.ok(src.includes("quotes_overview.bundle.css") && src.includes("sf_kit.bundle.css"));
	}
});

await test("the three scripts are in hooks.py, each under its own DocType", () => {
	const hooks = read("hooks.py");
	for (const [file] of FORMS) assert.equal(hooks.split(file).length - 1, 1, `${file} listed once`);
});

// ------------------------------------------------------------------------------ times and stale bundles

await test("a time reaches str_to_user with a space, so Desk keeps the time of day", () => {
	// v16.61 reads a string with no space as a bare date: model it, and give it the server's string and
	// an ISO one with a "T" from anywhere else.
	const real = frappe.datetime.str_to_user;
	frappe.datetime.str_to_user = (v) => (String(v).includes(" ") ? `datetime:${v}` : `date:${v}`);
	try {
		for (const stamp of ["2026-12-01 09:00:00", "2026-12-01T09:00:00", "2026-12-01 09:00:00.123456"]) {
			const html = bundle_module.html_for(payload([row("QTN-1", { issued_on: stamp, sent: { state: "none", label: "No email on record", last_on: null, to: [], count: 0, entries: [] } })]));
			assert.ok(html.includes("datetime:2026-12-01 09:00:00"), `${stamp} lost its time: ${html.match(/(date|datetime):[^<]*/g)}`);
		}
	} finally {
		frappe.datetime.str_to_user = real;
	}
});

await test("partly sent and blocked emails are a warn chip, an unconfirmed one is neutral", () => {
	const sent = (state, label) => ({ state, label, last_on: null, to: [], count: 1, entries: [] });
	const render = (state, label) => view.render(payload([row("QTN-1", { sent: sent(state, label) })]), h);
	assert.ok(render("partial", "Email partly sent").includes("sf-chip--warn"));
	assert.ok(render("blocked", "Emailed, marked as spam").includes("sf-chip--warn"));
	assert.ok(!/sf-chip--(good|warn|danger)[^>]*>Email on record/.test(render("unknown", "Email on record, delivery unconfirmed")));
});

function run_form_script(file, doctype) {
	let handlers;
	const keep = { ui: frappe.ui, require: frappe.require, show_alert: frappe.show_alert };
	frappe.ui = { form: { on: (dt, h2) => { assert.equal(dt, doctype); handlers = h2; } } };
	new Function("frappe", "__", read(file))(frappe, globalThis.__);
	return { handlers, restore: () => Object.assign(frappe, keep) };
}

await test("a stale bundle draws a Reload note in the section, never a dialog or silence", () => {
	for (const [file, doctype] of FORMS.slice(0, 2)) {
		const { handlers, restore } = run_form_script(file, doctype);
		const old = globalThis.sf_quotes_overview;
		globalThis.sf_quotes_overview = { version: 0, mount() { throw new Error("must not mount"); } };
		frappe.require = (_files, cb) => cb();
		let alerts = 0, msgs = 0;
		frappe.msgprint = () => { msgs += 1; };
		frappe.show_alert = () => { alerts += 1; };
		const { frm, wrapper } = make_form(doctype, "X-1");
		try {
			handlers.refresh(frm);
			assert.ok(wrapper.html_.includes("Reload this page"), `${file} drew no note`);
			assert.equal(frm.shown, true, `${file} left the section hidden`);
			assert.equal(msgs, 0, "no dialog");
		} finally {
			globalThis.sf_quotes_overview = old;
			delete frappe.msgprint;
			restore();
		}
	}
});

await test("the Estimate's button says reload with an alert, not a dialog", () => {
	const [file, doctype] = FORMS[2];
	const { handlers, restore } = run_form_script(file, doctype);
	const old = globalThis.sf_quotes_overview;
	globalThis.sf_quotes_overview = { version: 0 };
	frappe.require = (_files, cb) => cb();
	let button, alerts = [], msgs = 0;
	frappe.msgprint = () => { msgs += 1; };
	frappe.show_alert = (a) => alerts.push(a.message);
	try {
		handlers.refresh({ is_new: () => false, add_custom_button: (_label, fn) => { button = fn; } });
		button();
		assert.deepEqual(alerts, ["Reload this page to see the quotations."]);
		assert.equal(msgs, 0);
	} finally {
		globalThis.sf_quotes_overview = old;
		delete frappe.msgprint;
		restore();
	}
});

// ----------------------------------------------------------------------------------- the stylesheet

await test("the stylesheet reads only --sf-* tokens, draws no shadow and sets its sentinel", () => {
	const css = read("public/css/quotes_overview.bundle.css").replace(/\/\*[\s\S]*?\*\//g, "");
	assert.ok(/--sf-qo-css:\s*1/.test(css), "the sentinel");
	assert.ok(!/#[0-9a-fA-F]{3,8}\b/.test(css), "no literal colour");
	assert.ok(!/\brgba?\(/.test(css) && !/\bhsla?\(/.test(css), "no rgb()/hsl()");
	assert.ok(!/box-shadow|text-shadow/.test(css), "no shadow");
	for (const m of css.matchAll(/var\((--[a-z0-9-]+)/g)) assert.ok(m[1].startsWith("--sf-"), `${m[1]} is not a --sf token`);
	assert.ok(/@container \(max-width: 719px\)/.test(css), "the phone rule");
});

console.log(`quotes overview: ${passed} checks passed`);
