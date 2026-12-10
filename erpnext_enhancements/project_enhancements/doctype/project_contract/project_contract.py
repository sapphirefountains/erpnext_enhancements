"""Project Contract — a generated, revision-tracked agreement (Phase 4).

One document per issued agreement, typed by its **Contract Template**
(``template_key``: msa / sow / owner / rental / maintenance, the retained originals, and
since v1.808.0 the one-year Certificate of Warranty, ``warranty``). The printed
output is the template's Jinja HTML rendered over this document at print
time (``render_body()``, used by the "Project Contract" print format), so a
legal-text edit on the template flows into every not-yet-signed contract.

Reading it: :func:`get_contract_html` returns that same rendered agreement —
the full legal language with this contract's data filled in — for the
**Preview** button on the form (which renders the values on screen, unsaved
edits included, so the finished document can be read while it is being written)
and, until v1.783.0, for the Contracts tab on the Project and Customer forms.
:func:`get_contracts` still lists every contract belonging to a record
(agreements *and* the operational maintenance contracts beside them); since
v1.783.0 the **Contract** button on the Project's Scope tab and in the Customer
page head reads it on the press and opens the one contract in the Contract
Builder, or offers the list first.

Revision model (the meeting's estimate-revision convention, natively):
the doctype is **submittable** — Draft = editable working copy; Submit =
issued (data locked, ``status`` workflow continues via allow-on-submit:
Out for Signature → Signed, with ``signed_on``/``signed_by``); Cancel +
Amend = a new numbered revision (``revision`` increments, ``amended_from``
preserves the full lineage) — and ``track_changes`` keeps field-level
history while drafting.

Sequencing rule (per the Jun 9 follow-up): a **SOW** can only be created
under a **Signed** Master Subcontractor Agreement for the same Supplier —
:meth:`ProjectContract.validate_msa_gate` enforces it and stamps the MSA
effective date into the SOW header.

Generation: :func:`create_contract` (whitelisted) is called by the
"Generate Contract" buttons on Opportunity / Project / Supplier
(``public/js/contracts.js``); it prefils party, contacts, addresses,
description, value-stream phase selection, rental dates and equipment from
the source document, seeds the fixed phase/service-option rows, and returns
the new draft's name for routing.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, today

from erpnext_enhancements.feature_flags import throw_if_process_automation_disabled
from erpnext_enhancements.project_enhancements import contract_style, warranty_certificate
from erpnext_enhancements.utils.value_display import shown_if_stored_phone

# Series include the generation year (SF-OC-2026-0001); frappe keys the
# counter on the resolved prefix, so numbering restarts at 0001 each year.
SERIES_BY_KEY = {
	"msa": "SF-MSA-.YYYY.-.####",
	"sow": "SF-SOW-.YYYY.-.####",
	"owner": "SF-OC-.YYYY.-.####",
	"rental": "SF-RA-.YYYY.-.####",
	"maintenance": "SF-MAINT-.YYYY.-.####",
	# retained originals (Contract Comparison Report: no replacement in the
	# revised suite, still in active use)
	"nda": "SF-NDA-.YYYY.-.####",
	"architect": "SF-ARCH-.YYYY.-.####",
	"employee_contractor": "SF-EC-.YYYY.-.####",
	# The one-year Certificate of Warranty (v1.808.0). Signed by Sapphire only; see
	# project_enhancements/warranty_certificate.py.
	"warranty": "SF-WAR-.YYYY.-.####",
}

# Templates whose party type is fixed get it stamped from the template; "Any
# Party" templates (NDA, Employee-Contractor) let the user pick the
# counterparty's record type per contract (Customer / Supplier / Employee).
FLEXIBLE_PARTY = "Any Party"

OWNER_PHASES = [
	("design", "Phase 1 — Design & Engineering"),
	("construction", "Phase 2 — Construction & Installation"),
	("maintenance", "Phase 3 — Ongoing Maintenance"),
]

MAINTENANCE_OPTIONS = [
	("standard", "Standard Maintenance Plan"),
	("startup", "Seasonal Startup (Spring)"),
	("winterization", "Winterization (Fall)"),
	("package", "Seasonal Startup + Winterization Package"),
	("as_needed", "As-Needed / On-Call Service"),
]

# Per-option unit printed on the plan; standard's price seeds from the
# maintenance fee Item Price, as-needed from the hourly rate below, the rest
# are entered per contract.
MAINTENANCE_OPTION_UNITS = {
	"standard": "visit",
	"startup": "event",
	"winterization": "event",
	"package": "year",
	"as_needed": "hour",
}

# The as-needed hourly rate a new agreement starts from. $180 is what the
# Hardware / Salt Development agreement of 2026-09-30 quoted; editable per
# contract like every other price on the plan.
AS_NEEDED_DEFAULT_RATE = 180

# Visits per year by Project Contract visit_frequency (Custom/blank -> unknown).
VISITS_PER_YEAR = {"Weekly": 52, "Bi-Weekly": 26, "Monthly": 12, "Quarterly": 4}

# Value Stream name -> owner-contract phase key (preselects the checkboxes).
VALUE_STREAM_PHASE = {"Design": "design", "Build": "construction", "Service": "maintenance"}

# The Jun 9 meeting's scope model, mirrored on Opportunity AND Project:
# per value stream, "Customer Requests" (the customer's words, entered by
# Sales) and "Deliverables" (the internal breakdown, entered by PM/Design).
# (stream label, parent table fieldname, child column) pairs per stream.
SCOPE_STREAMS = [
	("Design", "custom_design_customer_requests", "design_customer_requests",
	 "custom_design_deliverables", "design_deliverables"),
	("Build", "custom_build_customer_requests", "build_customer_requests",
	 "custom_build_deliverables", "build_deliverables"),
	("Service", "custom_service_customer_requests", "service_customer_requests",
	 "custom_service_deliverables", "service_deliverables"),
	("Events", "custom_rent_customer_requests", "rent_customer_requests",
	 "custom_rent_deliverables", "rent_deliverables"),
]


class ProjectContract(Document):
	# NOTE on field access: every read in the validate/autoname path uses
	# ``self.get(...)`` rather than bare attributes. A NEW document arriving
	# from the desk omits every empty field (the client strips nulls before
	# POSTing), and BaseDocument raises AttributeError for unset attributes —
	# bare reads crashed the very first save from the UI (production report,
	# Jun 10: ``'ProjectContract' object has no attribute 'amended_from'``).
	def autoname(self):
		key = self.get("template_key") or frappe.db.get_value(
			"Contract Template", self.get("contract_template"), "template_key"
		)
		series = SERIES_BY_KEY.get(key)
		if not series:
			frappe.throw(_("Unknown contract template key: {0}").format(key))
		self.naming_series = series
		from frappe.model.naming import make_autoname

		self.name = make_autoname(series + ".", doc=self)

	def onload(self):
		# The "Signed copy" button (v1.744.0) opens what this finds in the click itself; a
		# window opened after a round trip is one popup blockers stop. See signed_copy.py.
		if self.get("status") == "Signed":
			from erpnext_enhancements.project_enhancements.signed_copy import signed_copy

			self.set_onload("signed_copy", signed_copy(self))

	def validate(self):
		self._fetch_template_props()
		if self.get("template_key") in PLAN_OPTION_KEYS and not self.get("docstatus"):
			_ensure_maintenance_options(self)
		self._resolve_party_display()
		self._stamp_revision()
		self.validate_msa_gate()
		self._compute_totals()
		self._compute_warranty_term()
		self._date_certificate_signed_here()
		template_title = (
			frappe.db.get_value("Contract Template", self.get("contract_template"), "title")
			or self.get("template_key")
			or ""
		)
		self.title = f"{template_title}: {self.get('party_display') or self.get('party') or ''}"

	def _fetch_template_props(self):
		if not self.get("contract_template"):
			return
		template_key, template_party_type = frappe.db.get_value(
			"Contract Template", self.contract_template, ["template_key", "party_type"]
		)
		self.template_key = template_key
		if template_party_type != FLEXIBLE_PARTY:
			self.party_type = template_party_type
		elif not self.get("party_type"):
			frappe.throw(
				_("Select the Party Type (Customer / Supplier / Employee) for this agreement."),
				title=_("Party Type Required"),
			)

	def _resolve_party_display(self):
		if not self.get("party"):
			return
		name_field = {
			"Customer": "customer_name",
			"Supplier": "supplier_name",
			"Employee": "employee_name",
		}.get(self.get("party_type"))
		if name_field:
			self.party_display = (
				frappe.db.get_value(self.party_type, self.party, name_field) or self.party
			)

	def _stamp_revision(self):
		if self.get("amended_from") and not cint(self.get("revision")):
			self.revision = cint(frappe.db.get_value("Project Contract", self.amended_from, "revision")) + 1

	def validate_msa_gate(self):
		"""SOWs (and any template flagged requires_msa) need a Signed MSA for the party."""
		if not self.get("contract_template"):
			return
		if not cint(frappe.db.get_value("Contract Template", self.contract_template, "requires_msa")):
			return
		msa = None
		if self.get("msa_contract"):
			msa = frappe.db.get_value(
				"Project Contract",
				self.msa_contract,
				["name", "party", "status", "docstatus", "signed_on", "contract_date", "template_key"],
				as_dict=True,
			)
		if not msa or msa.template_key != "msa":
			frappe.throw(
				_("Select the Master Subcontractor Agreement this SOW is issued under."),
				title=_("MSA Required"),
			)
		if msa.party != self.get("party"):
			frappe.throw(
				_("MSA {0} belongs to {1}, not {2}.").format(msa.name, msa.party, self.get("party")),
				title=_("MSA Mismatch"),
			)
		if msa.docstatus != 1 or msa.status != "Signed":
			frappe.throw(
				_(
					"MSA {0} is not signed yet (status: {1}). Complete and sign the Master "
					"Subcontractor Agreement before issuing a Statement of Work."
				).format(msa.name, msa.status),
				title=_("MSA Not Signed"),
			)
		self.msa_effective_date = msa.signed_on or msa.contract_date

	def _compute_totals(self):
		self.milestones_total = sum(flt(row.amount) for row in (self.get("milestones") or []))

		if self.get("template_key") == "owner":
			included = [row for row in (self.get("phases") or []) if cint(row.included)]
			self.total_contract_value = sum(flt(row.fee) for row in included)
			self.total_due_at_signing = sum(flt(row.retainer) for row in included)
			self.total_design_fee = (
				flt(self.get("concept_design_fee"))
				+ flt(self.get("design_development_fee"))
				+ flt(self.get("construction_documents_fee"))
			)
			# §4.2 prints the same plan menu as the maintenance agreement, so §4.3's Annual
			# Maintenance Fee derives the same way, and a typed-in fee is kept the same way.
			self._compute_maintenance_annual_fee()
		elif self.get("template_key") == "rental":
			self.total_rental_amount = (
				flt(self.get("base_rental_fee"))
				+ flt(self.get("delivery_setup_fee"))
				+ flt(self.get("pickup_removal_fee"))
				+ flt(self.get("chemicals_fee"))
				+ flt(self.get("other_fee"))
			)
			self.total_due_at_signing = self.total_rental_amount + flt(self.get("security_deposit"))
		elif self.get("template_key") == "maintenance":
			self.total_due_at_signing = flt(self.get("maintenance_deposit"))
			self._compute_maintenance_annual_fee()

	def _compute_warranty_term(self):
		"""A Certificate of Warranty ends one year after its start date; nobody types the end.

		The start is the certificate's "Work Completed or Material Supplied by Sapphire on"
		date. With no start there is no end, so a cleared date clears it too. Other contract
		types are left alone.
		"""
		if self.get("template_key") != warranty_certificate.TEMPLATE_KEY:
			return
		self.warranty_end_date = warranty_certificate.warranty_end_date(self.get("warranty_start_date"))

	def _date_certificate_signed_here(self):
		"""A certificate signed by issuing it is dated the day Sapphire signed: today, unless an
		earlier day is entered in *Signed for Sapphire on*. Never later than today.

		The certificate's *Date* line sits beside *By* and *Its*: it says when Sapphire signed.
		When the signature is a typed name set by pressing a button, that is the day the button
		was pressed, so by default every save of the draft and the issue itself set
		``contract_date`` to today, the field is read-only on the form and in the builder
		(``read_only_depends_on``), and ``_sign_for_sapphire`` records the same day as
		``signed_on``. A certificate for work finished earlier needs no back-dating for that: the
		earlier date is the *Work Completed* date, which stays editable.

		Some signatures are older than the form that records them: a warranty agreed and signed
		before the certificate existed in ERPNext (SF-WAR-2026-0002, signed 2026-03-02 and issued
		2026-12-10). For those the day goes in ``warranty_signed_on``, a field of its own rather
		than an editable Contract Date, so the earlier day is a deliberate entry the issuer sees
		on the draft before pressing Sign and issue, and the timeline note still says who issued
		it and on what day (``_sign_for_sapphire``). A future day is refused: nobody has signed
		on it yet. (v1.898.3)

		With no signer named the certificate is signed in ink, and its date is typed as on any
		paper contract: left alone here. ``validate`` runs on a draft's save and on submit, never
		after, so an issued certificate's date does not move.
		"""
		if not warranty_certificate.is_one_sided(self.get("template_key")):
			return
		if not (self.get("warranty_signer") or "").strip():
			return
		self.contract_date = self._certificate_signed_on()

	def _certificate_signed_on(self):
		"""The day a certificate signed for Sapphire carries, as ``YYYY-MM-DD``.

		Today, or the earlier day in ``warranty_signed_on``. A Date field arrives as a string from
		the form and as a ``datetime.date`` once loaded, so both are read as their ISO text, which
		compares in date order."""
		earlier = str(self.get("warranty_signed_on") or "")[:10]
		if not earlier:
			return today()
		if earlier > today():
			frappe.throw(
				_("Signed for Sapphire on cannot be later than today. Leave it empty to sign today."),
				title=_("Date Not Reached"),
			)
		return earlier

	def _compute_maintenance_annual_fee(self):
		"""Auto-fill Annual Maintenance Fee from the included, priced options.

		Fills the field while it is blank or still holds the value the previous
		inputs auto-derived (compared at currency precision) — a manual override
		is never clobbered. When the total is not computable (a per-visit
		Standard plan on a Custom/blank frequency) it clears the field to a
		fillable blank rather than printing an understated or stale number.
		"""
		current = flt(self.get("annual_maintenance_fee"))
		derivable = not current
		if not derivable:
			before = self.get_doc_before_save()
			if before is not None:
				prev = _annualize_options(before.get("service_options"), before.get("visit_frequency"))
				derivable = prev is not None and flt(current, 2) == flt(prev, 2)
		if not derivable:
			return
		computed = _annualize_options(self.get("service_options"), self.get("visit_frequency"))
		self.annual_maintenance_fee = computed if computed is not None else 0

	def on_submit(self):
		# db_set, not a plain assignment: v16's _save writes the row (db_update) BEFORE
		# run_post_save_methods calls on_submit, so an assignment here never reached the
		# database. Every issued contract sat at "Draft" until a link was sent, which kept
		# it out of the builder's "Waiting for a signature" list and made the builder's
		# own Sign & execute (issue, then sign, in one request) refuse it as unsignable.
		if self.get("status") != "Draft":
			return
		if self._sign_for_sapphire():
			return
		self.db_set("status", "Out for Signature", update_modified=False)

	def _sign_for_sapphire(self):
		"""Issuing a Certificate of Warranty with a signer named is Sapphire signing it.

		Only Sapphire signs a certificate (``warranty_certificate.ONE_SIDED_KEYS``), so there is
		nobody to send it to: with a name in *Signed for Sapphire by*, the issue itself moves it
		to Signed, records that name and today as who signed and when, and freezes the copy as
		issued, so a later edit to the template cannot change what was given to a customer. With no name it prints blank By and Its lines for ink and waits at Out for
		Signature for Mark as Signed, exactly as a paper contract does. Returns whether it signed.

		Only a Contract Manager or System Manager can submit, so only they can sign this way; the
		timeline says who pressed the button, because the name on the By line is typed.
		"""
		if not warranty_certificate.is_one_sided(self.get("template_key")):
			return False
		signer = (self.get("warranty_signer") or "").strip()
		if not signer:
			return False
		# The same day _date_certificate_signed_here has just put in contract_date (today, or the
		# earlier day in Signed for Sapphire on), so the Date line and signed_on always agree.
		signed_on = self._certificate_signed_on()
		self.db_set({"status": "Signed", "signed_by": signer, "signed_on": signed_on}, update_modified=False)
		self.freeze_executed_copy()
		try:
			title = (self.get("warranty_signer_title") or "").strip()
			issuer = frappe.utils.escape_html(frappe.utils.get_fullname(frappe.session.user))
			as_signer = frappe.utils.escape_html(f"{signer}, {title}" if title else signer)
			if signed_on == today():
				note = _("Issued by {0}. Signed for Sapphire Fountains, LLC as {1}.").format(
					issuer, as_signer
				)
			else:
				# An earlier signature recorded today: the note keeps both days, so the
				# timeline says when the button was pressed whatever the Date line reads.
				note = _(
					"Issued by {0} on {1}. Signed for Sapphire Fountains, LLC as {2}, dated {3}."
				).format(
					issuer,
					frappe.utils.formatdate(today(), "MMMM d, yyyy"),
					as_signer,
					frappe.utils.formatdate(signed_on, "MMMM d, yyyy"),
				)
			self.add_comment("Info", note)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Project Contract: certificate issue comment failed")
		return True

	def before_cancel(self):
		"""A cancelled contract is Void, set here because ``on_cancel`` is too late to store it.

		Frappe 16 writes the row before it runs ``on_cancel`` (``Document._save``: ``db_update``,
		then ``run_post_save_methods``), and ``validate`` does not run on a cancel at all. So the
		``self.status = "Void"`` that lived in ``on_cancel`` never reached the database: the first
		contract ever cancelled on prod, SF-WAR-2026-0002 on 2026-12-10, still read "Signed",
		kept its "Signed copy" button, and its Version row recorded a change to Void that the
		table never got (v1.898.2). ``before_cancel`` runs before the write, so a plain
		assignment is stored and the Version row tells the truth.
		"""
		self.status = "Void"

	def on_cancel(self):
		self._void_live_signature_requests()

	def before_update_after_submit(self):
		"""Only a Contract Manager (or System Manager) changes how an issued contract stands.

		Defence in depth. Frappe 16 already needs ``submit`` for an update after submit
		(``Document.check_docstatus_transition``), and since v1.615.0 only these two roles hold it
		on Project Contract, so DocPerm alone stops "Mark as Signed" (status, signed by, signed on)
		for anyone who builds drafts. What this adds is the case DocPerm does not: a user given
		``submit`` on one contract through a document Share. Online signing sets
		``frappe.flags.esign_executing`` and runs as whoever signed, so it is not stopped.
		"""
		if frappe.flags.get("esign_executing"):
			return
		if not [field for field in ("status", "signed_by", "signed_on") if self.has_value_changed(field)]:
			return
		if set(frappe.get_roles()) & {"System Manager", "Contract Manager"}:
			return
		frappe.throw(
			_("Only a Contract Manager can mark a contract signed or change how it stands."),
			frappe.PermissionError,
		)

	def on_update_after_submit(self):
		"""Retire any live signing link once the contract is Signed.

		Signing online already leaves its own request at ``Signed``, so this exists
		for the paper route: "Mark as Signed" flips the status and would otherwise
		leave a request sitting at ``Sent``, which the reminder sweep would keep
		chasing and eventually report as "we sent every reminder and it is still
		unsigned" about an agreement that was signed a fortnight ago.

		``_void_live_signature_requests`` only touches Sent/Viewed rows, so the
		e-signature path is unaffected.
		"""
		if self.get("status") == "Signed":
			self._void_live_signature_requests()
			self.freeze_executed_copy()

	def freeze_executed_copy(self):
		"""Store the agreement as it reads now, for a contract signed on paper.

		An e-signed contract already has its executed instrument on its Contract Signature
		Request. One recorded with "Mark as Signed" had none, so it re-rendered from the live,
		site-editable template on every print, and a template change rewrote what a signed
		contract said. The review of v1.611.0 found the one this would have hit on prod:
		SF-MAINT-2026-0001, marked signed on paper on 2026-08-03, whose reprint would have
		gained the 2026-10-13 terms. ``update_maintenance_agreement_terms`` freezes contracts
		like it before it swaps the template. Never raises: this runs inside the save that marks
		the contract signed.
		"""
		try:
			if self.get("executed_html") or _signed_request_html(self.get("name")):
				return
			self.db_set("executed_html", self.render_body(), update_modified=False)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Project Contract: freezing the executed copy failed")

	def _void_live_signature_requests(self):
		"""Kill any signing link still in flight.

		A customer must never be able to execute an agreement that has been voided
		or superseded by an amendment, and a link left live after a paper signature
		is a request the reminder sweep would keep chasing. The token is cleared as
		well as the status, so the link stops resolving immediately rather than
		waiting for the daily expiry sweep.

		Only Sent/Viewed rows are touched, so a request that executed the contract
		itself keeps its own record. Best-effort: neither a cancel nor a status
		change must fail over this.
		"""
		try:
			live = frappe.get_all(
				"Contract Signature Request",
				filters={"project_contract": self.get("name"), "status": ["in", ["Sent", "Viewed"]]},
				pluck="name",
			)
			for name in live:
				frappe.db.set_value(
					"Contract Signature Request",
					name,
					{
						"status": "Void",
						"token_hash": None,
						"voided_on": frappe.utils.now_datetime(),
						"voided_by": frappe.session.user,
						"void_reason": _("Contract cancelled or amended."),
					},
					update_modified=False,
				)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Project Contract: voiding signature requests failed")

	def executed_body(self):
		"""The document to print: the executed instrument if signed, else a live render.

		Once a contract has been signed electronically the stored
		``agreement_html`` on its Contract Signature Request is the executed
		instrument — the agreement as the customer saw it, with their signature in
		place and the completion certificate appended. Printing that rather than
		re-rendering means the desk print, the customer's emailed copy and the PDF
		attached to the contract are one identical document, and a later edit to
		the (site-editable) Contract Template can never change what a signed
		contract says.

		Falls back to :meth:`render_body` for unsigned contracts and for anything
		signed on paper.
		"""
		return _executed_html(self.get("name")) or self.render_body()

	def render_body(self):
		"""Rendered agreement HTML — called by the 'Project Contract' print format."""
		body = frappe.db.get_value("Contract Template", self.get("contract_template"), "body")
		if not body:
			frappe.throw(_("Contract Template {0} has no body.").format(self.get("contract_template")))
		return frappe.render_template(body, _render_context(self, body))

	# The branded chrome, called by name from the print format's Jinja — whose
	# only scope variable is `doc`, so it cannot reach contract_style directly.
	# Kept outside executed_body() on purpose: chrome that lived inside the body
	# would be baked into the signed snapshot and could never reach a contract
	# signed before it existed. See project_enhancements/contract_style.py.

	def letterhead_html(self):
		"""The stripe-and-wordmark header that opens the printed agreement, coloured
		for this contract's pillar (by its template)."""
		return contract_style.letterhead_html(contract_style.pillar_for(self), contract_style.eyebrow_for(self))

	def footer_html(self):
		"""The running footer (contract number, page numbers). PDF only."""
		return contract_style.footer_html(self)


def _executed_html(name):
	"""The stored executed instrument for a contract, or None.

	The e-signed copy on its Contract Signature Request, else the copy frozen when it was
	marked signed on paper (``executed_html``, v1.611.0).

	Never raises — every caller is on a read path (print, preview, the Project
	form's Contracts tab) and none of them may 500 because an evidence lookup
	hiccupped; they fall back to a live render of the template instead.
	"""
	if not name:
		return None
	signed = _signed_request_html(name)
	if signed:
		return signed
	try:
		return frappe.db.get_value("Project Contract", name, "executed_html") or None
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Project Contract: paper executed copy lookup failed")
		return None


def _signed_request_html(name):
	"""The e-signed executed instrument (the Signed request's ``agreement_html``), or None."""
	if not name:
		return None
	try:
		return (
			frappe.db.get_value(
				"Contract Signature Request",
				{"project_contract": name, "status": "Signed"},
				"agreement_html",
				order_by="signed_on desc",
			)
			or None
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Project Contract: executed body lookup failed")
		return None


# ---------------------------------------------------------------------------
# Render helpers (passed into the template context)
# ---------------------------------------------------------------------------


def _blank(width=30):
	return f'<span class="ct-blank">{"&nbsp;" * width}</span>'


def _val(html):
	"""A filled-in value, marked so the print sets it bold, as typed entries are in the Word
	agreements: the reader can tell what this contract says from what every contract says."""
	return f'<span class="ct-val">{html}</span>'


def _fill(value, width=30):
	"""A value, or a fillable blank line when empty — paper fallback stays usable."""
	if value in (None, ""):
		return _blank(width)
	# A phone stored +18015550100 (form kit P2-B) prints (801) 555-0100; nothing else changes.
	return _val(frappe.utils.escape_html(str(shown_if_stored_phone(value))))


def _cb(checked):
	return '<span class="ct-cb">&#9746;</span>' if checked else '<span class="ct-cb">&#9744;</span>'


def _money(value, width=14):
	if value in (None, "", 0):
		return _blank(width)
	return _val(
		frappe.utils.fmt_money(flt(value), currency=frappe.defaults.get_global_default("currency") or "USD")
	)


def _dt(value, width=18):
	if not value:
		return _blank(width)
	return _val(frappe.utils.formatdate(value))


def _long_date(value):
	"""A date written out ("November 12, 2026") for a line that is already ruled, or a space.

	The Certificate of Warranty rules its own lines (``ct-warranty-line``), so an empty date is
	an empty line rather than ``blank()``'s second rule under it. Written out in full
	because a certificate goes to people outside the company, who cannot know whether
	03-04-2027 is March or April.
	"""
	if not value:
		return "&nbsp;"
	try:
		return _val(frappe.utils.escape_html(frappe.utils.formatdate(value, "MMMM d, yyyy")))
	except Exception:
		return _val(frappe.utils.escape_html(str(value)))


def _multiline(value, width=80, lines=3):
	"""Long-text value, or several blank writing lines."""
	if value:
		return _val(frappe.utils.escape_html(str(value)).replace("\n", "<br>"))
	return "<br>".join(_blank(width) for _ in range(lines))


def _qty(value):
	"""A count for the prose ("1", "1.5"), or None so ``fill()`` prints a blank line."""
	if value in (None, "") or not flt(value):
		return None
	number = flt(value)
	return str(int(number)) if number == int(number) else f"{number:g}"


def _pct(value, width=6):
	"""``12%`` (or ``12.5%``); a blank line followed by % when there is no figure."""
	text = _qty(value)
	return f"{text}%" if text else f"{_blank(width)}%"


def _render_context(doc, body=None):
	"""``body`` is the template being rendered: the Service Fee reaches only a body that prints it."""
	from erpnext_enhancements.project_enhancements.contract_summary import summary_html
	from erpnext_enhancements.project_enhancements.esign.initials import (
		INITIALS_CAPTIONS,
		initial_markup,
		signed_initials,
	)
	from erpnext_enhancements.project_enhancements.esign.render import (
		signature_markup,
		signed_signature_for,
		typed_signature,
	)
	from erpnext_enhancements.project_enhancements.maintenance_fee import period_fee_for, template_prints_fee

	phases = {row.phase_key: row for row in (doc.get("phases") or [])}
	options = {row.option_key: row for row in (doc.get("service_options") or [])}

	# Resolved once — the SIGNATURES block calls sig() several times per render.
	# When the contract has no signature (the paper flow, and every unsigned
	# contract) sig() returns exactly what blank() does, so existing output is
	# unchanged.
	signature = signed_signature_for(doc)
	initials = signed_initials(signature)
	# The Service Fee per month/quarter/year (v1.724.0): the linked maintenance contract's
	# Recurring Amount, else the Annual Fee split, else None and the line is left out. Only for a
	# body that prints the line, so the summary's row cannot run ahead of a template still waiting
	# on a signing link (refresh_maintenance_agreement_fee_line).
	fee = (
		period_fee_for(doc)
		if doc.get("template_key") == "maintenance" and template_prints_fee(body)
		else None
	)

	def _sig(party="client", width=30):
		markup = signature_markup(signature, party=party, width=width, blank=_blank)
		if doc.flags.get("contract_preview") and not signature:
			# Only on a preview (``_preview_doc``), never the snapshot a signer is sent or a
			# print: marks the line so the Contract Builder can show the client's signature
			# on it as it is captured. Leaves execution's drift check comparing like with like.
			return f'<span class="ct-sig-line" data-sig="{frappe.utils.escape_html(str(party))}">{markup}</span>'
		return markup

	def _initial(key, label=""):
		# The client's initials beside a clause that matters (§3.3, §4.3, §9.2 …): each one
		# drawn separately on the signing page, printed in place once signed, and a blank
		# box on paper. See esign/initials.py.
		return initial_markup(
			initials, key, label, caption=INITIALS_CAPTIONS.get(doc.get("template_key") or "")
		)

	def _sapphire_sig():
		# The Certificate of Warranty's By line. Only Sapphire signs a certificate, and issuing
		# it with a signer named is the signature (ProjectContract._sign_for_sapphire), so the
		# name is set in the signature face only once it is issued. A draft, a cancelled
		# certificate and one left for ink print an empty line. Deliberately not sig(): a
		# template with sig( in it can be sent to a customer to sign.
		signer = (doc.get("warranty_signer") or "").strip()
		if signer and cint(doc.get("docstatus")) == 1:
			return typed_signature(signer)
		return "&nbsp;"

	def _summary():
		# "What you are agreeing to, in short": this contract's own terms in plain words,
		# placed by the template after its title. See contract_summary.py.
		return summary_html(doc, period_fee=fee)

	return {
		"doc": doc,
		"fill": _fill,
		"blank": _blank,
		"cb": _cb,
		"money": _money,
		"dt": _dt,
		"multiline": _multiline,
		"long_date": _long_date,
		"sapphire_sig": _sapphire_sig,
		# The Certificate of Warranty holds to one page: a long project name or address picks a
		# tighter layout step (warranty_certificate.fit_level). "" for anything of ordinary length.
		"warranty_fit": warranty_certificate.fit_class(doc.get("project_title"), doc.get("site_address")),
		"qty": _qty,
		"pct": _pct,
		"sig": _sig,
		"initial": _initial,
		"summary": _summary,
		# The countersignature (recorded, never required) lives on the signature
		# record, not the contract — templates read it from here. Always a dict,
		# so an unsigned render resolves to empty values and prints blanks.
		"signature": signature or frappe._dict(),
		"phases": phases,
		"service_options": options,
		"period_fee": fee,
		# WI-075 sub-phase L. The hold points this project actually contracted for, so §9.4
		# prints the rows a system can later ask about instead of six checkboxes nobody ticks.
		# Resolved at RENDER time on purpose: the rendered body becomes `agreement_html` when
		# the contract is signed, so the signed instrument captures the hold points as they
		# stood that day and no later scope edit can change what was signed.
		"hold_points": _hold_points(doc),
		"frappe": frappe._dict(utils=frappe.utils),
	}


def _hold_points(doc):
	"""Hold-point acceptance criteria from the project's locked Scope of Work.

	Empty when there is no locked scope, which is the common case today — and the template falls
	back to its manual checkboxes rather than printing an empty table, because a Statement of
	Work for a project with no Scope of Work is still a real Statement of Work.

	Never raises: this is a render path, and a contract that will not print because an evidence
	lookup hiccupped is worse than one printing the older wording.
	"""
	project = doc.get("project")
	if not project or not frappe.db.exists("DocType", "Project Scope of Work"):
		return []
	try:
		scope = frappe.get_all(
			"Project Scope of Work",
			filters={"project": project, "docstatus": 1},
			pluck="name",
			limit=1,
		)
		if not scope:
			return []
		rows = frappe.get_all(
			"Scope Acceptance Criterion",
			filters={"parent": scope[0], "parenttype": "Project Scope of Work", "is_hold_point": 1},
			fields=["criterion", "pass_standard", "verification_method", "responsible_party",
					"stage", "criterion_key"],
			order_by="idx asc",
			ignore_permissions=True,
		)
		return rows
	except Exception:
		return []

def _compose_scope(source):
	"""SOW scope HTML from a source doc's request/deliverable scope tables.

	Walks the four value streams (Design/Build/Service/Events); for each stream
	with content, emits the Customer Requests (the customer's ask, verbatim)
	and the Deliverables (the PM/Design breakdown — PRO-0204 Step 6) as
	lists. Streams with no rows are omitted entirely.
	"""

	def lines(table_field, column):
		rows = source.get(table_field) or []
		texts = []
		for row in rows:
			text = (row.get(column) or "").strip()
			if text:
				texts.append(frappe.utils.escape_html(text).replace("\n", "<br>"))
		return texts

	sections = []
	for label, req_field, req_col, del_field, del_col in SCOPE_STREAMS:
		requests = lines(req_field, req_col)
		deliverables = lines(del_field, del_col)
		if not requests and not deliverables:
			continue
		part = [f"<h4>{label}</h4>"]
		if requests:
			part.append(
				"<p><b>Customer Requests</b></p><ul>"
				+ "".join(f"<li>{text}</li>" for text in requests)
				+ "</ul>"
			)
		if deliverables:
			part.append(
				"<p><b>Deliverables</b></p><ul>"
				+ "".join(f"<li>{text}</li>" for text in deliverables)
				+ "</ul>"
			)
		sections.append("".join(part))
	return "".join(sections)


@frappe.whitelist()
def compose_scope_of_work(source_doctype, source_name):
	"""Scope HTML for an SOW from a Project or Opportunity (form button / auto-pull).

	"Depending on which stage the contract is in": the form pulls from the
	linked Project once one exists, else from the Opportunity — both carry
	the same scope tables.
	"""
	if source_doctype not in ("Opportunity", "Project"):
		frappe.throw(_("Scope can only be pulled from an Opportunity or a Project."))
	source = frappe.get_doc(source_doctype, source_name)
	source.check_permission("read")
	return _compose_scope(source)


# ---------------------------------------------------------------------------
# Reading the agreement (form preview + the Project form's Contracts tab)
# ---------------------------------------------------------------------------

PRINT_FORMAT = "Project Contract Print"

# The one figure worth showing per agreement type in the Contracts list; each
# is computed by _compute_totals. Types with no single headline number (MSA,
# NDA, architect, employee-contractor) are absent and print no amount.
CONTRACT_VALUE_FIELD = {
	"owner": ("total_contract_value", "Contract Value"),
	"rental": ("total_rental_amount", "Rental Total"),
	"maintenance": ("annual_maintenance_fee", "Annual Fee"),
	"sow": ("not_to_exceed", "Not to Exceed"),
}


def _contract_css():
	"""The print format's CSS, so screen and paper render the same document.

	Read from the Print Format record rather than duplicated in JS: a site edit
	to the print styling reaches the on-screen viewer too, and the two can never
	drift into showing the customer's agreement two different ways.
	"""
	try:
		return frappe.db.get_value("Print Format", PRINT_FORMAT, "css") or ""
	except Exception:
		return ""


def _preview_doc(payload):
	"""A Project Contract built from the form's current values — never saved.

	The doctype is forced, so the endpoint cannot be talked into instantiating
	something else, and the agreement's language always comes from a site-owned
	Contract Template — never from the payload.
	"""
	if isinstance(payload, str):
		try:
			payload = frappe.parse_json(payload)
		except Exception:
			payload = None
	if not isinstance(payload, dict):
		frappe.throw(_("Could not read the contract to preview."))
	payload = dict(payload)
	payload["doctype"] = "Project Contract"
	doc = frappe.get_doc(payload)
	doc.flags.contract_preview = True

	# template_key is stamped on save, so a draft whose Contract Type was just
	# changed still carries the old one — and it picks the template's whole
	# layout. Resolved here directly rather than through _fetch_template_props,
	# which throws for an unset party type: a preview must render a half-filled
	# draft, not refuse it.
	if doc.get("contract_template"):
		doc.template_key = (
			frappe.db.get_value("Contract Template", doc.contract_template, "template_key")
			or doc.get("template_key")
		)

	# Totals and the party's display name are also stamped on save, so an
	# unsaved draft still carries the previous save's numbers (or none at all).
	# Redoing them here is what makes the preview show what the agreement WILL
	# say — the whole point of reading it before saving.
	messages = list(getattr(frappe.local, "message_log", None) or [])
	for step in (doc._resolve_party_display, doc._compute_totals):
		try:
			step()
		except Exception:
			continue
	# Nothing a swallowed step queued may reach the client: the preview
	# succeeded, and popping a validation complaint over a rendered agreement
	# would misreport what happened.
	frappe.local.message_log = messages
	return doc


@frappe.whitelist()
def get_contract_html(name=None, doc=None):
	"""The complete agreement — the template's language with this data filled in.

	Two callers, one renderer:

	* the **Preview** button on the Project Contract form passes ``doc`` (the
	  form's current values, unsaved edits and brand-new drafts included), so
	  the whole agreement can be read while it is being filled in rather than
	  saved-and-printed to find out what it says;
	* the **Contracts tab** on the Project form passes ``name``.

	A signed contract returns its executed instrument — the document the
	customer actually signed — rather than a fresh render, exactly as the print
	format does; ``executed`` says which one came back. The CSS travels with the
	HTML (see :func:`_contract_css`) so the viewer and the printed PDF are the
	same document, and the returned HTML carries the same branded chrome the
	print format wraps around it (``contract_style.wrap``) — the letterhead is
	part of the document, not a print-only flourish.
	"""
	if doc:
		contract = _preview_doc(doc)
	elif name:
		contract = frappe.get_doc("Project Contract", name)
	else:
		frappe.throw(_("Nothing to show: pass a contract name or a document to render."))

	contract.check_permission("read")

	if not contract.get("contract_template"):
		frappe.throw(
			_("Choose a Contract Type first — the agreement's language comes from its template."),
			title=_("No Contract Type"),
		)

	executed = _executed_html(contract.get("name"))
	return {
		"name": contract.get("name"),
		"title": contract.get("title") or contract.get("name"),
		"html": contract_style.wrap(executed or contract.render_body(), contract),
		"css": _contract_css(),
		"executed": 1 if executed else 0,
	}


# How each host form finds the contracts that belong to it. A Project owns the
# agreements issued on the job; a Customer owns the ones they are a party to.
CONTRACT_SOURCES = {
	"Project": {
		"Project Contract": lambda name: {"project": name},
		"Sapphire Maintenance Contract": lambda name: {"project": name},
	},
	"Customer": {
		# Only agreements this customer is actually a party to — a subcontractor
		# SOW issued on their job is our commitment to a supplier, not theirs.
		"Project Contract": lambda name: {"party_type": "Customer", "party": name},
		"Sapphire Maintenance Contract": lambda name: {"customer": name},
	},
}


@frappe.whitelist()
def get_contracts(source_doctype, source_name):
	"""Every contract belonging to a Project or a Customer — the Contract button's picker.

	(The Contracts tab this fed from v1.181.0 is gone since v1.783.0; the button at the top of the
	Project's Scope tab and in the Customer page head asks this on the press and opens the one
	contract, or offers the list.)

	Two kinds of document, deliberately in one list, because "my contracts" is
	one question:

	* **Project Contract** — the signed agreement, carrying the legal language.
	  Opens in place to its full text.
	* **Sapphire Maintenance Contract** — the operational schedule (visits,
	  features, billing). It carries no legal language of its own; when it was
	  mapped from a signed Maintenance Services Agreement it points at one, and
	  the row opens *that* agreement. When it was created directly, the row says
	  so rather than pretending an agreement exists.

	Metadata only — each body is fetched by :func:`get_contract_html` when the
	reader opens a row, so a busy customer still lists in a few small batched
	queries, none of them per row. The same goes for the row's *Signed copy*
	button (``signed_copy_of``, v1.745.0): the row names the Signed contract to
	open, and what it opens is resolved by ``signed_copy.get_signed_copy`` on
	click, never here.

	Permission-filtered via ``get_list``; a doctype the user cannot read is
	skipped rather than raising, because this tab is an aside on someone else's
	form, not a page they asked for.
	"""
	sources = CONTRACT_SOURCES.get(source_doctype)
	if not sources:
		frappe.throw(_("Contracts cannot be listed for {0}.").format(_(source_doctype)))
	frappe.get_doc(source_doctype, source_name).check_permission("read")

	rows = _project_contract_rows(sources["Project Contract"](source_name))
	rows += _maintenance_contract_rows(sources["Sapphire Maintenance Contract"](source_name))
	# Newest first across both kinds; undated drafts sort last rather than first.
	rows.sort(key=lambda row: (row.get("sort_date") or "", row.get("name") or ""), reverse=True)
	return rows


def _project_contract_rows(filters):
	if not frappe.has_permission("Project Contract", "read"):
		return []

	rows = frappe.get_list(
		"Project Contract",
		filters=filters,
		fields=[
			"name",
			"template_key",
			"contract_template",
			"status",
			"docstatus",
			"party",
			"party_type",
			"party_display",
			"contract_date",
			"signed_on",
			"revision",
			"amended_from",
			*[field for field, _label in CONTRACT_VALUE_FIELD.values()],
		],
		order_by="contract_date desc, creation desc",
	)
	if not rows:
		return []

	titles = dict(
		frappe.get_all(
			"Contract Template",
			filters={"name": ["in", list({row.contract_template for row in rows if row.contract_template})]},
			fields=["name", "title"],
			as_list=True,
		)
	)
	# Which of these carry an executed instrument — one query, so the list can
	# say "signed copy on file" without rendering a single body.
	signed = set()
	try:
		signed = {
			row.project_contract
			for row in frappe.get_all(
				"Contract Signature Request",
				filters={"project_contract": ["in", [row.name for row in rows]], "status": "Signed"},
				fields=["project_contract"],
			)
		}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Project Contract: signed-request lookup failed")

	for row in rows:
		field, label = CONTRACT_VALUE_FIELD.get(row.template_key, (None, None))
		row.value = flt(row.get(field)) if field else 0
		row.value_label = _(label) if label else None
		row.type_label = titles.get(row.contract_template) or row.contract_template
		row.executed = 1 if row.name in signed else 0
		# Subcontractor paper (MSA/SOW) is listed alongside the customer's
		# agreements but grouped apart — they are commitments in opposite
		# directions and reading them as one list invites a costly mix-up.
		row.is_subcontract = 1 if row.party_type == "Supplier" else 0
		row.doctype_name = "Project Contract"
		row.readable = 1  # has legal language of its own
		# Signed copy: the form's and the list's condition, the status. Not
		# `executed`, which only an e-signature sets: a contract signed on paper
		# still has a scan or a frozen copy to show.
		row.signed_copy_of = row.name if row.status == "Signed" else None
		row.sort_date = str(row.get("contract_date") or "")
	return rows


def _maintenance_contract_rows(filters):
	"""The operational maintenance contracts — schedule, not legal language.

	Listed beside the agreements because "what maintenance are we committed to
	on this job" is answered by this document, not by the signed agreement. Its
	``project_contract`` link (when it has one) is what the row opens, and when
	that agreement is Signed the row offers its Signed copy, as the maintenance
	contract's own form does beside View Agreement.
	"""
	if not frappe.db.exists("DocType", "Sapphire Maintenance Contract"):
		return []
	if not frappe.has_permission("Sapphire Maintenance Contract", "read"):
		return []

	rows = frappe.get_list(
		"Sapphire Maintenance Contract",
		filters=filters,
		fields=[
			"name",
			"status",
			"docstatus",
			"customer",
			"project",
			"project_contract",
			"start_date",
			"end_date",
			"default_frequency",
			"invoicing_frequency",
			"recurring_amount",
		],
		order_by="start_date desc, creation desc",
	)
	agreement_status = _agreement_statuses({row.project_contract for row in rows if row.project_contract})
	for row in rows:
		row.doctype_name = "Sapphire Maintenance Contract"
		row.type_label = _("Maintenance Contract (operational)")
		row.party_display = row.customer
		row.value = flt(row.get("recurring_amount"))
		row.value_label = _("Recurring") if row.value else None
		row.is_subcontract = 0
		# The agreement it was mapped from, if any: that is what the row opens.
		# Without one there is nothing to read, and the row says so rather than
		# rendering legal text nobody signed.
		row.agreement = row.project_contract
		row.readable = 1 if row.project_contract else 0
		row.agreement_status = agreement_status.get(row.project_contract)
		row.signed_copy_of = row.project_contract if row.agreement_status == "Signed" else None
		row.sort_date = str(row.get("start_date") or "")
	return rows


def _agreement_statuses(names):
	"""``{agreement: status}`` for the agreements the maintenance rows link to.

	One query for the whole list, never one per row. Through ``get_list``, so an
	agreement this reader cannot read has no status and its row no Signed copy,
	as ``signed_copy.signed_copy_for`` decides for the maintenance contract's
	form: its readers are not all the agreement's.
	"""
	if not names or not frappe.has_permission("Project Contract", "read"):
		return {}
	try:
		return {
			row.name: row.status
			for row in frappe.get_list(
				"Project Contract",
				filters={"name": ["in", sorted(names)]},
				fields=["name", "status"],
			)
		}
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Project Contract: agreement status lookup failed")
		return {}


# ---------------------------------------------------------------------------
# Generation (the "Generate Contract" buttons)
# ---------------------------------------------------------------------------


def _maintenance_fee_rate():
	"""Standard per-visit rate from the maintenance fee Item's Standard Selling price."""
	item = frappe.db.get_single_value("ERPNext Enhancements Settings", "maintenance_fee_item")
	if not item:
		return None
	return frappe.db.get_value(
		"Item Price",
		{"item_code": item, "price_list": "Standard Selling", "selling": 1},
		"price_list_rate",
		order_by="valid_from desc",
	)


def _annualize_options(service_options, visit_frequency):
	"""Annual total of the included, priced service options, or None if not computable.

	standard is per visit (x visits/year); startup/winterization are per event
	(once/year); package is per year and, being the Startup+Winterization
	bundle, supersedes those two individual options when all are selected.
	Returns None when the Standard plan is included and priced but the visit
	frequency is Custom/blank (visits/year unknown) — the caller then leaves the
	fee blank rather than deriving an understated figure.
	"""
	rows = {
		row.get("option_key"): row
		for row in (service_options or [])
		if row.get("included") and flt(row.get("price"))
	}
	visits = VISITS_PER_YEAR.get(visit_frequency)
	total = 0.0
	if "standard" in rows:
		if not visits:
			return None
		total += flt(rows["standard"].get("price")) * visits
	if "package" in rows:  # the bundle supersedes the individual seasonal options
		total += flt(rows["package"].get("price"))
	else:
		for key in ("startup", "winterization"):
			if key in rows:
				total += flt(rows[key].get("price"))
	return flt(total, 2)


def _seed_fixed_rows(doc):
	if doc.template_key == "owner" and not doc.get("phases"):
		for key, label in OWNER_PHASES:
			doc.append("phases", {"phase_key": key, "phase_label": label, "included": 0})
	if doc.template_key in PLAN_OPTION_KEYS:
		_ensure_maintenance_options(doc)


#: Contract types that print the maintenance plan menu: the Maintenance Services Agreement
#: (Service Plan Selection) and the Owner Contract (§4.2, Phase 3).
PLAN_OPTION_KEYS = ("maintenance", "owner")


def _ensure_maintenance_options(doc):
	"""Give a maintenance agreement or owner contract one row per plan option, adding only what is missing.

	A draft made before an option existed (As-Needed arrived in v1.611.0; an owner contract
	had no rows before its §4.2 was bound to them), or one created by hand with an empty
	table, would otherwise print that line with no way to tick or price it. Rows already
	there are never touched, so a price someone typed survives.
	"""
	present = {row.get("option_key") for row in (doc.get("service_options") or [])}
	missing = [(key, label) for key, label in MAINTENANCE_OPTIONS if key not in present]
	if not missing:
		return
	standard_rate = _maintenance_fee_rate() if any(key == "standard" for key, _label in missing) else None
	seeded_price = {"standard": standard_rate, "as_needed": AS_NEEDED_DEFAULT_RATE}
	for key, label in missing:
		doc.append(
			"service_options",
			{
				"option_key": key,
				"option_label": label,
				"included": 0,
				"unit": MAINTENANCE_OPTION_UNITS.get(key),
				"price": seeded_price.get(key),
			},
		)


# A Project's job site and the person there (v1.883.0). A Project made from an Opportunity
# holds them in ERPNext's own Primary Address and Primary Contact (crm_enhancements/project_copy.py
# copies the deal's), and no such Project made since 2026-06-01 holds this app's older typed
# fields (0 of 52 on production, 2026-12-08). Until v1.883.0 the prefill read only the typed ones,
# so every contract started from one of those Projects began with no site and no contact.
# The order is api/travel._project_contact's and travel_management/trip_prefill.job_facts's.

#: Where the site is: the typed PROJECT ADDRESS, then these Address links in order.
_PROJECT_SITE_TEXT = "custom_project_address"
_PROJECT_SITE_LINKS = ("primary_address", "custom_customer__lead_address")
#: An Address's own fields, as warranty_certificate.address_from_record reads them, and the
#: one-line text this site's Addresses carry beside them.
_ADDRESS_FIELDS = ("address_line1", "address_line2", "city", "state", "pincode", "custom_full_address")
#: A Contact's name, phone and email, this app's own fields first (api/travel.py measured them:
#: Contact.custom_email on 1,741 of 2,792 contacts, the stock email_id on 436).
_CONTACT_NAME_FIELDS = ("full_name", "first_name", "last_name")
_CONTACT_PHONE_FIELDS = ("custom_mobile_number", "custom_phone_number", "mobile_no", "phone")
_CONTACT_EMAIL_FIELDS = ("custom_email", "email_id")
#: The contract's own three fields for the person, filled together or not at all.
_CONTACT_DOC_FIELDS = ("contact_person", "contact_phone", "contact_email")


def _read(doctype, name, fields):
	"""``{field: value}`` of one record, only the ``fields`` this site's doctype has, or ``{}`` for
	a blank name, a missing record or any failure. Never raises: this runs inside "create the
	draft", and a draft with a blank to fill beats no draft. A failure leaves an Error Log, as the
	certificate's own address read always has. A custom field a fresh site has not migrated yet
	is left out rather than failing the read."""
	if not name or not isinstance(name, str):
		return {}
	try:
		meta = frappe.get_meta(doctype)
		wanted = [field for field in fields if meta.has_field(field)]
		if not wanted:
			return {}
		return dict(frappe.db.get_value(doctype, name, wanted, as_dict=True) or {})
	except Exception:
		frappe.log_error(frappe.get_traceback(), f"Project Contract: prefill could not read {doctype}")
		return {}


def _first_text(record, fields):
	"""The first of ``fields`` with a value in ``record``, stripped, or ``None``."""
	for field in fields:
		value = str((record or {}).get(field) or "").strip()
		if value:
			return value
	return None


def project_site_address(proj, two_lines=False):
	"""A Project's job site as a contract's ``site_address``, or ``None`` when it records none.

	The typed PROJECT ADDRESS as it was typed; else the **Primary Address**; else the Customer /
	Lead Address. A linked Address reads from its own fields, street then "City, ST ZIP"
	(``warranty_certificate.address_from_record``, the same reading the Certificate of Warranty has
	always taken from the Primary Address), on one line, or on the certificate's two with
	``two_lines``; its ``custom_full_address`` when it has no street. An Address with nothing
	written on it gives way to the next link.
	"""
	text = _first_text(proj, (_PROJECT_SITE_TEXT,))
	if text:
		return text
	for field in _PROJECT_SITE_LINKS:
		address = _read("Address", proj.get(field), _ADDRESS_FIELDS)
		lines = warranty_certificate.address_from_record(address)
		if lines:
			return lines if two_lines else lines.replace("\n", ", ")
		full = _first_text(address, ("custom_full_address",))
		if full:
			return full
	return None


def project_site_person(proj):
	"""``{contact_person, contact_phone, contact_email}`` for a contract from its Project, any
	value ``None``. The person is taken whole, so one person's name never sits beside another
	person's number:

	* the **Primary Contact**: the Contact's name, and the phone and email the Project holds for
	  them (``primary_contact_phone`` / ``primary_contact_email``, which ERPNext copies from the
	  Contact), else the Contact's own;
	* only when the Project has no Primary Contact, or one that gives none of the three, the
	  Project's older typed name, phone and email.

	The phone is stored as held (often E.164); the printed contract shows it in the Desk's form
	(``_fill``)."""
	if proj.get("primary_contact"):
		contact = _read(
			"Contact",
			proj.get("primary_contact"),
			_CONTACT_NAME_FIELDS + _CONTACT_PHONE_FIELDS + _CONTACT_EMAIL_FIELDS,
		)
		parts = (_first_text(contact, ("first_name",)), _first_text(contact, ("last_name",)))
		person = {
			"contact_person": _first_text(contact, ("full_name",)) or " ".join(p for p in parts if p) or None,
			"contact_phone": _first_text(proj, ("primary_contact_phone",))
			or _first_text(contact, _CONTACT_PHONE_FIELDS),
			"contact_email": _first_text(proj, ("primary_contact_email",))
			or _first_text(contact, _CONTACT_EMAIL_FIELDS),
		}
		if any(person.values()):
			return person
	return {
		"contact_person": _first_text(proj, ("custom_customer_name",)),
		"contact_phone": _first_text(proj, ("custom_customer_phone", "custom_contact_phone")),
		"contact_email": _first_text(proj, ("custom_customer_email",)),
	}


def _prefill_from_opportunity(doc, opportunity):
	opp = frappe.get_doc("Opportunity", opportunity)
	doc.opportunity = opp.name
	if opp.get("custom_created_project"):
		doc.project = opp.custom_created_project
	if doc.party_type == "Customer" and not doc.party and opp.opportunity_from == "Customer":
		doc.party = opp.party_name
	# The person whole or not at all: after a Project source (which calls this last) has filled any
	# of the three, a blank beside them is that person's, not a gap for the deal's contact to fill.
	if not any(doc.get(field) for field in _CONTACT_DOC_FIELDS):
		doc.contact_person = opp.get("contact_person") or opp.get("contact_display")
		doc.contact_phone = opp.get("contact_mobile") or opp.get("phone")
		doc.contact_email = opp.get("contact_email")
	doc.project_title = doc.project_title or opp.get("custom_opportunity_name") or opp.get("title")
	doc.project_description = doc.project_description or opp.get("custom_opportunity_summary")
	doc.rental_start_date = doc.rental_start_date or opp.get("custom_delivery_date_time")
	doc.rental_end_date = doc.rental_end_date or opp.get("custom_take_down_date_time")

	# Value streams preselect the Owner Contract phases.
	streams = {row.value_stream for row in (opp.get("custom_value_stream") or [])}
	wanted = {VALUE_STREAM_PHASE[s] for s in streams if s in VALUE_STREAM_PHASE}
	for row in doc.get("phases") or []:
		if row.phase_key in wanted:
			row.included = 1

	# Events deliverables become rental equipment lines.
	if doc.template_key == "rental" and not doc.get("equipment_items"):
		for row in opp.get("custom_rent_deliverables") or []:
			text = (row.get("rent_deliverables") or "").strip()
			if text:
				doc.append("equipment_items", {"description": text[:140]})

	# SOW scope from the opportunity's request/deliverable tables (only when
	# nothing filled it yet — a Project source takes precedence, see
	# _prefill_from_project).
	if doc.template_key == "sow" and not doc.scope_of_work:
		doc.scope_of_work = _compose_scope(opp) or None


def _prefill_from_project(doc, project):
	proj = frappe.get_doc("Project", project)
	doc.project = proj.name
	if doc.party_type == "Customer" and not doc.party and proj.get("customer"):
		doc.party = proj.customer
	doc.project_title = doc.project_title or proj.get("project_name")
	doc.project_description = doc.project_description or proj.get("custom_project_description")
	if not doc.get("site_address"):
		# A Certificate of Warranty prints the site on two lines; every other contract on one.
		doc.site_address = project_site_address(
			proj, two_lines=doc.template_key == warranty_certificate.TEMPLATE_KEY
		)
	if not any(doc.get(field) for field in _CONTACT_DOC_FIELDS):
		person = project_site_person(proj)
		doc.contact_person = person["contact_person"]
		doc.contact_phone = person["contact_phone"]
		doc.contact_email = person["contact_email"]
	# SOW scope: the project's tables carry the PM/Design breakdown once the
	# engagement reaches project stage, so they win; the opportunity prefill
	# below only fills scope if the project had none.
	if doc.template_key == "sow" and not doc.scope_of_work:
		doc.scope_of_work = _compose_scope(proj) or None
	if doc.template_key == warranty_certificate.TEMPLATE_KEY:
		_prefill_warranty_from_project(doc, proj)
	if proj.get("custom_opportunity"):
		_prefill_from_opportunity(doc, proj.custom_opportunity)


def _prefill_warranty_from_project(doc, proj):
	"""What a Certificate of Warranty takes from its project beyond the common fields.

	* The site address on two lines, as the certificate's project block prints it: the
	  project's own address line split before "City, ST ZIP", else its Primary Address
	  record, else its Customer / Lead Address record. :func:`_prefill_from_project` has
	  already read it (:func:`project_site_address`, two lines for a certificate); this splits
	  a typed line. Left empty when the project has none, for the builder to ask.
	* The date the work was completed, when the project records one (Production Completed,
	  else the actual end date). Never the expected end date: that is a plan, and the
	  one-year term is counted from this date. Most projects record neither today, so the
	  builder usually asks.

	Never raises: this runs inside "create the draft", and a certificate with a blank to
	fill in is better than no draft.
	"""
	try:
		if doc.get("site_address"):
			doc.site_address = warranty_certificate.site_address_lines(doc.site_address)
		if not doc.get("warranty_start_date"):
			doc.warranty_start_date = proj.get("custom_production_completed") or proj.get("actual_end_date") or None
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Project Contract: certificate prefill failed")


def _prefill_from_supplier(doc, supplier):
	doc.party = supplier
	if not doc.party_type or doc.party_type == FLEXIBLE_PARTY:
		doc.party_type = "Supplier"
	address = frappe.db.get_value(
		"Address",
		{"link_doctype": "Supplier", "link_name": supplier},
		"custom_full_address",
	)
	if address:
		doc.billing_address = address


@frappe.whitelist(methods=["POST"])
def create_contract(template, source_doctype=None, source_name=None, party=None):
	"""Create a prefilled draft Project Contract; returns its name for routing.

	Called from the Generate Contract buttons (public/js/contracts.js).
	Respects the caller's permissions (no ignore_permissions): the user needs
	create rights on Project Contract and read rights on the source.
	"""
	throw_if_process_automation_disabled()
	template_doc = frappe.get_doc("Contract Template", template)
	if not cint(template_doc.enabled):
		frappe.throw(_("Contract Template {0} is disabled.").format(template))
	# The builder and the Generate Contract dialog offer a Certificate of Warranty from a
	# Project only (or with just a client picked). Enforced here too: this endpoint is
	# whitelisted, and a certificate started from an Opportunity would be one for work that
	# has not been done.
	if template_doc.template_key == warranty_certificate.TEMPLATE_KEY and not warranty_certificate.source_allowed(
		source_doctype
	):
		frappe.throw(
			_("A Certificate of Warranty starts from a Project, not from a {0}.").format(_(source_doctype)),
			title=_("Start From a Project"),
		)

	doc = frappe.new_doc("Project Contract")
	doc.contract_template = template_doc.name
	doc.template_key = template_doc.template_key
	if template_doc.party_type != FLEXIBLE_PARTY:
		doc.party_type = template_doc.party_type
	doc.contract_date = today()
	if template_doc.template_key == "maintenance":
		# Default the agreement start to today so the term/End Date and the
		# printed §9.1 clause populate without a manual entry (editable after).
		doc.agreement_start_date = today()
	if template_doc.template_key == warranty_certificate.TEMPLATE_KEY:
		# Who signs for Sapphire starts from the name and title already kept for the
		# countersignature on e-signed contracts; both are editable on the draft, and an
		# empty name means the certificate is signed in ink.
		doc.warranty_signer = frappe.db.get_single_value(
			"ERPNext Enhancements Settings", "contract_esign_countersigner_name"
		)
		doc.warranty_signer_title = frappe.db.get_single_value(
			"ERPNext Enhancements Settings", "contract_esign_countersigner_title"
		)
	if party:
		doc.party = party

	_seed_fixed_rows(doc)

	if source_doctype == "Opportunity" and source_name:
		frappe.get_doc("Opportunity", source_name).check_permission("read")
		_prefill_from_opportunity(doc, source_name)
	elif source_doctype == "Project" and source_name:
		frappe.get_doc("Project", source_name).check_permission("read")
		_prefill_from_project(doc, source_name)
	elif source_doctype == "Supplier" and source_name:
		frappe.get_doc("Supplier", source_name).check_permission("read")
		_prefill_from_supplier(doc, source_name)

	# An SOW is issued under the supplier's signed MSA, and validate_msa_gate refuses to
	# save one without it — so link it here rather than failing the very first insert.
	if cint(template_doc.requires_msa) and doc.party and not doc.get("msa_contract"):
		doc.msa_contract = get_signed_msa(doc.party)

	# Party billing address when a party is known (Customer types from the
	# source; Supplier for an SOW generated off a Project/Opportunity with the
	# supplier picked in the dialog).
	if doc.party and not doc.billing_address:
		doc.billing_address = frappe.db.get_value(
			"Address",
			{"link_doctype": doc.party_type, "link_name": doc.party},
			"custom_full_address",
		)

	doc.insert()
	return doc.name


@frappe.whitelist()
def get_signed_msa(supplier):
	"""The Signed MSA for a supplier, if any — used by the SOW button to gate early."""
	return frappe.db.get_value(
		"Project Contract",
		{
			"template_key": "msa",
			"party": supplier,
			"docstatus": 1,
			"status": "Signed",
		},
		"name",
	)
