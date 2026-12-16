#!/usr/bin/env node
/**
 * At most two buttons in a Desk form's top-right button area (v1.876.0; the operations manager, 2026-12-03: "On
 * Accounts and other DocTypes there are a lot of buttons in the top right corner. They need to be
 * condensed and only have 2 buttons max.").
 *
 * Two halves, both on plain node (no jsdom, no bench):
 *
 * 1. SOURCE. Every form this app ships a script for (hooks.py doctype_js, plus each app DocType's
 *    own <name>/<name>.js) adds at most two UNGROUPED custom buttons. A call is ungrouped when it
 *    passes no group, or a group that can be empty (null, undefined, "", or an expression that
 *    may produce one). A button counts against the DocType whose frappe.ui.form.on("<DocType>")
 *    block it sits in; one outside any such block (a helper, a loop over doctypes) counts against
 *    every form that loads the file. Distinct labels are counted, so the same button added on two
 *    branches counts once. Two reviewed escapes, each with its reason written down below:
 *      ONE_OF  - labels that are each the main action of a different state and never show
 *                together (Draft -> Send to reviewer, With the reviewer -> Promote, ...): the set
 *                counts as one.
 *      DYNAMIC - an ungrouped label that is not a literal, known to be exactly one button.
 *    A new ungrouped label with any other non-literal source fails: a variable label can hide a
 *    loop of buttons.
 *    Not counted here: a button a bundle script adds to EVERY form on form-refresh, which is
 *    merge_tool.js's "Merge into…" (loose on every saved, unsubmitted form but Project). The
 *    runtime half holds it instead: it never takes the one visible place (LAST_RESORT).
 *
 * 2. RUNTIME. public/js/global_enhancements/form_toolbar.js, run in a vm against a stand-in for
 *    frappe 16.61's toolbar markup (page.js add_inner_button / get_or_add_inner_group_button),
 *    folds ERPNext's own buttons and anything left over: one item stays, the rest go into an
 *    "Actions" dropdown whose rows click the hidden originals. The Accounts (Customer) toolbar
 *    from prod is the main case.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const REPO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const APP = path.join(REPO, "erpnext_enhancements");
const MAX_UNGROUPED = 2;

let failures = 0;
let passes = 0;
function test(name, fn) {
	try {
		fn();
		passes++;
	} catch (e) {
		failures++;
		console.error(`FAIL ${name}\n  ${e && e.message ? e.message.split("\n").join("\n  ") : e}`);
	}
}

// ---------------------------------------------------------------------------------------------
// Reviewed escapes. Keep the reason honest: the reviewer reads it instead of the branches.
// ---------------------------------------------------------------------------------------------
const ONE_OF = {
	"Tier Review": {
		labels: ['__("Send to reviewer")', '__("Promote")', '__("Apply promotion")'],
		why: "status Draft, With the reviewer and Decided respectively (tier_review.js refresh): one at a time",
	},
	"Service Call": {
		labels: ['__("Schedule Visit")', '__("Open Visit")'],
		why: "Schedule Visit needs no maintenance record yet, Open Visit needs one (service_call.js ee_svc_buttons)",
	},
	"AI Pending Action": {
		labels: ["frappe.utils.escape_html(link.label)", '__("Confirm & Execute")'],
		why:
			"Open <record> is added only for an Executed card's one link (the card view has links only once it ran); " +
			"Confirm & Execute only while the card is Pending (ai_pending_action.js)",
	},
	"Project Contract": {
		labels: ['__("Send for Signature")', '__("Mark as Signed")', '__("Signed copy")'],
		why:
			"Send for Signature needs e-signature on; Mark as Signed is ungrouped only when e-signature is off or the " +
			"contract is one-sided; Signed copy needs status Signed, which both of the others exclude",
	},
	"Knowledge Article Version": {
		labels: ['__("Publish")', '__("Submit for Review")', '__("Approve and Publish")'],
		why:
			"v1.897.0 (knowledge_article_version.js refresh): Publish is ungrouped only on a KB Approver's own Draft, " +
			"and then Submit for Review goes under Actions; Submit for Review is ungrouped only on a Draft without " +
			"Publish; Approve and Publish needs In Review, which both of the others exclude",
	},
	Newsletter: {
		labels: ['__("Approve")', '__("Stop sending")'],
		why:
			"v1.933.0 (email_campaigns/newsletter_campaign.js refresh): Approve needs campaign status Draft or " +
			"Paused, and Stop sending is loose only while Sending (under Send when Paused, v1.932.0); the third " +
			"loose button, Edit in the email editor (email_editor_link.js), is the form's one other",
	},
};

const DYNAMIC = {
	Opportunity: {
		"actions.quote_product_label()": "the one Quote <product> button (record_actions.js)",
	},
	"Inventory Count Session": {
		label: "one button, Open or View in the Count Desk by status (inventory_count_session.js)",
	},
	"Service Call": {
		label: "one button, Send for Approval or Re-send Approval Link (service_call.js ee_svc_render_approval)",
	},
	"Rental Booking": {
		"action.label": "only the lifecycle action marked primary is ungrouped, and there is one (rental_booking.js)",
	},
	"AI Pending Action": {
		"frappe.utils.escape_html(link.label)":
			"one Open <record> button, only when the executed card names exactly one record (add_open_button)",
	},
};

// ---------------------------------------------------------------------------------------------
// A small JS scanner: finds .add_custom_button( / .add_inner_button( calls outside strings and
// comments, and frappe.ui.form.on("<DocType>", ...) spans.
// ---------------------------------------------------------------------------------------------
function code_mask(src) {
	const n = src.length;
	const code = new Uint8Array(n);
	let state = "code";
	const tpl = [];
	let last = ";";
	for (let i = 0; i < n; i++) {
		const c = src[i];
		const d = src[i + 1];
		if (state === "code") {
			if (c === "/" && d === "/") {
				state = "line";
				i++;
				continue;
			}
			if (c === "/" && d === "*") {
				state = "block";
				i++;
				continue;
			}
			if (c === "'") {
				state = "sq";
				continue;
			}
			if (c === '"') {
				state = "dq";
				continue;
			}
			if (c === "`") {
				state = "tpl";
				continue;
			}
			if (c === "/" && /[(,=:[!&|?{};]/.test(last)) {
				state = "re";
				continue;
			}
			if (c === "}" && tpl.length && tpl[tpl.length - 1] === 0) {
				tpl.pop();
				state = "tpl";
				continue;
			}
			if (c === "{" && tpl.length) tpl[tpl.length - 1]++;
			if (c === "}" && tpl.length) tpl[tpl.length - 1]--;
			code[i] = 1;
			if (!/\s/.test(c)) last = c;
		} else if (state === "line") {
			if (c === "\n") state = "code";
		} else if (state === "block") {
			if (c === "*" && d === "/") {
				state = "code";
				i++;
			}
		} else if (state === "sq" || state === "dq") {
			const q = state === "sq" ? "'" : '"';
			if (c === "\\") i++;
			else if (c === q || c === "\n") {
				state = "code";
				last = q;
			}
		} else if (state === "re") {
			if (c === "\\") i++;
			else if (c === "[") {
				for (i++; i < n && src[i] !== "]"; i++) if (src[i] === "\\") i++;
			} else if (c === "/" || c === "\n") {
				state = "code";
				last = "/";
			}
		} else if (state === "tpl") {
			if (c === "\\") i++;
			else if (c === "`") {
				state = "code";
				last = "`";
			} else if (c === "$" && d === "{") {
				tpl.push(0);
				state = "code";
				i++;
			}
		}
	}
	return code;
}

// Arguments of the call whose "(" is at open_idx: [{text, start, end}], and the index of ")".
function call_args(src, code, open_idx) {
	let depth = 0;
	let start = open_idx + 1;
	const args = [];
	for (let k = open_idx + 1; k < src.length; k++) {
		if (!code[k]) continue;
		const c = src[k];
		if (c === "(" || c === "[" || c === "{") depth++;
		else if (c === ")" || c === "]" || c === "}") {
			if (depth === 0) {
				if (src.slice(start, k).trim()) args.push(src.slice(start, k).trim());
				return { args, close: k };
			}
			depth--;
		} else if (c === "," && depth === 0) {
			args.push(src.slice(start, k).trim());
			start = k + 1;
		}
	}
	return { args, close: src.length };
}

function scan(src) {
	const code = code_mask(src);
	const forms = [];
	const form_re = /frappe\.ui\.form\.on\s*\(/g;
	let m;
	while ((m = form_re.exec(src))) {
		if (!code[m.index]) continue;
		const open = m.index + m[0].length - 1;
		const { args, close } = call_args(src, code, open);
		const lit = /^(["'`])([^"'`]+)\1$/.exec(args[0] || "");
		if (lit) forms.push({ doctype: lit[2], start: open, end: close });
	}
	const calls = [];
	const btn_re = /\.(add_custom_button|add_inner_button)\s*\(/g;
	while ((m = btn_re.exec(src))) {
		if (!code[m.index]) continue;
		let j = m.index - 1;
		while (j >= 0 && /[\w.$\]\[]/.test(src[j])) j--;
		const receiver = src.slice(j + 1, m.index);
		if (/grid/i.test(receiver)) continue; // a child table's own button row, not the toolbar
		const open = m.index + m[0].length - 1;
		const { args } = call_args(src, code, open);
		const form = forms.filter((f) => f.start < m.index && m.index < f.end).pop();
		calls.push({
			line: src.slice(0, m.index).split("\n").length,
			label: same_quotes(args[0] || ""),
			group: args.length >= 3 ? same_quotes(args[2]) : null,
			doctype: form ? form.doctype : null,
		});
	}
	return calls;
}

// __('X') and __("X") are one label: compare with double quotes and single spaces.
function same_quotes(text) {
	return text.replace(/\s+/g, " ").replace(/'([^'"\\]*)'/g, '"$1"');
}

function maybe_ungrouped(group) {
	if (group == null) return true;
	const g = group.trim();
	if (!g || /^(null|undefined|false|0|""|''|``)$/.test(g)) return true;
	// an expression that can come out empty: cond ? __("X") : undefined, x || null, ...
	return /(^|[^\w.])(null|undefined)([^\w]|$)|""|''/.test(g);
}

const LITERAL_LABEL = /^(__|t)\(\s*(["'`])[^"'`]*\2\s*(,[\s\S]*)?\)$/;
function literal_label(label) {
	if (LITERAL_LABEL.test(label)) return true;
	// cond ? __("A") : __("B")
	const tern = /^[^?]+\?\s*([\s\S]+?)\s*:\s*([\s\S]+)$/.exec(label);
	return !!(tern && LITERAL_LABEL.test(tern[1].trim()) && LITERAL_LABEL.test(tern[2].trim()));
}

// ---------------------------------------------------------------------------------------------
// Which scripts each form loads.
// ---------------------------------------------------------------------------------------------
function hooks_doctype_js() {
	const src = fs.readFileSync(path.join(APP, "hooks.py"), "utf8");
	const at = src.indexOf("\ndoctype_js = {");
	assert.ok(at >= 0, "hooks.py has no doctype_js");
	// to the matching brace, skipping # comments and strings
	let depth = 0;
	let i = src.indexOf("{", at);
	const start = i;
	let str = null;
	for (; i < src.length; i++) {
		const c = src[i];
		if (str) {
			if (c === "\\") i++;
			else if (c === str) str = null;
			continue;
		}
		if (c === "#") {
			i = src.indexOf("\n", i);
			continue;
		}
		if (c === '"' || c === "'") str = c;
		else if (c === "{") depth++;
		else if (c === "}" && --depth === 0) break;
	}
	const body = src
		.slice(start, i + 1)
		.split("\n")
		.map((l) => l.replace(/^\s*#.*$/, ""))
		.join("\n");
	const map = {};
	const entry = /"([^"]+)"\s*:\s*(\[[^\]]*\]|"[^"]*")/g;
	let m;
	while ((m = entry.exec(body))) {
		map[m[1]] = [...m[2].matchAll(/"([^"]+)"/g)].map((x) => x[1]);
	}
	return map;
}

function app_doctype_scripts() {
	const out = {};
	for (const mod of fs.readdirSync(APP, { withFileTypes: true })) {
		if (!mod.isDirectory()) continue;
		const dir = path.join(APP, mod.name, "doctype");
		if (!fs.existsSync(dir)) continue;
		for (const dt of fs.readdirSync(dir, { withFileTypes: true })) {
			if (!dt.isDirectory()) continue;
			const js = path.join(dir, dt.name, `${dt.name}.js`);
			const json = path.join(dir, dt.name, `${dt.name}.json`);
			if (!fs.existsSync(js) || !fs.existsSync(json)) continue;
			const name = JSON.parse(fs.readFileSync(json, "utf8")).name;
			if (name) out[name] = [path.relative(APP, js).split(path.sep).join("/")];
		}
	}
	return out;
}

function forms_and_scripts() {
	const forms = {};
	const add = (dt, rel) => {
		forms[dt] = forms[dt] || new Set();
		forms[dt].add(rel);
	};
	for (const [dt, files] of Object.entries(hooks_doctype_js())) files.forEach((f) => add(dt, f));
	for (const [dt, files] of Object.entries(app_doctype_scripts())) files.forEach((f) => add(dt, f));
	return forms;
}

// Per form: [{label, group, file, line}] of every toolbar button call that can reach it.
function buttons_by_form() {
	const forms = forms_and_scripts();
	const loaders = {};
	for (const [dt, files] of Object.entries(forms)) for (const f of files) (loaders[f] = loaders[f] || []).push(dt);
	const out = {};
	for (const [file, dts] of Object.entries(loaders)) {
		const abs = path.join(APP, file);
		assert.ok(fs.existsSync(abs), `${file} is loaded by ${dts.join(", ")} and does not exist`);
		for (const call of scan(fs.readFileSync(abs, "utf8"))) {
			const targets = call.doctype ? dts.filter((d) => d === call.doctype) : dts;
			for (const dt of targets) (out[dt] = out[dt] || []).push({ ...call, file });
		}
	}
	return out;
}

// ---------------------------------------------------------------------------------------------
// Part 1: source
// ---------------------------------------------------------------------------------------------
const BY_FORM = buttons_by_form();

test("the scanner sees the forms it is meant to police (not passing because it found nothing)", () => {
	const customer = (BY_FORM.Customer || []).map((c) => c.label);
	for (const want of ['__("Call via Triton")', '__("Send SMS")', '__("Opportunity")', '__("Set up Autopay")']) {
		assert.ok(customer.includes(want), `Customer: expected to find ${want}, found ${customer.join(" | ")}`);
	}
	assert.ok((BY_FORM["Tier Review"] || []).length >= 5, "Tier Review buttons not found");
	assert.ok((BY_FORM["Purchase Order"] || []).length >= 4, "Purchase Order buttons not found");
	assert.ok(Object.keys(BY_FORM).length >= 40, `only ${Object.keys(BY_FORM).length} forms with buttons found`);
	// attribution by frappe.ui.form.on block: supplier_finder_buttons.js serves Item and Purchase Order
	const po_find = (BY_FORM["Purchase Order"] || []).filter((c) => c.label === '__("Find suppliers")');
	const item_find = (BY_FORM.Item || []).filter((c) => c.label === '__("Find suppliers")');
	assert.equal(po_find.length, 1, "Purchase Order should see only its own Find suppliers call");
	assert.equal(item_find.length, 1, "Item should see only its own Find suppliers call");
});

test("the scanner's group rules", () => {
	assert.equal(maybe_ungrouped(null), true);
	assert.equal(maybe_ungrouped("undefined"), true);
	assert.equal(maybe_ungrouped("frappe.boot.x ? __(\"Manual\") : null"), true);
	assert.equal(maybe_ungrouped('group ? __(group) : undefined'), true);
	assert.equal(maybe_ungrouped('__("Create")'), false);
	assert.equal(maybe_ungrouped("group"), false);
	assert.equal(literal_label('__("Send SMS")'), true);
	assert.equal(literal_label('__("Open Draft {0}", [`V${d.version_number}`])'), true);
	assert.equal(literal_label('live ? __("Re-send Sign-off Link") : __("Email Client to Sign Off")'), true);
	assert.equal(literal_label("label"), false);
	const calls = scan(
		'frappe.ui.form.on("A", { refresh(frm) { frm.add_custom_button(__("x"), f); /* frm.add_custom_button(__("c")) */ } });\n' +
			'frappe.ui.form.on("B", { refresh(frm) { frm.add_custom_button(__("y"), f, __("G")); frm.fields_dict.items.grid.add_custom_button(__("g"), f); } });\n' +
			'const s = "frm.add_custom_button(__(\\"s\\"))"; function h(frm) { frm.add_custom_button(__("z"), f); }'
	);
	assert.deepEqual(
		calls.map((c) => [c.label, c.group, c.doctype]),
		[
			['__("x")', null, "A"],
			['__("y")', '__("G")', "B"],
			['__("z")', null, null],
		]
	);
});

test(`no form script adds more than ${MAX_UNGROUPED} ungrouped toolbar buttons`, () => {
	const problems = [];
	for (const [dt, calls] of Object.entries(BY_FORM).sort()) {
		const ungrouped = calls.filter((c) => maybe_ungrouped(c.group));
		const labels = new Map();
		for (const c of ungrouped) {
			if (!literal_label(c.label) && !(DYNAMIC[dt] && DYNAMIC[dt][c.label])) {
				problems.push(
					`${dt}: ${c.file}:${c.line} adds an ungrouped button with a non-literal label (${c.label}). ` +
						"Give it a group, or add it to DYNAMIC with the reason it is exactly one button."
				);
			}
			labels.set(c.label, c);
		}
		const one_of = ONE_OF[dt];
		let count = labels.size;
		if (one_of) {
			const present = one_of.labels.filter((l) => labels.has(l));
			assert.equal(
				present.length,
				one_of.labels.length,
				`ONE_OF for ${dt} names ${one_of.labels.filter((l) => !labels.has(l)).join(", ")}, which is no longer an ungrouped button there: drop it from the list`
			);
			count -= present.length - 1;
		}
		if (count > MAX_UNGROUPED) {
			problems.push(
				`${dt}: ${count} ungrouped toolbar buttons (at most ${MAX_UNGROUPED}):\n    ` +
					[...labels.values()].map((c) => `${c.label}  (${c.file}:${c.line})`).join("\n    ") +
					"\n  Pass a group as add_custom_button's third argument (Create, View, Actions...)."
			);
		}
	}
	assert.equal(problems.length, 0, problems.join("\n"));
});

test("the escapes name forms and labels that exist", () => {
	for (const [dt, entry] of Object.entries(ONE_OF)) {
		assert.ok(BY_FORM[dt], `ONE_OF names ${dt}, which has no form script buttons`);
		assert.ok(entry.why && entry.labels.length >= 2, `ONE_OF ${dt} needs a reason and two labels`);
	}
	for (const [dt, labels] of Object.entries(DYNAMIC)) {
		for (const label of Object.keys(labels)) {
			assert.ok(
				(BY_FORM[dt] || []).some((c) => c.label === label && maybe_ungrouped(c.group)),
				`DYNAMIC names ${dt} ${label}, which is no longer an ungrouped button there: drop it`
			);
		}
	}
});

// ---------------------------------------------------------------------------------------------
// Part 2: runtime, against a stand-in for frappe 16.61's toolbar markup
// ---------------------------------------------------------------------------------------------
class ClassList {
	constructor(el) {
		this.el = el;
		this.set = new Set();
	}
	add(...c) {
		c.forEach((x) => this.set.add(x));
		this.el._mutate("class");
	}
	remove(...c) {
		c.forEach((x) => this.set.delete(x));
		this.el._mutate("class");
	}
	contains(c) {
		return this.set.has(c);
	}
	toggle(c, on) {
		const want = on === undefined ? !this.set.has(c) : !!on;
		if (want) this.set.add(c);
		else this.set.delete(c);
		this.el._mutate("class");
		return want;
	}
	[Symbol.iterator]() {
		return this.set[Symbol.iterator]();
	}
}

let MUTATIONS = 0;
class El {
	constructor(tag) {
		this.tagName = tag.toUpperCase();
		this.children = [];
		this.parentNode = null;
		this.attrs = {};
		this.style = {};
		this.hidden = false;
		this.disabled = false;
		this.classList = new ClassList(this);
		this._text = "";
		this.listeners = [];
		this.id = "";
	}
	_mutate() {
		MUTATIONS++;
	}
	set className(v) {
		this.classList.set = new Set(String(v).split(/\s+/).filter(Boolean));
	}
	get className() {
		return [...this.classList.set].join(" ");
	}
	get textContent() {
		return this._text + this.children.map((c) => c.textContent).join("");
	}
	set textContent(v) {
		this._text = v;
		this.children = [];
	}
	getAttribute(k) {
		return k in this.attrs ? this.attrs[k] : null;
	}
	setAttribute(k, v) {
		this.attrs[k] = String(v);
		this._mutate("attr");
	}
	hasAttribute(k) {
		return k in this.attrs;
	}
	appendChild(child) {
		if (child.parentNode) child.remove();
		child.parentNode = this;
		this.children.push(child);
		this._mutate("child");
		return child;
	}
	remove() {
		if (!this.parentNode) return;
		const p = this.parentNode;
		p.children = p.children.filter((c) => c !== this);
		this.parentNode = null;
		p._mutate("child");
	}
	contains(other) {
		for (let n = other; n; n = n.parentNode) if (n === this) return true;
		return false;
	}
	get lastElementChild() {
		return this.children[this.children.length - 1] || null;
	}
	addEventListener(type, fn) {
		this.listeners.push([type, fn]);
	}
	click() {
		if (this.tagName === "BUTTON" && this.disabled) return;
		for (const [type, fn] of this.listeners) if (type === "click") fn.call(this, { type: "click" });
	}
}

// workflows: doctypes frappe.model.has_workflow answers yes for.
// frames: "sync" runs a requestAnimationFrame callback at once; "queue" holds it in `frames`
// until the test calls flush(), the way a browser batches mutations before the next paint.
function make_sandbox({ dropdown = true, workflows = [], frames: frame_mode = "sync" } = {}) {
	const dropdowns = [];
	const observers = [];
	const frames = [];
	const doc_handlers = {};
	const data = new WeakMap();
	const head = new El("head");
	const document = {
		head,
		createElement: (t) => new El(t),
		getElementById: (id) => head.children.find((c) => c.id === id) || null,
	};
	const $ = (target) => {
		const el = target && target[0] ? target[0] : target;
		return {
			0: el,
			length: el ? 1 : 0,
			data(k, v) {
				const d = data.get(el) || {};
				if (v === undefined) return d[k];
				d[k] = v;
				data.set(el, d);
				return this;
			},
			on(evt, fn) {
				if (target === document) (doc_handlers[evt] = doc_handlers[evt] || []).push(fn);
				return this;
			},
		};
	};
	const frappe = {
		provide(ns) {
			let o = sandbox;
			for (const part of ns.split(".")) o = o[part] = o[part] || {};
		},
		model: {
			has_workflow: (doctype) => (workflows.includes(doctype) ? 1 : 0),
		},
		ui: {
			button(opts) {
				const b = new El("button");
				b._text = opts.label;
				b.classList.set.add("es-button");
				return [b];
			},
		},
	};
	if (dropdown) {
		frappe.ui.Dropdown = class {
			constructor(opts) {
				this.opts = opts;
				this.destroyed = false;
				dropdowns.push(this);
			}
			destroy() {
				this.destroyed = true;
			}
			close() {}
		};
	}
	const sandbox = {
		frappe,
		$,
		document,
		console,
		__: (s) => s,
		requestAnimationFrame: (fn) => (frame_mode === "queue" ? frames.push(fn) : fn()),
		// A stand-in a test can fire: fire(records) calls the observer's callback the way a
		// browser delivers a batch of mutation records.
		MutationObserver: class {
			constructor(cb) {
				this.cb = cb;
				this.targets = [];
				observers.push(this);
			}
			observe(target, opts) {
				this.targets.push([target, opts]);
			}
			fire(records) {
				this.cb(records, this);
			}
		},
	};
	sandbox.window = sandbox;
	vm.createContext(sandbox);
	vm.runInContext(
		fs.readFileSync(path.join(APP, "public/js/global_enhancements/form_toolbar.js"), "utf8"),
		sandbox,
		{ filename: "form_toolbar.js" }
	);
	const flush = () => {
		while (frames.length) frames.shift()();
	};
	return { sandbox, dropdowns, doc_handlers, $, observers, frames, flush };
}

// frappe 16.61 page.js shapes
function strip() {
	const bar = new El("div");
	bar.className = "custom-actions";
	return bar;
}
function add_button(bar, label, fn, { primary = false } = {}) {
	const b = new El("button");
	b._text = label;
	b.setAttribute("data-label", encodeURIComponent(label));
	b.className = "es-button ellipsis";
	if (primary) b.classList.add("btn-primary");
	b.addEventListener("click", fn || (() => {}));
	bar.appendChild(b);
	return b;
}
function add_group(bar, label, items, { primary = false } = {}) {
	const g = new El("div");
	g.className = "inner-group-button";
	g.setAttribute("data-label", encodeURIComponent(label));
	const trigger = new El("button");
	trigger._text = label;
	if (primary) trigger.setAttribute("data-variant", "solid");
	g.appendChild(trigger);
	const store = new El("div");
	store.className = "dropdown-menu";
	g.appendChild(store);
	const links = {};
	for (const [text, fn] of items) {
		const a = new El("a");
		a.className = "dropdown-item";
		a._text = text;
		a.setAttribute("data-label", encodeURIComponent(text));
		a.addEventListener("click", fn || (() => {}));
		store.appendChild(a);
		links[text] = a;
	}
	bar.appendChild(g);
	return { g, links };
}
// arrays made inside the vm have the vm's Array.prototype, and deepStrictEqual compares prototypes
const plain = (x) => JSON.parse(JSON.stringify(x));
const visible = (bar) =>
	bar.children
		.filter((c) => !c.classList.contains("sf-toolbar-folded"))
		.map((c) => {
			if (c.classList.contains("sf-toolbar-overflow")) return `[${c.getAttribute("data-sf-label")}]`;
			return decodeURIComponent(c.getAttribute("data-label") || c.textContent);
		});
function hidden_workflow() {
	const wf = new El("div");
	wf.className = "actions-btn-group hide";
	return wf;
}
const frm_for = (doctype, bar, extra = {}) => ({
	doctype,
	page: { inner_toolbar: [bar], actions_btn_group: [extra.workflow || hidden_workflow()] },
});

function accounts_toolbar(clicks) {
	// Accounts (Customer) as prod drew it on 2026-12-03, in the order the scripts run
	// (ERPNext's customer.js first, then this app's doctype_js files).
	const bar = strip();
	const hit = (name) => () => clicks.push(name);
	const wf = new El("div");
	wf.className = "actions-btn-group hide";
	const view = add_group(bar, "View", [["Accounts Receivable", hit("ar")], ["Accounting Ledger", hit("gl")]]);
	const create = add_group(bar, "Create", [["Quotation", hit("quotation")], ["Opportunity", hit("opportunity")]]);
	const actions = add_group(bar, "Actions", [["Get Customer Group Details", hit("group")], ["Link with Supplier", hit("link")]]);
	const sms = add_button(bar, "Send SMS", hit("sms"), { primary: true });
	const call = add_button(bar, "Call via Triton", hit("call"));
	const stripe = add_group(bar, "Stripe", [["Set up Autopay", hit("autopay")]]);
	const contract = add_button(bar, "Contract", hit("contract"));
	return { bar, wf, view, create, actions, sms, call, stripe, contract };
}

function run_rows(options) {
	// flatten frappe.ui.Dropdown options: items or {group, options} sections
	const rows = [];
	for (const o of options) {
		if (o.options) rows.push(...o.options.map((r) => ({ ...r, section: o.group })));
		else rows.push({ ...o, section: "" });
	}
	return rows;
}

test("Accounts: seven items (no Drive folder here) become Create plus one Actions dropdown, and nothing is lost", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const clicks = [];
	const t = accounts_toolbar(clicks);
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	ft.apply(frm_for("Customer", t.bar, { workflow: t.wf }));
	assert.deepEqual(visible(t.bar), ["Create", "[Actions]"]);
	assert.equal(dropdowns.length, 1);
	const options = dropdowns[0].opts.options();
	const shape = plain(options);
	// loose rows first: the folded buttons and the folded group called Actions, in toolbar order;
	// then each other folded group under its own heading
	assert.deepEqual(
		shape.map((o) => o.group),
		["", "View", "Stripe"]
	);
	assert.equal(shape[0].hide_label, true);
	assert.deepEqual(
		shape[0].options.map((r) => r.label),
		["Get Customer Group Details", "Link with Supplier", "Send SMS", "Call via Triton", "Contract"]
	);
	const rows = run_rows(options);
	for (const r of rows) r.onclick();
	assert.deepEqual(clicks.sort(), ["ar", "autopay", "call", "contract", "gl", "group", "link", "sms"].sort());
	// every original is still in the strip, only hidden
	assert.equal(t.bar.children.filter((c) => c.classList.contains("sf-toolbar-folded")).length, 6);
	// the dropdown is frappe-managed (destroy_group_dropdowns finds inner-group-button + es_dropdown)
	// but carries no data-label, so add_custom_button(..., "Actions") can never land in it
	const overflow = t.bar.children.find((c) => c.classList.contains("sf-toolbar-overflow"));
	assert.ok(overflow.classList.contains("inner-group-button"));
	assert.equal(overflow.getAttribute("data-label"), null);
	assert.equal(t.bar.lastElementChild, overflow);
});

test("a second pass changes nothing (the observer that triggers it cannot loop)", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const t = accounts_toolbar([]);
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const frm = frm_for("Customer", t.bar, { workflow: t.wf });
	ft.apply(frm);
	const before = MUTATIONS;
	ft.apply(frm);
	ft.apply(frm);
	assert.equal(MUTATIONS, before, "a pass over an already folded strip touched the DOM");
	assert.equal(dropdowns.length, 1);
});

test("two items or fewer: nothing folds, and a fold undoes itself when buttons go away", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const bar = strip();
	add_button(bar, "Approve");
	add_group(bar, "Actions", [["Reject"]]);
	ft.apply(frm_for("Time Off Request", bar));
	assert.deepEqual(visible(bar), ["Approve", "Actions"]);
	assert.equal(dropdowns.length, 0);
	const extra = add_button(bar, "Decline");
	ft.apply(frm_for("Time Off Request", bar));
	assert.deepEqual(visible(bar), ["Approve", "[Actions]"]);
	// frm.remove_custom_button("Decline"): the original leaves the DOM
	extra.remove();
	ft.apply(frm_for("Time Off Request", bar));
	assert.deepEqual(visible(bar), ["Approve", "Actions"]);
	assert.equal(dropdowns[0].destroyed, true);
	assert.equal(bar.children.some((c) => c.classList.contains("sf-toolbar-overflow")), false);
});

test("a row reflects its original when the menu opens: disabled, busy, hidden, removed", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const bar = strip();
	const clicks = [];
	add_button(bar, "Main", null, { primary: true });
	const b = add_button(bar, "Second", () => clicks.push("second"));
	const g = add_group(bar, "View", [["One", () => clicks.push("one")], ["Two", () => clicks.push("two")]]);
	ft.apply(frm_for("Anything", bar));
	assert.deepEqual(visible(bar), ["Main", "[Actions]"]);
	b.disabled = true;
	g.links.Two.style.display = "none";
	g.links.One.classList.add("disabled");
	let rows = run_rows(dropdowns[0].opts.options());
	assert.deepEqual(
		plain(rows.map((r) => [r.label, r.disabled])),
		[
			["Second", true],
			["One", true],
		]
	);
	rows[0].onclick();
	assert.deepEqual(clicks, [], "a disabled original must not run");
	b.disabled = false;
	b.setAttribute("aria-busy", "true");
	rows = run_rows(dropdowns[0].opts.options());
	rows[0].onclick();
	assert.deepEqual(clicks, [], "a busy original (a call still running) must not run twice");
});

test("a row of a folded group refuses a second click while the first call is still running", () => {
	// frappe marks the group's hidden <a> aria-busy while the action's returned promise is pending
	// (page.js btn_disable_enable). On a hidden <a> that blocks nothing, so the dropdown must.
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const clicks = [];
	const bar = strip();
	add_button(bar, "Plan step by step");
	add_button(bar, "Send Itinerary");
	const actions = add_group(bar, "Actions", [["Reopen Trip", () => clicks.push("reopen")]]);
	ft.apply(frm_for("Travel Trip", bar));
	assert.deepEqual(visible(bar), ["Plan step by step", "[Actions]"]);
	// the menu was opened before the first click's promise settled...
	const open = run_rows(dropdowns[0].opts.options());
	const reopen = open.find((r) => r.label === "Reopen Trip");
	assert.equal(reopen.disabled, false);
	reopen.onclick();
	assert.deepEqual(clicks, ["reopen"]);
	// ...the call is running now
	actions.links["Reopen Trip"].setAttribute("aria-busy", "true");
	reopen.onclick();
	assert.deepEqual(clicks, ["reopen"], "a second click while busy ran the action again");
	// and a menu opened now shows the row disabled
	const again = run_rows(dropdowns[0].opts.options()).find((r) => r.label === "Reopen Trip");
	assert.equal(again.disabled, true);
	// once it settles (frappe removes the attribute) the row works again
	delete actions.links["Reopen Trip"].attrs["aria-busy"];
	run_rows(dropdowns[0].opts.options()).find((r) => r.label === "Reopen Trip").onclick();
	assert.deepEqual(clicks, ["reopen", "reopen"]);
});

test("which item stays", () => {
	const { sandbox } = make_sandbox();
	const { plan: vm_plan } = sandbox.erpnext_enhancements.form_toolbar;
	const plan = (...a) => plain(vm_plan(...a));
	const it = (kind, label, primary = false) => ({ kind, label, primary });
	const po = [it("group", "Status"), it("button", "Update Items"), it("group", "Create", true), it("button", "Receive Items")];
	// the form's own preference, in order
	assert.deepEqual(plan(po, ["Receive Items", "Create"]).kept.map((i) => i.label), ["Receive Items"]);
	// not showing (a draft PO): the next preference
	assert.deepEqual(plan(po.slice(0, 3), ["Receive Items", "Create"]).kept.map((i) => i.label), ["Create"]);
	// no preference: what the script styled primary
	assert.deepEqual(plan(po, undefined).kept.map((i) => i.label), ["Create"]);
	// nothing primary: the first ungrouped button
	const no_primary = [it("group", "View"), it("button", "Ledger"), it("group", "Actions")];
	assert.deepEqual(plan(no_primary, undefined).kept.map((i) => i.label), ["Ledger"]);
	// only groups: the first one
	assert.deepEqual(plan([it("group", "A"), it("group", "B"), it("group", "C")], undefined).kept.map((i) => i.label), ["A"]);
	// two or fewer: all stay
	assert.equal(plan(no_primary.slice(0, 2), ["View"]).folded.length, 0);
	// matching is by label, case and spacing aside
	assert.deepEqual(plan(no_primary, ["  actions "]).kept.map((i) => i.label), ["Actions"]);
});

test("the global Merge into… never takes the visible place while anything else can stay", () => {
	// Both strips as TEST drew them on 2026-12-03 (v1.876.0): merge_tool.js adds Merge into… on
	// form-refresh, before the form's own scripts, so it is the first loose button, and v1.876.0
	// kept it, folding Open Visit Wizard and Plan step by step away.
	const { sandbox, dropdowns } = make_sandbox({ workflows: ["Sapphire Maintenance Record"] });
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const smr = strip();
	add_button(smr, "Merge into…");
	add_button(smr, "Open Visit Wizard");
	add_group(smr, "Tools", [["🎤 Dictate Note"]]);
	ft.apply(frm_for("Sapphire Maintenance Record", smr));
	assert.deepEqual(visible(smr), ["Open Visit Wizard", "[More]"]);
	assert.deepEqual(
		plain(dropdowns[0].opts.options()).map((s) => [s.group, s.options.map((r) => r.label)]),
		[
			["", ["Merge into…"]],
			["Tools", ["🎤 Dictate Note"]],
		]
	);
	const trip = strip();
	add_button(trip, "Merge into…");
	add_button(trip, "Plan step by step");
	add_group(trip, "Trip views", [["Overview"], ["Crew grid"]]);
	add_group(trip, "Create", [["Copy trip"]]);
	add_button(trip, "Send Itinerary");
	add_group(trip, "Actions", [["Reopen Trip"]]);
	ft.apply(frm_for("Travel Trip", trip));
	assert.deepEqual(visible(trip), ["Plan step by step", "[Actions]"]);
	// and it goes last among the loose rows: a rare clean-up that deletes the other record
	assert.deepEqual(
		plain(dropdowns[1].opts.options())[0].options.map((r) => r.label),
		["Send Itinerary", "Reopen Trip", "Merge into…"]
	);
	// a form whose KEEP pick is showing keeps that, as before (Accounts: Create)
	const cust = strip();
	add_button(cust, "Merge into…");
	add_group(cust, "View", [["Accounting Ledger"]]);
	add_group(cust, "Create", [["Quotation"]]);
	ft.apply(frm_for("Customer", cust));
	assert.deepEqual(visible(cust), ["Create", "[Actions]"]);
});

test("a button added to every form before the form's own loses the place once they arrive", () => {
	// The order frappe really runs things in: form-refresh fires (this file's watch, then
	// merge_tool.js adds Merge into…), and only then do the form's own scripts add their buttons,
	// some after a server call. The observer sees each batch; the global button must not keep the
	// place it held while it was alone.
	const { sandbox, dropdowns, doc_handlers, observers, flush } = make_sandbox({ frames: "queue" });
	const bar = strip();
	const frm = frm_for("Travel Trip", bar);
	doc_handlers["form-refresh"][0]({}, frm);
	add_button(bar, "Merge into…");
	flush();
	// alone it shows: nothing to fold
	assert.deepEqual(visible(bar), ["Merge into…"]);
	const observer = observers[0];
	// the form's script runs
	add_button(bar, "Plan step by step");
	add_group(bar, "Trip views", [["Overview"]]);
	observer.fire([{ type: "childList", target: bar }]);
	flush();
	assert.deepEqual(visible(bar), ["Plan step by step", "[Actions]"]);
	// its server call answers and adds more: still the form's own button
	add_button(bar, "Send Itinerary");
	add_group(bar, "Create", [["Copy trip"]]);
	observer.fire([{ type: "childList", target: bar }]);
	flush();
	assert.deepEqual(visible(bar), ["Plan step by step", "[Actions]"]);
	assert.equal(dropdowns.filter((d) => !d.destroyed).length, 1);
	const rows = plain(dropdowns.find((d) => !d.destroyed).opts.options());
	assert.equal(rows[0].options[rows[0].options.length - 1].label, "Merge into…");
});

test("a form whose only button is Merge into… still shows it, and so does one with a single other item", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const only = strip();
	add_button(only, "Merge into…");
	ft.apply(frm_for("Anything", only));
	assert.deepEqual(visible(only), ["Merge into…"]);
	const pair = strip();
	add_button(pair, "Merge into…");
	add_group(pair, "View", [["Ledger"]]);
	ft.apply(frm_for("Anything", pair));
	// two items fit: nothing folds, so nothing is hidden
	assert.deepEqual(visible(pair), ["Merge into…", "View"]);
	assert.equal(dropdowns.length, 0);
});

test("Merge into… stays only when nothing else could, and a KEEP entry naming it would win", () => {
	const { sandbox } = make_sandbox();
	const { plan: vm_plan, LAST_RESORT } = sandbox.erpnext_enhancements.form_toolbar;
	const plan = (...a) => plain(vm_plan(...a));
	const it = (kind, label, primary = false) => ({ kind, label, primary });
	const merge = it("button", "Merge into…");
	// only groups beside it: the first group stays, not the merge button
	assert.deepEqual(plan([merge, it("group", "View"), it("group", "Create")], undefined).kept.map((i) => i.label), ["View"]);
	// a primary-styled merge button still yields to anything else
	assert.deepEqual(
		plan([it("button", "Merge into…", true), it("button", "Send"), it("group", "View")], undefined).kept.map((i) => i.label),
		["Send"]
	);
	// nothing else showing at all: it stays (three copies only to get past two items)
	assert.deepEqual(plan([merge, merge, merge], undefined).kept.map((i) => i.label), ["Merge into…"]);
	// a form that asks for it by name gets it
	assert.deepEqual(plan([merge, it("button", "Send"), it("group", "View")], ["Merge into…"]).kept.map((i) => i.label), [
		"Merge into…",
	]);
	// the label is the one merge_tool.js really adds, so a rename there cannot quietly undo this
	const merge_tool = fs.readFileSync(path.join(APP, "public/js/merge_tool/merge_tool.js"), "utf8");
	for (const label of LAST_RESORT) {
		assert.ok(merge_tool.includes(`__("${label}")`), `merge_tool.js no longer adds "${label}"`);
	}
});

test("hidden items do not count, and empty groups do not count", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const bar = strip();
	add_button(bar, "One");
	const hidden = add_button(bar, "Hidden");
	hidden.classList.add("hide");
	const empty = add_group(bar, "Empty", [["Gone"]]);
	empty.links.Gone.style.display = "none";
	add_group(bar, "View", [["Thing"]]);
	ft.apply(frm_for("Anything", bar));
	assert.equal(dropdowns.length, 0);
	assert.equal(bar.children.some((c) => c.classList.contains("sf-toolbar-folded")), false);
});

test("next to a Workflow's Actions button the dropdown is called More", () => {
	const { sandbox, dropdowns } = make_sandbox();
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const bar = strip();
	add_button(bar, "Open Visit Wizard");
	add_button(bar, "Email Client to Sign Off");
	add_group(bar, "Tools", [["Dictate Note"]]);
	const wf = new El("div");
	wf.className = "actions-btn-group"; // a workflow is showing its own Actions
	ft.apply(frm_for("Sapphire Maintenance Record", bar, { workflow: wf }));
	assert.deepEqual(visible(bar), ["Open Visit Wizard", "[More]"]);
	assert.equal(dropdowns.length, 1);
});

test("on a form with a Workflow the dropdown is called More before the Workflow's button appears", () => {
	// frappe 16.61's workflow.refresh() hides its Actions menu at once and refills it only when
	// get_transitions answers. A fold that runs in between must not take the name "Actions".
	const { sandbox, dropdowns } = make_sandbox({ workflows: ["Sapphire Maintenance Record"] });
	const ft = sandbox.erpnext_enhancements.form_toolbar;
	const bar = strip();
	add_button(bar, "Open Visit Wizard");
	add_button(bar, "Email Client to Sign Off");
	add_group(bar, "Tools", [["Dictate Note"]]);
	const wf = hidden_workflow(); // transitions not back yet
	const frm = frm_for("Sapphire Maintenance Record", bar, { workflow: wf });
	ft.apply(frm);
	assert.deepEqual(visible(bar), ["Open Visit Wizard", "[More]"]);
	// the transitions arrive and the Workflow's Actions shows: the name does not change
	wf.classList.remove("hide");
	ft.apply(frm);
	assert.deepEqual(visible(bar), ["Open Visit Wizard", "[More]"]);
	assert.equal(dropdowns.length, 1, "the dropdown was rebuilt");
	// a form without a Workflow, same strip: "Actions"
	const bar2 = strip();
	add_button(bar2, "One");
	add_button(bar2, "Two");
	add_group(bar2, "Tools", [["Three"]]);
	ft.apply(frm_for("Anything", bar2));
	assert.deepEqual(visible(bar2), ["One", "[Actions]"]);
});

test("the observer folds a button that arrives after the first fold, and batches a burst", () => {
	const { sandbox, dropdowns, doc_handlers, observers, frames, flush } = make_sandbox({ frames: "queue" });
	const bar = strip();
	add_button(bar, "Plan step by step");
	add_group(bar, "Trip views", [["Overview"]]);
	const wf = hidden_workflow();
	const frm = frm_for("Travel Trip", bar, { workflow: wf });
	doc_handlers["form-refresh"][0]({}, frm);
	flush();
	// two items: nothing folds yet
	assert.deepEqual(visible(bar), ["Plan step by step", "Trip views"]);
	assert.equal(observers.length, 1);
	const observer = observers[0];
	// it watches the strip, children and attributes, and frappe's Actions menu beside it
	assert.equal(observer.targets[0][0], bar);
	assert.equal(observer.targets[0][1].childList, true);
	assert.equal(observer.targets[0][1].subtree, true);
	assert.equal(observer.targets[1][0], wf);
	// a script's server call answers and adds two more buttons: the browser delivers one batch
	const late = add_button(bar, "Send Itinerary");
	add_group(bar, "Create", [["Copy trip"]]);
	observer.fire([
		{ type: "childList", target: bar },
		{ type: "childList", target: bar },
	]);
	observer.fire([{ type: "attributes", target: late }]);
	assert.equal(frames.length, 1, "a burst of records must schedule one pass, not one per batch");
	flush();
	assert.deepEqual(visible(bar), ["Plan step by step", "[Actions]"]);
	assert.equal(dropdowns.length, 1);
	// the pass's own changes and the dropdown's trigger opening come back as records inside the
	// dropdown: they must not schedule another pass
	const overflow = bar.children.find((c) => c.classList.contains("sf-toolbar-overflow"));
	observer.fire([{ type: "attributes", target: overflow.children[0] }]);
	assert.equal(frames.length, 0, "a change inside the dropdown scheduled a pass");
	// a later form-refresh does not add a second observer
	doc_handlers["form-refresh"][0]({}, frm);
	flush();
	assert.equal(observers.length, 1);
	// a script removes the late button: the next batch unfolds back to two items
	late.remove();
	bar.children.find((c) => decodeURIComponent(c.getAttribute("data-label") || "") === "Create").remove();
	observer.fire([{ type: "childList", target: bar }]);
	flush();
	assert.deepEqual(visible(bar), ["Plan step by step", "Trip views"]);
	assert.equal(dropdowns[0].destroyed, true);
});

test("no frappe.ui.Dropdown (an upgrade changed it): nothing folds", () => {
	const { sandbox } = make_sandbox({ dropdown: false });
	const t = accounts_toolbar([]);
	sandbox.erpnext_enhancements.form_toolbar.apply(frm_for("Customer", t.bar, { workflow: t.wf }));
	assert.equal(t.bar.children.some((c) => c.classList.contains("sf-toolbar-folded")), false);
	assert.equal(t.bar.children.length, 7);
});

test("it listens on frappe's form-refresh and hides folded items with a stylesheet rule, not inline style", () => {
	const { sandbox, doc_handlers } = make_sandbox();
	assert.equal((doc_handlers["form-refresh"] || []).length, 1);
	const t = accounts_toolbar([]);
	doc_handlers["form-refresh"][0]({}, frm_for("Customer", t.bar, { workflow: t.wf }));
	const style = sandbox.document.getElementById("sf-form-toolbar-style");
	assert.ok(style && /\.custom-actions > \.sf-toolbar-folded\s*\{\s*display: none !important;/.test(style.textContent));
	assert.deepEqual(visible(t.bar), ["Create", "[Actions]"]);
	// folded originals carry no inline style: an inline display:none would read as "hidden by
	// the form's script" on the next pass and the fold would undo itself
	assert.equal(t.bar.children.some((c) => c.style.display === "none"), false);
});

test("every KEEP label is a button or group some script really adds on that form", () => {
	const { sandbox } = make_sandbox();
	const { KEEP } = sandbox.erpnext_enhancements.form_toolbar;
	// labels ERPNext or frappe add on these forms (read at v16.61.0)
	const UPSTREAM = { Create: true, Reply: true };
	for (const [dt, labels] of Object.entries(KEEP)) {
		const ours = new Set();
		for (const c of BY_FORM[dt] || []) {
			for (const src of [c.label, c.group || ""]) {
				const m = /^__\(\s*(["'`])([^"'`]+)\1/.exec(src.trim());
				if (m) ours.add(m[2]);
			}
		}
		// a group built from a constant (warehouse_stock_scan.js: const group = __("Stock Scan"))
		for (const f of new Set((BY_FORM[dt] || []).map((c) => c.file))) {
			for (const m of fs.readFileSync(path.join(APP, f), "utf8").matchAll(/const group = __\(\s*"([^"]+)"/g)) ours.add(m[1]);
		}
		for (const label of labels) {
			assert.ok(UPSTREAM[label] || ours.has(label), `KEEP ${dt}: "${label}" is not a label any script adds on that form`);
		}
	}
});

test("CI runs this file", () => {
	const ci = fs.readFileSync(path.join(REPO, ".github/workflows/ci.yml"), "utf8");
	assert.ok(ci.includes("node scripts/test_form_toolbar.mjs"), "ci.yml has no step running scripts/test_form_toolbar.mjs");
});

if (failures) {
	console.error(`\n${failures} failed, ${passes} passed`);
	process.exit(1);
}
console.log(`form toolbar: ${passes} checks passed`);
