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
	"total_tax": "119.97",
	"total": "2039.47",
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
			"total": "1874.50",
			"price": 1874.5,
		}
	],
	"shipping_lines": [{"method_id": "flat_rate", "method_title": "Parcel shipping", "total": "45.00"}],
	"tax_lines": [{"rate_code": "US-UT-TAX-1", "label": "UT Tax", "tax_total": "119.97"}],
	"fee_lines": [],
	"refunds": [],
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
	"amount_received": 203947,
	"metadata": {"order_id": "4123", "site_url": "https://www.sapphirefountains.com"},
	"latest_charge": {
		"id": "ch_3Test0000000000000000001",
		"amount_refunded": 0,
		"refunded": False,
		"disputed": False,
	},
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
		self.assertEqual(rules.cents("2039.47"), 203947)
		self.assertEqual(rules.cents(None), 0)
		self.assertEqual(rules.cents("not money"), 0)

	def test_totals_match_is_to_the_cent(self):
		self.assertTrue(rules.totals_match(2039.47, "2039.47"))
		self.assertFalse(rules.totals_match(2039.46, "2039.47"))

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

	def test_only_a_well_formed_payment_intent_id_counts(self):
		for bad in (
			"pi_",
			"pi_abc def",
			"pi_abc/../x",
			"pi_abc;drop",
			"PI_abc",
			"seti_abc",
			"pi_abc\n",
			"\npi_abc",
		):
			with self.subTest(bad):
				o = order(meta_data=[{"key": "_stripe_intent_id", "value": bad}], transaction_id="ch_1")
				self.assertIsNone(rules.payment_intent_id(o))

	def test_a_trailing_newline_is_not_an_id(self):
		# re.match with $ accepts "pi_X\n"; the id check is a full match.
		self.assertFalse(rules.is_payment_intent_id("pi_abc\n"))
		self.assertTrue(rules.is_payment_intent_id("pi_abc"))
		problems = rules.payment_problems(dict(PI, id="pi_abc\n"), ORDER, STORE, "pi_abc\n")
		self.assertTrue(any("PaymentIntent the order names" in p for p in problems), problems)

	def test_paid_needs_a_paid_date(self):
		self.assertEqual(rules.order_state(ORDER), "paid")
		self.assertEqual(rules.order_state(order(status="completed")), "paid")
		self.assertEqual(
			rules.order_state(order(status="completed", date_paid=None, date_paid_gmt=None)), "unpaid"
		)
		self.assertEqual(rules.order_state(order(status="refunded")), "refunded")

	def test_store_side_unpaid_states_are_unpaid_not_final(self):
		# A declined card leaves the order "failed", and WooCommerce reuses that same order when the
		# buyer tries again: it must stay re-queueable, never be dropped.
		for status in ("pending", "on-hold", "failed", "cancelled", "checkout-draft"):
			with self.subTest(status):
				self.assertEqual(
					rules.order_state(order(status=status, date_paid=None, date_paid_gmt=None)), "unpaid"
				)
		self.assertNotIn(rules.NOT_PAID, (rules.DONE, rules.IGNORED))
		self.assertIn(rules.NOT_PAID, rules.REQUEUE_ON_CHANGE)
		self.assertNotIn(rules.NOT_PAID, rules.RETRYABLE)  # the sweep leaves it to the store's next change

	def test_a_paid_order_canceled_or_held_in_the_store_goes_to_a_person(self):
		# The shop cancels (or trashes, or holds) a paid order without refunding it: the money is still
		# in Stripe. WooCommerce keeps date_paid, so the paid date wins over the status.
		for status in ("cancelled", "trash", "on-hold", "pending", "failed", "checkout-draft"):
			with self.subTest(status):
				self.assertEqual(rules.order_state(order(status=status)), "unknown_paid")

	def test_an_unknown_status_with_a_paid_date_goes_to_a_person(self):
		self.assertEqual(rules.order_state(order(status="wc-shipped-by-plugin")), "unknown_paid")
		self.assertEqual(
			rules.order_state(order(status="wc-shipped-by-plugin", date_paid=None, date_paid_gmt=None)),
			"unpaid",
		)

	def test_refunds_on_the_order_are_named(self):
		self.assertEqual(rules.refund_reasons(ORDER), [])
		reasons = rules.refund_reasons(order(refunds=[{"id": 9, "total": "-45.00"}]))
		self.assertTrue(reasons and "$45.00 refunded" in reasons[0])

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
		self.assertEqual(out["order_total"], 2039.47)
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

	def test_a_matching_email_is_never_used_by_itself(self):
		# Nikolas, 2026-11-30: every checkout is a guest checkout, so the email is typed, not verified.
		decision, reason = self.decide(matches=[{"customer": "Pat Rivera", "customer_type": "Individual"}])
		self.assertEqual(decision, "review")
		self.assertIn("Pat Rivera", reason)
		self.assertIn("does not verify", reason)

	def test_no_decision_ever_links_automatically(self):
		cases = [
			{},
			{"matches": [{"customer": "A", "customer_type": "Individual"}]},
			{"matches": [{"customer": "A", "customer_type": "Company"}]},
			{"company": "Acme Pools"},
			{"staff": True},
		]
		for case in cases:
			with self.subTest(case):
				self.assertIn(self.decide(**case)[0], ("create", "review"))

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
			[("PDT-0040-1-1-1-2-0", 1.0, 1874.5), ("SRV-105", 1.0, 45.0)],
		)
		self.assertEqual(lines[1]["web_line"], "Parcel shipping")

	def test_no_shipping_line_for_free_pickup(self):
		pickup = order(shipping_total="0.00", shipping_lines=[{"method_id": "local_pickup", "total": "0.00"}])
		self.assertEqual(len(rules.sales_order_lines(pickup, "SRV-105")), 1)

	def test_one_actual_tax_row(self):
		row = rules.tax_row(ORDER, "25010 - Sales Tax Agency Payable - SF")
		self.assertEqual(row["charge_type"], "Actual")
		self.assertEqual(row["tax_amount"], 119.97)
		self.assertIn("UT Tax", row["description"])
		self.assertIsNone(rules.tax_row(order(total_tax="0.00"), "X"))

	def test_lines_and_tax_add_up_to_the_order_total(self):
		lines = rules.sales_order_lines(ORDER, "SRV-105")
		total = sum(Decimal(str(r["rate"])) * Decimal(str(r["qty"])) for r in lines)
		total += Decimal(str(rules.tax_row(ORDER, "X")["tax_amount"]))
		self.assertTrue(rules.totals_match(total, ORDER["total"]))


PI_ID = PI["id"]


class PaymentProblems(unittest.TestCase):
	def problems(self, pi, pi_id=PI_ID):
		return rules.payment_problems(pi, ORDER, STORE, pi_id)

	def test_the_orders_own_payment_passes(self):
		self.assertEqual(self.problems(PI), [])

	def test_a_bare_host_and_www_are_one_site(self):
		pi = dict(PI, metadata={"order_id": "4123", "site_url": "https://sapphirefountains.com/"})
		self.assertEqual(self.problems(pi), [])

	def test_each_mismatch_is_named(self):
		charge = PI["latest_charge"]
		cases = {
			"not succeeded": dict(PI, status="requires_payment_method"),
			"not in USD": dict(PI, currency="eur"),
			"Stripe received": dict(PI, amount_received=203946),
			"belongs to order 999": dict(PI, metadata={"order_id": "999", "site_url": STORE}),
			"not made on this website": dict(
				PI, metadata={"order_id": "4123", "site_url": "https://elsewhere.example"}
			),
			"already refunded": dict(PI, latest_charge=dict(charge, amount_refunded=4500)),
			"disputed": dict(PI, latest_charge=dict(charge, disputed=True)),
			"could not be checked": dict(PI, latest_charge="ch_3Test0000000000000000001"),
		}
		for needle, pi in cases.items():
			with self.subTest(needle):
				problems = self.problems(pi)
				self.assertTrue(any(needle in p for p in problems), problems)

	def test_the_binding_is_required_not_only_checked_when_present(self):
		# A PaymentIntent from the Stripe Dashboard, a Payment Link or ERPNext's own Pay pages has no
		# order_id or site_url. Pointing an order's _stripe_intent_id at one must not pass.
		bare = dict(PI, metadata={})
		problems = self.problems(bare)
		self.assertTrue(any("names no website order" in p for p in problems), problems)
		self.assertTrue(any("not made on this website" in p for p in problems), problems)
		no_site = dict(PI, metadata={"order_id": "4123"})
		self.assertTrue(any("not made on this website" in p for p in self.problems(no_site)))

	def test_stripe_must_answer_with_the_named_payment_intent(self):
		self.assertTrue(self.problems(dict(PI, object="charge")))
		self.assertTrue(self.problems(PI, pi_id="pi_other"))
		self.assertTrue(self.problems(dict(PI, id="pi_bad id"), pi_id="pi_bad id"))


class ReuseProblems(unittest.TestCase):
	def reuse(self, own=None, web_orders=(), payments=(), entries=()):
		return rules.reuse_problems(
			PI_ID,
			own_stripe_payment=own,
			other_web_orders=list(web_orders),
			stripe_payments=list(payments),
			payment_entries=list(entries),
		)

	def test_unused_payment_intent_passes(self):
		self.assertEqual(self.reuse(), [])

	def test_already_on_another_web_order(self):
		self.assertIn("WOO-4000", self.reuse(web_orders=["WOO-4000"])[0])

	def test_another_stripe_payment_or_its_entry_is_refused(self):
		row = {"name": "STR-PAY-1", "sales_invoice": "SINV-9", "payment_entry": "ACC-PAY-9"}
		problems = self.reuse(payments=[row], entries=["ACC-PAY-9"])
		self.assertEqual(len(problems), 2)
		unlinked = {"name": "STR-PAY-2", "sales_invoice": None, "payment_entry": None}
		self.assertEqual(len(self.reuse(payments=[unlinked])), 1)
		self.assertEqual(len(self.reuse(entries=["ACC-PAY-7"])), 1)

	def test_this_orders_own_row_and_entry_are_allowed(self):
		row = {"name": "STR-PAY-1", "sales_invoice": "SINV-1", "payment_entry": "ACC-PAY-1"}
		self.assertEqual(self.reuse(own="STR-PAY-1", payments=[row], entries=["ACC-PAY-1"]), [])
		self.assertEqual(len(self.reuse(own="STR-PAY-1", payments=[row], entries=["ACC-PAY-2"])), 1)


if __name__ == "__main__":
	unittest.main()
