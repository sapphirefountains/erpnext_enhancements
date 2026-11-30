// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Web Order: the buttons a person needs when an order waits for them. Every action goes through
// web_store.api (POST, permission-checked) and only queues the order; the form reloads a few seconds
// later to show where it got to.

const WEB_STORE_API = "erpnext_enhancements.web_store.api.";

frappe.ui.form.on("Web Order", {
	refresh(frm) {
		const doc = frm.doc;
		const finished = ["Done", "Ignored"].includes(doc.status);
		frm.disable_save();

		// Retry works on everything but Done, so a person can take back an Ignore.
		if (doc.status !== "Done") {
			frm.add_custom_button(__("Retry"), () => call(frm, "process_now", {}, __("Queued again.")));
		}
		if (!finished && !doc.sales_order) {
			frm.add_custom_button(__("Use a Customer"), () => pick_customer(frm), __("Customer"));
			if (!doc.customer) {
				frm.add_custom_button(__("Create New Customer"), () => new_customer(frm), __("Customer"));
			}
			frm.add_custom_button(__("Ignore This Order"), () => ignore(frm));
		}

		const tones = {
			Done: "green",
			Ignored: "gray",
			"Needs Review": "orange",
			Error: "red",
			"Not Paid": "yellow",
		};
		frm.page.set_indicator(__(doc.status), tones[doc.status] || "blue");
		if (doc.status === "Needs Review" && doc.review_reason) {
			frm.set_intro(frappe.utils.escape_html(doc.review_reason).replace(/\n/g, "<br>"), "orange");
		} else if (doc.status === "Error" && doc.last_error) {
			frm.set_intro(frappe.utils.escape_html(doc.last_error), "red");
		}
	},
});

function call(frm, method, args, done_message) {
	return frappe.call({
		method: WEB_STORE_API + method,
		args: Object.assign({ web_order: frm.doc.name }, args),
		freeze: true,
		callback(r) {
			if (r.exc) return;
			frappe.show_alert({ message: done_message, indicator: "green" });
			setTimeout(() => frm.reload_doc(), 4000);
		},
	});
}

function pick_customer(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Record this order against a customer"),
		fields: [
			{
				fieldname: "customer",
				fieldtype: "Link",
				options: "Customer",
				label: __("Customer"),
				reqd: 1,
				description: __("The buyer typed: {0}", [
					frappe.utils.escape_html(
						[frm.doc.buyer_name, frm.doc.buyer_company, frm.doc.buyer_email].filter(Boolean).join(", ")
					),
				]),
			},
		],
		primary_action_label: __("Use This Customer"),
		primary_action(values) {
			dialog.hide();
			call(frm, "use_customer", { customer: values.customer }, __("Queued with {0}.", [values.customer]));
		},
	});
	dialog.show();
}

function new_customer(frm) {
	const fields = [];
	if (frm.doc.buyer_company) {
		fields.push({
			fieldname: "as_company",
			fieldtype: "Check",
			label: __("Make it the company {0}", [frappe.utils.escape_html(frm.doc.buyer_company)]),
			description: __("Unticked: a customer for the person, {0}.", [frappe.utils.escape_html(frm.doc.buyer_name || "")]),
		});
	}
	const dialog = new frappe.ui.Dialog({
		title: __("Create a new customer from this order"),
		fields: fields.length
			? fields
			: [{ fieldtype: "HTML", options: `<p>${__("A customer for {0}.", [frappe.utils.escape_html(frm.doc.buyer_name || "")])}</p>` }],
		primary_action_label: __("Create Customer"),
		primary_action(values) {
			dialog.hide();
			call(frm, "create_customer_from_order", { as_company: values.as_company ? 1 : 0 }, __("Customer created."));
		},
	});
	dialog.show();
}

function ignore(frm) {
	frappe.prompt(
		{ fieldname: "reason", fieldtype: "Small Text", label: __("Why"), reqd: 1 },
		(values) => call(frm, "ignore_order", { reason: values.reason }, __("Ignored.")),
		__("Ignore this order"),
		__("Ignore")
	);
}
