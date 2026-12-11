"""Desk bootinfo extensions (wired via ``extend_bootinfo`` in hooks.py).

Runs once per desk session load; keep it cheap — everything added here is
serialized into every desk page's boot payload.
"""

import frappe
from frappe.utils import get_url

from erpnext_enhancements.api.collab import get_collab_doctypes
from erpnext_enhancements.api.desk_shortcuts import get_visible_shortcuts_for_user
from erpnext_enhancements.crm_enhancements.data_quality import industry_rule_for_client
from erpnext_enhancements.feature_flags import (
	contacts_ux_enabled,
	contract_esign_enabled,
	contract_esign_public_page_enabled,
	document_merge_enabled,
	field_description_icons_enabled,
	field_text_wrap_enabled,
	fountain_move_intake_enabled,
	fountain_move_public_form_enabled,
	package_dispatch_enabled,
	process_automation_enabled,
	product_configurator_enabled,
)
from erpnext_enhancements.setup.dock_profiles import trim_home_grid
from erpnext_enhancements.setup.workspace_tweaks import drop_unreadable_sidebar_links
from erpnext_enhancements.utils.normalize_hook import desk_registry


def _warehouse_map_flag():
	"""``frappe.boot.ee_warehouse_map`` (v1.818.0): 1 when a Warehouse Map that is not hidden
	exists. Every "Show on map" door in the Desk reads it (the Bin Manager, the Item and Warehouse
	forms, two reports), so none of them is offered where it would lead to an empty page; Stock
	Scan reads the same fact in its own boot. Cosmetic: the page and its endpoints check
	permission themselves. Imported and asked here so that nothing about it can break the boot."""
	try:
		from erpnext_enhancements.inventory_enhancements.warehouse_map_files import has_visible_map

		return 1 if has_visible_map() else 0
	except Exception:
		return 0


def _configurable_products():
	"""``frappe.boot.ee_configurable_products`` (v1.827.0): ``[{name, product_name}]`` for the
	Configurable Products that are switched on, while the Product Configurator is. The Opportunity's
	"Quote <product>" action reads it for its label and its product choice, and is not offered when it
	is empty. One small read (one row on prod); cosmetic, since ``quoting.start_configuration``
	checks the product and the person itself. Never breaks the boot."""
	try:
		if not product_configurator_enabled():
			return []
		from erpnext_enhancements.product_configurator.quoting import enabled_products

		return [{"name": row.name, "product_name": row.product_name or row.name} for row in enabled_products()]
	except Exception:
		return []


def boot_session(bootinfo):
	"""Ship the live-collab doctype allowlist and feature flags to the desk client.

	``public/js/collab/live_form_sync.js`` reads ``frappe.boot.collab_doctypes``
	to decide which forms to attach to; the server-side authority for actual
	broadcasts remains ``api.collab.get_collab_doctypes()``. Settings changes
	therefore reach clients on their next page load, with no deploy.

	``frappe.boot.ee_process_automation`` gates the Jun 9 suite's desk UI
	(Generate Contract buttons, hand-off progress bar, Sales Pipeline board) —
	the server-side guards in ``feature_flags`` remain the authority.

	``frappe.boot.ee_desk_shortcuts`` is the per-user list of desk shortcut tiles
	the "Desk Shortcuts" Custom HTML Block renders on Home (see
	``api.desk_shortcuts``). It is purely cosmetic — target pages enforce their
	own permissions — and is computed defensively so it can never break boot.

	``frappe.boot.ee_field_description_icons`` gates the global desk script that
	renders field descriptions as hover ⓘ icons (see
	``public/js/global_enhancements/field_description_icons.js``).

	``frappe.boot.ee_field_text_wrap`` gates the global desk script and stylesheet
	that wrap long field values to three lines instead of truncating them, in
	child-table rows and on forms (see
	``public/js/global_enhancements/field_text_wrap.js``). Purely cosmetic — no
	server-side behaviour depends on it.

	``frappe.boot.ee_merge_tool`` gates the global "Merge into…" form button and
	list-view bulk action (see ``public/js/merge_tool/merge_tool.js``); the
	server-side guards in ``document_merge`` remain the authority.

	``frappe.boot.ee_contacts_ux`` gates the Contact/Address quick-entry dialogs
	and the in-place directory refresh (see
	``public/js/global_enhancements/contact_address_quick_entry.js``). The
	``contacts_ux.sync_contact_account_links`` server invariant is deliberately
	NOT gated — see ``feature_flags.contacts_ux_enabled``.
	The same flag gates the Customer/Supplier quick-entry dialogs
	(``party_quick_entry.js``); ``frappe.boot.ee_industry_rule`` tells the
	Customer one when Industry is required — ``data_quality.enforce_industry``
	on ``validate`` remains the authority.

	``frappe.boot.ee_product_configurator`` gates the Product Configuration /
	Configurable Product generation buttons (Item + BOM + Selling Price,
	Create Component Items, Create Quotation); the server-side guards in
	``product_configurator.api`` remain the authority.
	``frappe.boot.ee_configurable_products`` lists the enabled products for the
	Opportunity's "Quote <product>" action (:func:`_configurable_products`).

	``frappe.boot.ee_package_dispatch`` gates the Package Dispatch form's auto-fill
	triggers (catalog-item value + customer address); the form itself works with
	it off (hand-typed), and the server-side guards in ``package_dispatch.api``
	remain the authority.

	``frappe.boot.ee_fountain_move`` gates the Fountain Move Request list's "Send
	Intake Link" action and the invite buttons; ``ee_fountain_move_public`` tells
	the same UI whether the public form is actually live, so "Copy Public Link"
	can warn instead of handing out a URL that 404s. ``ee_fountain_move_url`` is
	the public form URL, resolved server-side via ``get_url`` so the client never
	hand-builds it. The server-side guards in ``feature_flags`` remain the
	authority for both. ``ee_fountain_move_locations`` is that list's store picker.

	``frappe.boot.ee_item_pickers`` carries the two settings the link pickers on the
	Maintenance Record, Section and Contract forms and on the Sales Order form filter by:
	the consumables Item Group and the water-feature Item. See :func:`_settings_for_forms`.

	``frappe.boot.sf_normalize`` is the registry of phone fields the Desk shows as
	``(801) 555-0100`` and normalizes as they are typed (form kit P2-B,
	``public/js/normalize/desk_display.js``). Absent when site_config's
	``disable_value_normalization`` is set, and the Desk then installs nothing. See
	``utils.normalize_hook.desk_registry``.

	``frappe.boot.sf_field_help`` lists the DocTypes with a help file in the repo (form kit
	P4.3, ``form_kit/help_text/``): their description tooltips also show the field's longer
	explanation, fetched by ``field_description_icons.js``. See ``form_kit.field_help``.

	``frappe.boot.sf_guided`` is ``{doctype: {"accepts": [fieldname, ...], "default": 0|1,
	"default_new": 0|1}}`` for the DocTypes with a guided flow (form kit P5.2,
	``public/js/guided_default.js``). With ``default`` 1 an existing record opens on the guided page
	rather than the form, and with ``default_new`` 1 a New does. Both are 0 for the config's
	``open_by_default: False`` (Item since P8.1, Opportunity since v1.904.0: today every flow), where
	the form's *Guided* button leads to the page,
	and for a person without write (``default``) or create (``default_new``) permission on the
	DocType, who keeps the form. ``accepts`` is what a new record may
	carry over from where it was started (``form_kit.steps.prefill_fields``). Empty when
	site_config's ``disable_guided_default`` is set, and the Desk then opens forms.

	``frappe.boot.module_sidebars`` loses the URL rows this app adds to a core sidebar for anyone
	who cannot read what they open: the Opportunity Kanban at the top of CRM, for someone without
	read on Opportunity. frappe never permission-checks a URL row. See
	``setup.workspace_tweaks.drop_unreadable_sidebar_links``.

	``frappe.boot.desktop_icons`` (the Desk home grid) is cut down to the profile's tiles for anyone
	whose dock profile has a home grid: the field technicians get Maintenance, Morning Briefing,
	CRM, Projects, Time Kiosk, Travel, Training and Stock Scan, the same as their Dock rail. Hiding
	only; System Managers and Workspace Managers keep the whole grid. See
	``setup.dock_profiles.trim_home_grid``.

	``frappe.boot.triton_frame`` is there only for a person on the framed Triton widget (v1.802.0),
	and its absence is what leaves the classic widget in charge. See :func:`_triton_frame`.
	"""
	bootinfo.collab_doctypes = sorted(get_collab_doctypes())
	bootinfo.ee_process_automation = 1 if process_automation_enabled() else 0
	bootinfo.ee_desk_shortcuts = get_visible_shortcuts_for_user()
	bootinfo.ee_field_description_icons = 1 if field_description_icons_enabled() else 0
	bootinfo.ee_field_text_wrap = 1 if field_text_wrap_enabled() else 0
	bootinfo.ee_merge_tool = 1 if document_merge_enabled() else 0
	bootinfo.ee_contacts_ux = 1 if contacts_ux_enabled() else 0
	bootinfo.ee_industry_rule = industry_rule_for_client()
	bootinfo.ee_product_configurator = 1 if product_configurator_enabled() else 0
	bootinfo.ee_configurable_products = _configurable_products()
	bootinfo.ee_package_dispatch = 1 if package_dispatch_enabled() else 0
	bootinfo.ee_fountain_move = 1 if fountain_move_intake_enabled() else 0
	bootinfo.ee_fountain_move_public = 1 if fountain_move_public_form_enabled() else 0
	bootinfo.ee_fountain_move_url = get_url("/fountain-move")
	bootinfo.ee_contract_esign = 1 if contract_esign_enabled() else 0
	bootinfo.ee_contract_esign_public = 1 if contract_esign_public_page_enabled() else 0
	pickers, locations = _settings_for_forms()
	bootinfo.ee_item_pickers = pickers
	bootinfo.ee_fountain_move_locations = locations if bootinfo.ee_fountain_move else []
	normalize_registry = desk_registry()
	if normalize_registry:
		bootinfo.sf_normalize = normalize_registry
	bootinfo.sf_field_help = _field_help_doctypes()
	bootinfo.ee_warehouse_map = _warehouse_map_flag()
	bootinfo.sf_guided = _guided_doctypes()
	drop_unreadable_sidebar_links(bootinfo)
	trim_home_grid(bootinfo)
	triton_frame = _triton_frame()
	if triton_frame:
		bootinfo.triton_frame = triton_frame


def _triton_frame():
	"""``frappe.boot.triton_frame`` for a person on the framed Triton widget, else nothing (v1.802.0).

	The key is absent for everyone on the classic widget, which is everyone until *Triton
	Assistant Settings > Widget* is changed. Present, it is ``{"origin", "url", "page_context"}``:
	where the frame loads from, and whether the Desk may tell it which record is open.
	``public/js/global_enhancements/triton_frame_gate.js`` reads it to load the framed loader, and
	the classic widget reads it to stay asleep. See ``api.triton_frame.frame_config``.

	Never raises, and imported here rather than at the top: that module pulls in ``triton_chat``
	and with it ``requests`` and ``werkzeug``, which the bench-free suites that import ``boot``
	do not stub.
	"""
	try:
		from erpnext_enhancements.api import triton_frame

		return triton_frame.boot_payload()
	except Exception:
		return None


def _field_help_doctypes():
	"""The guided-flow DocTypes with a help file (form kit P4.3). Never raises: boot runs everywhere."""
	try:
		from erpnext_enhancements.form_kit import field_help
		from erpnext_enhancements.form_kit.config import CONFIGS

		return sorted(doctype for doctype in CONFIGS if field_help.has_help(doctype))
	except Exception:
		return []


def _guided_doctypes():
	"""The DocTypes with a guided flow for this user, and whether each opens there by default
	(form kit P5.2; ``default`` since P8.1).

	Never raises: boot runs everywhere, and a broken flow config is not worth a broken desk.
	Whether the user may open the page at all is the browser's check (``frappe.boot.page_info``).
	"""
	try:
		if frappe.conf.get("disable_guided_default"):
			return {}
		from erpnext_enhancements.form_kit import steps as flow
		from erpnext_enhancements.form_kit.config import CONFIGS, opens_by_default

		out = {}
		for doctype, config in CONFIGS.items():
			# One DocType's broken flow leaves the others as they were.
			try:
				if not frappe.has_permission(doctype, "read"):
					continue
				steps = flow.flow_steps(doctype, None)
				by_default = opens_by_default(config)
				out[doctype] = {
					"accepts": sorted(flow.prefill_fields(doctype, steps)),
					# 0: the form stays where a record opens; the guided page is reached on
					# purpose (the form's Guided button, the start screen). Item, until reviewed;
					# Opportunity since v1.904.0, the business owner's call until the guided
					# interface covers the rest of the system (form_kit/config/opportunity.py).
					# And only for someone who can change the records: a person who may only read
					# them (an Item Manager reading deals, let in for the Item flow) keeps the form.
					"default": 1 if by_default and frappe.has_permission(doctype, "write") else 0,
					# A New of the DocType: the same, for someone who may create one.
					"default_new": 1 if by_default and frappe.has_permission(doctype, "create") else 0,
				}
			except Exception:
				continue
		return out
	except Exception:
		return {}


def _settings_for_forms():
	"""``(item pickers, fountain move store names)``, from ERPNext Enhancements Settings.

	**Read here, never from the browser.** Those forms used to ask for these values with
	``frappe.db.get_single_value`` and ``frappe.client.get``, which require read permission on
	the settings, a System Manager doctype. Everybody else got "No permission for ERPNext
	Enhancements Settings" every time one of those forms or lists opened (the operations manager, 2026-10-12:
	"they get a warning or error saying they don't have permissions for ERPNext
	Enhancements"). None of the three values is sensitive: an Item Group, an Item code and the
	names of the stores. The server-side code that acts on them reads the settings itself.

	Never raises: boot runs on every desk page, and a settings read is not worth a broken desk.
	"""
	try:
		settings = frappe.get_cached_doc("ERPNext Enhancements Settings")
	except Exception:
		return {}, []
	pickers = {
		"consumables_item_group": settings.get("consumables_item_group") or None,
		"water_feature_item": settings.get("water_feature_item") or None,
	}
	locations = [
		row.get("location_name")
		for row in settings.get("fountain_move_locations") or []
		if row.get("location_name") and not row.get("disabled")
	]
	return pickers, locations
