"""The web store sync's decisions about a WooCommerce order (v1.848.0, commerce plan option A).

``web_store/rules.py`` imports nothing from frappe, so these run on plain Python. Each test holds one
rule that would otherwise fail quietly: a webhook accepted with no secret set, an unpaid order
recorded as a sale, a buyer linked to a company's customer by email, a Sales Order that totals a
cent away from what Stripe charged, a PaymentIntent from another order or site taken as this
order's payment.

Run: python -m unittest erpnext_enhancements.tests.test_web_store_rules
"""

import base64
import copy
import hashlib
import hmac
import unittest
from decimal import Decimal

from erpnext_enhancements.web_store import rules

#: The shape WooCommerce's REST API v3 returns for an order, trimmed to what the sync reads. The
#: meta key and the transaction id follow WooCommerce's official Stripe plugin: the PaymentIntent in
#: ``_stripe_intent_id``, the CHARGE id in ``transaction_id``.
ORDER = {
	"id": 4123,
	"number": "4123",
	"status": "processing",
	"currency": "USD",
	"date_created": "2026-12-08T10:15:00",
	"date_paid": "2026-12-08T10:15:30",
	"date_paid_gmt": "2026-12-08T17:15:30",
	"prices_include_tax": False,
	"discount_total": "0.00",
	"shipping_total": "45.00",
	"total_tax": "127.82",
	"total": "2178.06",
	"payment_method": "stripe",
	"payment_method_title": "Credit Card (Stripe)",
	"transaction_id": "ch_3Test0000000000000000001",
	"billing": {
		"first_name": "Pat",
		"last_name": "Rivera",
		"company": "",
		"address_1": "100 Main St",
		"address_2": "",
		"city": "Bountiful",
		"state": "UT",
		"postcode": "84010",
		"country": "US",
		"email": " Pat.Rivera@Example.com ",
		"phone": "801-555-0100",
	},
	"shipping": {
		"first_name": "Pat",
		"last_name": "Rivera",
		"address_1": "100 Main St",
		"city": "Bountiful",
		"state": "UT",
		"postcode": "84010",
		"country": "US",
	},
	"line_items": [
		{
			"name": "Stillwater E-Stop",
			"sku": "PDT-0040-1-1-1-2-0",
			"quantity": 1,
			"total": "2005.24",
			"price": 2005.24,
		}
	],
	"shipping_lines": [{"method_id": "flat_rate", "method_title": "Parcel shipping", "total": "45.00"}],
	"tax_lines": [{"rate_code": "US-UT-TAX-1", "label": "UT Tax", "tax_total": "127.82"}],
	"fee_lines": [],
	"meta_data": [
		{"key": "_stripe_customer_id", "value": "cus_Test"},
		{"key": "_stripe_intent_id", "value": "pi_3Test0000000000000000001"},
	],
}

PI = {
	"id": "pi_3Test0000000000000000001",
	"object": "payment_intent",
	"status": "succeeded",
	"currency": "usd",
	"amount_received": 217806,
	"metadata": {"order_id": "4123", "site_url": "https://www.sapphirefountains.com"},
	"latest_charge": {"id": "ch_3Test0000000000000000001"},
}

STORE = "https://www.sapphirefountains.com"
KNOWN = {"PDT-0040-1-1-1-2-0"}


def order(**changes):
	out = copy.deepcopy(ORDER)
	out.update(changes)
	return out


class Money(unittest.TestCase):
	def test_cents_round_half_up_through_decimal(self):
		self.assertEqual(rules.cents("0.285"), 29)  # round(0.285 * 100) gives 28
		self.assertEqual(rules.cents("2178.06"), 217806)
		self.assertEqual(rules.cents(None), 0)
		self.assertEqual(rules.cents("not money"), 0)

	def test_totals_match_is_to_the_cent(self):
		self.assertTrue(rules.totals_match(2178.06, "2178.06"))
		self.assertFalse(rules.totals_match(2178.05, "2178.06"))

	def test_unit_rate_refuses_a_fraction_of_a_cent(self):
		self.assertEqual(rules.unit_rate({"quantity": 2, "total": "40.00"}), Decimal("20.00"))
		self.assertIsNone(rules.unit_rate({"quantity": 3, "total": "10.00"}))
		self.assertIsNone(rules.unit_rate({"quantity": 0, "total": "10.00"}))


class Signature(unittest.TestCase):
	def test_matches_woocommerce_hmac(self):
		body = b'{"id": 4123}'
		header = base64.b64encode(hmac.new(b"s3cret", body, hashlib.sha256).digest()).decode()
		self.assertTrue(rules.signature_ok("s3cret", body, header))

	def test_refused_without_a_secret_or_header_or_with_a_changed_body(self):
		body = b'{"id": 4123}'
		header = rules.expected_signature("s3cret", body)
		self.assertFalse(rules.signature_ok("", body, header))
		self.assertFalse(rules.signature_ok(None, body, header))
		self.assertFalse(rules.signature_ok("s3cret", body, ""))
		self.assertFalse(rules.signature_ok("s3cret", b'{"id": 4124}', header))
		self.assertFalse(rules.signature_ok("other", body, header))

	def test_ping_is_only_webhook_id_digits(self):
		self.assertTrue(rules.is_ping(b"webhook_id=12"))
		self.assertFalse(rules.is_ping(b"webhook_id=12&x=1"))
		self.assertFalse(rules.is_ping(b'{"id": 1}'))
		self.assertFalse(rules.is_ping(b""))


class ReadingAnOrder(unittest.TestCase):
	def test_payment_intent_from_the_plugin_meta_not_the_charge_id(self):
		self.assertEqual(rules.payment_intent_id(ORDER), "pi_3Test0000000000000000001")
		no_meta = order(meta_data=[])
		self.assertIsNone(rules.payment_intent_id(no_meta))  # transaction_id is a charge (ch_)
		self.assertEqual(rules.payment_intent_id(order(meta_data=[], transaction_id="pi_X")), "pi_X")

	def test_paid_needs_a_paid_date(self):
		self.assertEqual(rules.order_state(ORDER), "paid")
		self.assertEqual(rules.order_state(order(status="completed")), "paid")
		self.assertEqual(
			rules.order_state(order(status="completed", date_paid=None, date_paid_gmt=None)), "waiting"
		)
		self.assertEqual(rules.order_state(order(status="on-hold")), "waiting")
		self.assertEqual(rules.order_state(order(status="refunded")), "refunded")
		self.assertEqual(rules.order_state(order(status="cancelled")), "canceled")
		self.assertEqual(rules.order_state(order(status="failed")), "canceled")

	def test_poll_makes_rows_only_for_orders_worth_one(self):
		self.assertTrue(rules.worth_a_row(ORDER))
		self.assertTrue(rules.worth_a_row(order(status="on-hold")))
		self.assertFalse(rules.worth_a_row(order(status="pending")))
		self.assertFalse(rules.worth_a_row(order(status="failed")))

	def test_fulfillment_from_the_shipping_line(self):
		self.assertEqual(rules.fulfillment_method(ORDER), rules.CARRIER)
		pickup = order(shipping_lines=[{"method_id": "local_pickup", "total": "0.00"}])
		self.assertEqual(rules.fulfillment_method(pickup), rules.PICKUP)
		block_pickup = order(shipping_lines=[{"method_id": "pickup_location", "total": "0.00"}])
		self.assertEqual(rules.fulfillment_method(block_pickup), rules.PICKUP)
		self.assertIsNone(rules.fulfillment_method(order(shipping_lines=[])))

	def test_fulfillment_values_match_product_fulfillment(self):
		from erpnext_enhancements.product_fulfillment import shipping_rules

		self.assertEqual(rules.PICKUP, shipping_rules.PICKUP)
		self.assertEqual(rules.CARRIER, shipping_rules.CARRIER)

	def test_territory_and_state_names(self):
		self.assertEqual(rules.territory_for("UT", "US"), "Utah")
		self.assertIsNone(rules.territory_for("UT", "CA"))
		self.assertEqual(rules.state_name("ON", "CA"), "ON")

	def test_buyer_email_is_trimmed_and_lower_case(self):
		self.assertEqual(rules.buyer(ORDER)["email"], "pat.rivera@example.com")
		self.assertEqual(rules.person_name(rules.buyer(ORDER)), "Pat Rivera")
		self.assertEqual(rules.person_name({"email": "a@b.c"}), "a@b.c")

	def test_summary(self):
		out = rules.summary(ORDER)
		self.assertEqual(out["store_order_number"], "4123")
		self.assertEqual(out["order_total"], 2178.06)
		self.assertEqual(out["fulfillment"], rules.CARRIER)
		self.assertEqual(out["order_date"], "2026-12-08")

	def test_row_name_is_the_store_id(self):
		self.assertEqual(rules.web_order_name("4123"), "WOO-4123")
		with self.assertRaises(ValueError):
			rules.web_order_name("4123; drop")


class ReviewReasons(unittest.TestCase):
	def reasons(self, o, known=KNOWN, shipping=True, tax=True):
		return rules.review_reasons(o, known_items=known, has_shipping_item=shipping, has_tax_account=tax)

	def test_a_clean_order_needs_nobody(self):
		self.assertEqual(self.reasons(ORDER), [])

	def test_each_problem_is_named(self):
		cases = {
			"not USD": order(currency="CAD"),
			"not the Stripe checkout": order(payment_method="cheque", payment_method_title="Check payments"),
			"no Stripe payment reference": order(meta_data=[]),
			"including tax": order(prices_include_tax=True),
			"fee line": order(fee_lines=[{"name": "Handling", "total": "5.00"}]),
			"no products": order(line_items=[]),
			"has no SKU": order(line_items=[{"name": "Mystery", "sku": "", "quantity": 1, "total": "1.00"}]),
			"not an enabled, sellable ERPNext item": order(
				line_items=[{"name": "Old", "sku": "PDT-0016", "quantity": 1, "total": "118.50"}]
			),
			"whole-cent price": order(
				line_items=[{"name": "E", "sku": "PDT-0040-1-1-1-2-0", "quantity": 3, "total": "10.00"}]
			),
		}
		for needle, o in cases.items():
			with self.subTest(needle):
				self.assertTrue(any(needle in r for r in self.reasons(o)), self.reasons(o))

	def test_shipping_and_tax_need_their_settings(self):
		self.assertTrue(any("shipping item" in r for r in self.reasons(ORDER, shipping=False)))
		self.assertTrue(any("tax account" in r for r in self.reasons(ORDER, tax=False)))
		free = order(shipping_total="0.00", total_tax="0.00")
		self.assertEqual(self.reasons(free, shipping=False, tax=False), [])


class CustomerDecision(unittest.TestCase):
	def decide(self, email="pat@example.com", company="", matches=(), staff=False):
		return rules.customer_decision(email=email, company=company, matches=list(matches), staff=staff)

	def test_new_buyer_gets_a_new_customer(self):
		self.assertEqual(self.decide(), ("create", None))

	def test_one_individual_match_is_used(self):
		self.assertEqual(
			self.decide(matches=[{"customer": "Pat Rivera", "customer_type": "Individual"}]),
			("use", "Pat Rivera"),
		)

	def test_a_company_is_never_matched_by_email(self):
		decision, reason = self.decide(company="Acme Pools")
		self.assertEqual(decision, "review")
		self.assertIn("Acme Pools", reason)
		decision, _ = self.decide(matches=[{"customer": "Acme Pools", "customer_type": "Company"}])
		self.assertEqual(decision, "review")

	def test_several_customers_go_to_a_person(self):
		decision, reason = self.decide(
			matches=[
				{"customer": "A", "customer_type": "Individual"},
				{"customer": "B", "customer_type": "Individual"},
			]
		)
		self.assertEqual(decision, "review")
		self.assertIn("2 customers", reason)

	def test_staff_email_and_no_email_go_to_a_person(self):
		self.assertEqual(self.decide(staff=True)[0], "review")
		self.assertEqual(self.decide(email="")[0], "review")


class WhatToBuild(unittest.TestCase):
	def test_lines_at_the_paid_price_then_shipping(self):
		lines = rules.sales_order_lines(ORDER, "SRV-105")
		self.assertEqual(
			[(row["item_code"], row["qty"], row["rate"]) for row in lines],
			[("PDT-0040-1-1-1-2-0", 1.0, 2005.24), ("SRV-105", 1.0, 45.0)],
		)
		self.assertEqual(lines[1]["web_line"], "Parcel shipping")

	def test_no_shipping_line_for_free_pickup(self):
		pickup = order(shipping_total="0.00", shipping_lines=[{"method_id": "local_pickup", "total": "0.00"}])
		self.assertEqual(len(rules.sales_order_lines(pickup, "SRV-105")), 1)

	def test_one_actual_tax_row(self):
		row = rules.tax_row(ORDER, "25010 - Sales Tax Agency Payable - SF")
		self.assertEqual(row["charge_type"], "Actual")
		self.assertEqual(row["tax_amount"], 127.82)
		self.assertIn("UT Tax", row["description"])
		self.assertIsNone(rules.tax_row(order(total_tax="0.00"), "X"))

	def test_lines_and_tax_add_up_to_the_order_total(self):
		lines = rules.sales_order_lines(ORDER, "SRV-105")
		total = sum(Decimal(str(r["rate"])) * Decimal(str(r["qty"])) for r in lines)
		total += Decimal(str(rules.tax_row(ORDER, "X")["tax_amount"]))
		self.assertTrue(rules.totals_match(total, ORDER["total"]))


class PaymentProblems(unittest.TestCase):
	def test_the_orders_own_payment_passes(self):
		self.assertEqual(rules.payment_problems(PI, ORDER, STORE), [])

	def test_a_bare_host_and_www_are_one_site(self):
		pi = dict(PI, metadata={"order_id": "4123", "site_url": "https://sapphirefountains.com/"})
		self.assertEqual(rules.payment_problems(pi, ORDER, STORE), [])

	def test_each_mismatch_is_named(self):
		cases = {
			"not succeeded": dict(PI, status="requires_payment_method"),
			"not in USD": dict(PI, currency="eur"),
			"Stripe received": dict(PI, amount_received=217805),
			"belongs to order 999": dict(PI, metadata={"order_id": "999"}),
			"another website": dict(
				PI, metadata={"order_id": "4123", "site_url": "https://elsewhere.example"}
			),
		}
		for needle, pi in cases.items():
			with self.subTest(needle):
				problems = rules.payment_problems(pi, ORDER, STORE)
				self.assertTrue(any(needle in p for p in problems), problems)


if __name__ == "__main__":
	unittest.main()
