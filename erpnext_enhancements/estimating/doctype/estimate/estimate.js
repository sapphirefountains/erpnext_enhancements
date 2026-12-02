// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Estimate form. The lines editor itself is estimate_editor.bundle.js (public/js/estimating/editor.js);
 * this script loads it, mounts it into `lines_editor`, and wires the buttons and the fields that change
 * what it shows. The table view under "Phases and Lines" edits the same rows.
 */

// The editor bundle's API level this script needs; equal to VERSION in public/js/estimate_editor.bundle.js
// (scripts/test_estimate_math.mjs fails the build if they differ). A tab open across a deploy can pair this
// script with an older bundle, so it asks first and draws a "reload" note rather than throwing.
const REQUIRED_EDITOR_LEVEL = 1;

// How long onload's rate-card echo is waited for (see onload); a deliberate pick never comes this fast.
const RATE_ECHO_MS = 3000;

const RATE_FIELDS = [
	"labor_rate",
	"tax_pct",
	"markup_material",
	"markup_equipment",
	"markup_labor",
	"markup_subcontract",
	"markup_expense",
	"contingency_pct",
	"insurance_pct",
	"fee_pct",
	"commission_pct",
];

// frappe.require resolves a stylesheet that failed to load as well as one that loaded (frappe v16.61
// assets.js: link.onerror resolves "for backward compatibility"), so during a deploy's asset rebuild, or in
// a tab whose asset map is older than the build, the editor would draw with no styling at all. The bundle's
// stylesheet sets --sf-est-css on .sf-est; a probe reads it back.
function stylesheet_loaded() {
	const probe = document.createElement("div");
	probe.className = "sf-est";
	probe.style.display = "none";
	document.body.appendChild(probe);
	const ok = getComputedStyle(probe).getPropertyValue("--sf-est-css").trim() === "1";
	probe.remove();
	return ok;
}

function reload_note(frm, text) {
	const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
	if (wrap) wrap.html(`<div class="alert alert-warning">${text}</div>`);
}

function with_editor(frm, fn) {
	frappe.require(["estimate_editor.bundle.js", "estimate_editor.bundle.css"], () => {
		const ed = window.sf_estimate_editor;
		if (!ed || !(ed.version >= REQUIRED_EDITOR_LEVEL)) {
			reload_note(frm, __("The estimate editor was updated. Reload this page to use it."));
			return;
		}
		if (!stylesheet_loaded()) {
			reload_note(frm, __("The estimate editor's styles did not load, which can happen during an update. Reload this page."));
			return;
		}
		fn(ed);
	});
}

frappe.ui.form.on("Estimate", {
	async onload(frm) {
		// A new estimate copies the default rate card at once, so the editor prices while you type
		// (the server would copy it on first save anyway).
		if (frm.is_new() && !RATE_FIELDS.some((f) => Number(frm.doc[f]))) {
			const card =
				frm.doc.rate_card ||
				(await frappe.db.get_value("Estimate Rate Card", { is_default: 1, disabled: 0 }, "name")).message?.name;
			if (card) {
				frm.doc.rate_card = card;
				// On a full page load the Link control pushes this same value through set_value a moment later,
				// which fires the rate_card handler. That one programmatic echo is skipped, and only it: the
				// marker names this document and card, is consumed by the first match, and lapses after a few
				// seconds, so a later deliberate pick of the same card (to undo typed rates) still asks.
				frm.__rate_echo = { doc: frm.doc.name, card, until: Date.now() + RATE_ECHO_MS };
				with_editor(frm, (ed) => ed.copy_rates(frm, card));
			}
		}
	},

	refresh(frm) {
		// Desk reuses one frm per tab: an echo marker from another document never applies here.
		if (frm.__rate_echo && frm.__rate_echo.doc !== frm.doc.name) frm.__rate_echo = null;
		with_editor(frm, (ed) => ed.mount(frm));
		const editable = frm.doc.status !== "Superseded" && frm.perm[0] && frm.perm[0].write;
		if (!frm.is_new() && editable) {
			frm.add_custom_button(__("Issue Quotation"), () => with_editor(frm, (ed) => ed.issue(frm)));
			frm.add_custom_button(__("Apply Template"), () => with_editor(frm, (ed) => ed.apply_template(frm, frm.doc.template)), __("Actions"));
			frm.add_custom_button(__("New Revision"), () => with_editor(frm, (ed) => ed.new_revision(frm)), __("Actions"));
		}
		// Milestone 2: the estimate fills a schedule of values once; its rows stay editable there.
		if (!frm.is_new() && frm.doc.status !== "Superseded" && frappe.model.can_create("Schedule of Values")) {
			frm.add_custom_button(__("Schedule of Values"), () => make_schedule(frm), __("Create"));
		}
		if (frm.doc.quotation) {
			frm.add_custom_button(__("Quotation {0}", [frm.doc.quotation]), () =>
				frappe.set_route("Form", "Quotation", frm.doc.quotation)
			, __("View"));
		}
		if (frm.doc.previous_revision) {
			frm.add_custom_button(__("Previous Revision"), () =>
				frappe.set_route("Form", "Estimate", frm.doc.previous_revision)
			, __("View"));
		}
	},

	template(frm) {
		if (frm.doc.template && !(frm.doc.lines || []).length) {
			with_editor(frm, (ed) => ed.apply_template(frm, frm.doc.template));
		}
	},

	rate_card(frm) {
		const card = frm.doc.rate_card;
		if (!card) return;
		// The onload copy's own echo (see onload): skipped once, for this document and card only.
		const echo = frm.__rate_echo;
		frm.__rate_echo = null;
		if (echo && echo.doc === frm.doc.name && echo.card === card && Date.now() < echo.until) return;
		const copy = () => with_editor(frm, (ed) => ed.copy_rates(frm, card));
		// A new estimate with no rate typed has nothing to lose: copy without asking.
		if (frm.is_new() && !RATE_FIELDS.some((f) => Number(frm.doc[f]))) return copy();
		frappe.confirm(__("Copy every rate from {0} onto this estimate? Rates typed here are replaced.", [card]), copy);
	},

	opportunity(frm) {
		if (frm.doc.opportunity && !frm.doc.title) {
			frappe.db.get_value("Opportunity", frm.doc.opportunity, "title").then((r) => {
				if (r.message && r.message.title && !frm.doc.title) frm.set_value("title", r.message.title);
			});
		}
	},
});

function make_schedule(frm) {
	if (!frm.doc.project) {
		frappe.msgprint(__("Link this estimate to a project first: a schedule of values bills a project."));
		return;
	}
	const d = new frappe.ui.Dialog({
		title: __("Schedule of Values from this estimate"),
		fields: [
			{
				fieldname: "rule",
				fieldtype: "Select",
				label: __("Rows"),
				default: "phase_cost_type",
				options: [
					{ value: "phase_cost_type", label: __("One row per phase and cost type") },
					{ value: "line", label: __("One row per estimate line") },
				],
				description: __("The rows add up to the estimate exactly, and stay editable until the schedule is locked."),
			},
		],
		primary_action_label: __("Create"),
		primary_action: async ({ rule }) => {
			d.hide();
			const r = await frappe.call({
				method: "erpnext_enhancements.api.estimating.make_schedule_of_values",
				args: { estimate: frm.doc.name, rule },
				freeze: true,
			});
			if (r && r.message) frappe.set_route("Form", "Schedule of Values", r.message);
		},
	});
	d.show();
}

// Any rate typed in the Rates section, or any row edited in the table view, moves the editor's numbers.
// Skipped while the editor is the one writing (frm.__estimate_editing): it updates itself, and a redraw
// mid-edit would take away the field the person just tapped.
const refresh_numbers = (frm) => !frm.__estimate_editing && with_editor(frm, (ed) => ed.refresh(frm));
const redraw = (frm) => !frm.__estimate_editing && with_editor(frm, (ed) => ed.redraw(frm));
const rate_handlers = {};
RATE_FIELDS.forEach((f) => (rate_handlers[f] = refresh_numbers));
frappe.ui.form.on("Estimate", rate_handlers);

const line_handlers = { lines_remove: redraw, lines_add: redraw };
["qty", "unit_cost", "sheet_price", "markup_override", "contingency_override", "insurance_override", "fee_override", "commission_override"].forEach(
	(f) => (line_handlers[f] = refresh_numbers)
);
["phase_number", "description", "cost_type", "cost_code", "basis", "by_others", "uom"].forEach((f) => (line_handlers[f] = redraw));
frappe.ui.form.on("Estimate Line", line_handlers);

const phase_handlers = { phases_add: redraw, phases_remove: redraw, phase_number: redraw, label: redraw };
["contingency_override", "insurance_override", "fee_override", "commission_override"].forEach((f) => (phase_handlers[f] = refresh_numbers));
frappe.ui.form.on("Estimate Phase", phase_handlers);
