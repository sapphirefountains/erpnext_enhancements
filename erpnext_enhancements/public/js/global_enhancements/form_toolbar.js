/**
 * Form toolbar: at most two buttons in the top-right button area of a Desk form (v1.876.0).
 *
 * Nik, 2026-12-03: "On Accounts and other DocTypes there are a lot of buttons in the top right
 * corner. They need to be condensed and only have 2 buttons max." Accounts (Customer) showed
 * eight there: Send SMS, Call via Triton, Open Drive Folder and Contract from this app, plus
 * ERPNext's View, Create and Actions dropdowns and this app's Stripe dropdown.
 *
 * What counts: the form's custom-button area (frappe's `page.inner_toolbar`, the
 * `.custom-actions` strip left of Save). Every ungrouped `frm.add_custom_button` is one item
 * there and every group is one dropdown. Save / Submit, the "..." menu, the print icon and a
 * Workflow's "Actions" button are frappe's own chrome beside it and are not counted.
 *
 * What it does, after every change to that strip (a MutationObserver, so buttons a form adds
 * late, after a server call, are caught too): when more than two items are showing, it keeps
 * one (the form's choice in KEEP below, else a button its script styled primary, else the first
 * ungrouped button, else the first item) and folds the rest into one dropdown, "Actions"
 * (or "More" when a Workflow already shows an "Actions" button). In that dropdown the folded
 * ungrouped buttons and the items of a folded group of the same name come first, and every
 * other folded group follows under its own heading (View, Stripe, Status...).
 *
 * Nothing is removed, so no capability can be. A folded item is only hidden (the
 * `sf-toolbar-folded` class), and each row of the dropdown clicks the hidden original, so its
 * handler, its permission checks and the busy state frappe gives it all run as before. That
 * also keeps every frappe API on the original working: `frm.remove_custom_button`,
 * `change_custom_button_type`, `set_inner_btn_group_as_primary`, a script holding the button
 * it was given. The dropdown is read from the originals each time it opens, so a row a script
 * disabled, hid or removed since is shown that way.
 *
 * Phones never see the strip (frappe hides `.custom-actions` below the xl breakpoint and lists
 * the same buttons in the "..." menu), so nothing changes there.
 *
 * Fails safe. If frappe's markup or frappe.ui.Dropdown is not what this expects (an upgrade can
 * change either), it folds nothing and the strip looks as it did before this file existed.
 * This app's own form scripts are grouped at source as well, so they add at most two ungrouped
 * buttons each whether or not this runs: scripts/test_form_toolbar.mjs holds both halves.
 */
(function () {
	frappe.provide("erpnext_enhancements.form_toolbar");

	const MAX_TOP = 2;
	const FOLDED = "sf-toolbar-folded";
	const OVERFLOW = "sf-toolbar-overflow";

	// Which item stays out of the dropdown, per form: the first of these labels that is showing.
	// A form not listed keeps a button its script styled primary, else its first ungrouped
	// button. Labels are a button's or a group's label as the script passed it, in English
	// (matched against the translation too). Keep it short: one entry is a judgement about what
	// people on that form click most, and the PR that adds it should say why.
	const KEEP = {
		// Accounts: Create holds Contact, Address, Opportunity, Project, Quotation, Sales Order.
		Customer: ["Create"],
		Supplier: ["Create"],
		Lead: ["Create Opportunity", "Create"],
		Opportunity: ["Create"],
		// The planner's Gantt is where a planned job is run day to day.
		Project: ["Open in Planner", "Create"],
		Quotation: ["Create"],
		"Sales Order": ["Create"],
		"Sales Invoice": ["Create"],
		"Delivery Note": ["Create"],
		// Receive Items is how the shop receives a PO here (po_receive_items.js).
		"Purchase Order": ["Receive Items", "Create"],
		"Purchase Receipt": ["Create"],
		"Purchase Invoice": ["Create"],
		"Material Request": ["Create"],
		Item: ["Find suppliers", "Guided"],
		Contact: ["Call via Triton"],
		Communication: ["Reply"],
		// The QR labels and the scan page are what a warehouse form is opened for.
		Warehouse: ["Stock Scan"],
		"Training Course": ["Publish", "Edit Visually"],
	};

	const norm = (s) =>
		String(s == null ? "" : s)
			.replace(/\s+/g, " ")
			.trim()
			.toLowerCase();

	const tr = (s) => (typeof __ === "function" ? __(s) : s);

	function decoded_label(el) {
		const raw = el.getAttribute && el.getAttribute("data-label");
		if (raw) {
			try {
				return decodeURIComponent(raw);
			} catch (e) {
				return raw;
			}
		}
		return (el.textContent || "").trim();
	}

	// Hidden by the form's own script or by frappe, as opposed to folded by this file (a class
	// only this file sets, and which therefore never counts as hidden here).
	function app_hidden(el) {
		return !!(
			(el.classList && el.classList.contains("hide")) ||
			el.hidden ||
			(el.style && el.style.display === "none")
		);
	}

	function group_store(group_el) {
		const kids = Array.from(group_el.children || []);
		return kids.find((k) => k.classList && k.classList.contains("dropdown-menu")) || null;
	}

	function group_trigger(group_el) {
		const kids = Array.from(group_el.children || []);
		return kids.find((k) => k.tagName === "BUTTON") || null;
	}

	// The rows a group's dropdown would show, read the way frappe's own
	// build_inner_group_options reads them (page.js, 16.61): bare <a> children of the hidden
	// store, skipping hidden and empty ones; a row's click is a click on the store item.
	function group_rows(group_el) {
		const store = group_store(group_el);
		if (!store) return [];
		const rows = [];
		for (const el of Array.from(store.children || [])) {
			if (el.tagName !== "A" || (el.style && el.style.display === "none")) continue;
			const label = (el.textContent || "").trim();
			if (!label) continue;
			const cls = el.classList;
			rows.push({
				label,
				disabled: !!(cls && cls.contains("disabled")),
				theme: cls && (cls.contains("btn-danger") || cls.contains("text-danger")) ? "red" : undefined,
				onclick: () => el.click(),
			});
		}
		return rows;
	}

	function button_row(btn) {
		return {
			label: (btn.textContent || "").trim() || decoded_label(btn),
			disabled: !!btn.disabled || btn.getAttribute("aria-busy") === "true",
			theme: btn.getAttribute("data-theme") === "red" ? "red" : undefined,
			onclick: () => {
				if (btn.disabled || btn.getAttribute("aria-busy") === "true") return;
				btn.click();
			},
		};
	}

	function is_primary(el) {
		const btn = el.tagName === "BUTTON" ? el : group_trigger(el);
		if (!btn) return false;
		return btn.getAttribute("data-variant") === "solid" || !!(btn.classList && btn.classList.contains("btn-primary"));
	}

	// The items showing (or folded by this file) in the strip, in order.
	function top_items(bar) {
		const items = [];
		for (const el of Array.from(bar.children || [])) {
			if (!el.classList || el.classList.contains(OVERFLOW) || app_hidden(el)) continue;
			if (el.tagName === "BUTTON" && el.hasAttribute("data-label")) {
				items.push({ el, kind: "button", label: decoded_label(el), primary: is_primary(el) });
			} else if (el.classList.contains("inner-group-button")) {
				if (!group_rows(el).length) continue;
				items.push({ el, kind: "group", label: decoded_label(el), primary: is_primary(el) });
			}
		}
		return items;
	}

	/**
	 * Which items stay and which fold. Pure: items are {kind, label, primary}.
	 * At most `max` places, and the dropdown takes one of them when anything folds.
	 */
	function plan(items, keep, max = MAX_TOP) {
		if (items.length <= max) return { kept: items.slice(), folded: [] };
		const room = Math.max(1, max - 1);
		const kept = [];
		for (const want of keep || []) {
			if (kept.length >= room) break;
			const wanted = [norm(want), norm(tr(want))];
			const hit = items.find((i) => !kept.includes(i) && wanted.includes(norm(i.label)));
			if (hit) kept.push(hit);
		}
		if (!kept.length) {
			kept.push(items.find((i) => i.primary) || items.find((i) => i.kind === "button") || items[0]);
		}
		return { kept, folded: items.filter((i) => !kept.includes(i)) };
	}

	/** The dropdown's rows, from the folded items. Pure apart from reading their rows. */
	function overflow_options(folded, overflow_label) {
		const loose = [];
		const sections = [];
		for (const item of folded) {
			if (item.kind === "button") {
				loose.push(button_row(item.el));
				continue;
			}
			const rows = group_rows(item.el);
			if (!rows.length) continue;
			if (norm(item.label) === norm(overflow_label)) loose.push(...rows);
			else sections.push({ group: item.label, options: rows });
		}
		if (!sections.length) return loose;
		const out = loose.length ? [{ group: "", hide_label: true, options: loose }] : [];
		return out.concat(sections);
	}

	function overflow_label(page, kept) {
		const workflow_actions = page && page.actions_btn_group && page.actions_btn_group[0];
		const clash =
			(workflow_actions && !app_hidden(workflow_actions)) ||
			kept.some((i) => norm(i.label) === norm(tr("Actions")));
		return clash ? tr("More") : tr("Actions");
	}

	function drop_overflow(el) {
		const dd = window.$ && $(el).data("es_dropdown");
		if (dd && typeof dd.destroy === "function") dd.destroy();
		el.remove();
	}

	function make_overflow(bar, label) {
		const wrap = document.createElement("div");
		// inner-group-button for frappe's styling, and so frappe closes and destroys its menu
		// with the others (destroy_group_dropdowns, the page's "hide"). No data-label: frappe
		// finds a group by that, and add_custom_button(..., "Actions") must never land in here.
		wrap.className = `inner-group-button ${OVERFLOW}`;
		wrap.setAttribute("data-sf-label", label);
		const $btn = frappe.ui.button({ label, icon_right: "chevrons-up-down", css_class: "ellipsis" });
		wrap.appendChild($btn[0]);
		const dropdown = new frappe.ui.Dropdown({
			trigger: $btn,
			align: "start",
			options: () =>
				overflow_options(
					top_items(bar).filter((i) => i.el.classList.contains(FOLDED)),
					label
				),
		});
		$(wrap).data("es_dropdown", dropdown);
		bar.appendChild(wrap);
		return wrap;
	}

	function find_overflow(bar) {
		return Array.from(bar.children || []).find((el) => el.classList && el.classList.contains(OVERFLOW)) || null;
	}

	function supported() {
		return !!(
			window.frappe &&
			frappe.ui &&
			typeof frappe.ui.Dropdown === "function" &&
			typeof frappe.ui.button === "function" &&
			window.$
		);
	}

	/** One pass over a form's strip. Idempotent: a second pass changes nothing. */
	function apply(frm) {
		const page = frm && frm.page;
		const bar = page && page.inner_toolbar && page.inner_toolbar[0];
		if (!bar || !supported()) return;
		const items = top_items(bar);
		const { kept, folded } = plan(items, KEEP[frm.doctype], MAX_TOP);
		for (const item of items) {
			const fold = folded.includes(item);
			if (item.el.classList.contains(FOLDED) !== fold) item.el.classList.toggle(FOLDED, fold);
		}
		let overflow = find_overflow(bar);
		if (!folded.length) {
			if (overflow) drop_overflow(overflow);
			return;
		}
		const label = overflow_label(page, kept);
		if (overflow && overflow.getAttribute("data-sf-label") !== label) {
			drop_overflow(overflow);
			overflow = null;
		}
		if (!overflow) overflow = make_overflow(bar, label);
		else if (bar.lastElementChild !== overflow) bar.appendChild(overflow);
	}

	function schedule(frm) {
		const page = frm.page;
		if (page.__sf_toolbar_pending) return;
		page.__sf_toolbar_pending = true;
		const run = () => {
			page.__sf_toolbar_pending = false;
			try {
				apply(frm);
			} catch (e) {
				// A broken fold must never break the form: the strip just stays as it was.
				console.warn("form_toolbar:", e);
			}
		};
		// Before the next paint, so a folded button is never seen flashing up first.
		if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
		else setTimeout(run, 0);
	}

	function watch(frm) {
		const page = frm && frm.page;
		const bar = page && page.inner_toolbar && page.inner_toolbar[0];
		if (!bar || !supported()) return;
		install_style();
		if (!page.__sf_toolbar_observer && typeof MutationObserver === "function") {
			const observer = new MutationObserver((records) => {
				// The dropdown's own trigger changes as it opens and closes; nothing in there can
				// change what is folded.
				const overflow = find_overflow(bar);
				if (overflow && records.every((r) => overflow.contains(r.target))) return;
				schedule(frm);
			});
			observer.observe(bar, {
				childList: true,
				subtree: true,
				attributes: true,
				attributeFilter: ["class", "style", "hidden"],
			});
			page.__sf_toolbar_observer = observer;
		}
		schedule(frm);
	}

	function install_style() {
		if (document.getElementById("sf-form-toolbar-style")) return;
		const style = document.createElement("style");
		style.id = "sf-form-toolbar-style";
		style.textContent = `.page-actions .custom-actions > .${FOLDED} { display: none !important; }`;
		document.head.appendChild(style);
	}

	// frappe fires this on every form refresh, after it has cleared the strip and before the
	// form's scripts add their buttons (form.js render_form); the observer does the rest.
	$(document).on("form-refresh", (e, frm) => watch(frm));

	Object.assign(erpnext_enhancements.form_toolbar, {
		MAX_TOP,
		KEEP,
		plan,
		overflow_options,
		top_items,
		apply,
		watch,
	});
})();
