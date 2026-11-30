# Web Store

Paid orders on the website (`www.sapphirefountains.com`, WooCommerce) become ERPNext's record of the
sale. This is option A of [the website commerce plan](../../docs/website-commerce/plan.md): the
website takes the order and the card, ERPNext keeps the customer, the order, the invoice and the
money. Nikolas made the plan's decisions on 2026-11-30 (TASK-2026-02996); this module is part 1 of
the sync (TASK-2026-03304).

**Part 1 only reads from the website.** It never creates, prices or changes a product or an order
there. Price and stock pushes, marking an order shipped with its tracking number, and refunds are
part 2 (TASK-2026-03305).

## What happens to an order

1. **The row.** WooCommerce posts each created or updated order to
   `api.woocommerce_webhook`. The signature is checked, a **Web Order** row named `WOO-<order id>` is
   inserted and committed, and only then is processing queued (`webhook.py`, `orders.ingest`).
   The hourly poll (`tasks.poll_orders`) makes the same row for any paid order a webhook missed, and
   the 10-minute sweep (`tasks.redrive`) re-queues any row a deploy's queue flush left behind.
2. **Processing** (`orders.process`, a background job, as Administrator, one run per order at a
   time):
   - reads the order fresh from the store's REST API;
   - stops for a person when something is off (`rules.review_reasons`): not USD, not paid through
     the Stripe checkout, a SKU that is not a sellable ERPNext item, a fee line, a price that is not
     a whole cent per unit, shipping or tax with no item or account to record it on;
   - checks the Stripe PaymentIntent is this order's payment: succeeded, in USD, for the order's
     total, naming this order and this website (`rules.payment_problems`), before anything is
     created;
   - matches or creates the Customer (`rules.customer_decision`, plan D6). A person's email on one
     Individual customer is used; a new buyer gets a new Individual customer in their state's
     Territory, with a Contact and the order's addresses. A buyer who typed a company name, an email
     on a company customer or on several, and a staff email all go to a person;
   - submits a **Sales Order** at the price the buyer paid (`price_list_rate` equal to the rate,
     pricing rules off), carrying `po_no` "Web order <n>", the fulfillment method, one Actual tax
     row and `custom_web_order`. If it would not total what Stripe charged, to the cent, it is not
     submitted;
   - makes its **Sales Invoice** at once (the E-Stop rule of 2026-11-18: invoiced at order);
   - writes a **Stripe Payment** row (channel Web Store) for the PaymentIntent, linked to the
     invoice, submits the invoice, and posts the Payment Entry into Stripe Clearing through
     `stripe_payments.core.reconcile.finalize_payment`.

Submitting the Sales Order runs the product fulfillment hooks as for any product order: a configured
E-Stop ships from tested shelf stock or gets its Work Order (`product_fulfillment/`).

## What it is careful about

- **The Stripe Payment row exists before the invoice is submitted.** Submitting an invoice runs
  autopay, which would charge an enrolled buyer's saved card again unless an active Stripe Payment
  covers the invoice. The row is also what the shared payment guard reads, so no Pay link can charge
  a web order twice.
- **The payout stays balanced.** Every web charge lands in Sapphire's one Stripe balance. Its
  Payment Entry goes into Stripe Clearing keyed on the PaymentIntent, so the payout Journal Entry
  that empties Clearing balances. Stripe's own `payment_intent.succeeded` event, which the Stripe
  module ignored for website charges until this row existed, now reaches the same entry and posts
  nothing twice.
- **Running an order twice records it once.** A filelock serializes the runs; each step looks for
  what it would make before making it; the Sales Order link is unique.
- **The webhook body is not trusted for what was bought**, signed or not: processing reads the
  order from the store. No webhook secret configured means every delivery is refused.
- **Web Store Settings is never written by code.** It is a Single; the sync keeps its state on the
  Web Order rows (see `settings.py`).
- **Secrets stay out of logs.** The REST key and secret travel as HTTP Basic, never in a query
  string, and client errors are raised `from None` with the status and WooCommerce's message only.

## Files

| File | What it does |
|---|---|
| `rules.py` | Every decision about an order, no frappe import: money in cents, the signature, paid or not, the PaymentIntent, review reasons, the customer decision, the Sales Order lines and tax row, the payment check |
| `client.py` | WooCommerce REST client on `requests`, GET only: one order, orders modified since a moment, a connection check |
| `webhook.py` | Verify, record, enqueue |
| `orders.py` | The row (`ingest`) and the processing steps |
| `tasks.py` | The hourly poll and the 10-minute sweep |
| `api.py` | The webhook endpoint (guest, POST) and the Web Order form's buttons: Retry, Use a Customer, Create New Customer, Ignore; the settings page's Test Connection |
| `setup.py` | `Sales Order.custom_web_order`, made on every migrate |
| `settings.py` | Reads Web Store Settings |
| `doctype/web_order/` | One order from the website and how far ERPNext has got with it |
| `doctype/web_store_settings/` | The key, the webhook secret, and what an order is recorded with |

## Setting it up

The settings page says it step by step. In short: a WordPress user `erpnext-sync` with the Shop
Manager role and a **Read** REST key; two WooCommerce webhooks (Order created, Order updated) to
`/api/method/erpnext_enhancements.web_store.api.woocommerce_webhook` with one shared secret; the
shipping item and the sales tax account; Test Connection; then tick Take Orders From the Website.
Nikolas creates the key and pastes it in himself; it never goes through a chat.

Before the store opens to buyers (plan section 8, phase 4): the customer portal (TASK-2026-03306),
the Stripe plugin on the website (TASK-2026-03308), the store settings (TASK-2026-03309), the CPA's
written answer on tax (TASK-2026-03311) and a tested unit on the shelf (TASK-2026-03310).

## Tests

- `tests/test_web_store_rules.py`: the rules, on plain Python.
- `tests/test_web_store_wiring.py`: the schema, the hooks, the webhook, `ingest`, the order of the
  processing steps and the Sales Order build, on a frappe stub.
