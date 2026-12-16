# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The pure rules behind campaign audiences, the list check and campaign tracking (v1.932.0).

No frappe import, so every rule here is tested without a bench. ``audiences.py``, ``mx.py``,
``recipients.py`` and ``tracking.py`` do the reading and writing.

* **Recipes.** A Campaign Audience is a set of ticks and choices; ``account_conditions`` and
  ``lead_conditions`` turn them into SQL conditions with bound parameters. The SQL text comes only
  from the constants below, never from a field.
* **Screening.** ``screen`` takes every address a recipe found and leaves out, in this order, staff,
  blocked domains, supplier contacts, disabled contacts, anyone who refused campaigns, then what the
  list check finds: a broken address, a domain with no mail server, and (when the audience says so)
  a role address such as ``accounts@``. One reason per address, the first that applies.
* **Links.** ``tag_links`` adds UTM tags to the links in a campaign's content. It reads the HTML
  with ``HTMLParser`` and rebuilds only the ``<a>`` tags it changes, from their parsed attributes,
  every value escaped: a regex over stored HTML can be talked into splitting an attribute.
* **Opens.** The pixel's signature, under its own purpose so no other signature passes for it.
"""

import datetime
import hashlib
import hmac
import html
import re
from html.parser import HTMLParser

# --- recipes --------------------------------------------------------------------------------------

#: Customer.customer_type, relabelled Account Type (Property Setter).
ACCOUNT_TYPES = ("Commercial", "Residential", "Partnership")
#: Customer.custom_business_size; "Any" includes Accounts never assessed.
SIZE_CHOICES = {
	"Any": None,
	"Small or larger": ("Small", "Medium", "Large"),
	"Medium or larger": ("Medium", "Large"),
	"Large": ("Large",),
}
ANY_ACCOUNT = "Any Account"
ACTIVE_CONTRACT = "Active maintenance contract"
FINISHED_PROJECT = "Finished Project"
CONTRACT_OR_PROJECT = "Active contract or finished Project"
OPEN_OPPORTUNITY = "Open Opportunity"
RELATIONSHIPS = (ANY_ACCOUNT, ACTIVE_CONTRACT, FINISHED_PROJECT, CONTRACT_OR_PROJECT, OPEN_OPPORTUNITY)
OPEN_LEADS = "Open Leads"
ALL_LEADS = "All Leads but Do Not Contact"
LEAD_SCOPES = (OPEN_LEADS, ALL_LEADS)

FINISHED_PROJECT_STATUSES = ("Completed", "Invoiced", "Paid")
# Sapphire's own closing statuses, plus ERPNext's, which its Quotation flow and Close button can still
# write onto a deal (none on prod on 2026-12-15).
CLOSED_OPPORTUNITY_STATUSES = ("Lost", "Closed Won", "Converted", "Closed")
CLOSED_LEAD_STATUSES = ("Converted", "Lost Quotation", "Do Not Contact")
NEVER_LEAD_STATUSES = ("Do Not Contact",)

_CONTRACT = (
	"exists (select 1 from `tabSapphire Maintenance Contract` m "
	"where m.customer = c.name and m.status = 'Active')"
)
_PROJECT = (
	"exists (select 1 from `tabProject` p where p.customer = c.name "
	"and p.status in %(finished_statuses)s{since})"
)
_PROJECT_SINCE = " and coalesce(p.actual_end_date, p.expected_end_date) >= %(finished_since)s"
_OPPORTUNITY = (
	"exists (select 1 from `tabOpportunity` o where o.opportunity_from = 'Customer' "
	"and o.party_name = c.name and o.status not in %(closed_opportunities)s)"
)


def _ticked(recipe, field, default=1):
	value = recipe.get(field)
	return bool(int(default if value is None or value == "" else value))


def chosen_types(recipe):
	"""The ticked account types, in order."""
	return tuple(t for t in ACCOUNT_TYPES if _ticked(recipe, t.lower()))


#: The most years "Project finished within" may ask for: past any Project on record, and far short of
#: the year 1, below which ``datetime.date`` raises.
MAX_FINISHED_YEARS = 100


def _whole_years(value):
	"""``value`` as a whole number of years, or None when it is not one."""
	try:
		return int(value or 0)
	except (TypeError, ValueError):
		return None


def finished_since(years, today):
	"""The first day a Project must have ended on to count, ``years`` back from ``today``; None for any time.

	Never raises: a value past ``MAX_FINISHED_YEARS`` (refused on save, by ``recipe_problems``) counts
	as that many years, rather than reaching ``datetime.date`` as a year before 1."""
	years = _whole_years(years) or 0
	if years <= 0:
		return None
	years = min(years, MAX_FINISHED_YEARS)
	return datetime.date(today.year - years, today.month, min(today.day, 28))


def account_conditions(recipe, today, size_column=True):
	"""``(conditions, params)`` choosing Accounts (alias ``c``), or ``None`` when no Account can match.

	Every Account type ticked means no type condition at all, so an Account with no type is in."""
	if not _ticked(recipe, "include_accounts"):
		return None
	types = chosen_types(recipe)
	if not types:
		return None
	conditions = ["c.disabled = 0"]
	params = {}
	if len(types) < len(ACCOUNT_TYPES):
		conditions.append("c.customer_type in %(account_types)s")
		params["account_types"] = types
	sizes = SIZE_CHOICES.get(recipe.get("business_size") or "Any")
	if sizes:
		if not size_column:
			return None
		conditions.append("c.custom_business_size in %(sizes)s")
		params["sizes"] = sizes
	relationship = recipe.get("relationship") or ANY_ACCOUNT
	since = finished_since(recipe.get("finished_within_years"), today)
	project = _PROJECT.format(since=_PROJECT_SINCE if since else "")
	if relationship in (FINISHED_PROJECT, CONTRACT_OR_PROJECT):
		params["finished_statuses"] = FINISHED_PROJECT_STATUSES
		if since:
			params["finished_since"] = since
	if relationship == ACTIVE_CONTRACT:
		conditions.append(_CONTRACT)
	elif relationship == FINISHED_PROJECT:
		conditions.append(project)
	elif relationship == CONTRACT_OR_PROJECT:
		conditions.append(f"({_CONTRACT} or {project})")
	elif relationship == OPEN_OPPORTUNITY:
		conditions.append(_OPPORTUNITY)
		params["closed_opportunities"] = CLOSED_OPPORTUNITY_STATUSES
	elif relationship != ANY_ACCOUNT:
		return None
	return conditions, params


def lead_conditions(recipe, type_column=True):
	"""``(conditions, params)`` choosing Leads (alias ``l``), or ``None`` when Leads are left out."""
	if not _ticked(recipe, "include_leads", default=0):
		return None
	types = chosen_types(recipe)
	if not types:
		return None
	scope = recipe.get("lead_scope") or OPEN_LEADS
	closed = CLOSED_LEAD_STATUSES if scope == OPEN_LEADS else NEVER_LEAD_STATUSES
	conditions = ["coalesce(l.status, '') not in %(closed_leads)s"]
	params = {"closed_leads": closed}
	if len(types) < len(ACCOUNT_TYPES):
		if not type_column:
			return None
		conditions.append("l.custom_account_type in %(account_types)s")
		params["account_types"] = types
	return conditions, params


def recipe_problems(recipe):
	"""Why the recipe can never find anyone; empty when it can."""
	problems = []
	if not chosen_types(recipe):
		problems.append("Tick at least one account type.")
	if not _ticked(recipe, "include_accounts") and not _ticked(recipe, "include_leads", default=0):
		problems.append("Include Accounts, Leads or both.")
	if (recipe.get("relationship") or ANY_ACCOUNT) not in RELATIONSHIPS:
		problems.append("Pick a relationship from the list.")
	if (recipe.get("business_size") or "Any") not in SIZE_CHOICES:
		problems.append("Pick a business size from the list.")
	if (recipe.get("lead_scope") or OPEN_LEADS) not in LEAD_SCOPES:
		problems.append("Pick which Leads from the list.")
	years = _whole_years(recipe.get("finished_within_years"))
	if years is None or not 0 <= years <= MAX_FINISHED_YEARS:
		problems.append(
			f"Project finished within must be a whole number of years from 0 (any time) to {MAX_FINISHED_YEARS}."
		)
	return problems


# --- the list check -------------------------------------------------------------------------------

#: Mailboxes that belong to a function rather than a person. Mail to them reaches whoever reads the
#: shared box (often accounts payable), which is where marketing gets marked as spam.
ROLE_LOCAL_PARTS = frozenset(
	{
		"accounting",
		"accounts",
		"accountspayable",
		"admin",
		"administrator",
		"ap",
		"ar",
		"billing",
		"careers",
		"contact",
		"donotreply",
		"do-not-reply",
		"hello",
		"help",
		"hr",
		"info",
		"invoice",
		"invoices",
		"jobs",
		"mail",
		"mailer-daemon",
		"marketing",
		"no-reply",
		"noreply",
		"office",
		"orders",
		"payables",
		"postmaster",
		"purchasing",
		"receivables",
		"sales",
		"service",
		"support",
		"team",
		"webmaster",
	}
)

_LOCAL = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

STAFF = "staff address"
BLOCKED = "blocked domain"
SUPPLIER = "supplier contact"
DISABLED = "disabled contact"
REFUSED = "refused campaigns"
FAILED = "an earlier campaign email failed"
INVALID = "broken address"
NO_MAIL = "no mail server"
ROLE = "role address"
#: The order reasons are tried in; an address is counted under the first that applies.
REASONS = (STAFF, BLOCKED, SUPPLIER, DISABLED, REFUSED, FAILED, INVALID, NO_MAIL, ROLE)


def normalize(email):
	return str(email or "").strip().lower()


def domain_of(email):
	email = normalize(email)
	return email.rsplit("@", 1)[1] if "@" in email else ""


def syntax_ok(email):
	"""A deliverable-looking address: one ``@``, a plain local part, a domain of valid labels with a dot."""
	email = normalize(email)
	if email.count("@") != 1 or len(email) > 254:
		return False
	local, domain = email.split("@")
	if not local or len(local) > 64 or not _LOCAL.match(local):
		return False
	labels = domain.split(".")
	if len(labels) < 2 or not labels[-1].isalpha() or len(labels[-1]) < 2:
		return False
	return all(_LABEL.match(label) for label in labels)


def is_role(email):
	local = normalize(email).split("@", 1)[0]
	return local.split("+", 1)[0] in ROLE_LOCAL_PARTS


def domain_in(domain, domains):
	"""``domain`` is one of ``domains`` or a subdomain of one."""
	domain = normalize(domain)
	return bool(domain) and any(domain == d or domain.endswith("." + d) for d in domains or ())


def screen(
	addresses,
	*,
	staff=(),
	internal_domains=(),
	blocked_domains=(),
	supplier=(),
	disabled=(),
	refused=(),
	failed=(),
	mail=None,
	leave_out_roles=True,
):
	"""``(keep, left_out)``: the addresses that stay, sorted, and ``{reason: [address]}`` for the rest.

	``mail`` is ``{domain: True | False | None}`` from ``mx.has_mail``; ``None`` means not checked,
	and an address whose domain was not checked stays in. ``failed`` are addresses a campaign email
	already failed to (``recipients.failed``): mail servers judge a sender by how often it writes to
	addresses that do not take mail."""
	mail = mail or {}
	staff = {normalize(a) for a in staff}
	supplier = {normalize(a) for a in supplier}
	disabled = {normalize(a) for a in disabled}
	refused = {normalize(a) for a in refused}
	failed = {normalize(a) for a in failed}
	keep = []
	left_out = {reason: [] for reason in REASONS}
	for address in sorted({normalize(a) for a in addresses} - {""}):
		domain = domain_of(address)
		if address in staff or domain_in(domain, internal_domains):
			reason = STAFF
		elif domain_in(domain, blocked_domains):
			reason = BLOCKED
		elif address in supplier:
			reason = SUPPLIER
		elif address in disabled:
			reason = DISABLED
		elif address in refused:
			reason = REFUSED
		elif address in failed:
			reason = FAILED
		elif not syntax_ok(address):
			reason = INVALID
		elif mail.get(domain) is False:
			reason = NO_MAIL
		elif leave_out_roles and is_role(address):
			reason = ROLE
		else:
			keep.append(address)
			continue
		left_out[reason].append(address)
	return keep, left_out


def summary(keep, left_out, not_checked=0):
	"""One line per count, for the audience form."""
	lines = [f"{len(keep)} will receive it."]
	for reason in REASONS:
		if left_out.get(reason):
			lines.append(f"{len(left_out[reason])} left out: {reason}.")
	if not_checked:
		lines.append(f"{not_checked} domains could not be checked for a mail server this time; they stay in.")
	return lines


# --- links ----------------------------------------------------------------------------------------

UTM_SOURCE = "newsletter"
UTM_MEDIUM = "email"
_SLUG = re.compile(r"[^a-z0-9]+")
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.S)


def slug(text):
	return _SLUG.sub("-", str(text or "").lower()).strip("-")[:60].strip("-")


def campaign_slug(campaign, subject, name=""):
	"""The ``utm_campaign`` value: the Newsletter's Campaign when set, else its subject without merge
	fields, else its name. Lower case ``a-z0-9-``, as the Tracked Link code writes them."""
	return slug(campaign) or slug(_JINJA.sub(" ", str(subject or ""))) or slug(name) or "email-campaign"


class _Anchors(HTMLParser):
	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.found = []

	def _record(self, tag, attrs, closed):
		if tag == "a":
			self.found.append((self.getpos(), self.get_starttag_text(), attrs, closed))

	def handle_starttag(self, tag, attrs):
		self._record(tag, attrs, False)

	def handle_startendtag(self, tag, attrs):
		self._record(tag, attrs, True)


def _rebuilt(attrs, closed):
	parts = ["<a"]
	for name, value in attrs:
		parts.append(f" {name}" if value is None else f' {name}="{html.escape(value, quote=True)}"')
	parts.append(" />" if closed else ">")
	return "".join(parts)


def tag_links(body, tag):
	"""``body`` with every ``<a href>`` passed through ``tag(url)``.

	``tag`` returns the new address, or a false value to leave the link alone. Only a changed tag
	is rewritten, rebuilt from its parsed attributes with every value escaped; the rest of the HTML
	is kept byte for byte."""
	text = str(body or "")
	if "<a" not in text.lower():
		return text
	parser = _Anchors()
	try:
		parser.feed(text)
		parser.close()
	except Exception:
		return text
	starts = [0]
	for index, char in enumerate(text):
		if char == "\n":
			starts.append(index + 1)
	edits = []
	for (line, column), raw, attrs, closed in parser.found:
		if not raw:
			continue
		position = starts[line - 1] + column
		if text[position : position + len(raw)] != raw:
			continue
		changed = False
		new_attrs = []
		for name, value in attrs:
			if name == "href" and value:
				new = tag(value)
				if new and new != value:
					value, changed = new, True
			new_attrs.append((name, value))
		if changed:
			edits.append((position, len(raw), _rebuilt(new_attrs, closed)))
	for position, length, replacement in reversed(edits):
		text = text[:position] + replacement + text[position + length :]
	return text


# --- opens ----------------------------------------------------------------------------------------

OPEN_PURPOSE = "marketing-email-open"


def sign_open(secret, row):
	"""The pixel's signature for one Campaign Recipient row."""
	message = "\n".join((OPEN_PURPOSE, str(row or "")))
	return hmac.new(str(secret).encode(), message.encode(), hashlib.sha256).hexdigest()


def open_ok(secret, row, sig):
	if not secret or not row or not isinstance(sig, str) or not sig:
		return False
	return hmac.compare_digest(sign_open(secret, row), sig.strip().lower())
