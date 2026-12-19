"""Frappe hook registry — the wiring diagram for every customization in this app.

Nothing here executes logic; it is a declaration of what Frappe should load and when.
Read it as the index it is: `doc_events` shows which controllers this app attaches to,
`scheduler_events` shows every recurring job, `override_whitelisted_methods` and the
monkeypatches show where core behaviour is replaced, and the `app_include_*` / `doctype_js`
lists show which browser assets reach which form.

**This file is annotated, and the annotations are documentation.** Several of the comments
below record why an apparently odd choice is load-bearing — why global assets ship as
esbuild bundles rather than raw `/assets` paths (the immutable one-year cache means edits
never reach a device that already cached them), why two vendored UMD libraries are
deliberately excluded from that rule, why `setup.document_locks` runs on `before_migrate`
rather than `after_migrate`. Keep that density when you add an entry; a bare hook line with
no explanation is the thing that gets "cleaned up" two years later.

Every customization added to the app needs a line here **and** a matching entry in the
owning module's README. See `CLAUDE.md` and `.claude/skills/`.
"""

app_name = "erpnext_enhancements"
app_title = "ERPNext Enhancements"
app_publisher = "Sapphire Fountains"
app_description = "Customizations and enhancements to ERPNext."
app_email = "info@sapphirefountains.com"
app_license = "mit"

# include js, css files in header of desk.html
#
# Everything global ships as esbuild bundles ("name.bundle.css/js", resolved
# through assets.json to a content-hashed filename) — NOT raw /assets paths.
# Raw /assets paths are served with a 1-year *immutable* Cache-Control and
# carry no content hash, so edits to them never reach a device that already
# cached them (the "Kanban fix works on desktop, phones still broken" bug,
# v0.8.1). The only exceptions are the two vendored libraries below.
app_include_css = [
	"desk_enhancements.bundle.css",
	# The remaining global styles, in the old include order (cascade preserved):
	# see public/css/desk_addons.bundle.scss (a .scss entry — its imports must
	# be inlined by sass, not esbuild — but the built asset name stays .css).
	"desk_addons.bundle.css",
	# The Sapphire app design tokens (form kit P1): --sf-* custom properties and the
	# brand fonts' @font-face rules, light and dark from the Desk's own data-theme. Styles
	# no element, so loading it everywhere changes nothing until a screen reads a
	# variable. Guide: docs/app-design-system.md; tests/test_app_design_tokens.py.
	"sf_tokens.bundle.css",
]
app_include_js = [
	# Vendored global-defining libraries stay raw ON PURPOSE: importing a UMD
	# build from an esbuild bundle captures its exports instead of letting it
	# set window.Vue / window.Gantt — and their content never changes, so the
	# immutable /assets cache cannot serve them stale. Loaded first so the
	# globals exist before any bundled consumer runs.
	"/assets/erpnext_enhancements/js/vue.global.js",
	"/assets/erpnext_enhancements/js/project_enhancements/lib/frappe-gantt.umd.js",
	# Kanban patch suite (hold-to-drag, Opportunity styling, drag-to-scroll
	# perf fix). See public/js/ee_kanban.bundle.js
	# for the imports and each file's removal conditions.
	#
	# The "ee_" prefix is load-bearing (v1.574.2). assets.json is ONE flat map keyed by
	# bundle FILE NAME across every app on the bench, and frappe v16.50.0 shipped its own
	# kanban.bundle.js (the Kanban v2 engine, frappe.require'd by list_factory.js), so
	# while ours was also called that, one of the two could never be reached and which
	# one depended on build order. tests/test_bundle_name_collisions.py fails the build
	# if any of our bundle names matches a frappe or erpnext one.
	"ee_kanban.bundle.js",
	# Every other global desk script (awesomebar/nav/drafts, Comments App,
	# Triton widget, telephony, task tree/gantt preloads, ...), in the old
	# include order: see public/js/erpnext_enhancements.bundle.js.
	"erpnext_enhancements.bundle.js",
]

# include js, css files in header of web template
# Bundle reference (was "/assets/erpnext_enhancements/css/login_enhancements.css",
# which 404s — public/css only contains login_enhancements.bundle.css).
web_include_css = "login_enhancements.bundle.css"
# Login page legal footer (Privacy Policy + EULA links). Loads on website pages
# but only injects on /login; styled by login_enhancements.bundle.css.
web_include_js = "login_enhancements.bundle.js"
# The capture widget (WI-079 slice 2) is deliberately NOT here: web_include_js is emitted on
# every website page, /pay and /contract-sign included. Its recorder ships in the Desk bundle
# and in capture.bundle.js, which only the allowlisted templates include (kiosk, feedback,
# itinerary, travel_guidelines). tests/test_feedback_capture_surface.py pins both.

# Help menu -> "Report a problem" (WI-079 slice 2; frappe/hooks.py standard_help_items shape).
# is_standard=1, so migrate syncs it and deleting this entry removes it. Navbar sync adds a
# label only when it is missing, so change the label, not just the action, to update it.
# The action is a JS expression (frappe.utils.eval) and must not start with this app's
# dotted name: test_hook_targets_resolve would read it as a Python path.
#
# Help menu -> "Company Knowledge Base" (WI-080 PR 4): the Knowledge Base workspace, for every staff
# user (the Article's Desk User read opens it; knowledge_base/README.md). A Route, like core's own
# "System Health": v16's menu sends a /desk url through frappe.set_route (ui/menu.js:169-170), so
# it is an in-app move with a history entry and Back returns. Listed before "Report a Problem"
# because sync_table inserts a NEW item at its index in the apps' combined list (core
# navbar_settings.py:58-64), so it lands right after core's four, above "Report a Problem". The
# route is /desk/<slug of the workspace name>; tests/test_knowledge_base_entry_points.py pins that.
#
# Help menu -> "Design Reviews" (WI-079 slice 5): the Review Room at /review, a website app outside
# the Desk, so an Action opening a new tab rather than a Route. Same index rule: it lands after the
# knowledge base, before "Report a Problem".
standard_help_items = [
	{
		"item_label": "Company Knowledge Base",
		"item_type": "Route",
		"route": "/desk/knowledge-base",
		"is_standard": 1,
	},
	{
		"item_label": "Design Reviews",
		"item_type": "Action",
		"action": "window.open('/review')",
		"is_standard": 1,
	},
	{
		"item_label": "Report a Problem",
		"item_type": "Action",
		# open() rejects when the report form cannot load; frappe.utils.eval ignores the result,
		# so without the catch a failed load would do nothing at all. /feedback is the fallback.
		"action": "window.ee_capture ? window.ee_capture.open().catch(function () { window.open('/feedback'); }) : window.open('/feedback')",
		"is_standard": 1,
	},
]

# AwesomeBar -> knowledge base articles (WI-080 PR 5). v16.32 added this hook: for every input of two
# or more characters, the AwesomeBar calls frappe.desk.search.awesomebar_search, which calls each
# method listed here with the text and keeps up to 20 of its results (desk/search.py:510-538;
# awesome_bar.js:176, only when frappe.boot.has_awesomebar_search, which boot.py:109 sets from this
# hook, so people see it after their next page load). So "PO", "SOP" and "SOP-06-0001" find published
# articles from two letters, where v16's global search never would (ft_min_word_len=4). It searches
# the published Knowledge Article only, as the person typing, and never raises (a hook's exception
# goes to the "awesomebar" logger, not the Error Log). This app's live record search
# (public/js/global_enhancements/desk_search.js + api/desk_search.py, v1.795.0) is not a hook: the hook
# normalizes each result to label/value/index/route/description, which drops the phone, email,
# related links and group headings those rows carry. It searches no KB doctype, so the two never
# return the same rows; desk_search.js puts these hits under a "Knowledge base" heading below the
# records. See knowledge_base/search_service.py and its README.
awesomebar_search = ["erpnext_enhancements.knowledge_base.search_service.awesomebar_hits"]

doctype_js = {
	# training: the Course form's doors into the authoring flow — New Draft
	# Version, Send For Review, Publish (Training Manager only, and it asks the
	# Minor-Edit vs Material-Change question explicitly rather than defaulting it),
	# Assign To, Retire, and Open Builder. That last one stood as a "not yet"
	# placeholder for three releases after the builder actually shipped, so anyone
	# who trusted the button never found the builder — it now routes to the page.
	"Training Course": ["public/js/training/training_course.js"],
	# v1.861.0 -- estimating B8: View / Create > Sales Invoice on a certified Pay Application. Its own
	# file beside the form script (the doctype-folder pay_application.js), which it does not touch.
	"Pay Application": ["public/js/estimating/pay_application_invoice.js"],
	# v1.931.0 -- email campaigns: the Newsletter form's campaign headline and its Approve, Stop and
	# "Send a test to me" buttons (marketing/email_campaigns/newsletter.py has the rules). v1.932.0 adds
	# Resume sending, for a campaign paused until it is approved again.
	# v1.933.0 -- the email editor: "Edit in the email editor" on the Newsletter and Email Template forms
	# opens the email-editor Desk page (marketing/page/email_editor; api/email_editor.py has the rules).
	"Newsletter": ["public/js/email_campaigns/newsletter_campaign.js", "public/js/email_editor_link.js"],
	"Email Template": ["public/js/email_editor_link.js"],
	# v1.889.0 -- the Quotes overview: View > Quotations on an Estimate opens the deal's quotations in a
	# dialog. Its own file beside the form script (the doctype-folder estimate.js, the lines editor's), which
	# it does not touch. The Opportunity and Project forms get the same panel as a section (below).
	"Estimate": ["public/js/estimating/estimate_quotes.js"],
	# training: the Evaluation form's "Record Outcome" button, which files a real
	# Training Signoff through the existing engine (evaluations.record_evaluation)
	# rather than saving a verdict on the form. In public/js like the Course script
	# above -- NOT the doctype-folder file (see the double-load note below).
	# training (Phase 6 D6): the door, on the record that says you owe a course.
	# This doctype had NO form script until v1.429.1 -- a learner could open the row
	# telling them a course is due and there was nothing on it that would take them
	# to it. Routes with frappe.set_route rather than an href: /app is a
	# website_redirect to /desk in v16, so a hand-built link costs a full reload
	# plus a hop and is not intercepted by the router.
	"Training Assignment": ["public/js/training/training_assignment.js"],
	# training (Phase 6 D9): "Preview as a learner" on one lesson. An author fixing a
	# typo in a summary had no way to see the result short of opening the whole
	# canvas and navigating back. Opens /training_preview rather than mounting a
	# player in a dialog: the draft payload is built server-side by _split_lesson
	# and no endpoint returns it as JSON, so an in-form player would mean rebuilding
	# it in JavaScript -- the ~640 lines the classic builder carried and the canvas
	# port deliberately did not.
	"Training Lesson": ["public/js/training/training_lesson.js"],
	"Training Evaluation": ["public/js/training/training_evaluation.js"],
	# training: the Submission form's "Grade" button, which files a real grade
	# through submissions.grade_submission (stamps grader, times it, mails the
	# learner) rather than a raw field edit. In public/js like the Evaluation script
	# above -- NOT the doctype-folder file (the double-load trap).
	"Training Submission": ["public/js/training/training_submission.js"],
	# training: the GCS signing key goes in through a dialog, not the field. The
	# field is a Password, which Frappe renders as a SINGLE-LINE masked input --
	# a control that cannot take a 2 KB multi-line service-account JSON by paste
	# without mangling it, and being masked it then hides the damage. Also carries
	# the Test GCS Connection action.
	"Training Settings": ["public/js/training/training_settings.js"],
	# inventory (v1.521.0): the Warehouse form's doors to the QR label print page
	# (/warehouse-labels) and to the Stock Scan page (/stock-scan) the label opens.
	# A location gets "QR Label" + "Open Stock Scan"; a group gets "Print QR Labels"
	# for everything beneath it, and (v1.831.0) "Rack QR Sheet" (/rack-qr-sheet): one
	# page per rack, each shelf's code with its position, to hang beside the rack.
	# All are www routes, so the buttons window.open them.
	"Warehouse": ["public/js/warehouse_stock_scan.js"],
	# security: the Drive service-account key goes in through a dialog, not the
	# field. It is a Password (v1.211.0, was Code and therefore cleartext), and a
	# Password renders as a single-line masked input that mangles a multi-line key
	# on paste.
	"Project Folder Google Drive Settings": ["public/js/google_drive/drive_settings.js"],
	# ER-2026-420503: an Item created inline from Asset.item_code saved fine and then
	# disappeared from the field, because asset.js filters that link on is_fixed_asset=1
	# and the Item Quick Entry dialog defaults that box to 0. This seeds the dialog --
	# and it is loaded HERE, on the Asset form only, because it subclasses the global
	# frappe.ui.form.ItemQuickEntryForm; the subclass additionally checks
	# frappe._from_link so that Item quick entries elsewhere in the same session (the
	# class stays loaded) are untouched. Also warns when Location or fixed-asset Items
	# are still empty, which is the rest of why the form looked broken.
	"Asset": ["public/js/asset_management/asset_form.js"],
	"Opportunity": [
		"public/js/opportunity.js",
		"public/js/crm_enhancements/opportunity.js",
		"public/js/party_naming_advisor.js",
		"public/js/global_enhancements/unified_tab_controller.js",
		# primary_contact.js binds five doctypes but was listed under "Lead" only, so
		# on the other four it ran only if the user had opened a Lead earlier in the
		# same session. Listed on all five now (v1.198.0).
		"public/js/global_enhancements/primary_contact.js",
		"project_enhancements/doctype/opportunity/opportunity.js",
		"public/js/crm_enhancements/opportunity_migrated_scripts.js",
		# handoff_meeting_dialog.js is NOT listed here: it moved into
		# erpnext_enhancements.bundle.js (app_include_js) in v1.263.0, because the
		# Closed-Won prompt now opens it from the Kanban board and the list view
		# too. Global load also retires the load-order pairing this entry used to
		# carry.
		"public/js/crm_enhancements/opportunity_handoff.js",
		"public/js/contracts.js",
		"public/js/global_enhancements/drive_folder_button.js",
		# v1.832.0 -- estimating: Create > Estimate opens a new Estimate for this deal, for the
		# roles that may create one; View > Estimates lists the deal's estimates.
		"public/js/estimating/opportunity_estimate.js",
		# v1.889.0 -- the Budget tab's Quotations section: every quotation of the deal, sent or not, and
		# the customer's answer. Read-only, drawn into an HTML field. See estimating/quotes_overview.py.
		"public/js/estimating/opportunity_quotes.js",
	],
	"Communication": ["public/js/communication.js"],
	"Project": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/project_merge.js",
		"public/js/project_enhancements.js",
		"public/js/project.js",
		"public/js/party_naming_advisor.js",
		"public/js/global_enhancements/unified_tab_controller.js",
		"public/js/global_enhancements/primary_contact.js",
		"project_enhancements/doctype/project/project.js",
		# v1.807.0 -- Supplier Returns: the launcher the Procurement Tracker's Return buttons call
		# (erpnext_enhancements.supplier_return.start). See the Purchase Receipt entry below.
		"public/js/supplier_return_start.js",
		# The Scope tab's Tasks Tree (custom_tasks_html): mounts the TaskTreeManager
		# class that erpnext_enhancements.bundle.js ships, and falls back to the raw
		# /assets path only when the bundle lacks it (v1.777.0). The tree's own
		# dialogs (Add task, Add from template, Delete selected) call api/scope_tasks.py.
		"public/js/project_enhancements/project_form_script.js",
		"public/js/project_enhancements/project_brief.js",
		"public/js/project_migrated_scripts.js",
		# step 7 ("Hold Project Launch Meeting") opens the shared meeting dialog,
		# which now loads globally from erpnext_enhancements.bundle.js — see the
		# Opportunity entry above.
		"public/js/project_enhancements/process_steps.js",
		"public/js/contracts.js",
		# The Contract button at the top of the Scope tab (v1.783.0, the operations manager
		# 2026-11-03): one contract opens the Contract Builder's review step, several
		# a picker, none a confirm and the Builder's start screen with this project
		# filled in. It replaced the Contracts tab (v1.181.0–v1.782.x), whose two
		# Custom Fields patches/remove_contracts_tabs deletes.
		"public/js/project_enhancements/contract_button.js",
		"public/js/global_enhancements/drive_folder_button.js",
		# v1.888.0 -- the Details tab's Add Project Files button (custom_btn_add_project_files): a
		# phone-friendly dialog (several files, camera photo or video) that sends each file to the
		# project's Google Drive folder first and leaves a link-only File on the Project, through
		# google_drive/project_files.py. Self-contained: it needs nothing from a bundle.
		"public/js/project_enhancements/project_files_upload.js",
		# v1.889.0 -- the Budget tab's Quotations section on a Project: the quotations of its deal and
		# estimates, sent or not, and the customer's answer. Read-only. See estimating/quotes_overview.py.
		"public/js/estimating/project_quotes.js",
		# Schedule tab Gantt (custom_gantt_chart_html): read-only embed of the
		# reusable Gantt widget (erpnext_enhancements.gantt.mount — see
		# public/js/gantt_widget/). Replaces the legacy frappe-gantt renderer
		# that lived in project_enhancements/doctype/project/project.js.
		"public/js/project_enhancements/project_gantt_widget.js",
		# event rentals (v1.562.0): while a live Rental Booking holds this Project, its
		# delivery/setup/event/take-down fields are read-only with a banner naming the
		# booking -- the booking owns the schedule and mirrors it here, so an edit made on
		# the Project would be overwritten by the booking's next save. Also offers
		# Create > Rental Booking on an Events project.
		"public/js/asset_management/project_rental.js",
		# Budget tab "Pick Routing Map" button (custom_btn_pick_routing_map):
		# every supplier with material still to collect, in drive-time order out
		# of the shop. Backed by api/pickup_routing.py.
		"public/js/project_enhancements/pick_routing_map.js",
		# quality (WI-075 sub-phase I): which inspection milestones have come round on this
		# project, and what is in the way. Shows EVERY milestone, not only the due ones -- a
		# list of just what is due loses "why has that one not come round" and "why is that one
		# not showing at all". Two of its states are findings rather than statuses: `blocked`
		# (due, and nobody has written the checklist) and `unknown` (the build status is not a
		# recognised option, so due-ness is not knowable). Generates nothing.
		"public/js/quality/project_inspections.js",
		# custom pages S5b (v1.667.0): Open in Planner (its own button since v1.779.0), the planner filtered to
		# this project (it reads `project` from frappe.route_options). Only for those whose
		# roles open the page.
		"public/js/project_enhancements/project_planner_link.js",
	],
	"Master Project": ["public/js/global_enhancements/unified_tab_controller.js"],
	# Reading a contract on screen — the template's language with the data
	# filled in. Loaded on the two forms that offer it (Preview Contract on the
	# agreement itself, View Agreement on the operational maintenance contract).
	"Project Contract": ["public/js/project_enhancements/contract_viewer.js"],
	"Sapphire Maintenance Contract": ["public/js/project_enhancements/contract_viewer.js"],
	# sapphire_maintenance (v1.778.0): the New Service Call intake dialog, which the Service Call
	# form opens over itself when it is new and empty (the workspace's "New Service Call" shortcut
	# and the list's "+ Add" both land there). One screen that makes the Address, the Opportunity at
	# its first status, the Service project on the three-task template and the Service Call. The
	# form's own buttons are in the doctype folder's service_call.js.
	"Service Call": ["public/js/sapphire_maintenance/service_call_intake.js"],
	# NOTE: the custom Comments App is now mounted globally by comments_auto.js
	# (see app_include_js + COMMENT_APP_DOCTYPES). Doctypes that only needed the
	# comments tab no longer require a doctype_js entry; the entries below keep
	# only their non-comments form scripts.
	"Item": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/item.js",
		# v1.337.0 -- the naming advisor. Advisory only: a headline on refresh (record-only
		# checks, no corpus read) plus two on-demand buttons; nothing in the script blocks a
		# save. From 2026-10-01 (POL-0602; shipped in v1.532.0) the server refuses a NEW Item
		# for two of its findings only --
		# see the "Item" doc_event (inventory_enhancements.item_naming_guard).
		"public/js/item_naming_advisor.js",
		# v1.758.0 -- the Pump Curves panel (this Item's Pump Curve records, charted, with
		# "New Pump Curve") and the legacy custom_pump_curve chart.
		"public/js/water_engineering/pump_curve_chart.js",
		# v1.726.0 -- "Find suppliers": opens the Find a Supplier page on this Item (shared with PO).
		"public/js/supplier_finder_buttons.js",
		# v1.818.0 -- "Show on map": opens the Warehouse Map page with this Item lit up.
		"public/js/warehouse_map_links.js",
		# v1.754.0 -- Actions > "Turn on Maintain Stock" for an Item ERPNext's form refuses to
		# switch: shows each safety check, then a confirm calls api.maintain_stock.turn_on.
		# Also steps in on Save when the box was ticked on such an Item, before ERPNext's refusal.
		"public/js/item_maintain_stock.js",
	],
	# water_engineering: shared fountain "design canvas" renderer (window.WaterFountain),
	# used by the design form's live dashboard; loaded before the auto-loaded form script.
	"Water Feature Design": ["public/js/water_engineering/fountain_canvas.js"],
	# v1.758.0 -- the Fountain Designer catalog editor: the same script as on Item draws the
	# head-vs-flow chart and the Generic-estimate banner on a Pump Curve, and display height
	# and flow vs head on a Nozzle Profile. It registers its handlers once per session.
	"Pump Curve": ["public/js/water_engineering/pump_curve_chart.js"],
	"Nozzle Profile": ["public/js/water_engineering/pump_curve_chart.js"],
	"Process Document": ["public/js/process_document.js"],
	"Employee": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/employee.js",
		"public/js/device_management/employee_devices.js",
		# training: "how is this person doing?" -- the question a manager arrives
		# with, which every other training surface answered about a course, a cohort
		# or the whole org. Manager-gated and drawn only when the Employee has a
		# user_id, because training records belong to a User.
		"public/js/training/employee_training.js",
	],
	# "Account" (the chart of accounts) carried vue.global.js + comments.js + account.js until
	# v1.799.1, to mount the Comments App into its custom_comments_field. That tab reached the
	# chart-of-accounts DocType by mistake on 2026-04-20 along with the Customer's Primary
	# Contact section; the UI field audit hid all nine fields, so there is nothing to mount.
	"Customer": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/customer.js",
		"public/js/global_enhancements/unified_tab_controller.js",
		"public/js/global_enhancements/primary_contact.js",
		"public/js/global_enhancements/drive_folder_button.js",
		"public/js/stripe_payments/customer_autopay.js",
		# The Contract button in the page head (v1.783.0): the agreements this
		# customer is a party to, through the same picker and Builder route as the
		# Project form's. Replaced the Contracts tab of v1.182.0.
		"public/js/project_enhancements/contract_button.js",
		# training: "are the people who operate this client's fountain trained?" --
		# completions with expiry computed against today. The endpoint answering it
		# had no caller until v1.334.0.
		"public/js/training/training_customer_view.js",
		# Email campaigns (v1.932.0): the Campaigns panel, one line per campaign email the Account's
		# Contacts were sent, from the Campaign Recipient log. The same file is listed on Contact
		# and Lead and registers its handlers once (recipients.history answers it).
		"public/js/email_campaigns/campaign_history.js",
	],
	"Timesheet": ["public/js/vue.global.js", "public/js/comments.js", "public/js/timesheet.js"],
	"Sales Order": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/sales_order_enhancements.js",
		# v1.828.0 -- product_fulfillment: Make Work Orders on a submitted order with configured
		# product lines (the same plan its on_submit hook runs; never builds twice).
		"public/js/product_fulfillment/sales_order.js",
	],
	# v1.828.0 -- product_fulfillment: the Build Checklist button and progress headline on a
	# configured product's Work Order; Print Label and Start Test on a product unit's serial
	# number; the builder beside Inspected By on its test; the QC gate's verdict on a Delivery Note.
	"Work Order": ["public/js/product_fulfillment/work_order.js"],
	"Serial No": ["public/js/product_fulfillment/serial_no.js"],
	"Quality Inspection": ["public/js/product_fulfillment/quality_inspection.js"],
	"Delivery Note": ["public/js/product_fulfillment/delivery_note.js"],
	"Task": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/task_enhancements.js",
		"task_enhancements/doctype/task/task.js",
	],
	"Travel Trip": ["public/js/travel_trip.js", "public/js/travel/travel_trip_map.js"],
	"Call Log": ["public/js/call_log.js"],
	"Purchase Order": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/procurement_links.js",
		"public/js/purchase_order_project.js",
		# Receive Items (ER-2026-458194): what arrived on a submitted order becomes a real
		# Purchase Receipt through api/procurement.receive_items, so received_qty, the
		# status pill and the Order Stage all move on their own.
		"public/js/po_receive_items.js",
		# v1.860.0 -- Change Price or Warehouse (ER-2026-1360779): a submitted order's line rate and
		# target warehouse, each read-only with the reason when it can't change (billed, received,
		# drop-shipped). api/po_line_edit.py: a rate goes through ERPNext's own Update Items, a move
		# saves the order the way Update Items does and recounts the Bin at both places.
		"public/js/po_line_edit.js",
		# v1.726.0 -- "Find suppliers": who else sells this order's items (Find a Supplier page).
		"public/js/supplier_finder_buttons.js",
		# v1.807.0 -- Supplier Returns: Create > Return to Supplier, once something was received.
		"public/js/supplier_return_start.js",
		# v1.819.0 -- package tracking (ER-2026-1333277): a banner at the top of the order with each
		# tracking number, the carrier's status and estimated arrival beside the purchaser's own date,
		# Add tracking number and Refresh (api/package_tracking.py). Draws nothing while the master switch is
		# off; a canceled order's packages read-only; on an order with none, only a small Add button while a
		# package can still be on its way. A plain script, not a bundle, so it needs no level guard; it never
		# writes frm.doc, so the form never turns "Not Saved".
		"public/js/po_package_tracking.js",
		# v1.936.0 -- supplier turnaround (ER-2026-1368785): on a draft order with a supplier, the Supplier
		# field's help line gives the supplier's median days from PO Date to delivery and how many orders
		# fully received in the last 12 months it rests on (api/supplier_turnaround.py), to set Required By
		# and the Expected Delivery Date from. Fills in no date and never writes frm.doc; the field's help
		# line, not the dashboard headline purchase_order_project.js already uses.
		"public/js/po_supplier_turnaround.js",
	],
	# v1.807.0 -- Supplier Returns (the operations manager, 2026-11-12). One file under five doctypes: Create >
	# Return to Supplier on a submitted receipt (the ticked rows, or every line that can still go
	# back) and on an order, and a line at the top of a Purchase Return, Debit Note, replacement
	# receipt or refund payment naming the Supplier Return it belongs to. The standard doctypes
	# gain no Custom Field: the link is kept on the Supplier Return and their forms ask for it
	# (api/supplier_returns.linked). The file registers behind one flag, so being evaluated once
	# per doctype changes nothing. Purchase Receipt had no doctype_js entry before this.
	"Purchase Receipt": ["public/js/supplier_return_start.js"],
	"Material Request": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/procurement_links.js",
		"public/js/po_creation_guard.js",
	],
	"Supplier": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/global_enhancements/unified_tab_controller.js",
		"public/js/global_enhancements/primary_contact.js",
		"public/js/contracts.js",
		# procurement: the "Pick Sheet" toolbar button — every open job's material
		# still sitting at THIS vendor's counter, so a crew driving there clears it
		# in one trip instead of one trip per project. The map file must load first:
		# it owns the dialog, the optimiser and the printed sheet, and exports the
		# launcher the button calls on `erpnext_enhancements.pick_routing`. Same file
		# as the Project button — one implementation, two scopes, deliberately not
		# forked, because two sheets that disagree about whether a PO is outstanding
		# is the failure docs/pick-routing-map-po-details.md was written to avoid.
		"public/js/project_enhancements/pick_routing_map.js",
		"public/js/procurement/supplier_pick_sheet.js",
	],
	"Lead": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/lead.js",
		# primary_contact.js is not listed here since v1.799.1: Lead's primary_contact set
		# (0 of 227 leads filled) is hidden by the UI field audit, so there is no field
		# for it to fill.
		# Email campaigns (v1.932.0): the Campaigns panel (see Customer).
		"public/js/email_campaigns/campaign_history.js",
	],
	"Contact": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"public/js/contact.js",
		"public/js/global_enhancements/unified_tab_controller.js",
		# training: grant/revoke a client contact's portal login. training/portal.py
		# has held the whole flow since v1.215.0 with no caller at all, so the only
		# way to put a client on the portal was to build the User by hand and
		# remember the role -- the sequence that module exists to stop.
		"public/js/training/training_portal_access.js",
		# portals step 1: "Invite to customer portal" (Portal group). Shown to System, Sales and
		# Accounts Managers on a Contact linked to a Customer; the server refuses until a System
		# Manager ticks Portal Access Settings > Invitations Open. See portals/invite.py.
		# portals S1: also "Invite to supplier portal" on a Contact linked to a Supplier (System,
		# Purchase and Accounts Managers), and "Invite to portal" on one linked to both.
		"public/js/portals/contact_portal_invite.js",
		# Email campaigns (v1.932.0): the Campaigns panel (see Customer).
		"public/js/email_campaigns/campaign_history.js",
	],
	"Address": [
		"public/js/vue.global.js",
		"public/js/comments.js",
		"project_enhancements/doctype/address/address.js",
		# v1.339.0 -- the party-naming advisor, bound to Project, Opportunity and Address.
		# Advisory only: a headline on refresh from a record-only check (no corpus read) and
		# a 'Why?' button. There is deliberately no validate hook on any of the three -- 487
		# of 858 Opportunity Names carry no separator, so anything that blocked a save
		# would fire constantly on records that predate the rule. (v1.737.1: the Opportunity
		# check reads the Opportunity Name, custom_opportunity_name, not ERPNext's `title`.)
		"public/js/party_naming_advisor.js",
	],
	# NOT listed here, on purpose: this app's OWN DocTypes' form scripts. Frappe loads
	# `<module>/doctype/<name>/<name>.js` on its own (FormMeta.add_code, v16) and then
	# appends every doctype_js entry to the SAME string with no dedupe, so listing that
	# file here evaluates it twice inside one Function body. Duplicate `function`
	# declarations survive that; a top-level `const` is a SyntaxError and the form loses
	# every button (Plaid Banking Settings shipped that way; so did its predecessor).
	# tests/test_hooks_integrity.py fails the build on such an entry. This hook is for
	# scripts under public/ and for scripts bound to erpnext's / frappe's DocTypes
	# (Managed Device, QuickBooks Online Settings and Plaid Banking Settings are
	# therefore absent -- their scripts sit in their doctype folders and load anyway).
	# accounting_intake
	"Document Intake": "public/js/accounting_intake/document_intake.js",
	# quickbooks_online write-back button (intake-created PI / Payment Entry)
	# v1.807.0 -- and supplier_return_start.js, which says which Supplier Return a Debit Note or
	# a refund payment belongs to (see the Purchase Receipt entry above).
	"Purchase Invoice": [
		"public/js/quickbooks_online/qbo_writeback_button.js",
		"public/js/supplier_return_start.js",
	],
	"Payment Entry": [
		"public/js/quickbooks_online/qbo_writeback_button.js",
		"public/js/supplier_return_start.js",
	],
	# stripe_payments
	"Stripe Payments Settings": "public/js/stripe_payments/stripe_payments_settings.js",
	# v1.861.0 -- estimating B8 adds the second file: the Desk's Cancel All dialog on a Sales Invoice leaves
	# its Pay Application alone (canceling the invoice is accounting's call; the application stays certified).
	# One key, two files: a second "Sales Invoice" key would silently replace the first.
	"Sales Invoice": [
		"public/js/stripe_payments/sales_invoice_pay_button.js",
		"public/js/estimating/sales_invoice_pay_application.js",
	],
	"Stripe Payment": "public/js/stripe_payments/stripe_payment.js",
	# plaid_banking: no entry. The Test / Refresh / "Map Plaid accounts" buttons live in
	# plaid_banking/doctype/plaid_banking_settings/plaid_banking_settings.js, which Frappe
	# auto-loads (see above). Linking a bank is the native ERPNext flow (Plaid Settings ->
	# "Link a new bank account"; Bank -> "Refresh Plaid Link"); nothing of ours touches
	# Plaid Link, and nothing of ours may be keyed "Plaid Settings": that name is
	# erpnext's, and this app shipping a DocType under it overwrote the native record
	# (patches/rename_plaid_settings_doctype).
	# fountain_move — triage actions (retry / spam) and jump-to-created-record
	"Fountain Move Request": "public/js/crm_enhancements/fountain_move_request.js",
	"Fountain Move Invite": "public/js/crm_enhancements/fountain_move_invite.js",
	# quality (WI-075 sub-phase G): the Acknowledge button on a Critical non-conformance, and
	# who is still silent. Keyed here because `Non Conformance` is ERPNext's DocType -- the
	# Quality DocTypes this app OWNS must never appear in this dict, since frappe already loads
	# <module>/doctype/<name>/<name>.js and doctype_js appends to the same string with no
	# dedupe, so a top-level `const` becomes a SyntaxError and the form loses every button.
	"Non Conformance": "public/js/quality/non_conformance.js",
	# knowledge_base (WI-080 PR 3, v1.555.0): the review buttons -- Submit for Review, Approve and
	# Publish, Request Changes, Withdraw, Discard, View Changes on a version; Start Revision,
	# Confirm Still Accurate, Retire on an article. Each form shows exactly the buttons the server
	# would let this person press now, from __onload.kb, which the controllers' onload fills with
	# the same workflow.*_problems the endpoints (api/knowledge_base.py) refuse with. In public/js,
	# not the doctype folders, and those folders hold no .js, so neither is loaded twice (the
	# double-load note above).
	"Knowledge Article Version": "public/js/knowledge_base/knowledge_article_version.js",
	"Knowledge Article": "public/js/knowledge_base/knowledge_article.js",
	# knowledge_base reference library (2026-11-25): the Knowledge Source form's Fetch again and Open
	# link buttons, its reading indicator, and the line saying a source is reference material, not
	# approved knowledge. The doctype folder holds no .js (the double-load note above).
	"Knowledge Source": "public/js/knowledge_base/knowledge_source.js",
	# v1.923.0 -- the staff email signature (email_library.py, option S1 of
	# docs/email-templates-plan.md): an Email signature button on the person's own User form that
	# draws the house signature from their User and Employee records, lets them fill a missing phone
	# or title, and copies it for Gmail or saves it as their ERPNext email_signature. Wrapped in an
	# IIFE with no top-level const, because doctype_js concatenates every app's User script.
	"User": "public/js/user_email_signature.js",
}

doctype_list_js = {
	"Opportunity": [
		"public/js/opportunity_list.js",
		"public/js/crm_enhancements/opportunity_list.js",
		"public/js/crm_enhancements/opportunity_kanban_totals.js",
	],
	# supplier_list.js also carries the "Pick Sheet" bulk action (tick several
	# vendors, get one run across all of them), so the map file it calls into has
	# to load on the LIST as well as on the form — doctype_js does not reach list
	# views, and the launcher lives in that file.
	"Supplier": [
		"public/js/project_enhancements/pick_routing_map.js",
		"public/js/global_enhancements/supplier_list.js",
	],
	"Task": "public/js/project_enhancements/task_gantt.js",
	# training (WI-072) — the moment somebody decides to build a course. "New" gives
	# an empty form and asks the author to invent the content and the shape at the
	# same time, which is where authoring stops for most people. This adds two ways
	# in beside it: start from a shape, or draft it with AI. Both land on the same
	# unpublished Draft behind the same review gate.
	"Training Course": "public/js/training/training_course_list.js",
	# training (Phase 6 D6): "Open training", plus a real indicator per status.
	# permission_query_conditions already scopes this list to the learner's own
	# rows, so for the fifteen people holding Training Learner this list IS "what
	# I owe" -- which is why the learner workspace links straight at it.
	"Training Assignment": "public/js/training/training_assignment_list.js",
	"File": "public/js/global_enhancements/file_list.js",
	"Item": "public/js/item_list.js",
	# procurement — the Order Stage pill: a real colour per stage (frappe's
	# guess_colour() matches none of the seven names, so all seven came out grey),
	# click-to-change from the row, and a bulk "Set Order Stage" action. EXTENDS
	# erpnext's own purchase_order_list.js rather than replacing it.
	"Purchase Order": "public/js/purchase_order_list.js",
	"Call Log": "public/js/global_enhancements/call_log_list.js",
	"Document Intake": "public/js/accounting_intake/document_intake_list.js",
	# fountain_move — "Send Intake Link" / "Copy Public Link" + status indicators
	"Fountain Move Request": "public/js/crm_enhancements/fountain_move_request_list.js",
	# travel_management — "+ Add Travel Trip" opens the Plan a Trip page (the
	# step-by-step entry, travel_management/page/plan_a_trip) instead of a blank
	# form, via frappe's own listview_settings.primary_action hook.
	"Travel Trip": "public/js/travel/travel_trip_list.js",
	# "Signed copy" on each Signed row (v1.744.0). The button itself is the doctype's own
	# project_contract_list.js, which frappe loads unasked; the shared opener it calls is in the
	# contract viewer, which doctype_js does not reach on a list.
	"Project Contract": "public/js/project_enhancements/contract_viewer.js",
}
doctype_calendar_js = {
	"Asset Booking": "public/js/asset_booking_calendar.js",
	"Travel Trip": "public/js/travel_trip_calendar.js",
}
doctype_css = {
	"Opportunity": "public/css/global_enhancements/horizontal_scroll.css",
}

# Extend (not replace) a core controller; frappe mixes these in ahead of the class, and of
# ERPNext's own extensions, so each defers to the next through super().
extend_doctype_class = {
	# An Address a staff user creates without a link is never filed under that user's own
	# Contact links (frappe Address.link_address's fallback). Portal users keep it. v1.575.0,
	# contacts_ux.AddressLinkGuard. (Since v1.869.0 a portal user cannot create an Address at all:
	# portals.parties.has_permission.)
	"Address": ["erpnext_enhancements.contacts_ux.AddressLinkGuard"],
	# Email campaigns (v1.931.0): the newsletter app's Newsletter sends paced, per person, with
	# one-click unsubscribe, and only after a Marketing Manager approves it. An extension, not an
	# override, so this app never imports the newsletter app; a site without it never loads this.
	"Newsletter": ["erpnext_enhancements.marketing.email_campaigns.newsletter.CampaignNewsletter"],
}

# Email campaigns (v1.931.0): adds List-Unsubscribe and List-Unsubscribe-Post (RFC 8058) to a campaign
# email. frappe's email_headers cannot: it puts "X-" in front of every name. Acts only on an email
# the campaign sender flagged for exactly one recipient, with no Cc or Bcc; every other email passes
# untouched. frappe runs this for every email the site sends, so it lives in a module that imports
# only frappe and the pure rules (v1.932.0): an import error there would stop every invoice and
# password reset, not just campaigns.
make_email_body_message = ["erpnext_enhancements.marketing.email_campaigns.headers.add_list_unsubscribe"]

# Override standard doctype classes (from task_enhancements)
override_doctype_class = {
	"Task": "erpnext_enhancements.task_enhancements.doctype.task.task.Task",
	# quality (WI-075 sub-phase E). NOT an optimisation -- a precondition, and it must never be
	# separated from the `Quality Action-status-options` Property Setter that ships with it.
	# ERPNext's entire QualityAction controller is one line:
	#     self.status = "Open" if any([d.status == "Open" for d in self.resolutions]) else "Completed"
	# Two consequences. `any([])` is False, so an action with NO resolution rows -- which is
	# exactly what a punch-list item is -- saves as Completed, and every punch item would be
	# born closed. And once the Property Setter replaces Open/Completed with the five-state
	# lifecycle, that line writes a literal the field no longer offers, so _validate_selects
	# raises on EVERY save of the doctype, not only on ones this app makes. See ADR-0012.
	"Quality Action": "erpnext_enhancements.quality.overrides.quality_action.QualityAction",
}

doc_events = {
	# Form kit P2-B: every new or edited phone, email, website and address part in a field the
	# registry names (utils/normalize_fields.py) is stored in its one form -- +18015550100,
	# lowercase email, https:// website, USPS state -- on the save that writes it. "*" because
	# the registry spans ~40 doctypes; Frappe v16's Document.hook composes doc_events[doctype]
	# and then doc_events["*"] for the same event, so this runs after any doctype-specific
	# before_validate and returns on one set lookup for every doctype it does not cover.
	# before_validate because it is the last event before validate on a save -- and Frappe runs
	# it only for save and submit, never update-after-submit or cancel. The handler also checks
	# docstatus 0 itself: a submitted record is never rewritten. A value it cannot normalize is
	# left as typed, never rejected; it never raises. Kill switch, live, no deploy:
	# `bench --site <site> set-config disable_value_normalization 1` (also turns off the Desk
	# phone display, via boot). See docs/data-normalization.md.
	"*": {
		"before_validate": "erpnext_enhancements.utils.normalize_hook.normalize_doc",
		# My Work (WI-081): a cancelled document's open assignments are cancelled with it,
		# whatever its doctype. Returns on one indexed ToDo query for a document with none.
		"on_cancel": "erpnext_enhancements.task_enhancements.auto_close.on_cancel",
	},
	# My Work (WI-081 Phase 1): an assignment closes itself when its record finishes. The
	# finished states, and why "Closed Won" and "Pending Review" are not among them, are
	# task_enhancements/assignments.FINISHED_STATES; each doctype there has this on_change
	# (Task, Opportunity, Project, Lead, Customer, Purchase Order and Sapphire Maintenance Record
	# carry it inside their own blocks below). on_change rather than on_update because v16 runs
	# it after a save, a submit, an update-after-submit AND a db_set, with the before-image
	# loaded -- and ERPNext moves a PO or Material Request to Completed/Received with
	# set_status(update=True), a db_set that fires no on_update. Only the change INTO a finished
	# state closes anything, so an assignment made on an already-finished record survives. Closes
	# through the ToDo controller (timeline line, _assign rebuilt), without assign_to's "your
	# assignment was removed" notification. Never raises. See task_enhancements/auto_close.py.
	"Material Request": {
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	# Email campaigns (v1.932.0): who added someone to an Email Group cannot change. A campaign's
	# approver may not be anyone who added or last changed people in its groups (approval, Start
	# sending and every sending run check it), and frappe writes `owner` from the request on an
	# update, so an adder could hand the row to a colleague and be gone from it.
	"Email Group Member": {
		"validate": "erpnext_enhancements.marketing.email_campaigns.audiences.keep_member_owner",
	},
	# Email campaigns (v1.932.0): an Email Group a campaign not yet finished sends to, or an audience
	# fills, is never renamed or merged. A merge moves every member into the other group with
	# frappe.db.set_value and no validate, so a sign-up list merged into a sending campaign's group
	# would go out with its next run, invisible to the approval and to member_editors.
	"Email Group": {
		"before_rename": "erpnext_enhancements.marketing.email_campaigns.audiences.keep_campaign_groups",
	},
	"Quotation": {
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
		# v1.827.0: a quote made ERPNext's way (Create > Quotation sets `opportunity`) also names its
		# deal in custom_source_opportunity, the field configurator quotes use instead, so the
		# Opportunity's Connections list every quote through one field. Never raises. See
		# crm_enhancements/product_sale.py.
		"validate": "erpnext_enhancements.crm_enhancements.product_sale.mirror_deal_link",
		# v1.832.0: an Estimate and the Quotation it issued Link each other, so neither could be
		# deleted. Deleting the quotation clears Estimate.quotation first (on_trash runs before the
		# link check). The Estimate's own on_trash does the other direction. See estimating/links.py.
		"on_trash": "erpnext_enhancements.estimating.links.release_quotation",
	},
	"Issue": {
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	# estimating (milestone 2): a change order on a certified pay application cannot be
	# quietly canceled; the refusal names the application, and a compensating change order is the
	# instrument. Change Order is this app's own DocType, but its controller lives in
	# project_enhancements and the rule belongs with the billing. See estimating/links.py.
	"Change Order": {
		# v1.909.0: approval changes the contract. Submitting a change order (both approvals are
		# required) applies it to the project's locked schedule of values at once: its lines add,
		# change or remove schedule lines, or a lump sum becomes a change-order row. A line taken
		# below what has been billed on it refuses the submit.
		"on_submit": "erpnext_enhancements.estimating.links.apply_approved_change_order",
		"before_cancel": "erpnext_enhancements.estimating.links.guard_change_order_cancel",
		# ...and one canceled before any certified application had it leaves every schedule of values.
		"on_cancel": "erpnext_enhancements.estimating.links.drop_canceled_change_order",
	},
	# asset_management (v1.562.0): a pending ERPNext Asset Repair on a rental-fleet fountain
	# opens an Asset Out of Service record, which blocks the fountain's rental calendar;
	# Completed returns it to service on the completion date, Cancelled returns it now.
	# on_update rather than after_insert as well, because it fires on insert too and again
	# on every status edit while the repair is still a draft. Fleet fountains only
	# (custom_rentable). Never raises -- a repair must always be saveable -- so it runs in a
	# savepoint and logs. See asset_management/out_of_service.py.
	"Asset Repair": {
		"on_update": "erpnext_enhancements.asset_management.out_of_service.on_asset_repair_change",
		"on_submit": "erpnext_enhancements.asset_management.out_of_service.on_asset_repair_change",
		"on_update_after_submit": "erpnext_enhancements.asset_management.out_of_service.on_asset_repair_change",
		"on_cancel": "erpnext_enhancements.asset_management.out_of_service.on_asset_repair_change",
	},
	# quality (WI-075 sub-phase E): a failed check becomes a Non-Conformance and a corrective
	# action. on_submit and not validate -- an inspection in progress has failures in it that
	# are about to be corrected on the spot, and raising an NCR per keystroke would make the
	# NCR list unusable. One NCR per FAILED CHECK, not per inspection, because each traces to a
	# different contracted standard and each closes separately. Never raises: losing a signed
	# inspection to protect its follow-up would be the wrong trade.
	"Project Quality Inspection": {
		# quality (WI-075 sub-phase H): warn when the template asked for a qualification the
		# inspector does not have. ADVISORY and never throws -- the company has two Senior
		# Technicians and no Masters, so a hard gate would routinely stop an inspection being
		# RECORDED rather than stop unqualified work. Gated on
		# `Quality Settings.advisory_inspector_qualification`, which ships off.
		"validate": "erpnext_enhancements.quality.inspector_advisory.warn_unqualified_inspector",
		"on_submit": "erpnext_enhancements.quality.routing.on_submit",
	},
	# quality (WI-075 sub-phase G): a Critical NCR pages the PM, Production Manager and
	# President, with an acknowledgement row per person. `on_update` and not `after_insert`,
	# because routing.py raises every NCR Minor on purpose -- severity is a judgement about
	# consequence that no checklist row carries -- so the alert has to fire on the SAVE where a
	# person decides this one is Critical. Idempotent on `custom_critical_alert_sent_on`.
	# The handler only enqueues, with enqueue_after_commit=True: `Document.hook`'s compose
	# increments frappe.db._disable_transaction_control around a doc_events handler, so it
	# cannot commit, and a worker starting before the commit would read the old severity.
	"Non Conformance": {
		"on_update": "erpnext_enhancements.quality.critical_alerts.on_ncr_update",
	},
	# quality (WI-075 sub-phase J): a period review that computes its own numbers. ERPNext
	# generates the review and copies the goal's objectives into it, then stops -- the actuals
	# are blank and somebody types a verdict. This fills them in and re-derives the verdicts,
	# then calls core's own set_status() again, because core already ran it before any actual
	# existed. Never raises: a review with Open rows and a note saying why beats a lost save.
	"Quality Review": {
		"validate": "erpnext_enhancements.quality.reviews.on_review_validate",
	},
	# quality (WI-075 sub-phase J): a project goal may only meet or exceed the company-wide
	# target for the same measure. No class override needed here, unlike Quality Action --
	# core's QualityGoal.validate is literally `pass`. Enforcement is a Quality Settings dial
	# (Off / Warn / Block) and ships on Warn.
	"Quality Goal": {
		"validate": "erpnext_enhancements.quality.reviews.on_goal_validate",
	},
	# quality (WI-075 sub-phase J): fill an empty meeting agenda from what the period actually
	# holds -- failed reviews, open Critical NCRs, reopened fixes, overdue actions. Only when the
	# agenda is empty, the same courtesy core extends to a review's objectives.
	"Quality Meeting": {
		"validate": "erpnext_enhancements.quality.reviews.on_meeting_validate",
	},
	# The `Chat Message` after_insert unread fan-out was removed in v1.426.0 with the
	# rest of the chat module (ADR 0011). It was the app's only chat doc_event.
	"Task": {
		"before_save": "erpnext_enhancements.script_migrations.task.calculate_project_elapsed_time",
		# after_insert used to sync every Task into one shared Google Calendar
		# (all tasks, everyone who could see the calendar) — removed v1.346.0 in
		# favour of nothing, deliberately: see script_migrations/task.py.
		"on_update": [
			# tasks.generate_next_task (the recurring-task clone) was first here until v1.799.1:
			# the UI field audit found custom_is_recurring 0 on every one of 8,703 tasks, so the
			# hook never fired. Its fourteen Task fields are hidden, not deleted.
			"erpnext_enhancements.project_enhancements.page.project_dashboard.project_dashboard.publish_realtime_update",
			# v1.787.0 (the operations manager, 2026-11-03): a parent task's expected start/end follow its subtasks
			# (earliest start, latest end), up every ancestor. After this save the parent and, after
			# a move, the previous parent are recomputed from the database. Written with
			# db.set_value, so no Task hook fires again. Never raises. See
			# task_enhancements/parent_dates.py. BEFORE sync_project_dates_from_tasks, which takes
			# MIN/MAX over every task of the project, parents included: the old parent must have
			# shrunk by then, or the Project's window keeps a stale wide range (review of #1418).
			"erpnext_enhancements.task_enhancements.parent_dates.on_task_update",
			"erpnext_enhancements.script_migrations.task.sync_project_dates_from_tasks",
			# Project Planner Phase 3B: a change that moves someone's bookings in the next 48 hours
			# queues one alert per person, sent after commit. Gated by Project Planner Settings
			# change_alerts (off by default); skipped during a publish, which tells people itself.
			# Best effort, never raises. See project_enhancements/planner_notices.py.
			"erpnext_enhancements.project_enhancements.planner_notices.queue_task_change",
			# Project Planner Phase 5 (P5.4): a customer-facing task's firm start date set or moved
			# -> one email to the customer, sent after commit. OFF unless Project Planner Settings
			# customer_date_confirmations is ticked. The date is persisted as "due" first, so the
			# */10 sweep re-drives a job a deploy's FLUSHDB destroyed. At most once per (task, date).
			# Never raises. See project_enhancements/customer_confirmations.py. Before crew_sync,
			# which stays last (tests/test_planner_doctypes.py).
			"erpnext_enhancements.project_enhancements.customer_confirmations.on_task_update",
			# Calendar sync (C2, v1.604.0): queue this record's Google Calendar event after commit, once
			# per record per request (a Planner publish saves many). Off unless Calendar Sync Settings
			# is switched on; skipped in import/patch/install/migrate; never raises. The job re-reads
			# the saved record, so drafts (Planner Draft Change) never reach a calendar. See
			# project_enhancements/calendar_sync/triggers.py.
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
			# Project Planner (v1.577.0): mirror the Task's crew table into ordinary assignments
			# (ToDos) so the tech digest, ToDo lists and morning briefing keep working. Adds only
			# for users newly on the crew, removes only users who were on it before this save,
			# never touches a sidebar assignee. Best effort; never raises. See crew_sync.py.
			"erpnext_enhancements.project_enhancements.crew_sync.on_task_update",
		],
		# Project Planner Phase 5 (P5.1): a Task made from a template Task (ERPNext's
		# create_task_from_template sets template_task) gets the template's hours, crew size,
		# qualifications, outdoor and customer-facing flags wherever it has none of its own. Never
		# overwrites, never copies the crew, never raises. before_insert so the values are saved in
		# the one insert and pass the Task's validate. See project_enhancements/task_templates.py.
		"before_insert": "erpnext_enhancements.project_enhancements.task_templates.copy_template_planning",
		# v1.742.0: widen the Project's expected start/end to take in this Task's four dates before
		# ERPNext's validate refuses it for falling outside them. On this site that window is DERIVED
		# from the tasks (sync_project_dates_from_tasks, on_update above, recomputes MIN/MAX after
		# every save), so the refusal contradicted itself; prod's ERPNext 16.50.0 checks exp_* and
		# act_* on every save, a dependent its reschedule pushes included. before_validate, not
		# validate: frappe runs it before the controller's validate, on insert and save. Widens only,
		# never raises. See project_enhancements/project_window.py.
		"before_validate": [
			# v1.787.0: parent dates follow the subtasks. FIRST, before the project window: a parent
			# re-derives its own dates from its subtasks, then the parent and every ancestor are
			# widened to take in this task's dates, so ERPNext's validate_parent_expected_end_date
			# (16.52.1, which refuses a child ending after its parent the moment parent_task or
			# exp_end_date changed) can never refuse a drag on the Tasks Tree. The project window
			# below then widens for the dates this hook settles on. See task_enhancements/parent_dates.py.
			"erpnext_enhancements.task_enhancements.parent_dates.before_task_validate",
			"erpnext_enhancements.project_enhancements.project_window.before_task_validate",
		],
		"on_trash": [
			"erpnext_enhancements.script_migrations.task.sync_project_dates_from_tasks",
			# Calendar sync (C2): a deleted task's event is removed (the job finds the task gone).
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		],
		# v1.787.0: a deleted subtask's parent (and its ancestors) follow the subtasks left. after_delete,
		# not on_trash: the row is gone by then, so the recompute reads the database as it will stay.
		"after_delete": "erpnext_enhancements.task_enhancements.parent_dates.after_task_delete",
		"validate": [
			# training: warn-only certification check when a task is assigned to somebody
			# lacking a current certification for the task type. Never blocks.
			"erpnext_enhancements.training.compliance.warn_uncertified_assignee",
			# Project Planner (v1.577.0): one row per person, one lead, hours rounded and never
			# negative. Reads custom_crew defensively -- doc_events fire before the field exists.
			"erpnext_enhancements.project_enhancements.crew_sync.validate_crew",
			# Project Planner Phase 4 (P4.4): one row per vehicle/asset on custom_equipment, the link
			# matching the row's type, and the label filled from the vehicle or asset (one fetch_from
			# cannot serve two links). Reads the table defensively. See planner_tracking.py.
			"erpnext_enhancements.project_enhancements.planner_tracking.validate_equipment",
			# Project Planner Phase 5 (P5.4): the customer confirmation's due date and sent stamp are
			# the database's, never the form's -- a Desk save posts read-only fields back, and a stale
			# stamp would let the sweep email the customer twice. Never raises.
			"erpnext_enhancements.project_enhancements.customer_confirmations.keep_stamps",
			# Form kit P2-A: the planner's start/end datetimes out of order warn once, never block.
			# ERPNext's own exp_*/act_* pairs are already validated by core. See utils/date_pairs.py.
			"erpnext_enhancements.utils.date_pairs.warn_out_of_order",
		],
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	"Project": {
		"before_validate": "erpnext_enhancements.sync_contact.sanitize_primary_address_link",
		"before_insert": [
			# ORDER IS LOAD-BEARING, and so is the hook itself being before_insert.
			# The gate refuses a Project whose source Opportunity is Closed Won with
			# no recorded hand-off (PRO-0204, 2026-08-06 process meeting). It cannot
			# live on `validate`: create_project_from_opportunity_background sets
			# flags.ignore_validate before inserting, so a validate hook silently
			# never runs on the path that creates most projects. before_insert
			# survives both ignore_validate and ignore_permissions.
			# It runs FIRST so a refused project never seeds its tracker rows.
			"erpnext_enhancements.process_steps.enforce_handoff_gate",
			"erpnext_enhancements.process_steps.seed_process_steps",
			# Fountain Move jobs (the operations manager, 2026-10-21): a ticked custom_is_fountain_move fills a blank
			# project_template with "Fountain Move" (and the template ticks the box; an intake
			# Opportunity ticks it too), so ERPNext's after_insert copies the move tasks in the same
			# insert. before_insert because the Opportunity path sets ignore_validate. Never raises.
			"erpnext_enhancements.project_enhancements.fountain_move_jobs.apply_on_insert",
			# Job number prefixes (v1.831.0, the operations manager 2026-11-19): a Project with no type takes its
			# template's, because the type is read ONCE, when the Project is named right after these
			# hooks, to choose SRV- (Service), EVT- (Events) or PRJ- (the Document Naming Rules
			# patches/seed_job_prefix_naming_rules seeds). After apply_on_insert, which may fill the
			# template. Only fills a blank, never raises. See project_enhancements/job_prefixes.py.
			"erpnext_enhancements.project_enhancements.job_prefixes.fill_type_from_template",
		],
		"after_insert": [
			"erpnext_enhancements.process_steps.announce_seeded_steps",
			# Project ID (v1.816.4): the Project's name in custom_project_id, for a Project created
			# with flags.ignore_validate (the Opportunity hand-off job), where the validate entry
			# below never runs. Never raises. See project_enhancements/project_id.py.
			"erpnext_enhancements.project_enhancements.project_id.ensure_on_insert",
			# v1.887.0: a Project made with its Opportunity named (the Create Project job, or by
			# hand from the Opportunity's Connections) gets the deal's comments and CRM notes on
			# its timeline, each by its own author at its own time, never twice and without
			# re-sending an @mention. Never raises. See crm_enhancements/comment_copy.py.
			"erpnext_enhancements.crm_enhancements.comment_copy.copy_on_project_insert",
		],
		# Project ID (v1.816.4): a renamed Project's custom_project_id follows at once.
		"after_rename": "erpnext_enhancements.project_enhancements.project_id.follow_rename",
		# WI-075 sub-phase M. Derives the per-category budget rollup and, when category lines
		# exist, the project total from them. It does nothing and costs nothing on a project with
		# no budget lines, which is every project on prod today. Appended into THIS dict rather
		# than added as a second "Project" key: hooks.py is one dict literal and a repeated key
		# silently discards the earlier value, which here would drop the hand-off gate.
		#
		# `validate` and not `before_validate`: frappe skips validate AND before_save when
		# `flags.ignore_validate` is set, which create_project_from_opportunity_background does.
		# That path creates no budget lines, so there is nothing to roll up; every save that
		# edits a budget line is an ordinary Desk save where validate runs.
		"validate": [
			"erpnext_enhancements.project_enhancements.budget_rollup.on_project_validate",
			# Form kit P2-A: the Requested Start/End Dates and the event schedule out of order warn
			# once, never block. ERPNext's expected_*/actual_* pairs are validated by core.
			# See utils/date_pairs.py.
			"erpnext_enhancements.utils.date_pairs.warn_out_of_order",
			# Project ID (v1.816.4): every save carries the Project's own name in custom_project_id,
			# which the report "Active Projects w/ TL and PM" shows. Never raises.
			"erpnext_enhancements.project_enhancements.project_id.ensure_project_id",
			# v1.833.0: custom_drive_folder_id changes only through the Drive integration (which
			# writes it with db.set_value / db_set), a System Manager, or server code that sets
			# doc.flags.drive_folder_update. A save carrying another folder is refused; one
			# carrying it empty keeps the stored folder; a new record keeps none. Same entry on
			# Opportunity and Customer. See google_drive/folder_link_guard.py.
			"erpnext_enhancements.google_drive.folder_link_guard.guard_drive_folder_link",
			# v1.887.0: a new or changed Opportunity link must name a deal the person saving can
			# read. The comment and attachment copies run as whoever saves, so a link planted by
			# someone who cannot read the deal would copy its notes and files on the next save by
			# someone who can. A stored link passes untouched. See crm_enhancements/comment_copy.py.
			"erpnext_enhancements.crm_enhancements.comment_copy.guard_opportunity_link",
		],
		"before_save": [
			"erpnext_enhancements.script_migrations.project.remove_open_status",
			"erpnext_enhancements.status_alerts.stamp_payment_received_date",
			# must run after stamp_payment_received_date: the Payment Received
			# anchor consumes the stamped date
			"erpnext_enhancements.process_steps.sync_process_steps",
		],
		"on_update": [
			"erpnext_enhancements.sync_contact.sync_from_main_doc",
			"erpnext_enhancements.project_enhancements.page.project_dashboard.project_dashboard.publish_realtime_update",
			"erpnext_enhancements.status_alerts.notify_payment_received",
			"erpnext_enhancements.process_steps.notify_step_transitions",
			# Copy Opportunity/Lead attachments onto the Project. This was wired to
			# `after_save`, which Frappe never dispatches server-side, so it had never run
			# — Opportunity→Project conversions silently carried no files across. `on_update`
			# fires on the conversion insert AND on later saves. utils/attachment_copies decides
			# what to copy: nothing the Project already holds (same URL or name) and one of
			# each file the sources repeat. The creation job asks the same rule, a moment after
			# this runs inside its insert; until v1.749.1 each file arrived twice (four times
			# when the Opportunity held it twice). patches/dedupe_project_attachment_rows.
			"erpnext_enhancements.project_enhancements.sync_attachments_from_opportunity",
			# workforce (v1.480.0): geocode the project's site when its address text
			# changed or it has no coordinates yet, so the Time Kiosk can tell an
			# off-site clock-in. The site is the typed address, else the Primary Address,
			# else the Customer / Lead Address (the Primary Address since v1.883.0: a
			# Project made from an Opportunity holds only that one). Only ENQUEUES (Google is a third-party call and a
			# Project save must not wait on it), after commit so the worker reads the
			# saved address. Every custom-field read is getattr-guarded; never raises.
			"erpnext_enhancements.workforce.sites.on_project_update",
			# Calendar sync (C2, v1.604.0): a changed name, status, type or address changes what its
			# tasks' and visits' events say. Queues one job for the project after commit, only when one
			# of those fields changed; off unless Calendar Sync Settings is on; never raises.
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_project_change",
		],
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	"Master Project": {
		"before_validate": "erpnext_enhancements.sync_contact.sanitize_primary_address_link",
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
	},
	"Address": {
		"before_save": [
			"erpnext_enhancements.script_migrations.address.set_full_address",
			# Latitude/longitude are user-editable (v1.207.0) and every map trusts
			# them over the address text, so they are gated on the way in: half a
			# pair saves cleanly and then reads as "no point" everywhere.
			"erpnext_enhancements.script_migrations.address.validate_coordinates",
		],
		# portals (v1.869.0): a portal account never writes an Address (it could have pointed one of
		# its own at any Customer); the has_permission hook is the first wall. See portals/parties.py.
		"validate": "erpnext_enhancements.portals.parties.refuse_portal_writes",
		# workforce (v1.886.0): an Address whose text changed re-geocodes the active Projects that
		# link it (Primary or Customer / Lead Address, no typed address, no Manual point). The
		# Project's own save hook keys a linked site on the Address's name, so putting a wrong
		# street right on the Address left the Project on the old point, and the Time Kiosk judged
		# clock-ins at the real site against it. Only ENQUEUES, after commit, at most 50 per save;
		# the daily backfill re-drives what a deploy's queue flush destroys. Never raises.
		"on_update": "erpnext_enhancements.workforce.sites.on_address_update",
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
	},
	"Communication": {
		# Customer email capture (Gmail add-on): frappe's own validate links every Contact whose
		# Contact Email matches an address, and that Contact's Account, staff Contacts included.
		# before_validate notes a captured email's links as they stand (stored, plus any a person
		# added on the form); validate then puts them back after frappe's, or on insert and move
		# sets exactly the Account, Contacts and record capture chose. Both return at once for
		# anything that is not captured email; never raise on a site without the Captured Email table.
		"before_validate": "erpnext_enhancements.crm_enhancements.email_capture.on_communication_before_validate",
		"validate": "erpnext_enhancements.crm_enhancements.email_capture.on_communication_validate",
		# Deleting a captured email deletes its Captured Email row (v1.911.0).
		"on_trash": "erpnext_enhancements.crm_enhancements.email_capture.on_communication_trash",
		"after_insert": [
			# Queues a Vertex AI reply draft for each received email; skips captured email.
			"erpnext_enhancements.api.communication.after_insert_communication",
			# Fountain Designer phase G: an email sent from a Water Feature Design goes out in the email
			# design system's chrome (Design pillar). The composer edits plain text; this wraps the
			# in-memory content frappe's make() sends right after insert, after the Text Editor
			# sanitizer, so the stored copy stays plain. Returns at once for anything else; never raises.
			"erpnext_enhancements.water_engineering.email_hooks.wrap_design_email",
		],
		# email_from_communication runs on on_update, NOT after_insert: Frappe's
		# inbound-mail pipeline inserts the Communication BEFORE it creates the
		# attachment File docs (then re-saves), so at after_insert the attachment query
		# is always empty — the accounting-intake email channel had silently ingested
		# nothing since it shipped (v1.59.0). It fires on the post-attachment save; the
		# handler's per-file guard makes the email's later saves a no-op. It skips
		# captured email, which has no Email Account and would otherwise get through.
		"on_update": [
			"erpnext_enhancements.accounting_intake.channels.email_from_communication",
			# Lead triage (TASK-2026-01473): stamp Lead.custom_first_response_at from the
			# first Sent Communication of type Communication -- the one "has somebody
			# answered this Lead" rule, shared with the Speed-to-Lead widget and the SLA
			# sweep. on_update so a Communication linked to the Lead afterwards counts too.
			# Returns at once for anything not referencing a Lead; never raises.
			"erpnext_enhancements.crm_enhancements.lead_triage.stamp_first_response",
		],
	},
	"Fleet Vehicle": {
		# hr_enhancements (WI-073): `assigned_driver` became a Link to Employee, so the
		# licence expiry the credential register already tracks can finally be joined to
		# the truck. Warn only, and absence of a licence record is NOT a refusal -- it
		# means nobody has filed one, which is a gap to chase rather than a statement
		# that this person cannot drive.
		"validate": "erpnext_enhancements.hr_enhancements.availability.warn_driver_cannot_drive",
	},
	"Sapphire Maintenance Record": {
		# A canceled visit's follow-ups still being worked are Canceled with it (v1.600.0).
		"on_cancel": [
			"erpnext_enhancements.sapphire_maintenance.follow_ups.on_visit_cancel",
			# Calendar sync (C2): a canceled visit's event is removed.
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
			# Service Calls (v1.778.0): a canceled visit sends its call back to Approved, so another
			# can be drafted. Never raises.
			"erpnext_enhancements.sapphire_maintenance.service_calls.on_visit_cancel",
		],
		# Calendar sync (C2): a deleted visit's event is removed; a change after submit re-syncs it.
		"on_trash": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		"on_update_after_submit": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		"on_submit": [
			"erpnext_enhancements.api.maintenance_scheduling.update_next_visit_dates",
			# Follow-ups and parts needed (v1.600.0): each of the visit's follow_ups rows becomes a
			# Maintenance Follow-Up, tracked to installed and invoiced. Raises, so an approval never
			# lands without them. See sapphire_maintenance/follow_ups.py.
			"erpnext_enhancements.sapphire_maintenance.follow_ups.on_visit_submit",
			# The visit review digest, on a site with NO active workflow only: there a visit is
			# submitted directly and never passes through Pending Review, where the on_update
			# entry below sends it. Never raises. See sapphire_maintenance/review_digest.py.
			"erpnext_enhancements.sapphire_maintenance.review_digest.on_visit_submit",
			# Calendar sync (C2): a done visit keeps its event, with a check mark.
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
			# Service Calls (v1.778.0): a visit filed against a Service Call marks the call Done and
			# links the visit; the invoice step of the submission job then marks it Invoiced. Never
			# raises. See sapphire_maintenance/service_calls.py.
			"erpnext_enhancements.sapphire_maintenance.service_calls.on_visit_submit",
		],
		# training: WARN-ONLY certification check on the assigned technician. It NEVER
		# throws -- by the time this runs a truck is usually already at the site, and
		# blocking the visit form would mean the work happens with NO RECORD AT ALL, which
		# is worse than the uncertified assignment it is flagging. Appends a comment plus an
		# orange msgprint and notifies the supervisor. Gated by Training Settings ->
		# warn_on_uncertified_dispatch. The msgprint shows once per person per visit
		# (utils/popup_once.py: the Visit Wizard autosaves on every page), and
		# silence_uncertified_popup mutes it entirely. On validate, not before_submit:
		# before_submit would read as a gate.
		"validate": [
			"erpnext_enhancements.training.compliance.warn_uncertified_technician",
			# hr_enhancements (WI-073): is this person actually free that day? Approved
			# time off and restricted duty were both already recorded and nothing read
			# them when a visit was scheduled, so a visit could be booked for somebody
			# with an approved day off and nobody found out until the morning. Warn
			# only, and a SEPARATE hook from the certification check above: the two ask
			# different questions (may they, versus can they be there) and a site may
			# want one without the other.
			"erpnext_enhancements.hr_enhancements.availability.warn_unavailable_technician",
			# Project Planner Phase 5 (P5.4): the customer confirmation's stamps are the database's,
			# never the form's (see the Task entry). Never raises.
			"erpnext_enhancements.project_enhancements.customer_confirmations.keep_stamps",
		],
		# Multi-person visits (P1.8): mirror the visit's `crew` table into ordinary assignments
		# (ToDos), the same one-sided mirror crew_sync.py keeps for a Task's crew. Adds a ToDo
		# only for someone newly on the crew, removes one only for someone who was on it before
		# this save (and is not now the technician: a Visit Wizard claim swaps the two), never
		# touches a sidebar assignee, skips submitted/cancelled visits. Best effort; never raises.
		# A pencilled visit (`tentative`, v1.601.0) assigns nobody; firming it up assigns the
		# technician and the whole crew at once. See sapphire_maintenance/visit_crew.py.
		"on_update": [
			"erpnext_enhancements.sapphire_maintenance.visit_crew.on_record_update",
			# Project Planner Phase 5 (P5.4): a draft visit's scheduled date set or moved -> one email
			# telling the customer, after commit. OFF unless Project Planner Settings
			# customer_date_confirmations is ticked; at most once per (visit, date); re-driven by the
			# */10 sweep. Never raises. See project_enhancements/customer_confirmations.py.
			"erpnext_enhancements.project_enhancements.customer_confirmations.on_visit_update",
			# The visit review digest: when a visit moves into Pending Review, every answer on it
			# is emailed to ERPNext Enhancements Settings -> Visit Review Emails (seeded with
			# service_repair@, where the Finance & Accounting Manager reviews visits before billing) and, as their
			# copy, to the technician who filled it in. Again on a resubmission after Send Back.
			# Inline sendmail, so it commits with the state change. Never raises. See
			# sapphire_maintenance/review_digest.py.
			"erpnext_enhancements.sapphire_maintenance.review_digest.on_visit_update",
			# Calendar sync (C2, v1.604.0): queue this record's Google Calendar event after commit, once
			# per record per request (a Planner publish saves many). Off unless Calendar Sync Settings
			# is switched on; skipped in import/patch/install/migrate; never raises. The job re-reads
			# the saved record, so drafts (Planner Draft Change) never reach a calendar. See
			# project_enhancements/calendar_sync/triggers.py.
			# A visit change also re-projects its contract's later visits (one job per request).
			"erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		],
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	# Calendar sync (C2, v1.604.0): a contract's dates, frequencies or features change its projected
	# visits on the Maintenance calendar. Queues one re-projection after commit; off unless Calendar
	# Sync Settings is on; never raises. See project_enhancements/calendar_sync/triggers.py.
	"Sapphire Maintenance Contract": {
		"on_update": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_contract_change",
		# Form kit P2-A: a contract that ends before it starts warns once, never blocks.
		"validate": "erpnext_enhancements.utils.date_pairs.warn_out_of_order",
	},
	# Calendar sync (C2, v1.604.0): day notes go to the Projects calendar and unavailable blocks to
	# Company Holidays & Vacations (never the block's private note). Queued after commit; off unless
	# Calendar Sync Settings is on; never raises.
	"Planner Day Note": {
		"on_update": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		"on_trash": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
	},
	"Planner Block": {
		"on_update": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
		"on_trash": "erpnext_enhancements.project_enhancements.calendar_sync.triggers.on_change",
	},
	"Project Contract": {
		# quality (WI-075 sub-phase L): `validate_msa_gate` already refuses a Statement of Work
		# without a SIGNED master agreement -- and that is the whole of it. It never asks whether
		# the agreement is still IN FORCE, so one signed in 2019 gates a SOW issued today just as
		# well. This derives an MSA's expiry, checks it when a SOW is issued, and reports where
		# the SOW's FROZEN rates have drifted from what the agreement publishes now. It never
		# rewrites that snapshot: a signed agreement prints its own copy, and a live re-read
		# would change a document somebody has already signed. Only a KNOWN, past expiry can
		# block -- "no expiry recorded" never does, because none of the sixteen live contracts
		# has one and that is a gap in the record rather than a lapse.
		"validate": [
			"erpnext_enhancements.quality.msa_enforcement.on_contract_validate",
			# Form kit P2-A: rental end before start, and the Statement of Work's mobilization,
			# substantial and final completion out of order, warn once and never block.
			"erpnext_enhancements.utils.date_pairs.warn_out_of_order",
		],
		# When a Maintenance Services Agreement is Signed, draft the operational
		# Maintenance Contract (left as a draft; activation stays the human gate).
		# Both signing paths: submitting an already-Signed draft (on_submit) and
		# the post-submit "Mark as Signed" button (on_update_after_submit).
		#
		# event rentals (v1.564.0): an Events Agreement (template_key rental; "Rental Agreement"
		# until v1.783.0) that becomes Signed confirms its Rental
		# Booking (firming the fountains' calendars) and drafts the deposit invoice. Same two
		# signing paths. Runs in the signer's transaction -- usually a Guest on /contract-sign --
		# so it never raises: a booking that cannot be confirmed (its fountains were taken while
		# the agreement was out) is logged, commented and sent to the booking's owner, and the
		# signature stands. See asset_management/rental_sales.py.
		"on_submit": [
			"erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_contract.sapphire_maintenance_contract.autocreate_maintenance_contract_on_signed",
			"erpnext_enhancements.asset_management.rental_sales.on_rental_agreement_signed",
		],
		"on_update_after_submit": [
			"erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_contract.sapphire_maintenance_contract.autocreate_maintenance_contract_on_signed",
			"erpnext_enhancements.asset_management.rental_sales.on_rental_agreement_signed",
		],
	},
	# travel_management: trip emails + mirroring claim/advance status onto
	# traveler rows and clearing claim stamps on cancel/trash (dedupe guard)
	"Travel Trip": {
		"on_update": "erpnext_enhancements.travel_management.notifications.on_trip_update",
	},
	# Form kit P2-A: dates out of order warn once and never block (utils/date_pairs.py). Both
	# doctypes had no date check at all; a cohort that ends before it starts, or a warranty that
	# expires before the purchase, is a typo.
	"Training Batch": {
		"validate": "erpnext_enhancements.utils.date_pairs.warn_out_of_order",
	},
	"Managed Device": {
		"validate": "erpnext_enhancements.utils.date_pairs.warn_out_of_order",
	},
	"Expense Claim": {
		"on_update": "erpnext_enhancements.travel_management.integrations.sync_expense_claim_status",
		"on_update_after_submit": "erpnext_enhancements.travel_management.integrations.sync_expense_claim_status",
		"on_cancel": "erpnext_enhancements.travel_management.integrations.sync_expense_claim_status",
		"on_trash": "erpnext_enhancements.travel_management.integrations.sync_expense_claim_status",
	},
	"Employee Advance": {
		"on_update": "erpnext_enhancements.travel_management.integrations.sync_employee_advance_status",
		"on_update_after_submit": "erpnext_enhancements.travel_management.integrations.sync_employee_advance_status",
		"on_cancel": "erpnext_enhancements.travel_management.integrations.sync_employee_advance_status",
		"on_trash": "erpnext_enhancements.travel_management.integrations.sync_employee_advance_status",
	},
	"Vehicle Log": {
		"on_trash": "erpnext_enhancements.travel_management.integrations.sync_vehicle_log_unlink",
	},
	# inventory (v1.532.0): the app's first Item doc_event. Refuses a NEW Item for exactly two
	# naming findings -- a code that matches an existing code once case and punctuation are
	# ignored, and a name that is just the code (a blank name counts: ERPNext copies the code
	# into it before this runs). Every other naming finding stays advice on the form, the
	# Item Naming Audit and the KPI. The operations manager, 2026-09-24 (TASK-2026-02238; POL-0602): the full STOP
	# set was rejected because it includes unapproved category words, and several words are
	# still awaiting a ruling (TASK-2026-02215), so it would refuse legitimate items.
	#
	# Skips: any save before item_naming_rules.NAMING_GO_LIVE (2026-10-01, POL-0602's
	# effective date); an existing Item (never refused, whatever its name); a variant (ERPNext
	# derives its code and name from the template); import, migrate, install, patch, test and
	# setup-wizard flags; ANY save outside a web request -- the QuickBooks sync creates Items
	# on the scheduler, and a refusal there parks a record with nobody told why; and
	# `doc.flags.ignore_naming_guard`, set by the in-request callers whose user cannot choose
	# the code or name (configured-product Items, the QuickBooks upsert's per-entity Sync
	# button). Document Intake's Approve Items keeps the guard: the Stock Manager enters a
	# Proposed Item Code, and accounting_intake.review checks every line first. `validate`
	# doc_events run after ERPNext's own Item.validate, which is what fills the blank name.
	"Item": {
		# v1.828.0 -- product_fulfillment: a configured product kept in stock gets serial numbers
		# (series from Product Build Settings, default SF-.YY.-.#####), a 365-day warranty period and
		# the Pre-Shipment Functional Test template, each only where blank. before_validate, so
		# ERPNext's own Item.validate sees the values (it refuses to change Has Serial No once stock
		# has moved; this only turns it on for an Item with no stock ledger). Never raises.
		"before_validate": "erpnext_enhancements.product_fulfillment.serials.prepare_configured_item",
		"validate": "erpnext_enhancements.inventory_enhancements.item_naming_guard.validate_new_item",
		# v1.809.0 -- an Item's Maintain Stock Decision rows (the Switch Items to Maintain Stock
		# page's memory of it) link to the Item, and Frappe refuses to delete a document that is
		# linked to. on_trash runs before that check, so the rows go first and an Item can still
		# be deleted or merged away. Never raises; nothing happens for an item with no row.
		"on_trash": "erpnext_enhancements.inventory_enhancements.maintain_stock_bulk.forget_item",
	},
	# portals S1 (supplier quote requests): when purchasing submits a Request for Quotation, each
	# supplier's portal accounts get a "new request" email linking to /supplier, in place of
	# ERPNext's own RFQ email (which makes an account with a set-your-password link; its "Send
	# Email" box now defaults to unticked, fixtures/property_setter.json). Only while Portal Access
	# Settings > Invitations Open is ticked, only to enabled Website Users linked to that supplier by
	# a Contact, no sign-in key, and an address ERPNext emails itself is skipped. Never raises, so it
	# cannot stop a submit. See portals/supplier.py notify_new_request.
	#
	# And ERPNext's own RFQ email is refused: a supplier row with "Send Email" ticked fails the save,
	# because that email makes the supplier a password account and a Supplier.portal_users row
	# (ERPNext's own portal door, which bypasses the Portal Access Grant). See
	# portals/stock_endpoints.py refuse_erpnext_supplier_emails.
	"Request for Quotation": {
		"validate": "erpnext_enhancements.portals.stock_endpoints.refuse_erpnext_supplier_emails",
		"on_submit": "erpnext_enhancements.portals.supplier.notify_new_request",
	},
	# WI-013: block submitting a Purchase Order above the configurable approval
	# threshold (ERPNext Enhancements Settings.po_approval_threshold, default 500;
	# 0 disables) unless the user holds the "PO Approver" role — the CEO sign-off
	# escalation. Threshold resolution is per-project-ready (see po_approval.py).
	"Purchase Order": {
		# quality (WI-075 sub-phase L): say so when the supplier has a signed master agreement
		# and this order does not name it -- an order placed outside the agreement is an order at
		# rates nobody agreed. Advisory: refusing the save would stop somebody buying materials,
		# and this is a commercial problem to correct rather than an emergency to prevent.
		"validate": "erpnext_enhancements.quality.msa_enforcement.on_purchase_order_validate",
		# WI-014 follow-through: `Purchase Order Item.project` is mandatory, but
		# ERPNext never pushes the header project down to the item rows — fill the
		# blank ones before the mandatory check runs. Desk saves are already
		# handled client-side (public/js/purchase_order_project.js); this covers
		# the REST API, data import and Material-Request-mapped documents.
		"before_validate": [
			"erpnext_enhancements.procurement_project.cascade_project_to_items",
			# The Project Shelf (v1.817.0, the operations manager 2026-11-12): a draft line with a project and no
			# location gets the project's default place -- the Project Shelf for a job, the
			# item's own bin for an Overhead project. After the cascade (it needs the project)
			# and before ERPNext's set_missing_values, which would fill the blank from the Item
			# Default. A location that is there is left alone, with one exception held on every
			# save of a draft: an Overhead line on the Project Shelf goes to the item's own bin
			# (ERPNext puts it there by itself; the Company's default warehouse is the shelf).
			# Never raises. The Desk form does the same sooner, as the line is typed
			# (public/js/purchase_order_project.js); correctness does not depend on it.
			"erpnext_enhancements.procurement_project.default_line_warehouses",
			# ER-2026-362239: push the header's expected delivery date into item rows
			# that have none. NOT the Required By cascade -- ERPNext already does that
			# one in buying_controller.validate_schedule_date(), and does more than
			# cascade it (the header is pulled up to the earliest row). Required By is
			# when we need it; Expected Delivery is when the supplier says it lands.
			# Fills blanks only: a per-item override is the whole point of the request.
			"erpnext_enhancements.api.procurement.cascade_expected_delivery_date",
		],
		# Two independent submit gates, in this order deliberately:
		#   1. WI-066 separation of duties — the person who raised the Material
		#      Request may not submit the PO that fills it. NON-waivable: no role
		#      clears it, not "PO Approver", not the CEO. Only Administrator.
		#   2. WI-013 approval threshold — waivable by the "PO Approver" role.
		# SoD reports first because it is the hard constraint. Leading with the
		# threshold's "only a PO Approver can submit it" would imply self-submission
		# becomes possible at some amount — and reads as flatly wrong when the CEO
		# is himself the requester. The SoD message names both remedies, so a
		# blocked user never needs a second round trip to discover the other gate.
		"before_submit": [
			"erpnext_enhancements.po_segregation.enforce_requester_separation",
			"erpnext_enhancements.po_approval.enforce_threshold",
			# After both gates, deliberately: the stamp records that this order cleared BOTH
			# gates in this person's hands. The supplier-facing print format reads it, and
			# there is nowhere else truthful to read an approver from — Purchase Order
			# has no approver field and `modified_by` is whoever touched it last.
			"erpnext_enhancements.po_approval.stamp_approval",
			# v1.532.0 (the operations manager, 2026-09-24, TASK-2026-02238; POL-0602 §4.6): an orange message
			# listing any $0 line, because stock received against it comes in at $0. WARN,
			# never block -- 281 of 327 submitted lines in the 90 days to 2026-09-24 were $0,
			# so a refusal would have stopped purchasing on the day it shipped. After the gates
			# so a refused order is never also lectured about prices; silent outside a web
			# request and during import/migrate/install/patch. Never raises.
			"erpnext_enhancements.po_price_check.warn_zero_rate_lines",
		],
		# The submit gates above are bypassable without this. ERPNext's "Update Items"
		# button (`update_child_qty_rate`) edits qty/rate/rows on a SUBMITTED PO,
		# recalculates the total and calls `parent.save()` — an update-after-submit that
		# never re-runs `before_submit`. So both gates are re-asserted here: a non-approver
		# cannot inflate a PO past the threshold post-submit (WI-013), and the requester
		# cannot alter the money on an order that fills their own Material Request (WI-066).
		# New rows added via Update Items cannot carry a `material_request` link, so the SoD
		# re-check only bites edits to existing MR-linked rows — the threshold half is the
		# serious one. The Purchase Receipt order-stage handlers use
		# `db.set_value(update_modified=False)`, not a full save, so ordinary stage
		# transitions never reach this gate.
		"before_update_after_submit": [
			"erpnext_enhancements.po_segregation.enforce_requester_separation",
			"erpnext_enhancements.po_approval.enforce_threshold_after_submit",
		],
		# v1.860.0 -- Change Price or Warehouse (ER-2026-1360779): on a submitted order only, tells the
		# form whether a received line's price is locked (Buying Settings stop a mismatched invoice, as
		# prod's do), so public/js/po_line_edit.js draws its button only where a line can still change.
		# Nearly every submitted order on prod is fully received, and every field of one is locked.
		# Two cached Single reads; never raises (a failing onload would stop the form from opening).
		"onload": "erpnext_enhancements.api.po_line_edit.onload",
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
		# carrier_tracking (v1.819.0): a tracked package never blocks deleting an order. Frappe's
		# delete_doc runs on_trash before its Dynamic Link check (v16.56.0 delete_doc.py:177 vs 184-185),
		# so this removes the order's Tracked Packages first; a draft amendment hands them back to the
		# order it amended. Returns at once without the table, never raises (logs).
		"on_trash": "erpnext_enhancements.carrier_tracking.purchase_order_hooks.on_trash",
		# carrier_tracking (v1.819.0): an amendment of a canceled order takes its packages with it
		# (the same boxes), at the moment the amendment exists. A second run moves nothing; a number
		# already on the amendment is not doubled. Never raises (logs).
		"after_insert": "erpnext_enhancements.carrier_tracking.purchase_order_hooks.after_insert",
	},
	# A row added to a SUBMITTED order with Update Items. ONE entry for the doctype, two rules in
	# a list, and the order is the point: a second "Purchase Order Item" key further down would
	# silently replace this one (a repeated key in a dict literal is not an error), and the
	# location rule needs the project the first rule fills.
	"Purchase Order Item": {
		"before_insert": [
			# v1.816.3 (ER-2026-1333210): a row added to a SUBMITTED order with Update Items.
			# ERPNext inserts that row ON ITS OWN (accounts_controller.update_child_qty_rate calls
			# child_item.insert() before parent.save()), so the order's before_validate hooks above never
			# see it, and it arrives with no project -- mandatory here -- which refused the row with
			# "Value missing for: Project" in a dialog that has no Project column. before_insert on the
			# child is the earliest hook that fires for that insert and runs ahead of the mandatory check
			# (frappe Document.insert: before_insert, then _validate). The row takes the order's header
			# project, else the one project its lines share; several projects and no header is refused in
			# words rather than guessed. Never overwrites a project that is set.
			"erpnext_enhancements.procurement_line_project.fill_new_line_project",
			# The Project Shelf (v1.817.0): the same row's LOCATION. ERPNext inserts that row on its
			# own (accounts_controller.update_child_qty_rate), so the order's before_validate hooks
			# never see it, and it arrives with the Company's default warehouse, which is the shelf.
			# This gives it its location by the rule: an Overhead line on the shelf goes to the
			# item's own bin, a line with no location gets its project's default place, and a JOB's
			# line at a location nobody chose goes to the shelf. "Nobody chose" is exactly what
			# ERPNext fills for the item by itself (its own function is asked: the item's, its
			# group's or its brand's default, else the Company's), which for a stock item with a
			# bin is that bin, in shop stock. A location typed in the dialog, and the order's own
			# target warehouse, are left alone. Known limit: the item's own default picked on
			# purpose in the dialog cannot be told from ERPNext's fill, and goes to the shelf too.
			# SECOND, after the project rule above: it places the row
			# by the project that rule has just filled (the header's, else the one the lines
			# share). When that rule refuses the row (several jobs, no header) this never runs. It
			# still fills a blank project from the header itself, which does nothing while the rule
			# above runs first and keeps the row whole if that rule is ever unhooked. Rows saved
			# with their order never fire it. Never raises.
			"erpnext_enhancements.procurement_project.default_new_order_line",
		],
	},
	# The far end of Purchase Order.custom_order_stage (see po_order_stage.py). The stage
	# is set by hand everywhere else on purpose -- submitting an order in ERPNext is
	# approval, not the act of placing it with a supplier -- but full receipt is a fact
	# ERPNext already has, so a receipt that completes an order marks it Received, and a
	# cancelled receipt takes that back.
	#
	# doc_events run AFTER the controller's own on_submit, which is the only reason
	# reading per_received here returns the post-receipt figure: erpnext pushes it onto
	# the order from that same method. Both handlers swallow-and-log; a stage update must
	# never be the reason a Purchase Receipt cannot be submitted.
	#
	# v1.754.0 -- the receipts of an Item whose Maintain Stock was turned on after they came in
	# (the Item form's "Turn on Maintain Stock" action, inventory_enhancements/maintain_stock.py).
	# Such a line is now a stock item's line with no stock ledger entry, and ERPNext rebuilds a
	# cancel's or a return's ledger entries from what keeps stock NOW, so either would take out
	# stock the line never put in. Both are refused, in words. Unlike the stage handlers these
	# DO raise: they are data-integrity guards, and they run in background jobs too (a bulk
	# cancel is one). They stand aside during install/migrate/patch/test and for a document
	# flagged ignore_maintain_stock_guard. before_cancel runs before ERPNext's on_cancel touches
	# the ledger; validate catches a return at its first save, before it can be submitted.
	#
	# v1.809.0 -- a price is required when a stock item is received (the operations manager, 2026-11-12;
	# inventory_enhancements/receipt_price_rules.py has the rule and why). before_submit REFUSES a
	# stock item's line whose rate is $0 and that is not ticked Allow Zero Valuation Rate (ERPNext's
	# own field: a free sample, a warranty replacement). It is the one refusal behind every way a
	# receipt is made -- the form, the order's Receive Items dialog, Stock Scan, the store-run
	# sheet, the intake's drafts -- because each ends in this submit. validate only WARNS, on a
	# draft, in a web request, and never raises: the intake creates drafts for a person to finish.
	# Returns and internal transfers are left alone; nothing changes a rate on an existing document.
	# The same before_submit also judges a row a PERSON ticked free: whoever submits must be
	# allowed to price that order, and Remarks must say "No charge: ...". Without it the form's
	# tick was a way around what the two receiving screens ask. Rows ERPNext frees itself (a
	# customer-provided item, a pricing rule's free item) pass untouched.
	#
	# v1.807.0 -- Supplier Returns. A Supplier Return (inventory_enhancements/supplier_returns.py)
	# links ERPNext's own Purchase Return, and a replacement receipt, by name; these three bring it
	# up to date when that document is submitted, canceled or deleted: its Stock line, and a
	# dropped link. After the stage handlers, so a return's order stage has already been walked
	# back. on_document_change NEVER raises (it logs): a stale label on a Supplier Return must not
	# be the reason a receipt cannot be submitted. It reads by name and does nothing when no
	# Supplier Return names this document, which is every receipt today.
	"Purchase Receipt": {
		# The Project Shelf (v1.817.0): a receipt saved for the first time puts each order line
		# in its default receiving place. It is what covers the Desk's Create > Purchase Receipt,
		# which copies the order line's warehouse: an Overhead line that names the Project Shelf
		# goes to the item's own bin. First save only, never a return, and never when a person
		# has just said where the lines go (Receive Items, a scan at a bin). Never raises.
		"before_validate": "erpnext_enhancements.procurement_project.default_receipt_warehouses",
		"validate": [
			"erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_unstocked_receipt_return",
			"erpnext_enhancements.inventory_enhancements.receipt_price.warn_unpriced_stock_lines",
		],
		"before_submit": "erpnext_enhancements.inventory_enhancements.receipt_price.refuse_unpriced_stock_lines",
		"before_cancel": "erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_unstocked_receipt_cancel",
		# v1.935.0 (ER-2026-1368785): po_received_dates stamps the order lines' Received Date, the
		# order's Last Received and, once it is fully received, its Turnaround (Days). One function
		# for submit and cancel: it works the dates out again from the receipts still submitted,
		# returns left out, so a canceled receipt falls back to the other receipts' dates. Every way
		# of receiving ends here (Receive Items, Create > Purchase Receipt, Document Intake drafts).
		# Never raises.
		"on_submit": [
			"erpnext_enhancements.po_order_stage.advance_on_receipt",
			"erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
			"erpnext_enhancements.po_received_dates.on_receipt_change",
		],
		"on_cancel": [
			"erpnext_enhancements.po_order_stage.revert_on_receipt_cancel",
			"erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
			"erpnext_enhancements.po_received_dates.on_receipt_change",
		],
		"on_trash": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
	},
	# v1.809.0 -- the price rule for a Stock Entry of type Material Receipt, the Desk's other way
	# to bring stock in. ERPNext swaps a typed $0 for the item's last valuation, and refuses when
	# there is none; but it takes a last valuation of exactly 0 without a word, so an item whose
	# stock is already valued at nothing could be received again at $0. Refused at submit for a
	# stock item's incoming row whose Basic Rate is 0 and that is not ticked Allow Zero Valuation
	# Rate. Every other purpose (issue, transfer, manufacture) is left alone, and so is the Stock
	# Scan page's own receipt, which always carries a cost above zero. Stock Entry had no
	# doc_events block before.
	"Stock Entry": {
		"validate": "erpnext_enhancements.inventory_enhancements.receipt_price.warn_unpriced_stock_lines",
		"before_submit": "erpnext_enhancements.inventory_enhancements.receipt_price.refuse_unpriced_stock_lines",
		# v1.828.0 -- product_fulfillment: a unit's Manufacture entry stamps each serial number it
		# made with who built it (the Work Order's Built By, else the person submitting) and the
		# Work Order that made it. The QC gate reads that builder: the tester must be someone else.
		# Only Manufacture entries against a Work Order; never raises.
		"on_submit": [
			"erpnext_enhancements.product_fulfillment.serials.stamp_builders",
			# v1.828.0 -- a Material Issue that takes out configured units without a passed test says
			# so (a warning: issuing is also how a failed unit is scrapped). Never raises.
			"erpnext_enhancements.product_fulfillment.qc_gate.warn_untested_issue",
		],
		# v1.843.0 -- project_shelf: a canceled transfer's Project Shelf Tags (the cleanup patch tags the
		# moves off the shelf that named no job) are deleted, so frappe can still delete the transfer.
		# Never raises.
		"on_cancel": "erpnext_enhancements.inventory_enhancements.project_shelf.drop_tags",
	},
	# v1.843.0 -- project_shelf: a count that changes an item at the Project Shelf names the job(s)
	# the change belongs to, with a Project Shelf Tag beside it. A Stock Reconciliation has no
	# project in ERPNext, so without this a count changes what is on the shelf and no job's share.
	# The tag posts nothing (no GL, no stock ledger row): the count's loss or gain stays on the
	# stock adjustment account with no project. One hook covers every path: the Bin Manager's
	# count (which passes the split the person named), the Count Desk, the phone audit's draft
	# and a reconciliation made in the Desk (the default split, project_shelf_rules.count_split).
	# Runs after ERPNext wrote the count's ledger rows, and judges each row as of the count's posting
	# time (a Count Desk draft submitted days later, posted as of when it was drafted, takes its loss
	# from the jobs that held the item then; the phone audit's draft is posted at submit). Only
	# purpose Stock Reconciliation. A default that fails is rolled back to its savepoint and logged and
	# the count still posts; a named split that no longer adds up refuses the submit.
	"Stock Reconciliation": {
		"on_submit": "erpnext_enhancements.inventory_enhancements.project_shelf.tag_reconciliation",
		# A canceled (or undone) count's tags are deleted: they count for nothing once its ledger rows
		# are canceled, and frappe refuses to delete a canceled document a tag still links to.
		"on_cancel": "erpnext_enhancements.inventory_enhancements.project_shelf.drop_tags",
	},
	# v1.754.0 -- the other half of the guard above: a bill line for goods such a receipt line
	# brought in. ERPNext books a stock item's bill line to Stock Received But Not Billed when ANY
	# line of its receipt credited that account, or when it names no receipt, so billing an old
	# non-stock line would leave that account wrong. Refused at validate, so a draft says so.
	# Purchase Invoice had no doc_events block before this one.
	#
	# v1.807.0 -- Supplier Returns, two things. (1) tell_the_bill: an orange message, never a
	# refusal, when a bill being entered covers a receipt line or an order line that is on a
	# standing Supplier Return with no Debit Note yet, so the person entering it knows the bill
	# should not charge for what went back. After the guard, so a refused bill is not also given
	# advice; only in a person's web request; never raises. (2) on_document_change: a Debit Note a
	# Supplier Return links sets that return's outcome when it is submitted (Credit Received once
	# nothing is owed on it) and takes it back when it is canceled or deleted. Never raises.
	#
	# v1.809.0 -- and the price rule above, for an invoice that receives stock itself (Update
	# Stock ticked). An invoice that only bills is not judged: it puts nothing on a shelf.
	"Purchase Invoice": {
		# The guard first; then Supplier Returns' advice, so a refused bill is not also given
		# advice; then the price warning, which never raises.
		"validate": [
			"erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_billing_unstocked_receipts",
			"erpnext_enhancements.inventory_enhancements.supplier_returns.tell_the_bill",
			"erpnext_enhancements.inventory_enhancements.receipt_price.warn_unpriced_stock_lines",
		],
		"before_submit": "erpnext_enhancements.inventory_enhancements.receipt_price.refuse_unpriced_stock_lines",
		"on_submit": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
		"on_cancel": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
		"on_trash": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
	},
	# v1.809.0 -- the bulk "Switch Items to Maintain Stock" page can switch an item whose Sales
	# Invoices never updated stock (the relaxed rule, behind a tick box). Canceling or crediting
	# such an invoice moves no stock, but Create > Delivery Note on one would take out of stock
	# goods that left long ago. Refused, for an item switched that way, against an invoice posted
	# on or before the day of the switch. Reads the Maintain Stock Decision row the switch left;
	# no row, no table, or a normal item: nothing happens. Delivery Note had no doc_events before.
	"Delivery Note": {
		"validate": [
			"erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_delivering_old_invoices",
			# v1.829.0 -- product_fulfillment (TASK-2026-03231): a Carrier shipping note's tracking
			# number is cleaned and its tracking link (custom_tracking_url) set from the carrier's
			# public page. Any other method clears the link.
			"erpnext_enhancements.product_fulfillment.shipping.delivery_note_validate",
		],
		# v1.828.0 -- product_fulfillment, the QC gate (the operations manager 2026-11-18): a Delivery Note that ships a
		# configured product is refused until every unit on it has its serial number picked and the
		# newest submitted Pre-Shipment Functional Test of each serial is Accepted and signed by
		# someone other than its builder. Ours, not ERPNext's inspection_required_before_delivery,
		# which checks one inspection per line and cannot see serials (ADR 0019). Returns pass;
		# Product Build Settings' Require a Passed Test Before Delivery switches it off.
		"before_submit": [
			"erpnext_enhancements.product_fulfillment.qc_gate.delivery_note_before_submit",
			# v1.829.0 -- then how it travels: a note shipping a configured product names its
			# fulfillment method, and Carrier shipping needs the carrier and tracking number, Sapphire
			# delivery a date and a person. After the QC gate, so an untested unit is refused first.
			"erpnext_enhancements.product_fulfillment.shipping.delivery_note_before_submit",
		],
		# v1.829.0 -- Carrier shipping emails the customer contact "Shipped" with the tracking link
		# (queued in Email Queue, so a deploy's FLUSHDB cannot lose it); Sapphire delivery assigns the
		# note to the person delivering it on the delivery date. Never undoes the submit.
		"on_submit": "erpnext_enhancements.product_fulfillment.shipping.delivery_note_on_submit",
		# v1.829.0 -- a draft Sapphire delivery is assigned as soon as it names a person. Idempotent.
		"on_update": "erpnext_enhancements.product_fulfillment.shipping.delivery_note_on_update",
	},
	# v1.828.0 -- product_fulfillment (TASK-2026-03229): a configured product line on a submitted
	# Sales Order gets one Work Order per unit from its Item's default BOM, unless finished units on
	# the shelf cover it. Made as the system and released at once when a WIP and a finished
	# warehouse resolve; drafts otherwise. Never stops the order: a failure rolls back to a
	# savepoint, logs, and the order's Make Work Orders button runs the same plan again (it never
	# builds twice). validate: a product line on a draft order delivers from Product Build
	# Settings' finished units warehouse, when one is set. Sales Order had no doc_events before.
	"Sales Order": {
		"validate": "erpnext_enhancements.product_fulfillment.build.on_sales_order_validate",
		"on_submit": "erpnext_enhancements.product_fulfillment.build.on_sales_order_submit",
	},
	# v1.828.0 -- product_fulfillment: a new Work Order for a configured product copies its
	# configuration's build steps into custom_build_steps (the Build Checklist page ticks them),
	# whoever made it -- our Sales Order hook or ERPNext's own Sales Order > Work Order. A copy,
	# never a link. Never raises. Work Order had no doc_events before.
	"Work Order": {
		"before_insert": "erpnext_enhancements.product_fulfillment.build.fill_checklist",
		# v1.828.0 -- Built By (custom_built_by) is written only by the Build Checklist's endpoints and
		# the Manufacture stamp (db.set_value, no save). Any change through a document save -- form,
		# frappe.client.set_value, REST, import, bulk edit -- is refused unless by a System Manager:
		# both builders hold Manufacturing Manager, and the field is what stops a builder signing the
		# test. A submitted Work Order runs before_update_after_submit instead of validate.
		"validate": "erpnext_enhancements.product_fulfillment.serials.guard_builder",
		"before_update_after_submit": "erpnext_enhancements.product_fulfillment.serials.guard_builder",
	},
	# v1.828.0 -- the same guard on the unit itself: Serial No.custom_built_by.
	"Serial No": {
		"validate": "erpnext_enhancements.product_fulfillment.serials.guard_builder",
	},
	# v1.828.0 -- product_fulfillment: the Pre-Shipment Functional Test is ERPNext's own Quality
	# Inspection, one per unit (ADR 0019). Only inspections of configured products are touched.
	# before_validate names the Stock Entry row that holds the serial, so a re-test after a failure
	# is not refused as "every row already has a Quality Inspection", and tidies Pass/N/A readings.
	# validate: the serial is the Item's, the tester is not the builder (refused), one Rejected
	# reading rejects the unit. before_submit: the person submitting is the tester it names.
	"Quality Inspection": {
		"before_validate": "erpnext_enhancements.product_fulfillment.qc_gate.quality_inspection_before_validate",
		"validate": "erpnext_enhancements.product_fulfillment.qc_gate.quality_inspection_validate",
		"before_submit": "erpnext_enhancements.product_fulfillment.qc_gate.quality_inspection_before_submit",
	},
	# v1.807.0 -- Supplier Returns: the refund. A submitted Payment Entry that RECEIVES money from
	# a Supplier and names a Supplier Return's Debit Note (or the already-paid bill that note was
	# set against) is linked as that return's refund and sets Refund Received with the payment's
	# own amount and date; canceling or deleting it takes that back. An ordinary payment TO a
	# supplier is never matched (payment_type must be Receive). Never raises. Payment Entry had no
	# doc_events block before this one.
	"Payment Entry": {
		"on_submit": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
		"on_cancel": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
		"on_trash": "erpnext_enhancements.inventory_enhancements.supplier_returns.on_document_change",
	},
	# v1.754.0 -- and the third half: anything that rebuilds such a receipt's ledger from today's
	# Maintain Stock flag. A Landed Cost Voucher cancels and re-posts its receipts' stock ledger and
	# GL on submit AND on cancel (update_landed_cost; get_pr_items picks the line up once the item
	# keeps stock), a Repost Item Valuation with recreate_stock_ledgers does it for one receipt, and a
	# Repost Accounting Ledger remakes its GL. Each would give the old line backdated stock and a
	# ledger entry, after which every guard above lets it through. None of these doctypes had a
	# doc_events block before. validate runs after the controller's own (which resets
	# recreate_stock_ledgers on a non-Transaction repost); before_cancel runs before on_cancel.
	"Landed Cost Voucher": {
		"validate": "erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_rebuilding_unstocked_receipts",
		"before_cancel": "erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_rebuilding_unstocked_receipts",
	},
	"Repost Item Valuation": {
		"validate": "erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_rebuilding_unstocked_receipts",
	},
	"Repost Accounting Ledger": {
		"validate": "erpnext_enhancements.inventory_enhancements.maintain_stock.refuse_rebuilding_unstocked_receipts",
	},
	# Lead attribution. Lead had no doc_events block at all before v1.241.0.
	# Both handlers are inert unless the attribution Custom Fields exist on the
	# bench (they check frappe.db.has_column), which is what keeps them safe
	# during erpnext's own test bootstrap.
	"Lead": {
		# Accept a bare domain in any URL field. Our own Property Setter fixtures put
		# options="URL" on `website` (stock ERPNext leaves it plain), which both rejects
		# "example.com" on entry and — the expensive half — makes every record that
		# already held one unsaveable for ANY edit. before_validate rather than validate:
		# it runs ahead of the flags.ignore_validate early return and ahead of every
		# other validate handler, so nothing reads the half-fixed value.
		"before_validate": "erpnext_enhancements.crm_enhancements.website_cleanup.add_missing_scheme",
		"validate": [
			# Stamp custom_attribution_captured_on the first time any UTM value
			# lands. Set once — a later edit never restates the acquisition date.
			"erpnext_enhancements.crm_enhancements.attribution.stamp_capture_time",
			# The source gate. NEW records only, and gated twice in Settings
			# (lead_attribution_enabled + require_lead_source_on_lead) so it can
			# be switched off from the UI without a deploy.
			"erpnext_enhancements.crm_enhancements.attribution.enforce_source",
			# Form kit P2-A: rental end before rental start warns once, never blocks.
			# See utils/date_pairs.py.
			"erpnext_enhancements.utils.date_pairs.warn_out_of_order",
			# Email campaigns (v1.931.0): keep "Marketing emails" and the stock Unsubscribed box in
			# step, and stamp a change with its date and source. No-op before the field exists.
			"erpnext_enhancements.marketing.email_campaigns.consent.on_validate",
		],
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	# Hand-off and launch meetings are Google Calendar events created by this app,
	# not by Frappe's Event sync (crm_enhancements/handoff_calendar.py). Setting one
	# to Cancelled in the Desk withdraws its Google invite; the app's own Skip and
	# re-schedule paths flag the Event so this does not run twice.
	"Event": {
		"on_update": "erpnext_enhancements.crm_enhancements.handoff_calendar.cancel_on_status_change",
	},
	"Opportunity": {
		"before_validate": [
			"erpnext_enhancements.sync_contact.sanitize_primary_address_link",
			# See the Lead block above — same fixture, same defect, 80 of 506
			# Opportunities were carrying a scheme-less website when this shipped.
			"erpnext_enhancements.crm_enhancements.website_cleanup.add_missing_scheme",
		],
		"validate": [
			# v1.677.0: again AFTER ERPNext's own validate. Opportunity.map_fields copies every
			# empty column from the party by name, and Customer.primary_address is ERPNext's
			# rendered address (a Text Editor of HTML), so an Opportunity with no job site took
			# that HTML into its primary_address Link on every save. v16 checks links in
			# _validate_links BEFORE before_validate and validate, so nothing refused it, and the
			# before_validate run above had already happened. Production had 28 Customers with
			# that text and one Opportunity holding it (2026-10-14). Clears a value that is not
			# an Address name; an Address name is left alone.
			"erpnext_enhancements.sync_contact.sanitize_primary_address_link",
			# First-touch inheritance from the originating Lead (or Customer, for
			# the fountain-move path, which creates Customer-party opportunities
			# on purpose). Fills blanks only — never overwrites.
			"erpnext_enhancements.crm_enhancements.attribution.propagate_to_opportunity",
			"erpnext_enhancements.crm_enhancements.attribution.enforce_source",
			# v1.916.0: Water Source and Electricity Source on an event deal (Events value stream).
			# Their mandatory_depends_on, which Frappe 16 never checks on the server, makes the Desk
			# form ask on every save and the guided page and quick add ask on create only (their
			# autosaves check nothing). This refuses only a person's save that OPENS the gap (a new
			# event deal, Events newly chosen, a value cleared), so status writes, Declare Lost, a
			# Deleted Document restore and the Project-creation job's save of an old deal that lacks
			# them still go through. Lost deals and deals with a Project are exempt. Rule:
			# crm_enhancements/event_site.py.
			"erpnext_enhancements.crm_enhancements.event_site.require_on_save",
			# Form kit P2-A: the Requested Start/End Dates and the event schedule (delivery, setup,
			# event, take down) out of order warn once, never block. See utils/date_pairs.py.
			"erpnext_enhancements.utils.date_pairs.warn_out_of_order",
			# Form kit P5.5: entering a stage sets the stage's default probability (Sales Activity
			# Settings) unless the probability was set by hand; typing one marks it so. Does nothing
			# without the custom field or the table; never raises.
			"erpnext_enhancements.crm_enhancements.opportunity_probability.apply_stage_probability",
			# v1.833.0: who may set custom_drive_folder_id (see the Project entry).
			"erpnext_enhancements.google_drive.folder_link_guard.guard_drive_folder_link",
		],
		"before_save": [
			# Form kit P3.2 (v1.669.0): ERPNext's hidden contact_person kept equal to the visible
			# Primary Contact, because Create > Quotation and the Prospect row copy the hidden one.
			# The field changed in the save wins (a new record: the visible one, else the hidden one
			# copied up); a save that changes neither leaves a disagreeing pair alone until the operations manager
			# approves the Party Mirror Preview. Changing contact_person also refreshes
			# contact_display/_mobile/_email, which v16 fetched from the old one. Not the address
			# pair: customer_address is the Billing Address, not the job site (v1.633.0). Must
			# precede refresh_primary_contact_copies, so a contact copied up gets its copies in the
			# same save. Rule and reasons: crm_enhancements/party_mirrors.py. Never raises.
			"erpnext_enhancements.crm_enhancements.party_mirrors.keep_in_step",
			# Form kit P4.5: a new primary contact's title, phone and email, copied the way
			# primary_contact.js copies them, for saves with no form behind them (the guided page).
			# Must precede on_update's sync_from_main_doc, which pushes the copies onto the Contact.
			"erpnext_enhancements.sync_contact.refresh_primary_contact_copies",
			"erpnext_enhancements.crm_enhancements.api.sync_opportunity_tags",
			"erpnext_enhancements.script_migrations.opportunity.stamp_won_date",
			# must run after stamp_won_date: both describe the same Closed-Won
			# moment, and the hand-off/launch deadlines are measured from it.
			# Ungated on purpose (a silent data stamp, like custom_stage_changed_on)
			# so the SLA data is already meaningful whenever a switch is flipped.
			"erpnext_enhancements.crm_enhancements.handoff.stamp_handoff_gate",
			# v1.827.0: right after it. A tick or untick of Product Sale (No Project) on the form
			# lifts or restores the hand-off gate exactly as handoff.mark_product_sale does, so a
			# hand-ticked won deal is not left gated (Create Project Anyway refused, the escalation
			# still calling it overdue). Never raises.
			"erpnext_enhancements.crm_enhancements.handoff.follow_product_sale_tick",
			"erpnext_enhancements.script_migrations.opportunity.validate_close_reason",
			"erpnext_enhancements.script_migrations.opportunity.update_lead_status",
			"erpnext_enhancements.crm_enhancements.page.sales_pipeline.sales_pipeline.stamp_stage_change",
			# Historical opportunities (v1.629.0, WI-024): a PERSON changing the status of a
			# deal flagged custom_is_historical un-flags it in the same save, so an old deal
			# somebody just marked Closed Won is in the hand-off warnings today rather than
			# after the nightly refresh. Never for Administrator, an import or a patch. Any
			# other save puts the STORED flag back: the Desk sends read-only fields, and the
			# nightly set_value(update_modified=False) never trips check_if_latest, so a stale
			# open form would otherwise write yesterday's value (or, from before the deploy,
			# no key at all = 0) over it.
			"erpnext_enhancements.crm_enhancements.historical.clear_on_person_status_change",
		],
		"on_update": [
			"erpnext_enhancements.sync_contact.sync_from_main_doc",
			"erpnext_enhancements.crm_enhancements.project_prompt.prompt_create_project_on_won",
			"erpnext_enhancements.crm_enhancements.page.sales_pipeline.sales_pipeline.publish_pipeline_update",
			# Push attribution forward onto the Customer. The Lead -> Customer
			# link only exists when erpnext built the Customer from the Lead;
			# Customer-first deals (fountain-move, and every manually created
			# account) need this direction or the Customer — which is what the
			# value-stream dashboards group by — stays unattributed. Writes with
			# db.set_value, NOT save(): re-entering every Customer hook (Drive
			# provisioning, contact sync) for a metadata-only copy is both slow
			# and a real source of side effects.
			"erpnext_enhancements.crm_enhancements.attribution.backfill_opportunity_to_customer",
		],
		# Drive folder per Customer-party opportunity (settings opt-in)
		"after_insert": "erpnext_enhancements.google_drive.drive_utils.enqueue_opportunity_folder",
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	"File": {
		# knowledge_base (WI-080 PR 2, v1.539.0): every File attached to Knowledge Article
		# or Knowledge Article Version is private, bytes included. Runs on EVERY File on
		# the site, so it returns after one getattr for anything else and never raises
		# for an unrelated File. A doc_events handler runs AFTER File's own before_insert
		# (v16 Document.hook composes controller-first), which has already written the
		# upload to public/files -- so on insert it re-saves the content privately through
		# File.save_file and deletes the public copy only if this insert wrote it. On an
		# update (before_validate runs before File.validate) setting is_private is enough:
		# File.validate moves the bytes itself. Also on an update: a File the stored row
		# attaches to either KB doctype may not be detached or moved (read_only is never
		# enforced on the server, so its owner could otherwise detach an article's image and
		# then delete it) unless KB code sets flags.kb_action. before_validate runs even
		# under flags.ignore_validate. Since 2026-11-25 the same holds for a File attached to a
		# Knowledge Source (the reference library): private, and staying where it is. Not the
		# delete refusal, which keeps to the two article doctypes. See knowledge_base/files.py.
		#
		# sapphire_maintenance (v1.610.0): a File attached to a Sapphire Maintenance Record by its
		# pre-rename random name (a Visit Wizard page left open across the deploy uploads with
		# the old name, and v16 upload_file lets it through) is attached to the visit's current
		# name instead, or the customer's report would never inline the photo and reviewers could
		# not open it. Only when no visit has the name and one has it as legacy_name; returns at
		# once for any other File; never raises. See sapphire_maintenance/visit_names.py.
		"before_insert": [
			"erpnext_enhancements.knowledge_base.files.force_private",
			"erpnext_enhancements.sapphire_maintenance.visit_names.attach_to_current_name",
		],
		"before_validate": "erpnext_enhancements.knowledge_base.files.force_private",
		# Warehouse Map (v1.818.0): a File attached to a Warehouse Floor Map is a floor plan picture,
		# a real building's layout, and is never public. The map's own validate only stops a public
		# address being STORED on the map; this refuses the public File itself, however it was made
		# (the Desk form's attach panel, the File form's Is Private box, any upload naming the
		# DocType). Refused rather than re-saved privately: the throw rolls the request back and
		# File.on_rollback removes the blob this insert wrote. Runs on EVERY File on the site, so
		# it returns after one getattr for anything else. See
		# inventory_enhancements/warehouse_map_files.py.
		"validate": "erpnext_enhancements.inventory_enhancements.warehouse_map_files.refuse_public_file",
		# ERPNext -> Drive half of the attachment sync (settings opt-in;
		# cheap bail-out for files not attached to a Drive-linked document)
		"after_insert": "erpnext_enhancements.google_drive.drive_sync.on_file_attached",
	},
	# Warehouse Map (v1.818.0): a box on the map can carry its own order of shelves and bins
	# (Warehouse Floor Map Shape.bin_order), a list of warehouse names kept as text. Frappe's
	# rename rewrites Link fields and does not reach text, so this rewrites the lines that name the
	# renamed warehouse. It cannot raise: it must never be the reason a rename failed. The only
	# write is to the map's own rows. See inventory_enhancements/warehouse_map_files.py.
	#
	# Project Shelf locations (v1.856.0): a Warehouse ticked Project Shelf (custom_project_shelf) is part of
	# the shelf, and a ticked group brings every location under it. Shelf stock is not shop stock, so a tick
	# on the top of the tree or on a group holding the Boneyard, the receiving location or a job site would
	# take the shop's own stock off its books at once: validate refuses it when the tick is turned on, and refuses
	# moving a location holding one of those places, stock or an item's bin under a ticked group.
	# See inventory_enhancements/project_shelf.py (check_flag) and project_shelf_rules.flag_problem.
	"Warehouse": {
		"after_rename": "erpnext_enhancements.inventory_enhancements.warehouse_map_files.follow_warehouse_rename",
		"validate": "erpnext_enhancements.inventory_enhancements.project_shelf.check_flag",
	},
	# knowledge_base (WI-080 PR 3, v1.555.0): no typed text about a DRAFT is kept outside the
	# draft. A System Manager reads every Comment and every ToDo on the site (v16 comment.json's
	# DocPerm; todo.py's permission query exempts System Manager), and so do the AI tools acting
	# for one, triton@ included -- list_documents(doctype="Comment") names no denylisted doctype.
	# So a Comment of type "Comment" (the one people type) on a Knowledge Article Version is
	# refused, and so is a ToDo on one that the knowledge base did not raise, or an edit to the
	# text of one it did (the Assign To dialog's comment becomes the description). KB code opts in
	# with flags.kb_action (notify.py does, for its review ToDos: title and link only). Runs on
	# EVERY Comment and ToDo, so it returns after reading the row for anything else and never
	# raises for an unrelated row. before_validate runs even under flags.ignore_validate. Not on
	# on_trash: deleting one is the safe direction. See knowledge_base/references.py.
	#
	# Apply to all fountains (v1.917.0): the note the copy leaves on a visit (an Info Comment starting
	# "Applied to all fountains:") is what the Visit Review history shows a reviewer, and frappe lets a
	# comment's owner rewrite it (update_comment checks the owner, not the type; v16.63.2) -- here that
	# is the technician who pressed Apply. So adding one by any other way than the endpoint, editing one
	# and deleting one are refused, whoever asks; patches and migrate pass. Also on_trash, unlike the KB
	# guard: deleting this note is the unsafe direction. Returns at once for any other Comment. See
	# sapphire_maintenance/apply_to_all_note.py.
	"Comment": {
		"before_validate": [
			"erpnext_enhancements.knowledge_base.references.guard_comment",
			"erpnext_enhancements.sapphire_maintenance.apply_to_all_note.guard_comment",
		],
		"on_trash": "erpnext_enhancements.sapphire_maintenance.apply_to_all_note.guard_comment",
	},
	"ToDo": {
		"before_validate": "erpnext_enhancements.knowledge_base.references.guard_todo",
		# My Work (WI-081 Phase 2): a High-priority assignment someone else made texts the assignee
		# (Employee cell_number, through the Triton gateway), queued after the commit. Kill switch:
		# site config my_work_sms_disabled. task_enhancements/assignment_alerts.py.
		"after_insert": "erpnext_enhancements.task_enhancements.assignment_alerts.on_todo_insert",
		# My Work (WI-081 Phase 3): a repeating assignment (custom_repeat) makes its next one when it
		# changes to Closed -- not Cancelled, and not when auto-close or the triage closed it. The next
		# is due one step after this one's due date. task_enhancements/recurrence.py.
		"on_update": "erpnext_enhancements.task_enhancements.recurrence.on_update",
		# My Work (WI-081 Phase 3): a team queue item's timeline line says "put this in the Sales queue"
		# and "took this from the Sales queue", not Frappe's "the operations manager assigned the operations manager" (get_fullname(None) is the
		# session user). before_save: after the controller's validate words it, before on_update writes it.
		"before_save": "erpnext_enhancements.api.my_work.todo_queue_comment",
	},
	# knowledge_base (WI-080 PR 4 review, v1.557.0): an Auto Email Report on a Knowledge Base report
	# (or a Custom Report built on one) is refused unless BOTH the person saving it and the user it
	# runs as hold one of that report's roles. v16 checks a report's roles against the session user,
	# and a scheduled send runs as Administrator, who holds every role -- so without this, any Report
	# Manager (four Team profiles carry it) could have the Integrity report's version names, states and
	# user ids emailed daily to any address. Returns after one get_value for any other report; never
	# raises for an unrelated row. See knowledge_base/emailed_reports.py.
	"Auto Email Report": {
		"before_validate": "erpnext_enhancements.knowledge_base.emailed_reports.guard_auto_email_report",
	},
	"Activity Log": {
		# Email on every Administrator authentication, success or failure. Frappe's
		# 2FA exempts Administrator unconditionally, so watching it is the only
		# control left on that account (security_alerts.py). Hooked here rather
		# than on_session_creation because this row is written for failed attempts
		# too, and the failures are the early warning.
		"after_insert": "erpnext_enhancements.security_alerts.notify_administrator_login",
	},
	"Error Log": {
		# v1.826.6: replace credential-shaped values in error, method and metadata with a fixed marker
		# before the row is stored (utils/log_masking.py), keeping the rest of the text. frappe
		# masks a traceback variable by its name only; this goes by the value's shape, including
		# one printed inside another object's repr. A doc_event is resolved by name at insert
		# time, so it also applies in workers and to rows frappe defers and inserts later. Never
		# raises and never logs (a row is never lost to it, and it cannot feed itself);
		# linear-time, and work on a very large row is capped without shortening the text. Rows
		# already stored: security_alerts.mask_stored_error_logs, run by hand.
		"before_insert": "erpnext_enhancements.security_alerts.mask_error_log",
	},
	"Contact": {
		# custom_account <-> Customer link two-way sync also runs before naming:
		# core Contact.autoname reads links[0], so an insert carrying only the
		# Account must get its Customer row before the name is set (contacts_ux.py)
		"before_insert": "erpnext_enhancements.contacts_ux.sync_contact_account_links",
		# One phone_nos row per number, compared in the stored E.164 form (v1.745.1). frappe's
		# User -> Contact sync (user.create_contact) adds User.phone when no row equals it as a
		# raw string; Contact Phone rows are stored +1... (normalize_hook), so every User save --
		# and every deploy, through the Role Profile fixtures -- appended another copy. Runs
		# before doc_events["*"] (frappe composes the doctype's first); never raises.
		"before_validate": "erpnext_enhancements.utils.contact_phones.dedupe_contact_phones",
		"validate": [
			# portals (v1.869.0): the second wall behind the has_permission hook. A portal account's
			# own save (no ignore_permissions) is refused before anything else runs.
			"erpnext_enhancements.portals.parties.refuse_portal_writes",
			# portals (v1.869.0): frappe's own Contact.validate (set_user) binds a blank user to any User
			# with the same email. A new binding to a portal account without a Portal Access Grant is
			# undone here, so access only ever comes from portals.access.grant_portal_access.
			"erpnext_enhancements.portals.parties.keep_portal_binding_explicit",
			# account/link sync first so the title below sees the final link set
			"erpnext_enhancements.contacts_ux.sync_contact_account_links",
			# Title field custom_full_name_and_role = "First Last-Party" (ported from a
			# disabled Server Script; see script_migrations/contact.py)
			"erpnext_enhancements.script_migrations.contact.set_full_name_and_role",
			# portals (v1.869.0): last, after the account/link sync has settled the links. Access is per
			# party, so a new customer link on a Contact with a portal account gives that account nothing;
			# staff are told so on the save that adds it.
			"erpnext_enhancements.portals.parties.warn_granted_link_change",
			# Email campaigns (v1.931.0): keep "Marketing emails" and the stock Unsubscribed box in
			# step, and stamp a change with its date and source. No-op before the field exists.
			"erpnext_enhancements.marketing.email_campaigns.consent.on_validate",
		],
		"on_update": "erpnext_enhancements.sync_contact.sync_from_contact",
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
	},
	"Employee": {
		# training: a new hire picks up the Training Learner role and every Required
		# course their department/designation owes, on day one. No-ops when user_id
		# is not set yet (employees are routinely created before a login exists) —
		# the on_update handler catches it when one appears.
		"after_insert": [
			"erpnext_enhancements.training.assignment.on_employee_insert",
			# hr_enhancements (WI-072): raise the first-week checklist. Contractually
			# cannot raise -- an Employee record failing to save because a checklist
			# could not be built would be the tail wagging the dog, and the training
			# handler above has the same contract for the same reason.
			"erpnext_enhancements.hr_enhancements.onboarding.on_employee_insert",
		],
		"on_update": [
			# Cell Number -> linked User.phone (Call via Triton dials it)
			"erpnext_enhancements.sync_contact.sync_employee_phone_to_user",
			# training: re-evaluate assignment rules when something a rule keys off
			# actually moved. Guarded with get_doc_before_save() on department /
			# designation / grade / employment_type / status (plus user_id first
			# appearing) — without that comparison EVERY Employee save enqueues a
			# full rule sweep, and Employee is saved often.
			"erpnext_enhancements.training.assignment.on_employee_update",
			# hr_enhancements (WI-073): raise the LEAVING checklist when status flips
			# to Left. Gated on the transition rather than the current value, because
			# Employee is saved often. ERPNext disables the login by itself and does
			# nothing else -- the device in their van, the four jobs assigned to them
			# and the two people who report to them are all invisible the day after,
			# so the list is GENERATED from what they hold rather than fixed.
			"erpnext_enhancements.hr_enhancements.onboarding.on_employee_update",
			# workforce (v1.480.0): pay rates changed -> re-derive Activity Cost per
			# (employee, Activity Type) so ERPNext's own Timesheet costing agrees with
			# the kiosk. Compared against get_doc_before_save() -- an ordinary Employee
			# save costs nothing -- and every failure is logged and swallowed: a costing
			# table must never block an Employee save.
			"erpnext_enhancements.workforce.costing.on_employee_update",
		],
		# workforce (v1.480.0): the permlevel-1 Pay Rates table. Every row carries the
		# amount its pay type needs, no two rows share an effective date, rows are
		# sorted, hourly_equivalent (annual / 2080) is filled. Reads the table through
		# getattr(..., None) because this fires during ERPNext's own test bootstrap
		# before the custom field exists.
		"validate": "erpnext_enhancements.workforce.costing.validate_employee_pay_rates",
	},
	# workforce (v1.480.0): a new activity gets an Activity Cost row for every employee
	# with a pay rate, so a hand-typed Timesheet against it costs correctly. Never raises.
	"Activity Type": {
		"after_insert": "erpnext_enhancements.workforce.costing.on_activity_type_insert",
	},
	"Training Assignment": {
		# training: tell the learner, however the row got here. notify_assigned had
		# exactly two callers -- the auto-assign engine and api.training_author's
		# assign_course -- and hooks.py named this doctype only in its two permission
		# hooks. So a Training Manager pressing New on the list produced no email, no
		# bell, no ToDo and no sign of any kind: the assignment existed, the learner
		# was never told, and the first anybody knew was the overdue sweep some days
		# later. A doc_event rather than a third explicit call, because the shape of
		# that bug is "one more path that forgot".
		"after_insert": "erpnext_enhancements.training.assignment.on_assignment_insert",
	},
	"Training Completion": {
		# training: certificate issuance, badge awards and the "you passed" email ride the
		# Completion submit rather than the endpoint, so a completion recorded by a manager
		# by hand gets identical treatment to one a learner earned.
		"on_submit": "erpnext_enhancements.training.certificates.after_completion",
		# Revocation must expire the certificate AND re-open the assignment, or a revoked
		# pass silently still reads as compliant -- which is the whole point of revoking.
		"on_cancel": "erpnext_enhancements.training.certificates.on_revoke",
	},
	"User": {
		# portals (v1.869.0): only a System Manager or Administrator renames a User. frappe shares each
		# user's own User record with them for writing (share_with_self, which edit-profile needs) and
		# User allows rename, so a portal account could move itself to any address and be sent sign-in
		# links there. See portals/parties.py refuse_user_rename.
		"before_rename": "erpnext_enhancements.portals.parties.refuse_user_rename",
		# training: a Role Profile change rewrites a user's roles wholesale and can
		# bring a role-targeted Required course into scope for someone the Employee
		# hook never sees. Compares the roles child table against
		# get_doc_before_save() and returns immediately when unchanged; the sweep
		# itself is enqueue_after_commit so it can never delay a login or a save.
		#
		# STILL A LIST with one entry, deliberately. It held two until v1.426.0, when the
		# chat oversight-grant recorder went with the chat module (ADR 0011). Keeping the
		# list shape means the next feature that needs this event appends a line rather
		# than converting a string back into a list and getting the conversion wrong.
		"on_update": [
			"erpnext_enhancements.training.assignment.on_user_roles_changed",
			# Dock (v1.734.0): rewrite this person's Dock layer when their Dock Profile, Role
			# Profiles or enabled flag change, so choosing the purchasing agent's profile shows on his next
			# page load rather than the next deploy. Returns at once when none of the three
			# moved; a chosen profile is applied even over a layer the person arranged, a Role
			# Profile change is not. Never raises (setup/dock_profiles.py).
			"erpnext_enhancements.setup.dock_profiles.on_user_update",
			# Email capture (v1.928.0): disabling a User ends their kept-logged Gmail threads, as
			# turning capture off does, so re-enabling the account does not quietly resume them.
			# Never raises (crm_enhancements/email_capture.py on_user_update).
			"erpnext_enhancements.crm_enhancements.email_capture.on_user_update",
		],
		# Flow guard (v1.836.0): a Flow User or Studio User role this save adds is taken off while
		# ERPNext Enhancements Settings > Allow Frappe Flow and Studio User is off (the default).
		# Never raises: the setup wizard, erpnext's test setup and an LDAP sign-in all add roles, and
		# none of them may fail over an optional one. A role already held is kept; a person editing in
		# the Desk is told. The setting is read only when a guarded role is added. See
		# ai_governance/flow_guard.py.
		"validate": "erpnext_enhancements.ai_governance.flow_guard.drop_new_flow_roles",
	},
	# Flow guard (v1.836.0): frappe 16.60's Flow assistant works outside this app's field-level read
	# checks and the AI write gate. A Flow chat or trigger needs an enabled Flow Model, which needs a
	# Flow Provider, so while the switch is off a new or enabled one is refused, or saved disabled
	# during a migrate, an install, a patch or the setup wizard, where a raise would abort the deploy
	# or the wizard. A Role Profile drops the two roles as a User does (its save would push them onto
	# every user on it). See ai_governance/flow_guard.py.
	"Flow Provider": {"validate": "erpnext_enhancements.ai_governance.flow_guard.guard_flow_setup"},
	"Flow Model": {"validate": "erpnext_enhancements.ai_governance.flow_guard.guard_flow_setup"},
	"Role Profile": {"validate": "erpnext_enhancements.ai_governance.flow_guard.drop_new_flow_roles"},
	"Supplier": {
		# See the Lead block above — same fixture, same defect. 24 Suppliers were
		# carrying a scheme-less website. The QuickBooks sync has healed this on its
		# own save path since v1.36.0 (a parked vendor master cascaded into its Bills
		# failing to resolve a party); this is the same function, on the desk path the
		# sync never reaches.
		"before_validate": "erpnext_enhancements.crm_enhancements.website_cleanup.add_missing_scheme",
		"after_insert": "erpnext_enhancements.accounting_intake.filing.enqueue_supplier_folder",
		"on_update": "erpnext_enhancements.sync_contact.sync_from_main_doc",
		"validate": [
			# portals (v1.869.0): no new Portal Users row; this app ties accounts to parties through
			# Contacts, and ERPNext's stock portal reads these rows. See portals/parties.py.
			"erpnext_enhancements.portals.parties.refuse_new_portal_users",
			"erpnext_enhancements.supplier_query.sync_supplier_groups",
			# Primary Address display text = Address.custom_full_address
			"erpnext_enhancements.sync_contact.set_supplier_primary_address_display",
		],
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
	},
	# Company's only handler. `Company-website-options` is the fifth of the URL Property
	# Setters, and the one record on this site is already fine — this is here so the
	# rule is not "every doctype we set options=URL on, except the one nobody noticed".
	# A Company save is rare and expensive (it rebuilds the chart of accounts on
	# insert); a before_validate that touches one string does not add to that.
	"Company": {
		"before_validate": "erpnext_enhancements.crm_enhancements.website_cleanup.add_missing_scheme",
	},
	"Customer": {
		"before_validate": [
			# v1.905.0, FIRST: did the caller change only the Business Size fields? Decided
			# before anything below writes a field of its own, and read by enforce_industry
			# (validate), which lets such a save through the on-edit industry rule.
			"erpnext_enhancements.crm_enhancements.data_quality.note_size_only_save",
			# See the Lead block above — same fixture, same defect, and this is where it
			# bit hardest: 281 of 739 Customers with a website held a scheme-less one, so
			# more than a third of the book rejected every edit until this shipped.
			"erpnext_enhancements.crm_enhancements.website_cleanup.add_missing_scheme",
		],
		# Inherit attribution from the Lead erpnext built this Customer from
		# (Customer.lead_name is the reliable back-link; custom_opportunities is
		# a hidden child table that nothing has filled since v1.876.5, and before
		# that held only whatever the form happened to show at its last save).
		"validate": [
			# portals (v1.869.0): no new Portal Users row (see the Supplier entry).
			"erpnext_enhancements.portals.parties.refuse_new_portal_users",
			"erpnext_enhancements.crm_enhancements.attribution.propagate_to_customer",
			# WP-5: industry required on commercial accounts. NOT reqd, which is
			# evaluated on every save by every caller, and NOT mandatory_depends_on,
			# which Frappe 16 checks only in the browser (v1.916.0 correction: no
			# server save ever evaluates it) -- QBO's mapping.py inserts Customers without
			# ignore_mandatory, so a declarative rule would park every synced
			# customer in manual review. This hook exempts background jobs, bulk
			# contexts and callers that set flags.ignore_mandatory, and (v1.905.0)
			# an existing account whose save changes only the Business Size fields.
			"erpnext_enhancements.crm_enhancements.data_quality.enforce_industry",
			# v1.833.0: who may set custom_drive_folder_id (see the Project entry).
			"erpnext_enhancements.google_drive.folder_link_guard.guard_drive_folder_link",
		],
		# Last Activity Date. Since v1.905.0 a save that changes only data-maintenance
		# fields (MAINTENANCE_FIELDS: Business Size, industry, contact details) does not stamp.
		"before_save": "erpnext_enhancements.script_migrations.customer.set_last_activity",
		"on_update": "erpnext_enhancements.sync_contact.sync_from_main_doc",
		# Drive folder per customer (Project Folder Google Drive Settings opt-in)
		"after_insert": "erpnext_enhancements.google_drive.drive_utils.enqueue_customer_folder",
		"on_trash": "erpnext_enhancements.sync_contact.cleanup_directory_exclusions",
		# My Work (WI-081): close its open assignments when it moves into a finished state.
		"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",
	},
	# stripe_payments: auto-charge a saved method when an invoice for an
	# autopay-enrolled customer is submitted -- only an invoice billed from a maintenance
	# agreement, at or under the autopay limit in Stripe Payments Settings (none set: none).
	# Any other gets a comment saying automatic payment did not run, and waits for the desk.
	"Sales Invoice": {
		"on_submit": "erpnext_enhancements.stripe_payments.core.saved_methods.auto_charge_on_invoice_submit",
		# stripe_payments: refuse to cancel an invoice while a Stripe payment for it is still
		# in flight, and expire its emailed payment links first. Frappe blocks a cancel only
		# for SUBMITTED linked documents and a Stripe Payment is never submitted, so an ACH
		# debit settling for days (or a charge whose Payment Entry could not post) did not
		# stop it -- and the amended copy got a new name no guard keyed on, so autopay
		# charged it again on submit. Runs inside the cancel's transaction and never commits
		# (ERPNext's own before_cancel has written by then); a no-op while Stripe is off.
		"before_cancel": "erpnext_enhancements.stripe_payments.core.card_element.before_invoice_cancel",
		# v1.828.0 -- product_fulfillment: the QC gate on an invoice that ships stock itself (Update
		# Stock ticked). Without it a configured unit could leave on an invoice untested. Does nothing
		# when Update Stock is off, or on a return.
		"before_submit": "erpnext_enhancements.product_fulfillment.qc_gate.sales_invoice_before_submit",
		# v1.861.0 -- estimating B8: deleting a draft invoice a pay application made clears the
		# application's Link to it first (on_trash runs before delete_doc's link check), so accounting
		# can delete the draft and Make Sales Invoice can make another. A no-op on any other invoice.
		"on_trash": "erpnext_enhancements.estimating.invoicing.release_invoice_link",
		# ...and an amendment of such an invoice keeps its pay application (the link is no_copy, so a
		# return or a duplicate never carries it). The WIP Schedule counts billed by that link.
		"before_insert": "erpnext_enhancements.estimating.invoicing.carry_link_to_amendment",
		# ...and the certified application's Link never stops accounting canceling the invoice: frappe
		# refuses a cancel while a submitted document links to it, and ERPNext's ignore list (set in its own
		# on_cancel, just before this runs) does not name Pay Application.
		"on_cancel": "erpnext_enhancements.estimating.invoicing.allow_cancel_with_pay_application",
	},
	# ai_governance (FAC 3.0.0 compat): give each of this app's assistant tools the FAC category
	# its own annotations imply, at the moment FAC inserts its row. FAC seeds every external
	# tool as `read_write`, and since FAC 2.5.0 that category OVERRIDES the tool's declared
	# readOnlyHint in tools/list -- so every read tool here was advertised as a write. This
	# half exists for ordering: this app is installed before frappe_assistant_core, so our
	# after_migrate (the other half, below) runs before FAC's creates the row for a new tool.
	# Inert without FAC -- the doctype never saves. Never raises.
	"FAC Tool Configuration": {
		"before_insert": "erpnext_enhancements.ai_governance.fac_tool_categories.set_category_before_insert",
	},
	# claude_chat (v1.915.0): a change Claude proposed in Google Chat is an AI Pending Action card with
	# client_id "claude-chat" and the Claude Chat Request as session_id. When the card's status moves to
	# Executed, Failed, Cancelled or Expired (gating_api's _transition and the expiry sweep both save the
	# card), this queues a short job, after the commit, that posts what happened where the answer went:
	# the summary in a direct message or a private answer, a bare outcome in a space's thread. Returns at
	# once for every other card and never raises, so it cannot stop or slow a decision.
	# See claude_chat/changes.py.
	"AI Pending Action": {
		"on_update": "erpnext_enhancements.claude_chat.changes.on_action_update",
	},
	# Kremio's MCP stays off (v1.914.0, the operations manager's standing rule): FAC is this site's
	# MCP server and its AI Pending Action gate approves every change; Kremio Connect's own MCP
	# would bypass it. A save of Kremio Settings that sets enable_mcp, mcp_allow_commit,
	# mcp_allow_admin_tools or mcp_allow_method_tools to 1 is refused with the reason and the
	# site-config key that lifts it (`allow_kremio_mcp`). During an install, migrate or patch the
	# switches are stored 0 instead of refused, because a refusal there would abort install-app and
	# the deploy. Registered on before_validate as well as validate (v1.920.3): the first save of
	# the settings on install is frappe's, not Kremio's. install_app runs init_singles (through
	# post_install) before the app's after_install, and it saves every never-saved Single from its
	# JSON defaults, enable_mcp 1 among them, with ignore_validate. That skips validate but not
	# before_validate. On TEST on 2026-12-15, with only validate hooked, the install stored
	# enable_mcp 1. Inert without Kremio Connect: frappe looks doc_events up by the saving DocType.
	# The before_request half below covers set_single_value, which skips both.
	# See kremio_actions/mcp_guard.py.
	"Kremio Settings": {
		"before_validate": "erpnext_enhancements.kremio_actions.mcp_guard.refuse_mcp_settings",
		"validate": "erpnext_enhancements.kremio_actions.mcp_guard.refuse_mcp_settings",
	},
}

scheduler_events = {
	"cron": {
		# Morning Briefing pre-generation, weekdays 06:30. Frappe evaluates cron
		# in the site's System Settings timezone (must be America/Denver here).
		# The handler immediately enqueues the batch onto the long queue.
		"30 6 * * 1-5": ["erpnext_enhancements.api.briefing.scheduled_briefing_run"],
		# My Work (WI-081 Phase 2), weekdays 06:40, after the briefing: a bell for each assignment due
		# today, the assigner told once when one is 2 days late, and the morning summary email for
		# everyone not already emailed the briefing (whose briefing carries it). Kill switches in
		# site config: my_work_nudge_disabled, my_work_escalation_disabled, my_work_digest_disabled.
		# See task_enhancements/assignment_alerts.py.
		"40 6 * * 1-5": ["erpnext_enhancements.task_enhancements.assignment_alerts.daily_run"],
		# KPI dashboard snapshots — nightly 05:00 (site TZ), one precomputed
		# KPI Snapshot per department. Handler enqueues the batch onto long.
		"0 5 * * *": ["erpnext_enhancements.kpi_dashboards.snapshots.scheduled_kpi_run"],
		# Re-drive of the above if a deploy FLUSHDB destroyed the enqueued batch (a merge to
		# main between the 05:00 tick and completion leaves a permanent hole in the trend
		# data, silently). generate_all_snapshots upserts, so a re-run is idempotent.
		"0 9 * * *": ["erpnext_enhancements.kpi_dashboards.snapshots.verify_daily_snapshots"],
		# Morning technician dispatch digest — 06:00 site TZ (gated in Settings).
		"0 6 * * *": [
			"erpnext_enhancements.api.maintenance_dispatch.send_morning_digests",
			# event rentals (v1.566.0): pre-shipping checklists for every fountain delivering today
			# or tomorrow, assigned to the booking's crew -- then each crew member's rental tasks
			# for today by email and text, at most once a day. Order matters: the checklists exist
			# before the crew is told what their day holds. Both gated in Rental Settings.
			"erpnext_enhancements.asset_management.rental_logistics.generate_due_inspections",
			"erpnext_enhancements.asset_management.rental_logistics.send_crew_digests",
			# Project Planner Phase 3B: one combined message per person (project tasks, visits,
			# rental jobs, travel, in route order). Gated by Project Planner Settings
			# combined_morning_digest (off by default); while on, the two digests above skip the
			# people it covers. At most once per person per day via a Planner Digest Log row (not
			# redis: the deploy FLUSHDBs it). See project_enhancements/planner_digest.py.
			"erpnext_enhancements.project_enhancements.planner_digest.send_daily_digests",
		],
		# QuickBooks Online sync — STAGGERED across the hour, not all fired together.
		# The three jobs each write the single QuickBooks Online Settings doc (token
		# refresh must save() through the doc for Password-field encryption, so it
		# can't use db.set_value like the cursor writes do); firing them at the same
		# instant made two saves race and the loser fail with TimestampMismatchError
		# (~2 CDC runs/day — self-healing, since the next tick re-reads last_cdc_sync,
		# but it tripped monitoring). Offsets keep the writers apart. Ordered so the
		# token is refreshed (:00) before CDC pulls (:20) and retries run last (:40).
		# All three self-throttle/guard internally and no-op while disconnected.
		# The :40 job reaps orphaned runs and retries a failed CDC poll. It never starts
		# an Import All or a Run Resync (v1.800.0): until then it restarted a full import
		# after every failed one, on this 300-second queue, 2 to 6 times a day. And no
		# job here saves over a record the sync has already linked; CDC flags instead.
		"0 * * * *": ["erpnext_enhancements.quickbooks_online.core.tasks.refresh_token_if_needed"],
		"20 * * * *": ["erpnext_enhancements.quickbooks_online.core.tasks.cdc_poll"],
		"40 * * * *": ["erpnext_enhancements.quickbooks_online.core.tasks.retry_failed_syncs"],
		# Training due/overdue digest — 07:15 site TZ, deliberately AFTER the 06:00
		# technician dispatch digest so a tech opening their phone finds two clearly
		# separated emails rather than two competing ones in the same minute. One
		# digest per learner covering every course they owe, not one per assignment.
		# Gated by Training Settings -> Send Notifications.
		"15 7 * * *": ["erpnext_enhancements.training.tasks.send_due_reminders"],
		# Raise whatever the assignment rules currently say is missing. 06:40, before
		# the reminder digest above, so anything raised today is in that morning's
		# email rather than tomorrow's.
		#
		# This is the job that was never there. `assignment.sync_course` had ONE
		# caller -- publish_version -- and it fires only if `auto_assign` was already
		# set at the moment of publishing, so turning auto-assign on for a live
		# course did nothing, and neither did adding a rule to one. The engine has
		# been complete since v1.207.0 and prod reached v1.385.0 with zero assignment
		# rules and five assignments in total, ever.
		#
		# It also makes the publish-time fan-out re-drivable, which this app has a
		# specific reason to want: the prod deploy FLUSHDBs the queue redis and
		# destroys every pending background job, so publishing shortly before a merge
		# loses its sweep silently. Idempotent -- `_assign` skips anybody who already
		# has an open assignment. Gated by Training Settings -> Auto Assign.
		"40 6 * * *": ["erpnext_enhancements.training.tasks.sweep_auto_assignments"],
		# ---- HR Enhancements (WI-072) ---------------------------------------------------
		# A credential's status is arithmetic on a date: correct the day it is saved and
		# wrong every day after. Re-derived nightly at 05:20, well before anybody looks.
		"20 5 * * *": [
			"erpnext_enhancements.hr_enhancements.tasks.refresh_credential_status",
			# The COMPANY half of the same question. Nothing in this app tracked the
			# contractor licence, the workers' comp policy and its premium audit, the
			# COIs customers ask for, or a subcontractor's certificate -- verified
			# before building: no doctype carried an expiry field for any of them.
			# Separate function from the credential sweep because the two answer
			# different questions about different subjects and a site could want one
			# without the other.
			"erpnext_enhancements.hr_enhancements.tasks.refresh_obligation_status",
		],
		# The forward view, Mondays at 07:30. Nothing in this app warned about anything
		# BEFORE the fact until now -- certificates.expire_and_recertify reacts after a
		# training certificate lapses, and fixtures/notification.json holds nineteen alerts
		# and not one HR or training one. An expiry model with no horizon tells you about a
		# problem on the morning of the job. One email per person, plus a roll-up to each
		# supervisor; gated by Training Settings -> Notifications, same as every other mail.
		"30 7 * * 1": [
			"erpnext_enhancements.hr_enhancements.tasks.send_expiry_digest",
			# Nobody on this site had an emergency contact when WI-073 looked -- all
			# sixteen blank, on a field that had existed the whole time. Nothing had
			# ever asked. It asks THEM rather than reporting a number to HR, because
			# the only person who can fill it in is the person whose contact it is,
			# and it only writes to the people who are missing one.
			"erpnext_enhancements.hr_enhancements.policies.nudge_missing_emergency_contacts",
			# Company renewals, weekly. A lapsed SUBCONTRACTOR certificate is called
			# out separately: their lapse is our exposure -- a claim on an uninsured
			# sub becomes ours -- and it reads differently from our own renewal
			# falling due.
			"erpnext_enhancements.hr_enhancements.tasks.send_obligation_digest",
		],
		# Work anniversaries into the team feed, 06:10. The feed has always known how to
		# RENDER these -- `Training Achievement` carries the kind and player.js draws it --
		# and the only thing that ever minted one was the one-shot backfill patch. So the
		# feed would have opened with sixteen and produced not one more, ever. Idempotent
		# on (user, kind, title), so a re-run the same day mints nothing twice.
		"10 6 * * *": [
			"erpnext_enhancements.hr_enhancements.tasks.mint_work_anniversaries",
			# 30 / 60 / 90-day check-ins to a new hire's supervisor. NO record and
			# nothing to fill in -- the value is the prompt, and a form attached to it
			# turns a two-minute conversation into an admin task, which is how the
			# conversation stops happening. Fires only on the exact day.
			"erpnext_enhancements.hr_enhancements.onboarding.nudge_new_hire_check_ins",
		],
		# The chat module owned 16 scheduler jobs across 11 cron keys here between v1.262.0 and
		# v1.423.0 -- the Pub/Sub puller and inbound defer timer on `* * * * *`, the relay
		# sweeper and digest summariser on `*/5`, provisioning/attachments/chunking/embedding
		# on `*/10`, and nine daily or hourly governance, indexing and notification passes
		# below. All sixteen went with the module in v1.426.0 (ADR 0011).
		#
		# WHAT SURVIVES THAT IS WORTH KNOWING: `scheduler_events` is ONE dict literal, and a
		# repeated key in a dict literal does not warn -- the later entry silently REPLACES
		# the earlier one. That is why the surviving jobs below are appended into existing
		# keys rather than given their own, and it is a live hazard on the next addition, not
		# a chat-specific one. `test_hooks_integrity` caught exactly that mistake once.
		"*/10 * * * *": [
			# hr_enhancements (WI-073): lone-worker check-in. Three stages fifteen
			# minutes apart -- chase the worker, then their supervisor, then the
			# executives. It escalates ONCE per stage, because a sweep that re-sends
			# every ten minutes trains people to filter it, and it never closes a
			# session by itself: "the sweep decided they were probably fine" is the
			# judgement nobody should be making at 7pm.
			#
			# Added to this list rather than as a second "*/10 * * * *" key. A repeated
			# key in a dict literal silently REPLACES the earlier one, so a new entry
			# would have stopped the four chat sweeps that shared this key with no error
			# anywhere. test_hooks_integrity caught exactly that. The chat sweeps are gone
			# as of v1.426.0; the rule that caught it is not.
			"erpnext_enhancements.hr_enhancements.lonework.sweep_overdue_sessions",
			# v1.809.0 -- the Switch Items to Maintain Stock page's background job, started again
			# while any Maintain Stock Decision row is still Queued. The rows are the work list, so
			# a deploy that flushes the job queue loses nothing: this picks the run back up within
			# ten minutes. With nothing Queued (the usual state) it is one count and nothing else.
			# It never queues an item itself -- only a person pressing Switch on the page does --
			# and it never raises. See inventory_enhancements/maintain_stock_bulk.py.
			"erpnext_enhancements.inventory_enhancements.maintain_stock_bulk.resume_queue",
			# v1.848.0 -- web_store: re-queue every Web Order that is not finished and has not been touched
			# for ten minutes (up to five failed attempts, rows under two weeks old). A deploy flushes the
			# job queue, so this sweep, not the queue, is what guarantees a paid website order is
			# recorded. Does nothing while Web Store Settings is switched off. See web_store/tasks.py.
			"erpnext_enhancements.web_store.tasks.redrive",
			# Lead triage (TASK-2026-01473): speed-to-lead SLA. Reminds a Lead's owner once
			# its first-response deadline passes, escalates once the escalation time does,
			# each at most once per Lead (Lead.custom_sla_alert). Deadlines are in working
			# time, so a Friday-evening enquiry is not chased overnight. No-op unless
			# lead_sla_enabled; only Leads an inbound channel stamped a deadline on.
			"erpnext_enhancements.crm_enhancements.lead_triage.sweep_first_response_sla",
			# Project Planner Phase 5 (P5.4): send every customer date confirmation still due. The
			# trigger enqueues the send after commit, and the deploy FLUSHDBs redis, so this sweep
			# is what makes a lost job a ten-minute delay instead of a customer never told. A no-op
			# while Project Planner Settings customer_date_confirmations is off (the default).
			"erpnext_enhancements.project_enhancements.customer_confirmations.send_due_confirmations",
			# Calendar sync (C2, v1.604.0): snap-back. Google's incremental events.list per calendar
			# (stored syncToken; a 410 lists in full): an ERPNext event somebody edited in Google is
			# rewritten, one deleted there is recreated, one whose source is gone is deleted. Events
			# without this site's private ERPNext properties are other people's and never touched.
			# A no-op while Calendar Sync Settings is off. See calendar_sync/engine.py.
			"erpnext_enhancements.project_enhancements.calendar_sync.engine.snapback",
			# Calendar time off in (C4, v1.606.0): what changed on the Company Holidays & Vacations
			# calendar since the last read (its own syncToken, singleEvents=true), as Unavailable
			# Planner Blocks marked source "Google": a name plus off/OOO/out/vacation, "Company
			# holiday" for everyone, birthdays skipped, the rest to Calendar Time Off Review. Never
			# reads an event ERPNext wrote, never touches a hand-made block. A no-op unless Calendar
			# Sync Settings is on AND "Read time off from Google" is ticked. See calendar_sync/time_off.py.
			"erpnext_enhancements.project_enhancements.calendar_sync.time_off.incremental_read",
			# v1.888.0 -- Add Project Files: move to Drive every file the Project form's button had to
			# keep in ERPNext because Drive did not take it (File.custom_drive_pending_folder set). The
			# File rows are the work list, so a deploy's FLUSHDB loses nothing. With nothing held (the
			# usual state) it is one query and no job. See google_drive/project_files.py.
			"erpnext_enhancements.google_drive.project_files.move_pending_project_files",
			# v1.931.0 -- email campaigns: queue the next share of every Sending campaign (a sixth of
			# Marketing Email Settings' hourly rate, inside its sending window), stop one the mail
			# server refuses too much of, close one that has finished. Who is still to get it is
			# worked out from the database each run, consent checked again, so a deploy's FLUSHDB loses
			# nothing. With no campaign Sending (the usual state) it is one query. A no-op without the
			# newsletter app. See marketing/email_campaigns/sending.py.
			"erpnext_enhancements.marketing.email_campaigns.sending.queue_due_batches",
		],
		# NOTE ON MINUTES, which outlived the entries that motivated it. Chat used to own
		# :25, :50, :35, 03:10, 03:45, 04:25, 04:30 and 04:40 in this dict, chosen to sit
		# clear of QuickBooks' :00/:20/:40. Ten of its eleven keys went with the module in
		# v1.426.0 (ADR 0011) and those minutes are free again -- but the reason they were
		# picked still binds anything added here: `scheduler_events` is one dict literal, a
		# duplicate key does NOT warn, and the later entry silently REPLACES the earlier one.
		# Reusing :20 or :40 would delete two live QuickBooks jobs and nothing would report
		# it. tests/test_hooks_integrity.py exists for exactly this.
		# Semi-monthly commission report — 07:00 site TZ, DAILY on purpose even
		# though it only emails on the 1st and the 16th. The job also owns the
		# saved date window on the Closed Won commission Report Builder report, and
		# running every day is what repairs that window after a missed tick or a
		# send that died half-way; gate it to "0 7 1,16 * *" and a bad day leaves
		# the desk report showing the wrong period for up to sixteen days.
		# Frappe's own dynamic date filters cannot express a semi-monthly period
		# and are inert on Report Builder reports anyway — see the module docstring.
		"0 7 * * *": ["erpnext_enhancements.crm_enhancements.pay_period_reports.run_pay_period_cycle"],
		# Offsite backups to a Google Drive Shared Drive. The three slots are
		# deliberately clear of the cluster above (05:00, 06:00, 06:30, 07:00,
		# 07:15) — a multi-GB dump and upload must not contend with the KPI
		# snapshots or the QuickBooks pulls for the long queue.
		#
		# The backup entry point is a thin shim: it checks the master switch,
		# reconciles any stranded Running row, and hands off to the long queue with a
		# 4h timeout. The dump itself never runs on the scheduler tick.
		#
		# 02:00 nightly — database + public files + private files. Every automatic
		# run is a full one. This used to be database-only with a separate full
		# backup at 03:00 on Sundays, which meant that for most of the week the
		# newest recoverable copy of the files was days old while the Log showed a
		# green run every night. The Sunday entry is gone rather than kept: it would
		# now be a second full backup an hour after the first one.
		"0 2 * * *": ["erpnext_enhancements.offsite_backup.backup.run_nightly_backup"],
		# 08:00 daily — staleness watchdog. Still checks the database and full tiers
		# separately against their own thresholds even though every scheduled run now
		# satisfies both: the tiers come apart when the nightly run is failing and
		# somebody is taking database-only backups by hand, which is exactly when the
		# aggregate "last successful backup" reads healthy. This is also the check
		# that catches "nothing ran at all": a failure email only fires when a job
		# runs and throws.
		"0 8 * * *": ["erpnext_enhancements.offsite_backup.backup.watchdog"],
		# Hand-off SLA compliance summary — Friday 07:30 site TZ. A cron entry
		# rather than the "weekly" bucket because that bucket cannot pin a
		# weekday, and the 2026-08-06 meeting asked for Friday mornings
		# specifically. :30 keeps it clear of the 07:00/07:15 cluster above.
		"30 7 * * 5": ["erpnext_enhancements.process_steps.send_weekly_sla_digest"],
		# inventory (v1.532.0): Monday 07:00 site time, last week's new Items that fail the
		# Item Naming Schema, to the Purchasing Agent (the operations manager, 2026-09-24, TASK-2026-02238). Its own
		# key, used nowhere else in this dict ("0 7 * * *" above is a different key); a repeated
		# key would silently replace the entry it collided with. Judged by the same
		# item_naming_rules.audit the report and the KPI use. Recipients are Inventory Scanner
		# Settings.naming_digest_recipients; blank, or a week with nothing failing, sends
		# nothing. Reads only, so a deploy FLUSHDB costs at most one Monday's email.
		"0 7 * * 1": ["erpnext_enhancements.inventory_enhancements.item_naming_digest.send_weekly_digest"],
		# inventory (v1.730.0, ER-2026-1323810): the Reorder Board's morning digest, 07:20 site time, every
		# day (the operations manager, 2026-10-22: one daily digest, email + the Desk bell, to Inventory Scanner Settings'
		# reorder_alert_role, default Purchase Manager). Names only items that newly fell below their
		# reorder point (or whose snooze ended) since the last digest; nothing new, nothing sent. Its own
		# key, used nowhere else in this dict ("15 7 * * *" and "0 7 * * *" are different keys). The
		# memory is Reorder Watch rows, not a queued job, so a deploy FLUSHDB loses nothing: the scheduler
		# re-enqueues a due job it does not find in the queue, and an un-named line is still un-named.
		# Replaces ERPNext's auto-indent, which patches/disable_auto_material_requests switches off.
		"20 7 * * *": ["erpnext_enhancements.inventory_enhancements.reorder_board.send_daily_digest"],
		# Planner UX redesign P9 (v1.715.0, the operations manager's D16): Monday 06:15 site time, the weekly schedule
		# summary (the page Overview prints) to the managers named in Project Planner Settings >
		# Telling managers. OFF: it does nothing, before any query, unless weekly_summary_email is
		# ticked AND someone is named (the box ships unticked; backfill_weekly_summary_setting writes
		# its row). Its own key, used nowhere else in this dict ("15 6" is not "10 6", "45 6" or
		# "30 6 * * 1-5"); a repeated key would silently replace the entry it collided with. At most
		# one send per week through a Planner Digest Log row (a deploy FLUSHDBs redis). See
		# project_enhancements/planner_weekly_summary.py.
		"15 6 * * 1": ["erpnext_enhancements.project_enhancements.planner_weekly_summary.send_weekly_summary"],
		# workforce (v1.480.0): the supervisor digest -- yesterday's hours per person,
		# auto-closed intervals, tracking gaps, off-site clock-ins and pending time
		# correction requests, per team (Employee.reports_to) and company-wide for HR
		# Managers. 06:45 site TZ: after the 06:00 dispatch digest, before the 06:30
		# briefing batch has finished. Gated by Time Kiosk Settings.send_supervisor_digest;
		# a recipient with nothing to see gets no email.
		"45 6 * * *": ["erpnext_enhancements.workforce.digest.send_supervisor_digests"],
		# marketing (TASK-2026-01476): nightly read-only ad-spend pull -- Google Ads, Meta,
		# LinkedIn -> Ad Campaign / Ad Daily Metric / Ad Click. 03:25 site time: clear of
		# the 02:00 backup and QuickBooks' :00/:20/:40, and after every platform has closed
		# yesterday. A thin shim: master switch, 20-hour self-throttle, no-op unless a
		# platform is both switched on and connected, then one job on `long` with a fixed
		# job_id. Dormant: Marketing Settings.enabled and every platform flag ship 0.
		"25 3 * * *": ["erpnext_enhancements.marketing.core.tasks.nightly_ad_spend_sync"],
		# marketing (TASK-2026-01480): daily upkeep of the publishing connections' tokens,
		# one rule per connection -- Meta's Page token is checked by reading the Page,
		# LinkedIn's access token refreshed inside 7 days of expiry (and warned 30 days
		# before its non-rolling refresh token runs out), YouTube's refresh token exercised
		# so Google does not expire it for disuse. A dead credential is cleared and marked
		# Auth Failed rather than retried every night. 03:35, clear of the 03:25 ad pull.
		# Dormant: returns at once while Marketing Settings.enabled is 0.
		"35 3 * * *": ["erpnext_enhancements.marketing.publish.tasks.maintain_publishing_tokens"],
		# marketing (TASK-2026-01481): the publishing outbox sweep. The deploy FLUSHDBs the
		# queue and Frappe v16 wires no RQ retries, so this sweep over Social Publish Job.
		# available_at IS the timer for a scheduled post. Each run: reclaim lease-expired jobs
		# (back to Pending only if never dispatched, else Unconfirmed -- a public post must not
		# go out twice), then claim due jobs whose network may send and hand each to
		# run_dispatch on `long`. Every 5 minutes at :02/:07/..., off every other minute used
		# here. Dormant: returns at once while Marketing Settings.enabled is 0.
		"2-59/5 * * * *": ["erpnext_enhancements.marketing.publish.sweeper.sweep_publish_jobs"],
		# marketing (TASK-2026-01488): the engagement pull-back. Each published post's figures
		# for 90 days, into Social Post Metric (a lifetime total per date); YouTube's trailing
		# days are restated, and each job's cursor moves only on a clean pull. Only Connected
		# publishing connections; the publish switches play no part. Enqueues on `long`.
		# 03:50: after the 03:35 token upkeep. Dormant while Marketing Settings.enabled is 0.
		"50 3 * * *": ["erpnext_enhancements.marketing.publish.metrics_sync.nightly_social_metrics"],
		# marketing (v1.756.0): GA4 and Search Console stored by day, kept forever, for the
		# Marketing Performance page -- GA4 by total, landing page, channel, landing page x
		# source/medium, device, city; Search Console by total, page, query, page x query.
		# Restates the last 7 days (Search Console publishes final figures 2-3 days late) plus
		# any days missed, replacing each day the answer holds. Not gated by Marketing Settings:
		# it reads the GA4 Settings the nightly snapshot already uses. First, every source that
		# is ready and has never been backfilled gets its full history queued (GA4 and Search
		# Console the first night after deploy), and a backfill a deploy FLUSHDB dropped is
		# re-queued from its cursor (on its Marketing Sync Log row). Jobs on `long`.
		"40 3 * * *": ["erpnext_enhancements.marketing.performance.web_sync.nightly_web_sync"],
		# marketing (v1.756.0): Google Business Profile's daily calls, website clicks,
		# directions and impressions, and its reviews. Dormant: master switch AND
		# google_business_profile_enabled ship 0, and Google must approve API access first.
		"45 3 * * *": ["erpnext_enhancements.marketing.gbp.sync.nightly_business_profile_sync"],
		# marketing (v1.756.0): followers, reach and views per Social Account, through the
		# publishing connections' read scopes. 03:55, after the 03:35 token upkeep. Dormant:
		# master switch AND social_page_stats_enabled ship 0.
		"55 3 * * *": ["erpnext_enhancements.marketing.publish.page_stats.nightly_social_page_stats"],
		# marketing (v1.757.0): event markers for the trend -- each published Social Publish Job and
		# each new Campaign of the last 14 days becomes a Marketing Event, keyed by the record it came
		# from so a second run adds nothing (a missed night is caught up). Cheap, in-process.
		"5 4 * * *": ["erpnext_enhancements.marketing.performance.events.fill_events"],
		# marketing (v1.757.0): the marketing alerts -- Monday's week-over-week drop in sessions or
		# search clicks, a key page out of Google (URL Inspection), a 2-star-or-worse review, a
		# missed first-time call -- one email to the alert roles, each alert throttled by its own
		# Marketing Alert row. Runs from day one: alerts_paused ships 0 and every threshold is
		# backfilled. 06:15, after the night's pulls and before the 06:30 briefing.
		"15 6 * * *": ["erpnext_enhancements.marketing.performance.alerts.run_alerts"],
		# travel_management (Plan a Trip PR 4): trip change alerts. A save of a Booked or In
		# Progress trip records what changed for each person as a Pending Trip Change Alert
		# (notifications.on_trip_update); this sends each one once its last change is 10
		# minutes old, so a round of edits on Plan a Trip (a save per step) is one email.
		# Stamp-first (Sent, commit, then send). The rows are the timer, not a queued job,
		# because the deploy FLUSHDBs the queue: whatever is Pending when a deploy lands is
		# sent by the next tick. Its own key, used nowhere else in this dict ("2-59/5" above
		# is a different string); a repeated key would silently replace the entry it
		# collided with. Dormant: Travel Settings' Send Change Alerts has no default and
		# reads 0 until it is ticked (the operations manager, 2026-09-27), and with nothing Pending a tick is
		# one indexed query.
		"*/5 * * * *": ["erpnext_enhancements.travel_management.change_alerts.send_due_change_alerts"],
		# v1.899.0 -- give the old Service and Events jobs their SRV-/EVT- numbers (PRJ-00566 to SRV-00566),
		# with their visits and Drive folders, up to 40 jobs a run. Off until Projects Settings'
		# "Rename old Service and Events job numbers" is ticked; while it is off a tick is one read of that
		# Single. The Project table is the work list, so a deploy's FLUSHDB loses nothing. Every five
		# minutes from :03, the one offset no other key here uses ("*/5", "1-59/5", "2-59/5" and "4-59/5"
		# are taken); a repeated key would silently replace the entry it collided with. See
		# project_enhancements/job_number_rename.py.
		"3-59/5 * * * *": ["erpnext_enhancements.project_enhancements.job_number_rename.run_scheduled"],
		# ai_governance (v1.894.2): mark AI Pending Action cards past their expiry as Expired, every
		# 15 minutes instead of hourly. Approval already refuses an expired card (gating_api's own
		# check is the hard guarantee), so this only decides how long a dead card lingers in the
		# approver's list and count. Prod's expiry (`ai_pending_action_ttl_hours`) is 3 hours since
		# 2026-12-09, against the field's default of 1, so an hourly sweep added up to a third of a
		# card's life on top. Cost: one small query on a small table when nothing is due (status and
		# expires_at carry no index, so it scans tabAI Pending Action; trivial at today's volume, but
		# retention defaults to keep-forever). The operations manager's pick D1,
		# 2026-12-09. Its own key, used nowhere else in this dict; a repeated key would silently
		# replace the entry it collided with. Frappe 16.61's sync_jobs moves the existing hourly
		# Scheduled Job Type to Cron in place (it is found by method), so no patch is needed.
		"*/15 * * * *": ["erpnext_enhancements.ai_governance.tasks.expire_stale_pending_actions"],
		# Leave-by pings (calendar sync C3, v1.605.0): each person who ticked "Ping me at leave-by
		# time" on their Planner Resource gets one notice before they must leave for the first stop
		# of their day (bell, then a text, or an email). At most once per person per stop per day
		# through a Planner Ping Log row claimed before sending, so a deploy's FLUSHDB cannot
		# re-send; a tick may run up to 10 minutes late and still send. No Google request (cached
		# legs and the estimate only). Its own key, every five minutes from :04, because a repeated
		# key would silently replace the entry it collided with (and the travel line above is
		# pinned verbatim by tests/test_trip_change_alerts.py). Dormant: Project Planner Settings'
		# Leave-by pings defaults to off, and with it off a tick is one cached read. See
		# project_enhancements/leave_by.py.
		"4-59/5 * * * *": ["erpnext_enhancements.project_enhancements.leave_by.send_leave_by_pings"],
		# Claude Chat (v1.898.0): a question asked of Claude in Google Chat is a Claude Chat Request
		# row, answered by a queued job. The deploy FLUSHDBs the queue and restarts the workers, so a
		# request whose job RQ no longer holds is handled: Queued for five minutes, queued again once
		# (the job claims a request once, so a second copy is harmless); still waiting after ten
		# minutes, or Running past the job's timeout, marked Interrupted under a row lock (a job that
		# claimed or finished it meanwhile wins) and the person is told in Chat to ask again. A
		# request whose job is still queued or running is never touched. Its own key, every five
		# minutes from :01, because a repeated key would silently replace the entry it collided
		# with. With nothing Queued or Running a tick is one query, on the request's indexed status.
		"1-59/5 * * * *": ["erpnext_enhancements.claude_chat.sweep.sweep"],
	},
	"daily": [
		# Claude Chat (v1.898.0): delete finished Claude Chat Requests (each question, its answer
		# and its cost) older than Claude Chat Settings' retention, 90 days unless set. Queued and
		# Running rows are never deleted. With the module unused it deletes nothing.
		"erpnext_enhancements.claude_chat.sweep.purge",
		# Supplier Returns (v1.807.0): re-read the Debit Note of each return still waiting on
		# money. A debit note set against a later bill in Payment Reconciliation changes its
		# outstanding amount without any doc_event this app hears, so "Credit Received" would
		# otherwise wait for somebody to open the return. Reads and one save per return; sends
		# nothing (a return request goes only from a person's click); never raises.
		"erpnext_enhancements.inventory_enhancements.supplier_returns.sync_open_returns",
		# event rentals (v1.564.0): remind whoever placed a hold before it lapses, then release
		# lapsed holds (status Expired frees the fountains); and draft each confirmed rental's
		# balance invoice when delivery is Rental Settings.balance_days_before_delivery away. A
		# daily sweep, not a job per booking, because the deploy's Redis flush kills queued jobs.
		"erpnext_enhancements.asset_management.rental_holds.run_daily",
		"erpnext_enhancements.asset_management.rental_sales.draft_due_balance_invoices",
		# event rentals (v1.566.0): the four customer reminder emails (week out, site details,
		# day before, thank you), each OFF until turned on in Rental Settings, each once per booking.
		"erpnext_enhancements.asset_management.rental_reminders.run_daily",
		# quality (WI-075 sub-phase I): tell each project manager which inspection milestones
		# have come round on their jobs. Sub-phase C seeded seventeen milestones carrying a
		# trigger_basis and NOTHING read it, so a Build project could reach QA and the pre-final
		# commissioning check would come round only if somebody remembered.
		#
		# It NOTICES and never acts -- generating an inspection stays a deliberate act, because
		# one that appeared on its own is a draft nobody owns, aging in a list, looking like work
		# in progress. Due-ness is "reached or passed", not equality: build status is a Select
		# somebody types into, so a project can jump Procurement -> Ready for Install in one save
		# and an equality trigger would lose the inspection with nothing to see afterwards.
		# One digest per manager, and one milestone is mentioned again at most weekly.
		# No-op while Quality Settings has the module or notifications off.
		"erpnext_enhancements.quality.scheduling.sweep",
		# quality (WI-075 sub-phase J): the Annual review cadence, which ERPNext cannot run.
		# Its own daily quality_review.review() branches on Daily / Weekly / Monthly / Quarterly
		# and has NO Annual branch, so an Annual goal generates nothing, forever, with no error.
		# This handles Annual ONLY -- covering any of the other four would put a second review
		# beside every one core made, on the same goal, the same day, and nobody comparing two
		# identical reviews would guess why. goals.review_due RAISES if asked about one of them.
		"erpnext_enhancements.quality.reviews.generate_annual_reviews",
		# quality (WI-075 sub-phase L): master agreements coming up for renewal. 60 days' notice,
		# escalating to the Production Manager and President inside 14. Agreements with NO expiry
		# recorded get their own block in the digest -- reported as a gap in the record, never as
		# a lapse, because none of the existing sixteen has one.
		"erpnext_enhancements.quality.msa_enforcement.sweep_expiring_agreements",
		# quality (WI-075 sub-phase N): subcontractor scorecards for any CLOSED month that has
		# none yet, then the Supplier summary stamps. Daily rather than monthly on purpose -- a
		# prod deploy FLUSHDBs the queue redis on :11000 and silently destroys pending jobs, so a
		# monthly job caught by a deploy is a month with no scorecards and nothing to notice. A
		# daily job that fills gaps is self-healing, same as the Critical-NCR sweep in G.
		# No-op while Quality Settings has the module off, which is how it ships.
		"erpnext_enhancements.quality.scorecard_build.sweep",
		"erpnext_enhancements.quality.scorecard_build.refresh_all_supplier_fields",
		# training: re-grant Training Learner to anybody who owes a course and cannot
		# open it. `roles.grant_learner_role` is correct and always was; it is only
		# CALLED on Employee insert and on an Employee gaining a user_id, neither of
		# which fires again for somebody who already exists. So a direct grant wiped
		# by populate_role_profile_roles -- which rebuilds `roles` from the profile
		# union on every User save -- was never re-made, and two people with a due
		# course could not open it. Keyed on owing a course rather than on being an
		# Employee, because the obligation is what needs the role.
		"erpnext_enhancements.training.tasks.sweep_learner_roles",
		# training: move assignments past their due date into Overdue. A separate
		# pass rather than a side effect of the reminder job, because the status has
		# to be right whether or not notifications are switched on — the compliance
		# warning and the completion reports both read it. Must run BEFORE the
		# escalation below, which only looks at rows already marked Overdue.
		"erpnext_enhancements.training.tasks.refresh_overdue_status",
		# training: expire completions past expires_on and raise the recertification
		# assignment, so "does this tech hold a current cert" stays one indexed query rather
		# than a date calculation at read time. Re-dates an existing open assignment rather
		# than inserting a second, so it cannot collide with a material-change retake.
		"erpnext_enhancements.training.certificates.expire_and_recertify",
		# training: streaks decay at midnight; refresh the denormalised Training Learner
		# Stat rows the leaderboards read.
		"erpnext_enhancements.training.gamification.refresh_learner_stats",
		# training: escalate assignments that have stayed overdue past the course's
		# grace period to its escalation role. Gated in Training Settings; the
		# learner is excluded from their own escalation email.
		"erpnext_enhancements.training.tasks.escalate_overdue_assignments",
		"erpnext_enhancements.project_enhancements.send_project_start_reminders",
		"erpnext_enhancements.tasks.predictive_maintenance_scheduling",
		# maintenance renewal/rate engine: T-30 rate-change notices (§4.5). The
		# auto-renew/expire step runs inside predictive_maintenance_scheduling.
		"erpnext_enhancements.api.maintenance_renewal.send_rate_change_notices",
		# recurring billing (§4.2): draft period invoices for Monthly/Quarterly/
		# Annually contracts (base + rolled-up consumables), gated in Settings.
		"erpnext_enhancements.api.maintenance_billing.generate_recurring_invoices",
		# client sign-off by email (v1.614.0): write Expired on visit sign-off links past their
		# fourteen days, so the list says what the page already does (the page and the sign
		# endpoint read expiry from expires_on and never wait for this).
		"erpnext_enhancements.sapphire_maintenance.sign_off.expire_stale",
		# Service Call approval links (v1.778.0): a live link past its fourteen days is Expired, its
		# call Declined with the reason, and the Opportunity Lost (decision 2026-11-03: an expired
		# link marks it Lost). The page and the endpoints read expiry from expires_on themselves.
		"erpnext_enhancements.sapphire_maintenance.service_call_approval.expire_stale",
		# declined-card dunning: retry failed Stripe auto-charges on a schedule,
		# email the customer, and on exhaustion disable autopay + service hold.
		"erpnext_enhancements.stripe_payments.core.dunning.run_dunning_cycle",
		# contract e-signature housekeeping: retire timed-out signing links so the
		# list view is truthful, and re-send a signed copy that never landed.
		"erpnext_enhancements.project_enhancements.esign.tasks.expire_stale_requests",
		"erpnext_enhancements.project_enhancements.esign.tasks.retry_undelivered",
		# chase an unsigned agreement on the configured cadence, then tell the
		# contract owner once the last nudge goes unanswered.
		"erpnext_enhancements.project_enhancements.esign.tasks.send_signature_reminders",
		"erpnext_enhancements.script_migrations.customer.customer_inactivity_reminder",
		"erpnext_enhancements.script_migrations.project.update_elapsed_time_daily",
		"erpnext_enhancements.api.user_drafts.cleanup_stale_drafts",
		"erpnext_enhancements.api.time_kiosk.purge_old_location_logs",
		# QuickBooks: mirror new QBO attachments (Attachable files) onto their ERPNext
		# docs (WI-071). Daily and bounded (max_new) so it cannot run away; the one-time
		# historical backfill is a manual bench execute of attachments.sync_attachments.
		"erpnext_enhancements.quickbooks_online.core.tasks.sync_attachments_scheduled",
		# QuickBooks Record Matching Excel round trip (v1.721.0): delete exports and uploaded
		# imports older than 7 days from Home/QuickBooks Matching Excel. They hold customer and
		# vendor data, and nothing else ever removes an unattached private File.
		"erpnext_enhancements.quickbooks_online.core.matching_excel.delete_old_files",
		# Historical opportunities (v1.629.0, WI-024, decided 2026-10-13): recompute
		# Opportunity.custom_is_historical -- created before 2025-08-01 AND, in 90 days, no
		# person's comment, attachment, assignment or status change and no person-to-person
		# email on the deal (whoever logged it). Every won-without-project warning and the
		# Closed-Won and open-pipeline KPIs filter on it. Batched (one IN-list query per
		# source per 500 deals), writes only changed rows with update_modified=False, never
		# raises. NOT ordered against the nag below: each daily entry is its own Scheduled
		# Job Type and RQ job with no fixed order, so a deal that flips today can be counted
		# (or not) by the nag one day late. Harmless for a daily reminder, and deliberately
		# not coupled.
		"erpnext_enhancements.crm_enhancements.historical.refresh_historical_flags",
		"erpnext_enhancements.status_alerts.nag_unconverted_opportunities",
		"erpnext_enhancements.process_steps.escalate_overdue_steps",
		# travel_management — auto-advance must run before the reminders so
		# they see today's statuses
		"erpnext_enhancements.travel_management.tasks.auto_advance_trip_statuses",
		"erpnext_enhancements.travel_management.reminders.send_pre_travel_reminders",
		"erpnext_enhancements.travel_management.reminders.send_post_trip_expense_nudges",
		"erpnext_enhancements.api.briefing.purge_old_briefings",
		"erpnext_enhancements.kpi_dashboards.snapshots.purge_old_snapshots",
		"erpnext_enhancements.ai_governance.tasks.purge_old_action_logs",
		# Triton chat attachments: retire used ones past their retention date, and un-sent
		# chips after 24h. Time-based because Triton owns the conversation -- ERPNext never
		# observes a chat being deleted, so there is no other GC signal. Deleting the row
		# deletes its private File through core's remove_all, which is the whole reason the
		# file is anchored to a row instead of left orphaned.
		"erpnext_enhancements.triton_attachments.purge_expired",
		# product_feedback capture retention (WI-079 slice 2, the operations manager 2026-09-23): a request's
		# screenshots and capture-context file are deleted 180 days after it closes; its text,
		# decision and Task links stay. Clock is terminal_at, falling back to modified (never
		# earlier than the real close). Joins to File on capture artifacts only, so a cleaned
		# request drops out even if it keeps a PDF. Also deletes the panel's screenshot uploads
		# (capture-shot-*) still unattached after a day: filings that failed after the upload.
		"erpnext_enhancements.product_feedback.capture_jobs.purge_expired_capture_files",
		# Client-IP derivation (TASK-2026-01478): Error Log row if recent logins were recorded
		# from a Google load-balancer address instead of the visitor's. The fix is a hand-placed
		# nginx file on the VM (/etc/nginx/conf.d/00-realip.conf, source infra/configs/), so
		# a rebuilt VM undoes it silently -- and every IP-keyed rate limit, the web-lead
		# ingress's included, quietly becomes one global bucket. Read-only, ungated.
		"erpnext_enhancements.utils.client_ip.check_client_ip_derivation",
		# ...and the file itself (v1.872.0): Error Log row if /etc/nginx/conf.d/00-realip.conf is not
		# infra/configs/nginx-realip.conf. The startup script puts the previous copy back when the
		# repo's file fails nginx -t: TEST's first boot as a copy of prod did (a probe log format that
		# only the hand-written copy defines), so prod would at every boot and probably has -- while
		# working on that copy, which the login check above cannot see. Skips a machine our startup
		# script never ran on. Read-only apart from the row; realip_install_status is the by-hand look.
		"erpnext_enhancements.utils.client_ip.check_realip_install",
		# Disk space (v1.851.0): Error Log row when a filesystem the site needs -- the boot disk
		# with the bench and pre-migrate backups, the data disk with MariaDB and the site's files,
		# /tmp -- has under 15 GiB or 10% free (site config disk_space_alert_min_free_gib / _percent)
		# or under 5% of its inodes; and, on the disk that holds the pre-migrate backups, under
		# bench_update.sh's own refusal point plus 5 GiB, which the site config cannot lower. The
		# boot disk fills a few GB per Frappe upgrade, and deploys refuse once that backup has no
		# room; nothing else watched it.
		# Read-only, ungated. Runbook: infra/README.md, "Runbook: disk space on the production VM".
		"erpnext_enhancements.utils.disk_space.check_disk_space",
		# marketing: prune Marketing Raw Payload past raw_payload_retention_days, and nothing
		# else. Until v1.756.0 it also deleted Ad Click rows past 180 days that no Lead carried;
		# every metric table is kept forever now (the operations manager, 2026-10-29: "let's make sure we are
		# keeping a history"). No-op while the module is off.
		"erpnext_enhancements.marketing.core.tasks.daily_prune",
		# Re-enqueue Failed Drive Sync Log rows (uploads / recording exports)
		"erpnext_enhancements.google_drive.drive_sync.retry_failed_syncs",
		# Re-drive folder provisioning lost to a deploy FLUSHDB. retry_failed_syncs only
		# re-runs Failed log rows, and a job destroyed before it ran wrote no log row — so a
		# Customer/Opportunity inserted just before a merge to main keeps an empty
		# custom_drive_folder_id forever. Both provisioners are find-or-create (idempotent).
		"erpnext_enhancements.google_drive.drive_utils.resweep_missing_drive_folders",
		# Probe every linked Drive folder and stamp the records whose folder is
		# gone, so the "Open Drive Folder" button stops opening a Google 404
		"erpnext_enhancements.google_drive.drive_sync.reconcile_drive_links",
		# device_management (MDM/EMM): warranty lead-time + stale-attestation nudges
		"erpnext_enhancements.device_management.tasks.send_device_warranty_reminders",
		"erpnext_enhancements.device_management.tasks.nudge_stale_device_attestations",
		# accounting_intake: retry failed intake steps + purge old logs
		"erpnext_enhancements.accounting_intake.channels.retry_failed_intakes",
		"erpnext_enhancements.accounting_intake.channels.purge_old_intake_logs",
		# fleet_maintenance: refresh vehicle maintenance status (Due Soon / Overdue
		# as dates pass) + notify fleet managers on a new slip. Dormant unless enabled.
		"erpnext_enhancements.fleet_maintenance.tasks.refresh_fleet_status",
		# fountain_move: expire stale intake invites, chase requests stuck in a
		# status nobody watches, and catch photos whose Drive folders arrived late
		"erpnext_enhancements.crm_enhancements.fountain_move.invites.expire_stale_invites",
		"erpnext_enhancements.crm_enhancements.fountain_move.notify.digest_stuck_requests",
		"erpnext_enhancements.crm_enhancements.fountain_move.photos.sweep_unmirrored_photos",
		# workforce (v1.480.0): pick up Employee Pay Rate rows whose effective date has
		# arrived. The Employee on_update trigger only fires on a save, so a rate dated
		# next month would otherwise never reach Activity Cost until somebody touched
		# the record. Upsert; never touches an existing billing_rate.
		"erpnext_enhancements.workforce.costing.sync_all_activity_costs",
		# workforce (v1.480.0): re-drive project geocoding. The one-shot patch only
		# ENQUEUES, and a deploy FLUSHDBs the queue redis and destroys queued jobs, so
		# whatever is still missing is enqueued again here, bounded to 200 a day.
		# geocode_project is idempotent, so the overlap is harmless. Since v1.886.0 it also
		# re-geocodes a Geocoded point whose site text has moved (the Address hook's re-drive),
		# and skips an address Google already could not place until its text changes.
		"erpnext_enhancements.workforce.sites.backfill_missing_site_coordinates",
		# project planner routes (v1.578.0): re-drive the geocoding the Routes feature needs. The
		# shop's coordinates and every stop's address are geocoded from a Google call that the
		# routing module enqueues, and a deploy FLUSHDBs the queue redis and destroys queued jobs.
		# So each day this finds the addresses of open dated tasks and firm rental bookings that
		# still lack coordinates, and geocodes a bounded batch (40). Never raises; idempotent.
		"erpnext_enhancements.project_enhancements.routing.backfill_coordinates",
		# security (v1.755.0): email the admin alert recipients while an enabled System User holds no
		# role that asks for two-factor (frappe asks per role, and a new staff account starts with
		# none), while 2FA is off or bypassed site-wide, or while password or LDAP sign-in is on. It
		# watches the routes where frappe does ask for 2FA; it is NOT a backstop for the on_login
		# guard, whose routes never ask. Quiet when there is nothing to report; repeats daily until
		# there is not; never raises. See security_alerts.check_two_factor_coverage.
		"erpnext_enhancements.security_alerts.check_two_factor_coverage",
		# security (v1.826.6): email the same recipients while developer_mode, server_script_enabled
		# or allow_tests is on in the site configuration, at most once per setting per day. Password
		# sign-in is the two-factor check's (above) and is not repeated. Quiet when nothing is on;
		# never raises. See security_alerts.check_site_configuration.
		"erpnext_enhancements.security_alerts.check_site_configuration",
	],
	"daily_long": [
		# project planner labor forecast (Phase 4 follow-up, v1.589.0): Project Budget Line.labor_forecast on the Labor
		# line was computed only when a Project was saved, so it went stale as bookings and
		# clock-ins changed (the operations manager, 2026-10-09: "refresh it nightly"). This recomputes it for every
		# open project that has a Labor line (engine google=False: no Google calls) and writes it
		# with frappe.db.set_value(update_modified=False), only when it changed -- never
		# doc.save(), which would fire every Project hook and bump `modified` each night. One
		# project at a time, each in its own try and committed, capped at 500 projects / 20
		# minutes. On the long queue (the engine read per project is heavy); a no-op while the
		# Project Budget Line table or its labor_forecast column does not exist.
		"erpnext_enhancements.project_enhancements.planner_tracking.refresh_labor_forecasts",
		# Calendar sync (C2, v1.604.0): the nightly full repair. Every task, visit, projected visit,
		# day note and block in the window (Calendar Sync Settings: 14 days back to 180 ahead) is
		# reconciled, and stale projected events are removed. The deploy FLUSHDBs redis, which
		# destroys queued sync jobs; this is what redoes them. Unchanged items cost no Google call (a
		# content hash on Calendar Sync Link). Capped at 20 minutes. A no-op while the switch is off.
		"erpnext_enhancements.project_enhancements.calendar_sync.engine.nightly_repair",
		# Calendar time off in (C4, v1.606.0): the whole window of the Company Holidays & Vacations
		# calendar read again, every review decision re-applied, and imported blocks whose event has
		# gone removed (only after a complete listing). Redoes whatever the deploy's FLUSHDB lost.
		# A no-op unless "Read time off from Google" is ticked. See calendar_sync/time_off.py.
		"erpnext_enhancements.project_enhancements.calendar_sync.time_off.nightly_read",
	],
	"hourly": [
		# knowledge_base reference library (2026-11-25): queue again every Knowledge Source left
		# Pending for more than 15 minutes. Saving a source queues its read on the "long" queue, and the
		# deploy's FLUSHDB destroys queued jobs, so without this a source saved just before a merge
		# would wait forever. A source still Pending 3 hours after its last change is marked Failed
		# instead, so one that defeats its job cannot loop the queue. At most 50 a run; the job id is
		# per change and deduplicated. Does nothing while the table does not exist. See
		# knowledge_base/sources.py.
		"erpnext_enhancements.knowledge_base.sources.requeue_pending",
		# carrier_tracking (v1.819.0, ER-2026-1333277): ask FedEx and UPS about the packages on open purchase
		# orders. Does nothing and logs nothing until Carrier Tracking Settings has a carrier switched on with
		# credentials. At most 25 packages and 120 s a run, each package at most every 2 h, never-checked then
		# oldest-checked first; delivered, Other/unknown-carrier and stale rows are not polled. A carrier that
		# refused us, said "too many requests", failed at its token endpoint or gave an account- or request-wide
		# error is skipped for the rest of the run, and no package is counted for it; a refusal that may be
		# about one number is compared with the run's other packages before it counts (tracking.Round). Each
		# answer is committed on its own and a row whose save fails is set aside (one bad row cannot stop the
		# run), so a deploy's FLUSHDB costs one run and the next picks up. Never raises.
		# See carrier_tracking/tracking.py and poll_rules.py.
		"erpnext_enhancements.carrier_tracking.tracking.poll",
		# inventory (v1.730.0): the Reorder Board's Reorder Watch rows -- a row for each item and
		# warehouse that went at or below its reorder point (below_since, to the hour), snoozes that ran
		# out cleared for the next digest, rows for what recovered deleted. ~116 rules, reads with
		# ERPNext's own reorder helpers. Never raises. See inventory_enhancements/reorder_board.py.
		"erpnext_enhancements.inventory_enhancements.reorder_board.sync_watch",
		# training: drain Training Attempt progress still sitting in Redis from a
		# session that ended without a final beacon (closed laptop, dead phone,
		# killed tab). Bounds progress loss at one flush interval rather than a
		# whole lesson.
		"erpnext_enhancements.training.progress.flush_stale_attempts",
		# training: stat the GCS object behind every video asset, stamp
		# last_verified_on, and repair size/mime from what the bucket actually
		# holds. TrainingVideoAsset._derive_status has always deferred to this by
		# name while the module did not exist, so nothing ever moved an asset out
		# of Available -- a deleted video stayed green until a learner hit play.
		"erpnext_enhancements.training.drive_media.verify_video_assets",
		# QuickBooks Online sync jobs moved to staggered cron entries above to stop
		# the three from racing on the Settings doc (TimestampMismatchError). See the
		# "cron" section.
		"erpnext_enhancements.tasks.nudge_unsubmitted_maintenance_forms",
		# asset_management: recompute denormalised Asset rental status on booking-window
		# boundary crossings (update_asset_status otherwise only runs on a booking mutation, so
		# a booking made in advance never flips the asset when its window starts/ends).
		"erpnext_enhancements.asset_management.doctype.asset_booking.asset_booking.refresh_asset_statuses",
		# sapphire_maintenance: re-drive submissions whose on_submit background job never
		# ran (a prod deploy FLUSHDBs the queue redis and destroys queued jobs silently, so
		# a record submitted just before a deploy gets no Stock Entry/Timesheet/Invoice and
		# nothing reports it). Keyed on the absence of any processing Comment; the steps are
		# idempotent, so re-running a partially-run submission is safe. Same durability story
		# as product_feedback.sweep_stalled_breakdowns below.
		"erpnext_enhancements.api.maintenance_workflow.resweep_stalled_maintenance_submissions",
		# quality (WI-075 sub-phase G): re-drive Critical NCR alerts and chase the ones nobody
		# has acknowledged. Two independent passes, because they fail independently -- an alert
		# whose enqueue a deploy FLUSHDB destroyed was never sent at all, while a listed
		# recipient who was never reached has a row saying otherwise. Hourly so a destroyed
		# enqueue costs at most an hour; a recipient is still nagged at most once per calendar
		# day, because an hourly re-send trains people to filter exactly the message that must
		# not be filtered. No-op while Quality Settings has the module or notifications off.
		"erpnext_enhancements.quality.critical_alerts.sweep",
		# (ai_governance.tasks.expire_stale_pending_actions moved to its own "*/15 * * * *" key in
		# the "cron" section in v1.894.2.)
		# fountain_move: delete photos uploaded by someone who never submitted the
		# form. Without this the guest upload endpoint doubles as free storage.
		"erpnext_enhancements.crm_enhancements.fountain_move.intake.gc_orphan_intake_files",
		# Drive -> ERPNext half of the attachment sync (link-only shadows)
		"erpnext_enhancements.google_drive.drive_sync.sync_shadow_attachments",
		# mdm_integration: pull Miradore/Action1 device inventory + keep the
		# Action1 OAuth token alive + retry failed syncs (each throttled/guarded)
		"erpnext_enhancements.mdm_integration.tasks.refresh_action1_token",
		"erpnext_enhancements.mdm_integration.tasks.sync_devices",
		"erpnext_enhancements.mdm_integration.tasks.retry_failed_syncs",
		# accounting_intake: ingest new files dropped into the Drive watched folder
		"erpnext_enhancements.accounting_intake.channels.poll_watched_folder",
		# stripe_payments: backstop for missed webhooks + retry of errored events
		"erpnext_enhancements.stripe_payments.core.tasks.poll_pending",
		"erpnext_enhancements.stripe_payments.core.tasks.poll_payouts",
		"erpnext_enhancements.stripe_payments.core.tasks.retry_failed",
		# Re-charge autopay invoices whose enqueued charge job never ran (deploy FLUSHDB
		# between commit and execution). poll_pending/dunning only touch existing Stripe
		# Payment rows; this covers invoices that produced none. charge_saved_method is guarded,
		# and the sweep charges only what autopay on submit would (saved_methods.automatic_charge_allowed).
		"erpnext_enhancements.stripe_payments.core.tasks.sweep_missed_autopay",
		# v1.848.0 -- web_store: ask the website for every order modified in the last two days and
		# make a Web Order row for any paid one it has not seen, so a webhook lost to a restart costs
		# an hour at most. Read-only towards the website. Off while Web Store Settings is off.
		"erpnext_enhancements.web_store.tasks.poll_orders",
		# plaid_banking: refresh cached bank balances (self-throttled to
		# refresh_poll_minutes; skips while paused, so a dead link can't storm)
		"erpnext_enhancements.plaid_banking.core.tasks.scheduled_balance_refresh",
		# product_feedback: re-drive approvals whose Triton call never ran. This IS the
		# durability story for that feature — the prod deploy FLUSHDBs the queue redis, so
		# an ordinary successful deploy destroys queued jobs silently and `enqueue` has
		# already reported success. An Enhancement Request sitting in `Approved` with no
		# proposal is the observable trace a lost job leaves; nothing else is. ADR 0010.
		"erpnext_enhancements.product_feedback.breakdown.sweep_stalled_breakdowns",
		# product_feedback capture (WI-079 slice 2): note on each capture filed 20 min to 36 h
		# ago which Error Log belongs to each failed request in its snapshot. A job, not a
		# submit-time lookup, because v16 writes a 5xx's Error Log through deferred_insert on the
		# 0/15 cron, with owner = scheduler and creation = flush time -- so it matches on the
		# row's metadata (user, verb, path) inside the flush window. Idempotent per Error Log.
		"erpnext_enhancements.product_feedback.capture_jobs.match_capture_error_logs",
		# product_feedback release sync (WI-079 slice 4, ADR 0016 §5): a CHANGELOG section that
		# carries `Refs: ER-..., TASK-...` moves each named Task to Pending Review with
		# review_date +14 days and a comment naming the release -- only Tasks the feedback
		# pipeline created, only from Open/Working/Overdue, never to Completed. Acts only on
		# sections at or below the version tabInstalled Application records, which v16 writes
		# near the end of a migrate that got that far (frappe/migrate.py, update_versions), so a
		# half-installed deploy's CHANGELOG is never believed. Idempotent, and nothing is queued:
		# a deploy FLUSHDB costs an hour, never a transition. The marker is
		# Product Feedback Settings.release_sync_last_version, absent = process everything.
		"erpnext_enhancements.product_feedback.release_sync.sync_shipped_tasks",
		# workforce (v1.480.0): close clock-ins nobody clocked out of. An interval still
		# Open/Paused auto_close_after_hours (Time Kiosk Settings, 14) after it started
		# is closed at the pause time, else the last location fix, else start + limit,
		# flagged auto_closed with the rule that decided, and the employee + supervisor
		# are emailed. Per-interval try/except + commit, so one bad row cannot stop the
		# sweep; the candidate query only sees Open/Paused rows, so a closed one is
		# never revisited.
		"erpnext_enhancements.workforce.sweeper.auto_close_stale_intervals",
	],
	"weekly": [
		"erpnext_enhancements.tasks.suggest_truck_restocks",
		# one summary of every agreement still out for signature, so a link that
		# quietly went nowhere is visible without anyone remembering to look.
		"erpnext_enhancements.project_enhancements.esign.tasks.digest_awaiting_signature",
	],
}

# Ship per-session data to the desk client (frappe.boot.*).
# Currently: the live-collab doctype allowlist (frappe.boot.collab_doctypes),
# read from ERPNext Enhancements Settings — see boot.py and api/collab.py.
# Also frappe.boot.sf_normalize (form kit P2-B): the phone fields the Desk shows as
# (801) 555-0100, absent when site_config sets disable_value_normalization.
# And it takes the Opportunity Kanban row out of frappe.boot.module_sidebars["CRM"] for anyone
# who cannot read Opportunity: frappe never permission-checks a sidebar URL row (v1.735.0,
# setup/workspace_tweaks.drop_unreadable_sidebar_links).
# And it cuts frappe.boot.desktop_icons, the Desk home grid, down to the field technicians' eight
# (Maintenance, Morning Briefing, CRM, Projects, Time Kiosk, Travel, Training, Stock Scan, the same
# as their Dock rail) for anyone whose dock profile is Field Tech. Hides tiles only; System and
# Workspace Managers keep the whole grid (v1.751.0, setup/dock_profiles.trim_home_grid).
# And frappe.boot.triton_frame ({origin, url, page_context}), ONLY for a person Triton Assistant Settings
# puts on the framed Triton widget (v1.802.0, api/triton_frame.frame_config). Absent for everyone else,
# which is everyone until that setting is changed: its absence is what keeps the classic widget in charge.
extend_bootinfo = "erpnext_enhancements.boot.boot_session"

# ---------------------------------------------------------------------------
# Website routes.
#
# /feedback (ADR 0010) is one shell at www/feedback.html serving every sub-path, so a hard
# refresh at /feedback/request/ER-2026-00001 renders it rather than 404ing. Every
# notification product_feedback/notify.py sends links to exactly such a URL, so this rule is
# what makes those links work at all. Frappe v16 hands from_route to werkzeug's Rule
# verbatim, so the full converter set including <path:...> is available.
#
# TRAP, recorded because it is operational rather than visible in code: loading
# /feedback/request/X BEFORE this rule shipped caches that URL in the `website_404` cache
# until Redis is flushed. A full deploy FLUSHDBs Redis and clears it; a hotfix without a
# restart does not. So do not advertise a new route here to anybody before the deploy
# carrying it has landed.
#
# This list held a second, IDENTICALLY SHAPED rule for the chat SPA until v1.426.0
# (ADR 0011). It is named here because the shapes are twins and the next person editing this
# list is one careless line-delete away from taking /feedback's deep links down with it —
# which would 404 every link in every enhancement-request notification, and cache those 404s
# until the following full deploy.
#
# /marketing (TASK-2026-01487, v1.515.0) is the same shape again: one shell at
# www/marketing.html for the calendar, composer, media library and approval queue, so a
# refresh at /marketing/post/SPOST-00001 or /marketing/calendar/2026-10 renders it. The client
# routes itself (public/js/marketing/routes.js); the server never parses the path.
#
# /review (WI-079 slice 5, v1.571.0) is the same shape once more: www/review.html for the design
# Review Room, so a refresh or a shared link at /review/DR-2026-001/learner/L3/S04 renders it.
website_route_rules = [
	{"from_route": "/feedback/<path:feedback_path>", "to_route": "feedback"},
	{"from_route": "/marketing/<path:marketing_path>", "to_route": "marketing"},
	{"from_route": "/review/<path:review_path>", "to_route": "review"},
]

# Not Found under the routes of ERPNext's stock web forms that after_migrate keeps unpublished
# (v1.755.2). Once unpublished, a path under the Addresses form's route `address` fell through to
# frappe's print-view renderer and answered an error page instead of a 404. frappe asks every
# page_renderer before its own renderers and builds one per website request, so it is cheap, steps
# aside for a published form, and never raises. website_clear_cache drops its cached routes
# whenever frappe clears its website cache. The why is in setup/stock_web_forms.py.
#
# portals step 1: a portal account (a Website User) on any of ERPNext's stock portal pages (/orders,
# /invoices, /quotations, /shipments, /project, /timesheets, /material-requests, /rfq,
# /supplier-quotations, /purchase-orders, /purchase-invoices, /printview, /list, /portal and the
# DocType-named list and print routes behind them) is sent to /my-account. Unticking a Portal Settings
# menu row hides it and closes nothing. Staff and guests are untouched (the Desk prints through
# /printview; a shared-document link opens /printview?key= signed out). Matches the endpoint after
# website_route_rules, never raises, and does not overlap the web-form routes above. See
# portals/route_guard.py.
#
# Email campaigns (v1.932.0): a POST that would render another app's `unsubscribe` page (the
# newsletter app's /unsubscribe) gets a 403. That POST marks Email Group Member rows unsubscribed
# with no signature check, and a member row unsubscribed in any group refuses the address for every
# campaign. Campaigns use their own signed /email-preferences page. GET still renders the form; every
# other request passes after a method check; never raises. See
# marketing/email_campaigns/newsletter_guard.py.
page_renderer = [
	"erpnext_enhancements.setup.stock_web_forms.UnpublishedStockWebFormPage",
	"erpnext_enhancements.portals.route_guard.StockPortalRouteGuard",
	"erpnext_enhancements.marketing.email_campaigns.newsletter_guard.NewsletterUnsubscribePost",
]
website_clear_cache = ["erpnext_enhancements.setup.stock_web_forms.clear_route_cache"]

# Jinja methods available to Print Formats / web templates. A Water Feature Design's typed
# issues (the Design Review section) are exposed as a callable because the print sandbox cannot
# parse the stored JSON. we_fitting_schedule went in v1.771.0 (Fountain Designer phase H): no
# print reads it since the phase G formats, whose context is built by packet.we_print.
#
# The Project Schedule format draws Gantt bars as percentage-positioned divs, and
# a bar's left/width are a fraction of the project's whole date span. The print
# sandbox has no date arithmetic to compute that per row, and a Print Format
# renders server-side with no JavaScript (so the browser SVG renderer in
# public/js/gantt_widget/gantt_export.js cannot help) -- hence pre-computed rows.
jinja = {
	"methods": [
		"erpnext_enhancements.water_engineering.issues.we_design_issues",
		# Control-panel NEC panel schedule (circuits + service totals). The 430.24/
		# 430.62/Art.450 math can't run in the print sandbox, so it's computed here.
		"erpnext_enhancements.water_engineering.doctype.control_panel_design.control_panel_design.we_panel_schedule",
		# Submittal-packet helpers: the resolved title block, the two server-rendered
		# schematics (SVG), and the code-keyed standard-note list — all computed in
		# Python because the print sandbox can't build them.
		"erpnext_enhancements.water_engineering.packet.we_title_block",
		# The print context of a schema-2 design (Fountain Designer phase G): every Water
		# Feature Design format and the packet read their sheets from it (prints.build).
		"erpnext_enhancements.water_engineering.packet.we_print",
		"erpnext_enhancements.water_engineering.packet.we_circulation_schematic",
		"erpnext_enhancements.water_engineering.packet.we_electrical_oneline",
		"erpnext_enhancements.water_engineering.packet.we_standard_notes",
		"erpnext_enhancements.water_engineering.packet.we_standard_details",
		# A stored drawing (SVG text) reduced to the elements and attributes the module's own
		# drawing code emits, or "" when it is not one well-formed SVG: every Water Feature Design
		# format and the packet place a drawing only through it (water_engineering/svg_safe.py).
		"erpnext_enhancements.water_engineering.svg_safe.we_safe_svg",
		"erpnext_enhancements.project_enhancements.print_data.project_schedule_rows",
		"erpnext_enhancements.project_enhancements.print_data.project_task_rows",
		# The union of Purchase Order.project and Purchase Order Item.project, so the PO
		# print format and the PDF filename name the job the same way. The two fields can
		# disagree; a template working it out inline would be a third answer.
		"erpnext_enhancements.procurement_project.purchase_order_projects",
		# `PO-2026-00262-PRJ-00706` — the name the order goes by. The print format's
		# header and the downloaded PDF's filename are the same string because they are
		# this same call; two renderings of one idea drift.
		"erpnext_enhancements.po_pdf_filename.purchase_order_document_id",
		# The Pay Application cover letter's job and contact block (v1.889.0): our project number, the
		# customer's job number, the site address (four possible homes) and a phone and email, each
		# already HTML-escaped. Loads the saved application by name after a read check, never the doc
		# it is handed, and never raises (estimating/pay_app_letter.py).
		"erpnext_enhancements.estimating.pay_app_letter.ee_pay_app_letter",
		# The customer's maintenance visit report (Maintenance Record Print, v1.597.0): water
		# feature names, the contract line with the year, the chemistry charts (SVG) and the
		# fountain photo inlined, none of which the print sandbox can query or draw. Never
		# raises: the PDF is made in the finalize job and emailed. Like ee_trip_sheet below, it
		# reads the visit loaded again by name after a read check, never the doc it is handed
		# (a global is reachable from any template), and inlines only Files attached to it.
		"erpnext_enhancements.sapphire_maintenance.visit_report.maintenance_report",
		# The email design system (docs/email-design-system.md). Notification
		# bodies are Jinja strings edited through the Desk, so they reach the
		# shared chrome through these globals rather than {% extends %}: in a
		# child template anything outside a {% block %} is silently discarded,
		# and a mistyped extends path raises inside Notification.send()'s own
		# except, which logs an Error Log and drops the email.
		#
		# Registered as individual functions, NOT the module: get_jinja_hooks
		# exports every function of a module-valued entry into the global Jinja
		# namespace, and `wrap`/`table`/`render` reaching every Print Format and
		# web template on the site is not a trade worth making. The ee_ prefix
		# is what keeps them distinguishable there.
		"erpnext_enhancements.email_style.ee_email",
		"erpnext_enhancements.email_style.ee_button",
		"erpnext_enhancements.email_style.ee_doc_button",
		"erpnext_enhancements.email_style.ee_kv",
		"erpnext_enhancements.email_style.ee_table",
		"erpnext_enhancements.email_style.ee_kpis",
		"erpnext_enhancements.email_style.ee_callout",
		"erpnext_enhancements.email_style.ee_code",
		"erpnext_enhancements.email_style.ee_prose",
		"erpnext_enhancements.email_style.ee_pill",
		# v1.535.0: four Notification bodies called these from v1.331.0 but they were
		# never defined, so each of those emails would raise and be dropped.
		"erpnext_enhancements.email_style.ee_h",
		"erpnext_enhancements.email_style.ee_p",
		# WI-081: the assignment email's subject, title, ask, due date and button URL (the record,
		# not the ToDo form), computed once and read as fields: {% set a = ee_assignment(doc) %}.
		"erpnext_enhancements.email_style.ee_assignment",
		# v1.903.0: a project as people know it, "PRJ-00769 · Sample Plaza Fountain", for the
		# subjects and bodies that showed the number alone (the business owner's ask). A second
		# argument puts a record named after the project in front: ee_project(doc.get("project"),
		# doc.name) is "SRV-00769-2026-V004 · Sample Plaza Fountain". Number alone when the name
		# is blank or the read fails; never raises.
		"erpnext_enhancements.email_style.ee_project",
		# v1.903.0: where a finished visit's invoice stands, for "Maintenance Finalized", which
		# claimed a draft every time over a row that was always empty when it rendered
		# (sapphire_maintenance/visit_billing.py says why). {% set billing = ee_visit_billing(doc) %}.
		"erpnext_enhancements.email_style.ee_visit_billing",
		# v1.923.0: the personal email library's merge helpers (email_library.py, option P1 of
		# docs/email-templates-plan.md), for the starter Email Templates the composer's picker offers.
		# A template renders with the record's fields as top-level names, so they take doctype and
		# name: ee_greeting_name(doctype, name) is the contact's first name after a read check, else
		# "there"; ee_sender() and ee_sender_phone() are the person writing; ee_person(user or
		# employee) a member of staff on the record; ee_date(value) "Wednesday, March 3". Never raise.
		"erpnext_enhancements.email_style.ee_greeting_name",
		"erpnext_enhancements.email_style.ee_sender",
		"erpnext_enhancements.email_style.ee_sender_phone",
		"erpnext_enhancements.email_style.ee_person",
		"erpnext_enhancements.email_style.ee_date",
		# v1.926.0: the personal 1-on-1 templates' sign-off, <p>Thanks,<br>{{ ee_sign_off() }}</p>: the sender's full
		# name, title and phone, or their first name when the draft already carries their signature (the
		# Gmail add-on's tick, else whether they have an ERPNext email signature). Escaped; never raises.
		"erpnext_enhancements.email_style.ee_sign_off",
		# The letterhead logo URL. Computed in Python because it must be
		# absolute (an email client has no site origin) and cache-busted with
		# the deploy token, which is www/ page context, not a Jinja global.
		"erpnext_enhancements.email_style.ee_email_logo_url",
		# The print design system (docs/print-design-system.md). The Python-composed
		# formats bake this chrome in at after_migrate; the Jinja fixture format
		# (`Maintenance Record Print`) reaches the same functions through these
		# globals at print time. Individually and prefixed, for the reason above.
		"erpnext_enhancements.print_style.ps_page_open",
		"erpnext_enhancements.print_style.ps_page_close",
		"erpnext_enhancements.print_style.ps_letterhead",
		"erpnext_enhancements.print_style.ps_section_title",
		"erpnext_enhancements.print_style.ps_th",
		"erpnext_enhancements.print_style.ps_td",
		"erpnext_enhancements.print_style.ps_facts_open",
		"erpnext_enhancements.print_style.ps_fact",
		"erpnext_enhancements.print_style.ps_facts_close",
		"erpnext_enhancements.print_style.ps_signature_lines",
		"erpnext_enhancements.print_style.ps_style",
		# v1.535.0: how a value looks on paper -- an address without its trailing break,
		# a bare-digit phone as (801) 555-0100, a quantity as 1 rather than 1.0, a plain
		# description that keeps its line breaks, "Nos" as "ea", the DRAFT marker.
		"erpnext_enhancements.print_style.ps_address",
		"erpnext_enhancements.print_style.ps_phone",
		"erpnext_enhancements.print_style.ps_qty",
		"erpnext_enhancements.print_style.ps_rich",
		"erpnext_enhancements.print_style.ps_line",
		"erpnext_enhancements.print_style.ps_uom",
		"erpnext_enhancements.print_style.ps_state",
		# Form kit P3.4: dates in the print style every channel shares (utils.normalize):
		# 10/14/2026, 10/14/2026 2:00 PM, 2:00 PM. Not frappe.format, which prints 24-hour.
		"erpnext_enhancements.print_style.ps_date",
		"erpnext_enhancements.print_style.ps_datetime",
		"erpnext_enhancements.print_style.ps_time",
		# v1.535.0: what a format cannot find for itself. The party block (name, address,
		# Attn, phone, email) walks the document -> its Contact -> its Address -> the party
		# record, because this site keeps phones and emails in the app's own custom fields
		# that ERPNext never copies onto a document; and the taxes table is split into the
		# QuickBooks billable-expense lines it also holds and the tax it is named for.
		"erpnext_enhancements.print_lookup.ps_party",
		"erpnext_enhancements.print_lookup.ps_rfq_suppliers",
		"erpnext_enhancements.print_lookup.ps_charge_rows",
		"erpnext_enhancements.print_lookup.ps_tax_rows",
		# The Trip Sheet print format's data (travel_management/print_formats/trip_sheet.html):
		# the whole trip, or one person's with &as=<employee> on the link, and the cost total
		# only on a travel coordinator's whole-trip sheet. The template prints this and never
		# `doc.*`: every money field on Travel Trip is permlevel 0 and the Employee role may
		# print a trip, so only what the server hands the template keeps a crew member's copy
		# free of money. It re-checks read/print on the trip, since a global is reachable from
		# any template on the site, on the trip as saved (loaded again by name: the print view
		# also renders a document posted as JSON), and prices no emailed copy (the email queue
		# renders an attachment later, as Administrator).
		"erpnext_enhancements.api.travel.ee_trip_sheet",
		# The Knowledge Base's two print formats (knowledge_base/setup_print_formats.py) are this
		# one call: a Knowledge Article, or a version's preview, drawn as the company register's
		# template for its kind (POL-0002/0003/0004). Like the Trip Sheet's global, it loads the
		# record again by name and checks read permission itself, because the print view also
		# renders a document posted as JSON and a global is reachable from any template; and it
		# writes the article's own pictures into the page, so the chrome PDF engine never has to fetch
		# a private file over the network (it has no session in a job). kb_ prefix, for the reason above.
		"erpnext_enhancements.knowledge_base.printing.kb_document",
		# How a date or time looks on paper, in an email and in an SMS (docs/app-design-system.md,
		# "Dates and times"): `10/14/2026` and `10/14/2026 2:00 PM`, whatever the Desk's own
		# format is. Thin wrappers over utils/normalize.py, which imports no frappe. Individually
		# and prefixed (sf_), for the reason the ee_/ps_ globals are. No existing format or
		# template calls them yet.
		"erpnext_enhancements.utils.date_display.sf_date",
		"erpnext_enhancements.utils.date_display.sf_datetime",
		"erpnext_enhancements.utils.date_display.sf_time",
		# How a phone looks in the same places (form kit P2-B): `(801) 555-0100 x123` for a
		# number stored `+18015550100,123`. A thin wrapper over normalize.phone_display, sf_
		# prefixed and registered on its own like the three above. Notification bodies and
		# email templates that print a registered phone field call it.
		"erpnext_enhancements.utils.value_display.sf_phone",
		# The customer portal's nav bar (templates/includes/sf_portal_nav.html, custom pages S6a)
		# shows "Rent a Fountain" only while Rental Settings.public_request_form is on: the page
		# 404s while it is off. Read-only and never raises; ee_ prefixed for the reason above.
		"erpnext_enhancements.asset_management.rental_requests.ee_rent_form_enabled",
	],
}

# Every print format renders through this hook (www/printview.py get_rendered_template takes the
# LAST app's entry). Ours renders with the previous entry (frappe's own utils/pdf.py) and raises a
# flag while it does, because until v16.61 frappe rendered a print format with no flag of its own,
# unlike frappe.render_template: knowledge_base/template_guard.py then refuses any read of the
# knowledge base's drafts table from inside a print format (2026-10-01). From v16.61 frappe's own
# template flag is up inside every print as well, so the hook also records whether each print began
# outside every template and script, which the knowledge base's own print exemption needs (v1.894.1).
# It changes nothing else.
pdf_body_html = "erpnext_enhancements.knowledge_base.template_guard.pdf_body_html"

# Run BEFORE each `bench migrate` (in pre_schema_updates, before fixture sync).
before_migrate = [
	# FIRST: refuse to migrate a build older than the one that last migrated this site (v1.682.1).
	# Fixture sync is additive and removal patches run once, so an older build's fixtures bring
	# back every customization a later release retired, for good: on 2026-07-18 one did, and 14
	# retired Custom Fields (12 blank "Comments" tabs, Opportunity's old Lost Reason) stayed for
	# three months. The site's Installed Application row still holds the previous version here;
	# v16 updates it only after fixture sync. Override per site with
	# allow_erpnext_enhancements_downgrade in site_config. See setup/downgrade_guard.py.
	"erpnext_enhancements.setup.downgrade_guard.refuse_downgrade",
	# Rebuild the app -> modules map from every app's modules.txt BEFORE model sync.
	# ADDING A MODULE TO modules.txt IS NOT ENOUGH ON AN ALREADY-INSTALLED SITE.
	# frappe.model.sync.sync_for() iterates frappe.local.app_modules, NOT modules.txt.
	# That map is snapshotted once in frappe.init() out of the redis key "app_modules"
	# and nothing in `bench migrate` rebuilds it -- SiteMigration.setUp()'s
	# frappe.clear_cache() deletes the key but does not call setup_module_map(). So a
	# migrate that starts with a stale snapshot walks the PREVIOUS release's module
	# list: a module added in the release being deployed is never walked, no DocType
	# is imported, no table is created, no Module Def is made, every post_model_sync
	# patch touching those tables burns its Patch Log entry against a missing schema --
	# and the migrate exits 0. That is how v1.261.0 shipped ten Chat DocTypes and
	# installed none of them (2026-08-09). It is a race, not a certainty: this deploy
	# FLUSHDBs the cache AFTER the migrate, so whether the key is stale depends on what
	# last wrote it (typically the once-a-minute scheduler tick).
	# before_migrate is Frappe's pre_schema_updates, i.e. before BOTH patch phases and
	# before sync_all() -- the only window where this helps. See setup/module_map.py;
	# the one-shot twin is patches/refresh_module_map.py and the CI guard is
	# tests/test_module_installability.py.
	"erpnext_enhancements.setup.module_map.refresh_app_module_map",
	# Drop stale Role Profile document locks so fixture sync can't crash with
	# DocumentLockedError. Frappe core's RoleProfile.on_update queue_action locks
	# the doc and defers "resave all users" to the long queue; the deploy's Redis
	# FLUSHDB destroys that job before it can unlock, orphaning the lock for up to
	# 3h. A second migrate inside that window then aborts here. See document_locks.py.
	"erpnext_enhancements.setup.document_locks.clear_stale_role_profile_locks",
]

# Run once, during `bench install-app`, BEFORE core's add_module_defs and sync_for.
before_install = [
	# The same stale-snapshot hole as before_migrate above, on the install path, which
	# before_migrate does not cover. Core does guard this -- but on the APP, not the
	# module: install_app only refreshes when `name not in frappe.local.app_modules`,
	# and setup_module_map(include_all_apps=True) maps every app on the bench whether
	# installed on this site or not. So erpnext_enhancements is already a key in the
	# snapshot before it is installed here, the condition is False, no rebuild happens,
	# and sync_for walks whatever module list the redis key happened to hold. Safe to
	# return None: install_app aborts only on a literal False.
	"erpnext_enhancements.setup.module_map.refresh_app_module_map",
]

# Run once, at the end of `bench install-app`.
after_install = [
	# WHY ANYTHING IS HERE AT ALL, kept because the reason is not chat-specific and the
	# eight chat entries that used to demonstrate it went in v1.426.0 (ADR 0011):
	# after_migrate does NOT run during install-app -- core runs before_install,
	# after_install and after_sync only -- and install-app writes the whole of patches.txt
	# to Patch Log as already-executed. So anything a patch would have created on an
	# existing site simply never exists on a fresh one unless it is ALSO named here, as the
	# same idempotent callable the after_migrate backstop uses. Every entry in this list is
	# contractually forbidden from raising: a failure here must never abort an app install.
	#
	# Desk tile artwork -- the same callable as the after_migrate entry below, and here
	# for the usual reason: after_migrate does NOT run during `bench install-app`, so a
	# fresh site would show grey letter avatars until somebody happened to run a migrate.
	"erpnext_enhancements.setup.desktop_icons.sync_desktop_icons",
	# hr_enhancements (WI-072). Same reason as everything above: install-app writes the
	# whole of patches.txt to Patch Log as already-executed, so a fresh site would get the
	# Position DocType and the Credential Type DocType with no rows in either -- an empty
	# ladder and an empty credential register that both look deliberately configured.
	# Both are insert-only and safe to run twice. They need only doctypes, which exist by
	# `sync_for` (frappe v16 `installer.py`: sync_for, then after_install).
	"erpnext_enhancements.patches.seed_positions_from_designations.execute",
	"erpnext_enhancements.patches.seed_credential_types.execute",
	# Stock Scan "Bought on a store run" (v1.536.0): the three Purchase Receipt fields a store-run
	# line writes (run id, receipt photo, receipt total). Same reason again -- the patch never runs
	# on a fresh site, and without the fields the page keeps the door shut and says "being set
	# up" for ever. create_custom_fields(update=True): idempotent, and the patch never raises.
	"erpnext_enhancements.patches.add_store_run_receipt_fields.execute",
	# Job-site warehouses (v1.801.0): Warehouse.custom_job_site_project, the field that makes a
	# warehouse a job's site. Same reason once more -- the patch never runs on a fresh site.
	# Only the field: the group and the setting wait for a real warehouse tree, which a fresh
	# site does not have (the patch's own steps skip without Inventory - SF). Never raises.
	"erpnext_enhancements.patches.add_job_sites_warehouse.install_field",
	# Project Shelf locations (v1.856.0): Warehouse.custom_project_shelf, the tick that makes a location
	# (or every location under a group) part of the Project Shelf. Same reason -- the patch never runs on
	# a fresh site. Only the field: a fresh site has no shelf to tick. Never raises.
	"erpnext_enhancements.patches.add_project_shelf_locations.install_field",
	# portal hardening (v1.755.0): the same callable as the after_migrate entry below, so a fresh
	# site does not serve ERPNext's stock web forms tasks, issues and addresses (or their portal
	# menu rows) until its first migrate. ERPNext installs first, so the forms exist. Never raises.
	"erpnext_enhancements.setup.stock_web_forms.unpublish_stock_web_forms",
	# Project permission levels (v1.847.0): the same reason once more. Without these a fresh site
	# would get the fixture Property Setters that put ERPNext's eight money totals at level 3 and the
	# labor forecast at level 2, but no Custom DocPerm row granting either level, so nobody but
	# Administrator could read them. Both need only Role and Custom DocPerm, which exist by now; both
	# run setup_custom_perms first, skip roles the site lacks, insert only what is missing, and never
	# raise, so they are safe to run again on the migrate that follows.
	"erpnext_enhancements.patches.grant_project_revenue_visibility.execute",
	"erpnext_enhancements.patches.grant_labor_forecast_visibility.execute",
	# Bank Reconciliation Tool for the Finance Team (v1.934.0): the same shape and the same reason.
	"erpnext_enhancements.patches.grant_bank_reconciliation_to_finance_team.execute",
	# estimating B6: the three pay application print formats, for the reason at the top of this
	# list (install-app runs no after_migrate). The same idempotent, never-raising upsert.
	"erpnext_enhancements.estimating.setup_pay_application_print_formats.ensure_pay_application_print_formats",
]

# Run at the END of `bench install-app`, after fixtures have synced.
#
# The distinction from after_install is not cosmetic. v16's `installer.install_app`
# runs: sync_for -> add_to_installed_apps -> **after_install** -> sync_jobs ->
# **sync_fixtures** -> sync_customizations -> **after_sync**. So a callable that needs
# a FIXTURE Custom Field must hang here and not on after_install, where the column does
# not exist yet. Exactly the same ordering trap as the migrate path, where
# sync_fixtures runs after the post-model-sync patches.
after_sync = [
	# Places every Employee on the Position ladder. Writes `Employee.custom_position`,
	# which is a fixture Custom Field -- hence here rather than in after_install.
	# One-shot: it stamps itself and afterwards only touches employees created since,
	# so clearing somebody's position by hand is never overruled on the next deploy.
	"erpnext_enhancements.patches.seed_positions_from_designations.map_employees_to_positions",
]

# Run after each `bench migrate` (from global_enhancements)
after_migrate = [
	"erpnext_enhancements.setup.custom_fields.create_primary_contact_fields",
	# Lead triage (v1.502.0): stamp Lead.custom_first_response_at from Communications that
	# predate the hook, so the metric has a history. Here, not in patches.txt, because the
	# column is a FIXTURE Custom Field and sync_fixtures() runs after the post-model-sync
	# patches. Fills blanks only; one cheap statement on every later migrate.
	"erpnext_enhancements.crm_enhancements.lead_triage.backfill_first_responses",
	"erpnext_enhancements.setup.supplier_groups.create_supplier_group_customizations",
	# Hide the "Project" DocType link in the core Projects module sidebar (user request).
	# Before frappe 16.50 it drops the row from the Workspace Sidebar; from 16.50, which
	# draws module sidebars from `Sidebar` instead, it sets `hidden` on ERPNext's own row
	# rather than adding a Custom Sidebar layer, which would reorder the sidebar (v1.576.1).
	# Re-applied after an ERPNext re-import; logs instead of raising.
	"erpnext_enhancements.setup.workspace_tweaks.hide_core_sidebar_items",
	# Put the Project Planner (after Task) and its Crew Utilization report (with the module's
	# reports) into the core Projects module sidebar (the operations manager, 2026-10-09). frappe 16.50 reads the
	# base sidebar from ERPNext's own rows in idx order, so the rows go in at the right idx;
	# a Custom Sidebar layer would append at the very end or reorder the module. Skips a link
	# already there (hidden or not), re-adds after an ERPNext re-import, logs instead of raising.
	# Since v1.735.0 also the Opportunity Kanban as the CRM sidebar's first row, so CRM opens on
	# it (the dock usage audit of v1.734.0).
	"erpnext_enhancements.setup.workspace_tweaks.add_core_sidebar_items",
	# Same audit: Purchase Order and Material Request moved up under Home in the Buying sidebar,
	# and CRM's dashboard row renamed from "Home" to "Dashboard" now that CRM opens on the Kanban.
	# Renumbers ERPNext's own rows' idx with db.set_value, only where it differs, so a second
	# migrate writes nothing; re-applied after an ERPNext re-import; logs instead of raising.
	"erpnext_enhancements.setup.workspace_tweaks.arrange_core_sidebar_items",
	# The Dock rail per job (v1.734.0, the operations manager 2026-10-23). Keeps the site's layer of ERPNext's dock
	# (Buying, Stock, Projects, Opportunities, CRM) and each enabled System User's own layer on
	# their dock profile: the User's Dock Profile, else the first profile their Role Profiles
	# match. Every migrate, so an entry an app adds later reaches those layers as a hidden row.
	# Writes only a layer that is missing or still the app's: once someone arranges theirs in
	# Manage Dock it is theirs. After fixture sync, which adds User.custom_dock_profile; logs
	# instead of raising (setup/dock_profiles.py).
	"erpnext_enhancements.setup.dock_profiles.apply_dock_profiles",
	# Desk home-grid tile artwork. Every tile this app contributes rendered as a grey
	# letter avatar because create_desktop_icons_from_workspace() assigns `icon.app_name`,
	# a field Desktop Icon does not have (the real one is `app`) -- so `app` stays NULL,
	# the filename-convention icon lookup fails its first guard, and the letter avatar is
	# the only branch left. We set `logo_url`, which that upstream bug cannot reach. Also
	# creates the tile -- and the Workspace Sidebar without which a tile never renders --
	# for a workspace added after install, which core only ever does at install time. And
	# (WI-080 PR 4 review) appends the Knowledge Base tile to every saved home-screen layout
	# (Desktop Layout) that lacks it: v16 draws a saved layout instead of the site's icons and
	# never adds a later icon to it (setup/README.md).
	# Idempotent, and contractually cannot raise: a desk tile is not worth a failed migrate.
	"erpnext_enhancements.setup.desktop_icons.sync_desktop_icons",
	# Mermaid.js Process Document charts — repo is the source of truth
	"erpnext_enhancements.setup.process_documents.sync_process_documents",
	# Projects-module dashboard widgets (Custom HTML Blocks) — repo is the source
	# of truth; upserts the blocks from "Custom HTML Block/" and places them on Home.
	# Also puts ERPNext's Projects workspace back on our layout (Projects Dashboard
	# first) when it holds exactly ERPNext's shipped content: an ERPNext upgrade that
	# bumps projects.json re-imports it over the site's layout, as 16.50.0 did on
	# 2026-10-06 (v1.576.1). Must run after model sync, which is when that re-import
	# happens; a layout someone chose is kept (setup/README.md).
	"erpnext_enhancements.setup.custom_html_blocks.sync_custom_html_blocks",
	# hr_enhancements (WI-072): place every Employee on the Position ladder. NOT in
	# the seeding patch, because the column it writes is `Employee.custom_position`
	# -- a FIXTURE Custom Field, and `sync_fixtures()` runs in post_schema_updates,
	# after the post-model-sync patches. A patch doing this would map nobody on the
	# migrate that introduces the field, then record itself in Patch Log and never
	# run again. Idempotent: writes only where custom_position is empty.
	"erpnext_enhancements.patches.seed_positions_from_designations.map_employees_to_positions",
	# accounting_intake: link each Employee to their reimbursement Supplier, which is
	# how an out-of-pocket receipt becomes a draft Purchase Invoice on a site with no
	# hrms. Here as well as in patches.txt for the same ordering reason as the line
	# above: the column is a FIXTURE Custom Field, sync_fixtures() runs after the
	# post-model-sync patches, and a patch that returns having done nothing still
	# records itself in Patch Log and never runs again. Idempotent -- writes only
	# where the field is empty, so a human's correction is never overwritten.
	"erpnext_enhancements.patches.link_reimbursement_suppliers.link_reimbursement_suppliers",
	# Ten Employee fields (cost to company, bank details, passport, health) move to
	# permlevel 1 via Property Setter fixtures, and on its own that hides them from
	# EVERYBODY -- no role on this site holds any permission at level 1. This grants
	# it to HR Manager and System Manager. Here as well as in patches.txt because
	# the Property Setters are fixtures and sync_fixtures() runs after the
	# post-model-sync patches. Idempotent; never raises.
	"erpnext_enhancements.patches.protect_employee_compensation_fields.grant_employee_field_permissions",
	# device_management (MDM/EMM): Employee "Assigned Devices" panel field
	"erpnext_enhancements.device_management.setup.create_device_employee_fields",
	# accounting_intake: Supplier Drive folder id (document filing)
	"erpnext_enhancements.accounting_intake.setup.create_supplier_drive_field",
	# accounting_intake: QBO write-back fields on Purchase Invoice / Payment Entry
	"erpnext_enhancements.accounting_intake.setup.create_qbo_writeback_fields",
	# stripe_payments: Stripe id back-reference fields + Stripe/ACH Modes of Payment
	"erpnext_enhancements.stripe_payments.setup.create_stripe_custom_fields",
	"erpnext_enhancements.stripe_payments.setup.create_stripe_modes_of_payment",
	# web_store (v1.848.0): Sales Order.custom_web_order, the unique link to the Web Order a Sales
	# Order records. Made here because it links to a DocType this module ships.
	"erpnext_enhancements.web_store.setup.create_web_store_custom_fields",
	# water_engineering: pump-spec fields on Item (rated flow/head + nameplate) +
	# the DOC-0028 starter pump catalog, so the design spine resolves a pump. Runs
	# on every migrate (idempotent + guarded) — Frappe Cloud gets it on deploy with
	# no shell needed.
	# marketing: fill the Marketing Settings defaults into the EXISTING tabSingles row.
	# A `default` on a new field of a Single never reaches a row that already exists, and
	# this module ships dormant -- the shape where the first save of the settings page is
	# the one you need and the one that fails (Chat Settings, v1.277.3). Also in
	# patches.txt; here as the backstop for a site whose Patch Log already has the entry.
	# Idempotent, fills missing rows only, and must never raise.
	"erpnext_enhancements.patches.backfill_marketing_settings_defaults.backfill_marketing_settings_defaults",
	# carrier_tracking (v1.819.0): the same fill-missing-rows backfill for Carrier Tracking Settings, the FedEx and
	# UPS credentials Single. New in this release, so today it only materializes the off switches and the Sandbox
	# choices; on every later migrate it gives a newly added field its default. Never raises.
	"erpnext_enhancements.patches.backfill_carrier_tracking_settings_defaults.backfill_carrier_tracking_settings_defaults",
	"erpnext_enhancements.water_engineering.setup.ensure_pump_catalog",
	# water_engineering: the aquatic-equipment catalog (filters, heaters, chem feed,
	# controllers, skimmers, VGB drains, therapy jets, gauges) — Item custom spec
	# fields gated on custom_equipment_class + the Fika reference items. Idempotent +
	# guarded; feeds the equipment schedule and the filter/heater/VGB cross-checks.
	"erpnext_enhancements.water_engineering.setup.ensure_equipment_catalog",
	# water_engineering: generic starter Nozzle Profiles so orifice nozzles compute
	# immediately (idempotent + guarded; flagged generic — replace with cut-sheet data).
	"erpnext_enhancements.water_engineering.setup.ensure_nozzle_profiles",
	# water_engineering: starter Standard Notes for the submittal packet's SP-5
	# notes sheet (health-dept boilerplate keyed to code articles). Idempotent +
	# guarded; the engineer edits/adds per jurisdiction.
	"erpnext_enhancements.water_engineering.setup.ensure_standard_notes",
	# water_engineering: starter Standard Details (schematic SVG placeholders) for
	# the packet's SP-4 details sheet. Idempotent + guarded; replaced with cut-sheets.
	"erpnext_enhancements.water_engineering.setup.ensure_standard_details",
	# water_engineering: the Water Feature Design print formats (Design Report, Engineering
	# Calculations, Schedules, Drawings, Budget Proposal, Operations and Winterization, Packet)
	# (idempotent + guarded; re-upserts the HTML so template edits deploy on migrate).
	"erpnext_enhancements.water_engineering.setup_print_formats.ensure_water_print_formats",
	# water_engineering: workspace triage Number Cards over the denormalized
	# issue counters (Designs with Blockers / Ready to Issue). Idempotent + guarded.
	"erpnext_enhancements.water_engineering.setup.ensure_water_number_cards",
	# fleet_maintenance: the Vehicle Maintenance Checklist Print Format (idempotent
	# + guarded; re-upserts the HTML so template edits deploy on migrate).
	"erpnext_enhancements.fleet_maintenance.setup_print_formats.ensure_fleet_print_formats",
	# product_configurator: Item provenance field (marks configurator-generated
	# Items so regenerate can safely reuse them), and since v1.827.0 the
	# configuration link on Quotation Item and Sales Order Item (Make Sales Order
	# copies it across) + the Build Instructions / QC Checklist / Pricing Summary
	# Print Formats (idempotent + guarded). The Pricing Summary is also what
	# Create Quotation attaches to the Quotation.
	"erpnext_enhancements.product_configurator.setup.create_configurator_item_fields",
	"erpnext_enhancements.product_configurator.setup_print_formats.ensure_configurator_print_formats",
	# product_fulfillment (v1.828.0): the Product Unit Label (Serial No) and the Pre-Shipment Test
	# Certificate (Quality Inspection). Upserted so template edits deploy; guarded. ABOVE
	# ensure_chrome_pdf_generator, like the rest.
	"erpnext_enhancements.product_fulfillment.setup_print_formats.ensure_print_formats",
	# product_fulfillment (v1.829.0): every Product Build Settings default with no tabSingles row gets
	# one, never over a stored value, so a field added later (Email the Customer When It Ships) is not
	# saved as 0 by the next person to save the page. Also a patch. Never raises.
	"erpnext_enhancements.patches.backfill_product_build_settings_defaults.backfill_product_build_settings_defaults",
	# enhancements_core: the supplier-facing Purchase Order print format. Procurement
	# has no module of its own (po_approval / po_segregation / procurement_project sit
	# at the app root) and a Print Format needs a real Module Def, so it lands in the
	# catch-all. Idempotent + guarded like the others.
	"erpnext_enhancements.enhancements_core.setup_print_formats.ensure_enhancements_core_print_formats",
	# enhancements_core: the three customer-facing sales formats — Quotation, Sales
	# Order, Sales Invoice (WI-020). Same module and same reason as the Purchase Order
	# format above; selling has no module of its own here either. These are what the
	# customer receives from 2027-01-01, and before this they fell back to the stock
	# unbranded `* Standard` formats. Like the certificate below, this MUST sit ABOVE
	# ensure_chrome_pdf_generator so that function sees them.
	"erpnext_enhancements.enhancements_core.setup_sales_print_formats.ensure_sales_print_formats",
	# enhancements_core: the other five procurement documents in the Purchase Order's design —
	# Material Request, Request for Quotation, Supplier Quotation, Purchase Receipt, Purchase
	# Invoice. Same module and same reason as the order's format. MUST sit ABOVE
	# ensure_chrome_pdf_generator, or they render on wkhtmltopdf.
	"erpnext_enhancements.enhancements_core.setup_procurement_print_formats.ensure_procurement_print_formats",
	# inventory_enhancements (v1.807.0): "Supplier Return - Sapphire", the PDF attached to a
	# return request and the paper that goes in the box, built from the same fragments as the
	# five above. Idempotent + guarded. MUST sit ABOVE ensure_chrome_pdf_generator.
	"erpnext_enhancements.inventory_enhancements.setup_supplier_return_print_format.ensure_supplier_return_print_format",
	# package_dispatch: the Package Dispatch Sheet Print Format (idempotent +
	# guarded; re-upserts the HTML so template edits deploy on migrate).
	"erpnext_enhancements.package_dispatch.setup_print_formats.ensure_package_dispatch_print_formats",
	# project_enhancements: the Project Schedule (task tree + HTML/CSS Gantt bars)
	# and Project Task List formats. Same idempotent-upsert shape as the others,
	# and like them it MUST sit ABOVE ensure_chrome_pdf_generator so that pass
	# sees the formats and points them at a backend.
	"erpnext_enhancements.project_enhancements.setup_print_formats.ensure_project_print_formats",
	# training: starter Training Categories, so the builder's category picker is
	# never empty on a fresh site (an empty picker reads as a broken form).
	# Insert-only — a category somebody renamed or deleted stays that way.
	"erpnext_enhancements.training.setup.ensure_training_categories",
	# training: the Training Certificate print format (idempotent upsert, so template
	# edits deploy on the next migrate). MUST sit ABOVE ensure_chrome_pdf_generator,
	# which is last on purpose and has to SEE this format to point it at the right
	# backend -- registered after it, the certificate silently renders with the wrong one.
	"erpnext_enhancements.training.setup_print_formats.ensure_training_print_formats",
	# travel_management: the Trip Sheet print format on Travel Trip -- the whole trip on one or
	# two pages (crew, who to call, day by day, every confirmation number; the cost total on a
	# coordinator's copy only) for the job folder or a crew lead who won't open the app. The
	# template is a repo file read by the setup module, so edits deploy on the next migrate.
	# Idempotent upsert, guarded. MUST sit ABOVE ensure_chrome_pdf_generator, like the rest.
	# It also makes the Trip Sheet Travel Trip's DEFAULT print format (the operations manager, 2026-09-27) with a
	# code-owned Property Setter written after the upsert, never a fixture: fixtures sync before
	# this hook (and install-app runs no after_migrate at all), and a default naming a format
	# that is not there yet makes the desk drop "Standard" from the Print menu.
	"erpnext_enhancements.travel_management.setup_print_formats.ensure_travel_print_formats",
	# knowledge_base: "Article Document" (Knowledge Article) and "Article Version Preview" (a
	# draft's Preview button), each its doctype's DEFAULT format through a code-owned Property
	# Setter written after the upsert, for the Trip Sheet's reason above. Each is one line,
	# {{ kb_document(doc) }}: the layout is knowledge_base/document.py. Idempotent upsert,
	# guarded. MUST sit ABOVE ensure_chrome_pdf_generator, like the rest.
	"erpnext_enhancements.knowledge_base.setup_print_formats.ensure_knowledge_base_print_formats",
	# training: starter Training Badges. Insert-only and inert until gamification is on.
	# Lives in `setup` beside the starter categories, not in `gamification`, which is
	# the runtime awarding logic. This pointed at gamification and the function was
	# never written there, so every migrate since Phase 4 died on AttributeError.
	"erpnext_enhancements.training.setup.ensure_training_badges",
	# estimating B6 (v1.853.0): the pay application on paper -- "Pay Application - G702" (the
	# application and certificate for payment, the application's DEFAULT format through a
	# code-owned Property Setter written after the upsert, the Trip Sheet's rule), "- G703" (the
	# continuation sheet, landscape) and "- Cover Letter". Our layout and words, the industry's
	# figures and order; every number the application stored. Idempotent upsert, each format its
	# own try, never raises. MUST sit ABOVE ensure_chrome_pdf_generator, like the rest.
	"erpnext_enhancements.estimating.setup_pay_application_print_formats.ensure_pay_application_print_formats",
	# Point every Print Format at the chrome PDF backend. Must run on EVERY migrate, not
	# once as a patch: standard formats re-sync from their app's JSON, so the setting is
	# reverted by the same migrate that would have applied a patch. It also has to use
	# frappe.db.set_value, because Print Format.validate refuses ORM writes to standard
	# formats outright. LAST in this list on purpose -- it should see any format the hooks
	# above have just created. See setup_print_formats.ensure_chrome_pdf_generator.
	"erpnext_enhancements.enhancements_core.setup_print_formats.ensure_chrome_pdf_generator",
	# Keep the three superseded ERPNext Purchase Order formats out of the print
	# dropdown -- "Purchase Order - Sapphire" is the only one we print. Disabled, not
	# deleted: they are standard formats, and a deleted one is imported again from
	# erpnext's JSON. A disable is NOT undone by that sync -- this comment used to say it
	# was. frappe v16 keeps the site's `disabled` when a standard format re-imports
	# (`ignore_values` in frappe/modules/import_file.py, lines 28-30, applied by
	# `delete_old_doc` at 261-264). It still runs on EVERY migrate because that is
	# idempotent (an already-disabled format is skipped) and because it re-disables
	# anything an admin has switched back on. The two CUSTOM PO formats are genuinely
	# deleted, once, by patches/purge_purchase_order_print_formats.py -- nothing
	# recreates those. After the chrome pass on purpose: disabling a format it has
	# already pointed at chrome costs nothing, and the reverse order would leave a
	# disabled format skipped by the chrome filter, with a stale generator waiting for
	# whoever re-enables it. Since v1.519.0 it also disables the stock formats of the
	# other five procurement doctypes (SUPERSEDED_PROCUREMENT_FORMATS), and since v1.535.0
	# the Sales Invoice formats and two strays (SUPERSEDED_SALES_FORMATS) -- the Sapphire
	# sales formats are now those doctypes' defaults, through Property Setter fixtures.
	"erpnext_enhancements.enhancements_core.setup_print_formats.disable_superseded_print_formats",
	# The eight chat backstops that stood here from v1.261.0 went with the module in
	# v1.426.0 (ADR 0011). THE PATTERN THEY DEMONSTRATED IS STILL THE HOUSE RULE and is
	# why this list exists at all: a patch runs ONCE per site, recorded in `tabPatch Log`,
	# so a patch that was skipped, half-applied, or recorded-without-running is never
	# retried. An idempotent `ensure_*` callable named here runs on EVERY migrate and is
	# the only thing that repairs such a site. That is not hypothetical -- it is how
	# v1.261.0 shipped ten Chat DocTypes whose composite indexes did not exist, and how
	# `default_chat_settings` sat unseeded on prod while its Patch Log row said otherwise.
	# Anything here must be idempotent and must never raise: an after_migrate hook that
	# raises aborts `bench migrate`, which on this repo is the deploy.
	#
	# quality (WI-075): give the existing Quality Settings row the defaults its fields were
	# declared with. Here AS WELL AS in patches.txt, for the house rule stated directly
	# above -- a patch runs once per site and a skipped or recorded-without-running one is
	# never retried, and this is the Single whose dormant settings page cannot be saved
	# until its rows exist. Fills only where `tabSingles` has no row, so it never writes
	# over a deliberate 0.
	"erpnext_enhancements.patches.backfill_quality_settings_defaults.backfill_quality_settings_defaults",
	# ai_governance (FAC 3.0.0 compat): align the FAC Tool Configuration rows that already exist
	# with each assistant tool's declared annotations (read_only / write / privileged, override
	# on). Every migrate rather than a patch, because the FAC admin page can change a row and
	# `_gate.py` -- not that page -- is the source of truth. The doc_event on the same doctype
	# covers rows FAC creates AFTER this runs. Returns at once without FAC; never raises.
	"erpnext_enhancements.ai_governance.fac_tool_categories.sync_fac_tool_categories",
	# project_enhancements (v1.724.0): finish the maintenance agreement's Service Fee swap if the
	# patch refresh_maintenance_agreement_fee_line had to wait on a signing link. Patch Log marks
	# that patch done either way, so without this a wait would never be retried. The same guarded
	# replace (shipped bodies only, paper-signed copies frozen first, nothing while a link is out),
	# silent when there is nothing to do, and it installs only the v1.724.0 body, so a later
	# template release is left to its own patch. One read per migrate; never raises.
	"erpnext_enhancements.patches.refresh_maintenance_agreement_fee_line.retry_after_migrate",
	# portal hardening (v1.755.0): keep ERPNext's stock web forms tasks, issues and addresses
	# unpublished; this app's portal pages replace them. Here rather than in patches.txt because
	# ERPNext re-imports a standard web form, published, whenever its JSON's `modified` moves, and
	# that happens during model sync, before this runs. An unpublished form is refused by frappe
	# itself, page and API alike. Also disables the Issues and Addresses portal menu rows, which
	# would otherwise be dead links. Writes only what is still on, prints each flip to the migrate
	# output, never raises (setup/stock_web_forms.py). In after_install too.
	"erpnext_enhancements.setup.stock_web_forms.unpublish_stock_web_forms",
]

# Version-controlled customizations: every manually created Custom Field and
# Property Setter on the site lives in fixtures/ and is re-applied on migrate —
# the repo is the source of truth, UI changes do not survive deploys.
# The "not in" lists exclude records that are flagged manual on the site but are
# owned by other installed apps or the framework; they must never be exported or
# synced from here. See fixtures/README.md for the full spec.
fixtures = [
	{
		"dt": "Custom Field",
		"filters": [
			["is_system_generated", "=", 0],
			# hrms-app doctypes are NOT installed on prod/test. One record targeting a
			# missing doctype raises DoesNotExistError, and sync_fixtures then skips the
			# ENTIRE custom_field.json silently — which is exactly what had been happening
			# on every prod deploy (discovered 2026-07-14 via the WI-065 label changes not
			# landing). Their records live in fixtures/custom_field_hrms.json instead,
			# which sync_fixtures skips gracefully PER-FILE where hrms is absent and
			# applies on hrms-bearing benches. Keep this dt filter in sync with that file.
			[
				"dt",
				"not in",
				[
					"Employee Advance",  # hrms
					"Expense Claim",  # hrms
					"Vehicle Log",  # hrms
					# The newsletter app's doctype. Its records live in
					# fixtures/custom_field_newsletter.json for the same reason as hrms's:
					# a site without the app skips that one file, not this one.
					"Newsletter",
				],
			],
			[
				"name",
				"not in",
				[
					"User-hide_my_private_information_from_others",  # lms
					"User-user_category",  # lms
					"User-verify_terms",  # lms
					"User-assistant_enabled",  # frappe_assistant_core
					"Sapphire Maintenance Record-workflow_state",  # frappe workflow engine
					"Purchase Invoice-workflow_state",  # frappe workflow engine (Purchase Invoice Approval)
					"Payment Entry-workflow_state",  # frappe workflow engine (Payment Entry Approval)
				],
			],
		],
	},
	{
		"dt": "Property Setter",
		"filters": [
			["is_system_generated", "=", 0],
			[
				"name",
				"not in",
				[
					"LMS Certificate-main-default_print_format",  # lms
				],
			],
		],
	},
	{
		"dt": "Workflow",
		"filters": [["document_type", "in", ["Sapphire Maintenance Record", "Purchase Invoice", "Payment Entry"]]],
	},
	{
		"dt": "Workflow State",
		"filters": [
			[
				"name",
				"in",
				[
					"Draft",
					"Pending Review",
					"Final/Submitted",
					"Pending Approval",
					"Approved",
					"Rejected",
				],
			]
		],
	},
	{
		"dt": "Workflow Action Master",
		"filters": [
			["name", "in", ["Request Review", "Approve & Submit", "Send Back", "Submit for Approval", "Approve", "Reject"]]
		],
	},
	{
		"dt": "Notification",
		"filters": [
			[
				"name",
				"in",
				[
					# The six this app has always managed.
					"Maintenance Review Needed",
					"Maintenance Finalized",
					"Maintenance Reading Out of Range",
					"Maintenance Contract Renewal Due",
					"High Escalation Risk Call",
					"Compliance Flag on Call",
					# The thirteen that were created in the Desk UI and existed
					# only in the site database until v1.331.0. Adopting them is
					# what `patches/repoint_notifications_to_group_emails.py`
					# argued against, and its objection was right at the time:
					# transplanting ~40k characters of hand-copied chrome into
					# the repo would have drifted immediately. That is no longer
					# what happens — each body is now 300-800 characters of
					# *content* calling the shared ee_* macros, and the chrome it
					# used to carry cannot be edited from the Desk at all,
					# because it is not in the field being edited.
					#
					# The recipients in fixtures/notification.json are the exact
					# rows that patch installed. Re-exporting these from a site
					# whose recipients have been edited will overwrite them.
					"New Lead Created",
					"New Opportunity",
					"Email Team on Opportunity Won",
					"New Project Created",
					"Project Type Change Alert",
					"Task Completed",
					"New ToDo Created - Notify Creator and Assignee",
					"Remind Me Email",
					"New Fiscal Year Created",
					"Material Request Received",
					"Material Request Submission Notification",
					"Error Log",
					"Integration Request",
				],
			]
		],
	},
	{"dt": "Print Format", "filters": [["name", "in", ["Maintenance Record Print", "Project Contract Print"]]]},
	# Call Center analytics (v1.11.0). Charts/cards are filtered by name so a
	# re-export never sweeps up user-created dashboards from the site.
	{
		"dt": "Dashboard Chart",
		"filters": [
			[
				"name",
				"in",
				[
					"Call Volume (Daily)",
					"Call Sentiment",
					"Call Escalation Risk",
					"Calls by Direction",
					"Calls by Intent",
					"AI Tokens per Day",
					"AI Actions by Status",
					"AI Mutations by Risk",
					# Operational dashboards (Project Delivery / Sales Pipeline / Procurement / Executive)
					"Projects by Type",
					"Projects by Status",
					"Project Tasks by Status",
					"New Projects (Weekly)",
					"Avg Completion by Project Type",
					"Opportunities by Status",
					"Opportunity Value by Status",
					"Opportunities by Territory",
					"Weekly Opportunity Inflow",
					"Leads by Status",
					"Purchase Orders by Status",
					"Monthly PO Value",
					"Material Requests by Status",
					# QuickBooks Online sync health (v1.53.0)
					"QuickBooks Sync Runs (Daily)",
					"QuickBooks Syncs by Type",
					"QuickBooks Syncs by Status",
					# Finance Health dashboard (KPI dashboards, v1.115.0)
					"Monthly Revenue",
					"Sales Invoices by Status",
					# Win/loss reasons (Phase 4)
					"Opportunity Loss Reasons",
					# Product Management KPI dashboard (KPI dashboards, v1.124.0)
					"Catalog by Item Group",
					"Catalog Additions (Monthly)",
					# HR department (KPI dashboards, v1.150.0)
					"Active Headcount by Department",
					"Active Headcount by Employment Type",
					"Hires by Month",
				],
			]
		],
	},
	{
		"dt": "Number Card",
		"filters": [["name", "in", ["Total Calls", "High Risk Calls", "Missed Calls", "Avg CSAT", "Active Projects", "Overdue Tasks", "Avg Project Completion %", "Projects Completed", "Open Opportunities", "Open Pipeline Value", "Closed-Won Opportunities", "Active Leads", "Open Purchase Orders", "Open PO Value", "Pending Material Requests", "QuickBooks Failed Syncs", "QuickBooks Records Mapped", "QuickBooks Open Conflicts", "QuickBooks Pending Review", "AR Outstanding", "Overdue Sales Invoices", "AP Outstanding", "Draft Sales Invoices"]]],
	},
	{"dt": "Dashboard", "filters": [["name", "in", ["Call Center", "Project Delivery", "Sales Pipeline", "Procurement", "Executive Summary", "QuickBooks Online", "Finance Health", "Product Catalog", "HR Overview"]]]},
	# Public legal pages (guest-accessible Web Pages). stripe_payments adds the
	# payment/surcharge + refund policies (counsel-review-pending); fountain_move
	# adds the terms of use its consent checkbox links to.
	# NOTE: a record added to fixtures/web_page.json but NOT named here is never
	# exported and never synced — the page simply 404s with no error anywhere.
	{
		"dt": "Web Page",
		"filters": [
			[
				"name",
				"in",
				["eula", "privacy-policy", "payment-terms", "refund-policy", "terms-of-use"],
			]
		],
	},
	# WI-012: version-control the Material Request / Purchase Order permission split
	# (team lead raises the MR, PM converts to the PO). Custom DocPerm fully overrides
	# a doctype's standard perms, so these rows ARE the complete effective perm set for
	# both doctypes — the parent-in filter captures exactly those two doctypes' rows.
	# Voice Call Settings (v1.755.0): least privilege, and staff only (Desk User, not All). These
	# five rows are the set ERPNext's own change to this doctype ends with (backported to
	# version-16-hotfix, not yet in a release), so its patch finds nothing to change here.
	{
		"dt": "Custom DocPerm",
		"filters": [["parent", "in", ["Material Request", "Purchase Order", "Voice Call Settings"]]],
	},
	# WI-010: version-control the security architecture — the 18 hand-built Role
	# Profiles + the one is_custom Role ("Employee Self Service"). name-in allowlists
	# so re-export never sweeps user-created records. "PO Approver" and "PO Creator"
	# are deliberately absent from the Role entry — they are owned by
	# patches/seed_po_approver_role.py and patches/seed_po_creator_role.py. So are
	# "KB Author" and "KB Approver", and the one-role "KB Approvers" Role Profile is
	# deliberately absent from the Role Profile entry below: all three are owned by
	# patches/seed_knowledge_base_roles.py (WI-080, v1.538.0), insert-only, so a Desk
	# edit to the profile survives and fixture sync does not re-insert it every migrate.
	# "KB Mirror" (desk_access 0, no DocPerm; the private mirror's snapshot endpoint) is
	# absent too: patches/seed_knowledge_base_mirror_role.py owns it (WI-080 PR 8, v1.561.0).
	# "Contract Manager" and its one-role Role Profile are absent too:
	# patches/seed_contract_manager_role.py owns both (v1.615.0), insert-only, pre_model_sync.
	# NOTE: this list's order governs *export* only. Fixtures IMPORT in alphabetical
	# filename order (frappe/utils/fixtures.py sorts the directory), so
	# custom_docperm.json lands before role.json and role.json before
	# role_profile.json. Any Role a fixture references must therefore be seeded by a
	# post_model_sync patch, which runs before fixture sync — not added here and
	# hoped for. Retire/rename of the legacy "Poseidon" profile is out of scope.
	{
		"dt": "Role",
		"filters": [["name", "in", ["Employee Self Service"]]],
	},
	{
		"dt": "Role Profile",
		"filters": [
			[
				"name",
				"in",
				[
					"Accounting",
					"Design Team",
					"Executive",
					"Finance",
					"Finance Team",
					"HR",
					"Inventory",
					"Manufacturing",
					# TASK-2026-01486: the marketing publishing surface, and nothing else.
					# "Marketing" is what a marketing hire gets -- Marketing Team only, which
					# grants the Marketing module's doctypes and no customers, invoices or
					# financials. "Marketing Approvers" is a single-role add-on carrying
					# Marketing Manager, the approval authority, the same shape as the PO
					# profiles below and for the same reason: a profiled user can only get a
					# role through a profile. Neither is "Sales & Marketing", which also
					# carries Sales Manager.
					"Marketing",
					"Marketing Approvers",
					# WI-066: two single-role add-on profiles, each carrying exactly one
					# purchasing authority. They exist because a user who holds ANY role
					# profile has `roles` regenerated from the union of their profiles on
					# every save (User.populate_role_profile_roles) — a direct role grant
					# does not survive, so an authority can only reach a profiled user
					# through a profile of its own.
					#
					# Single-role on purpose. The alternative was folding "PO Approver"
					# into the departmental "Finance Team" profile, which had one member
					# at the time; that would have silently promoted every future finance
					# hire to approving POs over the threshold — the same way "Purchase
					# User" quietly grew to sixteen people and made WI-066 necessary.
					#
					# Deliberately NOT named "Purchasing" — a legacy "Purchase" profile
					# already exists below, and assigning the wrong one to a profile-less
					# user regenerates their roles from it and wipes System Manager.
					"PO Approvers",
					"PO Creators",
					"Poseidon",
					"Production Team",
					"Projects & Operations",
					"Purchase",
					"Sales",
					"Sales & Marketing",
					"Sales Team",
					"System Manager",
					"Technician",
				],
			]
		],
	},
]

override_whitelisted_methods = {
	# erpnext.crm.doctype.opportunity.opportunity.make_project was overridden here until v1.887.0.
	# ERPNext has never had that method (not in v15 or v16), and the override imported it, so it
	# raised ImportError whenever it was called; nothing called it. Projects are made from an
	# Opportunity by crm_enhancements.api.create_project_from_opportunity_background only, which
	# copies through crm_enhancements/project_copy.py.
	# The Project Number in the downloaded Purchase Order PDF filename (ER-2026-256847).
	# This is the ONLY lever on that filename: frappe v16 builds it from the docname and
	# never consults `title_field`, so the obvious title-field fix fails silently. The route
	# reaches this hook via api/v1.handle_rpc_call -> handler.execute_cmd, whose first line
	# is override_whitelisted_method(). Note the blast radius -- every doctype in the system
	# prints through here -- which is why the override calls frappe's own function unchanged
	# and only rewrites the filename afterwards, for Purchase Order alone. See
	# po_pdf_filename.py.
	"frappe.utils.print_format.download_pdf": "erpnext_enhancements.po_pdf_filename.download_pdf",
	# Opening a Kanban board must never change a document (v1.639.1). frappe v16.50.0's board
	# init() sends every column's SAVED order to update_order, and the server set_value()s each
	# card listed under a column that is not its stored value. A status changed on the form
	# leaves the card's name in its old column's saved order, so every board open re-saved it
	# into the old column and back: CRM-OPP-2026-00178 flipped Closed Won -> Needs Analysis ->
	# Closed Won 24 times on 2026-10-13 and sent "Email Team on Opportunity Won" each time. The
	# replacement only orders -- a card listed under the wrong column is dropped from that
	# column's saved order, never written -- and mirrors frappe's permission checks, board save
	# and realtime publish. Every board on the site goes through it. See kanban_order.py.
	"frappe.desk.doctype.kanban_board.kanban_board.update_order": "erpnext_enhancements.kanban_order.update_order",
	# Activity Cost's costing_rate is each employee's burdened pay rate (workforce/costing.py,
	# ADR 0013), and ERPNext's whitelisted get_activity_cost returned it to any logged-in
	# caller with no permission check (v1.542.0). The permlevel-1 Property Setter on the field
	# cannot reach a whitelisted function's own db read, so this HTTP route is the only lever.
	# The override calls ERPNext's function unchanged and zeroes costing_rate for anyone
	# outside the pay audience; billing_rate is never touched. The server-side caller,
	# TimesheetDetail.update_cost, imports ERPNext's function directly and is unaffected, so
	# saved Timesheets still cost from the real rate. See api/activity_cost.py.
	"erpnext.projects.doctype.timesheet.timesheet.get_activity_cost": "erpnext_enhancements.api.activity_cost.get_activity_cost",
	# Field-level read on the responses frappe v16 sends unstripped (v1.542.0, ADR 0013).
	# (1) The form's docinfo: getdoc strips the document, then attaches `versions`, the
	# stored Version diffs verbatim -- old and new value of every changed field, whole child
	# rows -- with no permlevel filter. Employee and Job Interval track changes, so pay-rate
	# rows and every stamped labor_cost reached every reader of the record in the payload.
	# savedocs / cancel / discard send the same docinfo. (2) Write responses: frappe.client's
	# set_value / insert / save / submit / cancel return doc.as_dict(), and apply_workflow
	# returns the Document, none stripped, so a writer without level-1 read got the stored
	# level-1 values back. Each override calls frappe's own function unchanged and scrubs what
	# it produced; stored Versions are never touched. The REST twins (/api/resource,
	# /api/v2/document) are routes no override can reach: see `after_request` below. The
	# signatures and HTTP methods mirror frappe's (apply_workflow is narrower: POST only) and
	# tests/test_fieldlevel_read.py pins them. See fieldlevel_read.py.
	"frappe.desk.form.load.getdoc": "erpnext_enhancements.fieldlevel_read.getdoc",
	"frappe.desk.form.load.get_docinfo": "erpnext_enhancements.fieldlevel_read.get_docinfo",
	"frappe.desk.form.save.savedocs": "erpnext_enhancements.fieldlevel_read.savedocs",
	"frappe.desk.form.save.cancel": "erpnext_enhancements.fieldlevel_read.desk_cancel",
	"frappe.desk.form.save.discard": "erpnext_enhancements.fieldlevel_read.desk_discard",
	"frappe.client.set_value": "erpnext_enhancements.fieldlevel_read.client_set_value",
	"frappe.client.insert": "erpnext_enhancements.fieldlevel_read.client_insert",
	"frappe.client.save": "erpnext_enhancements.fieldlevel_read.client_save",
	"frappe.client.submit": "erpnext_enhancements.fieldlevel_read.client_submit",
	"frappe.client.cancel": "erpnext_enhancements.fieldlevel_read.client_cancel",
	"frappe.model.workflow.apply_workflow": "erpnext_enhancements.fieldlevel_read.apply_workflow",
	# portal login (v1.565.0): customers sign in with an emailed link; staff never can. frappe's
	# login_via_key signs in ANY account with no password, 2FA or Google, and the setting is
	# site-wide, so this mints no link for anything but a Website User -- answering exactly as
	# frappe does for an unknown email. Sealed in before_request (portal_login.seal_original),
	# and backed by the on_login guard below. See erpnext_enhancements/portal_login.py.
	"frappe.www.login.send_login_link": "erpnext_enhancements.portal_login.send_login_link",
	# portals S1: ERPNext's two supplier-portal endpoints refuse portal accounts (Website Users).
	# Suppliers answer Requests for Quotation on /supplier (portals.supplier.answer_request, an
	# explicit field allowlist), and have no business drafting a Purchase Invoice. route_guard closes
	# the stock pages, but these are POST endpoints anyone signed in can call by name. Staff get
	# ERPNext's functions unchanged; same signatures and HTTP methods. The originals are sealed in
	# before_request (portals.stock_endpoints.seal_originals). See portals/stock_endpoints.py.
	"erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice_from_portal": "erpnext_enhancements.portals.stock_endpoints.make_purchase_invoice_from_portal",
	"erpnext.buying.doctype.request_for_quotation.request_for_quotation.create_supplier_quotation": "erpnext_enhancements.portals.stock_endpoints.create_supplier_quotation",
	# portals S1 review: ERPNext's "Send Supplier Emails" button, refused for everyone, for the same
	# reason as the RFQ validate hook above. Sealed with the other two.
	"erpnext.buying.doctype.request_for_quotation.request_for_quotation.send_supplier_emails": "erpnext_enhancements.portals.stock_endpoints.send_supplier_emails",
	# ERPNext's Project Costing tab (v1.847.0): ERPNext's eight revenue, cost and margin totals on
	# Project sit at permlevel 3, read by Accounts Manager and System Manager only (owner decision
	# 2026-11-19, extended 2026-11-27). The Costing tab works its billed, Sales Order, cost and margin
	# figures out of the documents themselves, so the level cannot reach it: this answers it unchanged
	# for a caller who can read level 3 and, for anyone else, with every money section None and
	# flagged in `errors`, the shape ERPNext's island renders for a failed section. The original is
	# sealed in before_request (project_revenue.seal_original), as fieldlevel_read's are. See
	# erpnext_enhancements/project_revenue.py.
	"erpnext.projects.doctype.project.costing.project_costing.get_project_costing": "erpnext_enhancements.project_revenue.get_project_costing",
	# Email campaigns (v1.932.0): the newsletter app's own sign-up, refused for everyone. Its guest
	# `subscribe` emails "Confirm Your Email" to any address with no approval, and the link's
	# `confirm_subscription` adds the address to any Email Group named, creating it if missing. With
	# re-approval, a stranger joining a sending campaign's group would pause it at every run.
	# Campaigns go to existing relationships only; no sign-up form uses these (prod has no Email
	# Group). The originals are sealed in before_request (newsletter_guard.seal_originals). See
	# marketing/email_campaigns/newsletter_guard.py.
	"newsletter.newsletter.doctype.newsletter.newsletter.subscribe": "erpnext_enhancements.marketing.email_campaigns.newsletter_guard.subscribe",
	"newsletter.newsletter.doctype.newsletter.newsletter.confirm_subscription": "erpnext_enhancements.marketing.email_campaigns.newsletter_guard.confirm_subscription",
	# Field references in read requests (v1.835.0): a list, count, value, search, next-record,
	# number-card, chart or calendar request that names a field the caller cannot read at its permlevel, in
	# filters / or_filters / order_by / group_by / an aggregate, is refused with a plain permission
	# message; a child table's field answers to the parent's levels. A caller who reads every field
	# of the doctype leaves on the first check, and in-process calls never come through here. Each
	# wrapper checks the request and then calls frappe's own function unchanged; signatures and HTTP
	# methods mirror frappe 16.56.0 and tests/test_fieldlevel_filters.py pins them. The REST list
	# routes are not methods: see `after_request` below. See fieldlevel_filters.py.
	"frappe.desk.reportview.get": "erpnext_enhancements.fieldlevel_filters.reportview_get",
	"frappe.desk.reportview.get_list": "erpnext_enhancements.fieldlevel_filters.reportview_get_list",
	"frappe.desk.reportview.get_count": "erpnext_enhancements.fieldlevel_filters.reportview_get_count",
	"frappe.desk.reportview.export_query": "erpnext_enhancements.fieldlevel_filters.reportview_export_query",
	"frappe.desk.reportview.get_sidebar_stats": "erpnext_enhancements.fieldlevel_filters.reportview_get_sidebar_stats",
	"frappe.desk.reportview.get_stats": "erpnext_enhancements.fieldlevel_filters.reportview_get_stats",
	"frappe.desk.reportview.get_filter_dashboard_data": "erpnext_enhancements.fieldlevel_filters.reportview_get_filter_dashboard_data",
	"frappe.desk.listview.get_group_by_count": "erpnext_enhancements.fieldlevel_filters.listview_get_group_by_count",
	"frappe.client.get_list": "erpnext_enhancements.fieldlevel_filters.client_get_list",
	"frappe.client.get_count": "erpnext_enhancements.fieldlevel_filters.client_get_count",
	"frappe.client.get": "erpnext_enhancements.fieldlevel_filters.client_get",
	"frappe.client.get_value": "erpnext_enhancements.fieldlevel_filters.client_get_value",
	"frappe.client.get_single_value": "erpnext_enhancements.fieldlevel_filters.client_get_single_value",
	"frappe.desk.search.search_link": "erpnext_enhancements.fieldlevel_filters.search_link",
	"frappe.desk.search.search_widget": "erpnext_enhancements.fieldlevel_filters.search_widget",
	"frappe.desk.form.utils.get_next": "erpnext_enhancements.fieldlevel_filters.form_get_next",
	"frappe.desk.doctype.number_card.number_card.get_result": "erpnext_enhancements.fieldlevel_filters.number_card_get_result",
	"frappe.desk.doctype.number_card.number_card.get_percentage_difference": "erpnext_enhancements.fieldlevel_filters.number_card_get_percentage_difference",
	"frappe.desk.doctype.dashboard_chart.dashboard_chart.get": "erpnext_enhancements.fieldlevel_filters.dashboard_chart_get",
	"frappe.desk.calendar.get_events": "erpnext_enhancements.fieldlevel_filters.calendar_get_events",
}

# POST/PUT /api/resource and /api/v2/document return the saved document unstripped, and they
# are werkzeug routes rather than whitelisted methods, so no override reaches them. This scrubs
# the serialised body instead, only on those paths and only when a field actually goes; every
# other request leaves on a method + path check. It never raises (frappe would log it and send
# the body unscrubbed). See fieldlevel_read.scrub_rest_write_response (v1.542.0).
#
# Time Kiosk offline marker (v1.753.2): every api.time_kiosk GET answer is labelled X-Kiosk-Key
# with the marker of the session that answered (empty for Guest), and kiosk-sw.js keeps an answer
# offline only when that matches the key the page claimed. Every other request leaves on a method
# + path check; it never raises. See workforce/kiosk_offline.stamp_response.
#
# Field references in REST list requests (v1.835.0): GET or HEAD /api/resource/<doctype> (and /api/v1),
# /api/v2/document/<doctype> and /api/v2/doctype/<doctype>/count get a 403 in place of their body
# when they name a field the caller cannot read, by the rule of the fieldlevel_filters overrides
# above. after_request rather than before_request because frappe runs before_request hooks before
# it reads an API key or token, when a keyed request is still Guest; these routes only read. Every
# other request leaves on a method + path check; it never raises. See
# fieldlevel_filters.refuse_rest_list_references.
after_request = [
	"erpnext_enhancements.fieldlevel_read.scrub_rest_write_response",
	"erpnext_enhancements.workforce.kiosk_offline.stamp_response",
	"erpnext_enhancements.fieldlevel_filters.refuse_rest_list_references",
]

# The overrides above match a method *name*, but frappe's whitelist check matches the function
# *object*, so a module that imports one of the eleven wrapped functions exposes frappe's
# original, unscrubbed, under its own dotted path (frappe.email.inbox.set_value, Workflow
# Action's apply_workflow, getdoc in five shipped test modules, among others). This takes the
# originals off frappe's whitelist once their canonical names are overridden, so every alias,
# present or future, fails the whitelist check; the canonical names still reach the wrappers,
# and in-process calls are unaffected. It never raises. See fieldlevel_read.seal_wrapped_originals
# (v1.542.0).
before_request = [
	"erpnext_enhancements.fieldlevel_read.seal_wrapped_originals",
	# portal login (v1.565.0): frappe's own send_login_link is reachable under a second dotted
	# name (frappe.www.login.frappe.www.login.send_login_link) that the override above does not
	# match; taking the function object off the whitelist closes every alias. Never raises.
	"erpnext_enhancements.portal_login.seal_original",
	# portals S1: the same seal for ERPNext's make_purchase_invoice_from_portal and
	# create_supplier_quotation, so the overrides above are the only way in under any dotted name.
	# Never raises. See portals/stock_endpoints.py.
	"erpnext_enhancements.portals.stock_endpoints.seal_originals",
	# Project Costing (v1.847.0): the same seal for ERPNext's get_project_costing, so the override
	# above is the only way in under any dotted name. Never raises. See
	# project_revenue.seal_original.
	"erpnext_enhancements.project_revenue.seal_original",
	# Email campaigns (v1.932.0): the same seal for the newsletter app's subscribe and
	# confirm_subscription, so the refusing overrides above are the only way in under any dotted name.
	# A site without the newsletter app has nothing to seal. Never raises. See
	# marketing/email_campaigns/newsletter_guard.py.
	"erpnext_enhancements.marketing.email_campaigns.newsletter_guard.seal_originals",
	# The runtime monkeypatches (see the bottom of this file), applied here too: v16 serves hooks from
	# the redis cache and imports this file only on a miss, so a worker that never misses would run
	# without them. Idempotent and cheap; never raises (2026-10-01).
	"erpnext_enhancements.monkeypatches.ensure_applied",
	# OAuth client registration (v1.826.9, the operations manager 2026-11-18): dynamic registration stays on, but a
	# POST to any method path or `cmd` whose dotted name ends in `register_client` (frappe's and
	# Frappe Assistant Core's, under any dotted name) proceeds only when every redirect URI is on
	# the allow-list (Claude's callback, Google's three connector hosts, plus site config
	# `oauth_registration_redirect_allowlist`), with hourly limits per client address (10 refused requests, 60 accepted registrations). A refusal
	# ends the request with a 400/429 JSON body in RFC 7591's error shape; site config
	# `oauth_registration_guard: 0` turns it off. Every other request returns after a method check
	# and a string test and never raises. It also refuses a registration whose software_id
	# contains `kremio` (v1.930.2), in any spelling the column's collation equates (case, accents,
	# width; checked in Python and again in MariaDB): Kremio Connect finds the app's own OAuth
	# client by that id, newest first, so a self-registered client under it would take its place.
	# See oauth_registration.py.
	"erpnext_enhancements.oauth_registration.guard_registration",
	# Kremio's MCP stays off (v1.914.0): a 404 for any request that would run a whitelisted
	# function under kremio_connect.mcp (the MCP endpoint kremio_connect.mcp.handle, and
	# oauth_compat.register_client by its own name): /api/[v1/|v2/]method/<m> with the name in any
	# segment after `method`, and `cmd` or `query` in the query string or body (frappe v16
	# dispatches `cmd` before it looks at the path). Matched after percent-decoding, NFKC and
	# case-folding, so kremio_connect.mcpx passes. Independent of Kremio Settings, which
	# set_single_value can change without validate. Site config `allow_kremio_mcp` (truthy; "0"
	# counts as off) lifts it. Every other request returns after a string test and never raises.
	# See kremio_actions/mcp_guard.py.
	"erpnext_enhancements.kremio_actions.mcp_guard.refuse_mcp_requests",
	# Google sign-in callback without a code (v1.849.1, the operations manager 2026-11-30): a GET or HEAD to
	# login_via_google (any method path or `cmd`) that carries no `code` gets a 302 to /login.
	# frappe's handler has no defaults, so such a request crashed with "missing 2 required
	# positional arguments" and wrote an Error Log row: bots fetching the bare callback address,
	# and anyone who cancels Google's consent screen. Every real sign-in carries a code and passes
	# untouched; every other request returns after a method check and a string test. Fails open,
	# never raises there. See google_sign_in.py.
	"erpnext_enhancements.google_sign_in.redirect_bare_callback",
	# Field references in read requests (v1.835.0): the same seal for the twenty read routes the
	# fieldlevel_filters overrides replace (frappe.client imports search_widget, for one), so no other
	# dotted name for frappe's function answers HTTP. Never raises. See
	# fieldlevel_filters.seal_filter_originals.
	"erpnext_enhancements.fieldlevel_filters.seal_filter_originals",
]

# The same for every background job (Auto Repeat, the email queue's print attachments, scheduled
# Server Scripts and Notifications all render templates in a job).
before_job = ["erpnext_enhancements.monkeypatches.ensure_applied"]

# knowledge_base (WI-080 PR 8 review, v1.561.0): the private mirror's account, a Website User holding
# only "KB Mirror" and signed in by an API key, may call api/knowledge_base_mirror.snapshot and nothing
# else. frappe v16's whitelist refuses only a Guest, so without this every login-only endpoint with no
# gate of its own would answer to that key (sync_contact's contact lookups and link writes among them).
# An auth_hook, NOT before_request: v16 runs before_request inside init_request and reads the API key
# only afterwards, in validate_auth, whose last step is these hooks (app.py:139-141, auth.py:640), so a
# before_request guard would see every keyed request as Guest. Any other request by the account is a
# 403 before it is dispatched; every other user passes untouched. See knowledge_base/mirror_guard.py.
#
# claude_chat (v1.898.0): Google Chat sends every event with `Authorization: Bearer <a Google-signed
# JWT>`, and v16's validate_auth 401s any two-part Authorization header that leaves the session Guest
# after these hooks, before the endpoint runs. accept_google_chat_event acts only on a still-Guest POST
# to exactly /api/method/erpnext_enhancements.claude_chat.events.receive with no `cmd`, and only when
# Claude Chat is enabled and the token verifies as an event from this site's own Chat app (signature,
# expiry, audience, issuer; bound to the Google Cloud project number) and the gateway account exists,
# is enabled, is a Website User and holds no role. Then it signs the request in as that account
# (claude_chat/gateway.py), and marks it verified; anything else returns untouched, so frappe answers
# 401 as before. Disabling the gateway account, or giving it a role, switches Claude Chat off whatever
# its settings say.
# After the mirror's guard, which never confines that account. See claude_chat/auth.py.
auth_hooks = [
	"erpnext_enhancements.knowledge_base.mirror_guard.confine_mirror_account",
	"erpnext_enhancements.claude_chat.auth.accept_google_chat_event",
]

# travel_management (Plan a Trip PR 4, v1.549.0): the /itinerary offline marker. www/itinerary.py
# sets the `ee_itinerary_key` cookie (30 days, Path=/) for the person the page is drawn for, and
# offline the page shows a copy saved on the phone only while that cookie still holds the key it
# was saved with. frappe's own `user_id` cookie cannot tell: it is a session cookie, which a
# home-screen app started again has lost whether or not anybody signed out. So every sign-out
# deletes the marker (LoginManager.logout runs on_logout for /api/method/logout, web_logout and
# /api/v2/method/logout), and so does a sign-in as anybody else, because a session that merely
# expires runs no hook at all and would leave the last person's marker for the next one. Not
# covered, because no response reaches the phone: sessions ended from elsewhere (a password
# change, Logout All Sessions, a disabled user); such a phone keeps its marker until someone
# signs in on it. Neither ever raises (frappe runs them inside the login and the logout), and
# on_login sends a cookie only to a browser holding somebody else's marker. See
# travel_management/itinerary_offline.py.
#
# The Time Kiosk's marker (v1.753.2) is the same pattern for /kiosk: www/kiosk.py sets
# `ee_kiosk_key`, a kept kiosk page whose boot key is not the cookie's refuses to draw and has
# kiosk-sw.js delete what it keeps (answers and the page; queued points wait for their own
# person), and the same two hooks
# remove it. on_login is what covers a session that expired followed by somebody else's sign-in by
# ANY route, including the GET ones (login_via_google, which is how Sapphire signs in, and
# login_via_key all reach post_login). See workforce/kiosk_offline.py.
on_logout = [
	"erpnext_enhancements.travel_management.itinerary_offline.forget_on_logout",
	"erpnext_enhancements.workforce.kiosk_offline.forget_on_logout",
]
on_login = [
	"erpnext_enhancements.travel_management.itinerary_offline.forget_on_login",
	"erpnext_enhancements.workforce.kiosk_offline.forget_on_login",
	# portal login (v1.565.0): the second layer. A sign-in through login_via_key (an emailed
	# link) is refused for any account that is not a Website User, whatever minted the key.
	# Raising here happens before frappe makes the session, so no session is created.
	# Since v1.755.0 also frappe's other sign-ins by emailed key: a password reset
	# (update_password with a key) and a User Invitation (accept_invitation).
	"erpnext_enhancements.portal_login.refuse_staff_email_link_login",
]

override_doctype_dashboards = {
	"Project": "erpnext_enhancements.project_enhancements.get_dashboard_data",
	"Employee": "erpnext_enhancements.dashboard_overrides.get_data",
	# Travel Trips taken FOR these doctypes (dynamic travel_for link)
	"Opportunity": "erpnext_enhancements.travel_management.dashboard.get_opportunity_dashboard_data",
	"Lead": "erpnext_enhancements.travel_management.dashboard.get_lead_dashboard_data",
	"Customer": "erpnext_enhancements.travel_management.dashboard.get_customer_dashboard_data",
}

# Row-level Travel Trip access: crew members (travelers child table) and
# owners only; Travel Coordinator / HR Manager / System Manager see all.
permission_query_conditions = {
	"Travel Trip": "erpnext_enhancements.travel_management.permissions.get_permission_query_conditions",
	# carrier_tracking (v1.819.0): Tracked Package lists and reports show only packages on a Purchase
	# Order the person can read, using Frappe's own match conditions for Purchase Order (User
	# Permissions, owner rules, shares). Fails closed; System Manager unscoped.
	"Tracked Package": "erpnext_enhancements.carrier_tracking.permissions.query_conditions",
	# Managed Device: employees see only the device assigned to them (BYOD privacy)
	"Managed Device": "erpnext_enhancements.device_management.permissions.get_permission_query_conditions",
	# Sapphire Maintenance Record: portal customers see only their own submitted visits
	"Sapphire Maintenance Record": "erpnext_enhancements.sapphire_maintenance.permissions.get_permission_query_conditions",
	# KPI Snapshot: a department manager sees their own departments' numbers only.
	# The DocPerms had to widen from System-Manager-only for the KPI assistant tool
	# to be visible to the people who own the numbers, and a DocPerm is doctype-wide
	# -- without this, `read` on the doctype would have meant read on every
	# department. api/kpi.py::_can_view decides which; this enforces it where Frappe
	# actually checks reads.
	# The same condition also holds revenue and margin figures (kpi_dashboards/money.py) to
	# Accounts Manager and System Manager: for anyone else a KPI Snapshot list, report or
	# count, including one by KPI Snapshot Value columns, returns only snapshots that hold
	# none. The snapshot document read leaves those rows out
	# (KPISnapshot.apply_fieldlevel_read_permissions).
	"KPI Snapshot": "erpnext_enhancements.kpi_dashboards.permissions.get_permission_query_conditions",
	# KPI Snapshot Value: a query whose own doctype is the child table leaves the revenue
	# and margin rows out for the same callers.
	"KPI Snapshot Value": "erpnext_enhancements.kpi_dashboards.permissions.get_value_permission_query_conditions",
	# KPI Target: a target for a revenue or margin figure is listed for Accounts Manager and
	# System Manager only. has_permission below is the single-document counterpart.
	"KPI Target": "erpnext_enhancements.kpi_dashboards.permissions.get_target_permission_query_conditions",
	# Training Assignment: a learner sees only their own; a supervisor also sees
	# their direct reports (Employee.reports_to), which is what makes the sign-off
	# queue a plain filtered list rather than a bespoke endpoint. Course CONTENT is
	# not scoped here at all -- learner roles hold no DocPerm on Training Course /
	# Version / Lesson / Question / Answer Option, so /api/resource refuses them
	# outright and the answer key cannot leak through a careless future endpoint.
	"Training Assignment": "erpnext_enhancements.training.permissions.assignment_query_conditions",
	"Training Attempt": "erpnext_enhancements.training.permissions.attempt_query_conditions",
	"Training Attempt Question": "erpnext_enhancements.training.permissions.attempt_question_query_conditions",
	"Training Completion": "erpnext_enhancements.training.permissions.completion_query_conditions",
	"Training Certificate": "erpnext_enhancements.training.permissions.certificate_query_conditions",
	"Training Signoff": "erpnext_enhancements.training.permissions.signoff_query_conditions",
	# Training Answer Dispute (v1.490.0): a learner sees their own, a supervisor their
	# reports'. Scoped for a sharper reason than the others -- a dispute SNAPSHOTS the
	# accepted answers for its question, so an unscoped list would be an answer key for
	# every question anybody has ever got wrong.
	"Training Answer Dispute": "erpnext_enhancements.training.permissions.answer_dispute_query_conditions",
	"Training Submission": "erpnext_enhancements.training.permissions.submission_query_conditions",
	# Gamification (WI-072 §0). Both of these grant `read` to "Training Learner" in
	# their doctype JSON, and Training Learner is held by CUSTOMER Website Users as
	# well as staff -- so until v1.386.0 a client contact could enumerate every staff
	# member's points, streaks and badge awards through /api/resource. They shipped
	# with DocPerms and no scoping hook, which is the one combination that leaks.
	# `Training Badge` itself stays unscoped on purpose: it is a catalogue of badge
	# definitions with no `user` column, and the player shows learners what there is
	# to earn.
	"Training Badge Award": "erpnext_enhancements.training.permissions.badge_award_query_conditions",
	"Training Learner Stat": "erpnext_enhancements.training.permissions.learner_stat_query_conditions",
	# Ask-the-author (WI-072 §0, same leak). The endpoint returns own rows plus
	# public+Answered ones; the DocPerm returned EVERY thread on the site to
	# anybody holding Training Learner, unanswered private questions included.
	"Training Question Thread": "erpnext_enhancements.training.permissions.question_thread_query_conditions",
	# The team feed (WI-072). Same shape as the three above and found the same way:
	# the generalised assertion in test_training_signoff_loop caught these before
	# they shipped. Achievement is staff-only and honours the opt-out stamped on the
	# row; Kudos is scoped by the achievement it hangs on, not by its sender, since
	# a reaction is a public act on a public row; a Preference is nobody's business
	# but its owner's -- knowing who has opted out of a feed is itself information
	# about them.
	"Training Achievement": "erpnext_enhancements.training.permissions.achievement_query_conditions",
	"Training Kudos": "erpnext_enhancements.training.permissions.kudos_query_conditions",
	"Training Profile Preference": "erpnext_enhancements.training.permissions.profile_preference_query_conditions",
	# A licence number, a medical card and a certificate number are personal. The
	# `Employee` DocPerm on Employee Credential is deliberate -- it is what puts a
	# technician's own forklift ticket on their own profile, and what keeps the HR
	# module inside allow_modules -- so the scoping hook ships in the same commit,
	# not after it. Own rows, direct reports, and the people you outrank.
	"Employee Credential": "erpnext_enhancements.hr_enhancements.permissions.credential_query_conditions",
	# Time off and onboarding (WI-072). Both grant the `Employee` role, which every
	# staff account holds, so both need scoping in the same release -- own rows,
	# your direct reports, and (for time off) anything you are the named approver
	# of. No position-tier arm on either: time off is "who plans your week", which
	# is what reports_to means and what a competence ladder does not.
	"Time Off Request": "erpnext_enhancements.hr_enhancements.permissions.timeoff_query_conditions",
	# Tighter than time off, deliberately: a Tier Review is a list of what somebody
	# cannot yet do, in their own words. Own reviews and ones you are named reviewer
	# on -- no reports_to arm, because being somebody's manager is not a reason to
	# read their self-assessment.
	"Tier Review": "erpnext_enhancements.hr_enhancements.permissions.tier_review_query_conditions",
	# A restriction carries no medical reason, but "no lifting, no ladders, until the
	# 14th" still says something about somebody's health with the why left out. Scoped
	# like time off -- yourself and the people whose week you plan. The dispatch
	# advisory does not read through this; it runs server-side and is told the summary.
	"Work Restriction": "erpnext_enhancements.hr_enhancements.permissions.restriction_query_conditions",
	# Everybody can FILE an incident -- a log a worker cannot open is a log that gets
	# a phone call instead -- but an injury record carries a body part, a treatment
	# and, on a privacy case, a category from a list that includes sexual assault and
	# mental illness. Own and reports' only; the log itself is read through the
	# role-gated OSHA reports.
	"Safety Incident": "erpnext_enhancements.hr_enhancements.permissions.incident_query_conditions",
	# Your own only. Whether a colleague has signed the handbook is HR's business
	# rather than their manager's, so there is no reports_to arm here.
	#
	# `HR Case Record` is deliberately NOT in this list: it has no Employee DocPerm
	# at all, so there is nothing for a row filter to narrow. HR Manager and System
	# Manager, and nobody else.
	"Policy Acknowledgement": "erpnext_enhancements.hr_enhancements.permissions.acknowledgement_query_conditions",
	"Onboarding Checklist": "erpnext_enhancements.hr_enhancements.permissions.onboarding_query_conditions",
	# Six chat entries stood here until v1.426.0 (ADR 0011) and are named in the comment
	# below rather than left as a silent gap, because their absence changes the parity
	# arithmetic this file states twice.
	#
	# Triton chat attachments are one person's private chat context. Owner-scoped, with the
	# single-document twin below -- a query condition filters lists and says nothing about
	# frappe.get_doc(), so shipping one without the other leaves the hole in whichever half
	# you skipped.
	"Triton Chat Attachment": "erpnext_enhancements.ai_governance.permissions.triton_chat_attachment_query",
	# workforce (v1.480.0): Job Interval grants read to the Employee role, which every
	# staff account holds, and a DocPerm is doctype-wide -- so every technician could
	# browse everybody's clock-ins. System Manager / HR Manager / Accounts Manager /
	# Projects Manager see all; everyone else their own session Employee's rows. The
	# permlevel-1 pay block on the row is a separate gate (Custom DocPerm permlevel 1 in
	# the DocType JSON) and is never widened here.
	"Job Interval": "erpnext_enhancements.workforce.permissions.job_interval_query_conditions",
	# workforce (v1.480.0): an employee sees their own requests; their reports_to sees
	# them too (read), because that person may approve them; HR Manager / Projects
	# Manager / System Manager see all.
	"Time Correction Request": "erpnext_enhancements.workforce.permissions.time_correction_request_query_conditions",
}

# portals (v1.869.0): ERPNext's stock portal opens a customer document to whoever its Customer's Portal
# Users table lists. frappe ANDs every has_website_permission hook, so this refuses portal accounts and
# guests on that path (print view, download_pdf, stock detail pages); this app's pages never use it, and a
# keyed /printview link is checked separately. The Portal User table is empty on production and new rows
# are refused (portals.parties.refuse_new_portal_users); this holds even if ERPNext adds one past
# validation. ERPNext's list API reads the same rows and is closed by the empty table. See portals/parties.py.
has_website_permission = {
	"Sales Order": "erpnext_enhancements.portals.parties.no_stock_website_read",
	"Sales Invoice": "erpnext_enhancements.portals.parties.no_stock_website_read",
	"Quotation": "erpnext_enhancements.portals.parties.no_stock_website_read",
	"Delivery Note": "erpnext_enhancements.portals.parties.no_stock_website_read",
	# portals S1 review: the same for the supplier's documents, which ERPNext opens through
	# Supplier.portal_users. False for a portal account, True for anyone else (ERPNext's own hook
	# then decides); all three already carry ERPNext's hook, so this only takes access away. See
	# portals/stock_endpoints.py deny_portal_accounts.
	"Supplier Quotation": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
	"Purchase Order": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
	"Purchase Invoice": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
}

has_permission = {
	# portals (v1.869.0): a portal account (Website User) or a guest is refused create, write,
	# delete, submit, cancel, amend and share on Contact and Address. The All role's Custom DocPerm
	# grants create there, so a portal account could make its own Contact naming any Customer and see
	# that customer's records. frappe 16.61 denies on any falsy hook answer, so reads answer True.
	# Saves made with ignore_permissions (agreement signers, web buyers, staff invites, frappe's own
	# User-to-Contact sync) never reach the hook. See portals/parties.py.
	"Contact": "erpnext_enhancements.portals.parties.has_permission",
	"Address": "erpnext_enhancements.portals.parties.has_permission",
	# carrier_tracking (v1.819.0): one Tracked Package is visible only with read on its Purchase Order.
	"Tracked Package": "erpnext_enhancements.carrier_tracking.permissions.has_permission",
	# The single-document counterpart of the KPI Snapshot query condition above.
	# A query condition filters lists; this is what refuses a direct read of one
	# snapshot by name.
	"KPI Snapshot": "erpnext_enhancements.kpi_dashboards.permissions.has_permission",
	# A KPI Target for a revenue or margin figure: read, write, create and delete by
	# Accounts Manager and System Manager only (Sales Manager keeps every other target).
	"KPI Target": "erpnext_enhancements.kpi_dashboards.permissions.target_has_permission",
	"Travel Trip": "erpnext_enhancements.travel_management.permissions.has_permission",
	"Managed Device": "erpnext_enhancements.device_management.permissions.has_permission",
	"Sapphire Maintenance Record": "erpnext_enhancements.sapphire_maintenance.permissions.has_permission",
	"Training Assignment": "erpnext_enhancements.training.permissions.assignment_has_permission",
	"Training Attempt": "erpnext_enhancements.training.permissions.attempt_has_permission",
	"Training Attempt Question": "erpnext_enhancements.training.permissions.attempt_question_has_permission",
	"Training Completion": "erpnext_enhancements.training.permissions.completion_has_permission",
	"Training Certificate": "erpnext_enhancements.training.permissions.certificate_has_permission",
	"Training Signoff": "erpnext_enhancements.training.permissions.signoff_has_permission",
	"Training Answer Dispute": "erpnext_enhancements.training.permissions.answer_dispute_has_permission",
	"Training Submission": "erpnext_enhancements.training.permissions.submission_has_permission",
	# The single-document twins of the two gamification query conditions above. A
	# query condition filters lists and says nothing about frappe.get_doc(), so
	# shipping one without the other leaves the hole in whichever half you skipped.
	"Training Badge Award": "erpnext_enhancements.training.permissions.badge_award_has_permission",
	"Training Learner Stat": "erpnext_enhancements.training.permissions.learner_stat_has_permission",
	"Training Question Thread": "erpnext_enhancements.training.permissions.question_thread_has_permission",
	"Training Achievement": "erpnext_enhancements.training.permissions.achievement_has_permission",
	"Training Kudos": "erpnext_enhancements.training.permissions.kudos_has_permission",
	"Training Profile Preference": "erpnext_enhancements.training.permissions.profile_preference_has_permission",
	"Employee Credential": "erpnext_enhancements.hr_enhancements.permissions.credential_has_permission",
	"Time Off Request": "erpnext_enhancements.hr_enhancements.permissions.timeoff_has_permission",
	# The document-level twin. A query condition filters lists and says nothing
	# about frappe.get_doc(), which is exactly the gap that left three Training
	# doctypes readable by customers until v1.386.0.
	"Tier Review": "erpnext_enhancements.hr_enhancements.permissions.tier_review_has_permission",
	"Work Restriction": "erpnext_enhancements.hr_enhancements.permissions.restriction_has_permission",
	"Safety Incident": "erpnext_enhancements.hr_enhancements.permissions.incident_has_permission",
	"Policy Acknowledgement": "erpnext_enhancements.hr_enhancements.permissions.acknowledgement_has_permission",
	"Onboarding Checklist": "erpnext_enhancements.hr_enhancements.permissions.onboarding_has_permission",
	# PARITY IS THE HOUSE DOCTRINE, and it is the thing to preserve here. Every entry in
	# `permission_query_conditions` above must have a twin in this register, because a
	# query condition filters LIST VIEWS and reports and says nothing whatever about
	# `frappe.get_doc()` -- shipping one without the other leaves the hole in whichever
	# half you skipped, which is exactly what left three Training doctypes readable by
	# customers until v1.386.0. The two registers were at an exact ten-and-ten when ADR
	# 0009 cited them; chat's six twins went with the module in v1.426.0 and the parity
	# still holds. Check it when you add one.
	#
	# On v16 a has_permission hook that returns None DENIES, so every path in every hook
	# named here returns an explicit bool, exception paths included.
	#
	# This one is doing more work than it looks like. Beyond refusing a direct read, it is
	# what decides whether the MODEL may read an attached file at all:
	# `fac_extract_file_content` resolves a Frappe file_url and then calls
	# frappe.has_permission(file.attached_to_doctype, "read", file.attached_to_name), which
	# lands here under the ERPNext identity the user linked to Triton. "Can Triton read this"
	# and "can this person open it" are therefore the same boolean by construction, rather
	# than two rules that have to be kept in step.
	# Per the v16 rule stated at the top of this register: a hook returning None DENIES, so
	# every path in it returns an explicit bool, exception paths included.
	"Triton Chat Attachment": "erpnext_enhancements.ai_governance.permissions.triton_chat_attachment_has_permission",
	# workforce (v1.480.0): the single-document twins of the two query conditions above,
	# per the parity doctrine. Both return an explicit bool on every path.
	"Job Interval": "erpnext_enhancements.workforce.permissions.job_interval_has_permission",
	"Time Correction Request": "erpnext_enhancements.workforce.permissions.time_correction_request_has_permission",
	# knowledge_base (WI-080 PR 2, v1.539.0): refuses DELETE, and only delete, on a File
	# attached to a Knowledge Article -- and since PR 3 (v1.555.0) on a File attached to a
	# Knowledge Article Version that has left Draft (in review, published, superseded or
	# discarded: its pictures change only while its text can, and a submitted version's Files
	# are part of the record of what was approved). That case reads the version's review_state,
	# by name; every other File answers without a query. v16 protects attachments only on a SUBMITTED
	# document, and an Article is never submitted, so a File's owner could otherwise
	# delete an image out of approved text. A permission hook rather than on_trash
	# because File.on_trash deletes the bytes BEFORE any doc_events on_trash handler
	# runs. KB code that must delete one passes flags={"kb_action": True} to delete_doc;
	# nothing in v1 does. Detaching the File first is refused by force_private above (a
	# permission hook sees only the updated row). Not a query-condition twin case: it
	# filters no list, it only takes away one right. Runs for every File permission
	# check on the site, so every
	# other ptype returns True explicitly (a falsy return DENIES on v16).
	"File": "erpnext_enhancements.knowledge_base.files.file_has_permission",
}

# `notification_skip_email_types` held ["Chat Message", "Chat Mention"] from v1.267.0 until
# v1.426.0, when the chat module and its two `Notification Type` records went (ADR 0011).
# Left empty rather than deleted, with the mechanism recorded, because the next feature that
# fans out a Notification Log row will need it and the reasoning is not obvious:
#
# `Notification Log.after_insert` calls send_notification_email() whenever
# is_email_notifications_enabled_for_type(for_user, type) is true. That predicate consults
# get_skip_email_types() FIRST -- before it reads the user's own Notification Settings -- so a
# type listed here cannot be emailed by anybody, including a user who has explicitly ticked it
# on. A per-user default is defeated by the first person who re-enables it; this is not.
#
# Two consequences worth knowing rather than discovering:
#   - Frappe's own hooks.py lists "Alert" here, so this MERGES rather than replacing.
#   - Registering a type here makes the desk's "enable email for all users" button THROW for
#     it ("{0} never sends email, so it cannot be enabled for users."). That throw is the
#     assertion you want, not a bug to work around.
#
# The names are keys, not labels: they must match the installed `Notification Type` records,
# and renaming one silently re-enables email for it.
#
# WI-081 Phase 2 (v1.697.0): "Assignment". The operations manager chose one morning summary instead of an email per
# assignment, with individual emails for High priority only. Frappe emails every Assignment bell
# entry ("Assignment Update on ...", 78 in the 30 days to 2026-10-20) on top of this app's own
# "New ToDo Created" Notification (231), so assignees mostly got two. The bell entries stay; the
# High-priority email is the Notification, which this hook does not touch (it is not a Notification
# Log email); the summary is task_enhancements/assignment_alerts.py. This also silences My Work's
# own Assignment bells (done, nudged, handed over, escalated) by email: they reach people in the
# bell and in the next morning's summary.
notification_skip_email_types = ["Assignment"]

# `tabNotification Log` has grown untrimmed since this site was built, and nothing anywhere
# was ever going to stop it.
#
# Measured on production 2026-08-11: 9,717 rows, oldest 2025-07-09, and it is registered for
# retention in NEITHER `frappe/hooks.py` NOR `erpnext/hooks.py` -- checked against both hook
# dicts. `tabLogs To Clear` holds fifteen rows and Notification Log is not one of them. So
# every bell notification this site has ever produced is still on disk.
#
# One line fixes it, because the framework does the rest: the next `daily_maintenance` run
# calls LogSettings.add_default_logtypes(), which reads this hook and appends the missing
# `Logs To Clear` row itself. No patch, no fixture, no UI step.
#
# THE NUMBER IS CHOSEN ONCE AND NEVER REVISITED, so it is worth knowing why it is 90.
# `add_default_logtypes` only appends rows that are ABSENT -- it never updates an existing
# one -- so changing this value later has no effect on a site that already has the row, and
# the only remedy is editing `Logs To Clear` by hand on a bench. The site's own convention
# settled it: all fifteen existing rows are 90 days (bar DuckDB Sync at 45), including Error
# Log, whose hook value is 14 -- live proof that the hook loses to an existing row. 90 trims
# 6,322 of the 9,717 rows on the first run and matches everything around it.
#
# Two more mechanics that make this safe rather than merely small:
#   - `remove_unsupported_doctypes()` runs FIRST in run_log_clean_up and deletes the row of
#     any doctype whose controller has no `clear_old_logs(days)` -- retention would then stop
#     silently and permanently. Verified against the deployed build: NotificationLog
#     implements it, taking `days`.
#   - `frappe.get_hooks` merges dict-valued hooks across apps into a list per key and takes
#     `retentions[-1]`, so a second app declaring Notification Log would win on install
#     order. Nothing else declares it today.
#
# It also unlocks the one-time catch-up: `clear_log_table("Notification Log")` raises
# ValidationError("Unsupported logging DocType") for anything absent from this hook, and that
# helper is the only feasible way to clear thirteen months in one pass -- it copies the recent
# rows into a new table and swaps them, rather than issuing a DELETE across most of a table.
#
# `Chat Relay Job` and `Chat Inbound Event` were deliberately kept OUT of this dict while the
# chat module existed, because Chat Settings carried retention fields that claimed to control
# them and declaring a static number here would have made those fields lie. Both doctypes went
# in v1.426.0. The rule they illustrated stands: do not declare a static retention here for a
# table whose retention a settings field claims to own -- wire the field or remove it.
default_log_clearing_doctypes = {"Notification Log": 90}

# Trip Change Alert (travel_management, Plan a Trip PR 4) links its trip, and frappe v16's
# delete_doc refuses to delete a document any non-canceled row links to (check_if_doc_is_linked,
# after on_trash): without this, a trip that had ever sent a change alert could not be deleted.
# An alert left behind is harmless: the sender skips one whose trip is gone.
# Planner Draft Change (v1.601.0) links a Task or, since then, a maintenance visit, and its rows are
# kept as a record after Publish or Discard: without this a visit (or task) any planner had ever
# drafted could never be deleted. A draft whose target is gone shows as "no longer exists" on the
# planner and is discarded from there. v1.603.0: a New task row also links its Project, and a
# published one the Task it created (created_task); the same exemption covers both.
ignore_links_on_delete = ["User Form Draft", "Trip Change Alert", "Planner Draft Change"]
# Warehouse Floor Map / Warehouse Floor Map Shape (v1.818.0): a box on the warehouse map links the
# Warehouse it stands for. A map only points at warehouses, so it must never be the reason an empty
# bin cannot be deleted. The box left behind is drawn as "deleted" in the map's editor and refused
# on the map's next save until it is removed or tied to another warehouse. (A warehouse that is only
# DISABLED keeps its box: drawn dashed, saved as it is, and back when the warehouse is enabled.)
# Both names are listed: Frappe skips the child DocType that holds the Link, and the parent it
# reports. Added to the list above rather than written into it, because two suites read that line
# as it stands.
ignore_links_on_delete += ["Warehouse Floor Map", "Warehouse Floor Map Shape"]
# Captured Email (v1.911.0, customer email capture): a row records who logged an email and where it
# went. It must never be the reason a Customer, Opportunity, Project, User or the Communication
# itself cannot be deleted. Deleting the Communication deletes the row (on_trash above); deleting a
# record it points at leaves the row naming a record that is gone, which capture reads as "no target"
# (every read goes through can_read, which checks the record exists). A rename or merge rewrites the
# row's Link and Dynamic Link fields like any other (rename_doc, frappe v16.63.2).
ignore_links_on_delete += ["Captured Email"]

# Cache keys that `frappe.clear_cache()` must leave alone (v1.841.1). With no arguments it deletes
# EVERY cache key of the site except the patterns listed under this hook (frappe v16.60.2,
# cache_manager.clear_cache; Frappe's own list spares rate limits, the recorder and the like). And
# it is called by far more than `bench clear-cache`: `rename_doc` ends with it, so every Link on
# the QuickBooks Record Matching page that merges a duplicate wipes the whole site cache. That
# killed the Excel import mid-run on 2026-11-24 -- its preview's plan lives in the cache between
# Apply batches, so every batch after the first merge read "This preview has expired" (stopped at
# row 30 of 532) -- and it made a running export look lost to the page. Both prefixes belong to
# quickbooks_online/core/matching_excel.py (`_plan_key`, `_job_key`); each key has its own TTL,
# so nothing here lives forever. A deploy FLUSHDBs the cache, which no hook survives; the import
# rebuilds its plan from the uploaded file for that case.
# `job_number_rename:*` (v1.899.0): the renamer's six-hour wait after a job fails, its hour-long
# Drive pause and its day-long list of settled folders (project_enhancements/job_number_rename.py),
# each with its own TTL too. It calls `rename_doc` itself, so without this its next successful
# rename wiped them, and a job that always fails was retried, with a new Error Log row, on every run.
persistent_cache_keys = ["qbo_matching_import:*", "qbo_matching_excel:*", "job_number_rename:*"]

portal_menu_items = [
	# The Training entry left in v1.429.2. Courses are taken in the Desk now, and
	# `Training Learner` keeps desk_access = 0, so a customer contact holding it
	# could not open the destination -- a menu item leading to a login page teaches
	# people to ignore the menu, which was the reason the entry was held back until
	# the page existed in the first place.
	# portals step 1: the customer's account home, also Portal Settings' default_portal_home.
	{"title": "My Account", "route": "/my-account", "role": "Customer"},
	{"title": "Maintenance Records", "route": "/maintenance-records", "role": "Customer"},
	{"title": "Pay Invoices", "route": "/pay", "role": "Customer"},
	# event rentals (v1.565.0): a customer's rentals -- schedule, what is booked, invoices, and
	# the site-prep and change-request forms. Ownership-checked in asset_management/rental_portal.
	{"title": "My Rentals", "route": "/rentals", "role": "Customer"},
	# portals S1: a supplier's Requests for Quotation and the answer form. Scoped by the account's
	# Contact links in portals/supplier.py, not by the role; the role only decides the menu row.
	{"title": "Quote Requests", "route": "/supplier", "role": "Supplier"},
]

# ---------------------------------------------------------------------------
# Frappe Assistant Core (FAC) integration — read-only MCP tools + skills
# ---------------------------------------------------------------------------
# These hooks are read ONLY by frappe_assistant_core: its tool loader imports
# the dotted paths below (each wrapped in try/except on FAC's side), and its
# migrate hook syncs the skills manifest into FAC Skill rows. On sites without
# FAC installed they are inert strings — erpnext_enhancements has no import-
# time or install-time dependency on FAC. Do not import assistant_tools/* from
# app code (tripwire-tested). The assistant_tool_configs hook is deliberately
# NOT used: Frappe's hook merging list-wraps scalar values and FAC does not
# unwrap them — tool defaults live in each tool's default_config; per-site
# overrides go in site_config.json under "assistant_tools".
# NOTE: each module filename must equal its tool's name (FAC's custom_tools
# plugin derives tool identifiers from the module path).
# FAC 3.0.0 (verified): the same three hooks, the same BaseTool contract, the same
# `_safe_execute` seam the write gate wraps. FAC's own category for each tool below is
# kept in step with its annotations by ai_governance/fac_tool_categories.py (the
# after_migrate + doc_events entries above) -- see that module for why it matters.
assistant_tools = [
	# training: two read-only tools. Compliance status answers "is my team current"
	# and leads with the exceptions; learner record answers "can I send this person to
	# that job" and distinguishes a current certification from one superseded by a
	# material change to the course. Neither reports watch coverage on its own --
	# coverage is time with a video playing, not attention, and alone it reads as
	# proof of engagement that it cannot support.
	"erpnext_enhancements.assistant_tools.training_compliance_status.TrainingComplianceStatus",
	"erpnext_enhancements.assistant_tools.training_learner_record.TrainingLearnerRecord",
	# training_course_catalog is the course-shaped third: what exists, how each is
	# configured, and aggregate assignment/attempt counts. Its item_analysis is
	# aggregate ONLY and withholds questions below a small-n threshold -- a success
	# rate over three people is a statement about one identifiable person's answer
	# wearing a percentage as a disguise.
	"erpnext_enhancements.assistant_tools.training_course_catalog.TrainingCourseCatalog",
	# AI-authored trainings (draft -> confirm -> build). draft_course_spec is a
	# read tool: it turns a brief into a validated Course Spec via ERPNext's own
	# Vertex client and writes nothing. author_training_course is the write half
	# (APP_MUTATING): it builds a Training Course + unpublished draft from that
	# spec, deterministically, via the same engine the manual builder uses -- every
	# quiz question flagged unreviewed so publication stays gated on a human.
	"erpnext_enhancements.assistant_tools.draft_course_spec.DraftCourseSpec",
	"erpnext_enhancements.assistant_tools.author_training_course.AuthorTrainingCourse",
	# publish_training_course is the third step, and the one that had no tool at all:
	# publishing is NOT a document submit -- it is training_author.publish_version,
	# which materializes toc_json/content_hash from the lessons and only then submits.
	# So submit_document skipped the materializer and was refused by
	# _require_materialized_content, and nothing else could take a drafted course the
	# last inch. APP_MUTATING and Medium risk: it is a one-way door that freezes lesson
	# titles permanently and can fan assignments out to everyone.
	"erpnext_enhancements.assistant_tools.publish_training_course.PublishTrainingCourse",
	# create_training_draft_version is the rung BETWEEN authoring and publishing,
	# and its absence had a concrete cost: nothing could open a draft of a course
	# that already exists, so correcting a published course meant either editing the
	# live version's lessons in place -- which frappe permits, since a Training
	# Lesson is a plain document, and which the module forbids because learners are
	# reading that version -- or stopping to ask a human to press a button.
	# create_document cannot stand in: it makes an empty Training Course Version
	# with no lessons, and hand-copying the rows mints fresh lesson_key/block_key
	# values, which strands every resume position, checkpoint and video chapter,
	# because all of them join on the key rather than on an index.
	"erpnext_enhancements.assistant_tools.create_training_draft_version.CreateTrainingDraftVersion",
	# WI-080 PR 6a (v1.559.0): the company knowledge base's three READ tools, EXPLICIT_READONLY in
	# _gate.py. Each is a thin wrapper over knowledge_base/ai_tools.py, which reads the PUBLISHED
	# Knowledge Article as the caller and never the drafts' doctype (the gate's denylist refuses
	# that doctype to every generic tool as well). requires_permission is "Knowledge Article",
	# which every staff user reads, so FAC lists all three to the same people and Triton's one
	# shared tool catalogue does not change with whoever asked first. Every expected outcome (not
	# found, an unknown filter) is a normal return, because FAC logs an exception with the call's
	# arguments and its traceback. search_company_knowledge and fetch_knowledge_article are the
	# names ADR 0017 froze; list_company_knowledge is the table of contents its 2026-09-28
	# amendment added. Triton picks them up only after its own PR (FAC_CORE_PREFIXES) and a
	# snapshot + deploy_agents; see the CHANGELOG for v1.559.0.
	"erpnext_enhancements.assistant_tools.search_company_knowledge.SearchCompanyKnowledge",
	"erpnext_enhancements.assistant_tools.fetch_knowledge_article.FetchKnowledgeArticle",
	"erpnext_enhancements.assistant_tools.list_company_knowledge.ListCompanyKnowledge",
	# WI-080 PR 6b (v1.560.0): the knowledge base's one WRITE tool, in APP_MUTATING (Medium). It writes a
	# Draft (a new article, or a revision of a published one with nothing open) and, with
	# submit_for_review, submits that Draft for review in the same card, through the Submit for Review
	# button's own function. The gate asks its precheck before queueing (no card for a call that could
	# never run, carries a secret, or comes from someone without a KB role, and that refused call's AI
	# Action Log row keeps the lengths of the text, not the text); it runs only from its own confirmed
	# card, and only when the person confirming is the person who asked. It never approves, publishes,
	# sends back, withdraws, discards, retires or confirms, and returns no version's text. Its
	# requires_permission is the drafts' doctype, so FAC lists it only to KB Authors and KB Approvers,
	# and Triton is never offered it (Triton's own PR, _NOT_OFFERED_PREFIXES, deployed before this
	# merges). See knowledge_base/ai_draft.py and the CHANGELOG for v1.560.0.
	"erpnext_enhancements.assistant_tools.draft_knowledge_article.DraftKnowledgeArticle",
	# WI-079 slice 5 (v1.571.0): design review bundles. check_design_review_bundle is a dry run
	# (EXPLICIT_READONLY); submit_design_review imports one (APP_MUTATING, Medium, prechecked) and runs
	# only from a confirmed card, as the person who confirmed it, who must be a person with System
	# Manager. Both take the bundle inline (bundle_json, up to 3 MB) or as a private File (file_name).
	# Logic in design_review/ai_tools.py; the format in docs/design-review-bundle.md.
	"erpnext_enhancements.assistant_tools.check_design_review_bundle.CheckDesignReviewBundle",
	"erpnext_enhancements.assistant_tools.submit_design_review.SubmitDesignReview",
	"erpnext_enhancements.assistant_tools.maintenance_day_board.MaintenanceDayBoard",
	# event rentals (v1.567.0): read-only. The board (what is going out, holds lapsing, money
	# state) and the availability check (which fountains are free for given dates).
	"erpnext_enhancements.assistant_tools.rental_board.RentalBoard",
	"erpnext_enhancements.assistant_tools.rental_availability.RentalAvailability",
	"erpnext_enhancements.assistant_tools.maintenance_contract_status.MaintenanceContractStatus",
	"erpnext_enhancements.assistant_tools.maintenance_visit_history.MaintenanceVisitHistory",
	"erpnext_enhancements.assistant_tools.maintenance_site_briefing.MaintenanceSiteBriefing",
	"erpnext_enhancements.assistant_tools.project_status_overview.ProjectStatusOverview",
	"erpnext_enhancements.assistant_tools.project_procurement_status.ProjectProcurementStatus",
	# The physical counterpart of procurement_status: which suppliers have goods
	# waiting and where they are. Strips `api_key` from the underlying reply --
	# that is a live billable Google Maps BROWSER key, and an MCP client is not a
	# browser. Suppliers with no address are reported, not filtered: dropping them
	# produces a shorter route that is quietly wrong.
	"erpnext_enhancements.assistant_tools.project_pickup_route.ProjectPickupRoute",
	# project planner routes (v1.578.0): two read-only tools over the Project Planner's route engine.
	# crew_schedule_suggestions ranks the days a task could go by drive time (it books nothing);
	# crew_day_route returns one person's ordered route for one day, minus the browser key. Both
	# call api/project_planner and inherit its planner role gate. See assistant_tools/README.md.
	"erpnext_enhancements.assistant_tools.crew_schedule_suggestions.CrewScheduleSuggestions",
	"erpnext_enhancements.assistant_tools.crew_day_route.CrewDayRoute",
	# Project Planner Phase 5: "who is free on <day> for <n> hours?", per day, with the reason for
	# everyone who is not (day off, travelling, only so many hours left). Read-only, planner role
	# gate inherited from api/project_planner.who_is_free; "what is <person> doing" is crew_day_route.
	"erpnext_enhancements.assistant_tools.crew_who_is_free.CrewWhoIsFree",
	# Project Planner Phase 6D: "what's double-booked next week?", the Conflict center's list
	# (api/planner_conflicts.get_conflicts, planner role gate inherited). Read-only: no fixes, no
	# keeping, and never a personal block's note.
	"erpnext_enhancements.assistant_tools.crew_conflicts.CrewConflicts",
	# Contracts: where each stands in the e-signature flow. Returns none of the
	# signing evidence -- token hashes, the agreement text as signed, the signature
	# image, signer IP, user agent, consent wording. days_out is measured from
	# first_sent_on, because every reminder rewrites sent_on and a figure driven by
	# that reports the most-chased contract as the freshest.
	"erpnext_enhancements.assistant_tools.contract_signing_status.ContractSigningStatus",
	# KPI cockpit reader. Unqualified calls return only Watch/Bad values across the
	# departments the caller may see -- nine departments in full is a context bomb
	# that buries the four numbers that matter. refresh_kpi_dashboard is NOT
	# exposed: it rebuilds and commits.
	"erpnext_enhancements.assistant_tools.kpi_dashboard_status.KpiDashboardStatus",
	"erpnext_enhancements.assistant_tools.workforce_time_status.WorkforceTimeStatus",
	# v1.14.0 AI governance: the model's read-only half of the write-confirmation
	# round-trip (see assistant_tools/_gate.py — there is deliberately no MCP
	# confirm tool).
	"erpnext_enhancements.assistant_tools.check_ai_pending_action.CheckAiPendingAction",
	"erpnext_enhancements.assistant_tools.workforce_clock_in.WorkforceClockIn",
	"erpnext_enhancements.assistant_tools.workforce_clock_out.WorkforceClockOut",
	# v1.29.0 — the first AI *write* tool. Mutating: gated by _gate.py
	# (APP_MUTATING) so it proposes an AI Pending Action when write gating is on.
	"erpnext_enhancements.assistant_tools.create_followup_task.CreateFollowupTask",
	# v1.757.0 -- log a marker on the Marketing Performance trend (a site edit, a post, a campaign),
	# so an agent such as the SEO session records its own changes. Mutating: gated (APP_MUTATING),
	# Low risk (one create).
	"erpnext_enhancements.assistant_tools.log_marketing_event.LogMarketingEvent",
	# 2026-11-25 -- the knowledge base's reference library. save_knowledge_source saves a link as a
	# Knowledge Source (gated: APP_MUTATING, Low), which ERPNext then reads through its guarded fetch;
	# fetch_knowledge_source reads one source as the caller (EXPLICIT_READONLY), labeled unreviewed.
	# search_company_knowledge returns the library's matches in its own `references` list.
	"erpnext_enhancements.assistant_tools.save_knowledge_source.SaveKnowledgeSource",
	"erpnext_enhancements.assistant_tools.fetch_knowledge_source.FetchKnowledgeSource",
	# v1.545.0 — cancel a submitted document. FAC has submit_document and no cancel, and its
	# update_document refuses any change to a submitted document, so an approved
	# {"docstatus": 2} card could only fail. HIGH risk and never exempt, like submit
	# (_gate.py); the tool calls doc.cancel(), so Frappe's own permission and linked-document
	# checks apply.
	"erpnext_enhancements.assistant_tools.cancel_document.CancelDocument",
	# v1.32.0 — mdm_integration remote device actions. All mutating + gated; wipe/
	# lock/run-script are HIGH risk (see _gate.py). Each routes to the device's
	# provider (Miradore mobile / Action1 computers) via mdm_integration.actions.
	"erpnext_enhancements.assistant_tools.remote_lock_device.RemoteLockDevice",
	"erpnext_enhancements.assistant_tools.remote_wipe_device.RemoteWipeDevice",
	"erpnext_enhancements.assistant_tools.locate_device.LocateDevice",
	"erpnext_enhancements.assistant_tools.reboot_device.RebootDevice",
	"erpnext_enhancements.assistant_tools.run_device_script.RunDeviceScript",
	"erpnext_enhancements.assistant_tools.deploy_device_patch.DeployDevicePatch",
	# v1.70.0 — read-only status tools for subsystems that previously had no AI
	# surface (Stripe Payments, QuickBooks Online sync, Accounting Document Intake
	# review queue, Closed-Won -> Project hand-off backlog). All read-only (listed
	# in _gate.py EXPLICIT_READONLY); each gates on its subsystem's DocType.
	"erpnext_enhancements.assistant_tools.stripe_payment_status.StripePaymentStatus",
	"erpnext_enhancements.assistant_tools.quickbooks_sync_status.QuickbooksSyncStatus",
	"erpnext_enhancements.assistant_tools.document_intake_queue.DocumentIntakeQueue",
	"erpnext_enhancements.assistant_tools.closed_won_handoff_status.ClosedWonHandoffStatus",
	# v1.90.0 Water Engineering — fountain hydraulic calc tools. water_calc and
	# water_design_status are read-only (EXPLICIT_READONLY); save_water_design
	# writes a Water Feature Design and is gated (APP_MUTATING, Low risk). Since
	# v1.771.0 (Fountain Designer phase H) all three go through api/designer.py, the
	# page's own API: water_calc runs water_engineering/calculator.py (the Calculator
	# drawer's list and dispatch), water_design_status reads the stored verdict,
	# issues and readiness (design_status), and save_water_design saves a schema-2
	# model, or the old table payload merged onto it, through save_design.
	"erpnext_enhancements.assistant_tools.water_calc.WaterCalc",
	"erpnext_enhancements.assistant_tools.water_design_status.WaterDesignStatus",
	"erpnext_enhancements.assistant_tools.save_water_design.SaveWaterDesign",
	# v1.93.0 Water Engineering controls — read-only control-panel reader.
	"erpnext_enhancements.assistant_tools.control_panel_status.ControlPanelStatus",
	# v1.335.0 Inventory -- read-only Item naming advisor, implementing the ERPNext Item
	# Naming Schema SOP (docs/item-naming-schema.md). ADVISORY ONLY: nothing this tool does
	# blocks a save -- the SOP itself says compliance is procedural, and a third of the live
	# catalogue would fail the comma rule. The one thing that does refuse is the v1.532.0
	# Item doc_event above, and only for a NEW Item whose code duplicates an existing one
	# after normalisation or whose name is just its code.
	#
	# All judgement lives in the pure inventory_enhancements.item_naming_rules (no frappe,
	# so CI actually executes it); inventory_enhancements.item_naming does the reads. That
	# split is load-bearing here rather than stylistic: block occupancy is a character-level
	# rule that a MariaDB regex gets wrong in both directions -- anchored, it reports
	# PDT-0008 free while the sole record of that product holds it; unanchored, the
	# five-digit "(deleted)" family collapses onto four-digit slots that are genuinely free.
	"erpnext_enhancements.assistant_tools.item_naming_check.ItemNamingCheck",
	# v1.694.0 Inventory (ER-2026-1320546) -- the guided Item flow's AI suggest step for the
	# assistant: a description in, each suggested field (code family, POL-0602 name segments,
	# group, unit) with a reason and the naming rules' and guard's verdict out. Read-only
	# (EXPLICIT_READONLY): it writes no Item and no File. It never gives a PDT-/SRV- number or
	# invents a vendor part number; api/item_suggest.py and the pure item_suggest_rules hold it
	# to both. Gated on Item create, as the guided page's Suggest button is.
	"erpnext_enhancements.assistant_tools.item_naming_suggest.ItemNamingSuggest",
	# v1.726.0 -- the Supplier Finder's door: who sells this item, ranked by purchase evidence.
	"erpnext_enhancements.assistant_tools.supplier_search.SupplierSearch",
	# v1.339.0 CRM -- read-only naming advisor for the three doctypes that name themselves
	# after a party. Same posture as item_naming_check: advisory, no doc_event, every
	# judgement in the pure crm_enhancements.party_naming_rules so CI executes it.
	#
	# requires_permission is a single DocType and this tool spans three, so it gates on the
	# most broadly readable (Address) for VISIBILITY and re-checks the doctype actually
	# asked for inside execute(). Gating on the most restrictive would hide it from anyone
	# holding Opportunity but not Project, for no reason they could see.
	"erpnext_enhancements.assistant_tools.party_naming_check.PartyNamingCheck",
]

# Paths are relative to the app package dir (frappe.get_app_path).
assistant_skills = [
	{
		"app": "erpnext_enhancements",
		"manifest": "data/assistant_skills.json",
		"content_dir": "data/skills",
	},
]

# ---------------------------------------------------------------------------
# Kremio Connect integration: the Time Clock provider (v1.912.0)
# ---------------------------------------------------------------------------
# Read ONLY by kremio_connect, which is NOT installed on this site today: its provider loader
# imports the dotted path below. On a site without it these are inert strings. Nothing else in
# this app imports kremio_actions/*, kremio_actions/time_clock.py guards its own import of
# kremio_connect, and kremio_connect stays out of required_apps, so a site without it installs,
# migrates and runs exactly as before. Installing it on Sapphire needs the operations manager's
# OK after a TEST dry run.
#
# The provider is an adapter: every rule lives in workforce/time_clock.py, which records every
# clock event through the kiosk's own api.time_kiosk._log_time, so a clock-in from the Kremio app
# and one from /kiosk keep the same rules and land in the same Job Interval. Contract: Kremio
# Connect's docs/TIMECLOCK.md, protocol "1". See kremio_actions/README.md.
kremio_time_clock = ["erpnext_enhancements.kremio_actions.time_clock.SapphireTimeClock"]

# Triton in the Kremio app's chat (v1.938.0). Read ONLY by Kremio Connect 0.16.0 and later (its
# assistant contract, docs/ASSISTANT.md, protocol "1"); an older Kremio Connect ignores it, and so
# does a site without one. The provider is an adapter over triton_chat.py, the Desk widget's own
# bridge: the same people (user_has_widget_access), the same conversations, one hourly budget shared
# with the widget, and Approve/Decline through the widget's own confirm and cancel calls. Kremio's
# MCP stays off on this site (mcp_guard above); the chat is mobile-only on Kremio's side.
# kremio_actions/assistant.py guards its own import of kremio_connect. See kremio_actions/README.md.
kremio_assistant = ["erpnext_enhancements.kremio_actions.assistant.SapphireTriton"]

# The Time Kiosk in the Kremio app's Apps section (v1.912.0). Read by Kremio Connect's web-apps
# list and by nothing else, so it is inert until a Kremio Connect that reads it is installed.
# Deliberately NOT add_to_apps_screen, the hook of the same shape that Frappe reads itself, all at
# v16.63.2:
# - apps.get_default_path sends anyone with no default app to the /apps picker once there is a
#   second entry outside /desk. On prod that is most staff, since the system default app is blank.
# - flow/launcher.get_app_roots reads every route with no has_permission call, so every GET of
#   /kiosk would get Flow's launcher script. The kiosk's service worker would then cache that page
#   as its offline shell on a shared tablet.
# - change_log.get_versions and the boot's app data would show this app as "Time Kiosk".
# The has_permission still applies here: True only during a request to Kremio Connect's API and
# only for a user with an Employee. Keep it.
kremio_web_apps = [
	{
		"name": "erpnext_enhancements",
		"title": "Time Kiosk",
		"route": "/kiosk",
		"logo": "/assets/erpnext_enhancements/kiosk/icons/kiosk-icon-192.png",
		"has_permission": "erpnext_enhancements.workforce.time_clock.kiosk_in_kremio_apps",
	},
]

# ---------------------------------------------------------------------------
# Runtime framework monkeypatches
# ---------------------------------------------------------------------------
# Carried in app code so they survive `bench update` (vs. editing apps/frappe).
# Applied here because Frappe imports every app's hooks.py in every worker the
# first time it loads hooks, so this runs once per process before any patched
# path is reached. `_load_app_hooks` skips functions and `_`-prefixed names, so
# neither the import alias nor the call is mistaken for a hook. See
# monkeypatches.py for what/why — currently five:
#   1. stop a cached `None` (e.g. the `telephony` Module Def query) from crashing
#      get_modules_from_all_apps and the app switcher;
#   2. force-download every executable attachment type from /private/files/ and
#      set `nosniff`. v16's list is four extensions; frappe's develop widened it
#      to fourteen, and the seven in the gap are served INLINE from our own
#      origin with a scriptable Content-Type. nginx cannot hold this fix —
#      startup_script.sh regenerates its config from bench's template on boot;
#   3. templates, scripts and print formats never read knowledge base drafts
#      (2026-10-01): their globals read tables with no permission check. Wraps
#      Database.execute_query and File.get_content, and keeps drafts out of the
#      document cache; see knowledge_base/template_guard.py;
#   4. the AI connector's list_documents counts its results in a form Frappe 16
#      accepts (v1.727.1). FAC 3.0.0's string `count(name)` logged an Error Log
#      row on every call. Inert unless FAC's module is byte-for-byte 3.0.0's, so
#      it switches itself off when FAC is upgraded (fixed upstream in 3.1.0).
#      Delete it after that upgrade; see ai_governance/fac_list_documents_count.py;
#   5. the website print view (`/<DocType>/<name>`) takes only the DocType's exact
#      name (v1.755.4). frappe 16.53.0's PrintPage matched the name in any letter
#      case, then could not load a controller for that spelling and answered its
#      error page instead of a 404. It narrows PrintPage.can_render, which runs
#      after the static, web form, document and template renderers, so it cannot
#      hide their pages. The upstream fix, carried here; delete it once frappe
#      ships it.
# Also applied from before_request and before_job (monkeypatches.ensure_applied):
# hooks are served from the redis cache, so this import does not run in every worker.
from erpnext_enhancements.monkeypatches import apply as _apply_monkeypatches

_apply_monkeypatches()
