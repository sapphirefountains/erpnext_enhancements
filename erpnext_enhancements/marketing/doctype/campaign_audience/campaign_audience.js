// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Campaign Audience (v1.932.0): "Check list" runs the recipe and the list check and says who it
// reaches; "Fill Email Group" also makes the audience's Email Group hold exactly that list. Both
// work on the saved audience, so save first.
(function () {
	const BASE = "erpnext_enhancements.marketing.email_campaigns.audiences.";
	const esc = (value) => frappe.utils.escape_html(String(value == null ? "" : value));

	function show(title, r) {
		const lines = (r.summary || []).map((line) => `<li>${esc(line)}</li>`).join("");
		const rows = (r.sample || [])
			.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.account)}</td><td>${esc(p.email)}</td></tr>`)
			.join("");
		const sample = rows
			? `<p class="text-muted small">${esc(__("The first {0}:", [(r.sample || []).length]))}</p>
				<table class="table table-sm"><thead><tr><th>${esc(__("Name"))}</th><th>${esc(__("Account"))}</th><th>${esc(__("Email"))}</th></tr></thead><tbody>${rows}</tbody></table>`
			: "";
		const filled =
			r.email_group != null
				? `<p>${esc(__("Email Group {0}: {1} added, {2} removed.", [r.email_group, r.added, r.removed]))}</p>`
				: "";
		frappe.msgprint({ title: title, message: `${filled}<ul>${lines}</ul>${sample}`, wide: true });
	}

	function run(frm, method, title) {
		frappe
			.call({ method: BASE + method, args: { name: frm.doc.name }, freeze: true, freeze_message: __("Checking the list...") })
			.then((r) => {
				if (r && r.message) {
					show(title, r.message);
					frm.reload_doc();
				}
			});
	}

	frappe.ui.form.on("Campaign Audience", {
		refresh(frm) {
			if (frm.is_new() || frm.is_dirty() || !frm.perm[0] || !frm.perm[0].write) {
				return;
			}
			frm.add_custom_button(__("Check list"), () => run(frm, "check", __("Who this audience reaches")));
			frm.add_custom_button(__("Fill Email Group"), () =>
				frappe.confirm(
					__("Make this audience's Email Group hold exactly the people it reaches today? Members it no longer reaches are removed from the group."),
					() => run(frm, "fill", __("Email Group filled"))
				)
			);
		},
	});
})();
