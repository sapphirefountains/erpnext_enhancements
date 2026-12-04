#!/usr/bin/env node
/**
 * v1.879.0: the form head band, and the estimating screens on the app design system.
 *
 * The operations manager asked why the Estimate, Schedule of Values and Pay Application screens lacked the
 * design system's look and its navy head band. This suite holds what fixed it:
 *
 *   1. form_kit/form_band.js, the band's pure decisions: eyebrow, title, the status chip and its tone, the
 *      facts and their links, the pillar of the stripe, and escaping.
 *   2. sf_form_band.bundle.js, the Desk half, over a stub DOM and a stub frappe: it draws into the first
 *      child of .form-layout, reuses its slot, follows a typed change through frappe.model.on, and never
 *      writes to the record. The doc is deep-frozen (the bundle is an ES module, so strict: a write throws)
 *      and compared before and after.
 *   3. The three real form scripts run the way frappe 16.61 runs a doctype_js (one function scope over the
 *      Desk's globals), with their onload and refresh fired: the band is drawn and the form is never dirty.
 *      The writes that make a form "Not Saved" (set_value, add_child, clear_table, dirty) are recorded.
 *   4. Every REQUIRED_BAND_LEVEL equals the bundle's VERSION (a tab open across a deploy, CLAUDE.md).
 *   5. The three stylesheets: --sf-* tokens only, no literal color, no shadow, structure square, the
 *      sentinels the form scripts probe, and the phone rules the editor already had (container queries at
 *      820px and 720px, the sticky bar, 16px inputs, 40px+ targets under the query).
 *   6. Both themes resolve: every token the three files read is followed through sf_tokens.bundle.css for
 *      the light and the dark theme to a concrete value, and the pairs that carry text or a boundary are
 *      measured (4.5:1 for text, 3:1 for a boundary).
 *
 * Run: node scripts/test_form_band.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(HERE, "..");
const APP = path.join(ROOT, "erpnext_enhancements");
const read = (rel) => fs.readFileSync(path.join(APP, rel), "utf8");

let passed = 0;
let failed = 0;
async function check(label, fn) {
	try {
		await fn();
		passed += 1;
		console.log(`ok   ${label}`);
	} catch (e) {
		failed += 1;
		console.log(`FAIL ${label}\n     ${String(e.message).split("\n").slice(0, 14).join("\n     ")}`);
	}
}
const settle = async () => {
	for (let i = 0; i < 5; i += 1) await new Promise((r) => setTimeout(r, 0));
};

// ------------------------------------------------------------------------------------------ stub DOM
// Just what the bundle and the form scripts' stylesheet probes touch.
class El {
	constructor(tag) {
		this.tagName = String(tag || "div").toUpperCase();
		this.children = [];
		this.parent = null;
		this.className = "";
		this.style = {};
		this._html = "";
		this.html_writes = 0;
	}
	get classList() {
		return { contains: (c) => this.className.split(/\s+/).includes(c) };
	}
	get firstElementChild() {
		return this.children[0] || null;
	}
	get firstChild() {
		return this.children[0] || null;
	}
	appendChild(el) {
		el.remove();
		this.children.push(el);
		el.parent = this;
		return el;
	}
	prepend(el) {
		el.remove();
		this.children.unshift(el);
		el.parent = this;
	}
	remove() {
		if (!this.parent) return;
		this.parent.children = this.parent.children.filter((c) => c !== this);
		this.parent = null;
	}
	set innerHTML(value) {
		this._html = String(value);
		this.html_writes += 1;
		this.children = [];
		// The editors' stylesheet probe writes one sf-btn and reads it back.
		const m = /^<button type="button" class="([^"]+)"><\/button>$/.exec(this._html);
		if (m) {
			const b = new El("button");
			b.className = m[1];
			this.appendChild(b);
		}
	}
	get innerHTML() {
		return this._html;
	}
}

// Which stylesheets "loaded": the probes read these through getComputedStyle.
const loaded = { band: true, est: true, kit: true };
function computed(el) {
	const has = (c) => el.classList.contains(c);
	return {
		getPropertyValue(prop) {
			if (prop === "--sf-form-band-css") return loaded.band && has("sf-form-band") ? " 1" : "";
			if (prop === "--sf-est-css") return loaded.est && has("sf-est") ? " 1" : "";
			return "";
		},
		get minHeight() {
			return loaded.kit && has("sf-btn") ? "44px" : "auto";
		},
	};
}

const deep_freeze = (o) => {
	if (o && typeof o === "object" && !Object.isFrozen(o)) {
		Object.freeze(o);
		Object.values(o).forEach(deep_freeze);
	}
	return o;
};

// ------------------------------------------------------------------------------------------ globals
const model_handlers = [];
const writes = [];
globalThis.window = globalThis;
globalThis.document = { createElement: (t) => new El(t), body: new El("body") };
globalThis.getComputedStyle = computed;
globalThis.__ = (text, args) => String(text).replace(/\{(\d+)\}/g, (m, i) => (args && args[i] != null ? args[i] : m));
globalThis.format_currency = (v) => `$${Number(v).toFixed(2)}`;
globalThis.frappe = {
	datetime: { str_to_user: (v) => String(v).split("-").reverse().join("/") },
	model: {
		on: (doctype, field, fn) => model_handlers.push({ doctype, field, fn }),
		set_value: () => writes.push("model.set_value"),
		can_create: () => true,
	},
	ui: { form: { on: () => {} } },
	require: (items, cb) => cb(),
	utils: { escape_html: (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`) },
	format: (v) => `$${Number(v || 0).toFixed(2)}`,
	db: { get_value: async () => ({ message: {} }) },
	call: async () => ({}),
	set_route: () => {},
	confirm: () => {},
	msgprint: () => {},
	show_alert: () => {},
};

const band = await import(pathToFileURL(path.join(APP, "public/js/form_kit/form_band.js")).href);
await import(pathToFileURL(path.join(APP, "public/js/sf_form_band.bundle.js")).href);
const sf_kit = await import(pathToFileURL(path.join(APP, "public/js/sf_kit/index.js")).href);
const live = globalThis.sf_form_band;

const fmt = (v, kind) => (kind === "Date" ? `D(${v})` : kind === "Currency" ? `C(${v})` : v);

function make_frm(doctype, doc, opts = {}) {
	const layout = new El("div");
	layout.className = "form-layout";
	const page = new El("div");
	page.className = "form-page";
	layout.appendChild(page);
	const field = () => {
		const el = new El("div");
		return { el, $wrapper: { html: (h) => (el.innerHTML = h), get: () => el, empty: () => (el.innerHTML = "") } };
	};
	const frm = {
		doctype,
		doc: deep_freeze(JSON.parse(JSON.stringify(doc))),
		layout: { wrapper: { get: () => layout } },
		fields_dict: { lines_editor: field(), reconcile_html: field() },
		perm: [{ write: 1, submit: 1 }],
		is_new: () => !!opts.is_new,
		is_dirty: () => false,
		dirty: () => writes.push("dirty"),
		set_value: () => writes.push("set_value"),
		add_child: () => writes.push("add_child"),
		clear_table: () => writes.push("clear_table"),
		refresh_field: () => {},
		set_df_property: () => {},
		add_custom_button: () => ({ addClass: () => {} }),
		save: async () => writes.push("save"),
		reload_doc: async () => {},
	};
	return { frm, layout, page };
}
const band_el = (layout) => layout.children.find((c) => c.classList.contains("sf-form-band"));

// ------------------------------------------------------------------------------------------ 1. pure
const ESTIMATE = {
	doctype: "Estimate",
	name: "EST-26-0004",
	title: "Salt Air Courtyard <Fountain>",
	status: "Accepted",
	revision: 2,
	job_kind: "Build",
	customer: "Salt Air & Co",
	opportunity: "CRM-OPP-2026-00012",
	project: "",
	accuracy_class: "Class 3 (budget, -20% to +30%)",
	valid_till: "2026-12-31",
};

await check("an Estimate's band: number in the eyebrow, its title, the status chip and the facts", () => {
	const m = band.band_model("Estimate", ESTIMATE, { format: fmt });
	assert.equal(m.eyebrow, "Estimate · EST-26-0004");
	assert.equal(m.title, "Salt Air Courtyard <Fountain>");
	assert.deepEqual(m.status, { label: "Status", value: "Accepted", tone: "good", aria: "Status: Accepted" });
	assert.deepEqual(
		m.facts.map((f) => [f.label, f.value, f.href]),
		[
			["Revision", "2", ""],
			["Account", "Salt Air & Co", "/desk/customer/Salt%20Air%20%26%20Co"],
			["Opportunity", "CRM-OPP-2026-00012", "/desk/opportunity/CRM-OPP-2026-00012"],
			["Accuracy", "Class 3", ""],
			["Valid until", "D(2026-12-31)", ""],
		],
		"a blank project is left out, not shown empty"
	);
	assert.equal(m.pillar, "build");
});

await check("the stripe: Build for estimating, Rent for an Event estimate, never an unknown pillar", () => {
	assert.equal(band.pillar_of("Estimate", { job_kind: "Event" }), "rent");
	for (const kind of ["Design-Build", "Build", "Custom Panel", "Product", "Other", "", undefined]) {
		assert.equal(band.pillar_of("Estimate", { job_kind: kind }), "build", String(kind));
	}
	assert.equal(band.pillar_of("Schedule of Values", {}), "build");
	assert.equal(band.pillar_of("Pay Application", {}), "build");
	assert.equal(band.pillar_of("Some Other DocType", {}), "neutral");
	// every job kind in estimate.json is mapped, and maps to a real value stream
	const kinds = JSON.parse(read("estimating/doctype/estimate/estimate.json"))
		.fields.find((f) => f.fieldname === "job_kind")
		.options.split("\n")
		.filter(Boolean);
	assert.deepEqual(Object.keys(band.JOB_KIND_STREAM).sort(), kinds.sort());
	const streams = read("print_style.py").split("STREAM_PILLAR = {")[1].split("}")[0];
	for (const s of Object.values(band.JOB_KIND_STREAM)) assert.ok(streams.includes(`"${s}"`), s);
});

await check("status tones: an unknown status is neutral, a blank one draws no chip", () => {
	const t = (dt, status) => band.band_model(dt, { name: "X", status }).status;
	assert.equal(t("Estimate", "Superseded").tone, "warn");
	assert.equal(t("Estimate", "Draft").tone, "neutral");
	assert.equal(t("Schedule of Values", "Locked").tone, "good");
	assert.equal(t("Pay Application", "To Review").tone, "warn");
	assert.equal(t("Pay Application", "Canceled").tone, "danger");
	assert.equal(t("Pay Application", "Certified").tone, "good");
	assert.equal(t("Estimate", "Something New").tone, "neutral");
	assert.equal(t("Estimate", ""), null);
	// every status option the three DocTypes have is given a tone on purpose
	for (const [dt, file] of [
		["Estimate", "estimate"],
		["Schedule of Values", "schedule_of_values"],
		["Pay Application", "pay_application"],
	]) {
		const opts = JSON.parse(read(`estimating/doctype/${file}/${file}.json`))
			.fields.find((f) => f.fieldname === "status")
			.options.split("\n")
			.filter(Boolean);
		assert.deepEqual(Object.keys(band.FORM_BANDS[dt].status.tones).sort(), opts.sort(), dt);
	}
});

await check("a Pay Application's band: Application No. as its title, the period, a type only when not Progress", () => {
	const doc = {
		name: "PAY-26-0003",
		application_no: 3,
		status: "To Review",
		project: "PRJ-00744",
		customer: "Acme",
		schedule_of_values: "SOV-26-0001",
		period_from: "2026-11-01",
		period_to: "2026-11-30",
		application_type: "Progress",
	};
	const m = band.band_model("Pay Application", doc, { format: fmt });
	assert.equal(m.title, "Application No. 3");
	assert.deepEqual(
		m.facts.map((f) => f.label),
		["Project", "Account", "Schedule of Values", "Period"]
	);
	assert.equal(m.facts[3].value, "D(2026-11-01) – D(2026-11-30)");
	assert.equal(m.facts[2].href, "/desk/schedule-of-values/SOV-26-0001");
	const fin = band.band_model("Pay Application", { ...doc, application_type: "Final" }, { format: fmt });
	assert.equal(fin.facts.at(-1).value, "Final");
	// no application number yet: the record's name, as the guided page does
	assert.equal(band.band_model("Pay Application", { name: "PAY-26-0009" }).title, "PAY-26-0009");
});

await check("a Schedule of Values' band: its title, the estimate it came from, the contract sum", () => {
	const m = band.band_model(
		"Schedule of Values",
		{ name: "SOV-26-0001", title: "Salt Air", status: "Draft", estimate: "EST-26-0004", contract_sum: 125000 },
		{ format: fmt }
	);
	assert.equal(m.title, "Salt Air");
	assert.deepEqual(
		m.facts.map((f) => [f.label, f.value]),
		[
			["From estimate", "EST-26-0004"],
			["Contract sum", "C(125000)"],
		]
	);
	assert.equal(band.band_model("Schedule of Values", { name: "S", contract_sum: 0 }).facts.length, 0);
});

await check("a new record: 'New <DocType>' in the eyebrow and as the title", () => {
	const m = band.band_model("Estimate", { name: "new-estimate-1", status: "Draft" }, { is_new: true });
	assert.equal(m.eyebrow, "New Estimate");
	assert.equal(m.title, "New Estimate");
	const unknown = band.band_model("Thing", { name: "T-1" });
	assert.deepEqual([unknown.eyebrow, unknown.title, unknown.status, unknown.facts, unknown.pillar], [
		"Thing · T-1",
		"T-1",
		null,
		[],
		"neutral",
	]);
});

await check("the band's markup escapes everything and draws the status as sf_kit's chip", () => {
	const html = band.band_html(band.band_model("Estimate", ESTIMATE, { format: fmt }));
	assert.ok(html.includes("Salt Air Courtyard &lt;Fountain&gt;"));
	assert.ok(!html.includes("<Fountain>"));
	assert.ok(html.includes('href="/desk/customer/Salt%20Air%20%26%20Co">Salt Air &amp; Co</a>'));
	assert.ok(html.includes(sf_kit.chip("Accepted", "good")), "the kit's own chip, not a copy");
	assert.ok(html.includes('<span class="sf-form-band-sr">Status: </span>'), "the status is named for a screen reader");
	assert.ok(!/role="status"|aria-live/.test(html), "not a live region: it redraws on every edit");
	assert.match(html, /class="sf-form-band-stripe sf-form-band-stripe--build" aria-hidden="true"/);
	assert.match(html, /<h2 class="sf-form-band-title">/);
	// a hostile pillar never reaches a class attribute
	assert.match(band.band_html({ pillar: '"><script>' }), /sf-form-band-stripe--neutral/);
});

await check("band_fields names every field a band reads", () => {
	for (const [dt, config] of Object.entries(band.FORM_BANDS)) {
		const fields = band.band_fields(dt);
		for (const f of config.facts) assert.ok(fields.includes(f.field), `${dt}.${f.field}`);
		assert.ok(fields.includes(config.status.field), `${dt} status`);
		const doctype_json = JSON.parse(
			read(`estimating/doctype/${dt.toLowerCase().replace(/ /g, "_")}/${dt.toLowerCase().replace(/ /g, "_")}.json`)
		);
		const real = new Set(doctype_json.fields.map((f) => f.fieldname));
		for (const f of fields) assert.ok(real.has(f), `${dt} has no field ${f}`);
	}
	assert.deepEqual(band.band_fields("Thing"), []);
});

// ------------------------------------------------------------------------------------------ 2. the bundle
await check("mount draws into the first child of .form-layout, above any banner, and reuses its slot", () => {
	writes.length = 0;
	const { frm, layout, page } = make_frm("Estimate", ESTIMATE);
	const banner = new El("div");
	banner.className = "ee-mw-banners";
	layout.prepend(banner);
	const before = JSON.stringify(frm.doc);
	assert.equal(live.mount(frm), true);
	const el = band_el(layout);
	assert.ok(el, "drawn");
	assert.equal(layout.firstElementChild, el, "first child of .form-layout");
	assert.deepEqual(layout.children.slice(1), [banner, page], "above the banner and the form page");
	assert.ok(el.innerHTML.includes("EST-26-0004"));
	assert.ok(el.innerHTML.includes("Valid until"));
	assert.ok(el.innerHTML.includes("31/12/2026"), "the Desk's own date formatter");
	// a banner prepended after the band (My Work's arrive later): the next refresh moves the band back up
	const later = new El("div");
	layout.prepend(later);
	live.mount(frm);
	assert.equal(layout.firstElementChild, el, "the same element, back on top");
	assert.equal(layout.children.filter((c) => c.classList.contains("sf-form-band")).length, 1, "one band only");
	assert.equal(el.html_writes, 1, "an unchanged band is not repainted");
	assert.equal(JSON.stringify(frm.doc), before, "the record is untouched");
	assert.deepEqual(writes, [], "nothing that marks a form Not Saved");
	assert.equal(frm.doc.__unsaved, undefined);
});

await check("no stylesheet, no band: frappe.require resolves a failed sheet too", () => {
	loaded.band = false;
	try {
		const { frm, layout } = make_frm("Estimate", ESTIMATE);
		assert.equal(live.mount(frm), false);
		assert.equal(band_el(layout), undefined);
	} finally {
		loaded.band = true;
	}
	assert.equal(live.mount({ doctype: "Estimate", doc: null }), false);
	assert.equal(live.mount({ doctype: "Estimate", doc: { name: "x" } }), false, "a form with no layout yet");
});

await check("a typed change to a field the band shows redraws it once; other fields and other records do not", async () => {
	writes.length = 0;
	const { frm, layout } = make_frm("Pay Application", { name: "PAY-26-0001", application_no: 1, status: "Draft" });
	live.mount(frm);
	live.mount(frm);
	const hooks = model_handlers.filter((h) => h.doctype === "Pay Application");
	assert.equal(hooks.length, 1, "one frappe.model.on per DocType, however often it mounts");
	assert.equal(hooks[0].field, "*");
	const el = band_el(layout);
	const writes_before = el.html_writes;
	// frappe sets the value on the doc, then triggers (model.js); the doc here is a fresh frozen copy
	frm.doc = deep_freeze({ ...frm.doc, application_no: 2, status: "To Review" });
	hooks[0].fn("application_no", 2, frm.doc);
	hooks[0].fn("status", "To Review", frm.doc);
	await settle();
	assert.equal(el.html_writes, writes_before + 1, "two changes in one tick, one redraw");
	assert.ok(el.innerHTML.includes("Application No. 2"));
	assert.ok(el.innerHTML.includes(sf_kit.chip("To Review", "warn")));
	hooks[0].fn("certification_note", "x", frm.doc);
	hooks[0].fn("status", "Draft", { name: "PAY-26-0099" });
	await settle();
	assert.equal(el.html_writes, writes_before + 1, "a field the band does not read, or another record: nothing");
	assert.deepEqual(writes, []);
});

// ------------------------------------------------------------------------------------------ 3. form scripts
// frappe 16.61 runs a doctype_js inside new Function (script_manager.js), over the Desk's globals.
function run_form_script(rel, doctype, editor) {
	const handlers = {};
	frappe.ui.form.on = (dt, map) => {
		if (dt !== doctype || typeof map !== "object") return;
		for (const [k, fn] of Object.entries(map)) (handlers[k] = handlers[k] || []).push(fn);
	};
	globalThis.sf_estimate_editor = editor;
	globalThis.sf_pay_app_editor = editor;
	globalThis.sf_kit = { chip: sf_kit.chip, esc: sf_kit.esc };
	new Function(read(rel))();
	return handlers;
}
const fake_editor = { version: 99, mount: () => {}, copy_rates: () => {}, refresh: () => {}, redraw: () => {}, numbers: () => {} };

for (const [rel, doctype, doc] of [
	["estimating/doctype/estimate/estimate.js", "Estimate", ESTIMATE],
	[
		"estimating/doctype/schedule_of_values/schedule_of_values.js",
		"Schedule of Values",
		{ name: "SOV-26-0001", title: "Salt Air", status: "Draft", contract_sum: 1000, lines: [{ scheduled_value: 400 }] },
	],
	[
		"estimating/doctype/pay_application/pay_application.js",
		"Pay Application",
		{ name: "PAY-26-0002", application_no: 2, status: "Draft", docstatus: 0, project: "PRJ-00001" },
	],
]) {
	await check(`${doctype}: opening the form draws the band and leaves the form clean`, async () => {
		writes.length = 0;
		const required = [];
		frappe.require = (items, cb) => {
			required.push(...items);
			cb();
		};
		const handlers = run_form_script(rel, doctype, fake_editor);
		const { frm, layout } = make_frm(doctype, doc);
		const before = JSON.stringify(frm.doc);
		for (const event of ["setup", "onload", "refresh", "onload_post_render"]) {
			for (const fn of handlers[event] || []) await fn(frm);
		}
		await settle();
		const el = band_el(layout);
		assert.ok(el && el.innerHTML.includes(doc.name), "the band is drawn");
		assert.equal(JSON.stringify(frm.doc), before, "the record is untouched");
		assert.deepEqual(writes, [], "nothing that marks a form Not Saved");
		assert.equal(frm.doc.__unsaved, undefined);
		for (const asset of ["sf_form_band.bundle.js", "sf_form_band.bundle.css", "sf_kit.bundle.css"]) {
			assert.ok(required.includes(asset), `requires ${asset}`);
		}
		assert.ok(!required.some((a) => a.startsWith("/assets")), "bundles, never raw /assets paths");
	});
}

await check("Schedule of Values: the reconciliation is the estimating card, the difference sf_kit's chip", async () => {
	frappe.require = (items, cb) => cb();
	const handlers = run_form_script("estimating/doctype/schedule_of_values/schedule_of_values.js", "Schedule of Values", fake_editor);
	const { frm } = make_frm("Schedule of Values", {
		name: "SOV-1",
		status: "Draft",
		contract_sum: 1000,
		lines: [{ scheduled_value: 400 }, { scheduled_value: 50, by_others: 1 }],
	});
	for (const fn of handlers.refresh) await fn(frm);
	const html = frm.fields_dict.reconcile_html.el.innerHTML;
	assert.match(html, /<div class="sf-est sf-sov">\s*<div class="sf-card est-card">/);
	assert.ok(html.includes(sf_kit.chip("$600.00", "danger")), "a difference is a danger chip with its amount");
	assert.ok(!/table-condensed|text-danger|text-success|style="/.test(html), "no Bootstrap colors, no inline style");
	const { frm: even } = make_frm("Schedule of Values", { name: "SOV-2", status: "Locked", contract_sum: 400, lines: [{ scheduled_value: 400 }] });
	for (const fn of handlers.refresh) await fn(even);
	assert.ok(even.fields_dict.reconcile_html.el.innerHTML.includes(sf_kit.chip("$0.00", "good")));
});

await check("the editors refuse to draw when sf_kit's stylesheet did not load either", async () => {
	for (const [rel, doctype] of [
		["estimating/doctype/estimate/estimate.js", "Estimate"],
		["estimating/doctype/pay_application/pay_application.js", "Pay Application"],
	]) {
		let mounted = 0;
		frappe.require = (items, cb) => cb();
		const handlers = run_form_script(rel, doctype, { ...fake_editor, mount: () => (mounted += 1) });
		loaded.kit = false;
		try {
			const { frm } = make_frm(doctype, { name: "X-1", status: "Draft", docstatus: 0 });
			for (const fn of handlers.refresh) await fn(frm);
			assert.equal(mounted, 0, `${doctype}: no editor over a missing sf_kit sheet`);
			assert.match(frm.fields_dict.lines_editor.el.innerHTML, /styles did not load/);
		} finally {
			loaded.kit = true;
		}
		const { frm } = make_frm(doctype, { name: "X-1", status: "Draft", docstatus: 0 });
		for (const fn of handlers.refresh) await fn(frm);
		assert.equal(mounted, 1, `${doctype}: mounts when both sheets are there`);
	}
});

// ------------------------------------------------------------------------------------------ 4. levels
await check("every form script's REQUIRED_BAND_LEVEL is the bundle's VERSION", () => {
	const version = Number(/const VERSION = (\d+);/.exec(read("public/js/sf_form_band.bundle.js"))[1]);
	assert.equal(version, live.version);
	for (const rel of [
		"estimating/doctype/estimate/estimate.js",
		"estimating/doctype/schedule_of_values/schedule_of_values.js",
		"estimating/doctype/pay_application/pay_application.js",
	]) {
		const src = read(rel);
		assert.equal(Number(/const REQUIRED_BAND_LEVEL = (\d+);/.exec(src)[1]), version, rel);
		for (const m of src.matchAll(/band\.(\w+)\(/g)) assert.equal(typeof live[m[1]], "function", `${rel}: band.${m[1]}`);
	}
});

// ------------------------------------------------------------------------------------------ 5. stylesheets
const strip = (css) => css.replace(/\/\*[\s\S]*?\*\//g, "");
const SHEETS = {
	band: read("public/css/sf_form_band.bundle.css"),
	est: read("public/css/estimate_editor.bundle.css"),
	pay: read("public/css/pay_app_editor.bundle.css"),
};

await check("the three stylesheets: --sf-* tokens only, no literal color, no shadow, structure square", () => {
	for (const [name, raw] of Object.entries(SHEETS)) {
		const css = strip(raw);
		assert.ok(!/#[0-9a-f]{3,8}\b/i.test(css), `${name}: a literal hex color`);
		assert.ok(!/\b(rgb|rgba|hsl|hsla)\(/i.test(css), `${name}: a literal color function`);
		assert.ok(!/shadow/i.test(css), `${name}: the brand has no shadows`);
		assert.ok(!/text-transform/.test(css), `${name}: capitals are typed into the copy, not transformed`);
		// The Desk's own palette is what made these screens look like another product.
		const desk = css.match(/var\(--(?!sf-)[\w-]+/g) || [];
		assert.deepEqual(desk, [], `${name}: reads a Desk variable`);
		for (const m of css.matchAll(/border-radius:\s*([^;]+);/g)) {
			assert.match(m[1].trim(), /^var\(--sf-radius-(none|control|pill|circle)\)$/, `${name}: radius ${m[1]}`);
		}
	}
	assert.match(strip(SHEETS.band), /\.sf-form-band \{[^}]*--sf-form-band-css: 1;/);
	assert.match(strip(SHEETS.est), /\.sf-est \{[^}]*--sf-est-css: 1;/);
	assert.match(SHEETS.band, /font-family: var\(--sf-font-display\)/, "the band's title is in the display face");
	assert.match(SHEETS.est, /\.sf-est h2 \{[^}]*font-family: var\(--sf-font-display\)/, "section titles too");
	assert.match(SHEETS.est, /\.sf-est \{[^}]*font-family: var\(--sf-font-sans\)/, "body in Lato");
});

await check("the editor keeps its phone behavior: container queries, sticky bar, 16px inputs, 40px+ targets", () => {
	const css = strip(SHEETS.est);
	assert.ok(css.includes("@container (max-width: 820px)"));
	assert.ok(css.includes("@container (max-width: 720px)"));
	assert.match(css, /\.sf-est \.bar \{[^}]*position: sticky;[^}]*bottom: 0;/);
	assert.match(css, /env\(safe-area-inset-bottom/);
	for (const m of css.matchAll(/font-size:\s*([^;]+);/g)) {
		assert.ok(!/^\d/.test(m[1].trim()), `a literal font size ${m[1]}: use a token`);
	}
	const fields = /\.sf-est \.row input\.desc-in,[\s\S]*?\{([^}]*)\}/.exec(css)[1];
	assert.match(fields, /font-size: var\(--sf-text-input\)/, "every field is 16px");
	const phone = css.slice(css.indexOf("@container (max-width: 820px)"), css.indexOf("@container (max-width: 720px)"));
	assert.match(phone, /\.sf-est \.sf-btn\.est-xs \{[^}]*min-height: 44px/, "in-row buttons grow to 44px on a phone");
	assert.match(phone, /\.q input, \.sf-est \.row \.cst input \{[^}]*height: 44px/);
	assert.match(css, /\.sf-est \.sf-btn\.est-sm \{[^}]*min-height: 40px/);
	assert.match(strip(SHEETS.band), /@media \(max-width: 767px\)/, "the band's phone step is the system's 767px");
});

await check("the editors' markup is sf_kit's: buttons, cards and status chips, no Bootstrap .btn or .card", () => {
	for (const rel of ["public/js/estimating/editor.js", "public/js/estimating/pay_app_editor.js"]) {
		const src = read(rel);
		assert.ok(!/class="(btn|card|alert)[ "$]/.test(src), `${rel}: a Bootstrap class`);
		assert.ok(!/btn-fill|btn-more|class="v \$\{/.test(src), `${rel}: an old class`);
		assert.ok(/sf-btn sf-btn--/.test(src) && /sf-card est-card/.test(src), rel);
	}
	const ed = read("public/js/estimating/editor.js");
	assert.ok(ed.includes('import { chip } from "../sf_kit/chip.js";'));
	assert.equal((ed.match(/sf-btn--primary/g) || []).length, 1, "one primary button on the estimate");
});

// ------------------------------------------------------------------------------------------ 6. themes
// sf_tokens.bundle.css: the :root block (light, and the palette), and the [data-theme="dark"] overrides.
const TOKENS = strip(read("public/css/sf_tokens.bundle.css"));
const block = (selector) => {
	const at = TOKENS.indexOf(selector);
	assert.ok(at >= 0, selector);
	const open = TOKENS.indexOf("{", at);
	return TOKENS.slice(open + 1, TOKENS.indexOf("}", open));
};
const decls = (text) => Object.fromEntries([...text.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
const LIGHT = decls(block(":root {"));
const DARK = { ...LIGHT, ...decls(block(':root[data-theme="dark"] {')) };
const BAND_SCOPE = decls(/\.sf-form-band \{([^}]*)\}/.exec(strip(SHEETS.band))[1]);

function resolve(value, theme, seen = new Set()) {
	return value.replace(/var\((--[\w-]+)(?:,\s*([^)]+))?\)/g, (m, name, fallback) => {
		assert.ok(!seen.has(name), `a cycle at ${name}`);
		if (!(name in theme)) {
			assert.ok(fallback !== undefined, `--${name.slice(2)} is not defined in this theme`);
			return fallback;
		}
		return resolve(theme[name], theme, new Set([...seen, name]));
	});
}
const hex = (token, theme) => {
	const v = resolve(`var(${token})`, theme).trim();
	assert.match(v, /^#[0-9a-f]{6}$/i, `${token} resolves to ${v}, not a color`);
	return v;
};
const lum = (h) => {
	const c = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4));
	return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
};
const ratio = (a, b) => {
	const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
	return (x + 0.05) / (y + 0.05);
};
const THEMES = { light: LIGHT, dark: DARK };
const LOCAL = new Set(["--sf-est-css", "--sf-form-band-css"]);

await check("every token the three stylesheets read resolves to a value in the light and the dark theme", () => {
	for (const [name, raw] of Object.entries(SHEETS)) {
		const used = new Set([...strip(raw).matchAll(/var\((--sf-[\w-]+)/g)].map((m) => m[1]));
		assert.ok(used.size >= 5, `${name} reads the tokens`);
		for (const token of used) {
			if (LOCAL.has(token)) continue;
			for (const [theme_name, theme] of Object.entries(THEMES)) {
				const scope = name === "band" ? { ...theme, ...BAND_SCOPE } : theme;
				assert.ok(token in scope, `${name}: ${token} is not a token (${theme_name})`);
				const v = resolve(`var(${token})`, scope);
				assert.ok(!/var\(/.test(v) && v.trim(), `${name}: ${token} does not resolve in ${theme_name}`);
			}
		}
	}
});

await check("the band reads the same in both themes and every pair on it clears its contrast", () => {
	for (const [theme_name, theme] of Object.entries(THEMES)) {
		const scope = { ...theme, ...BAND_SCOPE };
		const grounds = [hex("--sf-band-top", scope), hex("--sf-band-bottom", scope)];
		for (const g of grounds) {
			assert.ok(ratio(hex("--sf-on-band", scope), g) >= 4.5, `${theme_name}: title on the band`);
			assert.ok(ratio(hex("--sf-on-band-muted", scope), g) >= 4.5, `${theme_name}: eyebrow and fact keys on the band`);
			// the status chip on the band: its word on its fill, and its fill or its edge against the navy
			for (const [tone, fill, label] of [
				["neutral", "--sf-pillar-neutral-deep", "--sf-on-pillar"],
				["good", "--sf-good", "--sf-on-good"],
				["warn", "--sf-warn", "--sf-on-warn"],
				["danger", "--sf-danger", "--sf-on-danger"],
			]) {
				assert.ok(ratio(hex(label, scope), hex(fill, scope)) >= 4.5, `${theme_name}: ${tone} chip label`);
				const edge = hex(`--sf-chip-edge-${tone}`, scope);
				const boundary = Math.max(ratio(hex(fill, scope), g), ratio(edge, g));
				assert.ok(boundary >= 3, `${theme_name}: ${tone} chip vanishes into the band (${boundary.toFixed(2)})`);
			}
		}
		assert.equal(hex("--sf-on-band", scope), hex("--sf-on-band", { ...LIGHT, ...BAND_SCOPE }), "the band does not change with the theme");
	}
});

await check("the editors' text, fields and status marks clear their contrast in both themes", () => {
	for (const [theme_name, theme] of Object.entries(THEMES)) {
		const surface = hex("--sf-surface", theme);
		const page = hex("--sf-bg", theme);
		for (const ground of [surface, page]) {
			for (const fg of ["--sf-text", "--sf-text-strong", "--sf-text-muted", "--sf-heading", "--sf-link", "--sf-label"]) {
				assert.ok(ratio(hex(fg, theme), ground) >= 4.5, `${theme_name}: ${fg}`);
			}
			assert.ok(ratio(hex("--sf-focus", theme), ground) >= 3, `${theme_name}: the focus ring`);
			// a banner's start bar, and a warning banner's edge
			assert.ok(ratio(hex("--sf-text-muted", theme), ground) >= 3, `${theme_name}: a notice's bar`);
			assert.ok(
				Math.max(ratio(hex("--sf-warn", theme), ground), ratio(hex("--sf-chip-edge-warn", theme), ground)) >= 3,
				`${theme_name}: a warning banner`
			);
			// the readiness dots and the status chips (Lines without a cost, no cost code, the SOV difference)
			for (const [tone, fill] of [
				["good", "--sf-good"],
				["danger", "--sf-danger"],
				["warn", "--sf-warn"],
			]) {
				const b = Math.max(ratio(hex(fill, theme), ground), ratio(hex(`--sf-chip-edge-${tone}`, theme), ground));
				assert.ok(b >= 3, `${theme_name}: a ${tone} mark (${b.toFixed(2)})`);
			}
		}
		// fields stay white in both themes, and a missing cost's dashed edge meets the white field
		const field = hex("--sf-field-bg", theme);
		assert.ok(ratio(hex("--sf-field-text", theme), field) >= 4.5, `${theme_name}: field text`);
		assert.ok(ratio(hex("--sf-field-border", theme), field) >= 3, `${theme_name}: a field's edge`);
		assert.ok(ratio(hex("--sf-danger", theme), field) >= 3, `${theme_name}: a missing cost's edge`);
		assert.ok(ratio(hex("--sf-on-primary", theme), hex("--sf-primary", theme)) >= 4.5, `${theme_name}: the primary button`);
	}
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
