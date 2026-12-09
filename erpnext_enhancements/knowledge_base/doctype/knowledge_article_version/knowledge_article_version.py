# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Knowledge Article Version: drafts, and the permanent history of every published version.

WI-080, ADR 0017. Only KB Author and KB Approver hold a DocPerm here. No reader role, no System
Manager, no ``Desk User``, ``All`` or ``Guest`` row, so a draft cannot leak through a reader path:
it is not in the reader's doctype. The AI gate also refuses this doctype on every generic tool
(``assistant_tools/_gate.py``, ``DENYLIST_DOCTYPES``), because raw SQL never consults DocPerm.

**Publishing is submitting**, and only the Knowledge Base's own publish action may do it. That
action sets ``doc.flags.kb_publish`` before it calls ``submit()``; any other submit is refused.
Nobody holds the ``submit`` right either, so the refusal is reached only by server code running
with ``ignore_permissions``. **The same two hooks then apply the approval rules**
(``knowledge_base/workflow.py``, ``approval_problems``, PR 2): the approver holds KB Approver, is
a named person with a System User login (never Administrator or Guest), is signed in from a
browser and not an AI gate action, did not create, submit, change or ask an AI to draft it, and the
version is In Review and still exactly the copy they opened.

**One exemption, and only one way to ask for it** (ADR 0017, the 2026-12-09 amendment). A KB
Approver may publish their own draft, one they created or asked an AI to draft, with
``api/knowledge_base.publish_draft``. That endpoint, and nothing else, sets
``doc.flags.kb_self_publish`` in server code before it publishes; ``flags`` is never read from a
request. ``_refuse_unless_approvable`` passes it to ``approval_problems`` as ``self_publish``,
which waives the rule on hands only when the **stored** row's ``owner`` or ``ai_requested_by`` is
the signed-in user. A contributor or a past submitter of someone else's draft gets no exemption
here, whatever flag is set. Neither field can be rewritten to change that: ``ai_requested_by`` is at
permlevel 1 (below), and ``owner``, which Frappe locks only on insert and ``db_update`` writes on
any update, is refused on every save once it differs from the stored row
(``workflow.owner_change_problem``, in ``before_validate``). The rules read the
version **as stored** (``get_doc_before_save()``, loaded ``FOR UPDATE`` by ``check_if_latest``,
``model/document.py:588`` -> ``:1097`` -> ``:1432``), never the copy in memory, which the code
calling ``submit()`` could have edited; and the copy being submitted must match it
(``_refuse_unless_approvable``). The approver's ``user_type`` is read from the User row
(``_user_type``), because ``approval_problems`` is pure and takes it as an argument.

**The flag PR 3 sets.** ``approve_and_publish`` (through ``knowledge_base/publish.transition``)
sets ``doc.flags.kb_opened_modified`` to the ``modified`` value the approver's page had open.
``publish_draft`` (2026-12-09) saves the draft into In Review first and then passes the
``modified`` that save wrote, so the approval is judged against the row it has just stored.
Without it every approval is refused as "changed after you opened it". It cannot be taken from the
document itself: by ``before_submit`` the save has already moved ``modified`` on
(``set_user_and_timestamp``, ``:586``).

**The form's buttons** (PR 3, ``onload``): ``publish.version_onload`` puts the actions this person
may take now in ``__onload.kb``, decided by the same ``workflow.*_problems`` functions the
endpoints refuse with, and the form script (``public/js/knowledge_base/``) shows exactly those.

**Content rules on every save** (``before_validate``, PR 2). The creator (``owner``) never changes
(``workflow.owner_change_problem``, 2026-12-09). Presentation is stripped from the body
(``content.strip_presentation``). Content changes only while the stored version is a Draft
(``workflow.content_edit_problem``). A revision keeps its article's kind and department, which are
part of the article's number (``workflow.identity_problem``, 2026-09-29). A save that changes
content is scanned for secrets and
refused on a finding (``content.document_secret_findings``), and records the saver in
``contributors`` (``workflow.with_contributor``). A save that does not change content (a state
change by the KB's own actions) is neither scanned nor recorded, so a version whose text predates a
stricter scan can still be sent back or withdrawn; it is scanned again before it can be approved.

Why every refusal is in two places, or in ``before_validate``. Frappe v16 lets a caller skip the
obvious hook:

* ``flags.ignore_validate`` skips ``validate``, ``before_submit``, ``before_cancel`` and
  ``before_update_after_submit`` (frappe ``origin/version-16`` ``model/document.py:1407-1408``)
  but never ``on_submit``, ``on_cancel`` or ``on_update_after_submit`` (``:1457``, ``:1459``,
  ``:1462``), which run inside the same transaction, so raising there rolls the write back.
* ``before_validate`` runs on every save and submit *before* v16 looks at ``ignore_validate``
  (``:1404-1405``), so the content rules sit there alone: one hook that no flag skips, which runs
  after the permlevel reset (``:592`` on save, ``:483`` on insert) as ``validate`` did.
* ``delete_doc(ignore_on_trash=True)`` skips ``on_trash`` (``model/delete_doc.py:175-176``) but
  never ``after_delete`` (``:195-196``).
* ``before_insert`` runs on every insert, ignore_validate or not (``model/document.py:480``), so
  an amendment is refused there as well as in ``validate``.
* Frappe's own **Discard** (``Document.discard``, ``model/document.py:1357-1373``) is a third way to
  docstatus 2 that runs neither cancel hook: ``before_discard``, then ``db_set("docstatus", 2)``,
  then ``on_discard``. Both are refused (``_refuse_native_discard``, v1.556.1). The KB's own
  Discard is a ``review_state`` move and never calls it.

What may change after publishing: only ``review_state`` (``allow_on_submit``), when a newer
version supersedes this one. The publish code (``publish.supersede``) sets ``doc.flags.kb_action``
for that write; any other update-after-submit is refused.

**Every server-set field is at permlevel 1, and nobody holds write there.** ``read_only`` is a
Desk hint that v16 never enforces on the server; only permlevel is enforced. KB Author and KB
Approver hold write at level 0, so with these fields at level 0 either of them could rewrite
``contributors``, ``ai_requested_by`` or ``review_state`` through ``frappe.client.set_value`` or
``PUT /api/resource`` on a draft, and erase the very record PR 2's approval rules read. At level 1
they read them, and ``validate_higher_perm_levels`` (frappe ``origin/version-16``
``model/document.py:1021-1044``, called at ``:483`` on insert and ``:592`` on save) puts back the
stored value, or the default on a new document, before ``validate`` runs. The content fields
and ``amended_from`` (Frappe's own, refused above) stay at level 0.

That puts one rule on the code in later PRs: **a write to a server-set field must run with
``ignore_permissions``** (or name the field in ``flags.ignore_permlevel_for_fields``); otherwise it
is silently reset, supersede included. A value computed in ``before_validate``, ``validate`` or
``before_save`` survives a user's save, because the reset runs before them; one set in
``before_insert`` does not, because the reset runs after it (``:480`` then ``:483``).

Nothing is ever deleted, canceled or amended. A published version is the record of what a person
approved, and the Knowledge Base Integrity report (PR 4) checks every Article against it.
"""

import frappe
from frappe import _
from frappe.model.document import Document

# workflow imports marketing/publish/workflow.py (signed_in_browser). A controller that fails to
# import is force-deleted by the next migrate, silently (CLAUDE.md), so the chain is pinned:
# tests/test_knowledge_base_hooks.py imports this module, and a broken import fails the build.
from erpnext_enhancements.knowledge_base import constants, content, workflow


class KnowledgeArticleVersion(Document):
	def onload(self):
		# PR 3: the review buttons the form may show this person now, decided by the same
		# workflow.*_problems functions the endpoints refuse with (publish.version_onload). Imported
		# here, not at the top: publish imports this module.
		from erpnext_enhancements.knowledge_base import publish

		self.set_onload("kb", publish.version_onload(self))

	def before_insert(self):
		self._refuse_amend()

	def before_validate(self):
		# Not validate: flags.ignore_validate skips validate, and v16 runs before_validate before it
		# looks at that flag (model/document.py:1404-1405, then :1407-1408). No flag skips this.
		self._apply_content_rules()

	def validate(self):
		self._refuse_amend()

	def before_submit(self):
		self._refuse_unless_publishing()
		self._refuse_unless_approvable()

	def on_submit(self):
		# before_submit is skipped under flags.ignore_validate; on_submit never is.
		self._refuse_unless_publishing()
		self._refuse_unless_approvable()

	def before_cancel(self):
		_refuse_cancel(self.name)

	def on_cancel(self):
		# before_cancel is skipped under flags.ignore_validate; on_cancel never is.
		_refuse_cancel(self.name)

	def before_discard(self):
		# Frappe's own Discard, not the KB's: see _refuse_native_discard.
		_refuse_native_discard(self.name)

	def on_discard(self):
		# Document.discard writes docstatus 2 with db_set between the two hooks; raising here rolls
		# that write back with the request, should anything ever skip before_discard.
		_refuse_native_discard(self.name)

	def before_update_after_submit(self):
		self._refuse_unless_kb_action()

	def on_update_after_submit(self):
		self._refuse_unless_kb_action()

	def before_rename(self, old, new, merge=False):
		frappe.throw(
			_(
				"{0} is part of an article's permanent history, and the article records it by name. "
				"It cannot be renamed or merged."
			).format(old),
			title=_("Versions keep their names"),
		)

	def on_trash(self):
		_refuse_delete(self.name)

	def after_delete(self):
		# delete_doc(ignore_on_trash=True) skips on_trash; this hook always runs, before the commit.
		_refuse_delete(self.name)

	def _refuse_amend(self):
		if not self.get("amended_from"):
			return
		frappe.throw(
			_(
				"Versions are never amended. To change a published article, start a new revision "
				"from it."
			),
			title=_("Versions are never amended"),
		)

	def _refuse_unless_publishing(self):
		if self.flags.get("kb_publish"):
			return
		frappe.throw(
			_(
				"A version is published only by a KB Approver's Approve and Publish, or their Publish "
				"on their own draft. It cannot be submitted directly."
			),
			title=_("Publish through review"),
		)

	def _refuse_unless_kb_action(self):
		if self.flags.get("kb_action"):
			return
		frappe.throw(
			_("A published version is permanent history and cannot be edited."),
			title=_("Published versions are read-only"),
		)

	def _apply_content_rules(self):
		"""Refuse a change of creator; strip presentation; refuse a content edit outside Draft, a
		revision that changes its article's kind or department, or one carrying a secret; record the
		contributor. ``contributors`` sits at permlevel 1, and a value set in ``before_validate``
		survives the user's save because v16 resets higher permlevels before it runs."""
		stored = self.get_doc_before_save()
		# Before the "nothing changed" return below: a save that rewrites only owner changes no
		# content, and owner decides who may publish a draft alone (workflow._owns). Refused, never
		# put back quietly, so the caller learns the write did not happen.
		problem = workflow.owner_change_problem(stored, self)
		if problem:
			frappe.throw(problem, title=_("The creator cannot change"))
		if self.get("body"):
			self.body = content.strip_presentation(self.body)
		changed = workflow.changed_content_fields(stored, self)
		if not changed:
			return
		problem = workflow.content_edit_problem(stored, changed)
		if problem:
			frappe.throw(problem, title=_("Content cannot change now"))
		self._refuse_identity_change(changed)
		found = content.document_secret_findings(self)
		if found:
			frappe.throw(content.secret_refusal(found), title=_("This looks like a secret"))
		self.contributors = workflow.with_contributor(self.get("contributors"), frappe.session.user)

	def _refuse_identity_change(self, changed):
		"""A revision keeps its article's kind and department: both are part of the article's number,
		which never changes (2026-09-29). Refused at the save, the earliest and clearest place, so a
		form, REST, Data Import and the AI drafting tool all meet it; submit and approve ask again
		(``workflow.publish_problems``). The same words as there (``workflow.identity_problem``)."""
		if not self.get("article") or not {"kind", "department_block"} & set(changed):
			return
		article = frappe.db.get_value(
			constants.ARTICLE_DOCTYPE,
			self.article,
			["name", "kind", "department_block"],
			as_dict=True,
		)
		problem = workflow.identity_problem(self, article)
		if problem:
			frappe.throw(problem, title=_("Kind and department are fixed"))

	def _refuse_unless_approvable(self):
		stored = self.get_doc_before_save()
		user = frappe.session.user
		problems = workflow.approval_problems(
			stored,
			user,
			frappe.get_roles(user),
			user_type=_user_type(user),
			browser=_browser_request(),
			gate_flags=frappe.flags,
			opened_modified=self.flags.get("kb_opened_modified"),
			# Set only by api/knowledge_base.publish_draft, and honored only for the stored row's
			# owner or AI requester (workflow._owns), so it cannot widen to anyone else's draft.
			self_publish=bool(self.flags.get("kb_self_publish")),
		)
		if stored is not None and workflow.changed_content_fields(stored, self):
			problems.append("the copy being published is not the copy that was submitted for review")
		if content.document_secret_findings(self):
			problems.append("its content looks like it contains a secret; send it back so the author can remove it")
		if problems:
			frappe.throw(workflow.refusal(self.name, "approved", problems), title=_("Not approved"))


def _user_type(user):
	"""The approver's ``User.user_type`` as stored now, not as the session recorded it at login;
	``None`` for nobody signed in or a user with no row, which ``workflow.approval_problems``
	refuses."""
	if not user:
		return None
	return frappe.db.get_value("User", user, "user_type")


def _browser_request():
	"""``workflow.signed_in_browser`` for this request; no request at all (a job, the console) is not
	a browser."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return False
	return workflow.signed_in_browser(frappe.session, request.headers.get("Authorization"))


def _refuse_cancel(name):
	frappe.throw(
		_(
			"{0} is permanent history and cannot be canceled. Publish a newer version, or retire "
			"the article."
		).format(name),
		title=_("Versions are never canceled"),
	)


def _refuse_native_discard(name):
	"""Frappe's own Discard (v16 ``Document.discard``, whitelisted, reached from the form menu's
	Discard, ``frappe.desk.form.save.discard`` and ``run_doc_method``), refused whoever calls it.

	It checks only ``write``, which every KB Author and KB Approver holds, runs only
	``before_discard`` and ``on_discard`` (none of the cancel hooks) and sets ``docstatus`` to 2 with
	``db_set`` while ``review_state`` stays Draft or In Review. The Knowledge Base's own Discard
	(``api.knowledge_base.discard``) never calls it: it moves ``review_state`` to Discarded through
	``publish.transition`` and a save, so a Discarded version stays at docstatus 0. Before this
	refusal (v1.556.1), one click on the menu's Discard left a version at docstatus 2 that still read
	as open, so the article could never be revised or retired again, and every KB action on it failed
	with "Cannot edit cancelled document"."""
	frappe.throw(
		_(
			"{0} cannot be discarded from the menu. Use Actions > Discard on a draft, or Withdraw to "
			"take it out of review first."
		).format(name),
		title=_("Discard through the knowledge base"),
	)


def _refuse_delete(name):
	frappe.throw(
		_("{0} is kept as part of the article's history. Versions are never deleted.").format(name),
		title=_("Versions are never deleted"),
	)
