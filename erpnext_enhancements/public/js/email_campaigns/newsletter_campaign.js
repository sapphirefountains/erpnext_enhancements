// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Email campaigns (v1.931.0) on the Newsletter form.
//
// Loaded after the newsletter app's own form script (hooks.doctype_js is appended to it), so this
// refresh runs second and can take that script's buttons away:
//
// * a line at the top says where the campaign stands: Draft, Approved, Sending, Paused, Sent or Stopped,
//   and, from v1.932.0, who an approval covers and why the last one was taken back;
// * "Send a test to me" replaces "Send a test email": the server sends to the person pressing it
//   and nobody else, so there is no address to type;
// * "Approve" for a Marketing Manager (the server also refuses the author and the last editor), on a
//   Draft, and on a campaign Paused because its approval was taken back while it sent (v1.932.0);
// * "Start sending" replaces "Send now" once approved, "Resume sending" carries on a paused campaign
//   approved again, and "Stop sending" shows while it sends (under Send while it is paused);
// * "Schedule sending" is removed: a campaign starts only when someone presses Start sending;
// * the indicator and progress bar follow the campaign's own status. The newsletter app's poller
//   stopped only once sent + failed reached total_recipients, which a stopped campaign, or one that
//   finished short because people unsubscribed mid-send, never does: it polled every 5 seconds for as
//   long as the form was open. frm.events keeps the last handler registered for a name, and this
//   script loads after the app's, so these two replace it.
//
// Every action is called with the document's name (dt, dn), never the form's copy: the server
// reads the saved campaign, so what is approved and sent is what was saved.
//
// frappe joins every app's doctype_js for a DocType into one script, so nothing here is top level.
(function () {
	const TONE = { Draft: "blue", Approved: "blue", Sending: "orange", Paused: "yellow", Sent: "green", Stopped: "red" };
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
			if (s.reapproval_reason) {
				parts.push(__("Its last approval was taken back: {0}.", [esc(s.reapproval_reason)]));
			}
			parts.push(
				__("A Marketing Manager who did not write it, and did not make the latest change, approves it before it can be sent.")
			);
			if (s.would_send != null) {
				parts.push(
					__("An approval covers the {0} people it would go to now; anyone who joins its list later needs another.", [
						esc(s.would_send),
					])
				);
			}
			if ((s.audiences || []).length) {
				parts.push(
					__("Its Email Groups are filled by the audiences {0}, and their recipes as they stand now are part of the approval. Fill them before approving: Start sending fills them again, and anyone that adds takes the approval back.", [
						s.audiences.map(esc).join(", "),
					])
				);
			}
		} else if (s.status === "Paused") {
			parts.push(__("Paused, and its approval taken back: {0}.", [esc(s.reapproval_reason)]));
			parts.push(
				__("{0} sent and {1} refused by the mail server so far. Nobody else gets it until a Marketing Manager approves it again; that approval covers the {2} people still to get it, and Resume sending then carries on. Stop sending ends it.", [
					esc(s.sent),
					esc(s.failed),
					esc(s.would_send),
				])
			);
		} else if (s.status === "Approved") {
			parts.push(__("Approved by {0} for {1} people.", [esc(s.approved_by), esc(s.approved_for)]));
			parts.push(
				s.resume
					? __("Resume sending carries on at the pace set in Marketing Email Settings.")
					: __("Start sending fills its audiences again and sends it at the pace set in Marketing Email Settings; if the fill adds anyone, the approval is taken back for another.")
			);
		} else if (s.status === "Sending") {
			parts.push(
				__("{0} sent and {1} refused by the mail server, of {2} recipients.", [esc(s.sent), esc(s.failed), esc(s.recipients)])
			);
		} else if (s.status === "Sent") {
			parts.push(__("{0} sent and {1} refused by the mail server.", [esc(s.sent), esc(s.failed)]));
		} else if (s.status === "Stopped") {
			parts.push(esc(s.stopped_reason));
		}
		// v1.932.0: what the emails did. Opens are an indicator only: mail filters fetch images on delivery.
		if (s.sent && ["Sending", "Paused", "Sent", "Stopped"].includes(s.status)) {
			parts.push(
				__("{0} opened (an indicator, not a fact); {1} unsubscribed through it.", [esc(s.opened || 0), esc(s.unsubscribed || 0)])
			);
		}
		if (!s.enabled && (s.status === "Approved" || s.status === "Sending")) {
			parts.push(__("Sending is turned off in Marketing Email Settings, so nothing is queued."));
		}
		frm.set_intro(parts.join(" "), TONE[s.status] || "blue");
	}

	const STATUS_METHOD = "erpnext_enhancements.marketing.email_campaigns.newsletter.campaign_status";

	function load_status(frm) {
		return frappe
			.call({ method: STATUS_METHOD, type: "GET", args: { name: frm.doc.name } })
			.then((r) => r && r.message);
	}

	function show(frm, s) {
		intro(frm, s);
		frm.page.set_indicator(__(s.status), TONE[s.status] || "blue");
		if (s.status === "Sending" && s.recipients) {
			const done = (s.sent || 0) + (s.failed || 0);
			frm.dashboard.show_progress(
				__("Sending"),
				Math.min(100, (done * 100) / s.recipients),
				__("{0} of {1} done", [done, s.recipients])
			);
		} else {
			frm.dashboard.hide_progress();
		}
	}

	function stop_polling(frm) {
		if (frm.sending_status) {
			clearInterval(frm.sending_status);
		}
		frm.sending_status = null;
	}

	function poll(frm) {
		if (!frm.$wrapper.is(":visible") || frm.waiting_for_request) {
			return;
		}
		frm.waiting_for_request = true;
		// Two-argument then, not always(): it works whether frappe.call hands back a jQuery or a
		// native promise.
		load_status(frm).then(
			(s) => {
				frm.waiting_for_request = false;
				if (!s) {
					return;
				}
				show(frm, s);
				if (s.status !== "Sending") {
					stop_polling(frm);
					frm.reload_doc();
				}
			},
			() => {
				frm.waiting_for_request = false;
			}
		);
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
		// The fingerprint campaign_status gave when this view was drawn (refresh). The server refuses
		// the approval when the campaign, one of its audiences' recipes, its email or the people it
		// would go to have moved on since, and when there is none, so nothing that changed while this
		// form was open is ever approved unseen.
		const seen = { modified: frm.doc.modified, fingerprint: frm.campaign_fingerprint || null };
		frappe.confirm(
			__("Approve this campaign exactly as it is now, for the {0} people it would go to: its subject, content, sender, Email Groups, the recipes of the audiences that fill them and the email around it? Any later change, and anyone who joins its list, takes the approval back.", [
				esc(frm.campaign_would_send == null ? "" : frm.campaign_would_send),
			]),
			() => reload_after(frm, run(frm, "approve_campaign", seen))
		);
	}

	function start(frm) {
		frappe.confirm(
			__("Start sending this campaign to its Email Groups? It goes out at the pace set in Marketing Email Settings, and you can stop it at any time."),
			() => reload_after(frm, run(frm, "send_emails"))
		);
	}

	function resume(frm) {
		frappe.confirm(
			__("Carry on sending this campaign to the people its new approval covers? It goes out at the pace set in Marketing Email Settings, and you can stop it at any time."),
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
			// Campaigns are not scheduled: the server refuses the box (newsletter.py).
			frm.remove_custom_button(__("Schedule sending"), __("Send"));

			// Set again below from this refresh's own status, never carried over from an earlier view.
			frm.campaign_fingerprint = null;
			frm.campaign_would_send = null;
			const status = frm.doc.custom_campaign_status || "Draft";
			const can_write = frappe.model.can_write("Newsletter");
			const clean = !frm.is_dirty();
			// Started: Start sending has marked it, whatever has happened since (rules.started).
			const started = !!frm.doc.email_sent;
			if (clean && can_write && !started) {
				frm.add_custom_button(__("Send a test to me"), () => send_test(frm), __("Preview"));
				if (status === "Approved") {
					frm.add_custom_button(__("Start sending"), () => start(frm), __("Send"));
				}
			}
			if (clean && can_write && started && status === "Approved") {
				frm.add_custom_button(__("Resume sending"), () => resume(frm), __("Send"));
			}
			if (clean && (status === "Draft" || status === "Paused") && frappe.user.has_role("Marketing Manager")) {
				frm.add_custom_button(__("Approve"), () => approve(frm));
			}
			if (status === "Sending" && can_write) {
				frm.add_custom_button(__("Stop sending"), () => stop(frm));
			} else if (can_write && (status === "Paused" || (status === "Approved" && started))) {
				// Under Send: Approve is this state's one loose button.
				frm.add_custom_button(__("Stop sending"), () => stop(frm), __("Send"));
			}
			load_status(frm).then((s) => {
				if (s) {
					frm.campaign_fingerprint = s.fingerprint;
					frm.campaign_would_send = s.would_send;
					show(frm, s);
				}
			});
		},

		// Called by the newsletter app's refresh. The interval keeps the app's name, sending_status,
		// so the app's on_hide still clears it.
		update_sending_status(frm) {
			if ((frm.doc.custom_campaign_status || "Draft") !== "Sending") {
				stop_polling(frm);
				return;
			}
			if (!frm.sending_status) {
				frm.sending_status = setInterval(() => poll(frm), 15000);
			}
		},

		update_sending_progress() {
			// show() draws the progress from the campaign's own counts.
		},
	});
})();
