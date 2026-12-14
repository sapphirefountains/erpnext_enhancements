// Visit Review: every maintenance visit waiting for review, and the two decisions on it.
//
// A desk Page for Maintenance Reviewers (the Finance & Accounting Manager, the CEO, the operations manager, the project manager), Maintenance Supervisors and
// System Managers (v1.595.0, TASK-2026-02473). Two screens, each its own history entry, so Back
// and Forward move between them:
//
//   /desk/visit-review              the queue, oldest first, then the missed and unsent visits
//   /desk/visit-review/<visit>      one visit: every answer, Approve & Submit, Send back
//   /desk/visit-review/follow-ups   follow-ups and parts needed, Open to Invoiced (v1.600.0):
//                                   move each on, and make its Opportunity for sales in one click
//   /desk/visit-review/history      every visit already approved or sent back, newest decision
//                                   first, each with its review history (v1.849.0)
//
// Technicians (Maintenance User) open the page too since v1.849.0, for the history of their own
// visits only (the operations manager, 2026-11-30). The queue and the follow-ups stay the reviewers': a technician
// sent to either lands on the history instead, in place, so Back does not bounce. The server
// applies the same rule (api/maintenance_review._history_scope); the page only hides what
// would be refused.
//
// The answers are the review email's own context (review_digest.build_context), so the page
// and the email cannot disagree; each reading carries its value at the site's previous
// approved visit ("7.4 (was 7.9)", visit_compare.py). Both decisions go through the workflow
// as the reviewer (api/maintenance_review.py), so the self-approval rule holds: a reviewer who
// started a visit is told another reviewer approves it. A decision carries the version of the
// visit on screen, and one made on a visit changed since is refused with a reload.
//
// After a decision the page moves to the next visit waiting, replacing the decided visit's
// history entry (it has nothing left to decide). Styling uses Frappe CSS variables, so the
// light and dark themes both work.

frappe.pages["visit-review"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Visit Review"),
		single_column: true,
	});
	wrapper.visit_review = new VisitReview(page);
};

frappe.pages["visit-review"].on_page_show = function (wrapper) {
	if (wrapper.visit_review) {
		wrapper.visit_review.handle_route();
	}
};

const VR_API = "erpnext_enhancements.api.maintenance_review.";
// The follow-up list's place in the route. A visit is never named this: they are PRJ-…-V###
// (the random ten-character names from before v1.597.0 were renamed in v1.610.0, and an old
// one in a link is re-routed to the new name by show_visit).
const VR_FOLLOW_UPS = "follow-ups";
// The history's place in the route (v1.849.0), never a visit's name for the same reason.
const VR_HISTORY = "history";
const VR_HISTORY_PAGE = 50;
// Who sees the queue, the decisions and the follow-ups (api/maintenance_review.REVIEW_ROLES).
const VR_REVIEW_ROLES = ["Maintenance Reviewer", "Maintenance Supervisor", "System Manager"];
const vr_esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));

const VR_STYLE = `
.vr-wrap{max-width:900px;margin:0 auto;padding-bottom:96px;color:var(--text-color);}
.vr-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin:18px 0 8px;flex-wrap:wrap;}
.vr-head h4{margin:0;font-size:16px;font-weight:600;}
.vr-muted{color:var(--text-muted);font-size:13px;}
.vr-card{display:block;width:100%;text-align:left;background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:12px 14px;margin-bottom:8px;color:var(--text-color);cursor:pointer;}
.vr-card:hover,.vr-card:focus{border-color:var(--primary,#2490ef);outline:none;}
.vr-title{font-weight:600;font-size:15px;}
.vr-sub{font-size:13px;color:var(--text-muted);margin-top:2px;}
.vr-chips{margin-top:6px;display:flex;flex-wrap:wrap;gap:4px;}
.vr-chip{display:inline-block;font-size:12px;border-radius:10px;padding:1px 9px;background:var(--control-bg);color:var(--text-color);}
.vr-red{background:#fde8e8;color:#b91c1c;}
.vr-orange{background:#fef3e2;color:#b45309;}
.vr-green{background:#e7f7ed;color:#15803d;}
.vr-blue{background:#e0efff;color:#1d4ed8;}
.vr-empty{padding:14px;border:1px dashed var(--border-color);border-radius:10px;color:var(--text-muted);font-size:14px;}
.vr-missed{width:100%;border-collapse:collapse;font-size:13px;}
.vr-missed th,.vr-missed td{padding:6px 8px;border-bottom:1px solid var(--border-color);text-align:left;vertical-align:top;}
.vr-missed th{color:var(--text-muted);font-weight:500;}
.vr-nav{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:12px 0;flex-wrap:wrap;}
.vr-nav .btn{margin-right:4px;}
.vr-callout{border-left:4px solid #d97706;background:#fef3e2;color:#7c2d12;padding:10px 12px;border-radius:0 8px 8px 0;margin:8px 0;font-size:14px;}
.vr-state{border-left:4px solid var(--primary,#2490ef);background:var(--control-bg);padding:10px 12px;border-radius:0 8px 8px 0;margin:8px 0;font-size:14px;}
.vr-kv{width:100%;border-collapse:collapse;font-size:14px;margin:8px 0 4px;}
.vr-kv td{padding:5px 8px;border-bottom:1px solid var(--border-color);vertical-align:top;}
.vr-kv td:first-child{color:var(--text-muted);width:38%;}
.vr-block h5{margin:18px 0 6px;font-size:14px;font-weight:600;}
.vr-table{width:100%;border-collapse:collapse;font-size:14px;}
.vr-table th,.vr-table td{padding:6px 8px;border-bottom:1px solid var(--border-color);text-align:left;vertical-align:top;}
.vr-table th{color:var(--text-muted);font-weight:500;font-size:13px;}
.vr-scroll{overflow-x:auto;}
.vr-photos{margin-top:6px;font-size:13px;}
.vr-photos a{margin-right:12px;}
.vr-notes{white-space:pre-wrap;font-size:14px;background:var(--control-bg);padding:10px 12px;border-radius:8px;}
.vr-follow{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:12px 14px;margin-bottom:8px;}
.vr-follow-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:8px;}
.vr-follow-bar select{max-width:180px;}
.vr-bill-cell{display:flex;gap:6px;align-items:center;flex-wrap:wrap;}
.vr-bill-cell select{width:auto;max-width:240px;}
.vr-bill-cell input{width:70px;}
.vr-actions{position:sticky;bottom:0;background:var(--bg-color);border-top:1px solid var(--border-color);padding:10px 0;margin-top:16px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;z-index:2;}
.vr-hist-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 12px;}
.vr-hist-bar label{display:flex;align-items:center;gap:4px;margin:0;font-size:13px;color:var(--text-muted);font-weight:normal;}
.vr-hist-bar input,.vr-hist-bar select{width:auto;max-width:200px;}
.vr-hist-bar input[type=search]{min-width:160px;}
.vr-hist{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:12px 14px;margin-bottom:8px;}
.vr-tl{list-style:none;margin:8px 0 0;padding:0 0 0 14px;border-left:2px solid var(--border-color);}
.vr-tl li{margin:0 0 8px;font-size:14px;}
.vr-tl .vr-muted{font-size:12px;}
.vr-more{text-align:center;margin:12px 0;}
@media (max-width:640px){.vr-missed .vr-hide-sm{display:none;}.vr-kv td:first-child{width:45%;}.vr-hist-bar input,.vr-hist-bar select{max-width:100%;}}
`;

// Did the server send a message frappe shows in its dialog (not a corner alert)?
function vr_has_dialog_message(r) {
	try {
		return JSON.parse((r && r._server_messages) || "[]").some((m) => !JSON.parse(m).alert);
	} catch (e) {
		return false; // unreadable: move on rather than wait for a dialog that may not exist
	}
}

class VisitReview {
	constructor(page) {
		this.page = page;
		this.$body = $('<div class="vr-wrap"></div>').appendTo(page.body);
		$("<style>").text(VR_STYLE).appendTo(page.body);
		this.current = null; // the route rendered last: "" for the queue, else a visit name
		// The screen a visit was opened from, when that screen is the history entry behind it:
		// "queue" or "history". Its Back button is then the browser's Back.
		this.came_from = null;
		// Everyone else who opens the page is a technician, who sees their own history only.
		this.reviewer = !!frappe.user.has_role(VR_REVIEW_ROLES);
		page.set_secondary_action(__("Refresh"), () => this.handle_route());
		if (this.reviewer) {
			page.add_menu_item(__("Missed Maintenance Visits report"), () =>
				frappe.set_route("query-report", "Missed Maintenance Visits")
			);
			page.add_menu_item(__("Follow-ups and parts needed"), () => this.go(VR_FOLLOW_UPS));
		}
		page.add_menu_item(__("Review history"), () => this.go(VR_HISTORY));
		this.include_closed = false; // the follow-up list: also invoiced and canceled ones
		// The history's filters and how far down it was read. Kept on the page, so Back from a
		// visit returns to the same list, as deep as it was, with the same visits opened.
		this.history_filters = { from_date: "", to_date: "", outcome: "", reviewer: "", technician: "", site: "" };
		this.history_rows = [];
		this.history_data = null;
		this.history_open = new Set();
		this.history_seq = 0; // a newer request's answer wins over an older one's
	}

	// ------------------------------------------------------------------ routing

	// Every show reloads, Back from the form included: a queue or a visit kept from before
	// could show a decision another reviewer has since made.
	handle_route() {
		const route = frappe.get_route() || [];
		if (route[0] !== "visit-review") return;
		const name = route[1] ? String(route[1]) : "";
		// A technician has the history and their own visits; the queue and the follow-ups are the
		// reviewers'. Put right in place, so Back goes where it went before.
		if (!this.reviewer && (!name || name === VR_FOLLOW_UPS)) {
			this.go(VR_HISTORY, true);
			return;
		}
		this.current = name;
		if (name === VR_FOLLOW_UPS) {
			// Not the queue: a visit opened from here goes back to the queue by route, not Back.
			this.came_from = null;
			this.show_follow_ups();
		} else if (name === VR_HISTORY) {
			this.came_from = null;
			this.show_history();
		} else if (name) {
			this.show_visit(name);
		} else {
			this.came_from = null;
			this.show_queue();
		}
	}

	// A new history entry, or in place of this one when `replace` (after a decision).
	go(name, replace) {
		const route = name ? ["visit-review", name] : ["visit-review"];
		if (replace) frappe.route_flags.replace_route = true;
		frappe.set_route(route);
		// frappe clears the flag on a timer; left set, the next click would replace too.
		delete frappe.route_flags.replace_route;
	}

	back_to_list() {
		// Back when the list the visit was opened from is the entry behind this one, so
		// Back/Forward stay a clean pair. Otherwise to the queue (the history, for a technician).
		if (this.came_from) {
			window.history.back();
		} else {
			this.go(this.reviewer ? "" : VR_HISTORY);
		}
	}

	loading() {
		this.$body.html(`<div class="vr-empty">${__("Loading…")}</div>`);
	}

	// ------------------------------------------------------------------ the queue

	show_queue() {
		this.page.set_title(__("Visit Review"));
		this.loading();
		frappe
			.call({ method: VR_API + "get_review_queue" })
			.then((r) => {
				if (this.current !== "") return; // moved on while this was loading
				this.render_queue(r.message || {});
			})
			.catch(() => {
				this.$body.html(`<div class="vr-empty">${__("The review queue could not be loaded.")}</div>`);
			});
	}

	render_queue(data) {
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const waiting = data.waiting || [];
		let html = `<div class="vr-head"><span></span><span><a href="#" class="vr-to-history">${__(
			"Review history"
		)} →</a> · <a href="#" class="vr-to-follow-ups">${__("Follow-ups and parts needed")} →</a></span></div>`;
		html += `<div class="vr-head"><h4>${__("Waiting for review")} (${waiting.length})</h4>`;
		if (!data.can_review) {
			html += `<span class="vr-muted">${__("You can see the queue. Approving needs the Maintenance Reviewer role.")}</span>`;
		}
		html += "</div>";
		if (!waiting.length) {
			html += `<div class="vr-empty">${__("Nothing is waiting for review.")}</div>`;
		}
		waiting.forEach((row) => {
			const chips = [];
			const days = row.days_waiting || 0;
			const wait_cls = days >= 5 ? "vr-red" : days >= 2 ? "vr-orange" : "";
			chips.push(
				`<span class="vr-chip ${wait_cls}">${
					days ? __("Waiting {0} days", [days]) : __("Waiting since today")
				}</span>`
			);
			const pct = row.completion || 0;
			chips.push(
				`<span class="vr-chip ${pct >= 100 ? "vr-green" : "vr-orange"}">${__("{0}% filled in", [pct])}</span>`
			);
			if ((row.out_of_range || []).length) {
				chips.push(
					`<span class="vr-chip vr-red">${__("Out of range: {0}", [esc(row.out_of_range.join(", "))])}</span>`
				);
			}
			if ((row.unanswered || []).length) {
				chips.push(
					`<span class="vr-chip vr-orange">${__("Required, blank: {0}", [esc(row.unanswered.join(", "))])}</span>`
				);
			}
			if (row.follow_up_count) {
				chips.push(
					`<span class="vr-chip vr-blue">${
						row.follow_up_count === 1 ? __("1 follow-up") : __("{0} follow-ups", [row.follow_up_count])
					}</span>`
				);
			}
			if ((row.unexplained || []).length) {
				chips.push(
					`<span class="vr-chip vr-orange">${__("Not done, no reason: {0}", [esc(row.unexplained.join(", "))])}</span>`
				);
			}
			if (row.photo_count) {
				chips.push(`<span class="vr-chip">${__("{0} photos", [row.photo_count])}</span>`);
			}
			if (row.first_visit) {
				chips.push(`<span class="vr-chip vr-blue">${__("First recorded visit")}</span>`);
			}
			const who = [row.technician_name, row.crew].filter(Boolean).join(", ");
			html += `
				<button type="button" class="vr-card" data-visit="${esc(row.name)}">
					<div class="vr-title">${esc(row.site)}${row.visit_label ? " · " + esc(row.visit_label) : ""}</div>
					<div class="vr-sub">${esc(row.visit_date)}${who ? " · " + esc(who) : ""} · ${esc(row.name)}</div>
					<div class="vr-chips">${chips.join("")}</div>
				</button>`;
		});

		html += this.missed_html(data, esc);
		this.$body.html(html);
		this.$body.find("[data-visit]").on("click", (e) => {
			this.came_from = "queue";
			this.go($(e.currentTarget).attr("data-visit"));
		});
		this.$body.find(".vr-to-follow-ups").on("click", (e) => {
			e.preventDefault();
			this.go(VR_FOLLOW_UPS);
		});
		this.$body.find(".vr-to-history").on("click", (e) => {
			e.preventDefault();
			this.go(VR_HISTORY);
		});
	}

	// ------------------------------------------------------------------ follow-ups (v1.600.0)

	// The Finance & Accounting Manager, 2026-10-12: "I can get it over to the account executive and follow it through until the new part is
	// installed and invoiced." Each follow-up a technician raised, from the visit's approval on.
	show_follow_ups() {
		this.page.set_title(__("Follow-ups and parts needed"));
		this.loading();
		frappe
			.call({ method: VR_API + "get_follow_ups", args: { include_closed: this.include_closed ? 1 : 0 } })
			.then((r) => {
				if (this.current !== VR_FOLLOW_UPS) return; // moved on while this was loading
				this.render_follow_ups(r.message || {});
			})
			.catch(() => {
				this.$body.html(`<div class="vr-empty">${__("The follow-ups could not be loaded.")}</div>`);
			});
	}

	render_follow_ups(data) {
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const rows = data.follow_ups || [];
		const statuses = data.statuses || [];
		let html = `<div class="vr-head"><h4>${
			this.include_closed ? __("All follow-ups") : __("Open follow-ups")
		} (${rows.length})</h4><label class="vr-muted"><input type="checkbox" class="vr-closed" ${
			this.include_closed ? "checked" : ""
		}> ${__("Show invoiced and canceled")}</label></div>`;
		if (!rows.length) {
			html += `<div class="vr-empty">${__(
				"No follow-ups. A technician adds them at wrap-up in the Visit Wizard; each is listed here once its visit is approved."
			)}</div>`;
		}
		rows.forEach((row) => {
			const part = row.item ? (row.qty ? `${row.item} × ${row.qty}` : row.item) : "";
			const where = [row.site, row.feature, part].filter(Boolean).join(" · ");
			const raised = [
				row.raised_by_name ? __("Raised by {0}", [row.raised_by_name]) : "",
				row.raised_on ? frappe.datetime.str_to_user(row.raised_on) : "",
				row.told ? __("told {0}", [row.told]) : "",
			]
				.filter(Boolean)
				.join(", ");
			// Only a file on this site: the photo is a URL a phone sent.
			const photo = /^\/(private\/)?files\//.test(row.photo || "")
				? `<a href="${encodeURI(row.photo)}" target="_blank" rel="noopener noreferrer">${__("Photo")}</a>`
				: "";
			const options = statuses
				.map((status) => `<option value="${esc(status)}" ${status === row.status ? "selected" : ""}>${esc(__(status))}</option>`)
				.join("");
			const opportunity = row.opportunity
				? `<a href="/desk/opportunity/${encodeURIComponent(row.opportunity)}">${__("Opportunity {0}", [esc(row.opportunity)])}</a>`
				: data.can_make_opportunity
					? `<button type="button" class="btn btn-xs btn-default vr-opportunity">${__("Create Opportunity")}</button>`
					: "";
			html += `
				<div class="vr-follow" data-follow-up="${esc(row.name)}">
					<div class="vr-title">${esc(row.description)}</div>
					<div class="vr-sub">${esc(where)}</div>
					<div class="vr-sub">${esc(raised)}</div>
					<div class="vr-follow-bar">
						<select class="form-control input-xs vr-status">${options}</select>
						${opportunity}
						${row.visit ? `<a href="#" class="vr-follow-visit" data-visit-link="${esc(row.visit)}">${__("The visit")}</a>` : ""}
						${photo}
						<a href="/desk/maintenance-follow-up/${encodeURIComponent(row.name)}">${__("Open")}</a>
					</div>
				</div>`;
		});
		this.$body.html(html);
		const by_name = Object.fromEntries(rows.map((row) => [row.name, row]));
		const row_of = (e) => by_name[$(e.currentTarget).closest("[data-follow-up]").attr("data-follow-up")];
		this.$body.find(".vr-closed").on("change", (e) => {
			this.include_closed = !!e.currentTarget.checked;
			this.show_follow_ups();
		});
		this.$body.find(".vr-status").on("change", (e) => this.set_follow_up_status(row_of(e), e.currentTarget.value));
		this.$body.find(".vr-opportunity").on("click", (e) => this.make_opportunity(row_of(e)));
		this.$body.find(".vr-follow-visit").on("click", (e) => {
			e.preventDefault();
			this.go($(e.currentTarget).attr("data-visit-link"));
		});
	}

	set_follow_up_status(row, status) {
		if (!row) return;
		frappe
			.call({
				method: VR_API + "set_follow_up_status",
				args: { name: row.name, status, modified: row.modified },
			})
			.then((r) => {
				const result = r.message || {};
				row.status = result.status;
				row.modified = result.modified;
				frappe.show_alert({ message: __("{0} is now {1}.", [row.title || row.name, __(row.status)]), indicator: "green" });
			})
			// Refused (changed since, no permission): frappe has said why; show it as it is now.
			.catch(() => this.show_follow_ups());
	}

	make_opportunity(row) {
		if (!row) return;
		frappe
			.call({
				method: VR_API + "make_follow_up_opportunity",
				args: { name: row.name },
				freeze: true,
				freeze_message: __("Making the Opportunity…"),
			})
			.then((r) => {
				const result = r.message || {};
				frappe.show_alert(
					{
						message: __("Opportunity {0} made for {1}.", [
							`<a href="${encodeURI(result.url || "")}">${frappe.utils.escape_html(result.opportunity || "")}</a>`,
							frappe.utils.escape_html(row.site || ""),
						]),
						indicator: "green",
					},
					8
				);
				this.show_follow_ups();
			})
			.catch(() => this.show_follow_ups());
	}

	// ------------------------------------------------------------------ history (v1.849.0)

	// The operations manager, 2026-11-30: "have the Visit Review have a history view to see previous entries and
	// approvals and what not". Every visit already approved or sent back, newest decision first,
	// 50 at a time. The filters pick decisions (approved or sent back, by whom, when), plus the
	// technician and the site. The filter bar is drawn once per visit to this screen and only
	// the list under it is redrawn, so typing in the site box never loses its place; changing a
	// filter is not a history entry, like the follow-ups' checkbox.
	show_history() {
		this.page.set_title(__("Review history"));
		this.render_history_bar();
		this.load_history(false);
	}

	render_history_bar() {
		const f = this.history_filters;
		const outcomes = [
			["", __("Any outcome")],
			["approved", __("Approved")],
			["sent_back", __("Sent back")],
		];
		let html = "";
		if (this.reviewer) {
			html += `<div class="vr-head"><span></span><a href="#" class="vr-to-queue">${__("Waiting for review")} →</a></div>`;
		}
		html += `<div class="vr-hist-bar">
			<label>${__("Decided from")} <input type="date" class="form-control input-xs" data-filter="from_date" value="${vr_esc(f.from_date)}"></label>
			<label>${__("to")} <input type="date" class="form-control input-xs" data-filter="to_date" value="${vr_esc(f.to_date)}"></label>
			<select class="form-control input-xs" data-filter="outcome" aria-label="${__("Outcome")}">${outcomes
				.map(([value, text]) => `<option value="${value}"${value === f.outcome ? " selected" : ""}>${vr_esc(text)}</option>`)
				.join("")}</select>
			<select class="form-control input-xs" data-filter="reviewer" aria-label="${__("Reviewer")}"></select>
			${
				this.reviewer
					? `<select class="form-control input-xs" data-filter="technician" aria-label="${__("Technician")}"></select>`
					: ""
			}
			<input type="search" class="form-control input-xs" data-filter="site" placeholder="${__("Site or account")}" aria-label="${__(
				"Site or account"
			)}" value="${vr_esc(f.site)}">
			<a href="#" class="vr-hist-clear">${__("Clear")}</a>
		</div>
		<div class="vr-hist-list"><div class="vr-empty">${__("Loading…")}</div></div>`;
		this.$body.html(html);
		this.fill_history_options();

		const changed = () => {
			this.history_rows = []; // a new list starts at the top
			this.history_open.clear();
			this.load_history(false);
		};
		this.$body.find(".vr-to-queue").on("click", (e) => {
			e.preventDefault();
			this.go("");
		});
		this.$body.find("select[data-filter], input[type=date][data-filter]").on("change", (e) => {
			const $el = $(e.currentTarget);
			this.history_filters[$el.attr("data-filter")] = $el.val() || "";
			changed();
		});
		this.$body.find("input[type=search][data-filter]").on("input", (e) => {
			const value = $(e.currentTarget).val() || "";
			clearTimeout(this.site_timer);
			this.site_timer = setTimeout(() => {
				if (value === this.history_filters.site) return;
				this.history_filters.site = value;
				changed();
			}, 350);
		});
		this.$body.find(".vr-hist-clear").on("click", (e) => {
			e.preventDefault();
			clearTimeout(this.site_timer);
			Object.keys(this.history_filters).forEach((key) => (this.history_filters[key] = ""));
			this.history_rows = [];
			this.history_open.clear();
			this.show_history();
		});
	}

	// The reviewers and technicians to choose from, by name, from the last answer. A choice
	// already made stays offered even when the list no longer holds it.
	fill_history_options() {
		const options = (this.history_data && this.history_data.options) || {};
		const fill = (field, rows, any) => {
			const $select = this.$body.find(`select[data-filter="${field}"]`);
			if (!$select.length) return;
			const current = this.history_filters[field] || "";
			const list = (rows || []).slice();
			if (current && !list.some((row) => row.value === current)) list.push({ value: current, label: current });
			$select.html(
				[`<option value="">${vr_esc(any)}</option>`]
					.concat(
						list.map(
							(row) =>
								`<option value="${vr_esc(row.value)}"${row.value === current ? " selected" : ""}>${vr_esc(
									row.label
								)}</option>`
						)
					)
					.join("")
			);
		};
		fill("reviewer", options.reviewers, __("Any reviewer"));
		fill("technician", options.technicians, __("Any technician"));
	}

	// `more`: the next page, under the rows already drawn. Otherwise from the top, as deep as the
	// list was read before, so Back from a visit returns to the same place.
	load_history(more) {
		const seq = ++this.history_seq;
		const start = more ? this.history_rows.length : 0;
		const page_length = more ? VR_HISTORY_PAGE : Math.max(VR_HISTORY_PAGE, this.history_rows.length);
		const $list = this.$body.find(".vr-hist-list");
		if (!more) $list.html(`<div class="vr-empty">${__("Loading…")}</div>`);
		frappe
			.call({
				method: VR_API + "get_review_history",
				args: Object.assign({}, this.history_filters, { start, page_length }),
			})
			.then((r) => {
				if (seq !== this.history_seq || this.current !== VR_HISTORY) return; // superseded
				const data = r.message || {};
				this.history_data = data;
				if (more) {
					// Pages are by position: a decision made since the last page pushes one row
					// down into this one. Never show a visit twice.
					const seen = new Set(this.history_rows.map((row) => row.name));
					this.history_rows = this.history_rows.concat((data.rows || []).filter((row) => !seen.has(row.name)));
				} else {
					this.history_rows = data.rows || [];
				}
				this.fill_history_options();
				this.render_history_list();
			})
			.catch(() => {
				if (seq !== this.history_seq || this.current !== VR_HISTORY) return;
				this.$body
					.find(".vr-hist-list")
					.html(`<div class="vr-empty">${__("The review history could not be loaded.")}</div>`);
			});
	}

	render_history_list() {
		const data = this.history_data || {};
		const rows = this.history_rows;
		const filtered = Object.values(this.history_filters).some(Boolean);
		let html = `<div class="vr-head"><h4>${__("Reviewed visits")} (${cint(data.total)})</h4>${
			data.scope === "own" ? `<span class="vr-muted">${__("Your visits only.")}</span>` : ""
		}</div>`;
		if (data.truncated) {
			html += `<div class="vr-callout">${__(
				"Only the newest decisions were read. Pick a date range to reach further back."
			)}</div>`;
		}
		if (!rows.length) {
			html += `<div class="vr-empty">${
				filtered
					? __("No visit matches these filters.")
					: data.scope === "own"
						? __("None of your visits has been approved or sent back yet.")
						: __("No visit has been approved or sent back yet.")
			}</div>`;
		}
		rows.forEach((row) => (html += this.history_card_html(row)));
		if (data.more) {
			html += `<div class="vr-more"><button type="button" class="btn btn-default btn-sm vr-hist-more">${__(
				"Load more"
			)}</button></div>`;
		}
		const $list = this.$body.find(".vr-hist-list").html(html);
		$list.find(".vr-hist-more").on("click", (e) => {
			$(e.currentTarget).prop("disabled", true);
			this.load_history(true);
		});
		$list.find(".vr-hist-toggle").on("click", (e) => {
			const $card = $(e.currentTarget).closest("[data-hist]");
			const name = $card.attr("data-hist");
			const open = !this.history_open.has(name);
			if (open) this.history_open.add(name);
			else this.history_open.delete(name);
			$card.find(".vr-hist-events").prop("hidden", !open);
			$(e.currentTarget).attr("aria-expanded", open ? "true" : "false");
		});
		// A link, so it opens in a new tab too; a plain click stays in the page, with this list as
		// the entry behind the visit.
		$list.find(".vr-hist-open").on("click", (e) => {
			if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) return;
			e.preventDefault();
			this.came_from = "history";
			this.go($(e.currentTarget).closest("[data-hist]").attr("data-hist"));
		});
	}

	history_card_html(row) {
		const day = (at) => (at ? frappe.datetime.str_to_user(String(at).slice(0, 10)) : "");
		const decision = row.decision || {};
		const chips = [];
		if (decision.kind === "approved") {
			chips.push(
				`<span class="vr-chip vr-green">${vr_esc(
					__("Approved by {0}, {1}", [decision.by_name || __("someone"), day(decision.at)])
				)}</span>`
			);
		} else if (decision.kind === "sent_back") {
			chips.push(
				`<span class="vr-chip vr-orange">${vr_esc(
					__("Sent back by {0}, {1}", [decision.by_name || __("someone"), day(decision.at)])
				)}</span>`
			);
		}
		if (row.state === "waiting") {
			chips.push(`<span class="vr-chip vr-blue">${__("Waiting for review again")}</span>`);
		} else if (row.state === "draft") {
			chips.push(`<span class="vr-chip vr-orange">${__("Back with the technician")}</span>`);
		} else if (row.state === "canceled") {
			chips.push(`<span class="vr-chip vr-red">${__("Canceled")}</span>`);
		}
		if (row.days_in_review != null) {
			const days = cint(row.days_in_review);
			chips.push(
				`<span class="vr-chip">${
					days === 0
						? __("Decided the day it was sent")
						: days === 1
							? __("1 day in review")
							: __("{0} days in review", [days])
				}</span>`
			);
		}
		if (row.send_backs) {
			chips.push(
				`<span class="vr-chip vr-orange">${
					row.send_backs === 1 ? __("Sent back once") : __("Sent back {0} times", [row.send_backs])
				}</span>`
			);
		}
		if (row.out_of_range) {
			chips.push(`<span class="vr-chip vr-red">${__("Readings out of range")}</span>`);
		}
		const sign_off = {
			on_site: ["vr-green", __("Client signed on site")],
			by_email: ["vr-green", __("Client signed by email")],
			signed: ["vr-green", __("Client signed")],
			emailed: ["vr-blue", __("Sign-off emailed, not signed")],
		}[row.client_sign_off] || ["", __("Client did not sign")];
		chips.push(`<span class="vr-chip ${sign_off[0]}">${sign_off[1]}</span>`);

		const who = [row.technician_name].concat(row.crew || []).filter(Boolean).join(", ");
		const open = this.history_open.has(row.name);
		const count = (row.events || []).length;
		const invoice = row.sales_invoice
			? `<a href="/desk/sales-invoice/${encodeURIComponent(row.sales_invoice)}">${__("Invoice {0}", [
					vr_esc(row.sales_invoice),
				])}</a>`
			: "";
		return `
			<div class="vr-hist" data-hist="${vr_esc(row.name)}">
				<div class="vr-title">${vr_esc(row.site)}${row.visit_label ? " · " + vr_esc(row.visit_label) : ""}</div>
				<div class="vr-sub">${vr_esc(row.visit_date ? frappe.datetime.str_to_user(row.visit_date) : "")}${
					who ? " · " + vr_esc(who) : ""
				} · ${vr_esc(row.name)}</div>
				<div class="vr-chips">${chips.join("")}</div>
				<div class="vr-follow-bar">
					<button type="button" class="btn btn-xs btn-default vr-hist-toggle" aria-expanded="${open ? "true" : "false"}">${__(
						"Review history ({0})",
						[count]
					)}</button>
					<a href="/desk/visit-review/${encodeURIComponent(row.name)}" class="vr-hist-open">${__("Open the visit")}</a>
					${invoice}
				</div>
				<div class="vr-hist-events"${open ? "" : " hidden"}>${this.timeline_html(row.events)}</div>
			</div>`;
	}

	// One visit's events, oldest first (sapphire_maintenance/review_history.timeline). Every
	// value is escaped here: a note is what a reviewer typed.
	timeline_html(events) {
		if (!(events || []).length) {
			return `<div class="vr-muted">${__("Nothing recorded for this visit yet.")}</div>`;
		}
		const items = events.map((event) => {
			const when = event.at ? frappe.datetime.str_to_user(event.at) : "";
			return `<li><div>${this.event_html(event)}</div><div class="vr-muted">${vr_esc(when)}</div></li>`;
		});
		return `<ol class="vr-tl">${items.join("")}</ol>`;
	}

	event_html(event) {
		const who = vr_esc(event.by_name || __("Someone"));
		const quoted = (text) => `“${vr_esc(text)}”`;
		switch (event.kind) {
			case "submitted":
				return event.again ? __("{0} sent it for review again", [who]) : __("{0} sent it for review", [who]);
			case "approved":
				return __("{0} approved and submitted it", [who]);
			case "sent_back":
				return event.note
					? __("{0} sent it back: {1}", [who, quoted(event.note)])
					: __("{0} sent it back", [who]);
			case "note":
				return __("{0} wrote: {1}", [who, quoted(event.note)]);
			case "chemicals":
				return __("{0} billed the chemicals as: {1}", [who, vr_esc(event.text)]);
			// Apply to all fountains (v1.917.0): answers copied from one water feature to the others.
			case "copied":
				return __("{0} used Apply to all fountains: {1}", [who, vr_esc(event.text)]);
			case "technician_signed":
				return __("{0} signed the visit", [who]);
			case "client_signed": {
				const name = event.by_name ? " (" + vr_esc(event.by_name) + ")" : "";
				return event.method === "By email"
					? __("The client signed by email{0}", [name])
					: __("The client signed on site{0}", [name]);
			}
			case "sign_off_sent":
				return __("{0} emailed the client a sign-off link ({1})", [who, vr_esc(__(event.status || "Sent"))]);
			default:
				return vr_esc(event.kind);
		}
	}

	missed_html(data, esc) {
		const missed = data.missed || [];
		const report = `<a href="/desk/query-report/Missed%20Maintenance%20Visits">${__("Open the report")}</a>`;
		let html = `<div class="vr-head"><h4>${__("Missed and not sent")} (${missed.length})</h4><span class="vr-muted">${report}</span></div>`;
		if (data.missed_failed) {
			return html + `<div class="vr-empty">${__("The missed visits could not be listed. The error is in the Error Log.")}</div>`;
		}
		if (!missed.length) {
			return html + `<div class="vr-empty">${__("No visit is missed or waiting to be sent.")}</div>`;
		}
		const colours = { "Not drafted": "vr-red", "Not started": "vr-orange", "Started, not sent": "vr-blue" };
		html += `<div class="vr-scroll"><table class="vr-missed"><thead><tr>
			<th>${__("Kind")}</th><th>${__("Site")}</th><th class="vr-hide-sm">${__("Water feature")}</th>
			<th>${__("Due")}</th><th>${__("Late")}</th><th class="vr-hide-sm">${__("Technician")}</th><th></th>
		</tr></thead><tbody>`;
		missed.forEach((row) => {
			const what = [row.fountain, row.visit_label].filter(Boolean).join(" · ");
			const link = row.record
				? `<a href="/desk/visit-wizard/${encodeURIComponent(row.record)}">${__("Visit Wizard")}</a>`
				: row.contract
				? `<a href="/desk/sapphire-maintenance-contract/${encodeURIComponent(row.contract)}">${__("Contract")}</a>`
				: "";
			html += `<tr>
				<td><span class="vr-chip ${colours[row.kind] || ""}">${esc(row.kind)}</span></td>
				<td>${esc(row.site)}</td>
				<td class="vr-hide-sm">${esc(what)}</td>
				<td>${esc(frappe.datetime.str_to_user(row.due_date))}</td>
				<td>${__("{0} d", [row.days_late])}</td>
				<td class="vr-hide-sm">${esc(row.technician_name)}</td>
				<td>${link}</td>
			</tr>`;
		});
		return html + "</tbody></table></div>";
	}

	// ------------------------------------------------------------------ one visit

	show_visit(name) {
		this.page.set_title(__("Visit Review"));
		this.loading();
		frappe
			.call({ method: VR_API + "get_review_visit", args: { record: name } })
			.then((r) => {
				if (this.current !== name) return;
				// An old name (a review email sent before v1.610.0 renamed the visit): the server
				// found it by legacy_name. This entry is put right in place, not stacked, so Back
				// still goes where it went.
				const current = (r.message || {}).name;
				if (current && current !== name) {
					this.go(current, true);
					return;
				}
				this.visit = r.message;
				this.render_visit(r.message);
			})
			.catch(() => {
				this.$body.html(`<div class="vr-empty">${__("This visit could not be loaded.")}</div>`);
			});
	}

	render_visit(data) {
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const ctx = data.context || {};
		this.page.set_title(ctx.site || __("Visit Review"));

		const back =
			this.came_from === "history" || (!this.came_from && !this.reviewer)
				? __("Back to the history")
				: __("Back to the queue");
		let html = `<div class="vr-nav"><div>
			<button type="button" class="btn btn-default btn-sm" data-act="back">${back}</button>
			${data.previous ? `<button type="button" class="btn btn-default btn-sm" data-act="previous">${__("Previous")}</button>` : ""}
			${data.next ? `<button type="button" class="btn btn-default btn-sm" data-act="next">${__("Next waiting")}</button>` : ""}
			</div>
			<span class="vr-muted">${
				data.position ? __("{0} of {1} waiting", [data.position, data.total]) : esc(data.name)
			}</span></div>`;

		html += `<div class="vr-title" style="font-size:18px">${esc(ctx.site)}</div>
			<div class="vr-sub">${esc(ctx.visit_date)} · ${esc(ctx.technician_name)} · ${esc(data.name)}</div>`;

		if (!data.waiting) {
			html += `<div class="vr-state">${__("This visit is not waiting for review. It is {0}.", [
				esc(data.state || __("a draft")),
			])}</div>`;
		}
		(ctx.warnings || []).forEach((w) => {
			html += `<div class="vr-callout">${esc(w)}</div>`;
		});

		html += '<table class="vr-kv">';
		(ctx.summary || []).forEach((pair) => {
			html += `<tr><td>${esc(pair[0])}</td><td>${esc(pair[1] == null ? "" : pair[1])}</td></tr>`;
		});
		html += "</table>";
		html += this.weekday_html(data.weekday);

		(ctx.blocks || []).forEach((block) => {
			html += `<div class="vr-block"><h5>${esc(block.heading)}</h5>`;
			if ((block.rows || []).length) {
				html += '<div class="vr-scroll"><table class="vr-table"><thead><tr>';
				(block.headers || []).forEach((h) => (html += `<th>${esc(h)}</th>`));
				html += "</tr></thead><tbody>";
				block.rows.forEach((cells) => {
					html += "<tr>" + cells.map((c) => `<td>${esc(c)}</td>`).join("") + "</tr>";
				});
				html += "</tbody></table></div>";
			} else {
				html += `<div class="vr-muted">${esc(block.empty || "")}</div>`;
			}
			if ((block.photos || []).length) {
				html +=
					'<div class="vr-photos">' +
					block.photos
						.map((p) => `<a href="${esc(p[0])}" target="_blank" rel="noopener noreferrer">${esc(p[1])}</a>`)
						.join("") +
					"</div>";
			}
			html += "</div>";
		});

		if (ctx.notes) {
			html += `<div class="vr-block"><h5>${esc(ctx.notes_heading)}</h5><div class="vr-notes">${esc(ctx.notes)}</div></div>`;
		}
		if (ctx.fountain_photo) {
			html += `<div class="vr-photos"><a href="${esc(ctx.fountain_photo[0])}" target="_blank" rel="noopener noreferrer">${esc(
				ctx.fountain_photo[1]
			)}</a></div>`;
		}

		html += this.chemicals_html(data);
		// Who sent it for review, approved it or sent it back, and when (v1.849.0). Left out when
		// it could not be built (null); an empty list says so.
		if (Array.isArray(data.history)) {
			html += `<div class="vr-block"><h5>${__("Review history")}</h5>${this.timeline_html(data.history)}</div>`;
		}

		html += '<div class="vr-actions">';
		if (data.can_approve) {
			html += `<button type="button" class="btn btn-primary btn-sm" data-act="approve">${__("Approve & Submit")}</button>`;
		}
		if (data.can_send_back) {
			html += `<button type="button" class="btn btn-default btn-sm" data-act="send_back">${__("Send back…")}</button>`;
		}
		if (data.approve_blocked) {
			html += `<span class="vr-muted">${esc(data.approve_blocked)}</span>`;
		}
		if (ctx.url) {
			html += `<a class="btn btn-link btn-sm" href="${esc(ctx.url)}">${__("Open the form")}</a>`;
		}
		html += "</div>";

		this.$body.html(html);
		this.$body.find("[data-act]").on("click", (e) => this.act($(e.currentTarget).attr("data-act")));
		// Whole container asks how many; the other two do not.
		this.$body.find(".vr-bill").on("change", (e) => {
			const $select = $(e.currentTarget);
			$select.siblings(".vr-containers").toggle($select.val() === "Whole Container");
		});
	}

	// "Day-specific lines" (v1.678.0): which lines this visit carries because of its weekday
	// (a template line's On Days), against the day it was done, else scheduled. A visit done a
	// day late was built for its scheduled day, so its due lines can be missing and another
	// day's be there: both are said, for the reviewer to send back or accept.
	weekday_html(weekday) {
		if (!weekday) return "";
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const list = (lines) =>
			lines.map((line) => `${esc(line.label)} <span class="vr-muted">(${esc(line.days)})</span>`).join("<br>");
		let html = `<div class="vr-block"><h5>${esc(__("Day-specific lines ({0})", [weekday.day]))}</h5>`;
		html += (weekday.on_visit || []).length
			? `<div>${list(weekday.on_visit)}</div>`
			: `<div class="vr-muted">${esc(__("No day-specific lines are due on {0}.", [weekday.day]))}</div>`;
		if ((weekday.missing || []).length) {
			html += `<div class="vr-callout">${esc(__("Due on {0} but not on this visit:", [weekday.day]))}<br>${list(
				weekday.missing
			)}</div>`;
		}
		if ((weekday.other_days || []).length) {
			html += `<div class="vr-callout">${esc(
				__("On this visit but set for other days, so the checklist was built for another day:")
			)}<br>${list(weekday.other_days)}</div>`;
		}
		return html + "</div>";
	}

	// "Chemicals to bill" (v1.628.0): per dose, whole container or not at all is situational
	// (the operations manager, 2026-10-13), so the reviewer chooses for each chemical, starting from the item's
	// default. Sent with Approve; read-only for a reviewer who cannot approve this visit.
	chemicals_html(data) {
		const chemicals = data.chemicals || [];
		if (!chemicals.length) return "";
		const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));
		const money = (v) => esc(format_currency(v || 0));
		// A missing price says so rather than reading as a free chemical.
		const per_dose = (c) =>
			c.price_per_dose ? __("Per dose ({0} each)", [money(c.price_per_dose)]) : __("Per dose (no price set)");
		const whole = (c) =>
			c.container_price
				? __("Whole container ({0} each)", [money(c.container_price)])
				: __("Whole container (no price set)");
		const label = (c) =>
			({
				"Per Dose": per_dose(c),
				"Whole Container": whole(c),
				"Don't Bill": __("Don't bill"),
			})[c.bill_as] || esc(c.bill_as);
		let html = `<div class="vr-block"><h5>${__("Chemicals to bill")}</h5>
			<div class="vr-muted">${__(
				"Per dose bills the doses recorded at the item's Price per Dose. Whole container bills the containers opened, for a product that cannot be kept once opened."
			)}</div>
			<div class="vr-scroll"><table class="vr-table"><thead><tr><th>${__("Chemical")}</th><th>${__(
				"Used"
			)}</th><th>${__("Bill as")}</th></tr></thead><tbody>`;
		chemicals.forEach((c, i) => {
			let cell = label(c);
			if (data.can_approve) {
				const options = [
					["Per Dose", per_dose(c)],
					["Whole Container", whole(c)],
					["Don't Bill", __("Don't bill")],
				];
				cell = `<div class="vr-bill-cell"><select class="form-control input-xs vr-bill" data-i="${i}" aria-label="${__(
					"Bill as"
				)}">${options
					.map(([value, text]) => `<option value="${esc(value)}"${value === c.bill_as ? " selected" : ""}>${text}</option>`)
					.join("")}</select><input type="number" min="1" step="1" class="form-control input-xs vr-containers" data-i="${i}" value="${esc(
					c.containers
				)}" aria-label="${__("Containers")}"${c.bill_as === "Whole Container" ? "" : ' style="display:none"'}></div>`;
			}
			html += `<tr><td>${esc(c.item_name)}</td><td>${esc(c.dose)}</td><td>${cell}</td></tr>`;
		});
		html += "</tbody></table></div></div>";
		return html;
	}

	chemical_choices(data) {
		return (data.chemicals || []).map((c, i) => ({
			row: c.row,
			bill_as: this.$body.find(`.vr-bill[data-i="${i}"]`).val() || c.bill_as,
			containers: parseFloat(this.$body.find(`.vr-containers[data-i="${i}"]`).val()) || 1,
		}));
	}

	act(action) {
		const data = this.visit || {};
		if (action === "back") return this.back_to_list();
		// The entry behind the next screen is this visit, not the list.
		if (action === "previous" && data.previous) {
			this.came_from = null;
			return this.go(data.previous);
		}
		if (action === "next" && data.next) {
			this.came_from = null;
			return this.go(data.next);
		}
		if (action === "approve") return this.approve(data);
		if (action === "send_back") return this.send_back(data);
	}

	approve(data) {
		frappe.confirm(
			__("Approve and submit this visit? It cannot be edited after it is submitted."),
			() => {
				frappe
					.call({
						method: VR_API + "approve_visit",
						args: {
							record: data.name,
							modified: data.modified,
							chemicals: JSON.stringify(this.chemical_choices(data)),
						},
						freeze: true,
						freeze_message: __("Approving…"),
					})
					.then((r) => {
						const result = r.message || {};
						// Approved and submitted, or (were the doctype ever set to submit in the
						// background) queued with the visit still waiting.
						const said =
							result.docstatus === 1
								? __("Approved {0}.", [data.name])
								: __("Approval of {0} is queued. It is still {1}.", [data.name, result.state]);
						this.decided(r, said);
					})
					.catch(() => this.handle_route());
			}
		);
	}

	send_back(data) {
		const dialog = new frappe.ui.Dialog({
			title: __("Send this visit back"),
			fields: [
				{
					fieldname: "note",
					fieldtype: "Small Text",
					label: __("What needs fixing?"),
					reqd: 1,
					description: __("The technician gets this note by email, with their answers, and it goes on the visit's timeline."),
				},
			],
			primary_action_label: __("Send back"),
			primary_action: (values) => {
				dialog.hide();
				frappe
					.call({
						method: VR_API + "send_back_visit",
						args: { record: data.name, note: values.note, modified: data.modified },
						freeze: true,
						freeze_message: __("Sending back…"),
					})
					.then((r) => {
						const result = r.message || {};
						const told = (result.emailed || []).length
							? __("Sent back {0}. The technician was emailed.", [data.name])
							: __("Sent back {0}. The technician could not be emailed, so tell them.", [data.name]);
						this.decided(r, told);
					})
					.catch(() => this.handle_route());
			},
		});
		dialog.show();
	}

	// After a decision: say so, then show the next visit waiting in place of this one, which
	// has nothing left to decide, or go back to the list it was opened from (Back, when that
	// list is the entry behind, so history does not hold it twice), else to the queue.
	decided(r, message) {
		const result = (r && r.message) || {};
		frappe.show_alert({ message, indicator: "green" }, 6);
		const move = () => {
			if (result.next) return this.go(result.next, true);
			if (this.came_from) {
				this.came_from = null;
				return window.history.back();
			}
			this.go("", true);
		};
		// A warning the decision's save raised (training not current, who is going) is in
		// frappe's message dialog, and the router closes open dialogs on a route change, so it
		// would vanish unread. Move on when it is closed instead.
		if (vr_has_dialog_message(r) && frappe.msg_dialog) {
			frappe.msg_dialog.custom_onhide = move;
		} else {
			move();
		}
	}
}
