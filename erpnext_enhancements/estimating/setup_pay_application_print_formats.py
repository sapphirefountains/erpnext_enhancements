# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The pay application on paper (estimating B6): application, continuation sheet, cover letter.

Three Jinja print formats on **Pay Application**, in the app's print design (``print_style``: the
neutral stripe, the wordmark with our address, a display-face title, ruled tables):

* **Pay Application - G702**, the application and certificate for payment. The nine summary
  lines with how each is derived, the change-order summary, our certification, a notary block,
  the amount certified and the signature lines. Portrait. The pay application's default format.
* **Pay Application - G703**, the continuation sheet. One row per schedule line in the industry's
  column order (A item, B description, C scheduled value, D from previous applications, E this
  period, F materials presently stored, G completed and stored to date, H percent, I balance to
  finish) plus retainage; change orders in their own section; the totals row. **Landscape**: ten
  money columns do not fit a portrait page.
* **Pay Application - Cover Letter**, the short letter that goes on top. Written for the customer's
  accounting clerk, who has never heard of us: a strip of facts (our project number, their job number,
  the project name, the site address) and a phone and email to ask, all read by
  ``pay_app_letter.ee_pay_app_letter``, which escapes them. Each fact is skipped when empty.

Decisions, each for a reason:

* **Our layout and our words, not the AIA's forms.** G702 and G703 are the AIA's copyrighted
  documents and its marks. A general contractor needs the same *figures in the same order*, which
  is industry practice and is all these formats reproduce; the certification is written in our
  own words. The titles say what the page is ("Application for Payment", "Continuation Sheet")
  and the line numbers and column letters follow the convention every GC's clerk reads.
* **Every figure is the stored one.** The application stores every number its arithmetic produced
  (``pay_app_math``), the change-order summary's additions and deductions included (v1.909.0, each
  change order classed by what its lines net to, previous months and this month). Only an application
  stored before v1.909.0, which has no such figures, falls back to splitting its change-order rows by
  sign in the template. A certified application is a record and its paper must not move when anything
  else does.
* **Line 7 is "amounts certified on earlier applications"**, because that is what it is here: a
  short certification carries forward (agreed 2026-11-04).
* **Retainage rates are per line** (keep holding, the operations manager 2026-11-19), so the G702 prints the
  retainage amounts, not a single rate, and points at the continuation sheet for the rates.
* **``doc.get`` for every field**, so a print on a site that has not finished migrating shows a
  dash rather than failing, and **every typed value is escaped**.
* **No double brace outside Jinja.** The formats are Jinja rendered server-side, not a report's
  microtemplate, but the rule costs nothing: prose here never contains one.

Same ``after_migrate`` (and ``after_install``) upsert as the other formats; it must sit above
``ensure_chrome_pdf_generator`` in ``hooks.py`` or the formats render on wkhtmltopdf. The landscape
page is the chrome generator's ``orientation`` read from a ``.print-format`` rule
(``frappe/utils/pdf_generator/browser.py``, read at v16.60.2), plus an ``@page`` rule for the
browser's own print dialog.
"""

import frappe

from erpnext_enhancements import print_style as ps

MODULE = "Estimating"
DOCTYPE = "Pay Application"
G702_FORMAT = "Pay Application - G702"
G703_FORMAT = "Pay Application - G703"
COVER_FORMAT = "Pay Application - Cover Letter"
DEFAULT_FORMAT = G702_FORMAT

_DASH = '<span style="color:' + ps.INK_700 + ';">&mdash;</span>'


def _money(expr):
	return "{{ frappe.utils.fmt_money(" + expr + " or 0) }}"


def _text(expr):
	return "{{ (" + expr + ' or "") | e }}'


_CUSTOMER = (
	'{%- set pa_customer = frappe.db.get_value("Customer", doc.get("customer"), "customer_name") '
	'if doc.get("customer") else "" %}'
	'{%- if pa_customer or doc.get("customer") %}<span style="'
	+ ps.STRONG
	+ '">{{ (pa_customer or doc.get("customer")) | e }}</span>{% else %}'
	+ _DASH
	+ "{% endif %}"
)

_PROJECT = (
	'{%- set pa_project = frappe.db.get_value("Project", doc.get("project"), "project_name") '
	'if doc.get("project") else "" %}'
	'{%- if doc.get("project") %}<span style="'
	+ ps.STRONG
	+ '">{{ (pa_project or doc.get("project")) | e }}</span><br>{{ doc.get("project") | e }}'
	# The customer's own job number, where their clerk looks for it (blank: no line).
	"{%- set pa_job = ee_pay_app_letter(doc).job_no %}"
	'{%- if pa_job %}<br>Your job no. {{ pa_job | safe }}{% endif %}'
	"{% else %}" + _DASH + "{% endif %}"
)

_META = (
	'Application No. <b>{{ doc.get("application_no") or "" }}</b><br>'
	'Period to {{ ps_date(doc.get("period_to")) if doc.get("period_to") else "" }}<br>'
	'{{ ps_state(doc.get("docstatus")) }}'
)

_TYPE = '{{ (doc.get("application_type") or "Progress") | e }}'


def _page(title, eyebrow, body, landscape=False):
	css = ""
	if landscape:
		css = "<style>.print-format { orientation: landscape; }" " @page { size: landscape; }</style>\n"
	return css + ps.page_open(None) + ps.letterhead(None, eyebrow, title, _META) + body + ps.page_close(None)


def _facts():
	return (
		ps.facts_open()
		+ ps.fact("TO", _CUSTOMER, width="34%")
		+ ps.fact("PROJECT", _PROJECT, width="33%")
		+ ps.fact(
			"SCHEDULE OF VALUES",
			'<span style="' + ps.STRONG + '">{{ (doc.get("schedule_of_values") or "") | e }}</span>'
			"<br>" + _TYPE + " application",
			width="33%",
		)
		+ ps.facts_close()
	)


# ------------------------------------------------------------------------------------------- G702

_TH = ps.th()
_TH_RIGHT = ps.th(right=True)


def _summary_row(number, label, expr, note="", strong=False):
	value_style = ps.TD_RIGHT + (";" + ps.STRONG if strong else "")
	label_html = label + (
		'<div style="font-size:11px;color:' + ps.INK_700 + ';">' + note + "</div>" if note else ""
	)
	return (
		"    <tr>\n"
		'      <td style="' + ps.TD + ';width:6%;">' + number + "</td>\n"
		'      <td style="' + ps.TD + '">' + label_html + "</td>\n"
		'      <td style="' + value_style + ';width:24%;">' + _money(expr) + "</td>\n"
		"    </tr>\n"
	)


_SUMMARY = (
	ps.section_title("Application for payment")
	+ '<table style="width:100%; border-collapse:collapse;">\n'
	+ "  <thead><tr>"
	+ '<th style="'
	+ _TH
	+ '">Line</th>'
	+ '<th style="'
	+ _TH
	+ '">Description</th>'
	+ '<th style="'
	+ _TH_RIGHT
	+ '">Amount</th>'
	+ "</tr></thead>\n  <tbody>\n"
	+ _summary_row("1", "Original contract sum", 'doc.get("original_contract_sum")')
	+ _summary_row("2", "Net change by change orders", 'doc.get("net_change_orders")')
	+ _summary_row("3", "Contract sum to date", 'doc.get("contract_sum_to_date")', "Line 1 plus line 2")
	+ _summary_row(
		"4",
		"Total completed and stored to date",
		'doc.get("total_completed_stored")',
		"Column G on the continuation sheet",
	)
	+ _summary_row(
		"5a",
		"Retainage on completed work",
		'doc.get("retainage_work")',
		"Columns D and E, at each line's rate on the continuation sheet",
	)
	+ _summary_row("5b", "Retainage on stored materials", 'doc.get("retainage_stored")', "Column F")
	+ _summary_row("5", "Total retainage", 'doc.get("total_retainage")', "Line 5a plus line 5b")
	+ _summary_row(
		"6", "Total earned less retainage", 'doc.get("total_earned_less_retainage")', "Line 4 less line 5"
	)
	+ _summary_row(
		"7",
		"Less previous certificates for payment",
		'doc.get("less_previous_certificates")',
		"The amounts certified on earlier applications",
	)
	+ _summary_row("8", "Current payment due", 'doc.get("current_payment_due")', "Line 6 less line 7", True)
	+ _summary_row(
		"9",
		"Balance to finish, including retainage",
		'doc.get("balance_to_finish")',
		"Line 3 less line 6",
	)
	+ "  </tbody>\n</table>\n"
	+ '{%- if doc.get("retainage_released") %}\n'
	+ '<div style="font-size:12px;margin-top:6px;">Line 8 includes '
	+ _money('doc.get("retainage_released")')
	+ " of retainage released on this application"
	+ '{%- if doc.get("application_type") == "Final" %}, the final application, which releases all '
	"retainage held{% endif %}.</div>\n" + "{%- endif %}\n"
)

# The change-order summary, as the industry's form lays it out: additions and deductions, approved in
# previous months and this month, their totals, and the net. All stored (v1.909.0), each change order
# classed by what its lines net to. An application stored before v1.909.0 has no change_orders_on and
# none of the four figures, so it keeps the summary it was printed with: the nets by month, and its
# change-order rows split by sign.
def _co_split_row(label, add_expr, ded_expr, strong=False):
	style = ps.TD_RIGHT + (";" + ps.STRONG if strong else "")
	label_style = ps.TD + (";" + ps.STRONG if strong else "")
	return (
		"    <tr>\n"
		'      <td style="' + label_style + '">' + label + "</td>\n"
		'      <td style="' + style + ';width:25%;">' + _money(add_expr) + "</td>\n"
		'      <td style="' + style + ';width:25%;">' + _money(ded_expr) + "</td>\n"
		"    </tr>\n"
	)


_CO_TABLE = (
	'<table style="width:100%; border-collapse:collapse;">\n'
	"  <thead>\n    <tr>\n"
	'      <th style="' + ps.th() + '">Change orders</th>\n'
	'      <th style="' + ps.th(right=True) + '">Additions</th>\n'
	'      <th style="' + ps.th(right=True) + '">Deductions</th>\n'
	"    </tr>\n  </thead>\n  <tbody>\n"
	+ _co_split_row(
		"Approved in previous months",
		'doc.get("co_previous_additions")',
		'doc.get("co_previous_deductions")',
	)
	+ _co_split_row(
		"Approved this month", 'doc.get("co_this_month_additions")', 'doc.get("co_this_month_deductions")'
	)
	+ _co_split_row(
		"Totals",
		'(doc.get("co_previous_additions") or 0) + (doc.get("co_this_month_additions") or 0)',
		'(doc.get("co_previous_deductions") or 0) + (doc.get("co_this_month_deductions") or 0)',
		True,
	)
	+ "  </tbody>\n</table>\n"
)

_CO_SPLIT = (
	"{%- set pa_co = namespace(add=0, ded=0) %}"
	'{%- for row in (doc.get("lines") or []) %}{% if row.get("is_change_order") %}'
	'{%- if (row.get("scheduled_value") or 0) >= 0 %}{% set pa_co.add = pa_co.add + (row.get("scheduled_value") or 0) %}'
	'{%- else %}{% set pa_co.ded = pa_co.ded + (row.get("scheduled_value") or 0) %}{% endif %}'
	"{%- endif %}{% endfor %}\n"
)


def _co_row(label, expr, strong=False):
	style = ps.TD_RIGHT + (";" + ps.STRONG if strong else "")
	return (
		"    <tr>\n"
		'      <td style="' + ps.TD + '">' + label + "</td>\n"
		'      <td style="' + style + ';width:30%;">' + _money(expr) + "</td>\n"
		"    </tr>\n"
	)


_CHANGE_ORDERS = (
	'<div style="page-break-inside:avoid;">\n'
	+ ps.section_title("Change order summary")
	+ '{%- if doc.get("change_orders_on") %}\n'
	+ _CO_TABLE
	+ '<table style="width:100%; border-collapse:collapse;">\n  <tbody>\n'
	+ _co_row("Net change by change orders", 'doc.get("net_change_orders")', True)
	+ "  </tbody>\n</table>\n"
	+ "{%- else %}\n"
	+ _CO_SPLIT
	+ '<table style="width:100%; border-collapse:collapse;">\n  <tbody>\n'
	+ _co_row("Approved in previous months (net)", 'doc.get("co_previous_months")')
	+ _co_row("Approved this month (net)", 'doc.get("co_this_month")')
	+ _co_row("Total additions", "pa_co.add")
	+ _co_row("Total deductions", "pa_co.ded")
	+ _co_row("Net change by change orders", 'doc.get("net_change_orders")', True)
	+ "  </tbody>\n</table>\n"
	+ "{%- endif %}\n"
	+ "</div>\n"
)

# Our own words. The figures and their order are the industry's; the sentence is not the AIA's.
_CERTIFICATION = (
	'<div style="page-break-inside:avoid;">\n'
	+ ps.section_title("Contractor's certification")
	+ '<div style="font-size:12px;">Sapphire Fountains, LLC certifies that, as far as it knows and '
	"believes, the work billed on this application was done as the contract requires; that it has paid "
	"for the work billed on earlier applications from the payments it received for them; and that the "
	"payment due shown above is now owed.</div>\n"
	+ ps.signature_lines("CONTRACTOR: SAPPHIRE FOUNTAINS, LLC", "DATE")
	+ ps.facts_open()
	+ ps.fact("STATE OF", "", width="34%")
	+ ps.fact("COUNTY OF", "", width="33%")
	+ ps.fact("SUBSCRIBED AND SWORN BEFORE ME ON", "", width="33%")
	+ ps.facts_close()
	+ ps.signature_lines("NOTARY PUBLIC", "MY COMMISSION EXPIRES")
	+ "</div>\n"
)

_CERTIFICATE = (
	'<div style="page-break-inside:avoid;">\n'
	+ ps.section_title("Certificate for payment")
	+ '<div style="font-size:12px;">The amount certified below is the payment the owner, or the owner\'s '
	"representative, approves on this application. When it is less than the payment due, the difference "
	"is carried into the next application.</div>\n"
	+ ps.facts_open()
	+ ps.fact(
		"AMOUNT APPLIED FOR",
		'<span style="' + ps.STRONG + '">' + _money('doc.get("current_payment_due")') + "</span>",
		width="34%",
	)
	+ ps.fact(
		"AMOUNT CERTIFIED",
		'{%- if doc.get("docstatus") == 1 and doc.get("amount_certified") is not none %}'
		'<span style="' + ps.STRONG + '">' + _money('doc.get("amount_certified")') + "</span>"
		"{%- else %}&nbsp;{% endif %}",
		width="33%",
	)
	+ ps.fact(
		"CERTIFIED ON",
		'{{ ps_datetime(doc.get("certified_on")) if doc.get("certified_on") else "" }}',
		width="33%",
	)
	+ ps.facts_close()
	+ ps.signature_lines("OWNER OR OWNER'S REPRESENTATIVE", "DATE")
	+ "</div>\n"
)

G702_HTML = _page(
	"Application for Payment",
	"PAY APPLICATION",
	_facts() + _SUMMARY + _CHANGE_ORDERS + _CERTIFICATION + _CERTIFICATE,
)


# ------------------------------------------------------------------------------------------- G703


def _col(letter, label, right=True):
	style = _TH_RIGHT if right else _TH
	return '<th style="' + style + '"><div style="font-size:10px;">' + letter + "</div>" + label + "</th>"


_G703_HEAD = (
	'<table style="width:100%; border-collapse:collapse; font-size:11px;">\n'
	'  <thead style="display:table-header-group;"><tr>'
	+ _col("A", "Item", right=False)
	+ _col("B", "Description of work", right=False)
	+ _col("C", "Scheduled value")
	+ _col("D", "From previous applications")
	+ _col("E", "This period")
	+ _col("F", "Materials presently stored")
	+ _col("G", "Completed and stored to date")
	+ _col("H", "%")
	+ _col("I", "Balance to finish")
	+ _col("", "Retainage")
	+ "</tr></thead>\n  <tbody>\n"
)


def _cell(expr_html, right=True):
	return '      <td style="' + (ps.TD_RIGHT if right else ps.TD) + '">' + expr_html + "</td>\n"


# One continuation-sheet row. A line by others is listed and never billed, so its money cells are
# dashes; a percent of a zero line is None, never 0%. A line a change order removed or changed says so
# under its description (v1.909.0): it stays on the sheet, at its value after the change.
_G703_ROW = (
	'      <tr style="page-break-inside:avoid;">\n'
	+ _cell(_text('row.get("item_no")'), right=False)
	+ _cell(
		_text('row.get("description")')
		+ '{%- if row.get("by_others") %}<div style="font-size:10px;">By others, not billed</div>'
		'{%- elif row.get("removed") %}<div style="font-size:10px;">Removed by change order</div>'
		'{%- elif not row.get("is_change_order") and row.get("co_adjustment") %}'
		'<div style="font-size:10px;">Changed by change order: '
		+ _money('row.get("co_adjustment")')
		+ "</div>{% endif %}",
		right=False,
	)
	+ '      {%- if row.get("by_others") %}\n'
	+ "".join(_cell(_DASH) for _ in range(8))
	+ "      {%- else %}\n"
	+ _cell(_money('row.get("scheduled_value")'))
	+ _cell(_money('row.get("from_previous")'))
	+ _cell(_money('row.get("this_period")'))
	+ _cell(_money('row.get("stored")'))
	+ _cell(_money('row.get("total_completed")'))
	+ _cell(
		'{%- if row.get("percent_complete") is not none and row.get("scheduled_value") %}'
		'{{ "%.1f" | format(row.get("percent_complete")) }}%{% else %}' + _DASH + "{% endif %}"
	)
	+ _cell(_money('row.get("balance")'))
	+ _cell(_money('row.get("retainage")'))
	+ "      {%- endif %}\n"
	+ "      </tr>\n"
)

_G703_BODY = (
	'{%- set pa_lines = doc.get("lines") or [] %}\n'
	'{%- for row in pa_lines %}{% if not row.get("is_change_order") %}\n'
	+ _G703_ROW
	+ "{%- endif %}{% endfor %}\n"
	+ '{%- set pa_cos = pa_lines | selectattr("is_change_order") | list %}\n'
	+ "{%- if pa_cos %}\n"
	+ '      <tr><td colspan="10" style="'
	+ ps.TD
	+ ";"
	+ ps.STRONG
	+ ';padding-top:10px !important;">Change orders</td></tr>\n'
	+ "{%- for row in pa_cos %}\n"
	+ _G703_ROW
	+ "{%- endfor %}\n"
	+ "{%- endif %}\n"
	+ "{%- if not pa_lines %}\n"
	+ '      <tr><td colspan="10" style="'
	+ ps.TD
	+ ';font-style:italic;">No lines on this application.</td></tr>\n'
	+ "{%- endif %}\n"
)


def _total_cell(expr_html):
	return '      <td style="' + ps.GRAND + ';text-align:right;white-space:nowrap;">' + expr_html + "</td>\n"


_G703_TOTALS = (
	"      <tr>\n"
	'      <td colspan="2" style="'
	+ ps.GRAND
	+ '">Totals</td>\n'
	+ _total_cell(_money('doc.get("scheduled_total")'))
	+ _total_cell(_money('doc.get("from_previous_total")'))
	+ _total_cell(_money('doc.get("this_period_total")'))
	+ _total_cell(_money('doc.get("stored_total")'))
	+ _total_cell(_money('doc.get("total_completed_stored")'))
	+ _total_cell(
		'{%- if doc.get("percent_complete") is not none %}'
		'{{ "%.1f" | format(doc.get("percent_complete") or 0) }}%{% else %}' + _DASH + "{% endif %}"
	)
	+ _total_cell(_money('doc.get("balance_total")'))
	+ _total_cell(_money('doc.get("total_retainage")'))
	+ "      </tr>\n"
	+ "  </tbody>\n</table>\n"
)

_G703_NOTES = (
	'<div style="font-size:11px;margin-top:8px;">Column D is the work completed on earlier applications. '
	"Stored materials (column F) are a balance on hand, moved into completed work as they are installed. "
	"Retainage is held on each line at the rate in force when the work was billed."
	'{%- if doc.get("retainage_released") %} This application releases '
	+ _money('doc.get("retainage_released")')
	+ " of retainage.{% endif %}</div>\n"
)

G703_HTML = _page(
	"Continuation Sheet",
	"PAY APPLICATION",
	_facts() + _G703_HEAD + _G703_BODY + _G703_TOTALS + _G703_NOTES,
	landscape=True,
)


# ------------------------------------------------------------------------------------- Cover letter

_SENDER = (
	'{%- set pa_sender = doc.get("sent_for_review_by") or doc.get("owner") %}'
	'{{ (frappe.db.get_value("User", pa_sender, "full_name") or pa_sender or "") | e }}'
)

# What a clerk who has never heard of us needs to place the bill: our project number, their own job
# number, the project's name and its address. Read by ``pay_app_letter.ee_pay_app_letter`` (Python: the
# address has four possible homes), already HTML-escaped; each fact is skipped when it is empty, so a
# project with no address prints no blank cell, and a letter with none of the four prints no strip (an
# empty box with two rules and nothing in it).
_JOB_FACTS = (
	"{%- set pl = ee_pay_app_letter(doc) %}\n"
	+ "{%- if pl.project_no or pl.job_no or pl.project_name or pl.site_address %}"
	+ ps.facts_open()
	+ "{%- if pl.project_no %}"
	+ ps.fact(
		"OUR PROJECT NO.", '<span style="' + ps.STRONG + '">{{ pl.project_no | safe }}</span>', width="22%"
	)
	+ "{%- endif %}"
	+ "{%- if pl.job_no %}"
	+ ps.fact("YOUR JOB NO.", '<span style="' + ps.STRONG + '">{{ pl.job_no | safe }}</span>', width="22%")
	+ "{%- endif %}"
	+ "{%- if pl.project_name %}"
	+ ps.fact("PROJECT", "{{ pl.project_name | safe }}", width="28%")
	+ "{%- endif %}"
	+ "{%- if pl.site_address %}"
	+ ps.fact("SITE ADDRESS", "{{ pl.site_address | safe }}", width="28%")
	+ "{%- endif %}"
	+ ps.facts_close()
	+ "{%- endif %}"
)

_LETTER = (
	'<div style="font-size:12.5px;line-height:1.55;margin-top:6px;">\n'
	+ '  <p style="margin:0 0 10px;">'
	+ _CUSTOMER
	+ "</p>\n"
	+ '  <p style="margin:0 0 6px;"><b>Re:</b> Application for payment no. '
	+ '{{ doc.get("application_no") or "" }} for the period ending '
	+ '{{ ps_date(doc.get("period_to")) if doc.get("period_to") else "" }}</p>\n'
	+ _JOB_FACTS
	+ '  <p style="margin:10px 0;">Enclosed are our application for payment and its continuation sheet '
	"for this period. The payment due on this application is <b>"
	+ _money('doc.get("current_payment_due")')
	+ "</b>.</p>\n"
	+ '  {%- if doc.get("retainage_released") %}\n'
	+ '  <p style="margin:0 0 10px;">It includes '
	+ _money('doc.get("retainage_released")')
	+ " of retainage released.</p>\n"
	+ "  {%- endif %}\n"
	+ '  {%- if doc.get("total_retainage") %}\n'
	+ '  <p style="margin:0 0 10px;">Retainage held to date is '
	+ _money('doc.get("total_retainage")')
	+ ".</p>\n"
	+ "  {%- endif %}\n"
	+ '  {%- if doc.get("application_type") == "Final" %}\n'
	+ '  <p style="margin:0 0 10px;">This is our final application for this contract. Thank you for '
	"the work.</p>\n"
	+ "  {%- endif %}\n"
	+ '  <p style="margin:0 0 10px;">Please make payment to Sapphire Fountains, LLC. If anything on the '
	"application needs a question answered, "
	"{%- if pl.phone and pl.email %} call us at {{ pl.phone | safe }} or email {{ pl.email | safe }}."
	"{%- elif pl.phone %} call us at {{ pl.phone | safe }}."
	"{%- elif pl.email %} email {{ pl.email | safe }}."
	"{%- else %} reply to this letter or call us.{%- endif %}</p>\n"
	+ '  <p style="margin:14px 0 0;">Sincerely,</p>\n'
	+ '  <p style="margin:28px 0 0;"><b>'
	+ _SENDER
	+ "</b><br>Sapphire Fountains, LLC</p>\n"
	+ "</div>\n"
)

COVER_HTML = (
	ps.page_open(None)
	+ ps.letterhead(
		None,
		"PAY APPLICATION",
		# The customer reads this page: it is titled by the application, not by our name for the format.
		'Application No. {{ doc.get("application_no") or "" }}',
		'{{ ps_date(doc.get("certified_on") or doc.get("modified")) if (doc.get("certified_on") or doc.get("modified")) else "" }}',
	)
	+ _LETTER
	+ ps.page_close(None)
)

#: (name, html) for every format this module owns, in the order the Print menu should list them.
FORMATS = (
	(G702_FORMAT, G702_HTML),
	(G703_FORMAT, G703_HTML),
	(COVER_FORMAT, COVER_HTML),
)


def _upsert(name, html):
	if frappe.db.exists("Print Format", name):
		pf = frappe.get_doc("Print Format", name)
	else:
		pf = frappe.new_doc("Print Format")
		pf.name = name
	pf.doc_type = DOCTYPE
	pf.module = MODULE
	pf.print_format_type = "Jinja"
	pf.custom_format = 1
	pf.standard = "No"
	pf.disabled = 0
	pf.html = html
	pf.save(ignore_permissions=True)


def _make_default(name):
	"""The application's default print format, as a code-owned Property Setter written only once the
	format exists (the Trip Sheet's rule, ``travel_management/setup_print_formats._make_default``: a
	default naming a missing format drops "Standard" from the Print menu)."""
	if not frappe.db.exists("Print Format", name):
		return
	current = frappe.db.get_value(
		"Property Setter",
		{"doc_type": DOCTYPE, "doctype_or_field": "DocType", "property": "default_print_format"},
		"value",
	)
	if current == name:
		return
	frappe.make_property_setter(
		{
			"doctype": DOCTYPE,
			"doctype_or_field": "DocType",
			"property": "default_print_format",
			"value": name,
			"property_type": "Data",
		},
		validate_fields_for_doctype=False,
	)


def _guarded(step, title):
	"""Run one step inside a savepoint. A failure undoes only that step and is one Error Log row:
	never a full rollback, which would also throw away whatever an earlier ``after_migrate`` hook
	wrote and had not yet committed, and never a raise, which would abort the migrate."""
	savepoint = "pay_app_print_format"
	frappe.db.savepoint(savepoint)
	try:
		step()
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(title=title, message=frappe.get_traceback())
	else:
		frappe.db.release_savepoint(savepoint)


def ensure_pay_application_print_formats():
	"""``after_migrate`` and ``after_install`` entry point. Each format is its own guarded step: a
	failure is one Error Log row and never aborts the migrate or the install."""
	if not frappe.db.exists("DocType", DOCTYPE):
		return
	for name, html in FORMATS:
		_guarded(lambda name=name, html=html: _upsert(name, html), f"Pay application print format: {name}")
	_guarded(lambda: _make_default(DEFAULT_FORMAT), "Pay application default print format")
