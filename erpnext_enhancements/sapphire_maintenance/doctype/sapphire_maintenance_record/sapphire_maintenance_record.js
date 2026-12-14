/**
 * Desk form script for the Sapphire Maintenance Record doctype.
 *
 * Loaded automatically by Frappe when the Maintenance Record form opens
 * (co-located with the doctype). Drives the technician's on-site workflow:
 *
 *  - setup:    restricts the consumables Item link to stock items in the
 *              configured consumables item group (ERPNext Enhancements
 *              Settings; empty = any stock item).
 *  - maintenance_contract / project / serial_no change: (a)
 *              populate_from_template instantiates all four section tables
 *              (results, chemistry readings, cleaning tasks, consumables)
 *              from the resolved modular template via the whitelisted
 *              `get_visit_payload` — asking before overwriting non-empty
 *              tables; (b) render_dashboard fetches `get_dashboard_context`
 *              and renders an in-form HTML briefing (safety instructions,
 *              access codes/site notes, contract access + cadence, service
 *              scope, recent visits). A scheduler-drafted record populates
 *              itself on first open (refresh with empty tables).
 *  - safety gate: all four section tables stay hidden behind an orange
 *              warning banner until the technician ticks
 *              `safety_acknowledged` (toggle_safety_gate).
 *
 * All server-supplied strings are passed through `frappe.utils.xss_sanitise`
 * before being injected into the dashboard HTML.
 */

const EE_SECTION_TABLES = ["maintenance_results", "chemistry_readings", "cleaning_tasks", "consumables"];

// What get_dashboard_context requires: one of these roles (sapphire_maintenance/permissions.py
// VIEW_ALL_ROLES; tests/test_access_checks_ops.py holds the two lists equal) and read on Project.
// Without both the form skips the briefing rather than asking for it and being refused.
const EE_BRIEFING_ROLES = ["System Manager", "Projects Manager", "Maintenance Supervisor", "Maintenance User"];

function ee_sees_briefing() {
	return frappe.user.has_role(EE_BRIEFING_ROLES) && frappe.model.can_read("Project");
}

// get_visit_payload is for the people who fill a visit form in: create or write on the doctype.
function ee_fills_visits(frm) {
	return frappe.model.can_create(frm.doctype) || frappe.model.can_write(frm.doctype);
}

function ee_tables_empty(frm) {
	return EE_SECTION_TABLES.every((table) => !(frm.doc[table] || []).length);
}

function ee_tables_pristine(frm) {
	// True when the tech hasn't entered anything yet — rebuilding loses nothing.
	return (
		(frm.doc.maintenance_results || []).every((r) => !r.answer && !r.selection) &&
		(frm.doc.chemistry_readings || []).every((r) => !r.reading_value && !r.notes) &&
		(frm.doc.cleaning_tasks || []).every((r) => !r.is_done && !r.not_applicable && !r.notes) &&
		(frm.doc.consumables || []).every((r) => !r.qty)
	);
}

// The weekday (0-6) the checklist is built for: the day done, else scheduled, else today. The
// server's checklist_day reads the same two fields in the same order (visit_days.py).
function ee_payload_weekday(frm) {
	const day = frm.doc.visit_date || frm.doc.scheduled_visit_date || frappe.datetime.get_today();
	return frappe.datetime.str_to_obj(day).getDay();
}

function ee_apply_payload(frm, payload) {
	const mapping = {
		maintenance_results: payload.results,
		chemistry_readings: payload.readings,
		cleaning_tasks: payload.tasks,
		consumables: payload.consumables,
	};
	EE_SECTION_TABLES.forEach((table) => {
		frm.clear_table(table);
		(mapping[table] || []).forEach((row) => {
			Object.assign(frm.add_child(table), row);
		});
		frm.refresh_field(table);
	});
	if (payload.template) {
		frm.set_value("template", payload.template);
	}
}

// Web Speech API dictation into visit_notes — supported on Chrome/Android
// (the techs' field devices); the button simply doesn't appear elsewhere.
function ee_setup_dictation(frm) {
	const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
	if (!Recognition || frm.doc.docstatus !== 0) return;

	frm.add_custom_button(__("🎤 Dictate Note"), () => {
		if (frm._ee_recognition) {
			frm._ee_recognition.stop();
			return;
		}
		const recognition = new Recognition();
		frm._ee_recognition = recognition;
		recognition.lang = frappe.boot.lang || "en-US";
		recognition.interimResults = false;
		recognition.continuous = false;
		frappe.show_alert({ message: __("Listening… tap the button again to stop."), indicator: "blue" });

		recognition.onresult = (event) => {
			const transcript = Array.from(event.results)
				.map((r) => r[0].transcript)
				.join(" ")
				.trim();
			if (transcript) {
				const existing = frm.doc.visit_notes ? frm.doc.visit_notes + "\n" : "";
				frm.set_value("visit_notes", existing + transcript);
				frappe.show_alert({ message: __("Note added."), indicator: "green" });
			}
		};
		recognition.onerror = () => {
			frappe.show_alert({ message: __("Could not capture audio."), indicator: "red" });
		};
		recognition.onend = () => {
			frm._ee_recognition = null;
		};
		recognition.start();
	}, __("Tools"));
}

// Apply to all fountains (v1.917.0): the Visit Wizard's button, on the form. Copies the work done
// on one water feature of a site visit to the visit's other features; the server decides what is
// copied and saves the visit (api/maintenance_visit.preview_apply_to_all / apply_to_all, rules in
// sapphire_maintenance/apply_to_all.py). The water features are the ones the rows are tagged with,
// as on the server (features()): a visit for one feature has none to copy between.
function ee_copy_features(frm) {
	if (frm.doc.serial_no) return [];
	const seen = [];
	["chemistry_readings", "consumables", "maintenance_results", "cleaning_tasks"].forEach((table) =>
		(frm.doc[table] || []).forEach((row) => {
			if (row.serial_no && !seen.includes(row.serial_no)) seen.push(row.serial_no);
		})
	);
	return seen.length > 1 ? seen : [];
}

// MultiCheck writes an option's label and value into its markup as they are, so the label (a
// Serial No's item name) is escaped here and the value is the target's position, never its name.
function ee_apply_all_targets(summary) {
	return (summary.targets || []).map((target, index) => {
		let label = __("{0}: {1} to fill, {2} already answered and left as they are", [
			frappe.utils.escape_html(String(target.label == null ? "" : target.label)),
			Number(target.fill) || 0,
			Number(target.kept) || 0,
		]);
		const unmatched = (target.unmatched || []).length;
		if (unmatched) label += `, ${__("{0} with no matching answer", [unmatched])}`;
		return { label, value: String(index), checked: 1 };
	});
}

function ee_apply_all_notes(summary) {
	const esc = (text) => frappe.utils.escape_html(String(text == null ? "" : text));
	const notes = [
		__("Copies tasks marked done and inspection lines that passed, only onto lines nothing was entered on."),
		__("Never copied: readings, chemicals and amounts, notes, photos, follow-ups and signatures."),
	];
	if (!Number(summary.copyable)) {
		notes.push(`<b>${__("Nothing on {0} to copy yet.", [esc(summary.source_label)])}</b>`);
	}
	(summary.targets || []).forEach((target) => {
		if ((target.unmatched || []).length) {
			notes.push(
				__("Not filled on {0}, its line has no such answer: {1}", [esc(target.label), esc(target.unmatched.join(", "))])
			);
		}
		if ((target.still_needed || []).length) {
			notes.push(
				__("Still required on {0}, by hand: {1}", [esc(target.label), esc(target.still_needed.join(", "))])
			);
		}
	});
	if ((summary.not_copied || []).length) {
		notes.push(
			__("Not copied from {0}, because each fountain needs its own answer: {1}", [
				esc(summary.source_label),
				esc(summary.not_copied.join(", ")),
			])
		);
	}
	return `<div class="text-muted small">${notes.map((note) => `<p>${note}</p>`).join("")}</div>`;
}

// The dialog, outside the form so node can run it (tests/test_visit_apply_to_all.py), the same
// way as the Visit Wizard's vz_apply_all_dialog. `first` is preview_apply_to_all's answer,
// `modified()` the version on the form when Apply is pressed, `applied(answer)` takes
// apply_to_all's. Apply sends only the source whose answer is on screen, and only once: not
// while another source's preview is on its way, and not again from a double press or from
// Ctrl+Enter, which frappe sends to the button even when it is disabled.
function ee_apply_all_dialog(record, first, modified, applied) {
	let summary = first || {};
	let ticket = 0;
	let previewing = false;
	let applying = false;
	const dialog = new frappe.ui.Dialog({
		title: __("Apply to all fountains"),
		fields: [
			{
				fieldname: "source",
				fieldtype: "Select",
				label: __("Copy the work done on"),
				reqd: 1,
				// Escaped: frappe writes a Select option's label in with .html().
				options: (summary.features || []).map((feature) => ({
					label: frappe.utils.escape_html(String(feature.label == null ? "" : feature.label)),
					value: feature.serial,
				})),
				default: summary.source,
			},
			{
				fieldname: "targets",
				fieldtype: "MultiCheck",
				label: __("Copy to"),
				columns: 1,
				sort_options: 0,
				options: ee_apply_all_targets(summary),
			},
			{ fieldname: "notes", fieldtype: "HTML" },
		],
		primary_action_label: __("Apply"),
		primary_action: (values) => {
			if (applying || previewing || summary.source !== dialog.get_value("source")) return;
			if (!Number(summary.copyable)) {
				frappe.msgprint(__("Nothing on {0} to copy yet.", [frappe.utils.escape_html(summary.source_label || "")]));
				return;
			}
			const targets = ((values || {}).targets || [])
				.map((index) => ((summary.targets || [])[Number(index)] || {}).serial)
				.filter(Boolean);
			if (!targets.length) {
				frappe.msgprint(__("Tick at least one water feature to fill."));
				return;
			}
			applying = true;
			dialog.disable_primary_action();
			frappe
				.call({
					method: "erpnext_enhancements.api.maintenance_visit.apply_to_all",
					args: { record, source: summary.source, targets: JSON.stringify(targets), modified: modified() },
					freeze: true,
					freeze_message: __("Applying…"),
				})
				.then((answer) => {
					dialog.hide();
					applied(answer.message || {});
				})
				.catch(() => {
					// frappe has said why (out of date, not permitted).
					applying = false;
					if (!previewing) dialog.enable_primary_action();
				});
		},
	});
	const paint = () => {
		dialog.set_df_property("targets", "options", ee_apply_all_targets(summary));
		dialog.fields_dict.targets.refresh();
		dialog.fields_dict.notes.$wrapper.html(ee_apply_all_notes(summary));
	};
	// Another source: ask again, and paint only the newest answer. The ticket moves on every
	// change, back to the source on screen too, so an answer still on its way is dropped.
	dialog.fields_dict.source.$input.on("change", () => {
		const source = dialog.get_value("source");
		const mine = ++ticket;
		if (!source || source === summary.source) {
			previewing = false;
			if (!applying) dialog.enable_primary_action();
			return;
		}
		previewing = true;
		dialog.disable_primary_action();
		frappe
			.call({
				method: "erpnext_enhancements.api.maintenance_visit.preview_apply_to_all",
				args: { record, source },
			})
			.then((answer) => {
				if (mine !== ticket) return;
				previewing = false;
				summary = answer.message || {};
				paint();
				if (!applying) dialog.enable_primary_action();
			})
			.catch(() => {
				if (mine !== ticket) return;
				previewing = false;
				dialog.set_value("source", summary.source);
				if (!applying) dialog.enable_primary_action();
			});
	});
	paint();
	dialog.show();
	return dialog;
}

function ee_apply_to_all(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the visit first: Apply to all fountains copies what is saved."));
		return;
	}
	if (frm.__ee_apply_opening) return;
	frm.__ee_apply_opening = true;
	const record = frm.doc.name;
	frappe
		.call({
			method: "erpnext_enhancements.api.maintenance_visit.preview_apply_to_all",
			args: { record, source: null },
		})
		.then((r) => {
			frm.__ee_apply_opening = false;
			if (frm.doc.name !== record) return;
			ee_apply_all_dialog(
				record,
				r.message || {},
				() => frm.doc.modified,
				(result) => {
					frm.reload_doc();
					let message = __("{0} items filled, {1} left as they were.", [
						Number(result.filled) || 0,
						Number(result.kept) || 0,
					]);
					if (Number(result.unmatched)) {
						message += ` ${__("{0} not filled: no matching answer.", [Number(result.unmatched)])}`;
					}
					frappe.msgprint({
						title: __("Applied to all fountains"),
						indicator: Number(result.filled) ? "green" : "orange",
						message,
					});
				}
			);
		})
		.catch(() => {
			// frappe has already said why (no signal, or the server refused).
			frm.__ee_apply_opening = false;
		});
}

// Tiny inline SVG sparkline for the dashboard chemistry trends.
function ee_sparkline(points, min_value, max_value) {
	if (!points || points.length < 2) return "";
	const w = 110, h = 26, pad = 3;
	const values = points.map((p) => p.value);
	let low = Math.min.apply(null, values.concat(min_value || []));
	let high = Math.max.apply(null, values.concat(max_value || []));
	if (high === low) { high += 1; low -= 1; }
	const x = (i) => pad + (i * (w - 2 * pad)) / (points.length - 1);
	const y = (v) => h - pad - ((v - low) * (h - 2 * pad)) / (high - low);
	const path = points.map((p, i) => (i ? "L" : "M") + x(i).toFixed(1) + "," + y(p.value).toFixed(1)).join(" ");
	const dots = points
		.map((p, i) =>
			`<circle cx="${x(i).toFixed(1)}" cy="${y(p.value).toFixed(1)}" r="2.2" fill="${p.out_of_range ? "#dc2626" : "#2563eb"}"/>`
		)
		.join("");
	return (
		`<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" style="vertical-align:middle;">` +
		`<path d="${path}" fill="none" stroke="#94a3b8" stroke-width="1.5"/>${dots}</svg>`
	);
}

// "What the agreement covers" (v1.620.0): the Visit Wizard's Safety-step card (v1.619.0) on the
// desk form too, so whoever reviews or keys in a visit sees the schedule, Exhibit A and the
// exclusions the technician saw. From get_dashboard_context's `agreement` (agreement_scope.py:
// no rate field; nothing without a maintenance agreement the user may read). Collapsed.
function ee_agreement_html(scope) {
	if (!scope || !scope.name) return "";
	const text = (v) => frappe.utils.escape_html(v == null ? "" : String(v)).replace(/\n/g, "<br>");
	const row = (label, value) =>
		value ? `<p class="mt-1"><span class="font-bold">${text(label)}:</span> ${text(value)}</p>` : "";
	let body =
		row(__("Visits"), scope.schedule) +
		row(__("Days"), scope.preferred_days) +
		row(__("Time window"), scope.time_window) +
		row(__("Spring startup"), scope.startup) +
		row(__("Winterization"), scope.winterization) +
		row(__("Services chosen"), (scope.services || []).join(", "));
	if (scope.custom_plan) {
		body += `<p class="mt-2 font-bold">${__("Custom plan (Exhibit A)")}</p><p>${text(scope.custom_plan)}</p>`;
	}
	if (scope.billed_on_top) {
		body += `<p class="mt-2">${text(scope.billed_on_top)}</p>`;
	}
	const left_out = scope.not_included || [];
	if (left_out.length) {
		body += `<p class="mt-2 font-bold">${__("Not included: raise a follow-up for a quote")}</p><ul class="list-disc list-inside">${left_out
			.map((line) => `<li>${text(line)}</li>`)
			.join("")}</ul>`;
	}
	const summary = [scope.schedule, scope.time_window].filter(Boolean).join(" · ");
	return `
		<details class="p-4 bg-amber-50 border-l-4 border-amber-400 rounded-r-md">
			<summary class="text-sm font-bold text-amber-800" style="cursor:pointer">
				${__("What the agreement covers")}${summary ? ` <span class="font-normal">· ${text(summary)}</span>` : ""}
			</summary>
			<div class="mt-2 text-sm text-amber-900">${body}</div>
		</details>
	`;
}

// "Compared with last visit" (v1.595.0): each reading on this visit beside its value at the
// site's previous approved visit, from get_dashboard_context's `compared`, which reads
// visit_compare.py, as the review email and the Visit Review page do.
function ee_compared_html(compared) {
	if (!compared || !(compared.lines || []).length) return "";
	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
	const number = (v) => String(Math.round(v * 1000) / 1000);
	const features = compared.features || {};
	const named = new Set(compared.lines.map((l) => l.serial_no || "")).size > 1;
	let body;
	if (compared.first_visit) {
		body = `<p class="text-xs text-gray-500">${__("First recorded visit: no earlier approved visit to compare with.")}</p>`;
	} else {
		body = compared.lines
			.map((line) => {
				const label = named && line.serial_no ? `${line.reading} (${features[line.serial_no] || line.serial_no})` : line.reading;
				const now = line.value == null ? __("Not recorded") : `${number(line.value)} ${line.uom || ""}`;
				let was = __("No earlier reading");
				if (line.previous != null) {
					const day = line.previous_day ? frappe.datetime.str_to_user(line.previous_day) : "";
					was = __("was {0} on {1}", [number(line.previous), day]);
					if (line.change) was += ` (${line.change > 0 ? "+" : ""}${number(line.change)})`;
				}
				return `
				<div class="flex justify-between items-center py-1 border-b border-gray-100 last:border-0">
					<span class="text-xs font-medium text-gray-600">${esc(label)}</span>
					<span class="text-xs ${line.out_of_range ? "font-bold text-red-600" : "text-gray-700"}">${esc(now)}</span>
					<span class="text-xs text-gray-500">${esc(was)}</span>
				</div>`;
			})
			.join("");
	}
	return `
		<div class="p-4 bg-indigo-50 border-l-4 border-indigo-400 rounded-r-md">
			<h3 class="text-sm font-bold text-indigo-800">${__("Compared with last visit")}</h3>
			<div class="mt-2">${body}</div>
		</div>`;
}

frappe.ui.form.on("Sapphire Maintenance Record", {
	setup: function (frm) {
		// Filter items in consumables to stock items in the configured group
		frm.set_query("item", "consumables", function () {
			const filters = [["is_stock_item", "=", 1]];
			if (frm._ee_consumables_item_group) {
				filters.push(["item_group", "=", frm._ee_consumables_item_group]);
			}
			return { filters: filters };
		});
		// From the boot payload, not frappe.db.get_single_value: that needs read on
		// ERPNext Enhancements Settings, and everyone but a System Manager got "No permission
		// for ERPNext Enhancements Settings" each time this form opened (boot.py).
		frm._ee_consumables_item_group = (frappe.boot.ee_item_pickers || {}).consumables_item_group;

		frm.set_query("serial_no", function () {
			return {
				filters: {
					// Add filters here if we want to restrict to specific items
				},
			};
		});

		frm.set_query("maintenance_contract", function () {
			const filters = { status: "Active" };
			if (frm.doc.project) {
				filters.project = frm.doc.project;
			}
			return { filters: filters };
		});
	},

	refresh: function (frm) {
		frm.trigger("toggle_safety_gate");
		frm.trigger("render_historical_visits");
		if (frm.doc.project) {
			frm.trigger("render_dashboard");
		}
		// Scheduler-drafted records arrive as bare headers: fill them on first open.
		if (frm.doc.docstatus === 0 && frm.doc.project && ee_tables_empty(frm)) {
			frm.trigger("populate_from_template");
		}

		// Visit completeness at a glance (computed server-side in validate).
		if (!frm.is_new() && !ee_tables_empty(frm)) {
			const pct = frm.doc.completion_percent || 0;
			const color = pct >= 100 ? "green" : pct >= 50 ? "orange" : "red";
			frm.dashboard.add_indicator(__("{0}% Complete", [pct]), color);
		}

		// The guided touch-first flow for techs — same record, no grids.
		if (!frm.is_new() && frm.doc.docstatus === 0) {
			// In the desk, onto the visit's own address (/desk/visit-wizard/<visit>): one history
			// entry, so Back returns to this form. A hand-built /app/... link reloaded the whole page.
			frm.add_custom_button(__("Open Visit Wizard"), () => {
				frappe.set_route("visit-wizard", frm.doc.name);
			});
			// v1.917.0: one water feature's work done, copied to the visit's other features. Only for
			// someone who may change this visit: its own permission (docinfo, from the server), not
			// the doctype's, which a reader of this one visit may hold for others.
			if (ee_copy_features(frm).length && frappe.perm.has_perm(frm.doctype, 0, "write", frm.doc)) {
				frm.add_custom_button(__("Apply to all fountains"), () => ee_apply_to_all(frm), __("Tools"));
			}
		}

		ee_setup_dictation(frm);

		// The client's sign-off by email (v1.614.0): its status, and the button to send or
		// re-send the link. Draft, waiting or approved alike: the client can sign after approval.
		if (!frm.is_new() && frm.doc.docstatus !== 2) {
			frm.trigger("render_sign_off");
		}
	},

	render_sign_off: function (frm) {
		const name = frm.doc.name;
		frappe.call({
			method: "erpnext_enhancements.sapphire_maintenance.sign_off.get_sign_off_status",
			args: { record: name },
			callback: (r) => {
				if (frm.doc.name !== name) return;
				const status = r.message || {};
				const request = status.request;
				if (frm.doc.client_sign_off || request) {
					const live = request && ["Sent", "Viewed"].includes(request.status);
					const color = frm.doc.client_sign_off ? "green" : live ? "blue" : "gray";
					// Escaped: the summary carries the name the client typed on a public page.
					frm.dashboard.add_indicator(
						__("Client sign-off: {0}", [frappe.utils.escape_html(status.summary || "")]),
						color
					);
				}
				if (!status.can_send) return;
				const live = request && ["Sent", "Viewed"].includes(request.status);
				frm.add_custom_button(live ? __("Re-send Sign-off Link") : __("Email Client to Sign Off"), () => {
					frappe.prompt(
						[
							{
								fieldname: "email",
								fieldtype: "Data",
								options: "Email",
								label: __("Client's email"),
								reqd: 1,
								default: (request && request.email) || status.default_email || "",
								description: live
									? __("A new link replaces the one already sent. The visit's review does not wait for it.")
									: __("The client gets a link to read the service report and sign it off. The visit's review does not wait for it."),
							},
						],
						(values) => {
							frappe.call({
								method: "erpnext_enhancements.sapphire_maintenance.sign_off.send_sign_off_request",
								args: { record: name, email: values.email },
								freeze: true,
								freeze_message: __("Sending…"),
								callback: (sent) => {
									const to = (sent.message || {}).email || values.email;
									frappe.show_alert({ message: __("Sign-off link emailed to {0}", [frappe.utils.escape_html(to)]), indicator: "green" });
									frm.reload_doc();
								},
							});
						},
						__("Email the client to sign off"),
						__("Send")
					);
				});
			},
		});
	},

	safety_acknowledged: function (frm) {
		frm.trigger("toggle_safety_gate");
	},

	toggle_safety_gate: function (frm) {
		const is_acknowledged = frm.doc.safety_acknowledged;
		EE_SECTION_TABLES.forEach((table) => {
			frm.set_df_property(table, "hidden", !is_acknowledged);
		});

		if (!is_acknowledged) {
			const overlay_html = `
				<div class="p-4 mb-4 text-orange-700 bg-orange-100 border-l-4 border-orange-500" role="alert">
					<p class="font-bold">Safety Compliance Required</p>
					<p>Please review safety instructions and check the <strong>Safety Procedures & PPE Acknowledged</strong> box to begin the checklist.</p>
				</div>
			`;
			frm.get_field("dashboard").$wrapper.prepend(overlay_html);
		} else {
			frm.get_field("dashboard").$wrapper.find(".bg-orange-100").remove();
		}
	},

	maintenance_contract: function (frm) {
		frm.trigger("populate_from_template");
		frm.trigger("render_dashboard");
	},

	// A one-off job with no contract (v1.778.0): the call brings the project, the customer
	// and the template of its service type.
	service_call: function (frm) {
		if (frm.doc.service_call && frm.doc.docstatus === 0) {
			frappe.db.get_value("Service Call", frm.doc.service_call, ["project", "customer", "serial_no"]).then((r) => {
				const call = (r && r.message) || {};
				if (call.project && !frm.doc.project) frm.set_value("project", call.project);
				if (call.customer && !frm.doc.customer) frm.set_value("customer", call.customer);
				if (call.serial_no && !frm.doc.serial_no) frm.set_value("serial_no", call.serial_no);
				frm.trigger("populate_from_template");
			});
			return;
		}
		frm.trigger("populate_from_template");
	},

	project: function (frm) {
		frm.trigger("populate_from_template");
		frm.trigger("render_dashboard");
		frm.trigger("render_historical_visits");
	},

	serial_no: function (frm) {
		frm.trigger("populate_from_template");
		frm.trigger("render_dashboard");
	},

	visit_date: function (frm) {
		frm.trigger("rebuild_for_day");
	},

	scheduled_visit_date: function (frm) {
		frm.trigger("rebuild_for_day");
	},

	// A checklist line can be set to weekdays (v1.619.0), so the visit's day decides which lines
	// it gets. A paper visit keyed in project first and date second was built for today; when
	// the day moves to another weekday, rebuild (silently while nothing is filled in, after
	// asking otherwise). Only tables this form built: a visit opened with its rows already made
	// (by the Visit Wizard, or saved earlier) keeps them when a reviewer corrects its date.
	rebuild_for_day: function (frm) {
		if (frm.doc.docstatus !== 0 || frm._ee_payload_weekday === undefined) return;
		if (ee_payload_weekday(frm) !== frm._ee_payload_weekday) {
			frm.trigger("populate_from_template");
		}
	},

	populate_from_template: function (frm) {
		if (frm.doc.docstatus !== 0 || !ee_fills_visits(frm)) return;
		if (!frm.doc.project && !frm.doc.maintenance_contract && !frm.doc.service_call) return;

		const fill = () => {
			frm._ee_payload_weekday = ee_payload_weekday(frm);
			frappe.call({
				method: "erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record.get_visit_payload",
				args: {
					project: frm.doc.project,
					serial_no: frm.doc.serial_no,
					maintenance_contract: frm.doc.maintenance_contract,
					// A one-off job's template comes from the call (v1.778.0).
					service_call: frm.doc.service_call,
					technician: frm.doc.technician,
					visit_label: frm.doc.visit_label,
					// Lines set to other weekdays stay off this visit (v1.619.0).
					visit_date: frm.doc.visit_date || frm.doc.scheduled_visit_date,
				},
				callback: function (r) {
					if (r.message) {
						ee_apply_payload(frm, r.message);
					}
				},
			});
		};

		if (ee_tables_empty(frm) || ee_tables_pristine(frm)) {
			fill();
		} else {
			frappe.confirm(
				__("Rebuild the visit form from the template? Entries already made in the tables below will be cleared."),
				fill
			);
		}
	},

	render_dashboard: function (frm) {
		if (!frm.doc.project || !ee_sees_briefing()) return;

		frappe.call({
			method: "erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record.get_dashboard_context",
			args: {
				project: frm.doc.project,
				serial_no: frm.doc.serial_no,
				record: frm.is_new() ? null : frm.doc.name,
			},
			callback: function (r) {
				if (r.message) {
					const ctx = r.message;
					const sanitise = frappe.utils.xss_sanitise;
					const safety = sanitise(ctx.profile.safety_instructions || "No specific safety instructions provided.");
					const codes = sanitise(ctx.profile.access_codes || ctx.contract.gate_code || "N/A");
					const site_instr = sanitise(ctx.serial_no.custom_site_instructions || "No specific site instructions.");

					let contract_html = "";
					if (ctx.contract && ctx.contract.name) {
						const parts = [];
						if (ctx.contract.key_location) {
							parts.push(`Key: <span class="font-mono">${sanitise(ctx.contract.key_location)}</span>`);
						}
						if (ctx.contract.preferred_days || ctx.contract.preferred_time) {
							parts.push(
								`Preferred: ${sanitise(ctx.contract.preferred_days || "")} ${sanitise(ctx.contract.preferred_time || "")}`
							);
						}
						if (parts.length) {
							contract_html = `<p class="mt-1 text-sm text-blue-700">${parts.join(" &middot; ")}</p>`;
						}
					}

					let trends_html = "";
					if (ctx.trends && ctx.trends.length) {
						const rows = ctx.trends
							.map((t) => {
								const latest = t.points[t.points.length - 1];
								return `
								<div class="flex justify-between items-center py-1 border-b border-gray-100 last:border-0">
									<span class="text-xs font-medium text-gray-600">${sanitise(t.reading)}</span>
									${ee_sparkline(t.points, t.min_value, t.max_value)}
									<span class="text-xs ${latest.out_of_range ? "font-bold text-red-600" : "text-gray-500"}">
										${latest.value} ${sanitise(t.uom || "")}
									</span>
								</div>`;
							})
							.join("");
						trends_html = `
							<div class="p-4 bg-indigo-50 border-l-4 border-indigo-400 rounded-r-md">
								<h3 class="text-sm font-bold text-indigo-800">Chemistry Trends (last visits)</h3>
								<div class="mt-2">${rows}</div>
							</div>
						`;
					}

					const compared_html = ee_compared_html(ctx.compared);

					let scope_html = "";
					const deliverables = (ctx.service_scope && ctx.service_scope.deliverables) || [];
					if (deliverables.length) {
						scope_html = `
							<div class="p-4 bg-green-50 border-l-4 border-green-400 rounded-r-md">
								<h3 class="text-sm font-bold text-green-800">Contracted Service Scope</h3>
								<ul class="mt-2 text-sm text-green-700 list-disc list-inside">
									${deliverables.map((d) => `<li>${sanitise(d)}</li>`).join("")}
								</ul>
							</div>
						`;
					}

					let visits_html = "";
					if (ctx.visits && ctx.visits.length > 0) {
						visits_html = ctx.visits
							.map(
								(v) => `
							<div class="flex justify-between py-1 border-b border-gray-100 last:border-0">
								<span class="text-xs font-medium text-gray-600">${frappe.datetime.global_date_format(v.creation)}</span>
								<span class="text-xs text-gray-500">${sanitise(v.technician || "")}</span>
							</div>
						`
							)
							.join("");
					} else {
						visits_html = '<p class="text-xs text-gray-400">No recent visits found.</p>';
					}

					const dashboard_html = `
						<div class="space-y-4">
							<!-- Critical Safety -->
							<div class="p-4 border-l-4 bg-red-50 border-red-400 rounded-r-md">
								<div class="flex">
									<div class="flex-shrink-0">
										<svg class="w-5 h-5 text-red-400" viewBox="0 0 20 20" fill="currentColor">
											<path fill-rule="evenodd" d="M8.257 3.099c.765-1.36 2.722-1.36 3.486 0l5.58 9.92c.75 1.334-.213 2.98-1.742 2.98H4.42c-1.53 0-2.493-1.646-1.743-2.98l5.58-9.92zM11 13a1 1 0 11-2 0 1 1 0 012 0zm-1-8a1 1 0 00-1 1v3a1 1 0 002 0V6a1 1 0 00-1-1z" clip-rule="evenodd" />
										</svg>
									</div>
									<div class="ml-3">
										<h3 class="text-sm font-bold text-red-800">Safety Instructions</h3>
										<p class="mt-1 text-sm text-red-700">${safety}</p>
									</div>
								</div>
							</div>

							<!-- Site & Asset Context -->
							<div class="grid grid-cols-1 gap-4 md:grid-cols-2">
								<div class="p-4 bg-blue-50 border-l-4 border-blue-400 rounded-r-md">
									<h3 class="flex items-center text-sm font-bold text-blue-800">
										<svg class="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17.657 16.657L13.414 20.9a1.998 1.998 0 01-2.827 0l-4.244-4.243a8 8 0 1111.314 0z"></path><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 11a3 3 0 11-6 0 3 3 0 016 0z"></path></svg>
										Access & Site
									</h3>
									<p class="mt-2 text-sm text-blue-700">Code: <span class="font-mono font-bold">${codes}</span></p>
									${contract_html}
									<p class="mt-1 text-sm text-blue-700 italic">${site_instr}</p>
								</div>

								<!-- Historical Context -->
								<div class="p-4 bg-gray-50 border-l-4 border-gray-400 rounded-r-md">
									<h3 class="flex items-center text-sm font-bold text-gray-800">
										<svg class="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg>
										Recent Visits
									</h3>
									<div class="mt-2">
										${visits_html}
									</div>
								</div>
							</div>

							${ee_agreement_html(ctx.agreement)}

							${compared_html}

							${trends_html}

							${scope_html}
						</div>
					`;
					frm.get_field("dashboard").$wrapper.html(dashboard_html);
					frm.trigger("toggle_safety_gate");
				}
			},
		});
	},

	// Read-only "Historical Visits" panel (HTML field) — last 5 submitted visits
	// for the Project, with a link back to each record. Replaces the former
	// virtual `historical_visits` child table. Depends only on the project, so
	// it's refreshed from `refresh` and the `project` change.
	render_historical_visits: function (frm) {
		const field = frm.get_field("historical_visits");
		if (!field) return;
		if (!frm.doc.project) {
			field.$wrapper.empty();
			return;
		}

		frappe.call({
			method: "erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record.get_historical_visits",
			args: { project: frm.doc.project, exclude: frm.doc.name },
			callback: function (r) {
				const visits = r.message || [];
				const sanitise = frappe.utils.xss_sanitise;
				let rows_html;
				if (visits.length) {
					rows_html = visits
						.map(
							(v) => `
						<div class="flex justify-between items-center py-1 border-b border-gray-100 last:border-0">
							<a class="text-xs font-medium text-blue-600" href="/desk/sapphire-maintenance-record/${encodeURIComponent(v.name)}">
								${frappe.datetime.global_date_format(v.creation)}
							</a>
							<span class="text-xs text-gray-500">${sanitise(v.technician || "")}</span>
						</div>`
						)
						.join("");
				} else {
					rows_html = '<p class="text-xs text-gray-400">No previous visits for this project.</p>';
				}

				const html = `
					<div class="p-4 bg-gray-50 border-l-4 border-gray-400 rounded-r-md">
						<h3 class="flex items-center text-sm font-bold text-gray-800">
							<svg class="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg>
							Historical Visits
						</h3>
						<div class="mt-2">${rows_html}</div>
					</div>
				`;
				field.$wrapper.html(html);
			},
		});
	},
});

// A cleaning task is done, N/A, or neither (v1.598.0). The grid shows both boxes, and the
// record's validate settles a row ticked both ways as done, so without this a reviewer who
// ticks N/A to correct a task wrongly marked done would see it put back to Done on save, and
// the customer's report would say Done. Whichever box was ticked last wins here.
frappe.ui.form.on("Sapphire Cleaning Task", {
	is_done(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.is_done && row.not_applicable) frappe.model.set_value(cdt, cdn, "not_applicable", 0);
	},
	not_applicable(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.not_applicable && row.is_done) frappe.model.set_value(cdt, cdn, "is_done", 0);
	},
});
