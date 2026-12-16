// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Email campaigns (v1.932.0): a Campaigns panel on the Contact, Lead and Account (Customer) forms.
// One line per campaign email the record was sent, from the Campaign Recipient log, instead of a
// Communication per email on the timeline. Only for those who can read that log (System Manager,
// Marketing Manager). "Opened" is an indicator, not a fact: mail filters and
// privacy features fetch images on delivery.
//
// frappe joins every app's doctype_js for a DocType into one script, so nothing here is top level.
(function () {
	const METHOD = "erpnext_enhancements.marketing.email_campaigns.recipients.history";
	const esc = (value) => frappe.utils.escape_html(String(value == null ? "" : value));
	const when = (value) => (value ? esc(frappe.datetime.str_to_user(value)) : "");

	// add_section returns the section's body, not the section, so removing that would leave an empty
	// card; the class finds the whole section. The dashboard's own reset removes it on each refresh too.
	function draw(frm, rows) {
		frm.dashboard.parent.find(".ee-campaigns").remove();
		if (!rows.length) {
			return;
		}
		const lines = rows
			.map((r) => {
				const notes = [];
				if (r.opened_on) {
					notes.push(__("opened (indicator) {0}", [when(r.opened_on)]));
				}
				if (r.unsubscribed_on) {
					notes.push(__("unsubscribed {0}", [when(r.unsubscribed_on)]));
				}
				return `<tr>
					<td><a href="${esc(frappe.utils.get_form_link("Newsletter", r.campaign))}">${esc(r.subject || r.campaign)}</a></td>
					<td>${esc(r.email)}</td>
					<td>${esc(__(r.status))} ${when(r.sent_on || r.queued_on)}</td>
					<td>${notes.join("; ")}</td>
				</tr>`;
			})
			.join("");
		const html = `<table class="table table-sm" style="margin:0"><thead><tr>
			<th>${esc(__("Campaign"))}</th><th>${esc(__("Email"))}</th><th>${esc(__("Status"))}</th><th></th>
		</tr></thead><tbody>${lines}</tbody></table>`;
		frm.dashboard.add_section(html, __("Campaigns"), "custom ee-campaigns");
	}

	function load(frm) {
		// The server answers no rows to anyone who cannot read the log; this spares them the call.
		if (frm.is_new() || !frappe.model.can_read("Campaign Recipient")) {
			return;
		}
		const name = frm.doc.name;
		frappe
			.call({ method: METHOD, type: "GET", args: { doctype: frm.doctype, name: name } })
			.then((r) => {
				// The form may have moved to another record while the answer was on its way.
				if (frm.doc.name === name) {
					draw(frm, (r && r.message && r.message.rows) || []);
				}
			});
	}

	// This one file is listed for all three DocTypes, so it can be evaluated up to three times; frappe
	// keeps every handler it is given for the page's life, so register them once.
	if (frappe.__ee_campaign_history_bound) {
		return;
	}
	frappe.__ee_campaign_history_bound = true;
	for (const doctype of ["Contact", "Lead", "Customer"]) {
		frappe.ui.form.on(doctype, { refresh: load });
	}
})();
