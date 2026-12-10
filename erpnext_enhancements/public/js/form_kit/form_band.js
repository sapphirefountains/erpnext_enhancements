/*
 * The head band of a plain Desk form, as pure decisions: what the navy band at the top of an opted-in
 * form says about its record (v1.879.0). No DOM, no frappe at import time; scripts/test_form_band.mjs
 * runs every function here under node. The Desk half that draws it is public/js/sf_form_band.bundle.js.
 *
 * The band is the app design system's Head band (docs/app-design-system.md, "Head band" and "The form
 * head band"): `--sf-band` under an `--sf-on-band` title in the display face, an `--sf-on-band-muted`
 * eyebrow, and a 6px pillar stripe. The guided page has drawn one since form kit P4; this is the same
 * band for a form that keeps the Desk's own layout. The operations manager asked on 2026-12-04 why the
 * Estimate, Schedule of Values and Pay Application screens lacked it.
 *
 * It reuses what the guided page decided rather than copying it:
 *   - the status chip is form_kit/header.js `header_status` (a DocType's status field, its tone, and a
 *     sentence for a screen reader; an unknown tone is neutral);
 *   - the pillar is form_kit/summary.js `pillar_for`, the copy of print_style.STREAM_PILLAR;
 *   - the chip and the escape are sf_kit's.
 *
 * FORM_BANDS names, per DocType, what its band reads. A DocType without an entry gets its name, its
 * title and the neutral stripe, so a new form can opt in before it has a config.
 */

import { esc } from "../sf_kit/esc.js";
import { chip } from "../sf_kit/chip.js";
import { __ } from "../sf_kit/t.js";
import { header_status } from "./header.js";
import { pillar_for } from "./summary.js";

export const PILLARS = ["design", "build", "service", "rent", "neutral"];

// An Estimate's job kind (set from its ticked value streams since v1.892.0) says which stream the work is: an
// Event or Rental estimate is the Events stream (the Rent pillar), a Design-only one Design, and everything else
// this business estimates is Build, Products or Delivery (all Build). Keyed by the job_kind options in
// estimate.json.
export const JOB_KIND_STREAM = {
	"Design-Build": "Build",
	Build: "Build",
	Design: "Design",
	Event: "Events",
	Rental: "Events",
	"Custom Panel": "Products",
	Product: "Products",
	Other: "Build",
};

function text(value) {
	return value === null || value === undefined ? "" : String(value).trim();
}

// "Class 3 (budget, -20% to +30%)" -> "Class 3": the band has room for the class, not the range.
function before_paren(value) {
	return text(value).split(" (")[0];
}

export const FORM_BANDS = {
	Estimate: {
		title: (doc) => text(doc.title),
		status: {
			field: "status",
			label: "Status",
			// Approved and Not Approved: a change order request's decision (the 2026-12-10 meeting).
			tones: { Draft: "neutral", Issued: "neutral", Accepted: "good", Approved: "good", "Not Approved": "danger", Superseded: "warn" },
		},
		pillar: (doc) => pillar_for(JOB_KIND_STREAM[text(doc.job_kind)] || "Build"),
		facts: [
			{ field: "revision", label: () => __("Revision"), show: (v) => Number(v) > 0 },
			{ field: "customer", label: () => __("Account"), link: "Customer" },
			{ field: "opportunity", label: () => __("Opportunity"), link: "Opportunity" },
			{ field: "project", label: () => __("Project"), link: "Project" },
			{ field: "accuracy_class", label: () => __("Accuracy"), value: (doc) => before_paren(doc.accuracy_class) },
			{ field: "valid_till", label: () => __("Valid until"), kind: "Date" },
		],
		fields: ["title", "status", "job_kind", "revision", "customer", "opportunity", "project", "accuracy_class", "valid_till"],
	},
	"Schedule of Values": {
		title: (doc) => text(doc.title),
		status: {
			field: "status",
			label: "Status",
			tones: { Draft: "neutral", Locked: "good", Closed: "good" },
		},
		pillar: () => "build",
		facts: [
			{ field: "customer", label: () => __("Account"), link: "Customer" },
			{ field: "project", label: () => __("Project"), link: "Project" },
			{ field: "estimate", label: () => __("From estimate"), link: "Estimate" },
			{ field: "contract_sum", label: () => __("Contract sum"), kind: "Currency", show: (v) => Number(v) > 0 },
		],
		fields: ["title", "status", "customer", "project", "estimate", "contract_sum"],
	},
	"Pay Application": {
		title: (doc) => (Number(doc.application_no) > 0 ? __("Application No. {0}", [doc.application_no]) : ""),
		status: {
			field: "status",
			label: "Status",
			tones: { Draft: "neutral", "To Review": "warn", Certified: "good", Canceled: "danger" },
		},
		pillar: () => "build",
		facts: [
			{ field: "project", label: () => __("Project"), link: "Project" },
			{ field: "customer", label: () => __("Account"), link: "Customer" },
			{ field: "schedule_of_values", label: () => __("Schedule of Values"), link: "Schedule of Values" },
			{
				field: "period_to",
				label: () => __("Period"),
				value: (doc, fmt) => {
					const from = text(doc.period_from) ? fmt(doc.period_from, "Date") : "";
					const to = text(doc.period_to) ? fmt(doc.period_to, "Date") : "";
					return from && to ? `${from} – ${to}` : from || to;
				},
			},
			{
				field: "application_type",
				label: () => __("Type"),
				value: (doc) => (text(doc.application_type) && doc.application_type !== "Progress" ? __(doc.application_type) : ""),
			},
		],
		fields: [
			"status",
			"application_no",
			"project",
			"customer",
			"schedule_of_values",
			"period_from",
			"period_to",
			"application_type",
		],
	},
};

/** The fields a band reads: a change to any of them redraws it (the bundle's frappe.model.on hook). */
export function band_fields(doctype) {
	const config = FORM_BANDS[doctype];
	return config ? config.fields.slice() : [];
}

/** The pillar of the stripe: the DocType's own rule, else neutral. Never an unknown pillar. */
export function pillar_of(doctype, doc) {
	const config = FORM_BANDS[doctype];
	const pillar = config && config.pillar ? config.pillar(doc || {}) : "neutral";
	return PILLARS.includes(pillar) ? pillar : "neutral";
}

/** A Desk form route: /desk/<doctype slug>/<name>, as frappe.router.slug writes it. */
export function desk_href(doctype, name) {
	return `/desk/${text(doctype).toLowerCase().replace(/ /g, "-")}/${encodeURIComponent(text(name))}`;
}

// A plain value for a fact, before escaping. `fmt(value, kind)` is the Desk's formatter (the bundle
// passes frappe.datetime.str_to_user for a Date and format_currency for Currency); node passes a stub.
function fact_value(fact, doc, fmt) {
	if (fact.value) return text(fact.value(doc, fmt));
	const raw = doc[fact.field];
	if (!text(raw)) return "";
	return fact.kind ? text(fmt(raw, fact.kind)) : text(raw);
}

/**
 * Everything the band shows, as plain text (escaped later, by band_html):
 *   { doctype, eyebrow, title, status: { value, tone, aria } | null, facts: [{ label, value, href }], pillar }
 *
 * opts.is_new: the record is not saved yet (the eyebrow and the title say "New <DocType>");
 * opts.format(value, kind): the Desk's date and money formatter; an identity when absent.
 */
export function band_model(doctype, doc, opts) {
	const o = opts || {};
	const d = doc || {};
	const config = FORM_BANDS[doctype] || {};
	const fmt = typeof o.format === "function" ? o.format : (value) => value;
	const label = __(doctype);
	const fresh = __("New {0}", [label]);
	const name = text(d.name);

	const status_model = header_status(config.status ? { status: config.status } : null, d);
	const status = status_model
		? {
				label: __(status_model.label),
				value: __(status_model.value),
				tone: status_model.tone,
				aria: `${__(status_model.label)}: ${__(status_model.value)}`,
		  }
		: null;

	const facts = (config.facts || [])
		.filter((fact) => !fact.show || fact.show(d[fact.field]))
		.map((fact) => {
			const value = fact_value(fact, d, fmt);
			if (!value) return null;
			return {
				label: fact.label(),
				value,
				href: fact.link && text(d[fact.field]) ? desk_href(fact.link, d[fact.field]) : "",
			};
		})
		.filter(Boolean);

	const own_title = config.title ? text(config.title(d)) : "";
	return {
		doctype,
		eyebrow: o.is_new || !name ? fresh : `${label} · ${name}`,
		title: own_title || (o.is_new || !name ? fresh : name),
		status,
		facts,
		pillar: pillar_of(doctype, d),
	};
}

/**
 * The band's markup. Every word in it came through esc(); the status is sf_kit's chip, so it carries
 * its word and its tone, never color alone. The `sf-form-band` element itself is the bundle's (it holds
 * the slot); this is its content.
 */
export function band_html(model) {
	const m = model || {};
	const facts = (m.facts || [])
		.map((fact) => {
			const value = fact.href
				? `<a class="sf-form-band-link" href="${esc(fact.href)}">${esc(fact.value)}</a>`
				: `<span class="sf-form-band-value">${esc(fact.value)}</span>`;
			return `<li class="sf-form-band-fact"><span class="sf-form-band-key">${esc(fact.label)}</span> ${value}</li>`;
		})
		.join("");
	// Not a live region: the band redraws on every edit, and a status that announced itself each time
	// would talk over the person typing. A screen reader reads "Status: Draft" in page order instead.
	const status = m.status
		? `<span class="sf-form-band-status"><span class="sf-form-band-sr">${esc(m.status.label)}: </span>${chip(
				m.status.value,
				m.status.tone
		  )}</span>`
		: "";
	const pillar = PILLARS.includes(m.pillar) ? m.pillar : "neutral";
	return `<div class="sf-form-band-inner">
		<div class="sf-form-band-eyebrow">${esc(m.eyebrow)}</div>
		<div class="sf-form-band-head">
			<h2 class="sf-form-band-title">${esc(m.title)}</h2>${status}
		</div>${facts ? `<ul class="sf-form-band-facts">${facts}</ul>` : ""}
	</div>
	<div class="sf-form-band-stripe sf-form-band-stripe--${pillar}" aria-hidden="true"></div>`;
}
