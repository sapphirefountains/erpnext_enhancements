// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Estimate form. The lines editor itself is estimate_editor.bundle.js (public/js/estimating/editor.js);
 * this script loads it, mounts it into `lines_editor`, and wires the buttons and the fields that change
 * what it shows. The Rates block sits at the top of the form, set once for the whole estimate; the "Phase
 * totals" table under the editor edits the same phase rows, and the lines' own table is hidden (the owner's
 * review, 2026-12-08: the editor is the one place lines are edited).
 */

// The editor bundle's API level this script needs; equal to VERSION in public/js/estimate_editor.bundle.js
// (scripts/test_estimate_math.mjs fails the build if they differ). A tab open across a deploy can pair this
// script with an older bundle, so it asks first and draws a "reload" note rather than throwing.
const REQUIRED_EDITOR_LEVEL = 5;

// The form head band's API level (public/js/sf_form_band.bundle.js VERSION; scripts/test_form_band.mjs holds
// them equal). An older bundle in a tab open across a deploy means no band, never an error: it is decoration.
const REQUIRED_BAND_LEVEL = 1;

// A superseded revision, and a change order request once decided (the 2026-12-10 meeting), stay as they are;
// the server refuses an edit to any of them (Estimate.refuse_frozen_edit). The editor bundle holds the same list.
const FROZEN_STATUSES = ["Superseded", "Approved", "Not Approved"];

// Change Order causes, as quality/change_orders.CAUSES lists them (tests/test_estimating_rules.py holds the two equal).
const CO_CAUSES = ["Customer Request", "Sapphire Error", "Subcontractor", "Site Condition", "Design Error", "Code or Inspector"];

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

// frappe.require resolves a stylesheet that failed to load as well as one that loaded (frappe v16.61
// assets.js: link.onerror resolves "for backward compatibility"), so during a deploy's asset rebuild, or in
// a tab whose asset map is older than the build, the editor would draw with no styling at all. The bundle's
// stylesheet sets --sf-est-css on .sf-est; a probe reads it back.
// The editor's buttons and status chips are sf_kit's (v1.879.0), so sf_kit.bundle.css is probed too: a
// .sf-btn is 44px tall only when that stylesheet is there.
function stylesheet_loaded() {
	const probe = document.createElement("div");
	probe.className = "sf-est";
	probe.style.display = "none";
	probe.innerHTML = '<button type="button" class="sf-btn"></button>';
	document.body.appendChild(probe);
	const ok =
		getComputedStyle(probe).getPropertyValue("--sf-est-css").trim() === "1" &&
		getComputedStyle(probe.firstChild).minHeight === "44px";
	probe.remove();
	return ok;
}

function reload_note(frm, text) {
	const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
	// The Revision list is in the editor, so without it a plain link is the way back to an older revision.
	const prev = frm.doc.previous_revision;
	const back = prev
		? ` <a href="/desk/estimate/${encodeURIComponent(prev)}">${__("Open the previous revision, {0}", [frappe.utils.escape_html(prev)])}</a>`
		: "";
	if (wrap) wrap.html(`<div class="alert alert-warning">${text}${back}</div>`);
}

// Value streams and Rates read as one entry area in one style (the 2026-12-09 meeting): the class is all the
// estimate editor's stylesheet keys on, so the rest of the Desk is untouched.
function tag_entry_sections(frm) {
	if (!frm.$wrapper) return;
	for (const name of ["section_streams", "section_rates"]) {
		frm.$wrapper.find(`.form-section[data-fieldname="${name}"]`).addClass("sf-est-entry");
	}
}

// An insurance override typed in the Lines or Phase totals grid is checked as it is typed, the way the line
// editor checks its own cell: "2" or "3%" is refused with the reason and the cell cleared (it then inherits).
function check_insurance_override(frm, cdt, cdn) {
	const row = locals[cdt] && locals[cdt][cdn];
	if (!row) return;
	with_editor(frm, (ed) => {
		const problem = ed.math.factor_problem("insurance_override", row.insurance_override);
		if (!problem) return;
		frappe.show_alert({ message: frappe.utils.escape_html(problem), indicator: "orange" });
		frappe.model.set_value(cdt, cdn, "insurance_override", "");
	});
}

function with_editor(frm, fn) {
	frappe.require(["estimate_editor.bundle.js", "estimate_editor.bundle.css", "sf_kit.bundle.css"], () => {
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

// The navy head band over the form (public/js/sf_form_band.bundle.js): title, number, status and the Build
// stripe. It reads frm.doc and writes only its own element, so the form never turns "Not Saved".
function draw_band(frm) {
	frappe.require(["sf_form_band.bundle.js", "sf_form_band.bundle.css", "sf_kit.bundle.css"], () => {
		const band = window.sf_form_band;
		if (band && band.version >= REQUIRED_BAND_LEVEL) band.mount(frm);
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
				// On a full page load the Link control later pushes this same value through set_value, which fires
				// the rate_card handler; it finds the rates already equal to the card's and stays silent.
				with_editor(frm, (ed) => ed.copy_rates(frm, card));
			}
		}
	},

	refresh(frm) {
		draw_band(frm);
		tag_entry_sections(frm);
		with_editor(frm, (ed) => ed.watch_factor_fields(frm));
		// A superseded revision opens the latest one instead, unless it was picked from the Revision list (the
		// owner's review, 2026-12-08); the earlier revisions are in that list, which replaced the View menu's link back.
		with_editor(frm, (ed) => {
			ed.follow_latest(frm);
			ed.mount(frm);
		});
		const can_write = !!(frm.perm[0] && frm.perm[0].write);
		const editable = !FROZEN_STATUSES.includes(frm.doc.status) && can_write;
		if (!frm.is_new() && editable) {
			// Styled primary so the toolbar keeps it in view (form_toolbar.js keeps a primary button before the
			// first loose one); it had folded into Actions behind another form's button.
			frm.add_custom_button(__("Issue Quotation"), () => with_editor(frm, (ed) => ed.issue(frm)));
			if (frm.change_custom_button_type) frm.change_custom_button_type(__("Issue Quotation"), null, "primary");
		}
		// A change order request turned down is revised into a new revision; an approved one made its change order.
		if (!frm.is_new() && can_write && !["Superseded", "Approved"].includes(frm.doc.status)) {
			frm.add_custom_button(__("New Revision"), () => with_editor(frm, (ed) => ed.new_revision(frm)), __("Actions"));
		}
		change_order_request(frm, editable);
		if (!frm.is_new() && frappe.model.can_read("Quotation")) {
			frm.add_custom_button(__("Preview Quotation"), () => with_editor(frm, (ed) => ed.preview(frm)), __("Actions"));
		}
		// Milestone 2: the estimate fills a schedule of values once; its rows stay editable there. Not from a
		// request the customer turned down, nor from one that became a change order: that reaches the project's
		// schedule through Add Approved Change Orders (rules.schedule_refusal, the server's twin of this test).
		const schedulable = !["Superseded", "Not Approved"].includes(frm.doc.status)
			&& !(frm.doc.status === "Approved" && frm.doc.change_order);
		if (!frm.is_new() && schedulable && frappe.model.can_create("Schedule of Values")) {
			frm.add_custom_button(__("Schedule of Values"), () => make_schedule(frm), __("Create"));
		}
		if (frm.doc.quotation) {
			frm.add_custom_button(__("Quotation {0}", [frm.doc.quotation]), () =>
				frappe.set_route("Form", "Quotation", frm.doc.quotation)
			, __("View"));
		}
		if (frm.doc.change_order) {
			frm.add_custom_button(__("Change Order {0}", [frm.doc.change_order]), () =>
				frappe.set_route("Form", "Change Order", frm.doc.change_order)
			, __("View"));
		}
	},

	async rate_card(frm) {
		const card = frm.doc.rate_card;
		if (!card) return;
		// Decided by the rates, never by timing: frappe re-sends a Link's value (trigger_link_fields, after
		// every pending request, then a validate round trip), so onload's own copy echoes back here at no
		// predictable moment. Nothing would change, so nothing is asked: rates equal to the card's are left
		// alone; no rate typed yet, it copies without asking; only rates that would be replaced ask. A
		// deliberate re-pick of the same card to undo typed rates still asks, because they differ.
		const values = (await frappe.db.get_value("Estimate Rate Card", card, RATE_FIELDS)).message || {};
		if (frm.doc.rate_card !== card) return; // another card was picked while this one was read
		if (RATE_FIELDS.every((f) => Number(frm.doc[f] || 0) === Number(values[f] || 0))) return;
		const copy = () => with_editor(frm, (ed) => ed.copy_rates(frm, card));
		if (!RATE_FIELDS.some((f) => Number(frm.doc[f]))) return copy();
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

// An estimate on a project is a change order request (the 2026-12-10 meeting): a draft proposal, revised with
// New Revision and sent as its quotation, then marked Approved, which makes the final Change Order, or Not
// Approved. api/estimating.decide_change_order_request does the work and says why when it refuses.
function change_order_request(frm, editable) {
	// rules.UNDECIDED_STATUSES: a project estimate marked Accepted by hand still has its change order to make.
	const open = !!frm.doc.project && !frm.is_new() && ["Draft", "Issued", "Accepted"].includes(frm.doc.status);
	if (frm.set_intro) frm.set_intro(
		open
			? __(
					"This estimate is on a project, so it is a change order request. Revise it with New Revision and send it as its quotation; when the customer answers, mark it Approved, which makes the Change Order, or Not Approved."
			  )
			: "",
		"blue"
	);
	if (!open || !editable) return;
	const group = __("Change Order Request");
	frm.add_custom_button(__("Approved: Make Change Order"), () => approve_request(frm), group);
	frm.add_custom_button(__("Not Approved"), () => decline_request(frm), group);
}

function approve_request(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the estimate first, so the change order takes the price you see."));
		return;
	}
	const d = new frappe.ui.Dialog({
		title: __("Change order request approved"),
		fields: [
			{
				fieldname: "how",
				fieldtype: "Small Text",
				label: __("How did the customer approve?"),
				reqd: 1,
				description: __("A signature, an email, or the meeting it was agreed in. It is recorded on the change order."),
			},
			{ fieldname: "cause", fieldtype: "Select", label: __("Cause"), reqd: 1, default: CO_CAUSES[0], options: CO_CAUSES },
		],
		primary_action_label: __("Make the Change Order"),
		primary_action: (values) => {
			d.hide(); // first, so a double click cannot make two
			decide_request(frm, "approved", values);
		},
	});
	d.show();
}

function decline_request(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Change order request not approved"),
		fields: [{ fieldname: "note", fieldtype: "Small Text", label: __("Why, if the customer said") }],
		primary_action_label: __("Mark Not Approved"),
		primary_action: (values) => {
			d.hide();
			decide_request(frm, "not_approved", values);
		},
	});
	d.show();
}

async function decide_request(frm, decision, values) {
	let r = null;
	try {
		r = await frappe.call({
			method: "erpnext_enhancements.api.estimating.decide_change_order_request",
			args: { estimate: frm.doc.name, decision, how: values.how, cause: values.cause, note: values.note },
			freeze: true,
		});
	} catch (e) {
		return; // frappe has shown the reason
	}
	if (!r || !r.message) return;
	await frm.reload_doc();
	const co = r.message.change_order;
	if (co) {
		frappe.show_alert(
			{
				message: __("Change order {0} is made, with the customer's approval recorded. The project manager approves and locks it there.", [
					`<a href="/desk/change-order/${encodeURIComponent(co)}">${frappe.utils.escape_html(co)}</a>`,
				]),
				indicator: "green",
			},
			12
		);
	}
}

function make_schedule(frm) {
	// A new job's estimate names its opportunity and bills the project made from it; the server finds that
	// project, or says why it cannot (an estimate links an opportunity or a project, never both, since 2026-12-09).
	if (!frm.doc.project && !frm.doc.opportunity) {
		frappe.msgprint(__("Link this estimate to its opportunity, or to a project for a change order, first."));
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
// The two multipliers say at once when a value is outside their band (insurance 1.00 to 1.25, the burden 1 to 3):
// a 2 typed for 2% insurance would price as 100%. The server refuses it on save with the same words. A "%" in
// the raw text is refused too, and the field cleared. The code is the editor bundle's (watch_factor_fields,
// check_factor_field), shared with the Estimate Rate Card form; it shows "= 20% added" under each as it is typed.
["labor_burden_factor", "insurance_factor"].forEach((f) => {
	rate_handlers[f] = (frm) => {
		refresh_numbers(frm);
		with_editor(frm, (ed) => ed.check_factor_field(frm, f));
	};
});
frappe.ui.form.on("Estimate", rate_handlers);

// A value stream ticked or unticked adds its phases, or takes away its phases that hold no line (the owner's
// review, 2026-12-08: streams replace the job kind and the template picker; templates add phases only).
const stream_handlers = {};
["stream_design", "stream_build", "stream_custom_panel", "stream_event", "stream_rental", "stream_product"].forEach(
	(f) => (stream_handlers[f] = (frm) => with_editor(frm, (ed) => ed.apply_streams(frm, f)))
);
frappe.ui.form.on("Estimate", stream_handlers);

const line_handlers = { lines_remove: redraw, lines_add: redraw };
["qty", "unit_cost", "sheet_price", "markup_override", "contingency_override", "insurance_override", "fee_override", "commission_override"].forEach(
	(f) => (line_handlers[f] = refresh_numbers)
);
line_handlers.insurance_override = (frm, cdt, cdn) => {
	refresh_numbers(frm);
	check_insurance_override(frm, cdt, cdn);
};
["phase_number", "description", "cost_type", "cost_code", "basis", "by_others", "uom"].forEach((f) => (line_handlers[f] = redraw));
frappe.ui.form.on("Estimate Line", line_handlers);

const phase_handlers = { phases_add: redraw, phases_remove: redraw, phase_number: redraw, label: redraw };
["contingency_override", "insurance_override", "fee_override", "commission_override"].forEach((f) => (phase_handlers[f] = refresh_numbers));
phase_handlers.insurance_override = (frm, cdt, cdn) => {
	refresh_numbers(frm);
	check_insurance_override(frm, cdt, cdn);
};
frappe.ui.form.on("Estimate Phase", phase_handlers);
