# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Named Account Targets — build an outreach list from the account book.

Filter the accounts by business size, industry, territory, customer type, account
status and value stream, and export the result. The point is a list somebody can
actually work from: a name, how big it is, what it has been worth, who owns it, how
to reach them, and when it was last touched.

## Largest first (v1.906.0)

Sales asked to work the larger accounts first, so the default order is **Business
Size** (Large, Medium, Small, then not yet sized), and within a size the most billed
first. "Oldest activity first", the original order, is still one filter away: it puts
the accounts nobody has spoken to in two years at the top, which is the list worth
having when the job is reviving dormant accounts.

Business Size is the field the account size tiers work added (v1.905.0, see
crm_enhancements/README.md "Business Size"). It replaces the event-planner "scale"
taxonomy this report used to wait for: a size of the whole organization, from public
figures, on every kind of account. Accounts are sized over time, so a size filter
matches only the accounts sized so far, and the message says how many that is.

**Prospects only** narrows to accounts still being won: Account Status Prospect or
Lead, or the Prospect box (`custom_prospect`, which the inactivity reminders read).
This report lists Accounts (Customers) only; Leads are not in it.

## The money columns

* **Billed**: net total of submitted Sales Invoices, credit notes included. Drafts do
  not count, so 2026 invoices waiting for the QuickBooks cutover appear once posted.
* **Won**: amount of Closed Won Opportunities.
* **Open Pipeline**: amount of Opportunities still open, On Hold included (every
  status except Closed Won, Lost, Closed and Converted).

Opportunities count when they are on the account itself (`opportunity_from =
Customer`), which is 857 of 868 on 2026-12-11.

**Owner** is the Account Manager, or, when none is set (all but 13 accounts on
2026-12-11), the owner of the account's newest Opportunity that has one. The column
says which.

## Data quality caveat, stated in the report itself

Most accounts have no industry and no value stream, so a list filtered on either
misses most of the book, and the message at the top of the report says so with live
numbers rather than leaving the user to discover it. Work `Account Data Quality` first.
"""

import frappe
from frappe import _

#: Scalar filters, mapped to their column. A closed set — these interpolate into
#: SQL, so the allowlist is the control.
FILTERABLE = {
	"industry": "c.industry",
	"territory": "c.territory",
	"customer_type": "c.customer_type",
	"customer_group": "c.customer_group",
	"custom_account_status": "c.custom_account_status",
}

#: The Business Size filter's choices and the condition each one adds. Closed, like
#: FILTERABLE: the client sends a label, never SQL. The tiers are the field's options
#: (fixtures/custom_field.json, Customer-custom_business_size).
SIZE_CHOICES = {
	"Large": "c.custom_business_size = 'Large'",
	"Medium": "c.custom_business_size = 'Medium'",
	"Small": "c.custom_business_size = 'Small'",
	"Large or Medium": "c.custom_business_size IN ('Large', 'Medium')",
	"Not sized": "COALESCE(c.custom_business_size, '') = ''",
}

#: Account Status values that mean "still being won", for Prospects only.
PROSPECT_STATUSES = ("Prospect", "Lead")

#: Opportunity statuses that are no longer pipeline. Everything else is open, On Hold included.
CLOSED_DEAL_STATUSES = ("Closed Won", "Lost", "Closed", "Converted")

SIZE_RANK = (
	"CASE c.custom_business_size WHEN 'Large' THEN 1 WHEN 'Medium' THEN 2 WHEN 'Small' THEN 3 ELSE 4 END"
)

#: The orders the Sort filter offers, keyed by its label. Closed set.
ORDERS = {
	"Largest first": f"{SIZE_RANK}, billed DESC, won DESC, c.name ASC",
	"Oldest activity first": (
		"c.custom_last_activity_date IS NOT NULL, c.custom_last_activity_date ASC, c.name ASC"
	),
}
DEFAULT_ORDER = "Largest first"

#: The columns the Business Size fields add, read only once the fields exist (v1.905.0).
SIZE_SELECT = """
			c.custom_business_size AS business_size,
			c.custom_business_size_basis AS size_basis,
			c.custom_business_size_assessed_on AS size_assessed_on,"""
NO_SIZE_SELECT = """
			NULL AS business_size,
			NULL AS size_basis,
			NULL AS size_assessed_on,"""


def execute(filters=None):
	filters = frappe._dict(filters or {})
	has_size = _has_size_fields()
	data = get_data(filters, has_size)
	return get_columns(), data, _message(filters, data, has_size), None


def get_columns():
	return [
		# The report face (form kit P3.3, public/js/report_face/): the account by the name people know
		# it by, linked; value streams as pillar chips; the phone as (801) 555-0100.
		{"label": _("Account"), "fieldname": "name", "fieldtype": "Link", "options": "Customer", "width": 230,
		 "sf_face": "party", "sf_label": "customer_name"},
		{"label": _("Size"), "fieldname": "business_size", "fieldtype": "Data", "width": 80},
		{"label": _("Industry"), "fieldname": "industry", "fieldtype": "Link", "options": "Industry Type", "width": 170},
		{"label": _("Territory"), "fieldname": "territory", "fieldtype": "Link", "options": "Territory", "width": 140},
		{"label": _("Type"), "fieldname": "customer_type", "fieldtype": "Data", "width": 110},
		{"label": _("Status"), "fieldname": "custom_account_status", "fieldtype": "Data", "width": 100},
		{"label": _("Owner"), "fieldname": "owner_user", "fieldtype": "Link", "options": "User", "width": 160},
		{"label": _("Owner From"), "fieldname": "owner_source", "fieldtype": "Data", "width": 110},
		{"label": _("Billed"), "fieldname": "billed", "fieldtype": "Currency", "width": 120},
		{"label": _("Won"), "fieldname": "won", "fieldtype": "Currency", "width": 120},
		{"label": _("Open Pipeline"), "fieldname": "open_pipeline", "fieldtype": "Currency", "width": 120},
		{"label": _("Projects"), "fieldname": "projects", "fieldtype": "Int", "width": 80},
		{"label": _("Last Activity"), "fieldname": "last_activity", "fieldtype": "Date", "width": 110},
		{"label": _("Contacts"), "fieldname": "contacts", "fieldtype": "Int", "width": 80},
		{"label": _("Phone"), "fieldname": "phone", "fieldtype": "Data", "width": 130, "sf_face": "phone"},
		{"label": _("Email"), "fieldname": "email", "fieldtype": "Data", "width": 200},
		{"label": _("Website"), "fieldname": "website", "fieldtype": "Data", "width": 180},
		{"label": _("Value Streams"), "fieldname": "value_streams", "fieldtype": "Data", "width": 160, "sf_face": "pillar"},
		{"label": _("Size Basis"), "fieldname": "size_basis", "fieldtype": "Data", "width": 260},
		{"label": _("Size Assessed On"), "fieldname": "size_assessed_on", "fieldtype": "Date", "width": 110},
	]


def get_data(filters, has_size=True):
	conditions = ["c.disabled = 0"]
	values = {"closed_deals": CLOSED_DEAL_STATUSES, "prospect_statuses": PROSPECT_STATUSES}

	for key, column in FILTERABLE.items():
		if filters.get(key):
			conditions.append(f"{column} = %({key})s")
			values[key] = filters.get(key)

	size_condition = SIZE_CHOICES.get(filters.get("business_size") or "")
	if size_condition and has_size:
		conditions.append(size_condition)

	if filters.get("prospects_only"):
		conditions.append("(c.custom_account_status IN %(prospect_statuses)s OR c.custom_prospect = 1)")

	if filters.get("value_stream"):
		# SINGULAR child table, PLURAL master — see crm_enhancements/README.md.
		conditions.append(
			"EXISTS (SELECT 1 FROM `tabValue Stream` vs "
			"WHERE vs.parent = c.name AND vs.parenttype = 'Customer' "
			"  AND vs.value_stream = %(value_stream)s)"
		)
		values["value_stream"] = filters.value_stream

	if filters.get("no_recent_activity_days"):
		conditions.append(
			"(c.custom_last_activity_date IS NULL "
			" OR c.custom_last_activity_date < DATE_SUB(CURDATE(), INTERVAL %(stale_days)s DAY))"
		)
		values["stale_days"] = int(filters.no_recent_activity_days)

	order = ORDERS.get(filters.get("sort_by") or "", ORDERS[DEFAULT_ORDER])
	if not has_size:
		order = order.replace(SIZE_RANK + ", ", "")

	rows = frappe.db.sql(
		f"""
		SELECT
			c.name,
			c.customer_name,{SIZE_SELECT if has_size else NO_SIZE_SELECT}
			c.industry,
			c.territory,
			c.customer_type,
			c.custom_account_status,
			c.account_manager,
			(SELECT o.opportunity_owner FROM `tabOpportunity` o
			  WHERE o.opportunity_from = 'Customer' AND o.party_name = c.name
			    AND COALESCE(o.opportunity_owner, '') <> ''
			  ORDER BY o.creation DESC LIMIT 1) AS deal_owner,
			COALESCE(si.billed, 0) AS billed,
			COALESCE(opp.won, 0) AS won,
			COALESCE(opp.open_pipeline, 0) AS open_pipeline,
			c.custom_accounts_phone_number AS phone,
			c.custom_accounts_email_address AS email,
			c.website,
			c.custom_last_activity_date AS last_activity,
			(SELECT GROUP_CONCAT(vs.value_stream ORDER BY vs.idx SEPARATOR ', ')
			   FROM `tabValue Stream` vs
			  WHERE vs.parent = c.name AND vs.parenttype = 'Customer') AS value_streams,
			(SELECT COUNT(*) FROM `tabProject` p WHERE p.customer = c.name) AS projects,
			(SELECT COUNT(DISTINCT dl.parent) FROM `tabDynamic Link` dl
			  WHERE dl.parenttype = 'Contact' AND dl.link_doctype = 'Customer'
			    AND dl.link_name = c.name) AS contacts
		FROM `tabCustomer` c
		LEFT JOIN (
			SELECT customer, SUM(base_net_total) AS billed
			  FROM `tabSales Invoice`
			 WHERE docstatus = 1
			 GROUP BY customer
		) si ON si.customer = c.name
		LEFT JOIN (
			SELECT party_name,
			       SUM(CASE WHEN status = 'Closed Won' THEN opportunity_amount ELSE 0 END) AS won,
			       SUM(CASE WHEN status NOT IN %(closed_deals)s THEN opportunity_amount ELSE 0 END)
			         AS open_pipeline
			  FROM `tabOpportunity`
			 WHERE opportunity_from = 'Customer'
			 GROUP BY party_name
		) opp ON opp.party_name = c.name
		WHERE {" AND ".join(conditions)}
		ORDER BY {order}
		LIMIT 2000
		""",
		values,
		as_dict=True,
	)
	for row in rows:
		_set_owner(row)
	return rows


def _set_owner(row):
	"""The Account Manager when set, else the newest deal's owner; and which one it is."""
	if row.get("account_manager"):
		row["owner_user"], row["owner_source"] = row["account_manager"], _("Account Manager")
	elif row.get("deal_owner"):
		row["owner_user"], row["owner_source"] = row["deal_owner"], _("Latest deal")
	else:
		row["owner_user"], row["owner_source"] = None, None


def _has_size_fields():
	"""False only in the window where v1.905.0's fields are declared but not yet migrated."""
	try:
		return bool(frappe.db.has_column("Customer", "custom_business_size"))
	except Exception:
		return False


def _message(filters, data, has_size=True):
	order = filters.get("sort_by") if filters.get("sort_by") in ORDERS else DEFAULT_ORDER
	if order == "Oldest activity first":
		lead = _("Oldest activity first — the top of this list is who nobody has spoken to.")
	else:
		lead = _("Largest first: Large, Medium, Small, then accounts not yet sized; the most billed first "
		         "within each.")
	notes = [_("{0} accounts. {1} Use Menu → Export for a working copy.").format(len(data), lead)]

	if not has_size:
		notes.append(_("Business Size is not on this site yet, so the size filter and order are off."))
	elif filters.get("business_size") in SIZE_CHOICES:
		sized = frappe.db.count("Customer", {"custom_business_size": ["is", "set"], "disabled": 0})
		total = frappe.db.count("Customer", {"disabled": 0})
		notes.append(
			_("<b>{0} of {1} accounts have a Business Size so far.</b> Accounts are sized from public figures "
			  "over time; one with no size is not small, it has not been checked or no figure was found.").format(
				sized, total
			)
		)

	if filters.get("industry"):
		missing = frappe.db.count("Customer", {"industry": ["in", ["", None]], "disabled": 0})
		if missing:
			notes.append(
				_("<b>Filtering by industry misses {0} accounts</b> that have no industry set at all. "
				  "Work the Account Data Quality report before trusting this as a complete list.").format(missing)
			)
	if filters.get("value_stream"):
		notes.append(_("Most accounts carry no value stream — same caveat."))

	return "<br><br>".join(notes)
