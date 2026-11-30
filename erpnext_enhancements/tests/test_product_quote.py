"""Bench-free tests for the E-Stop quote-to-order slice (v1.827.0).

Plain pytest functions, so CI runs this file in its own ``python -m pytest`` step (``python -m
unittest`` would collect nothing from it). What it holds:

* the one line format every configured product is quoted in, built from the shipped PDT-0040 seed
  (so a seed edit that changes what a customer reads shows up here);
* who a Quotation is for, and the Quotation's header and line (the configured price kept, the
  warehouse a Sales Order needs, the link back to the configuration);
* options given as data (the phone page and the Triton tool will start configurations that way);
* the refusals' plain words;
* the product-sale rule that keeps a project away from a product sale, in Python and in SQL;
* the deal link: a configurator quote names its deal by its own field, so ERPNext never moves or
  freezes the deal's stage from it (a Sales Order, then Closed Won; a lost quote);
* the wiring: hooks, the hand-off, the endpoints, the no-commit contract, the DocType JSON.

The modules under test import no frappe at module level; where a function reads the database, a
small fake ``frappe`` stands in through ``monkeypatch`` and is removed afterwards.

Run: python -m pytest erpnext_enhancements/tests/test_product_quote.py -q
"""

import ast
import io
import json
import re
import sys
import tokenize
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements.crm_enhancements import product_sale
from erpnext_enhancements.product_configurator.engine import quote
from erpnext_enhancements.product_configurator.seed_data import PDT_0040

APP = REPO_ROOT / "erpnext_enhancements"
STAGES = [
	"Qualification",
	"Needs Analysis",
	"Proposal/Price Quote",
	"Negotiation/Review",
	"Lost",
	"Closed Won",
	"On Hold",
]


def _code(path):
	"""A Python file's source with comments and docstrings removed (absence checks read code only)."""
	source = Path(path).read_text(encoding="utf-8")
	out = []
	previous = tokenize.INDENT
	for tok in tokenize.generate_tokens(io.StringIO(source).readline):
		if tok.type == tokenize.COMMENT:
			continue
		if tok.type == tokenize.STRING and previous in (tokenize.INDENT, tokenize.NEWLINE, tokenize.DEDENT):
			previous = tok.type
			continue
		out.append(tok.string)
		previous = tok.type
	return " ".join(out)


def seed_rows(**chosen):
	"""The option rows a new PDT-0040 configuration holds, as ``sync_option_rows`` builds them.

	``chosen`` overrides a default: ``mounting="2"`` or ``relay_qty=1``.
	"""
	rows = []
	defaults = {}
	for opt in PDT_0040["options"]:
		if opt["option_type"] == "Choice" and (opt.get("is_default") or opt["option_key"] not in defaults):
			defaults[opt["option_key"]] = str(opt["choice_code"])
	for opt in PDT_0040["options"]:
		kind = opt["option_type"]
		if kind == "Base":
			continue
		key = opt["option_key"]
		if kind == "Choice":
			code = str(opt["choice_code"])
			picked = str(chosen.get(key, defaults[key]))
			rows.append(
				{
					"option_key": key,
					"option_type": kind,
					"option_label": opt["option_label"],
					"choice_code": code,
					"choice_label": opt.get("choice_label", ""),
					"selected": 1 if code == picked else 0,
					"qty": 0,
				}
			)
		else:
			rows.append(
				{
					"option_key": key,
					"option_type": kind,
					"option_label": opt["option_label"],
					"choice_code": "",
					"choice_label": "",
					"selected": 0,
					"qty": chosen.get(key, opt.get("default_qty", 0)),
				}
			)
	return rows


# ------------------------------------------------------------------ the line format


def test_the_most_common_e_stop_reads_part_number_then_one_line_per_option():
	assert quote.description_lines("PDT-0040-1-1-1-2-0", seed_rows()) == [
		"PDT-0040-1-1-1-2-0",
		"E-Stop Mounting: Flush",
		"E-Stop Button Qty: 1",
		"Timer & Button Qty: 1",
		"Pump Contactor Qty: 2",
		"Auxiliary Relay Qty: 0",
	]


def test_every_option_prints_zeros_included_and_the_choice_by_its_label():
	lines = quote.description_lines(
		"PDT-0040-3-2-0-0-3", seed_rows(mounting="3", estop_qty=2, timer_qty=0, contactor_qty=0, relay_qty=3)
	)
	assert lines[1] == "E-Stop Mounting: Pedestal"
	assert "Timer & Button Qty: 0" in lines
	assert "Pump Contactor Qty: 0" in lines
	assert "Auxiliary Relay Qty: 3" in lines
	assert len(lines) == 6  # the part number and five options, nothing else


def test_a_choice_group_prints_once_however_many_choices_it_has():
	lines = quote.description_lines("X", seed_rows(mounting="2"))
	assert [line for line in lines if line.startswith("E-Stop Mounting")] == ["E-Stop Mounting: Surface"]


def test_the_choice_code_stands_in_for_a_missing_label():
	rows = seed_rows()
	for row in rows:
		row["choice_label"] = ""
	assert quote.description_lines("X", rows)[1] == "E-Stop Mounting: 1"


def test_additional_cost_adds_a_line_and_zero_adds_none():
	rows = seed_rows()
	assert quote.description_lines("X", rows, "Current switch", 120)[-1] == "Additional: Current switch"
	assert quote.description_lines("X", rows, "", 50)[-1] == "Additional: see configuration"
	assert not any(line.startswith("Additional") for line in quote.description_lines("X", rows, "Spare", 0))


def test_a_fractional_quantity_is_not_rounded_away():
	rows = [{"option_type": "Quantity", "option_label": "Wire (ft)", "qty": 2.5}]
	assert quote.description_lines("X", rows) == ["X", "Wire (ft): 2.5"]


def test_the_html_is_one_escaped_paragraph_per_line():
	html = quote.description_html(["PDT-0040-1-1-1-2-0", "Timer & Button Qty: 1", "<b>x</b>"])
	assert html == "<p>PDT-0040-1-1-1-2-0</p><p>Timer &amp; Button Qty: 1</p><p>&lt;b&gt;x&lt;/b&gt;</p>"


def test_the_item_description_uses_the_same_format():
	code = _code(APP / "product_configurator" / "erp_integration.py")
	body = code[code.index("def _compose_description") :]
	body = body[: body.index("def ", 10)]
	assert "description_lines (" in body and "description_html (" in body
	assert '" | "' not in body


# ------------------------------------------------------------------ who it is for


@pytest.mark.parametrize(
	"args, expected",
	[
		(("CUST-1", "LEAD-1", "Lead", "LEAD-2"), ("Customer", "CUST-1")),
		((None, None, "Customer", "CUST-2"), ("Customer", "CUST-2")),
		((None, "LEAD-1", "Lead", "LEAD-2"), ("Lead", "LEAD-2")),
		((None, None, "Prospect", "Acme Pools"), ("Prospect", "Acme Pools")),
		((None, "LEAD-1", None, None), ("Lead", "LEAD-1")),
		((None, "LEAD-1", "CRM Deal", "D-1"), ("Lead", "LEAD-1")),
		((None, None, None, None), (None, None)),
	],
)
def test_the_quote_goes_to_the_configurations_customer_then_the_deals_party_then_its_lead(args, expected):
	assert quote.quotation_party(*args) == expected


def test_erpnexts_opportunity_mapping_is_used_only_for_the_deals_own_party():
	assert quote.uses_opportunity_mapping("OPP-1", "Customer", "CUST-1", "Customer", "CUST-1")
	assert quote.uses_opportunity_mapping("OPP-1", "Lead", "LEAD-1", "Lead", "LEAD-1")
	assert not quote.uses_opportunity_mapping("OPP-1", "Customer", "CUST-9", "Lead", "LEAD-1")
	assert not quote.uses_opportunity_mapping("OPP-1", "Customer", "CUST-9", "Customer", "CUST-1")
	assert not quote.uses_opportunity_mapping(None, "Customer", "CUST-1", "Customer", "CUST-1")


# ------------------------------------------------------------------ the Quotation


def test_the_line_keeps_the_configured_price_against_erpnexts_repricing():
	line = quote.quotation_line(
		"PDT-0040-1-1-1-2-0", 1512.979, "<p>d</p>", "PCFG-2026-00001", "Finished Goods - SF"
	)
	assert line["rate"] == 1512.98
	assert line["price_list_rate"] == line["rate"]
	assert line["qty"] == 1 and line["uom"] == "Nos"
	assert line["warehouse"] == "Finished Goods - SF"
	assert line["custom_product_configuration"] == "PCFG-2026-00001"
	assert line["description"] == "<p>d</p>"


def test_a_line_without_a_warehouse_leaves_the_field_to_erpnext():
	assert "warehouse" not in quote.quotation_line("X", 10, "", "PCFG-1")


def test_the_header_quotes_the_party_at_the_configured_price():
	header = quote.quotation_header(
		"Lead", "LEAD-1", "Sapphire Fountains", "OPP-1", "Standard Selling", "2026-11-18"
	)
	assert header == {
		"quotation_to": "Lead",
		"party_name": "LEAD-1",
		"company": "Sapphire Fountains",
		"ignore_pricing_rule": 1,
		"opportunity": None,
		"custom_source_opportunity": "OPP-1",
		"selling_price_list": "Standard Selling",
		"transaction_date": "2026-11-18",
	}
	assert "custom_source_opportunity" not in quote.quotation_header("Customer", "C", "Co")


def test_the_whole_quote_for_the_common_setup():
	"""End to end on pure parts: seed rows -> description -> the line the Quotation gets."""
	lines = quote.description_lines("PDT-0040-1-1-1-2-0", seed_rows())
	line = quote.quotation_line(
		"PDT-0040-1-1-1-2-0", 1512.979, quote.description_html(lines), "PCFG-1", "FG - SF"
	)
	assert line["description"].startswith("<p>PDT-0040-1-1-1-2-0</p><p>E-Stop Mounting: Flush</p>")
	assert line["description"].count("<p>") == 6


# ------------------------------------------------------------------ options as data


def test_selections_pick_a_choice_and_clear_its_siblings():
	rows = seed_rows()
	assert quote.apply_selections(rows, {"mounting": "3", "relay_qty": "2"}) == []
	picked = [row["choice_code"] for row in rows if row["option_key"] == "mounting" and row["selected"]]
	assert picked == ["3"]
	assert next(row for row in rows if row["option_key"] == "relay_qty")["qty"] == 2


def test_unknown_options_and_choices_are_reported_and_change_nothing():
	rows = seed_rows()
	before = json.dumps(rows, sort_keys=True)
	assert quote.apply_selections(rows, {"colour": "red", "mounting": "9", "timer_qty": "lots"}) == [
		"colour",
		"mounting",
		"timer_qty",
	]
	assert json.dumps(rows, sort_keys=True) == before


def test_the_endpoint_applies_selections_to_plain_dicts_it_writes_back():
	code = _code(APP / "product_configurator" / "quoting.py")
	assert (
		"rows = [ { field : row . get ( field ) for field in OPTION_FIELDS } for row in doc . options ]"
		in code
	)
	assert 'doc . set ( "options" , rows )' in code


# ------------------------------------------------------------------ plain words


def test_a_missing_role_reads_as_what_you_cant_do_and_whom_to_ask():
	assert quote.missing_permission_message([("BOM", "create"), ("BOM", "submit")]) == (
		"You can't create bills of materials or submit bills of materials yet, and making this quote "
		"needs both. Ask a System Manager to give you the Manufacturing User role."
	)
	assert quote.missing_permission_message([("Quotation", "create")]) == (
		"You can't create quotations yet, and making this quote needs it. "
		"Ask a System Manager to give you the Sales User role."
	)
	three = quote.missing_permission_message(
		[("Item", "create"), ("Item Price", "create"), ("Supplier", "create")]
	)
	assert three.startswith("You can't create items, set item prices or add suppliers yet")
	assert "needs all of them" in three
	assert "Item Manager, Sales Master Manager and Purchase Master Manager roles" in three
	assert quote.missing_permission_message([]) == ""


def test_no_refusal_speaks_frappe_s_old_words():
	for path in (
		APP / "product_configurator" / "api" / "configurator.py",
		APP / "product_configurator" / "erp_integration.py",
		APP / "product_configurator" / "quoting.py",
	):
		code = _code(path)
		assert "Not permitted ({0} {1})" not in code, path.name
		assert "You need these permissions to generate ERPNext records" not in code, path.name
	assert "Product Engineer role" in (APP / "product_configurator" / "quoting.py").read_text(
		encoding="utf-8"
	)


# ------------------------------------------------------------------ the product-sale rule


@pytest.mark.parametrize(
	"marked, documents, expected",
	[
		(True, [], True),  # a person said so and nothing linked disagrees (the real quote may be in QBO)
		(True, [True], True),
		(True, [True, True], True),
		(True, [True, False], False),  # ticked, but a linked quote carries a fountain: a job
		(True, [False], False),
		(False, [True], False),  # a configured quote alone is never enough
		(False, [True, True], False),
		(False, [], False),
	],
)
def test_a_product_sale_needs_a_persons_tick_and_no_contrary_quote(marked, documents, expected):
	assert product_sale.is_product_sale(marked, documents) is expected


@pytest.mark.parametrize(
	"marked, has_configuration, documents, expected",
	[
		(False, True, [], True),  # a configuration and no quote yet: ask
		(False, False, [True], True),
		(False, True, [True, False], False),  # something else is quoted: don't even ask
		(False, False, [], False),  # nothing product-shaped on the deal
		(True, True, [True], False),  # already ticked: nothing to ask
	],
)
def test_the_configurator_only_suggests(marked, has_configuration, documents, expected):
	assert product_sale.suggests_product_sale(marked, has_configuration, documents) is expected


ESTOP = {"item_code": "PDT-0040-1-1-1-2-0", "source_configuration": "PCFG-2026-00001"}
HAND_MADE_ESTOP = {"item_code": "PDT-0040", "item_name": "PDT-0040 STILLWATER E-STOP SYSTEM"}
FREIGHT = {"item_code": "SRV-105", "item_name": "BUILD - FREIGHT & DELIVERY"}
PLAIN_FREIGHT = {"item_code": "Freight"}
FOUNTAIN = {"item_code": "SF-BASIN-12", "item_name": "Fountain basin, 12 ft"}
PANEL = {"item_code": "PDT-0003", "item_name": "Splash Wizard Industrial"}
BILLING = {"item_code": "PDT-0701", "item_name": "SERVICE - FOUNTAIN MATERIALS & EQUIPMENT"}


def test_a_quote_skips_a_project_by_the_shared_rule():
	"""#1464's product_orders.skips_project, so both PRs answer the same for the same lines."""
	assert product_sale.document_skips_project([ESTOP])
	assert product_sale.document_skips_project([ESTOP, FREIGHT])
	# A hand-made PDT-0040 line and a configured one get the same answer.
	assert product_sale.document_skips_project([HAND_MADE_ESTOP, PLAIN_FREIGHT])
	assert not product_sale.document_skips_project([ESTOP, FOUNTAIN])  # mixed means job
	assert not product_sale.document_skips_project([BILLING])  # a billing family, not a product
	assert not product_sale.document_skips_project([FREIGHT])  # freight alone sells nothing
	assert not product_sale.document_skips_project([])


def test_a_control_panel_quote_keeps_the_project():
	"""Decision pick 1: custom-engineered control panels keep a Project (needs_project)."""
	assert not product_sale.document_skips_project([PANEL])
	assert not product_sale.document_skips_project([ESTOP, PANEL])


class FakeDB:
	"""The three reads ``deal_facts`` makes: ticks, configurations, live linked quote lines."""

	def __init__(self, marked=(), configured=(), lines=(), columns=True, sql_raises=False, native_lines=()):
		self.marked = list(marked)
		self.configured = list(configured)
		self.lines = list(lines)  # (opportunity, quotation, item): linked by custom_source_opportunity
		self.native_lines = list(native_lines)  # linked by ERPNext's own Quotation.opportunity
		self.columns = columns
		self.sql_raises = sql_raises
		self.queries = []

	def has_column(self, doctype, column):
		if doctype.startswith("tab"):
			raise AssertionError("has_column takes a DocType")
		return self.columns

	project_types = ("Design", "Build", "Service", "Events", "Products")

	def exists(self, doctype, name=None):
		assert doctype == "Project Type", doctype
		return name in self.project_types

	def sql(self, query, values=None, as_dict=False):
		self.queries.append(query)
		if self.sql_raises:
			raise RuntimeError("database went away")
		wanted = set(values["names"])
		marker = "i.custom_source_configuration" in query
		own_link = "q.custom_source_opportunity in %(names)s" in query
		rows = []
		for source, lines in ((True, self.lines), (False, self.native_lines)):
			for opportunity, quotation, item in lines:
				if opportunity not in wanted or (source and not own_link):
					continue
				rows.append(
					{
						"opportunity": None if source else opportunity,
						"source_opportunity": opportunity if source else "",
						"quotation": quotation,
						"item_code": item.get("item_code"),
						"item_name": item.get("item_name"),
						"source_configuration": item.get("source_configuration") if marker else "",
					}
				)
		return rows


@pytest.fixture
def fake_frappe(monkeypatch):
	def install(db):
		frappe = types.ModuleType("frappe")
		frappe.db = db

		def get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Opportunity":
				assert filters.get("custom_product_sale") == 1
				return [name for name in db.marked if name in filters["name"][1]]
			if doctype == "Product Configuration":
				return [name for name in db.configured if name in filters["opportunity"][1]]
			raise AssertionError(doctype)

		frappe.get_all = get_all
		monkeypatch.setitem(sys.modules, "frappe", frappe)
		return frappe

	return install


def test_the_reviewed_blocker_a_fountain_deal_quoting_an_estop_add_on_keeps_its_project(fake_frappe):
	"""The manager review's scenario: the fountain's real quote lives in QuickBooks (never linked),
	a rep quotes an E-Stop add-on (or presses Quote by mistake). Nobody ticks Product Sale."""
	fake_frappe(FakeDB(configured=["OPP-1"], lines=[("OPP-1", "QTN-1", ESTOP)]))
	assert product_sale.product_sale_names(["OPP-1"]) == set()
	assert product_sale.is_product_opportunity("OPP-1") is False
	state = product_sale.deal_state("OPP-1")
	assert state["is_product_sale"] is False
	assert state["suggested"] is True  # asked, never assumed


def test_a_ticked_deal_is_a_product_sale_until_a_linked_quote_says_otherwise(fake_frappe):
	db = FakeDB(
		marked=["OPP-1", "OPP-2", "OPP-3"],
		configured=["OPP-1"],
		lines=[
			("OPP-1", "QTN-1", ESTOP),
			("OPP-1", "QTN-1", FREIGHT),
			("OPP-2", "QTN-2", ESTOP),
			("OPP-2", "QTN-3", FOUNTAIN),
		],
	)
	fake_frappe(db)
	# OPP-3: ticked, nothing linked in ERPNext (its quote may be in QuickBooks): the person's word stands.
	assert product_sale.product_sale_names(["OPP-1", "OPP-2", "OPP-3", "OPP-4", None]) == {"OPP-1", "OPP-3"}
	assert len(db.queries) == 1  # plus two get_all calls: three reads whatever the count
	assert "q.docstatus < 2" in db.queries[0]  # a canceled Quotation says nothing about the deal
	conflict = product_sale.deal_state("OPP-2")
	assert conflict == {"marked": True, "is_product_sale": False, "conflict": True, "suggested": False}


def test_a_database_failure_reads_as_a_job(fake_frappe):
	fake_frappe(FakeDB(marked=["OPP-1"], sql_raises=True))
	assert product_sale.product_sale_names(["OPP-1"]) == set()
	assert product_sale.is_product_opportunity("OPP-1") is False
	assert product_sale.deal_state("OPP-1")["is_product_sale"] is False


def test_no_frappe_at_all_reads_as_a_job(monkeypatch):
	monkeypatch.setitem(sys.modules, "frappe", None)  # import frappe raises ImportError
	assert product_sale.is_product_opportunity("OPP-1") is False
	assert product_sale.deal_state("OPP-1")["is_product_sale"] is False
	assert product_sale.is_product_opportunity("") is False


def test_without_the_marker_column_nothing_is_ticked(fake_frappe):
	fake_frappe(FakeDB(marked=["OPP-1"], lines=[("OPP-1", "QTN-1", ESTOP)], columns=False))
	assert product_sale.product_sale_names(["OPP-1"]) == set()


@pytest.mark.parametrize(
	"streams, lines, expected",
	[
		# A control-panel product order keeps a Project, typed Products (decision pick 1).
		(["Products", "Build"], [PANEL], "Products"),
		(["Build"], [PANEL, FREIGHT], "Products"),
		([], [PANEL, ESTOP], "Products"),
		# A fountain beside the panel is a job: the value-stream choice, as before.
		(["Products", "Build", "Design"], [PANEL, FOUNTAIN], "Design"),
		# An E-Stop order needs no project; when it gets one anyway, the streams decide.
		(["Products", "Build"], [ESTOP], "Build"),
		(["Products"], [ESTOP], None),
		# No linked quote (the real one may be in QuickBooks): the streams, unchanged.
		(["Service", "Events"], [], "Service"),
		([], [], None),
	],
)
def test_a_control_panel_order_gets_a_products_project(streams, lines, expected):
	assert product_sale.project_type_for(streams, lines) == expected


def test_the_hand_off_reads_the_deals_quotes_for_the_type(fake_frappe):
	db = FakeDB(lines=[("OPP-1", "QTN-1", PANEL), ("OPP-2", "QTN-2", PANEL), ("OPP-2", "QTN-3", FOUNTAIN)])
	fake_frappe(db)
	assert product_sale.project_type_for_deal("OPP-1", ["Build"]) == "Products"
	assert product_sale.project_type_for_deal("OPP-2", ["Build"]) == "Build"
	db.project_types = ("Build",)  # a site without the Products Project Type: the streams
	assert product_sale.project_type_for_deal("OPP-1", ["Build"]) == "Build"
	db.sql_raises = True  # a failed read: the streams, never an error in the hand-off job
	assert product_sale.project_type_for_deal("OPP-1", ["Design", "Build"]) == "Design"


def test_the_hand_off_job_takes_its_type_from_the_shared_choice():
	api = _code(APP / "crm_enhancements" / "api.py")
	job = api[api.index("def create_project_from_opportunity_background") :]
	assert (
		"project_type_value = product_sale . project_type_for_deal ( opportunity_name , value_streams )"
		in job
	)
	assert "priority_order" not in job  # one ordering, in product_sale.STREAM_PRIORITY
	assert product_sale.STREAM_PRIORITY == ("Design", "Build", "Service", "Events")


class SavingOpp:
	def __init__(self, name, marked, new=False):
		self.name = name
		self._marked = marked
		self._new = new

	def is_new(self):
		return self._new

	def get(self, key):
		return self._marked if key == product_sale.MARKER else None


def test_the_save_reads_its_own_tick_not_the_stored_one(fake_frappe):
	"""A person can tick Product Sale in the same save that marks the deal Closed Won."""
	fake_frappe(FakeDB(marked=[], lines=[("OPP-1", "QTN-1", ESTOP)]))
	assert product_sale.is_product_sale_doc(SavingOpp("OPP-1", 1)) is True
	assert product_sale.is_product_sale_doc(SavingOpp("OPP-1", 0)) is False
	assert product_sale.is_product_sale_doc(SavingOpp(None, 1, new=True)) is False
	fake_frappe(FakeDB(marked=[], lines=[("OPP-1", "QTN-1", ESTOP), ("OPP-1", "QTN-2", FOUNTAIN)]))
	assert product_sale.is_product_sale_doc(SavingOpp("OPP-1", 1)) is False


def test_the_pure_modules_import_no_frappe():
	for path in (
		APP / "crm_enhancements" / "product_sale.py",
		APP / "product_configurator" / "engine" / "quote.py",
	):
		tree_imports = re.findall(r"^(?:import|from)\s+(\S+)", path.read_text(encoding="utf-8"), re.M)
		assert not any(name.startswith("frappe") for name in tree_imports), path.name


def test_the_item_rule_is_the_shared_one():
	"""One item rule for both PRs: product_orders (#1464), never a copy here."""
	code = (APP / "crm_enhancements" / "product_sale.py").read_text(encoding="utf-8")
	assert "from erpnext_enhancements import product_orders" in code
	assert "product_orders.skips_project(lines)" in code
	# The code with every docstring and comment gone: no item codes, freight or panel rules of its own.
	tree = ast.parse(code)
	for node in ast.walk(tree):
		body = getattr(node, "body", None)
		if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
			if isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(
				body[0].value.value, str
			):
				body.pop(0)
	rule = ast.unparse(tree)
	assert "PDT-" not in rule and "freight" not in rule.lower() and "LINE_PANELS" not in rule


# ------------------------------------------------------------------ the deal link
#
# ERPNext v16.54.0 (erpnext/crm/doctype/opportunity/opportunity.py, quotation.py, sales_order.py),
# reduced to the two facts that matter here, so the tests can state what a configurator quote does
# to its deal. A Quotation is linked to an Opportunity when its ``opportunity`` names it or any of
# its items' ``prevdoc_docname`` does (``get_linked_quotations``). Only a linked Quotation is ever
# passed to ``update_opportunity`` (submit, Sales Order, cancel, declare lost), and an ordered linked
# Quotation makes ``validate_status_against_quotations`` refuse every status but "Converted";
# an active one refuses "Lost".


def erpnext_links(quotation, opportunity):
	items = quotation.get("items") or []
	return quotation.get("opportunity") == opportunity or any(
		(row.get("prevdoc_docname") == opportunity) for row in items
	)


def erpnext_allows(new_status, linked_quotation_statuses):
	"""``Opportunity.validate_status_against_quotations``, given the linked quotations' states."""
	ordered = any(s in ("Ordered", "Partially Ordered") for s in linked_quotation_statuses)
	active = any(s not in ("Lost", "Cancelled", "Expired") for s in linked_quotation_statuses)
	quotation_status = "Converted" if ordered else ("Quotation" if active else None)
	if new_status == "Lost" and quotation_status:
		return False
	if quotation_status == "Converted" and new_status != "Converted":
		return False
	return True


class FakeQuotation:
	"""What ERPNext's ``make_quotation`` hands back for a deal with no items of its own: the header
	linked through ``opportunity`` and one empty row linked through ``prevdoc_docname``."""

	def __init__(self, opportunity):
		self.values = {
			"quotation_to": "Customer",
			"party_name": "CUST-1",
			"opportunity": opportunity,
			"enq_no": opportunity,
			"items": [{"prevdoc_doctype": "Opportunity", "prevdoc_docname": opportunity}],
			"taxes": [{"account_head": "Sales Tax"}],
		}
		self.ran = []

	def get(self, key, default=None):
		return self.values.get(key, default)

	def update(self, values):
		self.values.update(values)

	def set(self, key, value):
		self.values[key] = value

	def run_method(self, name):
		self.ran.append(name)


@pytest.fixture
def quoting_module(monkeypatch):
	"""``product_configurator.quoting`` imported against a stub frappe and ERPNext mapping."""
	made = {}
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe.new_doc = lambda doctype: made.setdefault("blank", FakeQuotation(None))
	frappe.flags = types.SimpleNamespace()
	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda value, precision=None: round(float(value or 0), precision or 9)
	utils.nowdate = lambda: "2026-11-18"
	frappe.utils = utils
	mapping = types.ModuleType("erpnext.crm.doctype.opportunity.opportunity")
	mapping.make_quotation = lambda name: made.setdefault("mapped", FakeQuotation(name))
	for module_name, module in (
		("frappe", frappe),
		("frappe.utils", utils),
		("erpnext", types.ModuleType("erpnext")),
		("erpnext.crm", types.ModuleType("erpnext.crm")),
		("erpnext.crm.doctype", types.ModuleType("erpnext.crm.doctype")),
		("erpnext.crm.doctype.opportunity", types.ModuleType("erpnext.crm.doctype.opportunity")),
		("erpnext.crm.doctype.opportunity.opportunity", mapping),
	):
		monkeypatch.setitem(sys.modules, module_name, module)
	for cached in (
		"erpnext_enhancements.product_configurator.quoting",
		"erpnext_enhancements.product_configurator.erp_integration",
	):
		monkeypatch.delitem(sys.modules, cached, raising=False)
	import importlib

	module = importlib.import_module("erpnext_enhancements.product_configurator.quoting")
	yield module, made
	for cached in (
		"erpnext_enhancements.product_configurator.quoting",
		"erpnext_enhancements.product_configurator.erp_integration",
	):
		sys.modules.pop(cached, None)


def _built_quotation(quoting, made, deal="OPP-1"):
	cfg = types.SimpleNamespace(opportunity=deal)
	opp = {"opportunity_from": "Customer", "party_name": "CUST-1"}
	header = quote.quotation_header("Customer", "CUST-1", "Sapphire Fountains", opportunity=deal)
	line = quote.quotation_line("PDT-0040-1-1-1-2-0", 1512.98, "<p>d</p>", "PCFG-1", "Finished Goods - SF")
	built = quoting._new_quotation(cfg, opp, header, line)
	assert built is made["mapped"]  # the deal's own party: ERPNext's mapping, contact and taxes
	return built


def test_the_header_links_the_deal_by_its_own_field_and_clears_erpnexts():
	header = quote.quotation_header("Customer", "CUST-1", "Co", opportunity="OPP-1")
	assert header["opportunity"] is None  # cleared, because ERPNext's mapping sets it
	assert header["custom_source_opportunity"] == "OPP-1"
	assert "custom_source_opportunity" not in quote.quotation_header("Customer", "CUST-1", "Co")


def test_the_built_quotation_is_not_linked_the_way_erpnext_counts_links(quoting_module):
	quoting, made = quoting_module
	built = _built_quotation(quoting, made)
	assert built.get("opportunity") is None
	assert built.get("custom_source_opportunity") == "OPP-1"
	assert [row.get("prevdoc_docname") for row in built.get("items")] == [None]  # the mapping's row is gone
	assert built.get("items")[0]["item_code"] == "PDT-0040-1-1-1-2-0"
	assert not erpnext_links(built.values, "OPP-1")
	assert built.ran == ["set_missing_values", "calculate_taxes_and_totals"]


def test_after_its_sales_order_the_deal_can_still_be_won(quoting_module):
	"""The reviewed blocker: submit the configurator Quotation, make its Sales Order, then move the
	deal to Closed Won. ERPNext freezes a deal whose linked Quotation is ordered; this one isn't."""
	quoting, made = quoting_module
	built = _built_quotation(quoting, made)
	linked = ["Ordered"] if erpnext_links(built.values, "OPP-1") else []
	assert erpnext_allows("Closed Won", linked)
	# The same quote linked ERPNext's way would have frozen the deal for good.
	assert not erpnext_allows("Closed Won", ["Ordered"])


def test_a_lost_product_quote_neither_closes_nor_blocks_the_deal(quoting_module):
	"""Declaring the quote lost runs update_opportunity("Lost") on linked deals only: none here. And
	a person can still mark the deal Lost (ERPNext refuses that while a linked quote is active)."""
	quoting, made = quoting_module
	built = _built_quotation(quoting, made)
	assert not erpnext_links(built.values, "OPP-1")  # so update_opportunity touches nothing
	still_active = ["Open"] if erpnext_links(built.values, "OPP-1") else []
	assert erpnext_allows("Lost", still_active)
	assert not erpnext_allows("Lost", ["Open"])  # what a linked active quote would have done


def test_the_rule_reads_quotes_by_either_link(fake_frappe):
	"""Configurator quotes (custom_source_opportunity) and ERPNext's own Create > Quotation
	(opportunity) both belong to the deal for the product-sale rule; QuickBooks quotes, neither."""
	db = FakeDB(
		marked=["OPP-1"], lines=[("OPP-1", "QTN-1", ESTOP)], native_lines=[("OPP-1", "QTN-2", FOUNTAIN)]
	)
	fake_frappe(db)
	assert product_sale.product_sale_names(["OPP-1"]) == set()  # the native fountain quote makes it a job
	query = db.queries[-1]
	assert "q.opportunity in %(names)s or q.custom_source_opportunity in %(names)s" in query


class QuoteDoc:
	def __init__(self, has_field=True, **values):
		self.values = values
		self.meta = types.SimpleNamespace(get_field=lambda name: object() if has_field else None)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, value):
		self.values[key] = value


def test_a_quote_made_erpnexts_way_also_names_its_deal_in_our_field():
	native = QuoteDoc(opportunity="OPP-1")
	product_sale.mirror_deal_link(native)
	assert native.get("custom_source_opportunity") == "OPP-1"
	configurator = QuoteDoc(opportunity=None, custom_source_opportunity="OPP-2")
	product_sale.mirror_deal_link(configurator)
	assert configurator.get("custom_source_opportunity") == "OPP-2"  # never overwritten
	assert configurator.get("opportunity") is None  # and ERPNext's link never filled in
	unlinked = QuoteDoc()
	product_sale.mirror_deal_link(unlinked)
	assert "custom_source_opportunity" not in unlinked.values
	before_migrate = QuoteDoc(has_field=False, opportunity="OPP-1")
	product_sale.mirror_deal_link(before_migrate)
	assert "custom_source_opportunity" not in before_migrate.values
	broken = QuoteDoc(opportunity="OPP-1")
	broken.meta = None
	product_sale.mirror_deal_link(broken)  # never raises


def _dashboard_frappe(monkeypatch, fields):
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe.get_meta = lambda doctype: types.SimpleNamespace(has_field=lambda name: (doctype, name) in fields)
	monkeypatch.setitem(sys.modules, "frappe", frappe)


def test_the_deals_connections_list_configurator_quotes(monkeypatch):
	"""ERPNext's Opportunity dashboard links Quotations through `opportunity`, empty on a configurator
	quote; frappe allows one field per doctype, so the link moves to custom_source_opportunity, which
	every deal-linked quote carries (mirror_deal_link fills it for Create > Quotation too)."""
	_dashboard_frappe(
		monkeypatch, {("Quotation", "custom_source_opportunity"), ("Product Configuration", "opportunity")}
	)
	erpnext = {
		"fieldname": "opportunity",
		"transactions": [{"items": ["Quotation", "Request for Quotation", "Supplier Quotation"]}],
	}
	data = product_sale.add_dashboard_links(erpnext)
	assert data["non_standard_fieldnames"] == {"Quotation": "custom_source_opportunity"}
	assert data["fieldname"] == "opportunity"  # the RFQ and Supplier Quotation links are untouched
	assert {"label": "Products", "items": ["Product Configuration"]} in data["transactions"]


def test_before_the_field_exists_the_dashboard_is_erpnexts(monkeypatch):
	_dashboard_frappe(monkeypatch, set())
	data = product_sale.add_dashboard_links({"fieldname": "opportunity", "transactions": []})
	assert data == {"fieldname": "opportunity", "transactions": []}


def test_the_opportunity_dashboard_override_adds_them():
	code = _code(APP / "travel_management" / "dashboard.py")
	body = code[code.index("def get_opportunity_dashboard_data") :]
	body = body[: body.index("def ", 10)]
	assert 'return add_dashboard_links ( _add_travel_group ( data or { } , "Opportunity" ) )' in body
	assert "erpnext_enhancements.crm_enhancements.product_sale.mirror_deal_link" in _hooks()


def test_the_stage_guard_is_gone():
	"""The custom link means ERPNext never writes the deal's status from a configurator quote, so the
	guard that undid those writes (and the Label comments) is not needed."""
	assert not (APP / "crm_enhancements" / "opportunity_stage_guard.py").exists()
	hooks = _hooks()
	assert "opportunity_stage_guard" not in hooks
	assert '"on_change": "erpnext_enhancements.task_enhancements.auto_close.on_change",' in hooks


# ------------------------------------------------------------------ wiring


def _hooks():
	return (APP / "hooks.py").read_text(encoding="utf-8")


def test_a_product_sale_skips_every_project_step():
	handoff = _code(APP / "crm_enhancements" / "handoff.py")
	stamp = handoff[handoff.index("def stamp_handoff_gate") :]
	assert "if _is_product_sale_deal ( doc ) :" in stamp[: stamp.index("def ", 10)]
	helper = handoff[handoff.index("def _is_product_sale_deal") :]
	helper = helper[: helper.index("def ", 10)]
	# The deal's own tick as this save holds it (is_product_sale_doc never raises).
	assert "product_sale . is_product_sale_doc ( doc )" in helper
	rule = _code(APP / "crm_enhancements" / "product_sale.py")
	doc_rule = rule[rule.index("def is_product_sale_doc") :]
	doc_rule = doc_rule[: doc_rule.index("def ", 10)]
	assert "try :" in doc_rule and "except Exception :" in doc_rule
	state = handoff[handoff.index("def handoff_state") :]
	assert state[: state.index("def ", 10)].count("** product_keys") == 2

	prompt = _code(APP / "crm_enhancements" / "project_prompt.py")
	body = prompt[prompt.index("def prompt_create_project_on_won") :]
	assert "product_sale . is_product_sale_doc ( doc )" in body[: body.index("def ", 10)]

	api = _code(APP / "crm_enhancements" / "api.py")
	enqueue = api[api.index("def enqueue_project_creation") :]
	enqueue = enqueue[: enqueue.index("def ", 10)]
	# Before the template is demanded: a product sale needs none.
	assert enqueue.index("is_product_opportunity") < enqueue.index("Please select a Project Template.")
	assert '"status" : "product_sale"' in enqueue


def test_create_project_anyway_is_always_honored():
	"""The escape: create_anyway skips the product-sale answer and clears the tick, in the same
	request as the queueing, so a refusal further down (no template, a bad address) keeps the tick."""
	api = _code(APP / "crm_enhancements" / "api.py")
	enqueue = api[api.index("def enqueue_project_creation") :]
	enqueue = enqueue[: enqueue.index("def ", 10)]
	assert "create_anyway = None" in enqueue
	assert "if not anyway and product_sale . is_product_opportunity ( opportunity_name ) :" in enqueue
	clear = enqueue.index("_clear_product_sale ( opportunity_name )")
	assert (
		enqueue.index("Please select a Project Template.") < clear < enqueue.index("progress . mark_queued")
	)
	clearer = api[api.index("def _clear_product_sale") :]
	clearer = clearer[: clearer.index("def ", 10)]
	assert (
		'frappe . db . set_value ( "Opportunity" , opportunity_name , product_sale . MARKER , 0 )' in clearer
	)


def test_the_tick_is_a_persons_with_write_permission():
	handoff = _code(APP / "crm_enhancements" / "handoff.py")
	at = handoff.index("def mark_product_sale")
	assert handoff[max(0, at - 60) : at].rstrip().endswith('@ frappe . whitelist ( methods = [ "POST" ] )')
	mark = handoff[at:]
	mark = mark[: mark.index("def ", 10)]
	assert 'frappe . has_permission ( "Opportunity" , "write" , doc = opportunity )' in mark
	# The gate follows the tick through the one helper the form's hook uses too; the behavior is held
	# by test_handoff_gate (TestProductSaleTick), which calls these functions.
	assert "product_sale_gate_updates ( value , row or { } , is_product )" in mark
	assert "def mark_product_sale ( opportunity , ticked = 1 )" in handoff  # not the module's name
	# The Products value stream follows the person's tick, never a quote.
	assert "if value :" in mark and "_tag_products_stream ( opportunity )" in mark
	quoting = _code(APP / "product_configurator" / "quoting.py")
	assert "_tag_products_stream" not in quoting
	create = quoting[quoting.index("def create_quotation") :]
	create = create[: create.index("def _attach_pricing_summary")]
	# A quote writes nothing on the deal: no tick, no stream, no stage.
	assert 'set_value ( "Opportunity"' not in create and "db_insert" not in create
	assert "mark_product_sale" not in create
	assert '"suggest_product_sale" : suggest' in quoting


def test_the_marker_is_a_visible_field_on_the_hand_off_tab():
	rows = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
	(field,) = [row for row in rows if row["name"] == "Opportunity-custom_product_sale"]
	assert field["dt"] == "Opportunity" and field["fieldname"] == "custom_product_sale"
	assert field["fieldtype"] == "Check" and field["default"] == "0"
	assert field["description"].startswith("Tick when the deal sells only standard products")
	assert not field["read_only"] and not field["hidden"]
	assert field["insert_after"] == "custom_handoff_last_reminded_on"  # the Hand-Off Process tab


def test_the_backlogs_leave_product_sales_out():
	assert "product_sale_names (" in _code(APP / "status_alerts.py")
	assert "product_sale_names (" in _code(APP / "api" / "sales_dashboard.py")
	assert "product_sale_names ( waiting )" in _code(APP / "kpi_dashboards" / "snapshots.py")


def test_the_client_asks_and_keeps_the_escape():
	prompt = (APP / "public" / "js" / "crm_enhancements" / "create_project_prompt.js").read_text(
		encoding="utf-8"
	)
	assert "state.is_product_sale && !opts.create_anyway" in prompt
	assert "create_anyway: opts.create_anyway ? 1 : 0," in prompt
	assert 'result.status === "product_sale"' in prompt
	assert "if (state && state.product_sale_suggested) ask_product_sale(next_step);" in prompt
	tab = (APP / "public" / "js" / "crm_enhancements" / "opportunity_handoff.js").read_text(encoding="utf-8")
	assert "product_sale: !!s.is_product_sale," in tab
	assert "product_suggested: !!s.product_sale_suggested," in tab
	assert 'button("anyway", __("Create Project Anyway"), "default")' in tab
	assert "anyway: create_project_anyway," in tab and "mark_product: mark_product_sale," in tab
	assert "open_create_project_dialog(frm.doc.name, { frm: frm, create_anyway: true })" in tab
	form = (
		APP / "product_configurator" / "doctype" / "product_configuration" / "product_configuration.js"
	).read_text(encoding="utf-8")
	assert "out.suggest_product_sale" in form and "mark_product_sale" in form


def test_the_quote_action_is_on_the_desk_form_and_the_guided_menu():
	actions = (APP / "public" / "js" / "global_enhancements" / "record_actions.js").read_text(
		encoding="utf-8"
	)
	for name in ("can_quote_product", "quote_product_label", "open_quote_product", "quotable_products"):
		assert f"export function {name}(" in actions
	assert 'CONFIGURATOR_API + "start_configuration"' in actions
	assert "frappe.boot.ee_configurable_products" in actions
	menu = (APP / "public" / "js" / "form_kit" / "ui" / "record_tools.js").read_text(encoding="utf-8")
	assert "record_actions.can_quote_product(doctype, values)" in menu
	assert "record_actions.open_quote_product(name)" in menu
	form = (APP / "public" / "js" / "crm_enhancements" / "opportunity.js").read_text(encoding="utf-8")
	# A tab on an old bundle has no such function: the button is skipped, never a TypeError.
	assert 'typeof actions.can_quote_product === "function"' in form
	assert "bootinfo.ee_configurable_products = _configurable_products()" in (APP / "boot.py").read_text(
		encoding="utf-8"
	)


def test_the_endpoints_are_post_only_thin_adapters():
	code = (APP / "product_configurator" / "api" / "configurator.py").read_text(encoding="utf-8")
	for name in ("start_configuration", "create_quotation"):
		at = code.index(f"def {name}(")
		assert code[max(0, at - 60) : at].rstrip().endswith('@frappe.whitelist(methods=["POST"])'), name
		assert f"quoting.{name}(" in code[at:]


def test_quoting_keeps_the_module_rules():
	for path in (
		APP / "product_configurator" / "quoting.py",
		APP / "product_configurator" / "erp_integration.py",
	):
		code = _code(path)
		assert "frappe . db . commit" not in code, path.name
	quoting = _code(APP / "product_configurator" / "quoting.py")
	create = quoting[quoting.index("def create_quotation") :]
	create = create[: create.index("def _attach_pricing_summary")]
	assert create.index("throw_if_product_configurator_disabled ( )") < create.index(
		"erp_integration . generate"
	)
	# The extras run in savepoints and never take the quote down with them.
	assert 'frappe . db . savepoint ( "pc_quote_attach" )' in quoting
	assert 'frappe . db . rollback ( save_point = "pc_quote_attach" )' in quoting
	# A swallowed refusal must not reach the browser as a stray red modal.
	assert "with erp_integration . muted_messages ( ) :" in quoting


def test_the_configured_item_is_a_stock_item_with_a_warehouse_and_its_default_bom():
	code = _code(APP / "product_configurator" / "erp_integration.py")
	item = code[code.index("def _ensure_product_item") :]
	item = item[: item.index("def _make_stockable")]
	assert '"is_stock_item" : 1' in item
	assert '"item_defaults"' in item and '"default_warehouse" : warehouse' in item
	assert "_make_stockable ( item , company , warehouse )" in item
	assert "_point_default_bom ( item_code , bom_name )" in code
	stockable = code[code.index("def _make_stockable") :]
	stockable = stockable[: stockable.index("def _compose_description")]
	assert "item . save ( )" in stockable and 'db_set ( "is_stock_item"' not in stockable


def test_the_doctype_carries_the_new_links_and_a_newer_modified():
	path = APP / "product_configurator" / "doctype" / "product_configuration" / "product_configuration.json"
	meta = json.loads(path.read_text(encoding="utf-8"))
	fields = {field["fieldname"]: field for field in meta["fields"]}
	assert fields["opportunity"]["options"] == "Opportunity"
	assert fields["lead"]["options"] == "Lead"
	assert fields["quotation"]["options"] == "Quotation" and fields["quotation"]["read_only"] == 1
	for name in ("opportunity", "lead", "quotation"):
		assert name in meta["field_order"]
	# The importer skips a DocType file whose `modified` is not newer than the site's row.
	assert meta["modified"] > "2026-07-02 12:00:00.000000"


def test_the_line_link_is_made_on_both_line_tables_and_copied_by_make_sales_order():
	setup = types.ModuleType("setup_under_test")
	source = (APP / "product_configurator" / "setup.py").read_text(encoding="utf-8")
	fields_src = source[source.index("_LINE_FIELD = {") : source.index("def create_configurator_item_fields")]
	exec(fields_src, setup.__dict__)  # data only: two dict literals
	for doctype in ("Quotation Item", "Sales Order Item"):
		(field,) = setup.FIELDS[doctype]
		assert field["fieldname"] == "custom_product_configuration"
		assert field["options"] == "Product Configuration"
		assert not field.get("no_copy")  # Make Sales Order copies same-named fields unless no_copy
	assert quote.quotation_line("X", 1, "", "PCFG-1")["custom_product_configuration"] == "PCFG-1"


# --- the list price is never overwritten (v1.848.2) ---------------------------------------------


@pytest.fixture
def pricing(monkeypatch):
	"""``erp_integration`` on a fake frappe, for ``_upsert_selling_price``.

	``state`` sets what the database holds: the existing Item Price (or None), its rate, and whether
	the note is already on the configuration. ``calls`` records what the code did.
	"""
	state = {"existing": None, "current": 0.0, "note_exists": False}
	calls = {"inserted": [], "saved": [], "messages": [], "comments": []}

	class _Price(dict):
		def __getattr__(self, key):
			return self.get(key)

		def insert(self):
			self["name"] = "ITEM-PRICE-NEW"
			calls["inserted"].append(dict(self))
			return self

		def save(self):
			calls["saved"].append(dict(self))

	def exists(doctype, filters=None):
		if doctype == "Price List":
			return True
		if doctype == "Item Price":
			return state["existing"]
		if doctype == "Comment":
			return "COMMENT-1" if state["note_exists"] else None
		return None

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe.db = types.SimpleNamespace(
		exists=exists,
		get_value=lambda doctype, name, field: state["current"],
	)
	frappe.get_doc = lambda first, name=None: _Price(first) if isinstance(first, dict) else _Price(name=name)
	frappe.msgprint = lambda message, **k: calls["messages"].append(message)
	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda value=0, precision=None: round(float(value or 0), precision) if precision else float(value or 0)
	monkeypatch.setitem(sys.modules, "frappe", frappe)
	monkeypatch.setitem(sys.modules, "frappe.utils", utils)
	monkeypatch.delitem(sys.modules, "erpnext_enhancements.product_configurator.erp_integration", raising=False)
	import importlib

	module = importlib.import_module("erpnext_enhancements.product_configurator.erp_integration")
	cfg = types.SimpleNamespace(
		name="PCFG-2026-00009",
		sell_price=1512.98,
		add_comment=lambda kind, text: calls["comments"].append((kind, text)),
	)
	yield module, state, calls, cfg
	sys.modules.pop("erpnext_enhancements.product_configurator.erp_integration", None)


def test_an_existing_list_price_is_kept_and_the_calculated_figure_noted(pricing):
	module, state, calls, cfg = pricing
	state.update(existing="ITEM-PRICE-1", current=1750.0)
	assert module._upsert_selling_price(cfg, "PDT-0040-1-1-1-2-0") == "ITEM-PRICE-1"
	assert calls["saved"] == [] and calls["inserted"] == []  # never overwritten, never duplicated
	assert len(calls["comments"]) == 1
	kind, note = calls["comments"][0]
	assert kind == "Comment"
	assert "$1,750.00" in note and "$1,512.98" in note and "PDT-0040-1-1-1-2-0" in note
	assert calls["messages"] == [note]  # the person generating sees the same sentence


def test_the_note_is_left_once_however_often_the_configuration_is_generated(pricing):
	module, state, calls, cfg = pricing
	state.update(existing="ITEM-PRICE-1", current=1750.0, note_exists=True)
	module._upsert_selling_price(cfg, "PDT-0040-1-1-1-2-0")
	assert calls["comments"] == []
	assert calls["saved"] == []


def test_an_existing_price_equal_to_the_calculated_one_says_nothing(pricing):
	module, state, calls, cfg = pricing
	state.update(existing="ITEM-PRICE-1", current=1512.98)
	assert module._upsert_selling_price(cfg, "PDT-0040-1-1-1-2-0") == "ITEM-PRICE-1"
	assert calls["comments"] == [] and calls["messages"] == [] and calls["saved"] == []


def test_with_no_price_yet_the_calculated_price_is_written_as_before(pricing):
	module, state, calls, cfg = pricing
	assert module._upsert_selling_price(cfg, "PDT-0040-1-1-1-2-0") == "ITEM-PRICE-NEW"
	(inserted,) = calls["inserted"]
	assert inserted["doctype"] == "Item Price"
	assert inserted["price_list"] == "Standard Selling" and inserted["uom"] == "Nos"
	assert inserted["price_list_rate"] == 1512.98
	assert calls["comments"] == [] and calls["saved"] == []


def test_no_price_save_is_left_in_the_upsert():
	code = _code(APP / "product_configurator" / "erp_integration.py")
	upsert = code[code.index("def _upsert_selling_price") :]
	upsert = upsert[: upsert.index("def kept_price_note")]
	assert "price . save ( )" not in upsert
	assert ". price_list_rate =" not in upsert
