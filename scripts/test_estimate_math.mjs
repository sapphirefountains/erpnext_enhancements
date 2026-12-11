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
import crypto from "node:crypto";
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

test("factor_pct matches the shared cases, and a multiplier prices like the percent it adds", () => {
	for (const [raw, expected] of CASES.factor_pct) assert.equal(em.factor_pct(raw), expected, String(raw));
	assert.equal(em.pct_factor(35), 1.35);
	assert.equal(em.pct_factor(6), 1.06);
	assert.throws(() => em.factor_pct("x1.5"));
	const lines = [{ phase_number: 100, cost_type: "Labor", qty: 10, unit_cost: 85, cost_code: "13-100-L" }];
	const r = em.price_estimate({ labor_burden_factor: 1.46, insurance_factor: 1.06, fee_pct: 10 }, [{ phase_number: 100 }], lines);
	assert.equal(r.lines[0].burden_pct, 46);
	assert.equal(r.lines[0].insurance_pct, 6);
	assert.equal(r.lines[0].cost_amount, 1241);
	for (const v of [null, 0, 1]) assert.equal(em.price_estimate({ labor_burden_factor: v, insurance_factor: v }, [{ phase_number: 100 }], lines).lines[0].amount, 850);
});

test("factor_problem refuses a percent and holds each band, word for word with Python", () => {
	for (const [name, raw] of [
		["labor_burden_factor", 1.6], ["labor_burden_factor", 3], ["labor_burden_factor", "2"],
		["insurance_factor", 1.06], ["insurance_factor", 1.25], ["insurance_override", " 1.05 "],
		["insurance_factor", 0], ["insurance_factor", null], ["insurance_override", ""], ["insurance_factor", 1],
	]) assert.equal(em.factor_problem(name, raw), null, `${name} ${raw}`);
	for (const [name, raw, words] of [
		["insurance_override", "3%", "3% is a percent. Insurance is a multiplier: type 1.02 for 2%"],
		["insurance_factor", 2, "2 is outside the band. Insurance is a multiplier: type 1.02 for 2% (from 1.00 to 1.25"],
		["insurance_factor", 1.3, "outside the band"],
		["labor_burden_factor", 40, "40 is outside the band. The labor burden is a multiplier: type 1.50 for 50% (from 1.00 to 3.00"],
		["labor_burden_factor", "35%", "35% is a percent"],
		["insurance_override", "abc", "abc is not a number"],
		["insurance_factor", 0.9, "outside the band"],
	]) assert.ok((em.factor_problem(name, raw) || "").includes(words), `${name} ${raw}: ${em.factor_problem(name, raw)}`);
	const ed = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	assert.match(ed, /em\.factor_problem\(field, value\)/, "the editor checks an insurance override as it is typed");
	assert.match(form, /factor_problem\(/, "the form checks the two multipliers as they are typed");
});

test("factor_problem refuses what Python refuses, and a message never rounds a value into the band", () => {
	for (const raw of [true, false, NaN, Infinity, "0x1", "0b11", "1_000", "\uff11.1", "inf", "1.2.3", {}]) {
		assert.ok((em.factor_problem("insurance_factor", raw) || "").includes("is not a number"), String(raw));
	}
	assert.ok(em.factor_problem("insurance_factor", 1.250004).includes("1.250004 is outside the band"));
	assert.ok(em.factor_problem("insurance_factor", 1e6).includes("1000000 is outside the band"));
	assert.ok(em.factor_problem("insurance_factor", "1.2500001").includes("1.2500001 is outside the band"));
	for (const raw of ["0x1", "1_000", "\uff15"]) assert.throws(() => em.parse_rate(raw), String(raw));
	assert.deepEqual([2.0, 2, 1.25, 7.25, 1e6].map(em.shown), ["2", "2", "1.25", "7.25", "1000000"]);
});

test("factor_readout says what a multiplier adds, word for word with Python", () => {
	for (const [name, raw, said] of [
		["insurance_factor", 1.2, "= 20% added"], ["insurance_factor", "1.06", "= 6% added"],
		["labor_burden_factor", 1.35, "= 35% added"], ["labor_burden_factor", "1.0725", "= 7.25% added"],
		["insurance_factor", 1, "= none"], ["insurance_factor", 0, "= none"], ["insurance_override", "", ""],
		["insurance_factor", null, ""], ["insurance_factor", 2, ""], ["insurance_override", "2%", ""],
	]) assert.equal(em.factor_readout(name, raw), said, `${name} ${raw}`);
	const ed = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	assert.match(ed, /class="est-readout"/, "the editor shows the readout beside an insurance override");
	assert.match(ed, /showReadout\(e\.target\)/, "and updates it as it is typed");
	assert.match(form, /ed\.watch_factor_fields\(frm\)/, "the form shows it under both multipliers, from the bundle's shared code");
	assert.match(ed, /\$input\.on\("input\.sf_factor"/, "from the raw text, before ControlFloat parses a %");
	assert.match(form, /phase_handlers\.insurance_override = /, "the Phase totals grid checks its override as typed");
	assert.match(form, /line_handlers\.insurance_override = /, "and so does the Lines grid");
	assert.ok(!/show_alert\(\{ message: problem/.test(ed + form), "an alert never shows typed text unescaped");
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

const LABEL_CASES = JSON.parse(fs.readFileSync(path.join(APP, "tests/data/phase_label_cases.json"), "utf8"));

test("phase labels: the editor's twin agrees with rules.py on the shared cases", () => {
	for (const [label, words] of LABEL_CASES.words) assert.deepEqual(ed.phase_words(label), words, label);
	for (const [a, b, score] of LABEL_CASES.scores) {
		assert.equal(ed.label_score(a, b), score, `${a} / ${b}`);
		assert.equal(ed.label_score(b, a), score, "no direction");
	}
	for (const [a, b, same] of LABEL_CASES.same_word) assert.equal(ed.same_word(a, b), same, `${a} / ${b}`);
	for (const [a, b, sameNumber, want] of LABEL_CASES.matches) {
		assert.equal(ed.labels_match(a, b, sameNumber), want, `${a} / ${b} / ${sameNumber}`);
		assert.equal(ed.labels_match(b, a, sameNumber), want, "no direction");
	}
});

// The Design template's stages as stream_setup sends them: each seen under its own label, most coded to the
// catalog's one-word "Design" (the PR #1595 review probed 120 and got 130's lines too).
const STAGES = {
	suggestions: {
		100: [{ description: "Project management", code_title: "Project Management", phases: ["Design and planning"], streams: ["Design"], uses: 0 }],
		110: [{ description: "Site visit, program and budget", code_title: "Design", phases: ["Predesign"], streams: ["Design"], uses: 0 }],
		120: [{ description: "Concept sketches", code_title: "Design", phases: ["Schematic design"], streams: ["Design"], uses: 0 }],
		130: [{ description: "Pump sizing calc", code_title: "Design", phases: ["Design development"], streams: ["Design"], uses: 0 }],
		140: [{ description: "Construction documents", code_title: "Design", phases: ["Construction documents"], streams: ["Design"], uses: 0 }],
		500: [{ description: "Water treatment equipment", code_title: "Fountain Water Treatment Equipment", phases: ["Mechanical room"], streams: ["Build"], uses: 0 }],
	},
};

test("default labels keep each stage to its own lines and its parent's, as before the labels counted", () => {
	const own = { 110: "Site visit, program and budget", 120: "Concept sketches", 130: "Pump sizing calc", 140: "Construction documents" };
	for (const [n, mine] of Object.entries(own)) {
		const got = ed.suggestions_for(STAGES, Number(n), "", []).map((s) => s.description);
		assert.deepEqual(got, [mine, "Project management"], `phase ${n}`);
	}
	assert.deepEqual(ed.suggestions_for(STAGES, 100, "", []).map((s) => s.description), ["Project management"]);
	// One shared word is a rename under one number, not across two: "Mechanical and electrical" at 400 is not
	// the template's 500 mechanical room, but a 500 renamed to it still is.
	assert.deepEqual(ed.suggestions_for(STAGES, 400, "", [], { 400: "Mechanical and electrical" }), []);
	assert.deepEqual(
		ed.suggestions_for(STAGES, 500, "", [], { 500: "Mechanical and electrical" }).map((s) => s.description),
		["Water treatment equipment"]
	);
	// A code title names a phase under another number only when it holds every word of the label.
	assert.equal(ed.title_names("Schematic design", "Design", false), false);
	assert.equal(ed.title_names("Lighting", "Lighting control devices", false), true);
	assert.equal(ed.title_names("Controls and electrical", "Instrumentation and Control for Electrical Systems", false), true);
	assert.equal(ed.title_names("Electrical and controls", "Electrical Cabinets and Enclosures", true), true, "same number: half will do");
});

// As stream_setup sends them since the 2026-12-10 meeting: each with the labels it was seen under.
const LABELLED = {
	suggestions: {
		500: [
			{ description: "Water treatment equipment", cost_type: "Equipment", cost_code: "22 5219", code_title: "Fountain water treatment", streams: ["Build"], phases: ["Mechanical room"], uses: 0 },
			{ description: "Fountain pumps", cost_type: "Equipment", cost_code: "22 5216", code_title: "Fountain pumps", streams: ["Build"], phases: ["Mechanical room"], uses: 0 },
		],
		600: [
			{ description: "Control panel enclosure", cost_type: "Material", cost_code: "26 2716", code_title: "Electrical cabinets and enclosures", streams: ["Build"], phases: ["Controls and electrical"], uses: 0 },
			{ description: "Wiring connections", cost_type: "Material", cost_code: "26 0583", code_title: "Wiring connections", streams: ["Build"], phases: ["Controls and electrical"], uses: 0 },
		],
	},
};

test("suggestions follow the phase's name, not its number (the 2026-12-10 meeting)", () => {
	// The demo estimate renamed 500 to "Electrical and controls"; the Build template's 500 is the mechanical room.
	const renamed = ed.phase_labels([
		{ phase_number: 400, label: "Mechanical" },
		{ phase_number: 500, label: "Electrical and controls" },
	]);
	const at500 = ed.suggestions_for(LABELLED, 500, "", ["Build"], renamed).map((s) => s.description);
	assert.deepEqual(at500, ["Control panel enclosure", "Wiring connections"]);
	assert.deepEqual(ed.suggestions_for(LABELLED, 400, "", ["Build"], renamed).map((s) => s.description), ["Fountain pumps", "Water treatment equipment"]);
	// An estimate that kept the template's names (or none) gets the template's 500 lines, as before.
	const kept = ed.phase_labels([{ phase_number: 500, label: "" }]);
	assert.deepEqual(ed.suggestions_for(LABELLED, 500, "", [], kept).map((s) => s.description), ["Fountain pumps", "Water treatment equipment"]);
	assert.deepEqual(ed.suggestions_for(LABELLED, 500, "", [], undefined).map((s) => s.description), ["Fountain pumps", "Water treatment equipment"]);
	// Typing one out fills from the best fit; one that fits no phase here still fills (one name, one thing).
	assert.equal(ed.suggestion_match(LABELLED, 500, "wiring CONNECTIONS", renamed).cost_code, "26 0583");
	assert.equal(ed.suggestion_match(LABELLED, 500, "water treatment equipment", renamed).cost_code, "22 5219");
	// A code's catalog title carries a suggestion when no label matches.
	const titled = { suggestions: { 900: [{ description: "Lighting controller", cost_code: "26 0923", code_title: "Lighting control devices", phases: ["Show control"], streams: [], uses: 0 }] } };
	assert.deepEqual(ed.suggestions_for(titled, 600, "", [], { 600: "Lighting" }).map((s) => s.description), ["Lighting controller"]);
	assert.deepEqual(ed.suggestions_for(titled, 600, "", [], { 600: "Plumbing" }), []);
	// A phase-0 line takes only phase-0 suggestions, and a phased line never does.
	const event = { suggestions: { 0: [{ description: "Fountain rental", phases: [], streams: [], uses: 1 }] } };
	assert.deepEqual(ed.suggestions_for(event, 0, "", []).map((s) => s.description), ["Fountain rental"]);
	assert.deepEqual(ed.suggestions_for(event, 500, "", [], renamed), []);
});

test("a decided change order request is frozen like a superseded revision, with its own banner", () => {
	for (const status of ["Superseded", "Approved", "Not Approved"]) assert.equal(ed.frozen({ status }), true, status);
	for (const status of ["Draft", "Issued", "Accepted"]) assert.equal(ed.frozen({ status }), false, status);
	const saved = globalThis.frappe;
	globalThis.frappe = { utils: { escape_html: (t) => String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") } };
	try {
		assert.match(ed.decided_banner({ status: "Approved", change_order: "PRJ-1-CO-001" }), /href="\/desk\/change-order\/PRJ-1-CO-001"/);
		assert.match(ed.decided_banner({ status: "Approved", change_order: "<x>" }), /&lt;x&gt;/);
		assert.match(ed.decided_banner({ status: "Not Approved" }), /new revision/);
		assert.equal(ed.decided_banner({ status: "Issued" }), "");
	} finally {
		globalThis.frappe = saved;
	}
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	const list = (text) => JSON.parse(text.match(/const FROZEN_STATUSES = (\[[^\]]*\]);/)[1]);
	assert.deepEqual(list(form), list(src), "the form and the editor freeze the same statuses");
	assert.match(form, /decide_change_order_request/);
	assert.match(form, /\["Superseded", "Approved"\]\.includes\(frm\.doc\.status\)/, "New Revision stays for a Not Approved request");
});

test("a custom line shows its review on the tag line, and a reviewer gets the action", () => {
	assert.match(ed.review_chip("Needs Review"), /sf-chip--warn[^>]*>custom: needs review</);
	assert.match(ed.review_chip("Approved One-off"), />custom: one-off</);
	assert.equal(ed.review_chip("Added to Catalog"), "", "a catalog line is not custom any more");
	assert.equal(ed.review_chip(""), "");
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.match(src, /review_offered\(state\(frm\)\.setup, frm\.doc\.status, line\.review_status\)/);
	assert.match(src, /else if \(act === "review"\) reviewLine\(frm, btn\.dataset\.row\);/);
	assert.match(src, /api\.estimating\.review_custom_line/);
});

test("a flag left from when the review was on keeps its action after the switch goes off", () => {
	const on = { review: { enabled: true, can_review: true } };
	const off = { review: { enabled: false, can_review: true } };
	assert.equal(ed.review_offered(on, "Draft", "Needs Review"), true);
	assert.equal(ed.review_offered(off, "Draft", "Needs Review"), true, "the switch decides flagging, not settling");
	assert.equal(ed.review_chip("Needs Review") !== "", true, "and its chip stays, so the button is where it is");
	assert.equal(ed.review_offered(off, "Not Approved", "Needs Review"), true, "the server refuses only superseded");
	assert.equal(ed.review_offered(off, "Superseded", "Needs Review"), false, "the newest revision is reviewed");
	assert.equal(ed.review_offered({ review: { enabled: true, can_review: false } }, "Draft", "Needs Review"), false);
	for (const status of ["", "Approved One-off", "Added to Catalog"]) {
		assert.equal(ed.review_offered(on, "Draft", status), false, `nothing to settle on ${status || "a blank line"}`);
	}
	assert.equal(ed.review_offered(undefined, "Draft", "Needs Review"), false, "no setup yet, no button");
	assert.equal(ed.review_offered({}, "Draft", "Needs Review"), false, "a server older than the review sends none");
	const api = fs.readFileSync(path.join(APP, "api/estimating.py"), "utf8");
	const body = api.slice(api.indexOf("def review_custom_line("), api.indexOf("def _add_to_template("));
	const code = body.replace(/"""[\s\S]*?"""/g, "").replace(/#.*$/gm, "");
	assert.doesNotMatch(code, /_review_on\(\)/, "the server's twin does not ask the switch either");
	assert.match(code, /rules\.REVIEW_NEEDED/, "its own Needs Review is the gate");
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
	const doc = { labor_burden_factor: 1.35, fee_pct: 10, tax_pct: 7.25, markup_material: 20, markup_subcontract: 10, lines };
	const p = em.price_estimate(doc, [], lines);
	const [labor, material, sub] = p.lines;
	assert.equal(ed.markup_text(lines[0], labor), "burden ×1.35 + 10%");
	assert.equal(labor.unit_price, em.round_money(85 * 1.35 * 1.1), "85 x 1.35 x 1.10 = 126.23");
	assert.equal(ed.markup_text(lines[1], material), "7.3% tax + 30%");
	assert.equal(ed.markup_text(lines[2], sub), "20%");
	assert.equal(ed.markup_text(lines[0], em.price_estimate({ fee_pct: 10 }, [], [lines[0]]).lines[0]), "10%", "no burden set");
	assert.equal(ed.COST_TYPE_LABELS.Subcontract, "Subcontractor");
	assert.deepEqual([null, 0, 1, 1.6, "1.06"].map(ed.factor_text), ["1.00", "1.00", "1.00", "1.60", "1.06"]);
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

test("a cost-code or activity edit refreshes the tag line in place", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.match(src, /\["cost_type", "cost_code", "activity_code", "basis", "description"\]\.includes\(field\)\) refreshTag\(frm, line\)/);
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

// The Fountain Cost Codes activity code (choice C1-B of docs/fountain-cost-codes.md): the editor's twins against
// quality/cost_codes.py and the cases rules.py answers in tests/test_estimating_rules.py.
const COST_CODES_PY = fs.readFileSync(path.join(APP, "quality/cost_codes.py"), "utf8");
const ACTIVITY_CASES = JSON.parse(fs.readFileSync(path.join(APP, "tests/data/activity_code_cases.json"), "utf8"));

test("the editor's activity list is cost_codes.ACTIVITY_CODES, and only 970 is refused", () => {
	const block = COST_CODES_PY.split("ACTIVITY_CODES = (")[1].split("\n)\n")[0];
	const py = [...block.matchAll(/"code": "(\d{3})",\s*"title": "([^"]*)"/g)].map((m) => [m[1], m[2]]);
	assert.equal(py.length, 18);
	assert.deepEqual(ed.ACTIVITY_CODES, py);
	const refused = [...block.matchAll(/"code": "(\d{3})",[\s\S]*?"on_estimate": (\d)/g)].filter((m) => m[2] === "0").map((m) => m[1]);
	assert.deepEqual(ed.REFUSED_ACTIVITIES, refused);
	assert.deepEqual(refused, ["970"]);
});

// Review of #1598: the activity list travels in the bundle, so a tab open across a deploy keeps the list it
// loaded. The form script's level check is what sends that tab to "Reload this page", and it only works if the
// level moves with the list. Changed the list? Bump VERSION in estimate_editor.bundle.js and
// REQUIRED_EDITOR_LEVEL in both form scripts, then set both pins below to the new list's digest and level.
const ACTIVITY_LIST_PIN = { digest: "1c719ec720f34bba", level: 6 };

test("the activity list is pinned to the editor level, so a changed list sends an old tab to reload", () => {
	const digest = crypto
		.createHash("sha256")
		.update(JSON.stringify([ed.ACTIVITY_CODES, ed.REFUSED_ACTIVITIES]))
		.digest("hex")
		.slice(0, 16);
	const bundle = fs.readFileSync(path.join(APP, "public/js/estimate_editor.bundle.js"), "utf8");
	const version = Number(/const VERSION = (\d+);/.exec(bundle)[1]);
	assert.equal(digest, ACTIVITY_LIST_PIN.digest, "the activity list changed: bump the editor level, then the pin");
	assert.ok(version >= ACTIVITY_LIST_PIN.level, "the bundle's level is below the one the activity list was pinned at");
});

test("the activity twins answer the shared cases word for word with rules.py", () => {
	for (const [raw, want] of ACTIVITY_CASES.normalize) assert.equal(ed.normalize_activity(raw), want, String(raw));
	for (const [code, want] of ACTIVITY_CASES.problem) assert.equal(ed.activity_problem(code), want, code);
	for (const [code, want] of ACTIVITY_CASES.title) assert.equal(ed.activity_title(code), want, code);
	for (const [activity, type, want] of ACTIVITY_CASES.combined) {
		assert.equal(ed.activity_cost_code(activity, type), want, `${activity} ${type}`);
	}
	// The note reads the cost_codes endpoint's rows; build them from the catalog the way rules.code_options does.
	const titles = {};
	for (const m of COST_CODES_PY.matchAll(/"cost_code": "([^"]+)",\s*"code_title": "([^"]*)"/g)) titles[m[1]] = m[2];
	for (const m of COST_CODES_PY.matchAll(/"resource_code": "([^"]+)",\s*"title": "([^"]*)"/g)) titles[m[1]] = m[2];
	const homes = COST_CODES_PY.split("HOME_ACTIVITY = {")[1].split("\n}")[0];
	const codes = [...homes.matchAll(/"([^"]+)": (?:"(\d{3})"|None)/g)].map((m) => ({ code: m[1], title: titles[m[1]], activity: m[2] || null }));
	assert.ok(codes.length > 80 && codes.every((c) => c.title), "every home has a catalog title");
	for (const [code, activity, want] of ACTIVITY_CASES.note) {
		assert.equal(ed.code_activity_note(code, activity, codes), want, `${code} in ${activity}`);
	}
});

test("a line's cost type reads Labor (L), Expense reads Other (O); blank activities are counted, never required", () => {
	assert.equal(ed.cost_type_text("Labor"), "Labor (L)");
	assert.equal(ed.cost_type_text("Expense"), "Other (O)");
	assert.equal(ed.cost_type_text(""), "");
	assert.equal(ed.cost_type_text("Odd"), "Odd");
	const lines = [
		{ activity_code: "600" },
		{ activity_code: "" },
		{ activity_code: null },
		{ activity_code: "50" },
		{ activity_code: "", by_others: 1 },
	];
	assert.equal(ed.missing_activity(lines), 2);
	assert.equal(ed.missing_activity([]), 0);
	assert.equal(ed.missing_activity(undefined), 0);
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.match(src, /data-field="activity_code"/, "the line row has an activity picker");
	assert.match(src, /missing_activity\(frm\.doc\.lines\)/, "the readiness card counts the gaps");
	assert.ok(!/activity_code[^\n]*reqd/.test(src), "never required");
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

test("a billing group keeps the schedule's own phase label, never the default one", () => {
	const lines = [
		{ phase_number: 210, phase_label: "Site preparation" },
		{ phase_number: 300, phase_label: "" },
		{ phase_number: 100, phase_label: "Design" },
		{ phase_number: 0, phase_label: "Unphased" },
		{ is_change_order: 1, phase_number: 500, phase_label: "Not a group label" },
	];
	const fallback = { 300: "Wet rough-in", 800: "Maintenance" };
	const labels = pe.group_labels(lines, fallback);
	const saved = globalThis.__;
	globalThis.__ = (s, a) => s.replace("{0}", (a || [])[0]);
	try {
		assert.equal(pe.group_title(200, labels), "200 Site preparation");
		assert.equal(pe.group_title(300, labels), "300 Wet rough-in", "a blank stored label falls back to the schedule's");
		assert.equal(pe.group_title(100, labels), "100 Design");
		assert.equal(pe.group_title(800, labels), "800 Maintenance");
		assert.equal(pe.group_title(500, labels), `500 ${ed.DEFAULT_PHASE_LABELS[500]}`, "a change order's label never names a group");
		assert.equal(pe.group_title(400, {}), `400 ${ed.DEFAULT_PHASE_LABELS[400]}`);
		assert.equal(pe.group_title("co", labels), "Change orders");
	} finally {
		globalThis.__ = saved;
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

// ---- A3, the owner's review of 2026-12-08: revisions, the quotation preview, the visible Issue button, and
// the quotation line that shows its phase instead of "EST-SCOPE: <phase>".

test("revisions: only a superseded revision moves, to a readable newer one, and never after a pick", () => {
	const chain = { latest: "E3", revisions: [{ name: "E1" }, { name: "E2" }, { name: "E3" }] };
	assert.equal(ed.latest_to_open({ name: "E1", status: "Superseded" }, chain, false), "E3");
	assert.equal(ed.latest_to_open({ name: "E1", status: "Superseded" }, chain, true), null, "picked on purpose");
	assert.equal(ed.latest_to_open({ name: "E3", status: "Draft" }, chain, false), null);
	assert.equal(ed.latest_to_open({ name: "E2", status: "Issued" }, chain, false), null, "only Superseded moves");
	const hidden = { latest: "E3", revisions: [{ name: "E1" }, { name: "E2" }] };
	assert.equal(ed.latest_to_open({ name: "E1", status: "Superseded" }, hidden, false), null, "unreadable latest");
	assert.equal(ed.has_revisions({ status: "Draft" }), false);
	assert.equal(ed.has_revisions({ status: "Superseded" }), true);
	assert.equal(ed.has_revisions({ status: "Draft", previous_revision: "E1" }), true);
	// The PR #1595 review: a turned-down revision 1 that was revised showed no list and no way on.
	assert.equal(ed.has_revisions({ status: "Not Approved" }), true);
	assert.equal(ed.latest_to_open({ name: "E1", status: "Not Approved" }, chain, false), "E3", "revised after it was turned down");
	assert.equal(
		ed.latest_to_open({ name: "E3", status: "Not Approved" }, chain, false),
		null,
		"turned down and not revised yet: it is the latest"
	);
	assert.equal(
		ed.revision_label({ revision: 2, status: "Superseded", transaction_date: "2026-12-01" }),
		"Revision 2 · Superseded · 2026-12-01"
	);
});

await atest("follow_latest replaces the route, so Back never lands on the old revision", async () => {
	const calls = [];
	globalThis.__ = (s, a) => (a ? s.replace("{0}", a[0]) : s);
	const store = {};
	globalThis.window = globalThis.window || globalThis;
	globalThis.sessionStorage = { getItem: (k) => store[k] || null, setItem: (k, v) => (store[k] = v) };
	// Each opening by a link or set_route is a new history entry: state null until the page stamps it.
	const history = { state: null, replaceState(s) { this.state = s; } };
	globalThis.window.history = history;
	let route = ["Form", "Estimate", "E1"];
	globalThis.frappe = {
		route_flags: {},
		get_route: () => route,
		call: async (o) => (
			calls.push(o.method),
			{ message: { latest: "E2", revisions: [{ name: "E1", revision: 1 }, { name: "E2", revision: 2 }] } }
		),
		set_route: (...a) => calls.push(["set_route", frappe.route_flags.replace_route, ...a]),
		show_alert: () => calls.push("alert"),
	};
	const frm = { doc: { name: "E1", status: "Superseded", modified: "m1" }, is_new: () => false };
	await ed.follow_latest(frm);
	assert.deepEqual(calls, [
		"erpnext_enhancements.api.estimating.revisions",
		["set_route", true, "Form", "Estimate", "E2"],
		"alert",
	]);
	calls.length = 0;
	await ed.follow_latest(frm);
	assert.deepEqual(calls, [], "once per opening, not on every refresh");

	// The same Form object shows E2, then E1 again from a list (a new entry): it follows again.
	frm.doc = { name: "E2", status: "Draft", modified: "m2" };
	route = ["Form", "Estimate", "E2"];
	history.state = null;
	await ed.follow_latest(frm);
	frm.doc = { name: "E1", status: "Superseded", modified: "m1" };
	route = ["Form", "Estimate", "E1"];
	history.state = null;
	calls.length = 0;
	await ed.follow_latest(frm);
	assert.deepEqual(calls[1], ["set_route", true, "Form", "Estimate", "E2"], "a second opening follows too");

	// Back or Forward onto an entry already shown (it carries the stamp): no redirect.
	frm.doc = { name: "E2", status: "Draft", modified: "m2" };
	history.state = null;
	await ed.follow_latest(frm);
	frm.doc = { name: "E1", status: "Superseded", modified: "m1" };
	history.state = { sf_estimate_seen: "E1" };
	calls.length = 0;
	await ed.follow_latest(frm);
	assert.deepEqual(calls, [], "Back keeps the old revision in view");

	// The user left (a list, say) before the request came back: their page is not replaced.
	frm.doc = { name: "E2", status: "Draft", modified: "m2" };
	history.state = null;
	await ed.follow_latest(frm);
	frm.doc = { name: "E1", status: "Superseded", modified: "m1" };
	history.state = null;
	route = ["List", "Estimate"];
	calls.length = 0;
	await ed.follow_latest(frm);
	assert.deepEqual(calls, ["erpnext_enhancements.api.estimating.revisions"], "no set_route over the list");
});

await atest("New Revision marks the old one picked and drops its stale copy, so Back shows it frozen", async () => {
	const calls = [];
	const store = {};
	globalThis.window = globalThis.window || globalThis;
	globalThis.window.sessionStorage = { getItem: (k) => store[k] || null, setItem: (k, v) => (store[k] = v) };
	globalThis.__ = (s) => s;
	globalThis.frappe = {
		call: async () => ({ message: "E2" }),
		confirm: (m, yes) => yes(),
		set_route: async (...a) => calls.push(["set_route", ...a]),
		model: { remove_from_locals: (dt, name) => calls.push(["remove", dt, name]) },
	};
	const frm = { doc: { name: "E1", revision: 1 }, is_dirty: () => false, is_new: () => false };
	await ed.new_revision(frm);
	await new Promise((r) => setTimeout(r, 0));
	assert.deepEqual(calls, [["set_route", "Form", "Estimate", "E2"], ["remove", "Estimate", "E1"]]);
	assert.equal(store["sf_estimate_revision_picked:E1"], "1");
});

test("the Revision list opens a pick only on OPEN, and Preview needs Quotation read, Issue create", () => {
	const src = fs.readFileSync(path.join(APP, "public/js/estimating/editor.js"), "utf8");
	assert.match(src, /data-act="rev-go">OPEN<\/button>/);
	assert.doesNotMatch(src, /dataset\.rev\) open_revision/, "a change on the select never navigates");
	globalThis.frappe = { model: { can_read: (dt) => dt === "Quotation", can_create: () => false } };
	assert.equal(ed.can_quote("read"), true);
	assert.equal(ed.can_quote("create"), false);
	globalThis.frappe = { model: { can_read: () => false, can_create: () => false } };
	assert.equal(ed.can_quote("read"), false, "an estimator alone");
	const form = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	assert.match(form, /frappe\.model\.can_read\("Quotation"\)\) \{\n\t+frm\.add_custom_button\(__\("Preview Quotation"\)/);
});

await atest("Preview saves an edited estimate first, and writes the print into a sandboxed frame", async () => {
	const calls = [];
	let dialog = null;
	const frame = {};
	const wrap = { innerHTML: "", querySelector: () => frame };
	globalThis.__ = (s) => s;
	globalThis.frappe = {
		model: { can_read: () => true, can_create: () => true },
		call: async (o) => (calls.push(o.method), { message: { html: "<html>Q</html>", warnings: ["1 Pump"] } }),
		utils: { escape_html: (s) => String(s) },
		ui: {
			Dialog: function (opts) {
				dialog = this;
				this.opts = opts;
				this.fields_dict = { body: { $wrapper: { get: () => wrap } } };
				this.show = () => calls.push("show");
				this.hide = () => calls.push("hide");
			},
		},
	};
	let saved = false;
	const frm = {
		__estimate_editable: true,
		doc: { name: "EST-26-0001" },
		is_dirty: () => !saved,
		is_new: () => false,
		save: async () => (calls.push("save"), (saved = true)),
	};
	await ed.preview(frm);
	assert.deepEqual(calls, ["save", "erpnext_enhancements.api.estimating.preview_quotation", "show"]);
	assert.match(wrap.innerHTML, /<iframe[^>]* sandbox[ >]/);
	assert.match(wrap.innerHTML, /1 Pump/);
	assert.equal(frame.srcdoc, "<html>Q</html>");
	assert.equal(dialog.opts.primary_action_label, "Issue Quotation");
});

test("the form keeps Issue Quotation in view, offers the preview, and the editor level is at least 5", () => {
	const js = fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.js"), "utf8");
	assert.match(js, /change_custom_button_type\(__\("Issue Quotation"\), null, "primary"\)/);
	assert.match(js, /add_custom_button\(__\("Preview Quotation"\)/);
	assert.match(js, /ed\.follow_latest\(frm\)/);
	assert.doesNotMatch(js, /Previous Revision/, "the Revision list replaces View > Previous Revision");
	const bundle = fs.readFileSync(path.join(APP, "public/js/estimate_editor.bundle.js"), "utf8");
	assert.ok(Number(/const VERSION = (\d+);/.exec(bundle)[1]) >= 5, "level 5 brought the multipliers");
	// The 2026-12-09 meeting: the form copies and watches the multipliers, never the retired percents.
	assert.match(js, /"labor_burden_factor"/);
	assert.match(js, /"insurance_factor"/);
	assert.doesNotMatch(js, /"labor_burden_pct"|"insurance_pct"/);
	assert.match(js, /tag_entry_sections\(frm\)/);
});

test("the Estimate form: an opportunity or a project, Rental hidden, the rate card hidden, multipliers in the Rates", () => {
	const meta = JSON.parse(fs.readFileSync(path.join(APP, "estimating/doctype/estimate/estimate.json"), "utf8"));
	const f = Object.fromEntries(meta.fields.map((x) => [x.fieldname, x]));
	assert.equal(f.opportunity.read_only_depends_on, "eval:doc.project && !doc.opportunity");
	assert.equal(f.project.read_only_depends_on, "eval:doc.opportunity && !doc.project");
	assert.match(f.project.label, /Change Orders Only/);
	assert.equal(f.stream_rental.hidden, 1);
	assert.equal(f.rate_card.hidden, 1);
	assert.equal(f.labor_burden_pct.hidden, 1);
	assert.equal(f.insurance_pct.hidden, 1);
	for (const name of ["labor_burden_factor", "insurance_factor"]) {
		assert.equal(f[name].fieldtype, "Float");
		assert.equal(f[name].permlevel, 1, `${name} is cost information, like the other rates`);
		assert.ok(!f[name].hidden);
		assert.equal(f[name].precision, "4", `${name} keeps 1.0725 (review of A4)`);
	}
	const card = JSON.parse(fs.readFileSync(path.join(APP, "estimating/doctype/estimate_rate_card/estimate_rate_card.json"), "utf8"));
	for (const x of card.fields.filter((c) => ["labor_burden_factor", "insurance_factor"].includes(c.fieldname))) {
		assert.equal(x.precision, "4", `rate card ${x.fieldname}`);
	}
	const order = meta.field_order;
	const rates = order.slice(order.indexOf("section_rates"), order.indexOf("section_lines"));
	assert.deepEqual(
		rates.filter((n) => f[n].fieldtype === "Column Break").map((n) => f[n].label),
		["Labor and Tax", "Markup by Cost Type", "Added to the Price"]
	);
});

const sit = await import(pathToFileURL(path.join(APP, "public/js/estimating/scope_item_title.js")).href);

test("an EST-SCOPE quotation line shows its phase; every other Item keeps ERPNext's title", () => {
	const df = { fieldname: "item_code", options: "Item", parent: "Quotation Item" };
	const scope = { item_code: "EST-SCOPE", item_name: "700 Start-up and training" };
	assert.equal(sit.scope_item_title("EST-SCOPE", scope, df), "700 Start-up and training");
	assert.equal(sit.scope_item_title("PUMP-1", { item_code: "PUMP-1", item_name: "Pump" }, df), null);
	assert.equal(sit.scope_item_title("EST-SCOPE", { item_code: "EST-SCOPE", item_name: "EST-SCOPE" }, df), null);
	assert.equal(sit.scope_item_title("EST-SCOPE", { item_code: "OTHER", item_name: "x" }, df), null);
	globalThis.frappe = { form: { link_formatters: { Item: (v, doc) => `${v}: ${doc.item_name}` } } };
	assert.equal(sit.install(), true);
	assert.equal(sit.install(), true, "a second install does not wrap twice");
	const fmt = frappe.form.link_formatters.Item;
	assert.equal(fmt("EST-SCOPE", scope, df), "700 Start-up and training");
	assert.equal(fmt("PUMP-1", { item_code: "PUMP-1", item_name: "Pump" }, df), "PUMP-1: Pump");
	const bundle = fs.readFileSync(path.join(APP, "public/js/erpnext_enhancements.bundle.js"), "utf8");
	assert.match(bundle, /import "\.\/estimating\/scope_item_title\.js";/);
});

await atest("the two multipliers on a form: readout, a typed % refused, no stale raw text, refreshed after copy_rates", async () => {
	const saved = globalThis.frappe;
	const alerts = [];
	globalThis.frappe = {
		show_alert: (o) => alerts.push(o.message),
		utils: { escape_html: (t) => String(t).replace(/</g, "&lt;") },
		db: { get_doc: async () => ({ labor_burden_factor: 1.5, insurance_factor: 1.02 }) },
	};
	try {
		const field = (help) => ({ df: { description: help }, said: "", set_description(d) { this.said = d; this.df.description = d; } });
		const form = (doc) => ({
			doctype: "Estimate Rate Card",
			doc: { ...doc },
			fields_dict: { labor_burden_factor: field("Burden help."), insurance_factor: field("Insurance help.") },
			sets: [],
			set_value(f, v) { this.sets.push([f, v]); this.doc[f] = v; },
			dirty() {},
			refresh_field() {},
		});
		let frm = form({ labor_burden_factor: 1.35, insurance_factor: 2 });
		ed.watch_factor_fields(frm);
		assert.equal(frm.fields_dict.labor_burden_factor.said, "<b>= 35% added</b><br>Burden help.");
		assert.match(frm.fields_dict.insurance_factor.said, /2 is outside the band/);
		// "2%" typed: ControlFloat stored 2; the raw text is refused and the field cleared
		frm.__sf_factor_raw.insurance_factor = "2%";
		ed.check_factor_field(frm, "insurance_factor");
		assert.deepEqual(frm.sets, [["insurance_factor", null]]);
		assert.match(alerts.pop(), /2% is a percent/);
		ed.check_factor_field(frm, "insurance_factor"); // its change event: no raw text left, the readout redrawn
		assert.equal(frm.fields_dict.insurance_factor.said, "Insurance help.", "the help comes back, never a stale warning");
		// "0%" typed while 0 is stored: refused, nothing to clear, and the readout shows what is stored
		frm = form({ labor_burden_factor: 0 });
		ed.watch_factor_fields(frm);
		frm.__sf_factor_raw.labor_burden_factor = "0%";
		ed.check_factor_field(frm, "labor_burden_factor");
		assert.deepEqual(frm.sets, []);
		assert.match(alerts.pop(), /0% is a percent/);
		assert.equal(frm.fields_dict.labor_burden_factor.said, "<b>= none</b><br>Burden help.");
		// a refresh drops raw text that no change event consumed
		frm.__sf_factor_raw.labor_burden_factor = "3%";
		ed.watch_factor_fields(frm);
		assert.deepEqual(frm.__sf_factor_raw, {});
		// copy_rates redraws both readouts from the card's values
		frm = form({ rate_card: "Standard" });
		await ed.copy_rates(frm, "Standard").catch(() => {});
		assert.equal(frm.fields_dict.labor_burden_factor.said, "<b>= 50% added</b><br>Burden help.");
		assert.equal(frm.fields_dict.insurance_factor.said, "<b>= 2% added</b><br>Insurance help.");
	} finally {
		globalThis.frappe = saved;
	}
});

test("the Estimate Rate Card form has the same readout and % refusal, from the same shared code", () => {
	const card = fs.readFileSync(path.join(APP, "estimating/doctype/estimate_rate_card/estimate_rate_card.js"), "utf8");
	const bundle = fs.readFileSync(path.join(APP, "public/js/estimate_editor.bundle.js"), "utf8");
	assert.match(card, /ed\.watch_factor_fields\(frm\)/);
	for (const f of ["labor_burden_factor", "insurance_factor"]) {
		assert.ok(card.includes(`${f}(frm) {\n\t\twith_factors((ed) => ed.check_factor_field(frm, "${f}"));`), f);
	}
	const level = (src) => Number((src.match(/REQUIRED_EDITOR_LEVEL = (\d+)/) || src.match(/const VERSION = (\d+)/))[1]);
	assert.equal(level(card), level(bundle), "the rate card asks for the level the bundle exports");
	for (const name of ["watch_factor_fields", "check_factor_field", "factor_note"]) assert.equal(typeof ed[name], "function", name);
});

console.log(`\n${checks} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
