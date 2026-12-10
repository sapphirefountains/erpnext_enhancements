/**
 * The Estimate's lines editor (milestone 1 of the estimating build; the v2 "Estimate2" mockup).
 *
 * Mounted by the Estimate form script (estimating/doctype/estimate/estimate.js) into the form's
 * `lines_editor` HTML field. It edits frm.doc.lines and frm.doc.phases through frappe.model.set_value,
 * so saving, the dirty flag, the timeline and permissions are all the form's own; the table view
 * underneath shows the same rows.
 *
 * What it is careful about:
 *
 *   - Phones (the operations manager, 2026-11-06: every screen fully usable on a phone). Below 720px of its own width the
 *     line grid becomes labelled cards, inputs are 44px tall with a 16px font (smaller makes iOS zoom),
 *     and Save / Issue quotation stick to the bottom.
 *   - Typing never loses a tap. An edit updates the numbers in place; when it must redraw (a line moves
 *     phase, a type changes) it redraws on the next tick and puts the cursor back where it went, so the
 *     field you tapped while the last one was blurring still gets the focus.
 *   - The numbers are a preview. estimate_math.js is the twin of the server's engine, held to the same
 *     cases; the server prices again on save and its numbers are the ones stored.
 *   - Cost, markup and margin draw only for someone who can read the cost fields (permlevel 1), so the
 *     same editor is safe the day sales or project roles are given read access.
 *   - Nothing typed is ever inserted as HTML: every description, code and label goes through esc().
 */

import * as em from "./estimate_math.js";
import { chip } from "../sf_kit/chip.js";

/** Default phase labels; the twin of rules.DEFAULT_PHASE_LABELS (the node suite holds them equal). */
export const DEFAULT_PHASE_LABELS = {
	100: "Design and planning",
	110: "Predesign",
	120: "Schematic design",
	130: "Design development",
	140: "Construction documents",
	200: "Groundwork and prep",
	300: "Rough-in",
	400: "Structural vessel",
	500: "Mechanical room",
	600: "Controls and electrical",
	700: "Features and finishes",
	800: "Maintenance",
};

/**
 * The Fountain Cost Codes activities a line may carry, in work order: the twin of cost_codes.ACTIVITY_CODES
 * (code and title; the node suite holds them equal). The activity is its own field beside the phase, never the
 * phase (choice C1-B of docs/fountain-cost-codes.md), and text, so 000 keeps its zeros.
 */
export const ACTIVITY_CODES = [
	["000", "General Conditions / Project Management"],
	["100", "Design & Engineering"],
	["150", "Submittals & Permits"],
	["200", "Mobilization & Travel"],
	["300", "Site Prep, Layout & Excavation"],
	["400", "Basin / Shell Construction"],
	["450", "Waterproofing"],
	["500", "Plumbing Rough-in"],
	["600", "Equipment Set"],
	["650", "Lighting"],
	["700", "Electrical & Controls"],
	["800", "Finishes, Tile & Stone"],
	["850", "Fire Features"],
	["900", "Startup, Testing & Commissioning"],
	["950", "Punch List & Closeout"],
	["960", "Warranty & Callbacks"],
	["970", "Rework"],
	["990", "Service & Maintenance"],
];

/** Activities an estimate may not carry: 970 Rework is job cost only (choice C10). The twin of on_estimate 0. */
export const REFUSED_ACTIVITIES = ["970"];

/** The activity list's cost-type suffixes; Expense is the sheet's "Other" (choice C8). Stored values stay. */
export const COST_TYPE_LETTERS = { Labor: "L", Material: "M", Equipment: "E", Subcontract: "S", Expense: "O" };
const COST_TYPE_WORDS = { Expense: "Other" };

/** A cost type as the picker shows it: "Labor (L)", and Expense as "Other (O)". Pure. */
export function cost_type_text(type) {
	const letter = COST_TYPE_LETTERS[type];
	return letter ? `${COST_TYPE_WORDS[type] || type} (${letter})` : String(type || "");
}

/** An activity code as stored: "50" -> "050", 0 -> "000", blank -> "". The twin of rules.normalize_activity. Pure. */
export function normalize_activity(raw) {
	if (raw === null || raw === undefined) return "";
	const text = String(raw).replace(/\s+/g, " ").trim();
	return /^[0-9]{1,3}$/.test(text) ? text.padStart(3, "0") : text;
}

/** "600 Equipment Set"; the code alone when it is not on the list. The twin of rules.activity_title. Pure. */
export function activity_title(code) {
	const hit = ACTIVITY_CODES.find(([c]) => c === code);
	return hit ? `${hit[0]} ${hit[1]}` : String(code || "");
}

/** Why a line may not carry an activity code, or null; blank is allowed. The twin of rules.activity_problem. Pure. */
export function activity_problem(code) {
	if (!code) return null;
	if (!ACTIVITY_CODES.some(([c]) => c === code)) {
		return `${code} is not an activity code on the Fountain Cost Codes list (000 to 990).`;
	}
	return REFUSED_ACTIVITIES.includes(code) ? `${activity_title(code)} is job cost only and never goes on an estimate.` : null;
}

/** A line's combined code, "600-E": computed, never stored. The twin of rules.activity_cost_code. Pure. */
export function activity_cost_code(activity, type) {
	const code = activity || "";
	const letter = COST_TYPE_LETTERS[type] || "";
	return code && letter ? `${code}-${letter}` : code;
}

/**
 * A soft note when a line's code usually goes in another activity, or null (choice C5): never a refusal.
 * `codes` are the cost_codes endpoint's rows, each with its home `activity` (null: any). A line with no activity,
 * and LAB-DIRECT, get none. The twin of rules.code_activity_note. Pure.
 */
export function code_activity_note(code, activity, codes) {
	const hit = (codes || []).find((c) => c.code === code);
	const home = hit && hit.activity;
	if (!home || !activity || activity === home) return null;
	return `${code} ${hit.title || ""} usually goes in ${activity_title(home)}.`;
}

/** How many lines have no activity code, counted like a missing cost code (by-others lines aside; D4). Pure. */
export function missing_activity(lines) {
	return (lines || []).filter((l) => !l.by_others && !normalize_activity(l.activity_code)).length;
}

const BASIS = ["", "Lump sum", "Catalog", "Quote", "Historical", "Allowance", "Parametric", "Design"];
const OVERRIDES = [
	["markup_override", "Markup %"],
	["fee_override", "Fee %"],
	["contingency_override", "Contingency %"],
	["insurance_override", "Insurance ×"],
	["commission_override", "Commission %"],
];
const RATE_FIELDS = [
	"labor_rate",
	"labor_burden_factor",
	"tax_pct",
	"markup_material",
	"markup_equipment",
	"markup_subcontract",
	"markup_expense",
	"contingency_pct",
	"insurance_factor",
	"fee_pct",
	"commission_pct",
];
export const OPEN_ALL_UNDER = 14;

/**
 * Which phases start open (the v2 mockup, the operations manager 2026-11-06: phases collapsed by default, each with its
 * one-line summary). A short estimate opens whole. Otherwise only the FIRST phase with work to do (a
 * line still needing a cost) opens, with its parent, so the estimator lands on the next thing to price
 * instead of a scroll of every phase: a fresh estimate from a template has no costs at all, and opening
 * every phase that needs one opened all of them. Pure, for the node test.
 */
export function initial_open(tree, lines, phaseTotals) {
	const open = new Set();
	if ((lines || []).length < OPEN_ALL_UNDER) {
		for (const node of tree || []) for (const n of [node.number, ...node.children]) open.add(n);
		return open;
	}
	// price_estimate rolls a design stage's lines into its parent's totals too (phase_chain), so a
	// parent's missing_cost includes its children's: its own count is the difference.
	const missing = (n) => Number(((phaseTotals || {})[String(n)] || {}).missing_cost) || 0;
	for (const node of tree || []) {
		const own = missing(node.number) - node.children.reduce((sum, c) => sum + missing(c), 0);
		if (own > 0) {
			open.add(node.number); // the parent's own lines need a cost: open it, its stages stay folded
			return open;
		}
		const child = node.children.find((c) => missing(c) > 0);
		if (child !== undefined) {
			open.add(node.number);
			open.add(child);
			return open;
		}
	}
	return open;
}

const esc = (s) => frappe.utils.escape_html(s === null || s === undefined ? "" : String(s));
const money = (n) =>
	(Number(n) || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (n) => `${Math.round((Number(n) || 0) * 10) / 10}%`;
const qtyText = (n) => String(Math.round((Number(n) || 0) * 1000) / 1000);

export function phase_label(frm, number) {
	const row = (frm.doc.phases || []).find((p) => em.phase_number(p.phase_number) === number);
	return (row && row.label) || DEFAULT_PHASE_LABELS[number] || (number ? `Phase ${number}` : "Lines");
}

/** Phases to draw, top level first with their sub-phases after, from phase rows and line phases. */
export function phase_tree(phases, lines) {
	const numbers = new Set();
	for (const p of phases || []) {
		const n = em.phase_number(p.phase_number);
		if (n) em.phase_chain(n).forEach((x) => numbers.add(x));
	}
	let unphased = false;
	for (const l of lines || []) {
		const n = em.phase_number(l.phase_number);
		if (n) em.phase_chain(n).forEach((x) => numbers.add(x));
		else unphased = true;
	}
	const tops = [...numbers].filter((n) => em.top_phase(n) === n).sort((a, b) => a - b);
	const tree = tops.map((top) => ({
		number: top,
		children: [...numbers].filter((n) => n !== top && em.top_phase(n) === top).sort((a, b) => a - b),
	}));
	if (unphased || !tree.length) tree.push({ number: 0, children: [] });
	return tree;
}

function state(frm) {
	// Kept on the form object, which Desk reuses for every Estimate opened in the tab, so it starts over
	// when the document changes (after New Revision, say) instead of carrying one estimate's folds to the next.
	const s = frm.__estimate_editor;
	if (!s || s.doc !== frm.doc.name) {
		frm.__estimate_editor = {
			doc: frm.doc.name,
			open: null,
			more: new Set(),
			codes: s ? s.codes : null,
			setup: s ? s.setup : null,
			revisions: null,
		};
	}
	return frm.__estimate_editor;
}

function canCost(frm) {
	return !!(frm.perm && frm.perm[1] && frm.perm[1].read);
}

function priced(frm) {
	return em.price_estimate(frm.doc, frm.doc.phases || [], frm.doc.lines || []);
}

function lineResults(frm) {
	const p = priced(frm);
	const byName = {};
	(frm.doc.lines || []).forEach((l, i) => (byName[l.name] = p.lines[i]));
	return { p, byName };
}

async function loadCodes(frm) {
	const s = state(frm);
	if (s.codes) return s.codes;
	if (window.__sf_estimate_codes) return (s.codes = window.__sf_estimate_codes);
	try {
		const r = await frappe.call({ method: "erpnext_enhancements.api.estimating.cost_codes", type: "GET" });
		s.codes = window.__sf_estimate_codes = r.message || [];
	} catch (e) {
		s.codes = [];
	}
	return s.codes;
}

// The value streams' templates (the phases a tick adds) and the per-phase description suggestions, once
// per page like the cost codes (new templates or descriptions show after a reload). A failure is not kept:
// the editor works without suggestions, a tick says the phases were not added, and the next call tries again.
async function loadSetup(frm) {
	const s = state(frm);
	if (s.setup) return s.setup;
	if (window.__sf_estimate_setup) return (s.setup = window.__sf_estimate_setup);
	let r = null;
	try {
		r = await frappe.call({ method: "erpnext_enhancements.api.estimating.stream_setup", type: "GET" });
	} catch (e) {
		r = null;
	}
	if (!r || !r.message) return { templates: [], suggestions: {}, failed: true };
	return (s.setup = window.__sf_estimate_setup = r.message);
}

// ---------------------------------------------------------------------------------------- revisions
// The owner's review, 2026-12-08: an estimate opens on its latest revision, and the earlier, frozen ones are
// a pick away in a Revision list on the Lines card.

/** The statuses that freeze an estimate: a superseded revision, and a change order request once it is decided
 * (the 2026-12-10 meeting). The server refuses an edit to any of them (Estimate.refuse_frozen_edit). */
export const FROZEN_STATUSES = ["Superseded", "Approved", "Not Approved"];

/** Whether the estimate is frozen. Pure. */
export function frozen(doc) {
	return !!doc && FROZEN_STATUSES.includes(doc.status);
}

/** The banner over a decided change order request, or "". Pure, for the node test. */
export function decided_banner(doc) {
	if (!doc) return "";
	if (doc.status === "Approved") {
		const co = doc.change_order
			? `change order <a href="/desk/change-order/${encodeURIComponent(doc.change_order)}">${esc(doc.change_order)}</a>`
			: "its change order";
		return `<div class="banner"><span><b>Approved.</b> This change order request made ${co}, which is now the record. It stays as it was approved.</span></div>`;
	}
	if (doc.status === "Not Approved") {
		return `<div class="banner"><span><b>Not approved.</b> This change order request stays as it was turned down. Start a new revision from Actions to revise it.</span></div>`;
	}
	return "";
}

/** The custom-line review as a chip on a line's tag line (the 2026-12-10 meeting), or "". Pure. */
export function review_chip(status) {
	if (status === "Needs Review") return chip("custom: needs review", "warn");
	if (status === "Approved One-off") return chip("custom: one-off", "neutral");
	return "";
}

/** The statuses a revision can have when a newer one exists: superseded, or a change order request turned
 * down and then revised (api.estimating.new_revision keeps Not Approved on it). */
export const REVISED_STATUSES = ["Superseded", "Not Approved"];

/** Whether this estimate can have other revisions at all: a later one may follow it, or it names an earlier one. */
export function has_revisions(doc) {
	return !!(doc && (doc.previous_revision || REVISED_STATUSES.includes(doc.status)));
}

/** The Revision list's option text: "Revision 2 · Superseded · 12-01-2026". Pure, for the node test. */
export function revision_label(row, fmt_date) {
	const parts = [`Revision ${row.revision || 1}`];
	if (row.status) parts.push(row.status);
	if (row.transaction_date) parts.push(fmt_date ? fmt_date(row.transaction_date) : row.transaction_date);
	return parts.join(" · ");
}

/**
 * Where a revision opened in this tab should go: the latest revision's name, or null to stay. Only a
 * superseded revision, or a turned-down request that was revised, moves; only to a newer one the user can
 * read (a Not Approved one with nothing newer is the latest, and stays); and never one picked on purpose from
 * the list (`picked`, kept per tab in sessionStorage), so the earlier revisions stay reachable. Pure.
 */
export function latest_to_open(doc, chain, picked) {
	if (!doc || doc.__islocal || !REVISED_STATUSES.includes(doc.status) || picked) return null;
	if (!chain || !chain.latest || chain.latest === doc.name) return null;
	return (chain.revisions || []).some((r) => r.name === chain.latest) ? chain.latest : null;
}

const PICK_KEY = "sf_estimate_revision_picked:";

function picked_here(name) {
	try {
		return window.sessionStorage.getItem(PICK_KEY + name) === "1";
	} catch (e) {
		return false;
	}
}

function mark_picked(name) {
	try {
		window.sessionStorage.setItem(PICK_KEY + name, "1");
	} catch (e) {
		// Private mode without storage: the pick still opens; the next refresh may follow the latest again.
	}
}

function loadRevisions(frm) {
	const s = state(frm);
	// Read again once the estimate is saved or issued: its own status in the list changes then. One read
	// at a time: the redirect and the first draw both ask on opening, and share the answer.
	if (s.revisionsAt === frm.doc.modified && s.revisionsLoading) return s.revisionsLoading;
	s.revisionsAt = frm.doc.modified;
	s.revisionsLoading = (async () => {
		if (!has_revisions(frm.doc) || frm.is_new()) return (s.revisions = { latest: frm.doc.name, revisions: [] });
		let r = null;
		try {
			r = await frappe.call({
				method: "erpnext_enhancements.api.estimating.revisions",
				type: "GET",
				args: { estimate: frm.doc.name },
			});
		} catch (e) {
			r = null;
		}
		return (s.revisions = (r && r.message) || { latest: frm.doc.name, revisions: [] });
	})();
	return s.revisionsLoading;
}

// Whether this history entry was shown before, so the user came back to it with Back or Forward (or a
// reload). Each Estimate opening stamps its entry; a link or a set_route makes a new, unstamped one.
function seen_entry(name) {
	try {
		return !!(window.history.state && window.history.state.sf_estimate_seen === name);
	} catch (e) {
		return false;
	}
}

function stamp_entry(name) {
	try {
		window.history.replaceState(Object.assign({}, window.history.state, { sf_estimate_seen: name }), "");
	} catch (e) {
		// No history API: the redirect below still runs, as it did before.
	}
}

// Whether the page still shows this estimate: the redirect waits on a request, and the user may have left.
function on_route(name) {
	const r = frappe.get_route ? frappe.get_route() : null;
	return !!r && r[0] === "Form" && r[1] === "Estimate" && r[2] === name;
}

/**
 * Opened on a superseded revision (or a turned-down request since revised), go to the latest one instead.
 * The route is replaced, not pushed, so Back leaves the estimate rather than landing on the old revision and
 * being sent forward again. Never on an entry reached by Back or Forward (the owner's rule: they must keep
 * working), never once the user has left the page, and once per opening: the flag lives in the per-document
 * state, so reopening the same superseded revision later follows again.
 */
export async function follow_latest(frm) {
	if (frm.is_new()) return;
	const s = state(frm);
	if (s.followed) return;
	s.followed = true;
	const name = frm.doc.name;
	const returning = seen_entry(name);
	stamp_entry(name);
	if (!REVISED_STATUSES.includes(frm.doc.status) || returning) return;
	const chain = await loadRevisions(frm);
	if (frm.doc.name !== name || !on_route(name)) return; // the user moved on meanwhile
	const target = latest_to_open(frm.doc, chain, picked_here(name));
	if (!target) return;
	const row = chain.revisions.find((r) => r.name === target);
	frappe.route_flags.replace_route = true;
	frappe.set_route("Form", "Estimate", target);
	frappe.show_alert({
		message: __("Opened revision {0}, the latest. Earlier revisions are in the Revision list on the Lines card.", [
			row ? row.revision : "",
		]),
		indicator: "blue",
	}, 7);
}

function open_revision(name) {
	if (!name) return;
	mark_picked(name);
	frappe.set_route("Form", "Estimate", name);
}

function revisionPicker(frm) {
	const chain = state(frm).revisions;
	const rows = (chain && chain.revisions) || [];
	if (rows.length < 2) return "";
	const fmt = (d) => (typeof frappe !== "undefined" && frappe.datetime ? frappe.datetime.str_to_user(d) : d);
	return `<label class="rev"><span class="muted">Revision</span>
		<select class="rev-in" data-rev="1" aria-label="Revision">${rows
			.map(
				(r) =>
					`<option value="${esc(r.name)}"${r.name === frm.doc.name ? " selected" : ""}>${esc(revision_label(r, fmt))}${
						r.name === chain.latest ? " (latest)" : ""
					}</option>`
			)
			.join("")}</select><button class="sf-btn sf-btn--secondary rev-go" type="button" data-act="rev-go">OPEN</button></label>`;
}

// ------------------------------------------------------------------------------------------ drawing

// The row's classification as one tap target (the v2 mockup's single tag line, the operations manager 2026-11-06): the cost
// type badge, the cost code ("no cost code" when blank) and the basis flags. Its editors are in MORE,
// which a new line opens on its own. Redrawn in place on a type, code or basis edit (refreshTag).
function tagLineHtml(line, more, codes) {
	const byOthers = !!line.by_others;
	// The combined code first when the line has an activity: "600-E EQUIPMENT", Expense as OTHER (C8).
	const word = (COST_TYPE_WORDS[line.cost_type] || String(line.cost_type || "")).toUpperCase();
	const field = activity_cost_code(normalize_activity(line.activity_code), line.cost_type);
	const tag = byOthers ? "BY OTHERS" : field ? `${field} ${word}` : word;
	const note = line.cost_code ? code_activity_note(line.cost_code, normalize_activity(line.activity_code), codes) : null;
	const flags = [
		line.basis === "Allowance" ? "allowance" : "",
		line.basis && line.basis !== "Allowance" ? String(line.basis).toLowerCase() : "",
	]
		.filter(Boolean)
		.join(" · ");
	const codeText = line.cost_code ? esc(line.cost_code) : chip("no cost code", "warn");
	return `<button type="button" class="tagline" data-act="more" data-row="${esc(line.name)}" aria-expanded="${!!more}"
		title="Cost type, activity, cost code and basis"><span class="tag t-${esc(String(line.cost_type || "").toLowerCase())}${
			byOthers ? " t-oth" : ""
		}">${esc(tag)}</span><span class="code-ro">${codeText}</span>${flags ? `<span class="flag">${esc(flags)}</span>` : ""}${
			note ? `<span class="flag" title="${esc(note)}">${esc(note)}</span>` : ""
		}${review_chip(line.review_status)}</button>`;
}

function refreshTag(frm, line) {
	const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
	const el = wrap && wrap.get(0).querySelector(`.row[data-row="${CSS.escape(line.name)}"] .tagline`);
	if (!el) return;
	// The contents only, never the node: a tap on the tag line can land between the code input's change
	// and this refresh, and replacing the focused button would drop focus to the page.
	const fresh = document.createElement("div");
	fresh.innerHTML = tagLineHtml(line, state(frm).more.has(line.name), state(frm).codes);
	el.innerHTML = fresh.firstElementChild.innerHTML;
}

function lineRow(frm, line, result, cost) {
	const k = (f) => `${line.name}:${f}`;
	const ro = !frm.__estimate_editable;
	const dis = ro ? " disabled" : "";
	const types = em.COST_TYPES.map(
		(t) => `<option value="${esc(t)}"${t === line.cost_type ? " selected" : ""}>${esc(cost_type_text(t))}</option>`
	).join("");
	const activity = normalize_activity(line.activity_code);
	const offered = ACTIVITY_CODES.filter(([c]) => !REFUSED_ACTIVITIES.includes(c) || c === activity);
	if (activity && !offered.some(([c]) => c === activity)) offered.push([activity, ""]); // keep an odd value visible
	const activities = [`<option value="">No activity</option>`]
		.concat(
			offered.map(
				([c]) => `<option value="${esc(c)}"${c === activity ? " selected" : ""}>${esc(activity_title(c))}</option>`
			)
		)
		.join("");
	const basis = BASIS.map(
		(b) => `<option value="${esc(b)}"${b === (line.basis || "") ? " selected" : ""}>${esc(b || "Basis")}</option>`
	).join("");
	const byOthers = !!line.by_others;
	const needs = result && result.needs_cost;
	const more = state(frm).more.has(line.name);

	let costCell = "";
	if (cost) {
		costCell = `<span class="n cst"><span class="lab">Unit cost</span>${
			byOthers
				? ""
				: `<input type="number" inputmode="decimal" min="0" step="0.01" aria-label="Unit cost" data-key="${k(
						"unit_cost"
				  )}" data-field="unit_cost" class="${needs ? "need" : ""}" value="${
						line.unit_cost ? esc(line.unit_cost) : ""
				  }" placeholder="needed"${dis}>`
		}<button type="button" class="sf-btn sf-btn--quiet est-xs" data-act="fill" data-row="${esc(line.name)}"${
			needs && line.sheet_price && !ro ? "" : " hidden"
		}>FROM PRICE</button></span>`;
	}
	const tagLine = tagLineHtml(line, more, state(frm).codes);
	const moreBlock = more
		? `<div class="more">
			<label><span>Cost type</span><select aria-label="Cost type" data-key="${k("cost_type")}" data-field="cost_type"${dis}>${types}</select></label>
			<label><span>Cost code</span><input type="text" class="code" list="sf-est-codes" aria-label="Cost code" data-key="${k(
				"cost_code"
			)}" data-field="cost_code" value="${esc(line.cost_code || "")}" placeholder="cost code"${dis}></label>
			<label><span>Activity</span><select aria-label="Activity code" data-key="${k("activity_code")}" data-field="activity_code"${dis}>${activities}</select></label>
			<label><span>Basis</span><select aria-label="Basis" data-key="${k("basis")}" data-field="basis"${dis}>${basis}</select></label>
			<label><span>Phase</span><input type="number" inputmode="numeric" min="0" step="10" data-key="${k(
				"phase_number"
			)}" data-field="phase_number" value="${esc(em.phase_number(line.phase_number) || "")}" placeholder="0"${dis}></label>
			<label><span>Sheet price</span><input type="number" inputmode="decimal" min="0" step="0.01" data-key="${k(
				"sheet_price"
			)}" data-field="sheet_price" value="${line.sheet_price ? esc(line.sheet_price) : ""}"${dis}></label>
			<label><span>Unit</span><input type="text" data-key="${k("uom")}" data-field="uom" value="${esc(
				line.uom || ""
			)}"${dis}></label>
			${
				cost
					? OVERRIDES.filter(([f]) => !(f === "markup_override" && line.cost_type === "Labor")).map(
							([f, label]) =>
								`<label><span>${esc(label)}</span><input type="text" inputmode="decimal" data-key="${k(
									f
								)}" data-field="${f}" value="${esc(line[f] || "")}" placeholder="${esc(
									inheritedRate(frm, line, f)
								)}"${dis}>${
									em.FACTOR_OVERHEADS[f.replace("_override", "")]
										? `<small class="est-readout">${esc(em.factor_readout(f, line[f]))}</small>`
										: ""
								}</label>`
					  ).join("")
					: ""
			}
			<label class="chk"><input type="checkbox" data-key="${k("by_others")}" data-field="by_others"${
				byOthers ? " checked" : ""
			}${dis}><span>By others (not billed)</span></label>
			${
				review_offered(state(frm).setup, frm.doc.status, line.review_status)
					? `<button type="button" class="sf-btn sf-btn--secondary est-sm" data-act="review" data-row="${esc(line.name)}">REVIEW CUSTOM LINE</button>`
					: ""
			}
			${ro ? "" : `<button type="button" class="sf-btn est-sm est-danger" data-act="delete" data-row="${esc(line.name)}">REMOVE LINE</button>`}
		</div>`
		: "";

	return `<div class="row${byOthers ? " oth" : ""}${line.basis === "Design" ? " design" : ""}" data-row="${esc(
		line.name
	)}">
		<span class="desc"><input type="text" class="desc-in" aria-label="Description" role="combobox" aria-autocomplete="list"
			aria-expanded="false" autocomplete="off" data-key="${k("description")}" data-field="description" value="${esc(
				line.description || ""
			)}" placeholder="Describe the line, or pick a suggestion"${dis}>
			<span class="sub">${tagLine}</span>
		</span>
		<span class="q"><span class="lab">Qty</span>${
			byOthers
				? ""
				: `<input type="number" inputmode="decimal" min="0" step="any" aria-label="Quantity" data-key="${k(
						"qty"
				  )}" data-field="qty" value="${esc(qtyText(line.qty))}"${dis}><small>${esc(line.uom || "")}</small>`
		}</span>
		${costCell}
		${cost ? `<span class="n"><span class="lab">Markup</span><span data-cell="markup"></span></span>` : ""}
		<span class="n"><span class="lab">Unit price</span><span data-cell="unit_price"></span></span>
		<span class="n"><span class="lab">Line total</span><b data-cell="amount"></b></span>
		${cost ? `<span class="n"><span class="lab">Margin</span><span data-cell="margin"></span></span>` : ""}
		<span class="act"><button type="button" class="sf-btn sf-btn--quiet est-xs" data-act="more" data-row="${esc(
			line.name
		)}" aria-expanded="${more}" title="More">${more ? "LESS" : "MORE"}</button></span>
		${moreBlock}
	</div>`;
}

/** Whether a line's MORE block offers REVIEW CUSTOM LINE. Pure; the twin of api.estimating.review_custom_line.
 * Finance or a project manager (stream_setup's `review.can_review`) settles a line marked Needs Review. The
 * Estimating Settings switch (`review.enabled`) is not asked: it decides whether a save flags a custom line,
 * and a line flagged while it was on keeps its chip after it is turned off, so the button stays with it.
 * Never on a superseded revision: the newest one is where the line lives on. */
export function review_offered(setup, doc_status, review_status) {
	return !!(
		setup &&
		setup.review &&
		setup.review.can_review &&
		doc_status !== "Superseded" &&
		review_status === "Needs Review"
	);
}

async function reviewLine(frm, name) {
	const line = lineDoc(frm, name);
	if (!line) return;
	if (frm.is_dirty() || line.__islocal) {
		frappe.msgprint(__("Save the estimate first, then review the line."));
		return;
	}
	const setup = state(frm).setup || {};
	const ticked = ticked_streams(frm.doc);
	const guess = (setup.templates || []).find((t) => ticked.includes(t.value_stream));
	const d = new frappe.ui.Dialog({
		title: __("Review custom line"),
		fields: [
			{ fieldname: "what", fieldtype: "HTML", options: `<p><b>${esc(line.description)}</b></p>` },
			{
				fieldname: "decision",
				fieldtype: "Select",
				label: __("Decision"),
				reqd: 1,
				default: "one_off",
				options: [
					{ value: "one_off", label: __("Approve as a one-off for this estimate") },
					{ value: "catalog", label: __("Add to a template, so it is suggested next time") },
				],
			},
			{
				fieldname: "template",
				fieldtype: "Link",
				options: "Estimate Template",
				label: __("Template"),
				default: guess ? guess.name : "",
				depends_on: "eval:doc.decision === 'catalog'",
				mandatory_depends_on: "eval:doc.decision === 'catalog'",
				description: __("It goes under the template's phase whose name matches this line's phase."),
			},
		],
		primary_action_label: __("Save Review"),
		primary_action: async (v) => {
			d.hide(); // first, so a double click cannot send it twice
			let r = null;
			try {
				r = await frappe.call({
					method: "erpnext_enhancements.api.estimating.review_custom_line",
					args: { estimate: frm.doc.name, line: name, decision: v.decision, template: v.decision === "catalog" ? v.template : null },
					freeze: true,
				});
			} catch (e) {
				return; // frappe has shown the reason
			}
			if (!r || !r.message) return;
			if (v.decision === "catalog") {
				// The template's lines feed the suggestions: read them again on the next draw.
				window.__sf_estimate_setup = null;
				state(frm).setup = null;
			}
			await frm.reload_doc();
		},
	});
	d.show();
}

function inheritedRate(frm, line, field) {
	const name = field.replace("_override", "");
	const phases = {};
	for (const p of frm.doc.phases || []) phases[em.phase_number(p.phase_number)] = p;
	const probe = Object.assign({}, line, { [field]: "" });
	try {
		const v = name === "markup" ? em.resolve_markup(probe, frm.doc) : em.resolve(name, probe, phases, frm.doc);
		// Insurance is typed as a multiplier, so the inherited value shows as one: 2% added reads 1.02.
		return em.FACTOR_OVERHEADS[name] ? `${em.pct_factor(v)}` : `${v}`;
	} catch (e) {
		return "";
	}
}

function header(cost) {
	return `<div class="row hd"><span class="l">Description</span><span>Qty</span>${
		cost ? "<span>Unit cost</span><span>Markup</span>" : ""
	}<span>Unit price</span><span>Line total</span>${cost ? "<span>Margin</span>" : ""}<span></span></div>`;
}

function phaseBlock(frm, number, nested, linesHere, cost) {
	const s = state(frm);
	const ro = !frm.__estimate_editable;
	// A phase with no line yet is just its ADD LINE, so it is drawn open: every phase has one under it.
	const open = s.open.has(number) || (!linesHere.length && !ro);
	const title = number ? `${number} ${phase_label(frm, number)}` : phase_label(frm, 0);
	let body = "";
	if (open) {
		body =
			(linesHere.length ? header(cost) : "") +
			linesHere.map((l) => lineRow(frm, l, null, cost)).join("") +
			(ro
				? ""
				: `<div class="addrow"><button class="sf-btn sf-btn--secondary est-sm" type="button" data-act="add" data-phase="${number}" aria-label="${esc(
						number ? `Add a line to ${number} ${phase_label(frm, number)}` : "Add a line"
					)}">+ ADD LINE</button></div>`);
	}
	return `<div class="phase${nested ? " nested" : ""}" data-phase="${number}">
		<button type="button" class="ph" data-act="toggle" data-phase="${number}" aria-expanded="${open}">
			<svg viewBox="0 0 20 20" aria-hidden="true" style="transform:${open ? "rotate(90deg)" : "none"}"><path d="M7 4l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2"></path></svg>
			<span class="t">${esc(title)}</span>
			<span class="s" data-phase-sum="${number}"></span>
			<span class="a" data-phase-amt="${number}"></span>
		</button>
		${body}
	</div>`;
}

function draw(frm) {
	const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
	if (!wrap) return;
	const s = state(frm);
	const cost = canCost(frm);
	const lines = frm.doc.lines || [];
	const tree = phase_tree(frm.doc.phases, lines);
	frm.__estimate_editable = !!(!frozen(frm.doc) && frm.perm && frm.perm[0] && frm.perm[0].write);

	if (s.open === null) s.open = initial_open(tree, lines, priced(frm).phases);

	const byPhase = {};
	for (const l of lines) (byPhase[em.phase_number(l.phase_number)] = byPhase[em.phase_number(l.phase_number)] || []).push(l);
	const blocks = tree
		.map(
			(node) =>
				phaseBlock(frm, node.number, false, byPhase[node.number] || [], cost) +
				node.children.map((c) => phaseBlock(frm, c, true, byPhase[c] || [], cost)).join("")
		)
		.join("");

	const zeroRates = cost && !RATE_FIELDS.some((f) => em.rate_is_set(f, frm.doc[f]));
	const ro = !frm.__estimate_editable;
	const html = `<div class="sf-est${cost ? "" : " nocost"}">
		${
			zeroRates
				? `<div class="banner warn"><span><b>Every rate on this estimate is zero</b>, so prices equal cost. Set the markups and overheads under Rates at the top of the form, or on the rate card${
						frm.doc.rate_card
							? ` <a href="/desk/estimate-rate-card/${encodeURIComponent(frm.doc.rate_card)}">${esc(frm.doc.rate_card)}</a>`
							: ""
				  } for every new estimate.</span></div>`
				: ""
		}
		${frm.doc.status === "Superseded" ? `<div class="banner"><span><b>Superseded.</b> This revision stays as it was quoted; change the newer one.</span></div>` : ""}
		${decided_banner(frm.doc)}
		<div class="cols">
			<div class="main">
				<div class="sf-card est-card lines-card">
					<div class="cardhead">
						<h2>Lines</h2>
						<span class="muted" data-cell="linecount"></span>
						${revisionPicker(frm)}
						<span class="tools">
							${ro ? "" : `<button class="sf-btn sf-btn--secondary est-sm" type="button" data-act="addphase">+ PHASE</button>`}
						</span>
					</div>
					<div class="banner fillall" data-cell="fillall" hidden><span data-cell="filltext"></span>
						<button class="sf-btn sf-btn--secondary est-sm" type="button" data-act="fillall">BACK-FILL ALL FROM PRICE</button></div>
					${blocks}
					<div class="ph total"><span class="sp"></span><span class="t">All phases</span><span class="s" data-cell="allsum"></span><span class="a" data-cell="alltotal"></span></div>
				</div>
			</div>
			<div class="side">
				<div class="sf-card est-card" data-cell="totals"></div>
				<div class="sf-card est-card" data-cell="ready"></div>
			</div>
		</div>
		${
			ro
				? ""
				: `<div class="bar"><span class="bar-total" data-cell="bartotal"></span>
			<button class="sf-btn sf-btn--secondary" type="button" data-act="save">SAVE</button>
			${can_quote("read") ? `<button class="sf-btn sf-btn--secondary" type="button" data-act="preview">PREVIEW QUOTATION</button>` : ""}
			<button class="sf-btn sf-btn--primary" type="button" data-act="issue">ISSUE QUOTATION</button></div>`
		}
		<datalist id="sf-est-codes">${(s.codes || [])
			.map((c) => `<option value="${esc(c.code)}">${esc(c.title)}</option>`)
			.join("")}</datalist>
	</div>`;
	wrap.html(html);
	bind(frm, wrap.get(0));
	numbers(frm);
}

/** Update every computed figure in place; no inputs are touched, so focus and typing survive. */
function numbers(frm) {
	const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
	if (!wrap) return;
	const root = wrap.get(0);
	const cost = canCost(frm);
	const { p, byName } = lineResults(frm);
	const set = (sel, text, scope = root) => {
		const el = scope.querySelector(sel);
		if (el) el.textContent = text;
	};

	for (const line of frm.doc.lines || []) {
		const row = root.querySelector(`.row[data-row="${CSS.escape(line.name)}"]`);
		const r = byName[line.name];
		if (!row || !r) continue;
		const byOthers = !!line.by_others;
		set('[data-cell="amount"]', byOthers ? "not billed" : r.amount ? money(r.amount) : "—", row);
		set('[data-cell="unit_price"]', byOthers ? "by others" : r.unit_price ? money(r.unit_price) : "—", row);
		if (cost) {
			set('[data-cell="markup"]', byOthers ? "" : r.priced ? markup_text(line, r) : "price only", row);
			set('[data-cell="margin"]', byOthers ? "" : r.priced ? pct(r.margin_pct) : "—", row);
			const input = row.querySelector('input[data-field="unit_cost"]');
			if (input) input.classList.toggle("need", !!r.needs_cost);
			const fill = row.querySelector('[data-act="fill"]');
			if (fill) fill.hidden = !(r.needs_cost && Number(line.sheet_price) && frm.__estimate_editable);
		}
	}
	for (const [number, b] of Object.entries(p.phases)) {
		const amt = root.querySelector(`[data-phase-amt="${number}"]`);
		if (amt) amt.textContent = money(b.amount);
		const sum = root.querySelector(`[data-phase-sum="${number}"]`);
		if (sum) {
			const lines = `${b.line_count} ${b.line_count === 1 ? "line" : "lines"}`;
			sum.textContent = b.missing_cost
				? `${lines} · ${b.missing_cost} without cost`
				: cost
				? `${lines} · cost ${money(b.cost_amount)}`
				: lines;
		}
	}
	root.querySelectorAll("[data-phase-amt]").forEach((el) => {
		if (!p.phases[el.dataset.phaseAmt]) el.textContent = money(0);
	});

	const t = p.totals;
	set('[data-cell="linecount"]', `${t.line_count} ${t.line_count === 1 ? "line" : "lines"} · a dashed cost is still needed`);
	set('[data-cell="alltotal"]', money(t.amount));
	set('[data-cell="bartotal"]', money(t.amount));
	set('[data-cell="allsum"]', cost ? `cost ${money(t.cost_amount)} · margin ${t.priced_amount ? pct(t.margin_pct) : "—"}` : "");

	const fillable = (frm.doc.lines || []).filter((l) => byName[l.name] && byName[l.name].needs_cost && Number(l.sheet_price));
	const fillBanner = root.querySelector('[data-cell="fillall"]');
	if (fillBanner) {
		fillBanner.hidden = !(cost && fillable.length && frm.__estimate_editable);
		set(
			'[data-cell="filltext"]',
			`${fillable.length} ${fillable.length === 1 ? "line carries" : "lines carry"} a sheet price but no cost. Back-fill divides the price by the line's rates so the margin shows; adjust any line after.`
		);
	}

	const totals = root.querySelector('[data-cell="totals"]');
	if (totals) {
		totals.innerHTML = `<h2>Totals</h2><div class="kv">
			<span class="k">Price, all lines</span><span class="v big">${money(t.amount)}</span>
			${
				cost
					? `<span class="k">Cost, priced lines</span><span class="v">${money(t.cost_amount)}</span>
			${cost_breakdown(frm, byName)
				.map(([type, amount]) => `<span class="k sub">${esc(COST_TYPE_LABELS[type] || type)}</span><span class="v sub">${money(amount)}</span>`)
				.join("")}
			<span class="k">Margin, priced lines</span><span class="v">${t.priced_amount ? `${money(t.margin_amount)} · ${pct(t.margin_pct)}` : "—"}</span>
			<span class="k">Commission, internal</span><span class="v">${money(t.commission_amount)}</span>
			<span class="k">Margin after commission</span><span class="v">${t.priced_amount ? `${money(t.net_margin_amount)} · ${pct(t.net_margin_pct)}` : "—"}</span>`
					: ""
			}
			<span class="k">Lines without a cost yet</span><span class="v">${chip(String(t.missing_cost), t.missing_cost ? "danger" : "good")}</span>
		</div>${
			cost
				? `<div class="muted">Labor burden ×${esc(factor_text(frm.doc.labor_burden_factor))} on labor, as cost; markup by cost type, none on labor; then contingency ${esc(frm.doc.contingency_pct || 0)}%, insurance ×${esc(
						factor_text(frm.doc.insurance_factor)
				  )} and fee ${esc(frm.doc.fee_pct || 0)}% on the cost of work; use tax ${esc(
						frm.doc.tax_pct || 0
				  )}% on material and equipment. Cost and margin show only to Estimator, Finance and Executive roles.</div>`
				: ""
		}`;
	}
	const ready = root.querySelector('[data-cell="ready"]');
	if (ready) {
		const ok = !t.missing_cost && !t.missing_code;
		// Counted, never required: a blank activity does not hold back a quotation or acceptance (D4).
		const noActivity = missing_activity(frm.doc.lines);
		ready.innerHTML = `<h2>Ready to accept?</h2>
			<div class="chk"><i class="${t.missing_cost ? "bad" : "good"}"></i><span>Cost on every line: <b>${
			t.missing_cost ? `${t.missing_cost} missing` : "complete"
		}</b></span></div>
			<div class="chk"><i class="${t.missing_code ? "warn" : "good"}"></i><span>Cost code on every line: <b>${
			t.missing_code ? `${t.missing_code} missing` : "complete"
		}</b></span></div>
			<div class="chk"><i class="${noActivity ? "warn" : "good"}"></i><span>Activity code on every line: <b>${
			noActivity ? `${noActivity} missing` : "complete"
		}</b></span></div>
			<div class="chk"><i class="good"></i><span>Allowances named on the quotation: <b>${t.allowance_count}</b></span></div>
			<div class="muted">${
				ok
					? "Every line is priced and coded. This revision can be accepted into a contract."
					: "A quotation can be issued now. Accepting it into a contract needs every line priced and coded."
			}${frm.doc.quotation ? ` Quotation: <a href="/desk/quotation/${encodeURIComponent(frm.doc.quotation)}">${esc(frm.doc.quotation)}</a>.` : ""}</div>`;
	}
}

/** A multiplier as it reads: blank or 0 is "none", which is 1.00. Pure. */
export function factor_text(value) {
	const n = Number(value) || 1;
	return n.toFixed(2);
}

/** How a cost type reads in the totals: the rate labels say "Subcontractor" since the owner's review. */
export const COST_TYPE_LABELS = { Subcontract: "Subcontractor" };

/**
 * A line's Markup cell: what is added to its unit cost to make its unit price. A labor line's burden and a
 * taxed line's use tax are cost, not markup, so they are named first, or the figures on the row would not
 * add up (10 h at 85, burden 1.35, 10% fee: "burden ×1.35 + 10%" for a unit price of 126.23). The burden
 * shows as the multiplier it is entered as (the 2026-12-09 meeting); the rest are percents. Pure.
 */
export function markup_text(line, r) {
	const added = pct((Number(r.markup_pct) || 0) + (Number(r.contingency_pct) || 0) + (Number(r.insurance_pct) || 0) + (Number(r.fee_pct) || 0));
	const burden = em.BURDENED_COST_TYPES.includes(line.cost_type) ? Number(r.burden_pct) || 0 : 0;
	const tax = em.TAXED_COST_TYPES.includes(line.cost_type) ? Number(r.tax_pct) || 0 : 0;
	if (burden) return `burden ×${em.pct_factor(burden)} + ${added}`;
	if (tax) return `${pct(tax)} tax + ${added}`;
	return added;
}

/**
 * The cost of the priced lines by cost type, for the rows indented under "Cost, priced lines" (the owner's
 * review, 2026-12-08): Material and Labor always, the other types only when they carry a cost. The rows add
 * up to that cost: an unpriced line's cost is zero, and a line by others counts in neither. Pure.
 */
export function cost_breakdown(frm, byName) {
	const sums = {};
	for (const line of frm.doc.lines || []) {
		const r = byName[line.name];
		if (!r || !r.priced || line.by_others) continue;
		sums[line.cost_type] = (sums[line.cost_type] || 0) + (Number(r.cost_amount) || 0);
	}
	return em.COST_TYPES.filter((type) => type === "Material" || type === "Labor" || em.round_money(sums[type] || 0)).map(
		(type) => [type, em.round_money(sums[type] || 0)]
	);
}

// ------------------------------------------------------------------------------------------ editing

function lineDoc(frm, name) {
	return (frm.doc.lines || []).find((l) => l.name === name);
}

function redrawSoon(frm) {
	// Next tick: let the field the person tapped take the focus first, then put it back after drawing.
	setTimeout(() => {
		const active = document.activeElement;
		const key = active && active.dataset ? active.dataset.key : null;
		draw(frm);
		if (key) {
			const el = frm.fields_dict.lines_editor.$wrapper.get(0).querySelector(`[data-key="${CSS.escape(key)}"]`);
			if (el) el.focus();
		}
	}, 0);
}

async function onChange(frm, el) {
	// The form script redraws the editor when a line field changes in the table view; while the editor
	// itself is writing, that would destroy the field the person just tapped, so it is told to stand by.
	frm.__estimate_editing = true;
	try {
		await applyChange(frm, el);
	} finally {
		frm.__estimate_editing = false;
	}
}

/**
 * Whether an edit should give a Labor line the estimate's labor rate (and hours as its unit). A change of
 * type or code does; a description edit only when it picked a suggestion that filled the line, so fixing a
 * typo changes nothing. Never on a line with a sheet price: its unit cost is 0 by design, and the rate
 * would collapse a lump sum to one hour of labor (review of A2, 2026-12-08). Pure.
 */
export function labor_rate_fill(line, field, filled) {
	if (line.cost_type !== "Labor" || Number(line.unit_cost) || Number(line.sheet_price)) return false;
	return field === "cost_type" || field === "cost_code" || (field === "description" && !!filled);
}

/**
 * Beside an insurance override, as it is typed, what it adds ("= 20% added") or why it is refused: the band
 * cannot catch insurance of 1.2 meant as 1.2%, which is inside it and adds 20% (review of A4).
 */
function showReadout(el) {
	const out = el.parentElement && el.parentElement.querySelector(".est-readout");
	if (out) out.textContent = em.factor_problem(el.dataset.field, el.value) || em.factor_readout(el.dataset.field, el.value);
}

async function applyChange(frm, el) {
	const row = el.closest(".row");
	if (!row) return;
	const line = lineDoc(frm, row.dataset.row);
	if (!line) return;
	const field = el.dataset.field;
	let value = el.type === "checkbox" ? (el.checked ? 1 : 0) : el.value;
	if (["qty", "unit_cost", "sheet_price"].includes(field)) value = Math.max(0, Number(value) || 0);
	if (field === "phase_number") value = em.phase_number(value);
	if (field === "cost_code") value = String(value || "").replace(/\s+/g, " ").trim().toUpperCase();
	if (field === "activity_code") {
		value = normalize_activity(value);
		const problem = activity_problem(value);
		if (problem) {
			frappe.show_alert({ message: frappe.utils.escape_html(problem), indicator: "orange" });
			el.value = normalize_activity(line.activity_code);
			return;
		}
	}
	if (em.FACTOR_OVERHEADS[field.replace("_override", "")]) {
		// A multiplier: "3%" or a 2 meaning 2% is put back with the reason, never priced as x3 or x2. 0 means none.
		const problem = em.factor_problem(field, value);
		if (problem) {
			frappe.show_alert({ message: frappe.utils.escape_html(problem), indicator: "orange" });
			el.value = line[field] || "";
			showReadout(el);
			return;
		}
		if (String(value).trim() !== "" && !Number(em.parse_rate(value))) value = "1";
	}
	await frappe.model.set_value(line.doctype, line.name, field, value);

	let structural = ["phase_number", "by_others", "cost_type", "basis"].includes(field);
	const filled = field === "description" && (await fillFromSuggestion(frm, line));
	if (filled) structural = true;
	if (field === "cost_code") {
		const codes = state(frm).codes || [];
		const hit = codes.find((c) => c.code === value);
		if (hit && hit.cost_type && hit.cost_type !== line.cost_type) {
			await frappe.model.set_value(line.doctype, line.name, "cost_type", hit.cost_type);
			structural = true;
		}
		// The code's home activity (choice C5): fills a blank activity only, never the phase, and never moves
		// an activity the estimator chose. Redrawn so the Activity picker shows it.
		if (hit && hit.activity && !normalize_activity(line.activity_code)) {
			await frappe.model.set_value(line.doctype, line.name, "activity_code", hit.activity);
			structural = true;
		}
	}
	if (labor_rate_fill(line, field, filled)) {
		if (Number(frm.doc.labor_rate)) await frappe.model.set_value(line.doctype, line.name, "unit_cost", frm.doc.labor_rate);
		if (!line.uom || line.uom === "LS") await frappe.model.set_value(line.doctype, line.name, "uom", "h");
		structural = true;
	}
	if (field === "phase_number" && value) state(frm).open.add(value);
	// The tag line shows the type, code and basis: a code edit is not structural, so it would go stale.
	if (["cost_type", "cost_code", "activity_code", "basis", "description"].includes(field)) refreshTag(frm, line);
	if (structural) redrawSoon(frm);
	else numbers(frm);
}

function addLine(frm, phase) {
	const row = frappe.model.add_child(frm.doc, "Estimate Line", "lines");
	row.phase_number = phase || 0;
	row.cost_type = "Material";
	row.qty = 1;
	row.uom = "LS";
	frm.dirty();
	frm.refresh_field("lines");
	state(frm).open.add(phase || 0);
	state(frm).more.add(row.name); // a new line needs its cost type and code: open them
	draw(frm);
	const el = frm.fields_dict.lines_editor.$wrapper.get(0).querySelector(`[data-key="${CSS.escape(row.name)}:description"]`);
	if (el) el.focus();
}

function removeLine(frm, name) {
	const line = lineDoc(frm, name);
	if (!line) return;
	frappe.model.clear_doc(line.doctype, line.name);
	frm.dirty();
	frm.refresh_field("lines");
	state(frm).more.delete(name);
	draw(frm);
}

function rates_for(frm, line) {
	const phases = {};
	for (const p of frm.doc.phases || []) phases[em.phase_number(p.phase_number)] = p;
	return em.line_rates(line, phases, frm.doc);
}

async function backfill(frm, lines) {
	frm.__estimate_editing = true;
	try {
		for (const line of lines) {
			const uc = em.backfill_unit_cost(line.sheet_price, line.qty, line.cost_type, rates_for(frm, line));
			await frappe.model.set_value(line.doctype, line.name, "unit_cost", uc);
		}
	} finally {
		frm.__estimate_editing = false;
	}
	draw(frm);
}

function addPhase(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Add a phase"),
		fields: [
			{
				fieldname: "phase_number",
				fieldtype: "Int",
				label: __("Phase number"),
				reqd: 1,
				description: __("100 to 700. A design stage of a design-build job is 110 to 140, inside 100."),
			},
			{ fieldname: "label", fieldtype: "Data", label: __("Label"), description: __("Blank: the usual name.") },
		],
		primary_action_label: __("Add"),
		primary_action(v) {
			const n = em.phase_number(v.phase_number);
			if (!n) return;
			for (const num of em.phase_chain(n).reverse()) {
				if (!(frm.doc.phases || []).some((p) => em.phase_number(p.phase_number) === num)) {
					const row = frappe.model.add_child(frm.doc, "Estimate Phase", "phases");
					row.phase_number = num;
					row.label = num === n && v.label ? v.label : DEFAULT_PHASE_LABELS[num] || `Phase ${num}`;
				}
			}
			frm.dirty();
			frm.refresh_field("phases");
			state(frm).open.add(n);
			d.hide();
			draw(frm);
		},
	});
	d.show();
}

/** The value streams ticked on the estimate, in the order they add phases (rules.STREAMS; the node suite
 * holds the two lists equal). */
export const STREAMS = [
	["stream_design", "Design"],
	["stream_build", "Build"],
	["stream_custom_panel", "Custom Panel"],
	["stream_event", "Event"],
	["stream_rental", "Rental"], // hidden on the form since v1.895.0; kept for an older estimate that has it
	["stream_product", "Product"],
];

export function ticked_streams(doc) {
	return STREAMS.filter(([field]) => Number(doc[field])).map(([, name]) => name);
}

/** The twin of rules.stream_phases: each phase the ticked streams add, once, its first stream's label. Pure. */
export function stream_phases(streams, templates) {
	const byStream = {};
	for (const t of templates || []) if (t.value_stream && !byStream[t.value_stream]) byStream[t.value_stream] = t;
	const out = new Map();
	for (const stream of streams || []) {
		for (const row of (byStream[stream] || {}).phases || []) {
			const n = em.phase_number(row.phase_number);
			if (n && !out.has(n))
				out.set(n, { phase_number: n, label: String(row.label || "").trim() || DEFAULT_PHASE_LABELS[n] || `Phase ${n}`, scope_text: row.scope_text || "" });
		}
	}
	return [...out.keys()].sort((x, y) => x - y).map((n) => out.get(n));
}

const PHASE_OVERRIDES = ["contingency_override", "insurance_override", "fee_override", "commission_override"];
const trimmed = (v) => String(v == null ? "" : v).trim();

/**
 * Whether a phase row still reads as a template wrote it: its label and scope are one value stream's
 * template row for that number. A phase someone typed into, or added by hand and described, is not. Pure.
 */
export function phase_untouched(row, templates) {
	const n = em.phase_number(row.phase_number);
	const label = trimmed(row.label);
	const scope = trimmed(row.scope_text);
	return STREAMS.some(([, stream]) =>
		stream_phases([stream], templates).some((t) => t.phase_number === n && t.label === label && trimmed(t.scope_text) === scope)
	);
}

/**
 * What ticking or unticking one value stream does to the phase rows (the owner's review, 2026-12-08, and the
 * review of A2 the same day). `changed` is the check field that changed.
 * - A tick adds the phases that stream lists and the estimate lacks, and removes nothing.
 * - An untick removes only that stream's phases that no ticked stream lists, hold no line (in them or in a
 *   stage under them), carry no override, and still read as the template wrote them. A phase added or
 *   edited by hand stays, whatever its number.
 * - A phase that stays and still reads as a template wrote it takes the text of the first ticked stream
 *   (STREAMS order) that lists it, so tick order never decides it, and an unticked stream's scope never
 *   reaches the quotation.
 * Returns { add: [rows], remove: [numbers], rewrite: [rows] }. Pure.
 */
export function stream_phase_changes(doc, templates, changed) {
	const name = (STREAMS.find(([field]) => field === changed) || [])[1];
	const ticked = ticked_streams(doc);
	const have = new Map((doc.phases || []).map((p) => [em.phase_number(p.phase_number), p]));
	const wanted = new Map(stream_phases(ticked, templates).map((r) => [r.phase_number, r]));
	const out = { add: [], remove: [], rewrite: [] };
	if (!name || ticked.includes(name)) {
		const listed = new Set(stream_phases(name ? [name] : ticked, templates).map((r) => r.phase_number));
		out.add = [...wanted.values()].filter((r) => listed.has(r.phase_number) && !have.has(r.phase_number));
	} else {
		const used = new Set();
		for (const l of doc.lines || []) em.phase_chain(l.phase_number).forEach((n) => used.add(n));
		out.remove = stream_phases([name], templates)
			.map((r) => r.phase_number)
			.filter((n) => {
				const row = have.get(n);
				return (
					row &&
					!wanted.has(n) &&
					!used.has(n) &&
					PHASE_OVERRIDES.every((f) => trimmed(row[f]) === "") &&
					phase_untouched(row, templates)
				);
			});
	}
	for (const [n, row] of have) {
		const w = wanted.get(n);
		if (!w || out.remove.includes(n) || !phase_untouched(row, templates)) continue;
		if (trimmed(row.label) !== w.label || trimmed(row.scope_text) !== trimmed(w.scope_text)) out.rewrite.push(w);
	}
	return out;
}

// The form's own test of "may this person change the estimate": the editor's flag is set only once it has
// drawn, and a box can be ticked before that.
function editable(frm) {
	return !!(!frozen(frm.doc) && frm.perm && frm.perm[0] && frm.perm[0].write);
}

/** A value stream was ticked or unticked: add, remove and re-word its phases. Never adds a line. */
export async function apply_streams(frm, changed) {
	if (!editable(frm)) return;
	const setup = await loadSetup(frm);
	if (setup.failed) {
		frappe.show_alert({
			message: __("The value stream templates did not load, so their phases were not added. Reload the page to try again."),
			indicator: "orange",
		});
		return;
	}
	const { add, remove, rewrite } = stream_phase_changes(frm.doc, setup.templates, changed);
	if (!add.length && !remove.length && !rewrite.length) return;
	const find = (n) => (frm.doc.phases || []).find((p) => em.phase_number(p.phase_number) === n);
	for (const n of remove) {
		const row = find(n);
		if (row) frappe.model.clear_doc(row.doctype, row.name);
	}
	for (const r of rewrite) {
		const row = find(r.phase_number);
		if (row) Object.assign(row, { label: r.label, scope_text: r.scope_text });
	}
	for (const r of add) {
		const row = frappe.model.add_child(frm.doc, "Estimate Phase", "phases");
		Object.assign(row, { phase_number: r.phase_number, label: r.label, scope_text: r.scope_text });
	}
	// Phase totals in number order, so 110 to 140 do not land after 700.
	(frm.doc.phases || []).sort((a, b) => em.phase_number(a.phase_number) - em.phase_number(b.phase_number));
	(frm.doc.phases || []).forEach((p, i) => (p.idx = i + 1));
	frm.dirty();
	frm.refresh_field("phases");
	// Before the first draw the folds are not set up yet; the draw opens an empty phase anyway.
	const s = state(frm);
	if (s.open) add.forEach((r) => s.open.add(r.phase_number));
	draw(frm);
}

// ------------------------------------------------------------------------------------------ suggestions

/** How many suggestions show under a description at once; typing searches all of the phase's. */
export const SHOW_SUGGESTIONS = 8;

/**
 * The suggestions for a line's description (the owner's review, 2026-12-08: one name for one thing across
 * estimators, chosen by description, not by cost code). Those that fit its own phase first, then those that
 * fit the phase it nests under (suggestion_fit); within those, the best fit, the ticked streams' template lines,
 * then the most used. Empty text: the top few. Text: the ones containing it, those starting with it first. Free
 * text is always allowed: these only offer. `labels` are the estimate's phase labels by number (phase_labels).
 * Pure.
 */
export function suggestions_for(setup, phase, text, streams, labels) {
	const all = (setup && setup.suggestions) || {};
	const ticked = new Set(streams || []);
	const best = new Map();
	const chain = em.phase_chain(phase);
	(chain.length ? chain : [0]).forEach((n, depth) => {
		const label = n ? label_for(labels, n) : "";
		for (const [key, list] of Object.entries(all)) {
			for (const sg of list || []) {
				const d = String(sg.description || "").toLowerCase();
				if (!d) continue;
				const fit = suggestion_fit(sg, key, n, label);
				if (fit === null) continue;
				const had = best.get(d);
				if (had && (had.depth < depth || (had.depth === depth && had.fit <= fit))) continue;
				best.set(d, { sg, depth, fit, mine: (sg.streams || []).some((x) => ticked.has(x)) ? 0 : 1 });
			}
		}
	});
	const q = String(text || "").trim().toLowerCase();
	const pool = [...best.values()];
	const hits = q
		? pool.filter((p) => p.sg.description.toLowerCase().includes(q) && p.sg.description.toLowerCase() !== q)
		: pool;
	const starts = (p) => (q && p.sg.description.toLowerCase().startsWith(q) ? 0 : 1);
	hits.sort(
		(x, y) =>
			starts(x) - starts(y) ||
			x.depth - y.depth ||
			x.fit - y.fit ||
			x.mine - y.mine ||
			(y.sg.uses || 0) - (x.sg.uses || 0) ||
			x.sg.description.localeCompare(y.sg.description)
	);
	return hits.slice(0, SHOW_SUGGESTIONS).map((p) => p.sg);
}

/**
 * The suggestion a typed description matches exactly (any case), so typing it out fills the same as picking:
 * the one that fits the line's phase best, else the same description from any phase (a description names one
 * thing whatever phase it is typed in). Pure.
 */
export function suggestion_match(setup, phase, text, labels) {
	const q = String(text || "").trim().toLowerCase();
	if (!q) return null;
	const all = (setup && setup.suggestions) || {};
	const chain = em.phase_chain(phase);
	let found = null;
	let rank = null;
	let anywhere = null;
	(chain.length ? chain : [0]).forEach((n, depth) => {
		const label = n ? label_for(labels, n) : "";
		for (const [key, list] of Object.entries(all)) {
			for (const sg of list || []) {
				if (String(sg.description || "").toLowerCase() !== q) continue;
				if (!anywhere) anywhere = sg;
				const fit = suggestion_fit(sg, key, n, label);
				if (fit === null) continue;
				if (rank === null || depth * 10 + fit < rank) {
					found = sg;
					rank = depth * 10 + fit;
				}
			}
		}
	});
	return found || anywhere;
}

// --------------------------------------------------------------------------- what a phase is called
// The twin of rules.LABEL_STOP_WORDS, phase_words, same_word and label_score, held to the same cases in
// tests/data/phase_label_cases.json. The 2026-12-10 meeting: the list offered "Water treatment equipment"
// under 500 Electrical and controls, because it went by the phase number and the Build template's 500 is the
// mechanical room. A phase is what it is called, so suggestions follow the label.

export const LABEL_STOP_WORDS = new Set(["a", "an", "and", "by", "for", "in", "of", "on", "phase", "phases", "the", "to", "with", "work", "works"]);

/** How alike two phase labels must be (label_score) to be the same phase. */
export const LABEL_MATCH = 0.5;

/** The words of a phase label that say what it is, in order, each once: "Start-up & training" -> ["startup", "training"]. */
export function phase_words(label) {
	const text = String(label == null ? "" : label)
		.toLowerCase()
		.replace(/&/g, " and ")
		.replace(/(?<=[a-z0-9])[-'’](?=[a-z0-9])/g, "");
	const out = [];
	for (const word of text.split(/[^a-z0-9]+/)) if (word && !LABEL_STOP_WORDS.has(word) && !out.includes(word)) out.push(word);
	return out;
}

/** Equal, one a prefix of the other at four letters or more ("prep", "preparation"), or sharing the first six. */
export function same_word(a, b) {
	if (a === b) return true;
	const [short, long] = a.length <= b.length ? [a, b] : [b, a];
	if (short.length >= 4 && long.startsWith(short)) return true;
	let common = 0;
	while (common < a.length && common < b.length && a[common] === b[common]) common += 1;
	return common >= 6;
}

/** How alike two phase labels are, 0 to 1: the share of the shorter label's words found in the longer. */
export function label_score(a, b) {
	const [hits, size] = label_overlap(a, b);
	return size ? hits / size : 0;
}

function label_overlap(a, b) {
	const wa = phase_words(a);
	const wb = phase_words(b);
	if (!wa.length || !wb.length) return [0, 0];
	const [short, long] = wa.length <= wb.length ? [wa, wb] : [wb, wa];
	return [short.filter((w) => long.some((x) => same_word(w, x))).length, short.length];
}

/**
 * Whether two phase labels name the same phase: label_score of LABEL_MATCH or more and, for phases with
 * different numbers, more than one shared word when both labels have two or more. So the default 100 "Design
 * and planning", 120 "Schematic design" and 130 "Design development" stay apart, as do "Mechanical room" and
 * "Mechanical and electrical", while a rename under one number ("Site preparation" for "Groundwork and prep")
 * still matches. The twin of rules.labels_match. Pure.
 */
export function labels_match(a, b, same_number) {
	const [hits, size] = label_overlap(a, b);
	if (!size || hits / size < LABEL_MATCH) return false;
	return !!same_number || size < 2 || hits >= 2;
}

/**
 * Whether a cost code's catalog title names a phase. Under the phase's own number, as labels_match. Under
 * another, every word of the phase's label must be in the title ("Lighting" is in "Lighting control
 * devices"): the catalog has one-word titles, and "Design" would otherwise pull every design stage's lines
 * into each of the others (the PR #1595 review). Pure.
 */
export function title_names(label, title, same_number) {
	if (same_number) return labels_match(label, title, true);
	const words = phase_words(label);
	const have = phase_words(title);
	return words.length > 0 && words.every((w) => have.some((x) => same_word(w, x)));
}

/** The estimate's phase labels by number, the default label where a row has none. Pure. */
export function phase_labels(phases) {
	const out = {};
	for (const p of phases || []) {
		const n = em.phase_number(p.phase_number);
		if (n) out[n] = String(p.label || "").trim() || DEFAULT_PHASE_LABELS[n] || `Phase ${n}`;
	}
	return out;
}

function label_for(labels, n) {
	return (labels && labels[n]) || DEFAULT_PHASE_LABELS[n] || `Phase ${n}`;
}

/**
 * How well a suggestion (listed under phase `key`) fits a line's phase (`number`, called `label` on this
 * estimate), or null when it does not. Lower is better. It fits by the labels it was seen under (the
 * templates' and earlier estimates', labels_match, which asks more of a label under another number), best
 * when the label is the same and the number too; then by its cost code's catalog title (title_names:
 * "Lighting control devices" under "Lighting"). A suggestion from a server older than labels fits by its
 * number, as before. A line with no phase (an event) takes only the phase-0 suggestions, and a phased line
 * never does. Pure.
 */
export function suggestion_fit(sg, key, number, label) {
	const k = Number(key) || 0;
	if (!number || !k) return !number && !k ? 0 : null;
	const same = k === number;
	if (!Array.isArray(sg.phases)) return same ? 0 : null;
	const fitting = sg.phases.filter((p) => labels_match(label, p, same));
	if (fitting.length) return 1 - Math.max(...fitting.map((p) => label_score(label, p))) + (same ? 0 : 0.01);
	if (sg.code_title && title_names(label, sg.code_title, same)) return 2;
	return null;
}

function closeSuggestions(root) {
	root.querySelectorAll(".sugg").forEach((el) => el.remove());
	root.querySelectorAll('.desc-in[aria-expanded="true"]').forEach((el) => {
		el.setAttribute("aria-expanded", "false");
		el.removeAttribute("aria-activedescendant");
		el.removeAttribute("aria-controls");
	});
}

function showSuggestions(frm, input) {
	const root = frm.fields_dict.lines_editor.$wrapper.get(0);
	closeSuggestions(root);
	if (!frm.__estimate_editable || input.disabled) return;
	const line = lineDoc(frm, input.closest(".row").dataset.row);
	if (!line || state(frm).quiet === line.name) return;
	const list = suggestions_for(
		state(frm).setup,
		em.phase_number(line.phase_number),
		input.value,
		ticked_streams(frm.doc),
		phase_labels(frm.doc.phases)
	);
	if (!list.length) return;
	const id = `sf-est-sugg-${line.name}`;
	const box = document.createElement("div");
	box.className = "sugg";
	box.id = id;
	box.setAttribute("role", "listbox");
	box.setAttribute("aria-label", "Suggested descriptions");
	box.innerHTML = list
		.map(
			(sg, i) =>
				`<button type="button" class="sugg-i" role="option" tabindex="-1" id="${esc(`${id}-${i}`)}" data-act="sugg" data-desc="${esc(
					sg.description
				)}" aria-selected="false"><span>${esc(sg.description)}</span><small>${esc(
					[activity_cost_code(normalize_activity(sg.activity_code), sg.cost_type) || sg.cost_type, sg.cost_code]
						.filter(Boolean)
						.join(" · ")
				)}</small></button>`
		)
		.join("");
	input.after(box);
	input.setAttribute("aria-expanded", "true");
	input.setAttribute("aria-controls", id);
}

function moveSuggestion(input, step) {
	const box = input.parentElement.querySelector(".sugg");
	if (!box) return false;
	const items = [...box.querySelectorAll(".sugg-i")];
	const at = items.findIndex((el) => el.getAttribute("aria-selected") === "true");
	const next = items[(at + step + items.length) % items.length];
	items.forEach((el) => el.setAttribute("aria-selected", String(el === next)));
	input.setAttribute("aria-activedescendant", next.id);
	next.scrollIntoView({ block: "nearest" });
	return true;
}

function pickSuggestion(frm, btn) {
	const input = btn.closest(".desc").querySelector(".desc-in");
	input.value = btn.dataset.desc;
	// Picked: the redraw that follows puts the focus back here, and must not open the list again over it.
	state(frm).quiet = input.closest(".row").dataset.row;
	closeSuggestions(frm.fields_dict.lines_editor.$wrapper.get(0));
	input.focus();
	// The change handler writes the description and, when it matches a suggestion, its type, code and unit.
	input.dispatchEvent(new Event("change", { bubbles: true }));
}

// A picked (or typed-out) suggestion fills the line's cost type, code and unit, but only on a line that
// has no cost code yet: it never overwrites what someone set.
async function fillFromSuggestion(frm, line) {
	const hit = suggestion_match(state(frm).setup, em.phase_number(line.phase_number), line.description, phase_labels(frm.doc.phases));
	if (!hit || String(line.cost_code || "").trim()) return false;
	if (hit.cost_type && hit.cost_type !== line.cost_type) await frappe.model.set_value(line.doctype, line.name, "cost_type", hit.cost_type);
	if (hit.cost_code) await frappe.model.set_value(line.doctype, line.name, "cost_code", hit.cost_code);
	// The suggestion's activity, else its code's home activity (C5), on a line that has none yet.
	const codes = state(frm).codes || [];
	const home = (codes.find((c) => c.code === hit.cost_code) || {}).activity;
	const activity = normalize_activity(hit.activity_code) || home || "";
	if (activity && !activity_problem(activity) && !normalize_activity(line.activity_code)) {
		await frappe.model.set_value(line.doctype, line.name, "activity_code", activity);
	}
	if (hit.uom && (!line.uom || line.uom === "LS")) await frappe.model.set_value(line.doctype, line.name, "uom", hit.uom);
	return true;
}

export async function copy_rates(frm, card) {
	if (!card) return;
	const doc = await frappe.db.get_doc("Estimate Rate Card", card);
	for (const f of RATE_FIELDS) frm.doc[f] = doc[f] || 0;
	frm.dirty();
	RATE_FIELDS.forEach((f) => frm.refresh_field(f));
	FACTOR_FORM_FIELDS.forEach((f) => factor_note(frm, f, frm.doc[f]));
	draw(frm);
}

// ------------------------------------------------------------------- the two multipliers on a form

/**
 * The labor burden and insurance multipliers on the Estimate and Estimate Rate Card forms (reviews of A4).
 * Under each, as it is typed, what it adds ("= 20% added") or why it is refused: the band cannot catch
 * insurance of 1.2 meant as 1.2%, which is inside it and adds 20%. Both form scripts call these, so the two
 * forms behave alike; the Standard card's rates are typed by hand, and every new estimate copies them.
 */
export const FACTOR_FORM_FIELDS = ["labor_burden_factor", "insurance_factor"];
const FACTOR_HELP = {};

/** Writes the readout (or the reason) above the field's own help, which is read once before anything
 *  here changes it: set_description writes into the docfield, which the doctype's forms share. */
export function factor_note(frm, f, raw) {
	const field = frm.fields_dict && frm.fields_dict[f];
	if (!field || !field.set_description) return;
	const key = `${frm.doctype}:${f}`;
	if (!(key in FACTOR_HELP)) FACTOR_HELP[key] = (field.df && field.df.description) || "";
	const said = em.factor_problem(f, raw) || em.factor_readout(f, raw);
	const help = FACTOR_HELP[key];
	field.set_description(said ? `<b>${frappe.utils.escape_html(said)}</b>${help ? `<br>${help}` : ""}` : help);
}

/**
 * A Float control turns "2%" into 2 before any form handler sees it (ControlFloat.parse), so the raw text is
 * kept from the input itself. Called on every refresh, which also drops any raw text left from before.
 * A value that parses to what is stored fires no change event, so blur checks whatever no change consumed.
 */
export function watch_factor_fields(frm) {
	frm.__sf_factor_raw = {};
	for (const f of FACTOR_FORM_FIELDS) {
		const field = frm.fields_dict && frm.fields_dict[f];
		if (!field) continue;
		if (field.$input) {
			field.$input.off(".sf_factor");
			field.$input.on("input.sf_factor", () => {
				const raw = field.$input.val();
				(frm.__sf_factor_raw = frm.__sf_factor_raw || {})[f] = raw;
				factor_note(frm, f, raw);
			});
			field.$input.on("blur.sf_factor", () =>
				setTimeout(() => frm.__sf_factor_raw && f in frm.__sf_factor_raw && check_factor_field(frm, f), 400)
			);
		}
		factor_note(frm, f, frm.doc[f]);
	}
}

/**
 * The check after a multiplier changes, from the form's field handler (and from blur, above). A "%" in what
 * was typed is refused and the field cleared, never saved as x2; anything else is checked as stored. The
 * readout is then redrawn from the stored value, so a warning never stays up over a 0 that is stored.
 */
export function check_factor_field(frm, f) {
	const raw = frm.__sf_factor_raw && frm.__sf_factor_raw[f];
	if (frm.__sf_factor_raw) delete frm.__sf_factor_raw[f];
	const typed_percent = typeof raw === "string" && raw.includes("%");
	const problem = em.factor_problem(f, typed_percent ? raw : frm.doc[f]);
	if (problem) frappe.show_alert({ message: frappe.utils.escape_html(problem), indicator: "orange" });
	if (typed_percent && frm.doc[f]) {
		frm.set_value(f, null); // its change runs this again, with no raw text, and redraws the readout
		return;
	}
	factor_note(frm, f, frm.doc[f]);
}

// Save first, and say whether the form is now clean. frm.save() at v16.56 swallows a server refusal (a
// cost code the catalog does not know, say) and resolves anyway, so "it resolved" proves nothing: the
// form is still dirty or new after a failed save, and carrying on would issue the quotation from the
// last stored version and then reload over the unsaved edits. No try/catch: save() never rejects, and a
// failed mandatory check never settles the promise at all, which leaves the caller waiting harmlessly.
export async function saved(frm) {
	if (frm.is_dirty() || frm.is_new()) await frm.save();
	return !(frm.is_dirty() || frm.is_new());
}

async function issue(frm) {
	if (!(await saved(frm))) return;
	const r = await frappe.call({
		method: "erpnext_enhancements.api.estimating.issue_quotation",
		args: { estimate: frm.doc.name },
		freeze: true,
		freeze_message: __("Issuing the quotation"),
	});
	if (!r || !r.message) return;
	await frm.reload_doc();
	frappe.show_alert({
		message: __("Quotation {0} is ready as a draft.", [
			`<a href="/desk/quotation/${encodeURIComponent(r.message)}">${esc(r.message)}</a>`,
		]),
		indicator: "green",
	}, 10);
}

/**
 * The customer-facing quotation as it would be issued, before it is (the owner's review, 2026-12-08). The
 * server builds it in memory and renders the "Quotation - Sapphire" print; nothing is saved. Drawn in a
 * sandboxed frame: no script in the print runs, and its styles stay out of the Desk.
 */
/** Whether the user may read (preview) or create (issue) Quotations: an estimator alone may not. */
export function can_quote(ptype) {
	const model = typeof frappe !== "undefined" && frappe.model;
	if (!model) return false;
	return ptype === "create" ? !!(model.can_create && model.can_create("Quotation")) : !!(model.can_read && model.can_read("Quotation"));
}

export async function preview(frm) {
	if (frm.__estimate_editable && !(await saved(frm))) return;
	const r = await frappe.call({
		method: "erpnext_enhancements.api.estimating.preview_quotation",
		args: { estimate: frm.doc.name },
		freeze: true,
		freeze_message: __("Building the preview"),
	});
	if (!r || !r.message) return;
	const { html, warnings } = r.message;
	const canIssue = !!frm.__estimate_editable && can_quote("create");
	const d = new frappe.ui.Dialog({
		title: __("Quotation preview: not issued yet"),
		size: "extra-large",
		fields: [{ fieldname: "body", fieldtype: "HTML" }],
		primary_action_label: canIssue ? __("Issue Quotation") : __("Close"),
		primary_action: () => {
			d.hide();
			if (canIssue) return issue(frm);
		},
	});
	const wrap = d.fields_dict.body.$wrapper.get(0);
	// The warnings are the server's own text, the line names in them escaped there.
	wrap.innerHTML = `<div class="sf-est sf-est-preview">${(warnings || [])
		.map((w) => `<div class="banner warn"><span>${w}</span></div>`)
		.join("")}<iframe class="preview-frame" sandbox title="${esc(__("Quotation preview"))}"></iframe></div>`;
	wrap.querySelector("iframe").srcdoc = html || "";
	d.show();
}

export async function new_revision(frm) {
	if (!(await saved(frm))) return;
	const next = (frm.doc.revision || 1) + 1;
	frappe.confirm(
		frm.doc.status === "Not Approved"
			? __("Start revision {0}? This one stays Not Approved and read-only, as the record of what was turned down.", [next])
			: __("Start revision {0}? This one becomes Superseded and read-only, as the record of what was quoted.", [next]),
		async () => {
			const r = await frappe.call({
				method: "erpnext_enhancements.api.estimating.new_revision",
				args: { estimate: frm.doc.name },
				freeze: true,
			});
			if (!r || !r.message) return;
			const old = frm.doc.name;
			// Back from the new revision shows the old one as it now is, frozen and Superseded, and stays
			// there: a pick, and not the copy of it this tab still holds from before.
			mark_picked(old);
			await frappe.set_route("Form", "Estimate", r.message);
			if (frappe.model && frappe.model.remove_from_locals) frappe.model.remove_from_locals("Estimate", old);
		}
	);
}

function bind(frm, root) {
	// The field's wrapper outlives every draw (draw replaces its contents), so the listeners go on once
	// and read the form from the wrapper; binding per draw stacked them, and one tap added two lines.
	root.__sf_estimate_frm = frm;
	if (root.__sf_estimate_bound) return;
	root.__sf_estimate_bound = true;
	// The description's suggestions: shown on focus and as you type, picked by tap, click or Enter.
	root.addEventListener("focusin", (e) => {
		if (e.target.classList && e.target.classList.contains("desc-in")) showSuggestions(root.__sf_estimate_frm, e.target);
	});
	root.addEventListener("input", (e) => {
		if (e.target.dataset && em.FACTOR_OVERHEADS[String(e.target.dataset.field || "").replace("_override", "")]) {
			showReadout(e.target);
			return;
		}
		if (!(e.target.classList && e.target.classList.contains("desc-in"))) return;
		state(root.__sf_estimate_frm).quiet = null;
		showSuggestions(root.__sf_estimate_frm, e.target);
	});
	root.addEventListener("focusout", (e) => {
		if (!(e.target.classList && e.target.classList.contains("desc-in"))) return;
		// A tap on a suggestion moves focus to it first; it closes the list itself once it has picked.
		setTimeout(() => {
			if (!root.contains(document.activeElement) || !document.activeElement.closest(".sugg")) closeSuggestions(root);
		}, 250);
	});
	root.addEventListener("mousedown", (e) => {
		// Keep the focus in the description while a suggestion is clicked, so the list is not closed under it.
		if (e.target.closest && e.target.closest(".sugg-i")) e.preventDefault();
	});
	root.addEventListener("keydown", (e) => {
		const el = e.target;
		if (!(el.classList && el.classList.contains("desc-in"))) return;
		if (e.key === "ArrowDown" || e.key === "ArrowUp") {
			if (!el.parentElement.querySelector(".sugg")) {
				state(root.__sf_estimate_frm).quiet = null;
				showSuggestions(root.__sf_estimate_frm, el);
			}
			if (moveSuggestion(el, e.key === "ArrowDown" ? 1 : -1)) e.preventDefault();
		} else if (e.key === "Enter") {
			const on = el.parentElement.querySelector('.sugg-i[aria-selected="true"]');
			if (on) {
				e.preventDefault();
				pickSuggestion(root.__sf_estimate_frm, on);
			}
		} else if (e.key === "Escape" && el.parentElement.querySelector(".sugg")) {
			e.preventDefault();
			closeSuggestions(root);
		}
	});
	root.addEventListener("change", (e) => {
		const el = e.target;
		// The Revision list opens a pick only on OPEN: Chrome on Windows fires change for an arrow key on a
		// closed select, which would push history on the first keypress.
		if (el.dataset && el.dataset.field) onChange(root.__sf_estimate_frm, el);
	});
	root.addEventListener("click", (e) => {
		const frm = root.__sf_estimate_frm;
		const btn = e.target.closest("[data-act]");
		if (!btn) return;
		const act = btn.dataset.act;
		const s = state(frm);
		if (act === "toggle") {
			const n = Number(btn.dataset.phase);
			s.open.has(n) ? s.open.delete(n) : s.open.add(n);
			draw(frm);
		} else if (act === "add") addLine(frm, Number(btn.dataset.phase));
		else if (act === "more") {
			const n = btn.dataset.row;
			const opening = !s.more.has(n);
			opening ? s.more.add(n) : s.more.delete(n);
			draw(frm);
			// draw() replaces the row: put focus back where a keyboard user expects it.
			const row = frm.fields_dict.lines_editor.$wrapper.get(0).querySelector(`.row[data-row="${CSS.escape(n)}"]`);
			// The first editor that can take focus (all are disabled on a read-only estimate), else the toggle.
			const target =
				row && ((opening && row.querySelector(".more [data-field]:not([disabled])")) || row.querySelector(".tagline"));
			if (target) target.focus();
		} else if (act === "delete") removeLine(frm, btn.dataset.row);
		else if (act === "fill") {
			const line = lineDoc(frm, btn.dataset.row);
			if (line) backfill(frm, [line]);
		} else if (act === "fillall") {
			const { byName } = lineResults(frm);
			backfill(frm, (frm.doc.lines || []).filter((l) => byName[l.name] && byName[l.name].needs_cost && Number(l.sheet_price)));
		} else if (act === "sugg") pickSuggestion(frm, btn);
		else if (act === "addphase") addPhase(frm);
		else if (act === "review") reviewLine(frm, btn.dataset.row);
		else if (act === "save") frm.save();
		else if (act === "issue") issue(frm);
		else if (act === "preview") preview(frm);
		else if (act === "rev-go") {
			const pick = root.querySelector("select[data-rev]");
			if (pick && pick.value && pick.value !== frm.doc.name) open_revision(pick.value);
		}
	});
}

/** Draw the editor into the form; called from the form's refresh and after any table edit. */
export async function mount(frm) {
	await Promise.all([loadCodes(frm), loadSetup(frm), loadRevisions(frm)]);
	draw(frm);
}

/** Refresh only the numbers (a rate changed in the Rates section, a row edited in the table view). */
export function refresh(frm) {
	if (frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper.find(".sf-est .lines-card").length) numbers(frm);
	else draw(frm);
}

export { draw as redraw, issue };
