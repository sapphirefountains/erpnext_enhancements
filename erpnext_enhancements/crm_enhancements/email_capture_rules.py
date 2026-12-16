# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Customer email capture: the rules, with no frappe import.

Staff log a Gmail thread to ERPNext from the "Log to ERPNext" Gmail add-on (option (d) in
``docs/customer-email-capture.md``, picked by the operations manager on 2026-12-14). The server
decides where each message lands. Every decision that does not need the database lives here, so
``tests/test_email_capture.py`` drives it without a bench:

* **What is skipped.** A thread that touches a blocked domain (payroll, retirement, workers'
  comp) is refused whole. A thread with no outside address is internal and is refused. Inside a
  customer thread, a message with no outside address (an internal forward asking a colleague) and
  an automated message (an auto-reply, a bounce, a ``noreply`` sender) are skipped one by one.
* **Which Account.** Exactly one Account across the matched Contacts wins. Several means the
  person picks. None means a same-domain *suggestion* at most, never for a free-mail domain, and
  never applied without the person's click.
* **Which Opportunity or Project.** An explicit pick or a subject tag first, then where the thread
  already landed, then the Account's one open record. When several are open, the one whose
  ``contact_person`` is a matched Contact wins. Otherwise the message lands on the Account.
* **How big.** A per-file cap and a per-message cap, counted across uploads.
* **Who is asking.** The add-on's Google ID token must name this Workspace and a verified address.
  The signature, expiry and audience are checked in ``claude_chat.google_token``; the claims that
  are specific to email capture are checked here.

Things this module is careful about:

* **Subdomains are blocked too.** Payroll mail comes from a subdomain of the provider (a
  notification host), so ``intuit.com`` on the block list also blocks ``notification.intuit.com``.
  The internal-domain check works the same way.
* **A ``+tag`` is kept on the first lookup.** Some customers really do use ``name+tag@`` as their
  address, so the tag is stripped only for a second try (:func:`lookup_keys`).
* **Addresses are compared in Python, not SQL.** MariaDB's PAD SPACE collation ignores trailing
  spaces, so an SQL comparison cannot see an address stored with one. The engine reads both sides
  through :func:`normalize_address`.
* **Open is Sapphire's stage list, not ERPNext's.** Opportunity stages on prod are Qualification,
  Needs Analysis, Proposal/Price Quote, Negotiation/Review, Lost, Closed Won and On Hold: open
  means anything but Lost and Closed Won, so On Hold counts. A Project is open when it is Active,
  Client Hold or Parked.

Indentation is tabs, the ``.editorconfig`` default for a new file.
"""

import hashlib
import html
import re
from email.utils import getaddresses

#: Opportunity stages that close a deal. Every other stage, On Hold included, is open.
CLOSED_OPPORTUNITY_STATUSES = ("Lost", "Closed Won")
#: Project statuses that count as open work.
OPEN_PROJECT_STATUSES = ("Active", "Client Hold", "Parked")

#: Day-one defaults for Email Capture Settings. The operations manager picked the block list on
#: 2026-12-14 from the active Suppliers on prod: payroll (Intuit), retirement (Empower) and
#: workers' compensation (WCF). Only domains here, never addresses.
DEFAULT_INTERNAL_DOMAINS = ("sapphirefountains.com",)
DEFAULT_BLOCKED_DOMAINS = ("intuit.com", "empower.com", "empowerretirement.com", "wcf.com")
DEFAULT_GENERIC_DOMAINS = (
	"gmail.com",
	"googlemail.com",
	"yahoo.com",
	"hotmail.com",
	"outlook.com",
	"live.com",
	"msn.com",
	"aol.com",
	"icloud.com",
	"me.com",
	"mac.com",
	"comcast.net",
	"att.net",
	"sbcglobal.net",
	"verizon.net",
	"protonmail.com",
	"proton.me",
	"ymail.com",
	"gmx.com",
	"mail.com",
)

#: Senders that are machines. Compared against the local part, before any ``+tag``.
AUTOMATED_LOCAL_PARTS = (
	"noreply",
	"no-reply",
	"no_reply",
	"donotreply",
	"do-not-reply",
	"do_not_reply",
	"mailer-daemon",
	"postmaster",
)
#: ``Precedence`` values that mark mail as bulk or a list (RFC 2076; Gmail sets ``list``).
AUTOMATED_PRECEDENCE = ("bulk", "junk", "list", "auto_reply")

#: Skip and refusal reasons. The add-on shows a sentence for each; tests pin the codes.
SKIP_BLOCKED = "blocked"
SKIP_INTERNAL = "internal_only"
SKIP_AUTOMATED = "automated"

#: Opportunity and Project names a subject tag may carry, as prod names them.
SUBJECT_TAG_RE = re.compile(r"\[\s*((?:PRJ|EVT|SRV)-\d{3,6}|CRM-OPP-\d{4}-\d{3,6})\s*\]", re.IGNORECASE)

_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_ADDRESS_RE = re.compile(r"^[^\s@<>(),;:\"\[\]\\]{1,64}@[a-z0-9.-]{1,253}$")

#: Google issues ID tokens under either spelling of its issuer.
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class IdentityRefused(Exception):
	"""The add-on's token does not name a person who may log email. ``reason`` is a stable code;
	the message is a sentence for the panel and never contains the token."""

	def __init__(self, reason, message):
		super().__init__(message)
		self.reason = reason
		self.message = message


# --- addresses and domains -------------------------------------------------------------------


def parse_domain_list(text):
	"""Settings text to an ordered list of unique domains.

	Accepts newlines, commas, semicolons and spaces between entries, drops a leading ``@`` and
	anything that is not a domain (an address pasted by mistake is reduced to its domain)."""
	out = []
	for raw in re.split(r"[\s,;]+", str(text or "")):
		value = raw.strip().strip(".").lower()
		if "@" in value:
			value = value.rsplit("@", 1)[1]
		if value and _DOMAIN_RE.match(value) and value not in out:
			out.append(value)
	return out


def parse_lines(text):
	"""Settings text to an ordered list of unique non-empty lines (client IDs)."""
	out = []
	for raw in re.split(r"[\s,;]+", str(text or "")):
		value = raw.strip()
		if value and value not in out:
			out.append(value)
	return out


def normalize_address(value):
	"""One address, lowercased and trimmed, or ``""`` when it is not an address.

	Accepts ``Name <a@b.com>`` as well as a bare address."""
	pairs = getaddresses([str(value or "")])
	if not pairs:
		return ""
	address = (pairs[0][1] or "").strip().lower()
	return address if _ADDRESS_RE.match(address) else ""


def split_addresses(*headers):
	"""Every address in the given header values, normalized, unique, in order.

	A header value may be a string (``"A <a@x.com>, b@y.com"``) or a list of strings. Display names
	with commas inside quotes are handled by ``email.utils.getaddresses``."""
	values = []
	for header in headers:
		if not header:
			continue
		if isinstance(header, (list, tuple)):
			values.extend(str(h) for h in header if h)
		else:
			values.append(str(header))
	out = []
	for _name, address in getaddresses(values):
		address = (address or "").strip().lower()
		if _ADDRESS_RE.match(address) and address not in out:
			out.append(address)
	return out


def display_name(value):
	"""The display name of ``Name <a@b.com>``, or ``""``."""
	pairs = getaddresses([str(value or "")])
	return (pairs[0][0] or "").strip()[:140] if pairs else ""


def domain_of(address):
	return address.rsplit("@", 1)[1] if address and "@" in address else ""


def local_part(address):
	return address.rsplit("@", 1)[0] if address and "@" in address else ""


def domain_in(domain, domains):
	"""True when ``domain`` is one of ``domains`` or a subdomain of one."""
	domain = (domain or "").lower()
	if not domain:
		return False
	return any(domain == d or domain.endswith("." + d) for d in domains)


def lookup_keys(address):
	"""The keys to look an address up under: itself, then without a ``+tag``."""
	keys = [address] if address else []
	local = local_part(address)
	if "+" in local:
		bare = local.split("+", 1)[0] + "@" + domain_of(address)
		if bare not in keys:
			keys.append(bare)
	return keys


def is_internal(address, internal_domains, internal_users=()):
	"""Staff: an internal domain (or a subdomain of one) or an enabled staff account's address."""
	return address in internal_users or domain_in(domain_of(address), internal_domains)


def external_addresses(addresses, internal_domains, internal_users=()):
	return [a for a in addresses if not is_internal(a, internal_domains, internal_users)]


def message_addresses(message):
	"""Every address on one message: From, To and Cc (Bcc where Gmail shows it, on mail you sent)."""
	return split_addresses(message.get("from"), message.get("to"), message.get("cc"), message.get("bcc"))


# --- skip rules --------------------------------------------------------------------------------


def is_automated(message):
	"""An auto-reply, a bounce, list mail or a machine sender (RFC 3834 ``Auto-Submitted``)."""
	auto = str(message.get("auto_submitted") or "no").strip().lower()
	if auto and auto != "no":
		return True
	precedence = str(message.get("precedence") or "").strip().lower()
	if precedence in AUTOMATED_PRECEDENCE:
		return True
	sender = normalize_address(message.get("from"))
	local = local_part(sender).split("+", 1)[0]
	return any(
		local == p or local.startswith(p + "-") or local.startswith(p + ".") for p in AUTOMATED_LOCAL_PARTS
	)


def thread_skip_reason(messages, internal_domains, internal_users, blocked_domains):
	"""Why the whole thread is refused, or None.

	Blocked wins over everything: a thread that touches payroll is not logged even when a customer
	is on it too. A thread with no outside address at all is internal."""
	addresses = []
	for message in messages:
		for address in message_addresses(message):
			if address not in addresses:
				addresses.append(address)
	if any(domain_in(domain_of(a), blocked_domains) for a in addresses):
		return SKIP_BLOCKED
	if not external_addresses(addresses, internal_domains, internal_users):
		return SKIP_INTERNAL
	return None


def message_skip_reason(message, internal_domains, internal_users):
	"""Why one message inside a customer thread is skipped, or None."""
	if is_automated(message):
		return SKIP_AUTOMATED
	if not external_addresses(message_addresses(message), internal_domains, internal_users):
		return SKIP_INTERNAL
	return None


def direction(from_address, internal_domains, internal_users=()):
	"""``Sent`` when staff wrote it, ``Received`` otherwise."""
	address = normalize_address(from_address)
	return "Sent" if address and is_internal(address, internal_domains, internal_users) else "Received"


# --- Account, Opportunity and Project ----------------------------------------------------------


def pick_account(accounts):
	"""``{"account": name or None, "choices": [...]}`` from the Accounts of every matched Contact.

	Exactly one distinct Account is the answer. Several are choices for the person."""
	choices = sorted({a for a in accounts if a})
	return {"account": choices[0] if len(choices) == 1 else None, "choices": choices}


def domain_suggestion(domain, generic_domains, accounts_at_domain):
	"""The one Account whose Contacts share this company domain, offered (never applied), or None.

	Never for a free-mail domain: two people at gmail.com have nothing in common."""
	if not domain or domain_in(domain, generic_domains):
		return None
	unique = sorted({a for a in accounts_at_domain if a})
	return unique[0] if len(unique) == 1 else None


def is_open_opportunity(status):
	return (status or "").strip() not in CLOSED_OPPORTUNITY_STATUSES


def is_open_project(status):
	return (status or "").strip() in OPEN_PROJECT_STATUSES


def is_open(candidate):
	if candidate.get("doctype") == "Opportunity":
		return is_open_opportunity(candidate.get("status"))
	if candidate.get("doctype") == "Project":
		return is_open_project(candidate.get("status"))
	return False


def subject_tag(subject):
	"""``("Project", "PRJ-00580")`` or ``("Opportunity", "CRM-OPP-2026-00229")`` from a subject such
	as ``Re: Pump quote [PRJ-00580]``, or None. The last tag wins: a reply adds its own at the end."""
	found = SUBJECT_TAG_RE.findall(str(subject or ""))
	if not found:
		return None
	name = found[-1].upper()
	return ("Opportunity" if name.startswith("CRM-OPP-") else "Project", name)


def pick_target(candidates, matched_contacts=(), thread_target=None, explicit=None):
	"""Where a message lands below the Account.

	``candidates`` are the Account's records as dicts (``doctype``, ``name``, ``status``,
	``contact_person``). Returns ``{"target": (doctype, name) or None, "how": ..., "choices": [...]}``.
	``how`` is ``explicit``, ``thread``, ``only_open``, ``contact`` or ``none``."""
	open_ones = [c for c in candidates if is_open(c)]
	choices = [(c["doctype"], c["name"]) for c in open_ones]
	if explicit:
		return {"target": tuple(explicit), "how": "explicit", "choices": choices}
	if thread_target:
		return {"target": tuple(thread_target), "how": "thread", "choices": choices}
	if len(open_ones) == 1:
		return {"target": choices[0], "how": "only_open", "choices": choices}
	if len(open_ones) > 1 and matched_contacts:
		contacts = set(matched_contacts)
		by_contact = [
			c for c in open_ones if c.get("doctype") == "Opportunity" and c.get("contact_person") in contacts
		]
		if len(by_contact) == 1:
			return {
				"target": (by_contact[0]["doctype"], by_contact[0]["name"]),
				"how": "contact",
				"choices": choices,
			}
	return {"target": None, "how": "none", "choices": choices}


# --- the record picker (v1.927.0) ----------------------------------------------------------------

#: What the add-on's record picker can list. ``all`` is every kind at once.
RECORD_KINDS = ("all", "opportunity", "project", "service", "event")
#: Service jobs and Events are Projects told apart by their Project Type, never by the SRV-/EVT-
#: prefix: the type is what the naming rules key on (``project_enhancements/job_prefixes.py``).
PROJECT_TYPE_KINDS = {"Service": "service", "Events": "event"}
#: Longest search text the picker reads.
SEARCH_LIMIT = 60


def record_kind(doctype, project_type=None):
	"""``opportunity``, ``service``, ``event`` or ``project`` for a record, or None."""
	if doctype == "Opportunity":
		return "opportunity"
	if doctype == "Project":
		return PROJECT_TYPE_KINDS.get(str(project_type or "").strip(), "project")
	return None


def clean_search(query):
	"""The picker's search text: lowercased, with its spaces tidied, at most :data:`SEARCH_LIMIT`
	characters. ``""`` for no search."""
	return " ".join(str(query or "").split())[:SEARCH_LIMIT].lower()


def matches_search(record, query):
	"""Whether every word of ``query`` (already :func:`clean_search`-ed) is in the record's number,
	title, former number or the Opportunity it was reached through. Compared in Python, so a
	trailing space or a LIKE wildcard in either side means nothing special."""
	if not query:
		return True
	text = " ".join(str(record.get(k) or "") for k in ("name", "title", "former_name", "via")).lower()
	return all(word in text for word in query.split())


def picker_listing(records, kind, query="", include_closed=False, limit=25):
	"""One page of the record picker: the records of ``kind`` matching ``query``, open ones first,
	each group newest first, closed ones only when ``include_closed``.

	``records`` are dicts with ``doctype``, ``name``, ``status``, ``title``, ``project_type``,
	``modified`` and optionally ``former_name`` and ``via``. Returns ``items`` (at most ``limit``),
	``more`` (whether the search should be narrowed) and how many open and closed records match, so
	the panel can say that closed ones exist without listing them."""
	wanted = [
		r
		for r in records
		if (kind == "all" or record_kind(r.get("doctype"), r.get("project_type")) == kind)
		and matches_search(r, query)
	]
	wanted.sort(key=lambda r: str(r.get("modified") or ""), reverse=True)
	open_ones = [r for r in wanted if is_open(r)]
	closed = [r for r in wanted if not is_open(r)]
	pool = open_ones + (closed if include_closed else [])
	return {
		"items": pool[:limit],
		"more": len(pool) > limit,
		"open_count": len(open_ones),
		"closed_count": len(closed),
	}


# --- keeping a thread logged (v1.928.0) -------------------------------------------------------

#: Threads one person may keep logged at once. The home card lists them all, each with its Stop.
MAX_WATCHES = 50

#: Kept-logged threads one hourly run checks (v1.929.0): the least recently checked first, so 50
#: threads take three runs. A run also stops at its time budget in the add-on.
WATCH_RUN_CAP = 20

#: A Gmail thread ID the hourly check may be asked to read (v1.929.0): sixteen lowercase hex digits,
#: which every Gmail thread ID since 2004 is. The add-on applies the same pattern. Matched with
#: ``fullmatch``: ``match`` with ``$`` also accepts a trailing newline.
HOURLY_THREAD_ID = re.compile(r"[0-9a-f]{16}")


def hourly_thread_ids(value):
	"""The add-on's own list of threads its person allowed the hourly check to read, cleaned: only
	Gmail thread IDs, each once, at most ``MAX_WATCHES``. Anything else is dropped, not refused: the
	list is the add-on's, written by the person's own Keep logging clicks, and ERPNext only narrows it."""
	if not isinstance(value, (list, tuple)):
		return []
	out = []
	for item in value:
		if isinstance(item, str) and HOURLY_THREAD_ID.fullmatch(item) and item not in out:
			out.append(item)
			if len(out) >= MAX_WATCHES:
				break
	return out


def watch_name(user, thread_id):
	"""A Watched Email Thread's name: ``WET-`` and 20 hex characters of a SHA-256 of the person and the
	Gmail thread. So one person holds one row per thread, however often they ask. Gmail thread IDs
	belong to one mailbox, so two colleagues on the same conversation hold a row each anyway."""
	key = str(user or "").strip().lower() + "|" + str(thread_id or "").strip()
	return "WET-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


# --- message content ---------------------------------------------------------------------------


def clean_message_id(value):
	"""A Message-ID without its angle brackets or whitespace, as Frappe stores it, or ``""``."""
	value = str(value or "").strip()
	match = re.search(r"<([^<>\s]+)>", value)
	if match:
		value = match.group(1)
	value = value.strip("<> \t\r\n")
	return value[:255] if "@" in value else ""


def reference_ids(*values):
	"""Every Message-ID named in ``In-Reply-To`` and ``References`` headers, cleaned, in order."""
	out = []
	for value in values:
		for raw in re.findall(r"<[^<>\s]+>", str(value or "")):
			cleaned = clean_message_id(raw)
			if cleaned and cleaned not in out:
				out.append(cleaned)
	return out


def choose_body(body_html, body_text, limit):
	"""``(content, truncated)`` for the Communication.

	The HTML when it fits, else the plain text, escaped, with line breaks kept, cut to ``limit``
	characters. Frappe sanitizes the HTML on save; this only decides which version and how much."""
	body_html = str(body_html or "")
	if body_html.strip() and len(body_html) <= limit:
		return body_html, False
	text = str(body_text or "")
	if not text.strip() and body_html:
		text = re.sub(r"<[^>]+>", " ", body_html)
	truncated = len(text) > limit
	text = text[:limit]
	escaped = html.escape(text).replace("\r\n", "\n").replace("\n", "<br>")
	return escaped, truncated or bool(body_html and len(body_html) > limit)


def attachment_plan(attachments, max_file_bytes, max_message_bytes, already_bytes=0):
	"""Which attachments may be uploaded, in order.

	``attachments`` is a list of dicts with ``name`` and ``size`` (bytes), and the add-on's own
	``index`` for the file, passed through so it can find the file again. A file over the per-file
	cap is refused ``too_large``; after that, a file that would take the message past its cap is
	refused ``message_cap``. ``already_bytes`` counts what earlier uploads to the same message used."""
	used = max(0, int(already_bytes or 0))
	plan = []
	for item in attachments or []:
		size = max(0, int(item.get("size") or 0))
		entry = {
			"name": str(item.get("name") or ""),
			"size": size,
			"index": item.get("index"),
			"accepted": False,
			"reason": None,
		}
		if size > max_file_bytes:
			entry["reason"] = "too_large"
		elif used + size > max_message_bytes:
			entry["reason"] = "message_cap"
		else:
			entry["accepted"] = True
			used += size
		plan.append(entry)
	return plan


_TAG_RE = re.compile(r"<[^>]*>")


def plain_text(sanitized, limit):
	"""A one-line label from text that has already been through ``sanitize_html``: its tags removed,
	no ``<`` or ``>`` left, at most ``limit`` characters.

	For a subject and a sender's name, which the Desk timeline prints raw. Sanitizing first matters:
	it turns every ``<`` that is not a tag into ``&lt;``, so removing tags here removes only tags."""
	text = _TAG_RE.sub("", str(sanitized or ""))
	text = text.replace("<", "").replace(">", "")
	return text.strip()[:limit].strip()


def safe_file_name(name, limit=140):
	"""A file name with no path, no control characters and at most ``limit`` characters."""
	name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
	name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", name).strip(" .")
	if not name:
		name = "attachment"
	if len(name) > limit:
		stem, dot, ext = name.rpartition(".")
		name = (stem[: limit - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else name[:limit]
	return name


#: Frappe stores a file under its own name or, when that name is already taken on disk, under the
#: name with six hex characters added before the extension (``File.save_file`` -> ``generate_file_name``,
#: frappe v16.63.2). ``image001.png`` and ``invoice.pdf`` are taken on every site.
STORED_SUFFIX_LENGTH = 6


def is_stored_as(stored_name, wanted_name):
	"""Whether a File called ``stored_name`` can be the upload of ``wanted_name``."""
	stored = str(stored_name or "")
	wanted = safe_file_name(wanted_name)
	if stored == wanted:
		return True
	stem, dot, ext = wanted.rpartition(".")
	if not dot:
		stem, ext = wanted, ""
	tail = "." + ext if dot else ""
	# The six characters are hex: the content hash's last six, or a random hex hash.
	pattern = re.escape(stem) + "[0-9a-f]{" + str(STORED_SUFFIX_LENGTH) + "}" + re.escape(tail)
	return re.fullmatch(pattern, stored) is not None


def not_yet_stored(attachments, stored):
	"""The ``attachments`` (``name``, ``size``) that no stored File (``file_name``, ``file_size``)
	accounts for. Each stored File accounts for one attachment, so two files of the same name and size
	need two Files."""
	left = list(stored or [])
	out = []
	for item in attachments or []:
		size = int(item.get("size") or 0)
		hit = next(
			(
				i
				for i, row in enumerate(left)
				if int(row.get("file_size") or 0) == size
				and is_stored_as(row.get("file_name"), item.get("name"))
			),
			None,
		)
		if hit is None:
			out.append(item)
		else:
			left.pop(hit)
	return out


# --- identity --------------------------------------------------------------------------------


def identity_email(claims, workspace_domain):
	"""The verified Workspace address in a signature-checked Google ID token, lowercased.

	Raises :class:`IdentityRefused` unless the issuer is Google, the address is verified, and the
	token names this Workspace (``hd``) with an address in it. The audience and signature are checked
	before this, in ``claude_chat.google_token``."""
	if not isinstance(claims, dict):
		raise IdentityRefused("invalid_token", "The sign-in token could not be read.")
	if claims.get("iss") not in GOOGLE_ISSUERS:
		raise IdentityRefused("invalid_token", "The sign-in token was not issued by Google.")
	if claims.get("email_verified") not in (True, "true"):
		raise IdentityRefused("unverified", "Your Google address is not verified.")
	email = str(claims.get("email") or "").strip().lower()
	domain = (workspace_domain or "").strip().lower()
	if not domain:
		raise IdentityRefused("not_configured", "Email capture has no Google Workspace domain set.")
	if str(claims.get("hd") or "").strip().lower() != domain or domain_of(email) != domain:
		raise IdentityRefused("wrong_domain", "Only company Google accounts can log email to ERPNext.")
	return email


def unverified_audience(token):
	"""The ``aud`` claim of a JWT, read WITHOUT checking anything, or ``""``.

	Only to say which client a refused token came from (the setup step that pastes the client ID
	needs it) and to pick which configured client ID to verify against. Never trusted on its own."""
	import base64
	import json

	try:
		payload = str(token or "").split(".")[1]
		payload += "=" * (-len(payload) % 4)
		claims = json.loads(base64.urlsafe_b64decode(payload.encode()).decode())
	except Exception:
		return ""
	aud = claims.get("aud") if isinstance(claims, dict) else ""
	if isinstance(aud, list):
		aud = aud[0] if aud else ""
	# It is shown back in the panel on a refusal, so only the characters a client ID uses.
	return re.sub(r"[^A-Za-z0-9._-]", "", str(aud or ""))[:200]


def local_datetime(value, tzname):
	"""An ISO 8601 time from the add-on (UTC, ``...Z``) as a naive datetime in the site's time zone,
	which is how Frappe stores a Datetime, or None when it cannot be read."""
	from datetime import datetime
	from zoneinfo import ZoneInfo

	text = str(value or "").strip()
	if not text:
		return None
	try:
		parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is not None:
		try:
			zone = ZoneInfo(tzname) if tzname else None
		except Exception:
			zone = None
		if zone is not None:
			parsed = parsed.astimezone(zone)
		parsed = parsed.replace(tzinfo=None)
	return parsed.replace(microsecond=0)
