// The Quotes overview on a Project (v1.889.0): every quotation of the project's deal and estimates, which went out, to whom
// and which one the customer answered, in the Budget tab's "Quotations" section (collapsed while there
// are none). Read-only: it draws into an HTML field and never touches the record, so the form opens
// clean and ERPNext's Create menu keeps working. The rules are estimating/quotes_overview_math.py; the
// drawing is public/js/estimating/quotes_overview_view.js, in the bundle below.
//
// Top-level names are shared with the DocType's other form scripts (frappe joins them into one
// function), so the constant is prefixed.
const PROJECT_REQUIRED_QUOTES_LEVEL = 1;

frappe.ui.form.on("Project", {
	refresh(frm) {
		if (frm.is_new() || !frm.fields_dict.custom_quotes_html) return;
		frappe.require(["quotes_overview.bundle.js", "quotes_overview.bundle.css", "sf_kit.bundle.css"], () => {
			const qo = window.sf_quotes_overview;
			if (!qo || qo.version < PROJECT_REQUIRED_QUOTES_LEVEL) {
				// A tab open across a deploy: say so rather than leave the section blank.
				frm.fields_dict.custom_quotes_html.$wrapper.html(
					`<div class="text-muted small">${frappe.utils.escape_html(__("Reload this page to see the quotations."))}</div>`
				);
				frm.toggle_display("custom_quotes_section", true);
				return;
			}
			try {
				qo.mount(frm, "custom_quotes_html", "custom_quotes_section");
			} catch (e) {
				console.error("Quotations section:", e);
			}
		});
	},
});
