"""Is ``frappe.local.request_ip`` a real client, or the Google load balancer?

The chain in front of this site is **GCLB -> nginx -> bench**. frappe sets
``request_ip`` from the first ``X-Forwarded-For`` entry it receives
(``auth.py:set_request_ip``), and bench's nginx template writes that header as
``$remote_addr``. So the address frappe records is whatever nginx believes the
peer is -- and without the realip module, nginx believes it is a Google Front End.

That was the state from 2026-07-18 to 2026-08-03. Every login was recorded from a
rotating ``35.191.x`` address, every IP-keyed rate limit collapsed into one bucket
shared by all callers, and the 2026-08-02 intrusion's logins carried no client
address at all. ``/etc/nginx/conf.d/00-realip.conf`` fixed it on 2026-08-03 UTC (all
62 logins in proxy ranges before, 0 of 143 after), and a forged
``X-Forwarded-For`` sent on 2026-09-22 never reached the rate limiter's key.

**The fix lives on the VM, which is why this module exists.** It is a hand-placed
nginx file: a rebuilt VM, a tidy-up of ``conf.d``, or a new load-balancer address
undoes it silently, and nothing in the app would notice -- a rate limit keyed on
``35.191.x`` still counts, it just counts everybody. The file's source of truth is
``infra/configs/nginx-realip.conf`` (installed on every boot by
``infra/configs/startup_script.sh``); this module holds the same address list,
``tests/test_client_ip.py`` fails the build if the two disagree, and
:func:`check_client_ip_derivation` runs daily and writes an Error Log row the day
logins start arriving from the load balancer again.

**And the copy on the VM can quietly not be the repo's.** The startup script puts the
previous copy back whenever the repo's file fails ``nginx -t``. TEST's first boot as a
copy of prod (2026-12-01) did exactly that: prod's ``frappe.conf`` writes a probe log in
a ``log_format xffprobe`` that only prod's hand-written copy defines. So prod would roll
back at every boot too, and probably has, while working on that copy -- which the login
check above cannot see. :func:`check_realip_install` runs daily too and compares the two
files; :func:`realip_install_status` is the same comparison with no Error Log row
(infra/docs/nginx-realip.md).

The classifier is standard library only, so it is testable with no bench and no
stub. The functions that read the database or write the Error Log import frappe lazily.
"""

import ipaddress
from pathlib import Path

#: Google Front End source ranges. The load balancer's proxies connect to nginx
#: from these, and so do its health checks. Google-wide and documented; not ours.
GCLB_PROXY_NETWORKS = ("35.191.0.0/16", "130.211.0.0/22")

#: The load balancers' own forwarding-rule addresses. GCLB appends its own address
#: after the client's, so an untrusted one here stops nginx's right-to-left walk on
#: the load balancer and records IT as every visitor. prod first, then beta.
#: Must match ``set_real_ip_from`` in infra/configs/nginx-realip.conf exactly.
LB_FRONTEND_ADDRESSES = ("136.68.113.208", "34.149.67.36")

#: Every category :func:`classify` can return, in report order.
CATEGORIES = ("public", "private", "loopback", "gclb_proxy", "load_balancer", "missing", "invalid")

#: Categories that mean "this is not a client -- the derivation is broken".
PROXY_CATEGORIES = ("gclb_proxy", "load_balancer")

#: How far back the daily check looks. Long enough to span a weekend with no
#: logins, short enough that a regression is reported within a working day.
LOOKBACK_DAYS = 3

ALERT_TITLE = "Client IP derivation regressed"

_PROXY_NETWORKS = tuple(ipaddress.ip_network(n) for n in GCLB_PROXY_NETWORKS)
_LB_ADDRESSES = frozenset(ipaddress.ip_address(a) for a in LB_FRONTEND_ADDRESSES)


def classify(value):
	"""One of :data:`CATEGORIES` for a single recorded address.

	The load-balancer check runs before the private/loopback checks on purpose: it
	is the specific failure this module exists to catch, and it must not be
	shadowed by a broader class.
	"""
	text = value.strip() if isinstance(value, str) else ""
	if not text:
		return "missing"
	try:
		addr = ipaddress.ip_address(text)
	except ValueError:
		# Includes "a, b" -- a whole header where one address belongs.
		return "invalid"
	if addr.version == 6 and addr.ipv4_mapped:
		addr = addr.ipv4_mapped
	if addr in _LB_ADDRESSES:
		return "load_balancer"
	if any(addr in network for network in _PROXY_NETWORKS):
		return "gclb_proxy"
	if addr.is_loopback:
		return "loopback"
	if addr.is_private or addr.is_link_local:
		return "private"
	return "public"


def summarize(addresses):
	"""Counts per category for an iterable of recorded addresses."""
	counts = dict.fromkeys(CATEGORIES, 0)
	for address in addresses:
		counts[classify(address)] += 1
	return {
		"total": sum(counts.values()),
		"proxy": sum(counts[c] for c in PROXY_CATEGORIES),
		"counts": counts,
	}


def regression_message(summary, days=LOOKBACK_DAYS):
	"""The Error Log body when ``summary`` shows the derivation broken, else None.

	No logins is not evidence either way -- a quiet weekend must not read as a
	pass or as a failure -- so it returns None. One proxy address is enough: a
	working chain produces none at all (0 of 143 from 2026-08-03 to 2026-09-22).
	"""
	if not summary.get("total") or not summary.get("proxy"):
		return None
	counts = summary["counts"]
	return (
		f"{summary['proxy']} of {summary['total']} logins in the last {days} days recorded a Google "
		f"load-balancer address instead of the visitor's ({counts['gclb_proxy']} front-end, "
		f"{counts['load_balancer']} forwarding-rule).\n\n"
		"frappe.local.request_ip is no longer the client. Every IP-keyed rate limit -- including the "
		"web-lead ingress -- is now one bucket shared by every caller, and login forensics record "
		"no client.\n\n"
		"On the VM: confirm /etc/nginx/conf.d/00-realip.conf exists and matches "
		"apps/erpnext_enhancements/infra/configs/nginx-realip.conf, then `sudo nginx -t && sudo "
		"systemctl reload nginx`. If the load balancer's forwarding-rule address changed, add it to "
		"that file AND to LB_FRONTEND_ADDRESSES in erpnext_enhancements/utils/client_ip.py.\n\n"
		"Audit: bench --site <site> execute erpnext_enhancements.utils.client_ip.audit_login_ips"
	)


# ------------------------------------------------------------------ frappe side


def _login_rows(since, fields):
	import frappe

	return frappe.get_all(
		"Activity Log",
		filters={"operation": "Login", "status": "Success", "creation": [">=", since]},
		fields=fields,
		order_by="creation asc",
		limit_page_length=0,
	)


def audit_login_ips(since="2026-07-01"):
	"""Before/after evidence: successful logins per month, classified.

	``bench --site <site> execute erpnext_enhancements.utils.client_ip.audit_login_ips``
	(optionally ``--kwargs "{'since': '2026-08-01'}"``). Read-only.

	Activity Log keeps ~90 days, so anything older than that has been pruned and
	cannot be re-measured -- which is why the 2026-08-13 counts for May and June
	no longer reproduce.
	"""
	rows = _login_rows(since, ["creation", "ip_address"])

	months = {}
	last_proxy = None
	for row in rows:
		created = str(row.get("creation") or "")
		month = created[:7]
		months.setdefault(month, []).append(row.get("ip_address"))
		if classify(row.get("ip_address")) in PROXY_CATEGORIES:
			last_proxy = created

	after = [r.get("ip_address") for r in rows if last_proxy and str(r.get("creation") or "") > last_proxy]
	return {
		"since": since,
		"by_month": {month: summarize(addresses) for month, addresses in sorted(months.items())},
		"last_proxy_login": last_proxy,
		"since_last_proxy_login": summarize(after)
		if last_proxy
		else summarize(r.get("ip_address") for r in rows),
	}


def check_client_ip_derivation():
	"""Daily: write an Error Log row if recent logins came from the load balancer.

	Read-only apart from that row, and ungated -- it is one indexed query a day,
	and the failure it watches for is one nobody would otherwise see. Returns the
	summary so ``bench execute`` shows what it judged.

	Deliberately not throttled beyond its own cadence: one row a day for as long
	as the chain is broken is the right volume for a fault that silently disarms
	every IP-keyed control in the app.
	"""
	import frappe
	from frappe.utils import add_days, now_datetime

	rows = _login_rows(add_days(now_datetime(), -LOOKBACK_DAYS), ["ip_address"])
	summary = summarize(r.get("ip_address") for r in rows)
	message = regression_message(summary)
	if message:
		frappe.log_error(title=ALERT_TITLE, message=message)
	return summary


# ------------------------------------------------------------------ the VM's copy of the file

#: Where infra/configs/startup_script.sh installs nginx-realip.conf, and nginx reads it.
INSTALLED_REALIP_CONF = "/etc/nginx/conf.d/00-realip.conf"

#: The startup script's own log. It is rewritten on every boot (``exec > ...``), so it
#: holds the last boot only.
STARTUP_LOG = "/var/log/startup-script.log"

#: What the startup script prints when nginx refuses the repo's file and it puts the
#: previous copy back. tests/test_client_ip.py runs the script's block and checks that
#: this text is in its output.
ROLLBACK_MARKER = "00-realip.conf failed nginx -t"

INSTALL_ALERT_TITLE = "nginx realip file on this VM is not the repo's"

RUNBOOK = "infra/docs/nginx-realip.md"


def _repo_realip_conf():
	# utils/ -> the package -> the checkout (apps/erpnext_enhancements).
	return Path(__file__).resolve().parents[2] / "infra" / "configs" / "nginx-realip.conf"


def nginx_statements(text):
	"""The statements in an nginx file, in order: comments dropped, whitespace collapsed.

	Split on ``;`` rather than by line, so a ``log_format`` written over several lines
	is still one statement.
	"""
	code = " ".join(line.split("#", 1)[0] for line in text.splitlines())
	return [" ".join(part.split()) for part in code.split(";") if part.strip()]


def compare_realip(installed_text, repo_text):
	"""How the VM's copy differs from the repo's. Every list is empty when they agree.

	Order and comments do not count: the realip directives mean the same in any order,
	and a comment-only change to the repo's file must not read as drift.
	"""

	def split(statements):
		trusted = {s.split(" ", 1)[1] for s in statements if s.startswith("set_real_ip_from ")}
		other = {s for s in statements if not s.startswith("set_real_ip_from ")}
		return trusted, other

	vm_trusted, vm_other = split(nginx_statements(installed_text))
	repo_trusted, repo_other = split(nginx_statements(repo_text))
	return {
		"untrusted_on_vm": sorted(repo_trusted - vm_trusted),
		"trusted_only_on_vm": sorted(vm_trusted - repo_trusted),
		"only_on_vm": sorted(vm_other - repo_other),
		"only_in_repo": sorted(repo_other - vm_other),
	}


def last_boot_rollback(log_text):
	"""The lines of the last boot's log that say the install was rolled back, and why.

	nginx's own ``nginx: ...`` lines from the ``nginx -t`` just before the startup
	script's warning, then the warning. Empty when the last boot did not roll back.
	"""
	lines = log_text.splitlines()
	for i, line in enumerate(lines):
		if ROLLBACK_MARKER in line:
			nginx_said = [x.strip() for x in lines[max(0, i - 10) : i] if x.lstrip().startswith("nginx: ")]
			return [*nginx_said, line.strip()]
	return []


def _short(statement, limit=160):
	return statement if len(statement) <= limit else statement[: limit - 3] + "..."


def realip_install_message(result):
	"""The Error Log body for a :func:`check_realip_install` result that is not ``ok``."""
	installed, repo = result["installed"], "apps/erpnext_enhancements/infra/configs/nginx-realip.conf"
	status = result["status"]
	parts = []
	if status == "missing":
		parts.append(
			f"{installed} does not exist on this VM. nginx then trusts no proxy, records a Google "
			"front end as every visitor, and every IP-keyed rate limit is one bucket shared by "
			"all callers."
		)
	elif status == "unreadable":
		parts.append(f"{installed} could not be read ({result.get('error')}), so it cannot be checked.")
	else:
		parts.append(f"{installed} is not the same as {repo}.")
		labels = (
			("untrusted_on_vm", "Trusted in the repo's file but not by this VM's nginx"),
			("trusted_only_on_vm", "Trusted by this VM's nginx but not in the repo's file"),
			("only_on_vm", "Only in this VM's copy"),
			("only_in_repo", "Only in the repo's file"),
		)
		lines = [
			f"- {label}: " + "; ".join(_short(s) for s in result[key]) for key, label in labels if result[key]
		]
		parts.append("\n".join(lines))
		if any(s.startswith("log_format ") for s in result["only_on_vm"]):
			parts.append(
				"This VM's copy defines a log_format that the repo's file does not. If another "
				"loaded file uses it, the repo's file fails nginx -t, and startup_script.sh puts "
				"this copy back on every boot. TEST's first boot as a copy of prod did that on "
				"2026-12-01: prod's frappe.conf writes /var/log/nginx/xff-probe.log in the format "
				"xffprobe."
			)
		parts.append(
			"Why it matters: the repo's file is the one that is reviewed and tested. A copy that "
			"trusts too little records a Google address as every visitor, so every IP-keyed rate "
			"limit becomes one bucket. A copy that trusts too much lets a caller choose the "
			"address frappe records."
		)
	if result.get("last_boot"):
		parts.append(f"The last boot's install ({STARTUP_LOG}):\n" + "\n".join(result["last_boot"]))
	parts.append(
		f"Fix: {RUNBOOK} in the app checkout. Find what else uses this copy's extra lines, then "
		"install the repo's file (back up, install, nginx -t, reload)."
	)
	return "\n\n".join(parts)


def realip_install_status(installed=INSTALLED_REALIP_CONF, repo=None, startup_log=STARTUP_LOG):
	"""Is nginx's realip file the repo's? Read-only: no Error Log row, nothing written.

	``bench --site <site> execute erpnext_enhancements.utils.client_ip.realip_install_status``
	is the by-hand check. ``status`` is ``ok``, ``differs``, ``missing``, ``unreadable`` or
	``skipped``; anything but ``ok`` and ``skipped`` comes with the differences and the
	last boot's rollback lines, if any.

	Skips a machine where the startup script never ran (no ``/etc/nginx/conf.d``, or
	neither the file nor the startup log): a developer's bench with nginx installed
	must not be told its VM is broken.

	It compares ``00-realip.conf`` only, not nginx's effective configuration. A
	``set_real_ip_from`` or ``real_ip_header`` inside a server block (``frappe.conf``)
	would override this file for that server and pass here unseen; the login check,
	:func:`check_client_ip_derivation`, is the backstop for what nginx actually does.
	"""
	repo_path = Path(repo) if repo else _repo_realip_conf()
	installed_path = Path(installed)
	if not repo_path.is_file():
		return {"status": "skipped", "reason": f"{repo_path} is not in this checkout"}
	if not installed_path.parent.is_dir():
		return {"status": "skipped", "reason": f"{installed_path.parent} does not exist"}
	if not installed_path.exists() and not Path(startup_log).exists():
		return {"status": "skipped", "reason": "no realip file and no startup log: not one of our VMs"}

	result = {"status": "ok", "installed": str(installed_path), "repo": str(repo_path)}
	try:
		installed_text = installed_path.read_text(encoding="utf-8", errors="replace")
	except FileNotFoundError:
		result["status"] = "missing"
	except OSError as exc:
		result["status"] = "unreadable"
		result["error"] = str(exc)
	else:
		diff = compare_realip(installed_text, repo_path.read_text(encoding="utf-8"))
		if any(diff.values()):
			result["status"] = "differs"
			result.update(diff)
	if result["status"] == "ok":
		return result

	try:
		log_text = Path(startup_log).read_text(encoding="utf-8", errors="replace")
		result["last_boot"] = last_boot_rollback(log_text)
	except OSError:
		result["last_boot"] = []
	return result


def check_realip_install(installed=INSTALLED_REALIP_CONF, repo=None, startup_log=STARTUP_LOG):
	"""Daily: :func:`realip_install_status`, plus an Error Log row when it is not ``ok``.

	For a look by hand use :func:`realip_install_status`: this one writes the row, and
	Error Log rows reach their alert recipients. Like :func:`check_client_ip_derivation`,
	it is not throttled beyond its own cadence: one row a day until the copy matches.
	"""
	result = realip_install_status(installed=installed, repo=repo, startup_log=startup_log)
	if result["status"] in ("ok", "skipped"):
		return result

	import frappe

	frappe.log_error(title=INSTALL_ALERT_TITLE, message=realip_install_message(result))
	return result
