// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Email campaigns (v1.923.0) on the Newsletter form.
//
// Loaded after the newsletter app's own form script (hooks.doctype_js is appended to it), so this
// refresh runs second and can take that script's buttons away:
//
// * a line at the top says where the campaign stands: Draft, Approved, Sending, Sent or Stopped;
// * "Send a test to me" replaces "Send a test email": the server sends to the person pressing it
//   and nobody else, so there is no address to type;
// * "Approve" for a Marketing Manager (the server also refuses the author and the last editor);
// * "Start sending" replaces "Send now" once approved, and "Stop sending" shows while it sends.
//
// Every action is called with the document's name (dt, dn), never the form's copy: the server
// reads the saved campaign, so what is approved and sent is what was saved.
//
// frappe joins every app's doctype_js for a DocType into one script, so nothing here is top level.
(function () {
	const TONE = { Draft: "blue", Approved: "blue", Sending: "orange", Sent: "green", Stopped: "red" };
	const esc = (value) => frappe.utils.escape_html(String(value == null ? "" : value));

	function run(frm, method, args) {
		return frappe.call({
			method: "run_doc_method",
			args: { dt: frm.doctype, dn: frm.docname, method: method, args: JSON.stringify(args || {}) },
			freeze: true,
		});
	}

	function intro(frm, s) {
		const parts = [__("Campaign status: {0}.", [esc(__(s.status))])];
		if (s.status === "Draft") {
			parts.push(
				__("A Marketing Manager who did not write it, and did not make the latest change, approves it before it can be sent.")
			);
		} else if (s.status === "Approved") {
			parts.push(__("Approved by {0}. Start sending sends it at the pace set in Marketing Email Settings.", [esc(s.approved_by)]));
		} else if (s.status === "Sending") {
			parts.push(
				__("{0} sent and {1} refused by the mail server, of {2} recipients.", [esc(s.sent), esc(s.failed), esc(s.recipients)])
			);
		} else if (s.status === "Sent") {
			parts.push(__("{0} sent and {1} refused by the mail server.", [esc(s.sent), esc(s.failed)]));
		} else if (s.status === "Stopped") {
			parts.push(esc(s.stopped_reason));
		}
		if (!s.enabled && (s.status === "Approved" || s.status === "Sending")) {
			parts.push(__("Sending is turned off in Marketing Email Settings, so nothing is queued."));
		}
		frm.set_intro(parts.join(" "), TONE[s.status] || "blue");
	}

	function reload_after(frm, promise) {
		return promise.then(() => frm.reload_doc());
	}

	function send_test(frm) {
		frappe.confirm(
			__("Send this campaign, as saved, to your own address ({0})? Nobody else gets it.", [esc(frappe.session.user_email)]),
			() => run(frm, "send_test_email")
		);
	}

	function approve(frm) {
		frappe.confirm(
			__("Approve this campaign exactly as it is now: its subject, content, sender and Email Groups? Any later change takes the approval back."),
			() => reload_after(frm, run(frm, "approve_campaign", { modified: frm.doc.modified }))
		);
	}

	function start(frm) {
		frappe.confirm(
			__("Start sending this campaign to its Email Groups? It goes out at the pace set in Marketing Email Settings, and you can stop it at any time."),
			() => reload_after(frm, run(frm, "send_emails"))
		);
	}

	function stop(frm) {
		frappe.prompt(
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Why are you stopping it?"), reqd: 1 },
			(values) => reload_after(frm, run(frm, "stop_campaign", { reason: values.reason })),
			__("Stop sending"),
			__("Stop")
		);
	}

	frappe.ui.form.on("Newsletter", {
		refresh(frm) {
			if (frm.is_new()) {
				return;
			}
			frm.remove_custom_button(__("Send a test email"), __("Preview"));
			frm.remove_custom_button(__("Send now"), __("Send"));

			const status = frm.doc.custom_campaign_status || "Draft";
			const can_write = frappe.model.can_write("Newsletter");
			const clean = !frm.is_dirty();
			if (clean && can_write && !frm.doc.email_sent) {
				frm.add_custom_button(__("Send a test to me"), () => send_test(frm), __("Preview"));
				if (status === "Approved") {
					frm.add_custom_button(__("Start sending"), () => start(frm), __("Send"));
				}
			}
			if (clean && status === "Draft" && frappe.user.has_role("Marketing Manager")) {
				frm.add_custom_button(__("Approve"), () => approve(frm));
			}
			if (status === "Sending" && can_write) {
				frm.add_custom_button(__("Stop sending"), () => stop(frm));
			}
			frappe
				.call({
					method: "erpnext_enhancements.marketing.email_campaigns.newsletter.campaign_status",
					type: "GET",
					args: { name: frm.doc.name },
				})
				.then((r) => r && r.message && intro(frm, r.message));
		},
	});
})();
