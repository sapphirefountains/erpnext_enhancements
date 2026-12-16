# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Does a domain take email? The list check's mail-server lookup (v1.932.0).

Most Contacts here came from the QuickBooks era, and a domain that has since lapsed bounces every
address at it. Before a first send the audience asks DNS, from our own server, whether each domain
has a mail server:

* an MX record: yes;
* a "null MX" (RFC 7505, the domain says it takes no mail) or no such domain: no;
* no MX but the domain itself resolves: yes, because mail falls back to the domain's own address
  (RFC 5321 section 5.1);
* no answer in time: not checked, and the address stays in.

**No new dependency.** The host cannot pip-install (see CLAUDE.md), and frappe 16.63.2 does not
ship dnspython, so this sends the one small MX question itself over UDP to the server's own resolvers
(``/etc/resolv.conf``) and reads the answer counts. Only the domain is sent, never an address.
Results are kept in the cache for a week (a day for a "no"), so a second check is instant; a deploy's
Redis flush only means asking again.
"""

import random
import socket
import struct
from concurrent.futures import ThreadPoolExecutor, wait

MX = 15
IN = 1
MX_FOUND = "mx"
NULL_MX = "null-mx"
NO_DOMAIN = "nxdomain"
NO_MX = "no-mx"
FAILED = "error"

CACHE_PREFIX = "ee_campaign_mx:"
KEEP_YES = 7 * 24 * 3600
KEEP_NO = 24 * 3600


def build_query(domain, ident):
	"""The bytes of one recursive MX question for ``domain``; None for a name DNS cannot carry."""
	try:
		ascii_name = str(domain).strip().rstrip(".").lower().encode("idna")
	except UnicodeError:
		return None
	labels = ascii_name.split(b".")
	if not ascii_name or any(not label or len(label) > 63 for label in labels):
		return None
	question = b"".join(bytes([len(label)]) + label for label in labels) + b"\x00"
	return struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + question + struct.pack(">HH", MX, IN)


def _skip_name(data, i):
	while True:
		if i >= len(data):
			raise ValueError("name runs past the end")
		length = data[i]
		if length == 0:
			return i + 1
		if length & 0xC0 == 0xC0:
			return i + 2
		i += 1 + length


def parse_answer(data, ident):
	"""What the reply ``data`` to question ``ident`` says: one of the module's answer constants."""
	try:
		if len(data) < 12:
			return FAILED
		got, flags, qdcount, ancount = struct.unpack(">HHHH", data[:8])
		if got != ident or not flags & 0x8000:
			return FAILED
		rcode = flags & 0x000F
		if rcode == 3:
			return NO_DOMAIN
		if rcode != 0:
			return FAILED
		i = 12
		for _ in range(qdcount):
			i = _skip_name(data, i) + 4
		found = False
		for _ in range(ancount):
			i = _skip_name(data, i)
			rtype, _rclass, _ttl, rdlength = struct.unpack(">HHIH", data[i : i + 10])
			i += 10
			if i + rdlength > len(data):
				return FAILED  # cut short: nothing in it can be trusted
			rdata = data[i : i + rdlength]
			i += rdlength
			if rtype == MX:
				# Preference, then the exchange's name: a lone root label is the null MX.
				if rdata[2:] == b"\x00":
					return NULL_MX
				found = True
		if found:
			return MX_FOUND
		# The TC bit: the server cut its reply to fit UDP, so "no MX" may only mean "not in this part".
		return FAILED if flags & 0x0200 else NO_MX
	except (ValueError, struct.error, IndexError):
		return FAILED


def nameservers(path="/etc/resolv.conf"):
	servers = []
	try:
		with open(path, encoding="utf-8") as handle:
			for line in handle:
				parts = line.split()
				if len(parts) >= 2 and parts[0] == "nameserver" and parts[1] not in servers:
					servers.append(parts[1])
	except OSError:
		return []
	return servers


def _ask(domain, server, timeout):
	ident = random.randint(0, 0xFFFF)
	query = build_query(domain, ident)
	if query is None:
		return NO_DOMAIN
	family = socket.AF_INET6 if ":" in server else socket.AF_INET
	with socket.socket(family, socket.SOCK_DGRAM) as sock:
		sock.settimeout(timeout)
		sock.sendto(query, (server, 53))
		data, _ = sock.recvfrom(4096)
	return parse_answer(data, ident)


def _resolves(domain):
	try:
		socket.getaddrinfo(domain, None)
		return True
	except socket.gaierror as exc:
		return False if exc.errno == socket.EAI_NONAME else None
	except OSError:
		return None


def verdict(answer, resolves=None):
	"""``True`` (takes mail), ``False`` (does not) or ``None`` (not known) from a DNS answer."""
	if answer == MX_FOUND:
		return True
	if answer in (NULL_MX, NO_DOMAIN):
		return False
	if answer == NO_MX:
		return resolves() if callable(resolves) else resolves
	return None


def check_domain(domain, servers, timeout=2.0):
	for server in servers[:2]:
		try:
			answer = _ask(domain, server, timeout)
		except OSError:
			continue
		if answer != FAILED:
			return verdict(answer, lambda: _resolves(domain))
	return None


def has_mail(domains, deadline=20.0, workers=16, cache=None, servers=None):
	"""``{domain: True | False | None}`` for every domain, answered from the cache where it can.

	Lookups run side by side and stop at ``deadline`` seconds; whatever is unanswered by then is
	``None``. ``cache`` is ``frappe.cache`` (anything with ``get_value``/``set_value``)."""
	result = {}
	todo = []
	for domain in sorted({str(d or "").strip().lower() for d in domains} - {""}):
		cached = cache.get_value(CACHE_PREFIX + domain) if cache else None
		if cached in ("1", 1, True):
			result[domain] = True
		elif cached in ("0", 0, False):
			result[domain] = False
		else:
			todo.append(domain)
	servers = nameservers() if servers is None else servers
	if not todo:
		return result
	# No time left (a shared budget spent by earlier lookups): answer from the cache only.
	if not servers or deadline <= 0:
		result.update(dict.fromkeys(todo))
		return result
	pool = ThreadPoolExecutor(max_workers=max(1, workers))
	try:
		futures = {pool.submit(check_domain, domain, servers): domain for domain in todo}
		done, _ = wait(futures, timeout=deadline)
		for future, domain in futures.items():
			value = future.result() if future in done and not future.exception() else None
			result[domain] = value
			if cache and value is not None:
				cache.set_value(
					CACHE_PREFIX + domain,
					"1" if value else "0",
					expires_in_sec=KEEP_YES if value else KEEP_NO,
				)
	finally:
		pool.shutdown(wait=False, cancel_futures=True)
	return result
