# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""after_migrate setup for Water Engineering.

``create_pump_item_fields`` adds the pump-spec fields the engine's pump selector
reads (rated flow/head + nameplate) to Item, gated to the "Pumps" item group.
Idempotent, like the other ``setup`` field creators wired in hooks.py
``after_migrate``.

``ensure_pump_catalog`` is the ``after_migrate`` entry: it creates those fields
and seeds the "Pumps" Item Group + a starter catalog from DOC-0028 (Design Part
Numbers). It runs on every migrate — so Frappe Cloud (where ``bench execute``
isn't available) gets the catalog automatically on deploy — and is idempotent
(skips existing item codes, never overwrites) and guarded (a seed error only
logs, never breaks the deploy). ``seed_pump_catalog`` is the same thing callable
directly (bench console / FAC ``run_python_code``) if a manual run is ever
wanted. Each pump's rated flow is derived from the GPH in its DOC-0028
description (GPH / 60); the head ("max lift") is not in the source data, so it is
left blank and the selector matches on flow + flags a pump-curve check.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

# DOC-0028 "Part Numbers", Category == Pump. Flow is the GPH in the description.
PUMP_CATALOG = [
	{"item_code": "500014", "item_name": "Pump, Aquasurge 2000", "gph": 2000, "vendor": "Aquascape", "vendor_no": "AQU-98125"},
	{"item_code": "500035", "item_name": "Pump, 66 GPH, Submersible", "gph": 66, "vendor": "Fountain Tech", "vendor_no": "FT-70-I"},
	{"item_code": "500141", "item_name": "Pump, 5811 GPH, Submersible", "gph": 5811, "vendor": "Atlantic", "vendor_no": "A-21"},
	{"item_code": "500144", "item_name": "Pump, 1200 GPH, Submersible", "gph": 1200, "vendor": "Little Giant", "vendor_no": "505025"},
	{"item_code": "500202", "item_name": "Pump, 4000 GPH, Submersible, Torpedo", "gph": 4000, "vendor": "", "vendor_no": "T4000"},
]


def create_pump_item_fields():
	"""Pump-spec fields on Item, shown only for the Pumps item group."""
	create_custom_fields(
		{
			"Item": [
				{
					"fieldname": "custom_pump_section",
					"label": "Pump Specifications",
					"fieldtype": "Section Break",
					"insert_after": "stock_uom",
					"depends_on": "eval:doc.item_group=='Pumps' || doc.custom_equipment_class=='Pump'",
					"collapsible": 1,
				},
				{
					"fieldname": "custom_rated_gpm",
					"label": "Rated Flow (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_pump_section",
					"description": "Max flow used by the Water Feature Design pump selector.",
				},
				{
					"fieldname": "custom_rated_tdh_ft",
					"label": "Rated Head (ft TDH)",
					"fieldtype": "Float",
					"insert_after": "custom_rated_gpm",
					"description": "Max head from the pump curve. Blank = selector matches on flow only.",
				},
				{
					"fieldname": "custom_pump_hp",
					"label": "HP",
					"fieldtype": "Float",
					"insert_after": "custom_rated_tdh_ft",
				},
				{
					"fieldname": "custom_pump_phase",
					"label": "Phase",
					"fieldtype": "Select",
					"options": "\n1\n3",
					"insert_after": "custom_pump_hp",
				},
				{
					"fieldname": "custom_pump_voltage",
					"label": "Voltage",
					"fieldtype": "Data",
					"insert_after": "custom_pump_phase",
				},
				{
					"fieldname": "custom_pump_fla_amps",
					"label": "FLA (A)",
					"fieldtype": "Float",
					"insert_after": "custom_pump_voltage",
				},
				{
					"fieldname": "custom_pump_cut_sheet",
					"label": "Cut Sheet",
					"fieldtype": "Attach",
					"insert_after": "custom_pump_fla_amps",
				},
				{
					# The pre-v1.758 place for curve points. Pump Curve records replace it
					# (one per impeller / speed, with provenance); the readers still fall back
					# to this table. Hidden since v1.799.1 (UI field audit: 0 of 1,574 Items
					# hold a row after migrate_item_pump_curves; the operations manager's rule is hide, never
					# delete). create_custom_fields updates the existing row on every migrate,
					# so the flag has to be here or the next deploy would unhide it.
					"fieldname": "custom_pump_curve",
					"label": "Pump Curve (legacy table)",
					"fieldtype": "Table",
					"options": "Pump Curve Point",
					"insert_after": "custom_pump_cut_sheet",
					"depends_on": "eval:(doc.custom_pump_curve || []).length",
					"hidden": 1,
					"description": "Legacy points. A Pump Curve record for this Item takes precedence; enter new curves under Pump Curves below.",
				},
				{
					"fieldname": "custom_pump_curve_chart",
					"label": "Pump Curve Chart",
					"fieldtype": "HTML",
					"insert_after": "custom_pump_curve",
					"depends_on": "eval:(doc.custom_pump_curve || []).length",
				},
				{
					# Filled by public/js/water_engineering/pump_curve_chart.js: this Item's
					# Pump Curve records, charted, with a button to add one.
					"fieldname": "custom_pump_curves_html",
					"label": "Pump Curves",
					"fieldtype": "HTML",
					"insert_after": "custom_pump_curve_chart",
				},
			]
		},
		ignore_validate=True,
	)
	frappe.db.commit()


def _seed_pump_items():
	"""Create the Pumps item group + the DOC-0028 starter pump items. Idempotent
	(skips existing item codes; never overwrites). Returns a summary dict."""
	if not frappe.db.exists("Item Group", "Pumps"):
		frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": "Pumps",
				"parent_item_group": "All Item Groups",
				"is_group": 0,
			}
		).insert(ignore_permissions=True)

	created, skipped = [], []
	for pump in PUMP_CATALOG:
		if frappe.db.exists("Item", pump["item_code"]):
			skipped.append(pump["item_code"])
			continue
		vendor = f" — {pump['vendor']} {pump['vendor_no']}".rstrip() if (pump["vendor"] or pump["vendor_no"]) else ""
		doc = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": pump["item_code"],
				"item_name": pump["item_name"],
				"item_group": "Pumps",
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"description": f"{pump['item_name']}{vendor} (DOC-0028).",
				"custom_rated_gpm": round(pump["gph"] / 60.0, 2),
			}
		)
		doc.insert(ignore_permissions=True)
		created.append(doc.name)

	frappe.db.commit()
	return {"created": created, "skipped": skipped}


def seed_pump_catalog():
	"""Create the pump-spec fields + the DOC-0028 starter catalog. Idempotent.
	Auto-run on migrate via ``ensure_pump_catalog`` (so Frappe Cloud gets it on
	deploy, no shell needed); also callable directly. Returns a summary dict."""
	create_pump_item_fields()
	return _seed_pump_items()


def ensure_pump_catalog():
	"""after_migrate entry: ensure the pump-spec Item fields and seed the starter
	catalog. The seed is guarded so a data hiccup can never break a deploy/migrate
	(it only logs) — the fields, which are schema, are created unguarded."""
	create_pump_item_fields()
	try:
		result = _seed_pump_items()
		if result.get("created"):
			frappe.logger().info(f"[water_engineering] seeded pumps: {result['created']}")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering pump catalog seed")


# --------------------------------------------------------------------------
# Aquatic-equipment catalog (filters, heaters, chem feed, controllers, skimmers,
# VGB drains, therapy jets, gauges, panel devices). Pumps keep their own fieldset
# (gated on item_group 'Pumps'); these are the rest of the health-dept equipment
# schedule, gated on a single ``custom_equipment_class`` driver so the schedule +
# electrical calcs can resolve each device's specs. Same idempotent + guarded
# after_migrate pattern as the pump catalog.
# --------------------------------------------------------------------------

# v1.758.0 added the Fountain Designer catalog classes after the aquatic ones (Pump to
# Fitting kit). Appended, never reordered or renamed: a stored value missing from the
# options makes the Item unsaveable.
EQUIPMENT_CLASS_OPTIONS = (
	"\nFilter\nHeater\nChemical Feed Pump\nChemical Controller\nSkimmer\n"
	"Suction Outlet (VGB)\nTherapy Jet\nReturn Inlet\nGauge / Meter\n"
	"Panel Electrical Device\nControl Hardware\n"
	"Pump\nNozzle\nLight\nAerator\nValve\nController\nFitting kit"
)
_ELEC_CLASSES = (
	"['Heater','Chemical Feed Pump','Chemical Controller','Panel Electrical Device','Control Hardware',"
	"'Light','Aerator','Valve','Controller']"
)


def create_equipment_item_fields():
	"""Aquatic-equipment spec fields on Item, gated by custom_equipment_class."""
	create_custom_fields(
		{
			"Item": [
				{
					"fieldname": "custom_aquatic_section",
					"label": "Aquatic Equipment",
					"fieldtype": "Section Break",
					"insert_after": "custom_pump_curve_chart",
					"collapsible": 1,
				},
				{
					"fieldname": "custom_equipment_class",
					"label": "Equipment Class",
					"fieldtype": "Select",
					"options": EQUIPMENT_CLASS_OPTIONS,
					"insert_after": "custom_aquatic_section",
					"description": "Drives the equipment schedule + which spec fields apply.",
				},
				{
					"fieldname": "custom_model_no",
					"label": "Model / Part No.",
					"fieldtype": "Data",
					"insert_after": "custom_equipment_class",
					"depends_on": "eval:doc.custom_equipment_class",
				},
				{
					"fieldname": "custom_nsf_listing",
					"label": "NSF / VGB Listing",
					"fieldtype": "Data",
					"insert_after": "custom_model_no",
					"depends_on": "eval:doc.custom_equipment_class",
				},
				{
					"fieldname": "custom_iapmo_listing",
					"label": "IAPMO / UPC Listing",
					"fieldtype": "Data",
					"insert_after": "custom_nsf_listing",
					"depends_on": "eval:doc.custom_equipment_class",
				},
				{
					"fieldname": "custom_spec_cut_sheet",
					"label": "Cut Sheet",
					"fieldtype": "Attach",
					"insert_after": "custom_iapmo_listing",
					"depends_on": "eval:doc.custom_equipment_class",
				},
				{
					"fieldname": "custom_equipment_elec_cb",
					"fieldtype": "Column Break",
					"insert_after": "custom_spec_cut_sheet",
				},
				{
					"fieldname": "custom_elec_voltage",
					"label": "Voltage",
					"fieldtype": "Data",
					"insert_after": "custom_equipment_elec_cb",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_elec_phase",
					"label": "Phase",
					"fieldtype": "Select",
					"options": "\n1\n3",
					"insert_after": "custom_elec_voltage",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_elec_hz",
					"label": "Hz",
					"fieldtype": "Select",
					"options": "\n60\n50",
					"insert_after": "custom_elec_phase",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_elec_fla_amps",
					"label": "FLA (A)",
					"fieldtype": "Float",
					"insert_after": "custom_elec_hz",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_elec_watts",
					"label": "Watts",
					"fieldtype": "Float",
					"insert_after": "custom_elec_fla_amps",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_elec_hp",
					"label": "HP",
					"fieldtype": "Float",
					"insert_after": "custom_elec_watts",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_requires_gfci",
					"label": "Requires GFCI",
					"fieldtype": "Check",
					"insert_after": "custom_elec_hp",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_nec680_bond",
					"label": "Bond/Ground per NEC 680",
					"fieldtype": "Check",
					"insert_after": "custom_requires_gfci",
					"depends_on": f"eval:{_ELEC_CLASSES}.includes(doc.custom_equipment_class)",
				},
				{
					"fieldname": "custom_filter_area_sqft",
					"label": "Filter Area (sq ft)",
					"fieldtype": "Float",
					"insert_after": "custom_nec680_bond",
					"depends_on": "eval:doc.custom_equipment_class=='Filter'",
				},
				{
					"fieldname": "custom_filter_max_flow_gpm",
					"label": "Filter Max Flow (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_filter_area_sqft",
					"depends_on": "eval:doc.custom_equipment_class=='Filter'",
				},
				{
					"fieldname": "custom_filter_media",
					"label": "Filter Media",
					"fieldtype": "Select",
					"options": "\nCartridge\nSand\nHigh-Rate Sand\nDE",
					"insert_after": "custom_filter_max_flow_gpm",
					"depends_on": "eval:doc.custom_equipment_class=='Filter'",
				},
				{
					"fieldname": "custom_heater_fuel",
					"label": "Heater Fuel",
					"fieldtype": "Select",
					"options": "\nElectric\nGas",
					"insert_after": "custom_filter_media",
					"depends_on": "eval:doc.custom_equipment_class=='Heater'",
				},
				{
					"fieldname": "custom_heater_kw",
					"label": "Heater kW",
					"fieldtype": "Float",
					"insert_after": "custom_heater_fuel",
					"depends_on": "eval:doc.custom_equipment_class=='Heater'",
				},
				{
					"fieldname": "custom_heater_btu_hr",
					"label": "Heater BTU/hr",
					"fieldtype": "Float",
					"insert_after": "custom_heater_kw",
					"depends_on": "eval:doc.custom_equipment_class=='Heater'",
				},
				{
					"fieldname": "custom_vgb_open_area_sqin",
					"label": "VGB Open Area (sq in)",
					"fieldtype": "Float",
					"insert_after": "custom_heater_btu_hr",
					"depends_on": "eval:doc.custom_equipment_class=='Suction Outlet (VGB)'",
				},
				{
					"fieldname": "custom_vgb_max_flow_gpm",
					"label": "VGB Max Flow (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_vgb_open_area_sqin",
					"depends_on": "eval:doc.custom_equipment_class=='Suction Outlet (VGB)'",
				},
				{
					"fieldname": "custom_vgb_rated",
					"label": "VGB Compliant",
					"fieldtype": "Check",
					"insert_after": "custom_vgb_max_flow_gpm",
					"depends_on": "eval:doc.custom_equipment_class=='Suction Outlet (VGB)'",
				},
				{
					"fieldname": "custom_jet_flow_gpm",
					"label": "Jet Flow (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_vgb_rated",
					"depends_on": "eval:doc.custom_equipment_class=='Therapy Jet'",
				},
				{
					"fieldname": "custom_jet_pressure_psi",
					"label": "Jet Pressure (PSI)",
					"fieldtype": "Float",
					"insert_after": "custom_jet_flow_gpm",
					"depends_on": "eval:doc.custom_equipment_class=='Therapy Jet'",
				},
				{
					"fieldname": "custom_skimmer_max_flow_gpm",
					"label": "Skimmer Max Flow (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_jet_pressure_psi",
					"depends_on": "eval:doc.custom_equipment_class=='Skimmer'",
				},
				{
					"fieldname": "custom_meter_kind",
					"label": "Meter Kind",
					"fieldtype": "Select",
					"options": "\nThermometer\nFlowmeter\nVacuum\nPressure",
					"insert_after": "custom_skimmer_max_flow_gpm",
					"depends_on": "eval:doc.custom_equipment_class=='Gauge / Meter'",
				},
				{
					"fieldname": "custom_meter_range",
					"label": "Meter Range",
					"fieldtype": "Data",
					"insert_after": "custom_meter_kind",
					"depends_on": "eval:doc.custom_equipment_class=='Gauge / Meter'",
				},
				{
					"fieldname": "custom_feed_rate_gpd",
					"label": "Feed Rate (GPD)",
					"fieldtype": "Float",
					"insert_after": "custom_meter_range",
					"depends_on": "eval:doc.custom_equipment_class=='Chemical Feed Pump'",
				},
				{
					"fieldname": "custom_controller_channels",
					"label": "Controller Channels",
					"fieldtype": "Data",
					"insert_after": "custom_feed_rate_gpd",
					"depends_on": "eval:doc.custom_equipment_class=='Chemical Controller'",
				},
			]
		},
		ignore_validate=True,
	)
	frappe.db.commit()


def create_catalog_item_fields():
	"""Fountain Designer catalog fields on Item (v1.758.0): listing, light, filter and
	aerator specs, and where every spec came from. Runs after
	``create_equipment_item_fields``, whose fields these are placed beside. The
	provenance block applies to every catalog class, the pumps included; the seed
	loader (``catalog_seed.py``) writes it on every record it touches.

	The source URL and the revision are Small Text, not Data (v1.774.3): a cited
	brochure title with its access date and page runs to 185 characters and some
	manufacturer URLs to 154, past Data's 140. Data -> Small Text is a change Frappe
	allows in place, and ``create_custom_fields`` makes it on the next migrate (it
	updates the existing Custom Field and widens the column). The URL keeps
	``options: "URL"``: Small Text's control inherits Data's open-link button."""
	create_custom_fields(
		{
			"Item": [
				{
					"fieldname": "custom_ul_listing",
					"label": "UL / ETL Listing",
					"fieldtype": "Data",
					"insert_after": "custom_iapmo_listing",
					"depends_on": "eval:doc.custom_equipment_class",
					"description": "e.g. UL 676 for an underwater light, UL 778 for a pump.",
				},
				{
					"fieldname": "custom_filter_design_rate_gpm_sqft",
					"label": "Filter Design Rate (GPM/sq ft)",
					"fieldtype": "Float",
					"insert_after": "custom_filter_media",
					"depends_on": "eval:doc.custom_equipment_class=='Filter'",
				},
				{
					"fieldname": "custom_filter_backwash_gpm",
					"label": "Filter Backwash (GPM)",
					"fieldtype": "Float",
					"insert_after": "custom_filter_design_rate_gpm_sqft",
					"depends_on": "eval:doc.custom_equipment_class=='Filter'",
				},
				{
					"fieldname": "custom_lumens",
					"label": "Lumens",
					"fieldtype": "Float",
					"insert_after": "custom_controller_channels",
					"depends_on": "eval:doc.custom_equipment_class=='Light'",
				},
				{
					"fieldname": "custom_beam_deg",
					"label": "Beam Angle (deg)",
					"fieldtype": "Float",
					"insert_after": "custom_lumens",
					"depends_on": "eval:doc.custom_equipment_class=='Light'",
				},
				{
					"fieldname": "custom_light_control",
					"label": "Light Control",
					"fieldtype": "Select",
					"options": "\nSwitched\nDMX\nProprietary",
					"insert_after": "custom_beam_deg",
					"depends_on": "eval:doc.custom_equipment_class=='Light'",
				},
				{
					"fieldname": "custom_max_depth_ft",
					"label": "Max Submersion Depth (ft)",
					"fieldtype": "Float",
					"insert_after": "custom_light_control",
					"depends_on": "eval:doc.custom_equipment_class=='Light'",
				},
				{
					"fieldname": "custom_ip_rating",
					"label": "IP Rating",
					"fieldtype": "Data",
					"insert_after": "custom_max_depth_ft",
					"depends_on": "eval:doc.custom_equipment_class=='Light'",
				},
				{
					"fieldname": "custom_aerator_pattern_height_ft",
					"label": "Aerator Pattern Height (ft)",
					"fieldtype": "Float",
					"insert_after": "custom_ip_rating",
					"depends_on": "eval:doc.custom_equipment_class=='Aerator'",
				},
				{
					"fieldname": "custom_aerator_pattern_diameter_ft",
					"label": "Aerator Pattern Diameter (ft)",
					"fieldtype": "Float",
					"insert_after": "custom_aerator_pattern_height_ft",
					"depends_on": "eval:doc.custom_equipment_class=='Aerator'",
				},
				{
					"fieldname": "custom_aerator_min_depth_ft",
					"label": "Aerator Min Water Depth (ft)",
					"fieldtype": "Float",
					"insert_after": "custom_aerator_pattern_diameter_ft",
					"depends_on": "eval:doc.custom_equipment_class=='Aerator'",
				},
				{
					"fieldname": "custom_aerator_cord_lengths",
					"label": "Aerator Cord Lengths",
					"fieldtype": "Data",
					"insert_after": "custom_aerator_min_depth_ft",
					"depends_on": "eval:doc.custom_equipment_class=='Aerator'",
					"description": "Available power-cord lengths, e.g. 50 / 100 / 150 ft.",
				},
				{
					"fieldname": "custom_spec_source_section",
					"label": "Spec Source",
					"fieldtype": "Section Break",
					"insert_after": "custom_aerator_cord_lengths",
					"collapsible": 1,
					"depends_on": "eval:doc.custom_equipment_class || doc.item_group=='Pumps'",
				},
				{
					"fieldname": "custom_spec_source_url",
					"label": "Spec Source URL",
					"fieldtype": "Small Text",
					"options": "URL",
					"insert_after": "custom_spec_source_section",
				},
				{
					"fieldname": "custom_spec_revision",
					"label": "Spec Revision",
					"fieldtype": "Small Text",
					"insert_after": "custom_spec_source_url",
					"description": "The datasheet or brochure and its revision the specs were read from.",
				},
				{
					"fieldname": "custom_generic_estimate",
					"label": "Generic Estimate",
					"fieldtype": "Check",
					"insert_after": "custom_spec_revision",
					"description": "Typical values for sizing before a model is chosen; the design warns when one reaches a submittal.",
				},
				{
					"fieldname": "custom_spec_source_cb",
					"fieldtype": "Column Break",
					"insert_after": "custom_generic_estimate",
				},
				{
					"fieldname": "custom_spec_verified_by",
					"label": "Spec Verified By",
					"fieldtype": "Link",
					"options": "User",
					"insert_after": "custom_spec_source_cb",
				},
				{
					"fieldname": "custom_spec_verified_on",
					"label": "Spec Verified On",
					"fieldtype": "Date",
					"insert_after": "custom_spec_verified_by",
				},
				{
					"fieldname": "custom_catalog_id",
					"label": "Catalog Row ID",
					"fieldtype": "Data",
					"insert_after": "custom_spec_verified_on",
					"description": "The id of the docs/fountain-designer/catalog row this Item was seeded from; the seed loader finds the Item by it.",
				},
				{
					"fieldname": "custom_spec_confidence",
					"label": "Spec Confidence",
					"fieldtype": "Data",
					"insert_after": "custom_catalog_id",
					"description": "How the numbers were obtained: table (published table) or digitized (read off a chart).",
				},
				{
					"fieldname": "custom_spec_method",
					"label": "Spec Reading Method",
					"fieldtype": "Data",
					"insert_after": "custom_spec_confidence",
					"description": "e.g. table, vector-path, visual-raster.",
				},
				{
					"fieldname": "custom_spec_error_band_pct",
					"label": "Spec Error Band (%)",
					"fieldtype": "Float",
					"insert_after": "custom_spec_method",
				},
			]
		},
		ignore_validate=True,
	)
	frappe.db.commit()


AQUATIC_EQUIPMENT_GROUPS = [
	"Filters", "Heaters", "Chemical Feed Pumps", "Chemical Controllers",
	"Skimmers", "Suction Outlets", "Therapy Jets", "Return Inlets",
	"Gauges & Meters", "Panel Electrical Devices", "Control Hardware",
]

# Fika Reflexology Spa reference equipment (Salt Lake County Health Dept, 2023).
EQUIPMENT_CATALOG = [
	{
		"item_code": "FILTER-PENTAIR-CC150", "item_name": "Cartridge Filter, Pentair CC-150",
		"item_group": "Filters", "equipment_class": "Filter",
		"specs": {"custom_model_no": "CC-150", "custom_nsf_listing": "NSF/ANSI 50",
				  "custom_filter_area_sqft": 150, "custom_filter_max_flow_gpm": 56,
				  "custom_filter_media": "Cartridge"},
	},
	{
		"item_code": "HEATER-COATES-11KW", "item_name": "Electric Heater, Coates 11kW",
		"item_group": "Heaters", "equipment_class": "Heater",
		"specs": {"custom_model_no": "11KW 240V 1PH", "custom_heater_fuel": "Electric",
				  "custom_heater_kw": 11, "custom_elec_voltage": "240", "custom_elec_phase": "1",
				  "custom_elec_watts": 11000, "custom_elec_fla_amps": 45.83, "custom_nec680_bond": 1},
	},
	{
		"item_code": "HEATER-TRIANGLE-FM80", "item_name": "Gas Heater, Triangle FM-80",
		"item_group": "Heaters", "equipment_class": "Heater",
		"specs": {"custom_model_no": "FM-80", "custom_heater_fuel": "Gas", "custom_heater_btu_hr": 80000},
	},
	{
		"item_code": "CHEMPUMP-STENNER-45M1", "item_name": "Chemical Feed Pump, Stenner 45M1",
		"item_group": "Chemical Feed Pumps", "equipment_class": "Chemical Feed Pump",
		"specs": {"custom_model_no": "45M1", "custom_elec_voltage": "120", "custom_elec_phase": "1",
				  "custom_elec_hz": "60", "custom_elec_fla_amps": 1.7, "custom_elec_hp": 0.0333,
				  "custom_requires_gfci": 1},
	},
	{
		"item_code": "CHEMCTRL-IPS-M820", "item_name": "Chemical Controller, IPS M820",
		"item_group": "Chemical Controllers", "equipment_class": "Chemical Controller",
		"specs": {"custom_model_no": "M820", "custom_elec_voltage": "120", "custom_elec_fla_amps": 5,
				  "custom_controller_channels": "ORP / pH"},
	},
	{
		"item_code": "SKIMMER-HAYWARD-1084FVE", "item_name": "Skimmer, Hayward 1084FVE",
		"item_group": "Skimmers", "equipment_class": "Skimmer",
		"specs": {"custom_model_no": "1084FVE", "custom_skimmer_max_flow_gpm": 75},
	},
	{
		"item_code": "DRAIN-WATERWAY-640358", "item_name": "Main Drain (VGB), Waterway 640-358xV",
		"item_group": "Suction Outlets", "equipment_class": "Suction Outlet (VGB)",
		"specs": {"custom_model_no": "640-358xV", "custom_nsf_listing": "VGB / ANSI-APSP-16",
				  "custom_vgb_open_area_sqin": 9.02, "custom_vgb_rated": 1},
	},
	{
		"item_code": "JET-WATERWAY-210-4120", "item_name": "Therapy Jet, Waterway 210-4120",
		"item_group": "Therapy Jets", "equipment_class": "Therapy Jet",
		"specs": {"custom_model_no": "210-4120", "custom_jet_flow_gpm": 8, "custom_jet_pressure_psi": 15},
	},
	{
		"item_code": "METER-BLUEWHITE-F30200PR", "item_name": "Flowmeter, Blue-White F30200PR",
		"item_group": "Gauges & Meters", "equipment_class": "Gauge / Meter",
		"specs": {"custom_model_no": "F30200PR", "custom_meter_kind": "Flowmeter", "custom_meter_range": "15-70 GPM"},
	},
	{
		"item_code": "THERMO-PASCO-1450", "item_name": "In-line Thermometer, Pasco 1450",
		"item_group": "Gauges & Meters", "equipment_class": "Gauge / Meter",
		"specs": {"custom_model_no": "1450", "custom_meter_kind": "Thermometer", "custom_meter_range": "40-240 F"},
	},
	{
		"item_code": "GAUGE-PASCO-1463A", "item_name": "Vacuum/Pressure Gauge, Pasco 1463A",
		"item_group": "Gauges & Meters", "equipment_class": "Gauge / Meter",
		"specs": {"custom_model_no": "1463A", "custom_meter_kind": "Vacuum", "custom_meter_range": "compound"},
	},
	{
		"item_code": "ELEC-GFCI-120", "item_name": "GFCI Receptacle, 120VAC",
		"item_group": "Panel Electrical Devices", "equipment_class": "Panel Electrical Device",
		"specs": {"custom_elec_voltage": "120", "custom_requires_gfci": 1, "custom_nec680_bond": 1},
	},
]


def _seed_equipment_items():
	"""Create the Aquatic Equipment item-group tree + the Fika reference items.
	Idempotent (skips existing item codes; never overwrites)."""
	if not frappe.db.exists("Item Group", "Aquatic Equipment"):
		frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": "Aquatic Equipment",
				"parent_item_group": "All Item Groups",
				"is_group": 1,
			}
		).insert(ignore_permissions=True)
	for group in AQUATIC_EQUIPMENT_GROUPS:
		if not frappe.db.exists("Item Group", group):
			frappe.get_doc(
				{
					"doctype": "Item Group",
					"item_group_name": group,
					"parent_item_group": "Aquatic Equipment",
					"is_group": 0,
				}
			).insert(ignore_permissions=True)

	created, skipped = [], []
	for eq in EQUIPMENT_CATALOG:
		if frappe.db.exists("Item", eq["item_code"]):
			skipped.append(eq["item_code"])
			continue
		doc = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": eq["item_code"],
				"item_name": eq["item_name"],
				"item_group": eq["item_group"],
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"custom_equipment_class": eq["equipment_class"],
				"description": f"{eq['item_name']} — Fika Reflexology Spa reference equipment.",
				**eq.get("specs", {}),
			}
		)
		doc.insert(ignore_permissions=True)
		created.append(doc.name)

	frappe.db.commit()
	return {"created": created, "skipped": skipped}


def seed_equipment_catalog():
	"""Create the equipment-spec fields + seed the Fika reference catalog.
	Idempotent; auto-run on migrate via ``ensure_equipment_catalog`` and also
	callable directly (bench console / FAC)."""
	create_equipment_item_fields()
	create_catalog_item_fields()
	return _seed_equipment_items()


def ensure_equipment_catalog():
	"""after_migrate entry: ensure the equipment-spec and catalog Item fields and seed
	the Fika reference catalog. Fields (schema) are created unguarded; the seed is
	guarded so a data hiccup can never break a deploy/migrate. The Fountain Designer
	catalog itself is never seeded here: ``catalog_seed.seed_catalog`` loads only the
	rows the operations manager approved, and only when someone runs it."""
	create_equipment_item_fields()
	create_catalog_item_fields()
	try:
		result = _seed_equipment_items()
		if result.get("created"):
			frappe.logger().info(f"[water_engineering] seeded aquatic equipment: {result['created']}")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering equipment catalog seed")


# Generic starter Nozzle Profiles (Cd + orifice area). These are the same generic
# estimates the legacy assistant used — clearly flagged so engineers replace them
# with manufacturer cut-sheet data. Orifice nozzle flow needs sourced Cd/orifice,
# so a starter catalog lets orifice features compute immediately.
# The types are v1.758.0's Nozzle Profile options; patches/remap_nozzle_profile_types
# moved the rows seeded under the old names (Smooth Bore, Aerating, Spray, Cascade).
NOZZLE_PROFILE_SEED = [
	{"profile_name": "Generic Smooth Bore", "nozzle_type": "Orifice Jet", "cd": 0.97, "area": 0.20},
	{"profile_name": "Generic Aerating", "nozzle_type": "Foam / Aerating", "cd": 0.70, "area": 0.55},
	{"profile_name": "Generic Geyser", "nozzle_type": "Geyser", "cd": 0.62, "area": 0.90},
	{"profile_name": "Generic Spray", "nozzle_type": "Spray Ring", "cd": 0.85, "area": 0.30},
	{"profile_name": "Generic Cascade", "nozzle_type": "Cascade / Fan", "cd": 0.80, "area": 0.40},
]


def seed_nozzle_profiles():
	"""Create the generic starter Nozzle Profiles. Idempotent (skips existing)."""
	created, skipped = [], []
	for prof in NOZZLE_PROFILE_SEED:
		if frappe.db.exists("Nozzle Profile", prof["profile_name"]):
			skipped.append(prof["profile_name"])
			continue
		frappe.get_doc(
			{
				"doctype": "Nozzle Profile",
				"profile_name": prof["profile_name"],
				"nozzle_type": prof["nozzle_type"],
				"is_generic_estimate": 1,
				"discharge_coefficient": prof["cd"],
				"orifice_area_in2": prof["area"],
				"notes": "Generic estimate — replace Cd/orifice with manufacturer cut-sheet data.",
			}
		).insert(ignore_permissions=True)
		created.append(prof["profile_name"])
	frappe.db.commit()
	return {"created": created, "skipped": skipped}


def ensure_nozzle_profiles():
	"""after_migrate entry: seed the generic starter Nozzle Profiles (guarded)."""
	try:
		result = seed_nozzle_profiles()
		if result.get("created"):
			frappe.logger().info(f"[water_engineering] seeded nozzle profiles: {result['created']}")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering nozzle profile seed")


# Starter Standard Notes for the submittal packet's SP-5 notes sheet — the
# health-department boilerplate keyed to code articles (the engineer edits/adds
# per jurisdiction). Drawn from the Fika submittal; degree signs written as text
# to avoid encoding surprises across platforms.
STANDARD_NOTES_SEED = [
	{"note_key": "elec-680-bonding", "category": "Electrical", "governing_code": "2005 NEC Art. 680",
	 "sort_order": 10, "title": "Bonding & Grounding",
	 "body": "Provide bonding and grounding of the pool/spa to an equipotential bonding grid in the deck, "
			 "motors, and equipment-room equipment (including GFCI protection) per the 2005 NEC Article 680 "
			 "or current adopted electrical code."},
	{"note_key": "elec-680-gfci", "category": "Electrical", "governing_code": "2005 NEC Art. 680",
	 "sort_order": 20, "title": "GFCI & Outlets",
	 "body": "No outlets within 10 ft of the pool; all outlets 10 ft to 20 ft from the pool shall be GFCI "
			 "protected per the 2005 NEC Article 680 or current adopted electrical code."},
	{"note_key": "elec-interlock", "category": "Electrical", "governing_code": "",
	 "sort_order": 30, "title": "Equipment Interlocking",
	 "body": "Interlock the circulation pump with the chemical feeders. Interlock the circulation pump with "
			 "the heater if a flow switch is not installed on the heater."},
	{"note_key": "elec-eshutoff", "category": "Electrical", "governing_code": "",
	 "sort_order": 40, "title": "Emergency Shut-off & Timer",
	 "body": "Provide an emergency shut-off switch for the spa and a 15-minute (maximum) timer for each jet "
			 "pump, at a location requiring the bather to exit the spa before it can be reset, per N.E.C. "
			 "Article 680."},
	{"note_key": "gen-temps", "category": "General", "governing_code": "",
	 "sort_order": 10, "title": "Water Temperature",
	 "body": "Pool water temperatures for general use must be within the range of 82 to 86 deg F. The maximum "
			 "spa water temperature is 104 deg F."},
	{"note_key": "gen-listing", "category": "General", "governing_code": "",
	 "sort_order": 20, "title": "Shell Listing",
	 "body": "Acrylic/fiberglass spas must be listed by IAPMO and bear the IAPMO logo, or meet equivalent "
			 "construction and material standards."},
	{"note_key": "sign-caution", "category": "Safety Signs", "governing_code": "",
	 "sort_order": 10, "title": "Spa Caution Sign",
	 "body": "A spa pool must have an easily readable caution sign mounted adjacent to the entrance, with "
			 "'CAUTION' in bold letters at least two inches high, listing the standard bather advisories "
			 "(heart disease / high blood pressure / pregnancy / alcohol / 15-minute limit / children under 5 "
			 "prohibited)."},
	{"note_key": "dress-fixtures", "category": "Dressing Room", "governing_code": "",
	 "sort_order": 10, "title": "Dressing Rooms",
	 "body": "Provide separate dressing rooms for each sex with smooth, non-slip, impervious surfaces, coved "
			 "wall/floor junctions, floors sloped to a drain, and no carpeting."},
]


def _seed_standard_notes():
	"""Seed the starter Standard Notes for the packet SP-5 sheet. Idempotent."""
	created, skipped = [], []
	for note in STANDARD_NOTES_SEED:
		if frappe.db.exists("Standard Note", note["note_key"]):
			skipped.append(note["note_key"])
			continue
		frappe.get_doc({"doctype": "Standard Note", "active": 1, **note}).insert(ignore_permissions=True)
		created.append(note["note_key"])
	frappe.db.commit()
	return {"created": created, "skipped": skipped}


def ensure_standard_notes():
	"""after_migrate entry: seed the starter Standard Notes (guarded)."""
	try:
		result = _seed_standard_notes()
		if result.get("created"):
			frappe.logger().info(f"[water_engineering] seeded standard notes: {result['created']}")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering standard notes seed")


# Starter Standard Details for the packet's SP-4 details sheet. These are simple
# schematic PLACEHOLDERS (inline SVG, which prints reliably) — the engineer
# replaces them with manufacturer cut-sheet drawings. Kept intentionally spare.
_DETAIL_VGB = (
	'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 170" width="100%" style="max-width:320px">'
	'<rect x="0" y="0" width="320" height="170" fill="#fff"/>'
	'<rect x="60" y="45" width="200" height="70" rx="4" fill="#eef2f6" stroke="#4a5568" stroke-width="1.5"/>'
	'<line x1="70" y1="60" x2="250" y2="60" stroke="#718096" stroke-dasharray="4 3"/>'
	'<line x1="70" y1="70" x2="250" y2="70" stroke="#718096" stroke-dasharray="4 3"/>'
	'<text x="160" y="35" text-anchor="middle" font-size="10" font-family="Helvetica" fill="#718096">Listed anti-entrapment cover, 2 outlets min.</text>'
	'<text x="160" y="95" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#718096">Max approach velocity 1.5 ft/s (one blocked)</text>'
	'<path d="M160 115 L160 150" stroke="#2b6cb0" stroke-width="2"/>'
	'<text x="160" y="165" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#222">To recirculation pump (NSF hard PVC)</text>'
	"</svg>"
)
_DETAIL_SKIMMER = (
	'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 170" width="100%" style="max-width:320px">'
	'<rect x="0" y="0" width="320" height="170" fill="#fff"/>'
	'<rect x="40" y="30" width="240" height="40" rx="3" fill="#eef2f6" stroke="#4a5568" stroke-width="1.5"/>'
	'<text x="160" y="55" text-anchor="middle" font-size="10" font-family="Helvetica" fill="#222">Skimmer with weir + basket</text>'
	'<rect x="120" y="70" width="80" height="55" fill="#fff" stroke="#4a5568" stroke-width="1.5"/>'
	'<path d="M160 125 L160 150" stroke="#2b6cb0" stroke-width="2"/>'
	'<text x="160" y="165" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#718096">Suction to pump (VGB relief)</text>'
	"</svg>"
)
_DETAIL_JBOX = (
	'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 170" width="100%" style="max-width:320px">'
	'<rect x="0" y="0" width="320" height="170" fill="#fff"/>'
	'<rect x="130" y="20" width="60" height="34" rx="3" fill="#eef2f6" stroke="#4a5568" stroke-width="1.5"/>'
	'<text x="160" y="42" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#222">J-Box</text>'
	'<text x="160" y="68" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#718096">Min. 4&#39;-0&quot; from water&#39;s edge, 3&quot; above deck</text>'
	'<path d="M160 54 L160 120" stroke="#2b6cb0" stroke-width="2"/>'
	'<rect x="120" y="120" width="80" height="30" rx="3" fill="#fff" stroke="#4a5568" stroke-width="1.5"/>'
	'<text x="160" y="139" text-anchor="middle" font-size="9" font-family="Helvetica" fill="#222">Light niche</text>'
	'<text x="160" y="165" text-anchor="middle" font-size="8" font-family="Helvetica" fill="#718096">Conduit + grounding by electrical contractor, NEC 680</text>'
	"</svg>"
)

STANDARD_DETAILS_SEED = [
	{"detail_key": "detail-vgb-suction", "category": "Suction", "governing_code": "",
	 "sort_order": 10, "title": "VGB Suction Outlet Detail", "svg": _DETAIL_VGB},
	{"detail_key": "detail-skimmer", "category": "Skimmer", "governing_code": "",
	 "sort_order": 10, "title": "Skimmer Detail", "svg": _DETAIL_SKIMMER},
	{"detail_key": "detail-light-jbox", "category": "J-Box", "governing_code": "",
	 "sort_order": 10, "title": "Underwater Light J-Box Detail", "svg": _DETAIL_JBOX},
]


def _seed_standard_details(overwrite=False):
	"""Seed the starter Standard Details for the packet SP-4 sheet. Idempotent;
	pass overwrite to refresh the seeded schematic SVGs (never touches non-seed)."""
	created, skipped = [], []
	for detail in STANDARD_DETAILS_SEED:
		if frappe.db.exists("Standard Detail", detail["detail_key"]):
			if overwrite:
				doc = frappe.get_doc("Standard Detail", detail["detail_key"])
				doc.svg = detail["svg"]
				doc.save(ignore_permissions=True)
			skipped.append(detail["detail_key"])
			continue
		frappe.get_doc({"doctype": "Standard Detail", "active": 1, **detail}).insert(ignore_permissions=True)
		created.append(detail["detail_key"])
	frappe.db.commit()
	return {"created": created, "skipped": skipped}


def ensure_standard_details():
	"""after_migrate entry: seed the starter Standard Details (guarded)."""
	try:
		result = _seed_standard_details()
		if result.get("created"):
			frappe.logger().info(f"[water_engineering] seeded standard details: {result['created']}")
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering standard details seed")


# Workspace triage cards over the denormalized issue counters recompute()
# writes onto every design (see issues.py) — "which designs need attention"
# without opening a single one.
WATER_NUMBER_CARDS = [
	{
		"name": "Water Designs with Blockers",
		"label": "Designs with Blockers",
		"document_type": "Water Feature Design",
		"filters_json": '[["Water Feature Design","blocker_count",">",0],["Water Feature Design","docstatus","<",2]]',
		"color": "#CB2929",
	},
	{
		"name": "Water Designs Ready to Issue",
		"label": "Designs Ready to Issue",
		"document_type": "Water Feature Design",
		"filters_json": '[["Water Feature Design","issue_ready","=",1],["Water Feature Design","status","!=","Issued"],["Water Feature Design","docstatus","=",0]]',
		"color": "#29CD42",
	},
]


def ensure_water_number_cards():
	"""after_migrate entry: upsert the Water Engineering workspace Number Cards
	(idempotent + guarded, like the other water_engineering setup entries)."""
	try:
		for spec in WATER_NUMBER_CARDS:
			values = {
				"label": spec["label"],
				"type": "Document Type",
				"document_type": spec["document_type"],
				"function": "Count",
				"filters_json": spec["filters_json"],
				"is_public": 1,
				"show_percentage_stats": 0,
				"color": spec["color"],
			}
			if frappe.db.exists("Number Card", spec["name"]):
				card = frappe.get_doc("Number Card", spec["name"])
				card.update(values)
				card.save(ignore_permissions=True)
			else:
				card = frappe.new_doc("Number Card")
				card.update(values)
				# insert(set_name=...) survives autoname; assigning card.name
				# before save() does NOT (set_new_name wipes it -> the workspace
				# block would point at a card that doesn't exist).
				card.insert(ignore_permissions=True, set_name=spec["name"])
		frappe.db.commit()
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Water Engineering number cards")
