"""Bench-free tests for what a new Project copies from its Opportunity, and the Lead warning.

The operations manager's answers in the Opportunity field review (2026-10-13):

* Primary Address is the job site and is copied onto the Project; a Billing Address is kept beside
  it (ERPNext's own ``customer_address``, relabeled) and copied too;
* Materials Budget, Time Budget, Time & Materials and Notes Relating to Budget are copied when the
  Project is created;
* a deal still on a Lead is warned about at Closed Won, because its Project would take the Lead as
  its customer.

Checked: the copy rule (``crm_enhancements/project_copy.py``); that the one way of making a
Project calls it; that its INVENTORY gives every Opportunity field a verdict, that every field it
says is copied has a home on Project, and that it agrees with the copy functions; the Billing
Address placement on both forms; and the Lead flag in ``handoff_state`` and the Closed Won prompt.

Run: python -m unittest erpnext_enhancements.tests.test_opportunity_project_copy -v
"""

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from erpnext_enhancements.crm_enhancements import project_copy

APP = REPO_ROOT / "erpnext_enhancements"
CUSTOM_FIELDS = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
SETTERS = json.loads((APP / "fixtures" / "property_setter.json").read_text(encoding="utf-8"))
ERPNEXT_OPPORTUNITY = json.loads(
    (APP / "tests" / "fixtures" / "form_kit" / "erpnext_v16_opportunity.json").read_text(encoding="utf-8")
)["doctypes"]["Opportunity"]


def custom_fieldnames(doctype):
    return {row["fieldname"] for row in CUSTOM_FIELDS if row["dt"] == doctype}


def setter(name):
    return next((row for row in SETTERS if row["name"] == name), None)


def field_order(doctype):
    return json.loads(setter(f"{doctype}-main-field_order")["value"])


class FakeProject(dict):
    def set(self, key, value):
        self[key] = value


class TestTheCopy(unittest.TestCase):
    def test_copies_what_the_opportunity_has(self):
        opp = {
            "primary_address": "SITE-1",
            "customer_address": "BILL-1",
            "custom_materials_budget": 1200.0,
            "custom_time_budget_in_hours": "40",
            "custom_time__materials": 1,
            "custom_notes_relating_to_budget": "<p>Deposit 50%</p>",
        }
        project = FakeProject()
        copied = project_copy.copy_site_and_budget(opp, project)
        self.assertEqual(project["primary_address"], "SITE-1")
        self.assertEqual(project["custom_billing_address"], "BILL-1")
        self.assertEqual(project["custom_materials_budget"], 1200.0)
        self.assertEqual(project["custom_time__materials"], 1)
        self.assertEqual(len(copied), 6)

    def test_never_overwrites_and_never_copies_a_blank(self):
        project = FakeProject(primary_address="FROM-TEMPLATE", custom_materials_budget=500)
        project_copy.copy_site_and_budget(
            {"primary_address": "SITE-1", "customer_address": "", "custom_materials_budget": 0, "custom_time__materials": 0},
            project,
        )
        self.assertEqual(project, {"primary_address": "FROM-TEMPLATE", "custom_materials_budget": 500})

    def test_every_field_exists_on_both_doctypes(self):
        opportunity = custom_fieldnames("Opportunity") | {f["fieldname"] for f in ERPNEXT_OPPORTUNITY["fields"]}
        # primary_address is created by setup/custom_fields.create_unified_tabs on both doctypes.
        opportunity.add("primary_address")
        project = custom_fieldnames("Project") | {"primary_address"}
        setup = (APP / "setup" / "custom_fields.py").read_text(encoding="utf-8")
        self.assertIn('"primary_address"', setup)
        for source, target in project_copy.SITE_AND_BUDGET.items():
            with self.subTest(source=source):
                self.assertIn(source, opportunity)
                self.assertIn(target, project)


class TestTheOneCreationPath(unittest.TestCase):
    def test_the_background_creator_calls_the_shared_mapping(self):
        source = (APP / "crm_enhancements" / "api.py").read_text(encoding="utf-8")
        body = source[source.index("def create_project_from_opportunity_background") :]
        self.assertIn("project_copy.copy_opportunity(opp, project)", body)
        # The old inline mapping is gone, so the two cannot drift again.
        self.assertNotIn("direct_mappings", body)
        self.assertNotIn("child_table_mappings", body)

    def test_the_dead_desk_override_is_gone(self):
        # ERPNext has never had Opportunity.make_project (checked at v15.0.0, v16.0.0, v16.50.0 and
        # v16.61.0); the override imported it, so it could only raise.
        self.assertFalse((APP / "opportunity_enhancements.py").exists())
        hooks = (APP / "hooks.py").read_text(encoding="utf-8")
        self.assertNotIn('"erpnext_enhancements.opportunity_enhancements.make_project"', hooks)


LAYOUT = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Fold", "Heading"}
# Created in code rather than fixtures: setup/custom_fields.py (primary_address), sync_contact.py
# (primary_contact and its three mirrors) and opportunity_probability.py.
CODE_FIELDS = {
    "primary_address",
    "primary_contact",
    "primary_contact_email",
    "primary_contact_phone",
    "primary_contact_job_title",
}
# ERPNext 16.61 added lost_on; the form_kit fixture was dumped at 16.50.
NEWER_ERPNEXT = {"lost_on"}
ERPNEXT_PROJECT = json.loads(
    (APP / "tests" / "fixtures" / "form_kit" / "erpnext_v16_project.json").read_text(encoding="utf-8")
)["doctypes"]["Project"]


def opportunity_fields():
    erpnext = {f["fieldname"] for f in ERPNEXT_OPPORTUNITY["fields"] if f.get("fieldtype") not in LAYOUT}
    custom = {r["fieldname"] for r in CUSTOM_FIELDS if r["dt"] == "Opportunity" and r.get("fieldtype") not in LAYOUT}
    return erpnext | custom | CODE_FIELDS | {"custom_probability_by_hand"} | NEWER_ERPNEXT


def project_fields():
    return {f["fieldname"] for f in ERPNEXT_PROJECT["fields"]} | custom_fieldnames("Project") | CODE_FIELDS


class TestTheInventory(unittest.TestCase):
    def test_every_opportunity_field_has_a_verdict(self):
        self.assertEqual(sorted(opportunity_fields() - set(project_copy.INVENTORY)), [])

    def test_it_names_no_field_the_opportunity_lacks(self):
        self.assertEqual(sorted(set(project_copy.INVENTORY) - opportunity_fields()), [])

    def test_the_code_fields_are_still_created_in_code(self):
        sources = {
            "primary_address": (APP / "setup" / "custom_fields.py"),
            "primary_contact_job_title": (APP / "sync_contact.py"),
            "custom_probability_by_hand": (APP / "crm_enhancements" / "opportunity_probability.py"),
        }
        for fieldname, path in sources.items():
            with self.subTest(fieldname=fieldname):
                self.assertIn(f'"{fieldname}"', path.read_text(encoding="utf-8"))

    def test_every_verdict_is_known_and_explained(self):
        known = {
            project_copy.COPIED,
            project_copy.DERIVED,
            project_copy.TIMELINE,
            project_copy.LEFT_OUT,
            project_copy.NO_HOME,
        }
        for fieldname, (verdict, detail) in {**project_copy.INVENTORY, **project_copy.RELATED}.items():
            with self.subTest(fieldname=fieldname):
                self.assertIn(verdict, known)
                self.assertTrue(detail.strip())

    def test_every_copied_field_has_a_home_on_project(self):
        project = project_fields()
        for fieldname, (verdict, detail) in project_copy.INVENTORY.items():
            if verdict == project_copy.COPIED:
                with self.subTest(fieldname=fieldname):
                    self.assertIn(detail.split(" ")[0], project)

    def test_it_agrees_with_the_copy_functions(self):
        mapped = {}
        mapped.update(project_copy.DIRECT)
        mapped.update(project_copy.FILL)
        mapped.update(project_copy.CHILD_TABLES)
        for target, source in project_copy.FALLBACK.items():
            mapped[source] = target
        said = {
            fieldname: detail.split(" ")[0]
            for fieldname, (verdict, detail) in project_copy.INVENTORY.items()
            if verdict == project_copy.COPIED
        }
        self.assertEqual(said, mapped)

    def test_the_notes_table_goes_to_the_timeline(self):
        self.assertEqual(project_copy.INVENTORY["notes"][0], project_copy.TIMELINE)
        self.assertEqual(project_copy.RELATED["Comments"][0], project_copy.TIMELINE)

    def test_emails_are_not_linked(self):
        self.assertEqual(project_copy.RELATED["Emails"][0], project_copy.LEFT_OUT)


class FakeRow(dict):
    pass


class FakeFullProject(FakeProject):
    def append(self, table, values):
        row = FakeRow(values)
        self.setdefault(table, []).append(row)
        return row


class TestCopyOpportunity(unittest.TestCase):
    def opp(self, **values):
        base = {"party_name": "CUST-1", "company": "Co", "opportunity_amount": 5000}
        base.update(values)
        return base

    def test_direct_fields_are_written(self):
        project = FakeFullProject()
        project_copy.copy_opportunity(self.opp(custom_event_date_time="2027-03-01 18:00:00"), project)
        self.assertEqual(project["customer"], "CUST-1")
        self.assertEqual(project["company"], "Co")
        self.assertEqual(project["custom_project_dollar_amount"], 5000)
        self.assertEqual(project["custom_event_date_time"], "2027-03-01 18:00:00")

    def test_a_blank_is_never_copied(self):
        project = FakeFullProject(customer="KEEP")
        project_copy.copy_opportunity({"party_name": "", "opportunity_amount": 0, "custom_budget_rank": None}, project)
        self.assertEqual(project["customer"], "KEEP")
        self.assertNotIn("custom_project_dollar_amount", project)
        self.assertNotIn("custom_budget_rank", project)

    def test_fill_fields_never_overwrite(self):
        project = FakeFullProject(notes="<p>From the template</p>", custom_scope_rank="1")
        project_copy.copy_opportunity(
            self.opp(custom_description="<p>Old description</p>", custom_scope_rank="3", custom_budget_rank="2"),
            project,
        )
        self.assertEqual(project["notes"], "<p>From the template</p>")
        self.assertEqual(project["custom_scope_rank"], "1")
        self.assertEqual(project["custom_budget_rank"], "2")

    def test_the_description_lands_in_notes_when_blank(self):
        project = FakeFullProject()
        project_copy.copy_opportunity(self.opp(custom_description="<p>Old description</p>"), project)
        self.assertEqual(project["notes"], "<p>Old description</p>")

    def test_contact_person_fills_a_blank_primary_contact(self):
        project = FakeFullProject()
        project_copy.copy_opportunity(self.opp(contact_person="CONT-1"), project)
        self.assertEqual(project["primary_contact"], "CONT-1")

    def test_primary_contact_wins_over_contact_person(self):
        project = FakeFullProject()
        project_copy.copy_opportunity(self.opp(primary_contact="CONT-A", contact_person="CONT-B"), project)
        self.assertEqual(project["primary_contact"], "CONT-A")

    def test_child_rows_are_copied_without_their_identity(self):
        row = {
            "name": "abc123",
            "parent": "CRM-OPP-1",
            "parenttype": "Opportunity",
            "parentfield": "custom_value_stream",
            "idx": 1,
            "owner": "someone@example.com",
            "creation": "2026-01-01 00:00:00",
            "modified": "2026-01-01 00:00:00",
            "modified_by": "someone@example.com",
            "docstatus": 0,
            "doctype": "Value Stream Row",
            "value_stream": "Build",
        }
        project = FakeFullProject()
        copied = project_copy.copy_opportunity(self.opp(custom_value_stream=[row]), project)
        self.assertEqual(project["custom_value_stream"], [{"value_stream": "Build"}])
        self.assertIn("custom_value_stream", copied)

    def test_every_table_is_reset_even_when_the_opportunity_has_none(self):
        project = FakeFullProject(custom_build_deliverables=[{"item": "from template"}])
        project_copy.copy_opportunity(self.opp(), project)
        self.assertEqual(project["custom_build_deliverables"], [])


class TestBillingAddressOnTheForms(unittest.TestCase):
    def test_the_opportunity_shows_customer_address_as_billing_address_beside_the_site(self):
        self.assertEqual(setter("Opportunity-customer_address-label")["value"], "Billing Address")
        self.assertEqual(setter("Opportunity-customer_address-hidden")["value"], "0")
        order = field_order("Opportunity")
        self.assertEqual(order[order.index("primary_address") + 1], "customer_address")

    def test_the_project_has_a_billing_address_beside_its_site(self):
        (row,) = [r for r in CUSTOM_FIELDS if r["name"] == "Project-custom_billing_address"]
        self.assertEqual((row["fieldtype"], row["options"], row["hidden"]), ("Link", "Address", 0))
        order = field_order("Project")
        self.assertEqual(order[order.index("primary_address") + 1], "custom_billing_address")

    def test_the_help_and_description_agree(self):
        help_file = json.loads((APP / "form_kit" / "help_text" / "opportunity.json").read_text(encoding="utf-8"))
        hint = help_file["fields"]["customer_address"]["hint"]
        self.assertEqual(setter("Opportunity-customer_address-description")["value"], hint)
        for fieldname in ("primary_address", "custom_materials_budget", "custom_time_budget_in_hours"):
            with self.subTest(fieldname=fieldname):
                self.assertIn("copied onto the Project", help_file["fields"][fieldname]["help"])


class TestTheLeadWarning(unittest.TestCase):
    def test_handoff_state_reports_on_lead_on_both_branches(self):
        source = (APP / "crm_enhancements" / "handoff.py").read_text(encoding="utf-8")
        body = source[source.index("def handoff_state") :]
        body = body[: body.index("\ndef ", 10)]
        self.assertIn('"opportunity_from") == "Lead"', body)
        # The early return (no gate fields) reports it too. v1.827.0 added the product-sale keys
        # beside it (**product_keys), so the keys are checked within that return.
        early = body[body.index("if not _has_gate_fields():") : body.index("row = frappe.db.get_value(")]
        for key in (
            '"available": False',
            '"is_historical": historical',
            '"on_lead": on_lead',
            "**product_keys",
        ):
            with self.subTest(key=key):
                self.assertIn(key, early)
        self.assertIn('"on_lead": on_lead,', body)

    def test_the_closed_won_prompt_warns_above_its_question(self):
        source = (APP / "public" / "js" / "crm_enhancements" / "create_project_prompt.js").read_text(encoding="utf-8")
        self.assertIn("state && state.on_lead", source)
        self.assertIn("This deal is still on a Lead.", source)
        self.assertIn("const message = lead_warning + body;", source)


if __name__ == "__main__":
    unittest.main()
