// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Three buttons: Test connection (reports each moving part, posts nothing), Set Service Account Key
// (a dialog, because a Password field is a one-line masked input that mangles a pasted JSON key), and
// Load tools (fills the tool table with every tool Claude can be given in Chat, keeping each existing
// row's On box; nothing is saved until the page is).

frappe.ui.form.on("Claude Chat Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test connection"), () => {
			frappe.call({
				method: "erpnext_enhancements.claude_chat.settings.test_connection",
				type: "POST",
				freeze: true,
				freeze_message: __("Checking…"),
				callback(r) {
					const rows = (r.message || [])
						.map(
							(row) =>
								`<tr><td>${row.ok ? "✓" : "✗"}</td><td>${frappe.utils.escape_html(
									row.check
								)}</td><td>${frappe.utils.escape_html(row.detail || "")}</td></tr>`
						)
						.join("");
					frappe.msgprint({
						title: __("Connection test"),
						message: `<table class="table table-bordered small"><tbody>${rows}</tbody></table>`,
						wide: true,
					});
				},
			});
		});
		frm.add_custom_button(__("Load tools"), () => {
			frappe.call({
				method: "erpnext_enhancements.claude_chat.settings.tool_catalog",
				type: "POST",
				freeze: true,
				callback(r) {
					const known = {};
					(frm.doc.tools || []).forEach((row) => {
						known[row.tool] = row;
					});
					let added = 0;
					(r.message || []).forEach((tool) => {
						const row = known[tool.tool] || frm.add_child("tools", { tool: tool.tool, enabled: 1 });
						if (!known[tool.tool]) added += 1;
						row.kind = tool.kind;
						row.description = tool.description;
					});
					frm.refresh_field("tools");
					frappe.show_alert({
						message: added
							? __("Added {0} tools. Untick any to take away, then save.", [added])
							: __("Every tool is already listed."),
						indicator: "blue",
					});
				},
			});
		});
		frm.add_custom_button(__("Set Service Account Key"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Service account key"),
				fields: [
					{
						fieldname: "key_json",
						fieldtype: "Code",
						label: __("Key file (JSON)"),
						description: __(
							"Only if Test connection says the keyless way is refused. Paste the whole file. It is stored encrypted and never shown again."
						),
					},
				],
				primary_action_label: __("Save key"),
				primary_action(values) {
					dialog.get_primary_btn().prop("disabled", true);
					frappe
						.call({
							method: "erpnext_enhancements.claude_chat.settings.set_service_account_key",
							type: "POST",
							args: { key_json: values.key_json },
						})
						.then((r) => {
							dialog.hide();
							frappe.show_alert({
								message: __("Saved the key for {0}.", [r.message.client_email]),
								indicator: "green",
							});
							frm.reload_doc();
						})
						.finally(() => dialog.get_primary_btn().prop("disabled", false));
				},
			});
			dialog.show();
		});
	},
});
