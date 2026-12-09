# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Is this request really an event from Google Chat, for this site's Chat app?

Google Chat signs every event it sends with a JWT in the ``Authorization: Bearer`` header. What
signs it depends on the audience chosen in the Chat API configuration, and both choices here are
bound to Sapphire's own Google Cloud project, so a Chat app in someone else's project that points at
this URL is refused:

* **Project number** (a Chat API app): Chat signs the token itself, as
  ``chat@system.gserviceaccount.com``, with the project number as its audience. Checked against that
  account's published x509 certificates.
* **HTTP endpoint URL** (a Google Workspace add-on, Google's default for new Chat apps since 2025): a
  Google OIDC ID token whose audience is the endpoint URL and whose ``email`` claim is the project's
  add-on service agent, ``service-<project number>@gcp-sa-gsuiteaddons.iam.gserviceaccount.com``.
  Checked against Google's OAuth certificates. A token whose email is Chat's own account is refused in
  this mode: with a URL audience, any project's Chat app could produce one.

The signature, expiry and audience are checked by ``google.auth.jwt.decode`` (google-auth, already a
dependency of this app); the issuer and email by :func:`claim_problem`, which is pure and is what the
bench-free tests drive. Certificates are cached for an hour and fetched again once when a token names
a key the cache does not hold, which is what Google's key rotation looks like from here. A failed fetch
is remembered for 30 seconds, so an outage at Google costs each event a refusal, not a 5-second wait.

Indentation is tabs, the ``.editorconfig`` default for a new file.
"""

import json

from erpnext_enhancements.claude_chat import constants as c


class TokenRejected(Exception):
	"""The token is not a Chat event for this app. The message is a reason, never the token."""


def expectation(audience_type, endpoint_url, project_number):
	"""What a valid token must look like under the site's settings. Raises when they are incomplete."""
	project_number = (project_number or "").strip()
	if not project_number:
		raise TokenRejected("the Google Cloud project number is not set")
	if audience_type == c.AUDIENCE_PROJECT:
		return {
			"audience": project_number,
			"certs_url": c.CHAT_CERTS_URL,
			"issuers": (c.CHAT_ISSUER,),
			"emails": None,
		}
	url = (endpoint_url or "").strip()
	if not url:
		raise TokenRejected("the HTTP endpoint URL is not set")
	return {
		"audience": url,
		"certs_url": c.OAUTH_CERTS_URL,
		"issuers": c.GOOGLE_ISSUERS,
		"emails": frozenset({c.ADDON_AGENT.format(project_number=project_number)}),
	}


def claim_problem(claims, expect):
	"""Why ``claims`` (already signature-checked) are not a Chat event for this app, or None."""
	if not isinstance(claims, dict):
		return "the token has no claims"
	if claims.get("iss") not in expect["issuers"]:
		return "unexpected issuer"
	audience = claims.get("aud")
	audiences = audience if isinstance(audience, list) else [audience]
	if expect["audience"] not in audiences:
		return "unexpected audience"
	if expect["emails"] is not None:
		if claims.get("email") not in expect["emails"]:
			return "signed by an account other than this project's Chat app"
		if "email_verified" in claims and claims.get("email_verified") not in (True, "true"):
			return "the signing account's email is not verified"
	return None


def verify(token, expect, certs_for=None, decode=None):
	"""The token's claims if it is a valid Chat event for this app; otherwise :class:`TokenRejected`."""
	certs_for = certs_for or fetch_certs
	decode = decode or _google_decode
	if not token or token.count(".") != 2:
		raise TokenRejected("not a JWT")

	def _decode(certs):
		return decode(
			token,
			certs=certs,
			audience=expect["audience"],
			clock_skew_in_seconds=c.CLOCK_SKEW_SECONDS,
		)

	try:
		claims = _decode(certs_for(expect["certs_url"]))
	except TokenRejected:
		raise  # the certificates could not be had; its own reason says why
	except Exception as first:
		if "Certificate for key id" not in str(first):
			raise TokenRejected(f"signature or expiry check failed ({type(first).__name__})") from None
		try:
			claims = _decode(certs_for(expect["certs_url"], refresh=True))
		except TokenRejected:
			raise
		except Exception as second:
			raise TokenRejected(
				f"signature check failed after a certificate refresh ({type(second).__name__})"
			) from None
	problem = claim_problem(claims, expect)
	if problem:
		raise TokenRejected(problem)
	return claims


#: A forced refresh (a token naming a key id the cached certificates lack) happens at most this often per
#: URL. Anyone can send a token with a made-up key id, and without a limit each one would cost a request
#: to Google, from the web worker, inside the request.
REFRESH_EVERY_SECONDS = 60
#: After a failed fetch, no fetch of the same URL for this long: every event in that time is refused at
#: once (fail closed, as a failed fetch is) instead of each one spending up to the 5-second timeout on a
#: Google outage, from the web worker, inside the request.
FETCH_FAILURE_SECONDS = 30


def fetch_certs(url, refresh=False):
	"""Google's public certificates at ``url``, as ``{key id: PEM}``, cached for an hour.

	``refresh`` asks for a fresh copy after a key rotation; within :data:`REFRESH_EVERY_SECONDS` of the
	last forced refresh it returns the cached copy instead, so the token is refused as it would be.

	A fetch that fails raises :class:`TokenRejected` and is remembered for
	:data:`FETCH_FAILURE_SECONDS`, during which no fetch is tried: a refresh returns the cached copy,
	and with no cached copy the token is refused straight away."""
	import frappe
	import requests

	key = "claude_chat_certs|" + url
	cached = frappe.cache.get_value(key)
	if refresh and cached:
		last = "claude_chat_certs_refreshed|" + url
		if frappe.cache.get_value(last):
			return json.loads(cached)
		frappe.cache.set_value(last, "1", expires_in_sec=REFRESH_EVERY_SECONDS)
	if cached and not refresh:
		return json.loads(cached)
	failed = "claude_chat_certs_failed|" + url
	if frappe.cache.get_value(failed):
		if cached:
			return json.loads(cached)
		raise TokenRejected(
			f"Google's certificates could not be fetched in the last {FETCH_FAILURE_SECONDS} seconds"
		)
	try:
		response = requests.get(url, timeout=5)
		response.raise_for_status()
		certs = response.json()
		if not isinstance(certs, dict) or not certs:
			raise ValueError("Google returned no certificates")
	except Exception as e:
		frappe.cache.set_value(failed, "1", expires_in_sec=FETCH_FAILURE_SECONDS)
		raise TokenRejected(
			f"could not fetch Google's certificates ({type(e).__name__}); "
			f"not trying again for {FETCH_FAILURE_SECONDS} seconds"
		) from None
	frappe.cache.set_value(key, json.dumps(certs), expires_in_sec=3600)
	return certs


def _google_decode(token, **kwargs):
	from google.auth import jwt

	return jwt.decode(token, **kwargs)
