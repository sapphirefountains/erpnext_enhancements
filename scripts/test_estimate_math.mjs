#!/usr/bin/env node
/**
 * The Estimate form's pricing engine under node: public/js/estimating/estimate_math.js against the
 * same cases tests/test_estimate_math.py holds the Python engine to
 * (erpnext_enhancements/tests/data/estimate_math_cases.json). If the two engines ever disagree, the
 * form shows a total the server will not save; this suite and the Python one together stop that.
 *
 * Run: node scripts/test_estimate_math.mjs
 */

import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "..", "erpnext_enhancements");
const em = await import(pathToFileURL(path.join(APP, "public/js/estimating/estimate_math.js")).href);
const CASES = JSON.parse(fs.readFileSync(path.join(APP, "tests/data/estimate_math_cases.json"), "utf8"));

let failures = 0;
let checks = 0;
const test = (name, fn) => {
	try {
		fn();
		checks += 1;
		console.log(`ok   ${name}`);
	} catch (err) {
		failures += 1;
		console.log(`FAIL ${name}\n     ${err.message.split("\n").slice(0, 12).join("\n     ")}`);
	}
};

test("round_money matches the shared cases", () => {
	for (const [value, expected] of CASES.round_money) assert.equal(em.round_money(value), expected, String(value));
	for (const [value, expected] of CASES.round_money_1dp) assert.equal(em.round_money(value, 1), expected);
	assert.equal(em.round_money(2.1 * 2.45), 5.14);
});

test("parse_rate and phase_chain match the shared cases", () => {
	for (const [raw, expected] of CASES.parse_rate) assert.equal(em.parse_rate(raw), expected, String(raw));
	assert.throws(() => em.parse_rate("five"));
	for (const [number, chain] of CASES.phase_chain) assert.deepEqual(em.phase_chain(number), chain);
});

test("back-fill matches the shared cases", () => {
	for (const c of CASES.backfill) {
		const uc = em.backfill_unit_cost(c.price, c.qty, c.cost_type, c.rates);
		assert.equal(uc, c.unit_cost);
		assert.equal(em.price_line(c.qty, uc, c.cost_type, c.rates).amount, c.reprices_to);
	}
});

// Python's json writes 2.0 as 2.0 and JS reads it as 2, so compare as numbers, key by key.
const close = (got, want, where) => {
	if (typeof want === "number" || typeof want === "boolean") {
		assert.equal(got, want, where);
		return;
	}
	if (Array.isArray(want)) {
		assert.equal(got.length, want.length, `${where}.length`);
		want.forEach((w, i) => close(got[i], w, `${where}[${i}]`));
		return;
	}
	assert.deepEqual(Object.keys(got).sort(), Object.keys(want).sort(), `${where} keys`);
	for (const k of Object.keys(want)) close(got[k], want[k], `${where}.${k}`);
};

for (const c of CASES.estimates) {
	test(`price_estimate agrees with Python: ${c.name}`, () => {
		close(em.price_estimate(c.estimate, c.phases, c.lines), c.expect, c.name);
	});
}

// The editor (public/js/estimating/editor.js) touches frappe only when called, so node can import it.
const ed = await import(pathToFileURL(path.join(APP, "public/js/estimating/editor.js")).href);

test("the editor's phase labels are rules.DEFAULT_PHASE_LABELS", () => {
	const src = fs.readFileSync(path.join(APP, "estimating/rules.py"), "utf8");
	const block = src.split("DEFAULT_PHASE_LABELS = {")[1].split("}")[0];
	const py = {};
	for (const m of block.matchAll(/(\d+):\s*"([^"]*)"/g)) py[m[1]] = m[2];
	const js = Object.fromEntries(Object.entries(ed.DEFAULT_PHASE_LABELS).map(([k, v]) => [String(k), v]));
	assert.deepEqual(js, py);
});

test("phase_tree nests design stages under 100 and keeps unphased lines last", () => {
	const tree = ed.phase_tree([{ phase_number: 300 }], [{ phase_number: 120 }, { phase_number: 0 }, { phase_number: 500 }]);
	assert.deepEqual(tree, [
		{ number: 100, children: [120] },
		{ number: 300, children: [] },
		{ number: 500, children: [] },
		{ number: 0, children: [] },
	]);
	assert.deepEqual(ed.phase_tree([], []), [{ number: 0, children: [] }]);
});

test("the form script asks for the level the bundle exports, and calls only real exports", () => {
	const bundle = fs.readFileSync(path.join(APP, "public/js/estimate_editor.bundle.js"), "utf8");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	const version = Number(/const VERSION = (\d+);/.exec(bundle)[1]);
	const required = Number(/const REQUIRED_EDITOR_LEVEL = (\d+);/.exec(form)[1]);
	assert.equal(required, version);
	for (const m of form.matchAll(/ed\.(\w+)\(/g)) assert.equal(typeof ed[m[1]], "function", m[1]);
});

test("phases start folded: a short estimate opens whole, a long one only its first phase with work", () => {
	const tree = [
		{ number: 100, children: [120] },
		{ number: 300, children: [] },
		{ number: 500, children: [] },
	];
	const short = Array.from({ length: ed.OPEN_ALL_UNDER - 1 }, () => ({}));
	assert.deepEqual([...ed.initial_open(tree, short, {})].sort(), [100, 120, 300, 500]);
	const long = Array.from({ length: ed.OPEN_ALL_UNDER + 5 }, () => ({}));
	// a fresh estimate from a template: every phase needs a cost, only the first opens (with its parent)
	const allMissing = { 100: { missing_cost: 2 }, 120: { missing_cost: 1 }, 300: { missing_cost: 3 }, 500: { missing_cost: 4 } };
	assert.deepEqual([...ed.initial_open(tree, long, allMissing)], [100]);
	assert.deepEqual([...ed.initial_open(tree, long, { 100: { missing_cost: 1 }, 120: { missing_cost: 1 }, 500: { missing_cost: 2 } })].sort(), [100, 120]);
	// the real shape, through price_estimate (which rolls a stage's lines into its parent): phase 100
	// holds one costed line, the four design stages need costs, so 100 opens WITH 110, not alone
	const phases = [100, 110, 120, 130, 140, 300].map((n) => ({ phase_number: n }));
	const lines = [{ idx: 1, phase_number: 100, cost_type: "Labor", qty: 10, unit_cost: 50, uom: "h" }];
	for (const [i, n] of [110, 110, 120, 120, 130, 130, 140, 140, 300, 300, 300, 300, 300, 300, 300, 300].entries()) {
		lines.push({ idx: i + 2, phase_number: n, cost_type: "Labor", qty: 1, unit_cost: 0, uom: "h" });
	}
	const priced = em.price_estimate({}, phases, lines);
	const realTree = ed.phase_tree(phases, lines);
	assert.deepEqual([...ed.initial_open(realTree, lines, priced.phases)].sort(), [100, 110]);
	// a parent with a line of its own needing a cost opens alone
	lines[0].unit_cost = 0;
	const priced2 = em.price_estimate({}, phases, lines);
	assert.deepEqual([...ed.initial_open(realTree, lines, priced2.phases)], [100]);
	// everything priced: all folded
	assert.deepEqual([...ed.initial_open(tree, long, { 100: { missing_cost: 0 } })], []);
});

test("cost by type under Cost: Material and Labor always, the rest only when non-zero, summing to the cost", () => {
	const lines = [
		{ name: "a", cost_type: "Material", qty: 2, unit_cost: 100 },
		{ name: "b", cost_type: "Labor", qty: 10, unit_cost: 55 },
		{ name: "c", cost_type: "Subcontract", qty: 1, unit_cost: 0, sheet_price: 900 },
		{ name: "d", cost_type: "Expense", qty: 1, unit_cost: 40, by_others: 1 },
		{ name: "e", cost_type: "Equipment", qty: 1, unit_cost: 75.5 },
	];
	const doc = { tax_pct: 7, markup_material: 15, lines };
	const p = em.price_estimate(doc, [], lines);
	const byName = Object.fromEntries(lines.map((l, i) => [l.name, p.lines[i]]));
	const rows = ed.cost_breakdown({ doc }, byName);
	assert.deepEqual(rows.map(([t]) => t), ["Material", "Equipment", "Labor"], "no Subcontract (unpriced) or Expense (by others)");
	assert.equal(em.round_money(rows.reduce((s, [, a]) => s + a, 0)), p.totals.cost_amount);
	const empty = ed.cost_breakdown({ doc: { lines: [] } }, {});
	assert.deepEqual(empty, [["Material", 0], ["Labor", 0]]);
});

test("value streams: the editor's list is rules.STREAMS, and the band maps every job kind", () => {
	const rules = fs.readFileSync(path.join(APP, "estimating/rules.py"), "utf8");
	const py = [...rules.split("STREAMS = (")[1].split("\n)")[0].matchAll(/\("(\w+)", "([^"]+)"\)/g)].map((m) => [m[1], m[2]]);
	assert.deepEqual(ed.STREAMS, py);
	const json = JSON.parse(fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.json"), "utf8"));
	for (const [field, label] of ed.STREAMS) {
		const f = json.fields.find((x) => x.fieldname === field);
		assert.ok(f && f.fieldtype === "Check" && f.label === label, field);
		assert.ok(json.field_order.includes(field), field);
	}
	const tpl = JSON.parse(fs.readFileSync(path.join(APP, "estimating/doctype/estimate_template/estimate_template.json"), "utf8"));
	const options = tpl.fields.find((x) => x.fieldname === "value_stream").options.split("\n").filter(Boolean);
	assert.deepEqual(options.sort(), ed.STREAMS.map(([, n]) => n).sort());
});

const TEMPLATES = [
	{ value_stream: "Design", phases: [{ phase_number: 100, label: "Design and planning", scope_text: "Design." }, { phase_number: 110, label: "Predesign" }, { phase_number: 120, label: "Schematic design" }] },
	{ value_stream: "Build", phases: [{ phase_number: 100, label: "Design and planning", scope_text: "Plan check." }, { phase_number: 300, label: "Rough-in" }, { phase_number: 700, label: "Features and finishes" }] },
	{ value_stream: "Event", phases: [] },
];

test("ticking streams adds each phase once, the first stream's label and scope winning", () => {
	const rows = ed.stream_phases(["Design", "Build"], TEMPLATES);
	assert.deepEqual(rows.map((r) => r.phase_number), [100, 110, 120, 300, 700]);
	assert.equal(rows[0].scope_text, "Design.", "Design's 100 before Build's");
	assert.deepEqual(ed.stream_phases(["Event"], TEMPLATES), [], "an event adds no phase");
	const doc = { stream_build: 1, phases: [], lines: [] };
	assert.deepEqual(ed.stream_phase_changes(doc, TEMPLATES, "stream_build").add.map((r) => r.phase_number), [100, 300, 700]);
});

test("unticking takes away only that stream's phases that hold no line, and never a hand-added phase", () => {
	const doc = {
		stream_design: 0,
		stream_build: 1,
		phases: [
			{ phase_number: 100, label: "Design and planning", scope_text: "Design." },
			{ phase_number: 110, label: "Predesign" },
			{ phase_number: 120, label: "Schematic design" },
			{ phase_number: 300, label: "Rough-in" },
			{ phase_number: 700, label: "Features and finishes" },
			{ phase_number: 500, label: "Hand-added" },
		],
		lines: [{ phase_number: 120 }],
	};
	const { add, remove, rewrite } = ed.stream_phase_changes(doc, TEMPLATES, "stream_design");
	assert.deepEqual(add, []);
	// 110 goes; 120 holds a line; 100 is Build's too; 500 was added by hand
	assert.deepEqual(remove, [110]);
	// 100 stays, still as a template wrote it, so it takes Build's scope now Design is off
	assert.deepEqual(rewrite.map((r) => [r.phase_number, r.scope_text]), [[100, "Plan check."]]);
});

// The seeded templates, as stream_setup sends them, so a hand-added standard phase really collides.
const SEEDED = JSON.parse(fs.readFileSync(path.join(APP, "estimating/data/estimate_templates.json"), "utf8")).templates.map((t) => ({
	value_stream: t.value_stream,
	phases: (t.phases || []).map(([phase_number, label, scope_text]) => ({ phase_number, label, scope_text })),
}));
const seeded = (stream, n) => ed.stream_phases([stream], SEEDED).find((r) => r.phase_number === n);

test("streams on the seeded templates: a tick removes nothing, an untick only its own untouched empty phases", () => {
	// Custom Panel ticked, then + PHASE 300 by hand with its own scope
	const doc = { stream_custom_panel: 1, lines: [], phases: ed.stream_phases(["Custom Panel"], SEEDED) };
	doc.phases.push({ phase_number: 300, label: "Rough-in", scope_text: "Conduit to the vault." });
	doc.stream_product = 1;
	const tick = ed.stream_phase_changes(doc, SEEDED, "stream_product");
	assert.deepEqual([tick.add, tick.remove, tick.rewrite], [[], [], []], "ticking Product touches nothing");
	doc.stream_build = 1;
	const build = ed.stream_phase_changes(doc, SEEDED, "stream_build");
	assert.deepEqual(build.remove, [], "a tick never removes");
	assert.ok(!build.add.some((r) => r.phase_number === 300), "300 is there already");
	doc.phases.push(...build.add);
	// untick Build: its empty, untouched phases go; Custom Panel's and the hand-described 300 stay
	doc.stream_build = 0;
	const off = ed.stream_phase_changes(doc, SEEDED, "stream_build");
	assert.deepEqual(off.remove, [200, 400, 500]);
	// a phase with an override, or a line in a stage under it, stays too
	doc.stream_build = 1;
	doc.phases.find((p) => p.phase_number === 200).fee_override = "12";
	doc.lines.push({ phase_number: 410 });
	doc.stream_build = 0;
	assert.deepEqual(ed.stream_phase_changes(doc, SEEDED, "stream_build").remove, [500]);
});

test("a shared phase takes the first ticked stream's text, whatever the tick order, unless someone edited it", () => {
	const design = seeded("Design", 100);
	const build = seeded("Build", 100);
	assert.notEqual(design.scope_text, build.scope_text, "the seeded templates word 100 differently");
	// Build first, then Design: 100 moves to Design's wording, as if Design had been ticked first
	const doc = { stream_build: 1, stream_design: 1, lines: [], phases: [{ ...build }] };
	const tick = ed.stream_phase_changes(doc, SEEDED, "stream_design");
	assert.deepEqual(tick.rewrite.map((r) => r.scope_text), [design.scope_text]);
	// untick Design: back to Build's
	const both = { stream_build: 1, stream_design: 0, lines: [], phases: [{ ...design }] };
	assert.deepEqual(ed.stream_phase_changes(both, SEEDED, "stream_design").rewrite.map((r) => r.scope_text), [build.scope_text]);
	// edited by hand: left alone
	both.phases[0].scope_text = "Our own words.";
	assert.deepEqual(ed.stream_phase_changes(both, SEEDED, "stream_design").rewrite, []);
	assert.equal(ed.phase_untouched(both.phases[0], SEEDED), false);
});

test("the labor rate fills a Labor line on a type or code change, or a filled suggestion, never a sheet price", () => {
	const labor = { cost_type: "Labor", unit_cost: 0 };
	assert.equal(ed.labor_rate_fill(labor, "cost_type", false), true);
	assert.equal(ed.labor_rate_fill(labor, "cost_code", false), true);
	assert.equal(ed.labor_rate_fill(labor, "description", false), false, "a typo fix changes nothing");
	assert.equal(ed.labor_rate_fill(labor, "description", true), true, "a picked suggestion fills");
	assert.equal(ed.labor_rate_fill({ ...labor, sheet_price: 4800 }, "description", true), false, "sheet-priced");
	assert.equal(ed.labor_rate_fill({ ...labor, sheet_price: 4800 }, "cost_type", false), false, "sheet-priced");
	assert.equal(ed.labor_rate_fill({ cost_type: "Labor", unit_cost: 85 }, "cost_type", false), false, "has a cost");
	assert.equal(ed.labor_rate_fill({ cost_type: "Material", unit_cost: 0 }, "cost_code", false), false);
});

const SETUP = {
	suggestions: {
		100: [
			{ description: "Project management", cost_type: "Labor", cost_code: "LAB-PM", uom: "h", streams: ["Build", "Design"], uses: 9 },
			{ description: "Plan check and submittals", cost_type: "Labor", cost_code: "LAB-PM", uom: "h", streams: ["Build"], uses: 0 },
		],
		120: [{ description: "Schematic design", cost_type: "Labor", cost_code: "LAB-DESIGN", uom: "h", streams: ["Design"], uses: 2 }],
		700: [
			{ description: "Manifold materials", cost_type: "Material", cost_code: "22 5213.26", uom: "LS", streams: ["Build"], uses: 3 },
			{ description: "Start-up and training", cost_type: "Labor", cost_code: "01 7900", uom: "h", streams: [], uses: 5 },
		],
	},
};

test("suggestions: a phase's own first, then its parent's; empty text shows the top ones; typing searches", () => {
	assert.deepEqual(ed.suggestions_for(SETUP, 120, "", []).map((s) => s.description), ["Schematic design", "Project management", "Plan check and submittals"]);
	assert.deepEqual(ed.suggestions_for(SETUP, 700, "", []).map((s) => s.description), ["Start-up and training", "Manifold materials"]);
	assert.deepEqual(ed.suggestions_for(SETUP, 700, "", ["Build"]).map((s) => s.description), ["Manifold materials", "Start-up and training"], "the ticked streams' lines first");
	assert.deepEqual(ed.suggestions_for(SETUP, 700, "mani", []).map((s) => s.description), ["Manifold materials"]);
	assert.deepEqual(ed.suggestions_for(SETUP, 100, "man", []).map((s) => s.description), ["Project management"]);
	assert.deepEqual(ed.suggestions_for(SETUP, 700, "Manifold materials", []), [], "an exact match is not offered back");
	assert.deepEqual(ed.suggestions_for(SETUP, 500, "", []), [], "a phase with none offers none");
	assert.deepEqual(ed.suggestions_for({}, 100, "x", []), []);
	assert.equal(ed.suggestion_match(SETUP, 110, "project MANAGEMENT ").cost_code, "LAB-PM", "typed out in any case, from the parent phase");
	assert.equal(ed.suggestion_match(SETUP, 700, "manifold"), null);
});

test("templates add phases only: no checklist dialog, no Apply Template, a suggestion never overwrites a code", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	assert.ok(!/apply_template|tick what this job needs|data-act="template"/.test(src + form));
	assert.match(src, /if \(!hit \|\| String\(line\.cost_code \|\| ""\)\.trim\(\)\) return false;/);
});

test("a row's Markup names the labor burden and the use tax, so its figures add up", () => {
	const lines = [
		{ name: "l", cost_type: "Labor", qty: 10, unit_cost: 85 },
		{ name: "m", cost_type: "Material", qty: 1, unit_cost: 100 },
		{ name: "s", cost_type: "Subcontract", qty: 1, unit_cost: 100 },
	];
	const doc = { labor_burden_pct: 35, fee_pct: 10, tax_pct: 7.25, markup_material: 20, markup_subcontract: 10, lines };
	const p = em.price_estimate(doc, [], lines);
	const [labor, material, sub] = p.lines;
	assert.equal(ed.markup_text(lines[0], labor), "35% burden + 10%");
	assert.equal(labor.unit_price, em.round_money(85 * 1.35 * 1.1), "85 x 1.35 x 1.10 = 126.23");
	assert.equal(ed.markup_text(lines[1], material), "7.3% tax + 30%");
	assert.equal(ed.markup_text(lines[2], sub), "20%");
	assert.equal(ed.markup_text(lines[0], em.price_estimate({ fee_pct: 10 }, [], [lines[0]]).lines[0]), "10%", "no burden set");
	assert.equal(ed.COST_TYPE_LABELS.Subcontract, "Subcontractor");
});

test("both form scripts refuse to draw over a stylesheet that did not load", () => {
	const css = fs.readFileSync(path.join(APP, "public/css/estimate_editor.bundle.css"), "utf8");
	assert.match(css, /\.sf-est \{[^}]*--sf-est-css: 1;/);
	for (const file of ["estimating/doctype/estimate/estimate.js", "estimating/doctype/pay_application/pay_application.js"]) {
		const src = fs.readFileSync(path.join(APP, file), "utf8");
		assert.match(src, /getPropertyValue\("--sf-est-css"\)/, file);
		assert.match(src, /styles did not load/, file);
	}
});

test("a line row: one tag line, its editors in MORE, and no [PRICE] placeholder", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.ok(!src.includes("[PRICE]"));
	assert.match(src, /class="tagline" data-act="more"/);
	const sub = /<span class="sub">([^<]*)<\/span>/.exec(src);
	assert.ok(sub && sub[1].trim() === "${tagLine}", "the sub line holds only the tag line");
});

// The real rate-card handler against a stubbed form (top-level await, then plain asserts): the onload echo
// (rates already equal) asks nothing; a deliberate re-pick after typing asks; no rate typed copies silently.
const rateCalls = await (async () => {
	const src = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	const calls = [];
	let handlers = null;
	const card = { labor_rate: 58, markup_material: 15 };
	const saved = { frappe: globalThis.frappe, __: globalThis.__ };
	globalThis.__ = (s, a) => s.replace("{0}", (a || [])[0]);
	globalThis.frappe = {
		ui: { form: { on: (dt, h) => { if (dt === "Estimate" && h.rate_card) handlers = h; } } },
		db: { get_value: async () => ({ message: card }) },
		confirm: () => calls.push("confirm"),
		require: () => calls.push("copy"),
		model: { can_create: () => false },
	};
	try {
		new Function(src)();
		const frm = (doc) => ({ doc: Object.assign({ rate_card: "Standard" }, doc), fields_dict: {} });
		const out = {};
		for (const [label, doc] of [
			["equal", { labor_rate: 58, markup_material: 15 }],
			["typed", { labor_rate: 60, markup_material: 15 }],
			["empty", {}],
		]) {
			calls.length = 0;
			await handlers.rate_card(frm(doc));
			out[label] = [...calls];
		}
		out.source = src;
		return out;
	} finally {
		globalThis.frappe = saved.frappe;
		globalThis.__ = saved.__;
	}
})();

test("the rate-card handler decides by the rates, never by timing", () => {
	assert.ok(!/__rate_echo|__rates_from|RATE_ECHO_MS|Date\.now/.test(rateCalls.source), "no marker and no timer");
	assert.deepEqual(rateCalls.equal, [], "rates already equal: silent");
	assert.deepEqual(rateCalls.typed, ["confirm"], "typed rates differ: asks");
	assert.deepEqual(rateCalls.empty, ["copy"], "no rate typed: copies without asking");
});

test("a cost-code edit refreshes the tag line in place", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.match(src, /\["cost_type", "cost_code", "basis", "description"\]\.includes\(field\)\) refreshTag\(frm, line\)/);
	assert.match(src, /\.more \[data-field\]:not\(\[disabled\]\)"\)\) \|\| row\.querySelector\("\.tagline"\)/);
	assert.match(src, /el\.innerHTML = fresh\.firstElementChild\.innerHTML;/, "refreshTag keeps the node");
});

test("nothing typed reaches the page unescaped", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	for (const field of ["description", "cost_code", "uom", "label", "scope_text", "rate_card", "quotation"]) {
		const raw = new RegExp(`\\$\\{\\s*(line|l|p|row|frm\\.doc)\\.${field}\\s*\\}`);
		assert.ok(!raw.test(src), `${field} interpolated without esc()`);
	}
});

// The pay application's G703/G702 twin against the cases the Python engine wrote
// (tests/data/pay_app_math_cases.json): a total the editor shows must be the one the server stores.
const pm = await import(pathToFileURL(path.join(APP, "public/js/estimating/pay_app_math.js")).href);
const pe = await import(pathToFileURL(path.join(APP, "public/js/estimating/pay_app_editor.js")).href);
const PAY_CASES = JSON.parse(fs.readFileSync(path.join(APP, "tests/data/pay_app_math_cases.json"), "utf8")).cases;
test("the pay application twin matches every shared case", () => {
	for (const c of PAY_CASES) {
		const got = pm.price_application(c.schedule, c.application, c.lines, c.previous);
		assert.deepEqual(got, c.expected, c.name);
	}
});

test("release amounts match the Python engine's", () => {
	// the same inputs and answers as tests/test_pay_app_math.py TestRelease
	const L = (key, c, pct = 0) => ({ line_key: key, scheduled_value: c, this_period_pct: pct });
	const priced = pm.price_application(
		{ contract_sum: 10000, retainage_applies: 1, retainage_pct: 5, stored_retainage_pct: 5, steps: [] },
		{},
		[L("a", 6000), L("b", 3333.33), L("c", 666.67, 50)],
		{ a: { work: 6000, retainage_work: 300 }, b: { work: 3333.33, retainage_work: 166.67 } }
	).lines;
	assert.deepEqual(pm.release_amounts(priced, 100), { a: 300, b: 166.67, c: 16.67 });
	assert.deepEqual(pm.release_amounts(priced, 50), { a: 150, b: 83.34, c: 8.34 });
	assert.deepEqual(pm.release_amounts(priced, 100, true), { a: 300, b: 166.67, c: 0 });
});

test("a release application's percents are locked, and only accounting releases, never on a final", () => {
	const frm = (application_type, level1, extra = {}) => ({
		doc: {
			docstatus: 0,
			application_type,
			billing_context: JSON.stringify({ retainage_applies: 1, billing_mode: "Progress" }),
			...extra,
		},
		perm: [{ write: 1 }, level1 ? { write: 1 } : {}],
	});
	assert.equal(pe.row_editable(frm("Progress", false), {}), true);
	assert.equal(pe.row_editable(frm("Retainage Release", true), {}), false);
	assert.equal(pe.can_release(frm("Progress", true)), true);
	assert.equal(pe.can_release(frm("Progress", false)), false);
	assert.equal(pe.can_release(frm("Final", true)), false);
	assert.equal(pe.can_release(frm("Progress", true, { docstatus: 1 })), false);
});

test("the pay application form asks for the level its bundle exports, and calls only real exports", async () => {
	const bundle = fs.readFileSync(path.join(APP, "public/js/pay_app_editor.bundle.js"), "utf8");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/pay_application/pay_application.js"), "utf8");
	const version = Number(/const VERSION = (\d+);/.exec(bundle)[1]);
	const required = Number(/const REQUIRED_PAY_EDITOR_LEVEL = (\d+);/.exec(form)[1]);
	assert.equal(required, version);
	for (const m of form.matchAll(/ed\.(\w+)\(/g)) assert.equal(typeof pe[m[1]], "function", m[1]);
	// phases in number order, change orders last, a design stage under its hundred
	const g = pe.groups([{ phase_number: 500 }, { is_change_order: 1 }, { phase_number: 120 }, { phase_number: 0 }]);
	assert.deepEqual(
		g.map(([k]) => k),
		[0, 100, 500, "co"]
	);
});

test("nothing typed reaches the pay application page unescaped", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/pay_app_editor.js"), "utf8");
	for (const field of ["description", "item_no", "line_key", "name", "milestone"]) {
		const raw = new RegExp(`\\$\\{\\s*(line|l|row|frm\\.doc)\\.${field}\\s*\\}`);
		assert.ok(!raw.test(src), `${field} interpolated without esc()`);
	}
	assert.ok(!/href="\/app\//.test(src), "Desk links are /desk/");
});

// frm.save() at v16 swallows a server refusal and resolves anyway; the form stays dirty. Issue and New
// Revision must stop there, not issue from the stored version and reload over the unsaved edits.
const atest = async (name, fn) => {
	try {
		await fn();
		checks += 1;
		console.log(`ok   ${name}`);
	} catch (err) {
		failures += 1;
		console.log(`FAIL ${name}\n     ${err.message.split("\n").slice(0, 12).join("\n     ")}`);
	}
};
const fakeForm = (saveWorks) => {
	const calls = [];
	globalThis.__ = (s) => s;
	globalThis.frappe = {
		call: async (o) => (calls.push(o.method), { message: "SAL-QTN-0001" }),
		confirm: (m, yes) => (calls.push("confirm"), yes()),
		set_route: () => calls.push("set_route"),
		show_alert: () => {},
		utils: { escape_html: (s) => String(s) },
	};
	const frm = {
		__dirty: true,
		doc: { name: "EST-26-0001", revision: 1 },
		is_dirty() { return this.__dirty; },
		is_new() { return false; },
		save: async () => { calls.push("save"); if (saveWorks) frm.__dirty = false; },
		reload_doc: async () => calls.push("reload"),
	};
	return { frm, calls };
};

await atest("Issue stops when the save fails, and goes on when it works", async () => {
	let { frm, calls } = fakeForm(false);
	await ed.issue(frm);
	assert.deepEqual(calls, ["save"]);
	({ frm, calls } = fakeForm(true));
	await ed.issue(frm);
	assert.deepEqual(calls, ["save", "erpnext_enhancements.api.estimating.issue_quotation", "reload"]);
});

await atest("New Revision stops when the save fails, and goes on when it works", async () => {
	let { frm, calls } = fakeForm(false);
	await ed.new_revision(frm);
	assert.deepEqual(calls, ["save"]);
	({ frm, calls } = fakeForm(true));
	await ed.new_revision(frm);
	await new Promise((r) => setTimeout(r, 0));
	assert.deepEqual(calls, ["save", "confirm", "erpnext_enhancements.api.estimating.new_revision", "set_route"]);
});

console.log(`\n${checks} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
