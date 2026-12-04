/**
 * Customer form script.
 *
 * Targets: the "Customer" doctype form.
 * Loaded via: hooks.py `doctype_js["Customer"]` (with vue.global.js +
 *   comments.js + the unified tab controller).
 *
 * First form.on block: hides the Connections tab / dashboard, mounts the custom
 * Comments App into `custom_comments_field` (see comments.js), and adds
 * "Call via Triton" / "Send SMS" telephony buttons.
 *
 * Second form.on block (migrated from the "Create Contact from Accounts",
 * "Auto Reminder for Accounts" and "Accounts (Customer) Tables" Client Scripts):
 * adds a "Create" dropdown for related docs (Contact/Address/Lead/Prospect/
 * Opportunity/Project), and defaults `custom_reminder_days` and the `custom_prospect`
 * reminder gate from the account status.
 *
 * ee_customer_render_related (after the second block) draws the account's Projects and
 * Opportunities into two HTML fields without touching the document (v1.876.5).
 */
frappe.ui.form.on("Customer", {
	refresh: function (frm) {
		// Hide the Connections tab / Dashboard
		if (frm.fields_dict.connections_tab) {
			frm.set_df_property("connections_tab", "hidden", 1);
		}
		if (frm.dashboard) {
			frm.dashboard.hide();
		}

		if (!frm.doc.__islocal) {
			frm.trigger("render_comments_section");
            frm.trigger("add_triton_call_button");
            frm.trigger("add_triton_sms_button");
		}
	},

	render_comments_section: function (frm) {
		if (erpnext_enhancements && erpnext_enhancements.render_comments_app) {
			erpnext_enhancements.render_comments_app(frm, "custom_comments_field");
		} else {
			console.error("erpnext_enhancements.render_comments_app is not defined.");
		}
	},


    add_triton_sms_button: function (frm) {
        let btn = frm.add_custom_button(__('Send SMS'), function () {
            let target_number = frm.doc.custom_accounts_phone_number || frm.doc.custom_phone_number;

            if (!target_number) {
                frappe.msgprint(__('No phone number found (checked custom_accounts_phone_number and custom_phone_number).'));
                return;
            }

            if (erpnext_enhancements.telephony) {
                erpnext_enhancements.telephony.show_sms_dialer(target_number, frm.doc.doctype, frm.doc.name);
            }
        });

        btn.removeClass('btn-default').addClass('btn-primary');
        btn.html(`<svg class="icon icon-sm" style="margin-right: 5px;"><use href="#icon-message"></use></svg> ${__('Send SMS')}`);
    },

    add_triton_call_button: function (frm) {
        let btn = frm.add_custom_button(__('Call via Triton'), function () {
            let target_number = frm.doc.custom_accounts_phone_number || frm.doc.custom_phone_number;

            if (!target_number) {
                frappe.msgprint(__('No phone number found (checked custom_accounts_phone_number and custom_phone_number).'));
                return;
            }

            frappe.call({
                method: "erpnext_enhancements.api.telephony.trigger_outbound_call",
                args: {
                    doctype: frm.doc.doctype,
                    docname: frm.doc.name,
                    target_number: target_number
                },
                callback: function (r) {
                    if (!r.exc) {
                        frappe.show_alert({
                            message: __('Call initiated via Triton.'),
                            indicator: 'green'
                        });
                    }
                }
            });
        });

        btn.removeClass('btn-default').addClass('btn-primary');
        btn.html(`<svg class="icon icon-sm" style="margin-right: 5px;"><use href="#icon-call"></use></svg> ${__('Call via Triton')}`);
    }
});

// Customer form scripts migrated from Client Scripts for version control.
// Sources:
//   - "Create Contact from Accounts (Customer)" (Customer, Form)
//   - "Auto Reminder for Accounts" (Customer, Form)
//   - "Accounts (Customer) Tables" (Customer, Form)
frappe.ui.form.on("Customer", {
    // Source: "Create Contact from Accounts (Customer)"
    // Adds a "Create" dropdown to spawn related docs pre-linked to this customer.
    refresh: function (frm) {
        // The Projects / Opportunities lists (see ee_customer_render_related below). Drawn on
        // every refresh, a new record included, so they never show another account's rows.
        // A fault in them must not cost the account the Create menu built below.
        try {
            ee_customer_render_related(frm);
        } catch (e) {
            console.error("Customer Projects / Opportunities lists:", e);
            ee_customer_show_failed(frm);
        }

        if (frm.is_new()) {
            return;
        }

        frm.add_custom_button(
            __("Contact"),
            function () {
                frappe.new_doc("Contact", {
                    links: [{ link_doctype: "Customer", link_name: frm.doc.name }],
                });
            },
            __("Create")
        );

        frm.add_custom_button(
            __("Address"),
            function () {
                frappe.new_doc("Address", {
                    links: [{ link_doctype: "Customer", link_name: frm.doc.name }],
                });
            },
            __("Create")
        );

        frm.add_custom_button(
            __("Lead"),
            function () {
                frappe.new_doc("Lead", {
                    lead_name: frm.doc.customer_name,
                    company_name: frm.doc.customer_name,
                });
            },
            __("Create")
        );

        frm.add_custom_button(
            __("Prospect"),
            function () {
                frappe.new_doc("Prospect", { prospect_name: frm.doc.customer_name });
            },
            __("Create")
        );

        frm.add_custom_button(
            __("Opportunity"),
            function () {
                frappe.new_doc("Opportunity", {
                    opportunity_from: "Customer",
                    party_name: frm.doc.name,
                });
            },
            __("Create")
        );

        frm.add_custom_button(
            __("Project"),
            function () {
                frappe.new_doc("Project", {
                    project_name: frm.doc.customer_name,
                    customer: frm.doc.name,
                });
            },
            __("Create")
        );
    },

    // Source: "Auto Reminder for Accounts"
    // Default the reminder cadence and the Prospect gate from the account status.
    custom_account_status: function (frm) {
        let days = 0;
        switch (frm.doc.custom_account_status) {
            case "Prospect":
                days = 7;
                break;
            case "Opportunity":
                days = 3;
                break;
            case "Champion":
                days = 90;
                break;
            default:
                days = 0;
        }
        frm.set_value("custom_reminder_days", days);

        // Prospect and Champion are the statuses we actively follow up with, so
        // keep the Prospect gate (custom_prospect) in sync with the status: it
        // drives the daily inactivity reminder and reveals the Activity Reminder
        // section. The checkbox stays manually toggleable for other statuses.
        const prospect_statuses = ["Prospect", "Champion"];
        frm.set_value(
            "custom_prospect",
            prospect_statuses.includes(frm.doc.custom_account_status) ? 1 : 0
        );
    },
});

// Source: "Accounts (Customer) Tables", rewritten in v1.876.5.
// The account's Projects and Opportunities, as links, drawn into two HTML fields
// (custom_projects_html / custom_opportunities_html). They stand in for the Connections tab,
// which the first block above hides.
//
// Until v1.876.5 an `onload` here filled the read-only Table MultiSelects custom_projects and
// custom_opportunities with clear_table / add_child. frappe's add_child marks the form dirty
// (16.61 create_new.js: `if (cur_frm && cur_frm.doc == parent_doc) cur_frm.dirty()`), so every
// Customer with a Project or Opportunity opened as "Not Saved", and ERPNext's Create >
// Quotation, Opportunity and Payment Entry, which go through frappe.model.open_mapped_doc,
// refused it with "You have unsaved changes in this form". A save then stored the rows as a
// snapshot that nothing reads. These lists only write HTML into the two fields' wrappers and
// never touch frm.doc, so the form opens clean and a save sends nothing new. The two tables are
// hidden, not removed (custom fields are hidden, never deleted); the rows earlier saves stored
// stay where they are. The Leads table (custom_leads) was filled here too until v1.799.1.
// scripts/test_customer_related_lists.mjs fails if a Customer handler marks the form dirty.
//
// Function declarations only, no top-level const: frappe joins every doctype_js file of a
// DocType into one script, so a top-level name is shared with the other Customer scripts.
function ee_customer_render_related(frm) {
    const name = frm.doc.name;
    const lists = [
        {
            field: "custom_projects_html",
            label: __("Projects"),
            doctype: "Project",
            filters: { customer: name },
            fields: ["name", "project_name", "status"],
            title: (row) => row.project_name,
            empty: __("No projects for this account yet."),
        },
        {
            field: "custom_opportunities_html",
            label: __("Opportunities"),
            doctype: "Opportunity",
            filters: { opportunity_from: "Customer", party_name: name },
            // An Opportunity's link title is custom_opportunity_name (a Property Setter); its
            // `title` is usually the customer's name again.
            fields: ["name", "custom_opportunity_name", "title", "status"],
            title: (row) => row.custom_opportunity_name || row.title,
            empty: __("No opportunities for this account yet."),
        },
    ].filter((list) => frm.fields_dict[list.field]); // a site that hasn't migrated has neither

    // Each render takes a number; a reply drawn by an older one is dropped. That covers a second
    // refresh while the first is in flight and a move to another Customer in this same form.
    const token = (frm.__ee_related_token || 0) + 1;
    frm.__ee_related_token = token;

    const showing = frm.__ee_related_for;
    frm.__ee_related_for = frm.is_new() ? null : name;

    lists.forEach((list) => {
        const $wrapper = frm.fields_dict[list.field].$wrapper;
        if (frm.is_new() || !frappe.model.can_read(list.doctype)) {
            $wrapper.empty();
            return;
        }
        if (showing !== name) {
            // Never leave another account's rows on screen while this one's are on the way.
            $wrapper.html(ee_customer_list_html(list, null));
        }
        ee_customer_fetch_list(list)
            .then(
                (rows) => ({ rows }),
                () => ({ failed: true })
            )
            .then((result) => {
                if (frm.__ee_related_token !== token || frm.doc.name !== name) {
                    return;
                }
                $wrapper.html(ee_customer_list_html(list, result));
            })
            .catch((e) => console.error("Customer Projects / Opportunities lists:", e));
    });
}

// The note a failed list shows, in both fields, for a fault before any request is made.
function ee_customer_show_failed(frm) {
    try {
        [
            ["custom_projects_html", __("Projects")],
            ["custom_opportunities_html", __("Opportunities")],
        ].forEach(([field, label]) => {
            const control = frm.fields_dict && frm.fields_dict[field];
            if (control) {
                control.$wrapper.html(ee_customer_list_html({ label }, { failed: true }));
            }
        });
    } catch (e) {
        // The console.error before this call already says what went wrong.
    }
}

// The request frappe.db.get_list makes, settled on frappe.call's own promise instead:
// get_list's promise never settles when the request fails, which would leave "Loading" up.
// `silent` keeps frappe's server-message dialog (a 417 such as "Field not permitted in
// query") from covering the list's own note. One row past the limit says whether there are more.
function ee_customer_fetch_list(list) {
    return Promise.resolve(
        frappe.call({
            method: "frappe.desk.reportview.get_list",
            type: "GET",
            silent: true,
            args: {
                doctype: list.doctype,
                filters: list.filters,
                fields: list.fields,
                order_by: "creation desc",
                limit: ee_customer_list_limit() + 1,
            },
        })
    ).then((r) => (r && r.message) || []);
}

function ee_customer_list_limit() {
    return 20;
}

// The full list, filtered to this account. Always the plain List view: a bare /desk/<doctype>
// opens the user's last view of that DocType, and on a Kanban board the added filters show as
// unsaved board settings ("Not Saved") that anyone allowed to edit the board could save onto it.
function ee_customer_view_all_href(list) {
    const slug = encodeURIComponent(list.doctype.toLowerCase().replace(/ /g, "-"));
    const query = new URLSearchParams(list.filters).toString();
    return `/desk/${slug}/view/list?${query}`;
}

// result: null while loading, { failed: true }, or { rows }. Every record value is escaped.
function ee_customer_list_html(list, result) {
    const esc = frappe.utils.escape_html;
    const note = (text) => `<div class="text-muted small">${esc(text)}</div>`;
    let body;
    if (!result) {
        body = note(__("Loading…"));
    } else if (result.failed) {
        body = note(__("This list could not be loaded. Reload the page to try again."));
    } else if (!result.rows.length) {
        body = note(list.empty);
    } else {
        const limit = ee_customer_list_limit();
        const items = result.rows.slice(0, limit).map((row) => {
            const title = list.title(row) || row.name;
            const detail = [title !== row.name ? row.name : "", row.status || ""]
                .filter(Boolean)
                .join(" · ");
            const href = frappe.utils.get_form_link(list.doctype, row.name);
            return (
                `<li class="mb-1"><a href="${esc(href)}">${esc(title)}</a>` +
                (detail ? ` <span class="text-muted small">${esc(detail)}</span>` : "") +
                `</li>`
            );
        });
        body = `<ul class="list-unstyled mb-1">${items.join("")}</ul>`;
        if (result.rows.length > limit) {
            body += `<a class="small" href="${esc(ee_customer_view_all_href(list))}">${esc(__("View all"))}</a>`;
        }
    }
    return (
        `<div class="ee-customer-related mb-3">` +
        `<div class="control-label mb-1">${esc(list.label)}</div>${body}</div>`
    );
}
