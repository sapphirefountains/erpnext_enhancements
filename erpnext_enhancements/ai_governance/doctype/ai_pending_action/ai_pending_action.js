/**
 * AI Pending Action form — the plain-words card, and the Confirm / Cancel buttons.
 *
 * Calls the whitelisted endpoints in assistant_tools/ by dotted path (frappe.call
 * resolves them at request time — no Python import, which keeps the FAC-optional
 * tripwire green). Buttons only show on Pending rows for the requester or a System
 * Manager; the server re-checks identity and expiry regardless.
 *
 * The card (pending_action_view.get_card_view) is read-only: what the action does, the
 * records' values now and after, and once it has run, a button to open what it made. It
 * changes nothing about what Confirm runs.
 */
const REDACTED = "***REDACTED***";
const CARD_VIEW = "erpnext_enhancements.assistant_tools.pending_action_view.get_card_view";

// The card arrives as HTML the server built and escaped (pending_action_view.render_html).
// It goes straight into the field's wrapper, never through set_value or df.options: the HTML
// control runs those through frappe.render, a template engine, and the card carries text the
// model wrote.
function render_card_view(frm) {
	const field = frm.fields_dict.card_view;
	if (!field || !field.$wrapper || frm.is_new()) return;
	const name = frm.doc.name;
	// A second refresh before the first answer lands must not draw the older answer last.
	const token = (frm.__ee_card_view_token = (frm.__ee_card_view_token || 0) + 1);
	const current = () => token === frm.__ee_card_view_token && frm.doc.name === name;
	frm.__ee_card_view = null;
	field.$wrapper.html(`<div class="text-muted small">${__("Loading...")}</div>`);
	// Settle on the returned promise, not on `error:`: frappe.call never calls that on a
	// query timeout or deadlock, which would leave "Loading..." on the card for good.
	frappe.call({ method: CARD_VIEW, type: "GET", args: { name }, silent: true }).then(
		(r) => {
			if (!current()) return;
			const view = (r && r.message) || {};
			frm.__ee_card_view = view;
			field.$wrapper.html(view.html || "");
			add_open_button(frm, view);
		},
		() => {
			if (current()) card_unavailable(frm, field);
		}
	);
}

// One record made or changed: a primary button to it. Several (a batch): the card lists the
// links instead. The route comes from the record's DocType and name, never a stored URL.
function add_open_button(frm, view) {
	const links = (view.outcome && view.outcome.links) || [];
	if (links.length !== 1) return;
	const link = links[0];
	if (!Array.isArray(link.route) || link.route.length !== 3) return;
	// add_custom_button writes the label into the page as HTML (the toolbar and the phone
	// menu both), and a record name is anything the model chose.
	frm.add_custom_button(frappe.utils.escape_html(link.label), () =>
		frappe.set_route(link.route)
	).addClass("btn-primary");
}

function card_unavailable(frm, field) {
	field.$wrapper.html(
		`<div class="text-muted">${__(
			"The summary of this action could not be loaded. Its details are below."
		)}</div>`
	);
	const section = frm.fields_dict.details_section;
	if (section && section.collapse) section.collapse(false);
}

// Where the card shows the placeholder, as `data.rows[0].author`. Those are the values the
// sealed field holds and confirming will run.
function hidden_paths(frm) {
	let args;
	try {
		args = JSON.parse(frm.doc.arguments || "{}");
	} catch (e) {
		return [];
	}
	const found = [];
	const walk = (value, path) => {
		if (Array.isArray(value)) {
			value.forEach((item, i) => walk(item, `${path}[${i}]`));
		} else if (value && typeof value === "object") {
			Object.keys(value).forEach((key) => {
				const next = path ? `${path}.${key}` : key;
				if (value[key] === REDACTED) found.push(next);
				else walk(value[key], next);
			});
		}
	};
	walk(args, "");
	return found;
}

function show_hidden_values(frm) {
	frappe.call({
		method: "erpnext_enhancements.assistant_tools.gating_api.reveal_sealed",
		args: { name: frm.doc.name },
		callback: (r) => {
			const rows = (r.message || [])
				.map(
					(row) =>
						`<tr><td><code>${frappe.utils.escape_html(row.path)}</code></td>` +
						`<td><code>${frappe.utils.escape_html(
							typeof row.value === "string" ? row.value : JSON.stringify(row.value)
						)}</code></td></tr>`
				)
				.join("");
			frappe.msgprint({
				title: __("Hidden values"),
				message: rows
					? `<table class="table table-bordered"><tbody>${rows}</tbody></table>`
					: __("Nothing is hidden on this card."),
			});
		},
	});
}

frappe.ui.form.on("AI Pending Action", {
	refresh(frm) {
		render_card_view(frm);
		if (frm.is_new() || frm.doc.status !== "Pending") return;

		const me = frappe.session.user;
		const may_decide =
			me === frm.doc.requested_by || frappe.user_roles.includes("System Manager");
		if (!may_decide) return;

		// A Password field reaches the form as asterisks, so this only says that values were
		// sealed. reveal_sealed returns them to the two people allowed to decide.
		const sealed = Boolean(frm.doc.sealed_arguments);
		if (sealed) {
			frm.add_custom_button(__("Show Hidden Values"), () => show_hidden_values(frm), __("View"));
		}

		frm.add_custom_button(__("Confirm & Execute"), () => {
			const paths = sealed ? hidden_paths(frm) : [];
			const hidden = sealed
				? "<br><br>" +
				  __(
						"Hidden on this card because the names look like credentials: {0}. These values will be used exactly as the assistant proposed them. Use Show Hidden Values to check them first.",
						[paths.map((p) => `<code>${frappe.utils.escape_html(p)}</code>`).join(", ") || "?"]
				  )
				: "";
			// The card's one-line headline once it has loaded; the stored summary until then.
			const view = frm.__ee_card_view;
			const headline = (view && view.headline) || frm.doc.summary || frm.doc.tool_name;
			frappe.confirm(
				__("Execute this AI action now?<br><br><b>{0}</b> (risk: {1})", [
					frappe.utils.escape_html(headline),
					frm.doc.risk || "?",
				]) + hidden,
				() => {
					frappe.call({
						method: "erpnext_enhancements.assistant_tools.gating_api.confirm_action",
						args: { name: frm.doc.name },
						freeze: true,
						freeze_message: __("Executing..."),
						callback: () => {
							frappe.show_alert({ message: __("Executed."), indicator: "green" });
							frm.reload_doc();
						},
						error: () => frm.reload_doc(),
					});
				}
			);
		}).addClass("btn-primary");

		frm.add_custom_button(__("Cancel Action"), () => {
			frappe.call({
				method: "erpnext_enhancements.assistant_tools.gating_api.cancel_action",
				args: { name: frm.doc.name },
				freeze: true,
				callback: () => {
					frappe.show_alert({ message: __("Cancelled."), indicator: "orange" });
					frm.reload_doc();
				},
			});
		});
	},
});
