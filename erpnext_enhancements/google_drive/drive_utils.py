"""Google Drive helpers for auto-provisioning project folders.

These functions wrap the Google Drive v3 API (``google-api-python-client``).
Authentication uses a **service account**: the JSON key and the target **Shared
Drive ID** are stored on the ``Project Folder Google Drive Settings`` single
doctype. :func:`provision_project_folders` is the public entry point and is
invoked by
:func:`erpnext_enhancements.crm_enhancements.api.create_project_from_opportunity_background`
when a Project is created from an Opportunity; the resulting folder id is saved
to ``Project.custom_drive_folder_id``.

All network calls hit the live Google Drive API. ``create_folder`` /
``find_folder`` include simple exponential-backoff retries for 403/429
(rate-limit / quota) responses.
"""

import json
import time

import frappe
from frappe.utils import cint
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/drive"]


def enqueue_customer_folder(doc, method=None):
	"""Customer ``after_insert`` doc_event: queue Drive folder creation when
	enabled (Project Folder Google Drive Settings → Create Customer Folders).
	Best-effort — never blocks Customer creation."""
	try:
		settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
		if not cint(settings.get("create_customer_folders")):
			return
		if not (settings.get("service_account_json") and settings.get("shared_drive_id")):
			return
		frappe.enqueue(
			"erpnext_enhancements.google_drive.drive_utils.provision_customer_folder",
			queue="long",
			customer=doc.name,
			enqueue_after_commit=True,
		)
	except Exception:
		frappe.log_error(title="Customer Drive Folder enqueue", message=frappe.get_traceback())


def provision_customer_folder(customer):
	"""Background job: find-or-create the customer's top-level folder in the
	Shared Drive (the same folder :func:`provision_project_folders` nests
	project trees under) and store its id on
	``Customer.custom_drive_folder_id``. Failures land in Error Log under
	"Customer Drive Folder"."""
	try:
		if not frappe.db.exists("Customer", customer):
			return
		customer_name = frappe.db.get_value("Customer", customer, "customer_name") or customer
		service, shared_drive_id = get_drive_service()
		if not shared_drive_id:
			return
		folder_id = find_folder(service, customer_name, shared_drive_id, shared_drive_id)
		if not folder_id:
			folder_id, _link = create_folder(service, customer_name, shared_drive_id, shared_drive_id)
		if folder_id and frappe.db.has_column("Customer", "custom_drive_folder_id"):
			frappe.db.set_value(
				"Customer", customer, "custom_drive_folder_id", folder_id, update_modified=False
			)
		from erpnext_enhancements.google_drive.drive_sync import log_sync

		log_sync(
			"Provision Folder", "Success",
			reference_doctype="Customer", reference_name=customer,
			file_name=customer_name, drive_file_id=folder_id,
		)
	except Exception:
		frappe.log_error(
			f"Customer Drive folder failed for {customer}\n{frappe.get_traceback()}",
			"Customer Drive Folder",
		)


def get_drive_service():
	"""Build an authenticated Google Drive v3 service from stored settings.

	Reads the ``Project Folder Google Drive Settings`` single doctype, parses its
	service-account JSON key, and constructs a Drive client scoped to full Drive
	access.

	Returns:
		tuple: ``(service, shared_drive_id)`` where ``service`` is the Drive v3
		resource object and ``shared_drive_id`` is the configured Shared Drive ID
		(may be empty if unset).

	Raises:
		frappe.ValidationError: via ``frappe.throw`` if the service-account JSON
			is not configured or the client fails to initialize.

	Side effects:
		Reads from the DB; opens a Google API client (``cache_discovery=False``).
	"""
	creds_info = get_service_account_info()
	if not creds_info:
		frappe.throw("Service Account JSON not configured in Project Folder Google Drive Settings")

	settings = frappe.get_single("Project Folder Google Drive Settings")
	try:
		creds = service_account.Credentials.from_service_account_info(creds_info, scopes=SCOPES)
		service = build("drive", "v3", credentials=creds, cache_discovery=False)
		return service, settings.shared_drive_id
	except Exception as e:
		frappe.throw(f"Failed to initialize Google Drive service: {e!s}")


def get_service_account_info():
	"""The Drive service-account key, parsed, or ``None`` when not configured.

	**Every reader of the key must come through here.** The field is a
	``Password``, so plain attribute access (``settings.service_account_json``)
	returns Frappe's asterisk placeholder rather than the key — a string that is
	perfectly truthy and fails only later, inside ``json.loads``. Reading it
	directly is therefore a bug that looks like working code.

	It became a Password in v1.211.0 because it had been sitting in cleartext in
	``tabSingles``, readable off the form by anyone who reached it as
	Administrator — which, after the 2026-08-02 intrusion, stopped being
	hypothetical. The encrypted fields on the same site showed asterisks in that
	situation; this one did not.

	Truthiness checks elsewhere ("is Drive configured at all") can keep using the
	plain field: the placeholder is non-empty exactly when a key is stored.
	"""
	settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
	raw = settings.get_password("service_account_json", raise_exception=False)
	if not raw:
		return None
	try:
		return json.loads(raw)
	except ValueError:
		frappe.log_error(
			title="Google Drive",
			message="Project Folder Google Drive Settings > Service Account JSON is not valid JSON.",
		)
		return None


@frappe.whitelist(methods=["POST"])
def set_service_account_key(key_json):
	"""Store the Drive key, after checking it is actually a usable one.

	Needed because the field is a ``Password``: Frappe renders that as a
	single-line masked input, which cannot take a 2 KB multi-line JSON by paste
	without mangling it and then hides the damage behind asterisks.

	Validation is the other half. A key wrong in a way nobody notices does not
	fail here — it fails later, as folder provisioning that silently stops
	working. Each check turns one of those into a sentence at paste time.
	"""
	frappe.only_for("System Manager")

	raw = (key_json or "").strip()
	if not raw:
		frappe.throw("Paste the service account key first.")

	try:
		info = json.loads(raw)
	except ValueError:
		frappe.throw(
			"That is not valid JSON. Paste the whole key file, including the opening and "
			"closing braces — a partial paste is the usual cause."
		)

	if not isinstance(info, dict) or info.get("type") != "service_account":
		frappe.throw("That JSON is not a service account key.")

	missing = [f for f in ("project_id", "private_key", "client_email") if not info.get(f)]
	if missing:
		frappe.throw(
			f"The key is missing: {', '.join(missing)}. That normally means the paste was cut short."
		)

	# A private key that lost its newlines is the classic single-line-paste
	# casualty: it parses fine and fails only when something tries to sign with it.
	if "BEGIN PRIVATE KEY" not in (info.get("private_key") or ""):
		frappe.throw("The private_key in that file looks incomplete.")

	try:
		service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
	except Exception as exc:
		frappe.throw(f"The key parsed but cannot be used: {str(exc)[:200]}")

	settings = frappe.get_single("Project Folder Google Drive Settings")
	settings.set("service_account_json", raw)
	settings.save(ignore_permissions=True)
	frappe.db.commit()
	frappe.clear_document_cache(
		"Project Folder Google Drive Settings", "Project Folder Google Drive Settings"
	)

	return {"ok": True, "client_email": info.get("client_email"), "project_id": info.get("project_id")}


def create_folder(service, name, parent_id, shared_drive_id=None):
	"""Create a Drive folder under ``parent_id`` and return its id and link.

	Args:
		service: Authenticated Drive v3 service (from :func:`get_drive_service`).
		name: Folder name to create.
		parent_id: Drive id of the parent folder/drive.
		shared_drive_id: When set, enables Shared Drive support on the request
			(``supportsAllDrives``).

	Returns:
		tuple: ``(folder_id, web_view_link)`` for the created folder.

	Raises:
		googleapiclient.errors.HttpError: if the API call ultimately fails.

	Side effects:
		Creates a folder via the Google Drive API. Retries up to 5 times with
		exponential backoff on 403/429 responses.
	"""
	file_metadata = {"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]}

	kwargs = {
		"body": file_metadata,
		"fields": "id, webViewLink",
	}

	if shared_drive_id:
		kwargs["supportsAllDrives"] = True

	max_retries = 5
	for attempt in range(max_retries):
		try:
			folder = service.files().create(**kwargs).execute()
			return folder.get("id"), folder.get("webViewLink")
		except HttpError as error:
			if error.resp.status in [403, 429]:
				if attempt < max_retries - 1:
					time.sleep((2**attempt) + 1)
					continue
			raise error


def find_folder(service, name, parent_id, shared_drive_id=None):
	"""Find an existing (non-trashed) folder by name under ``parent_id``.

	Args:
		service: Authenticated Drive v3 service.
		name: Exact folder name to match (single quotes are escaped for the query).
		parent_id: Drive id of the parent to search within.
		shared_drive_id: When set, scopes the search to that Shared Drive.

	Returns:
		str | None: The id of the first matching folder, or ``None`` if none found.

	Side effects:
		Lists files via the Google Drive API. On a 403/429 it sleeps 2s and
		retries once.
	"""
	# Escape for the Drive query grammar: backslashes first, then single quotes —
	# same treatment as drive_link_manager.search_folders. Quote-only escaping
	# left the customer literally named "A\ Typical Design Studio" un-queryable:
	# Drive rejects the stray backslash with HttpError 400 "Invalid Value", once
	# per hourly shadow walk, forever.
	escaped_name = name.replace("\\", "\\\\").replace("'", "\\'")
	query = f"name='{escaped_name}' and '{parent_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"

	kwargs = {"q": query, "spaces": "drive", "fields": "files(id, name)", "pageSize": 1}

	if shared_drive_id:
		kwargs["supportsAllDrives"] = True
		kwargs["includeItemsFromAllDrives"] = True
		kwargs["corpora"] = "drive"
		kwargs["driveId"] = shared_drive_id

	try:
		results = service.files().list(**kwargs).execute()
		items = results.get("files", [])
		if not items:
			return None
		return items[0].get("id")
	except HttpError as error:
		if error.resp.status in [403, 429]:
			time.sleep(2)
			results = service.files().list(**kwargs).execute()
			items = results.get("files", [])
			if not items:
				return None
			return items[0].get("id")
		raise error


def rename_folder(service, file_id, new_name, shared_drive_id=None):
	"""Rename an existing Drive folder (or file) by id and return its id and link.

	Args:
		service: Authenticated Drive v3 service (from :func:`get_drive_service`).
		file_id: Drive id of the folder to rename.
		new_name: New folder name.
		shared_drive_id: When set, enables Shared Drive support on the request
			(``supportsAllDrives``).

	Returns:
		tuple: ``(file_id, web_view_link)`` for the renamed folder.

	Raises:
		googleapiclient.errors.HttpError: if the API call ultimately fails — in
			particular a 404 when the folder no longer exists (deleted/moved).

	Side effects:
		Patches the folder's name via the Google Drive API. Retries up to 5 times
		with exponential backoff on 403/429 (rate-limit / quota) responses.
	"""
	kwargs = {
		"fileId": file_id,
		"body": {"name": new_name},
		"fields": "id, webViewLink",
	}

	if shared_drive_id:
		kwargs["supportsAllDrives"] = True

	max_retries = 5
	for attempt in range(max_retries):
		try:
			folder = service.files().update(**kwargs).execute()
			return folder.get("id"), folder.get("webViewLink")
		except HttpError as error:
			if error.resp.status in [403, 429]:
				if attempt < max_retries - 1:
					time.sleep((2**attempt) + 1)
					continue
			raise error


def get_folder_meta(service, file_id, shared_drive_id=None):
	"""Return ``{id, name, trashed, parents}`` for a Drive folder, or ``None`` if it no
	longer exists (404).

	A read-only probe used before acting on a folder so cleanup stays idempotent: a
	folder that was already deleted/trashed/moved is a no-op rather than an error.
	"""
	kwargs = {"fileId": file_id, "fields": "id, name, trashed, parents"}
	if shared_drive_id:
		kwargs["supportsAllDrives"] = True
	try:
		return service.files().get(**kwargs).execute()
	except HttpError as error:
		if error.resp.status == 404:
			return None
		raise


def move_folder(service, file_id, new_parent_id, shared_drive_id=None):
	"""Reparent a Drive folder under ``new_parent_id``, preserving its contents, and
	return ``(file_id, web_view_link)``.

	Reads the folder's current parents first, then swaps them in one ``files().update``
	(``addParents``/``removeParents``). Within a single Shared Drive this is an
	intra-drive move (allowed). Retries up to 5 times with exponential backoff on
	403/429.
	"""
	meta = get_folder_meta(service, file_id, shared_drive_id)
	previous_parents = ",".join((meta or {}).get("parents", []) or [])

	kwargs = {"fileId": file_id, "addParents": new_parent_id, "fields": "id, webViewLink, parents"}
	if previous_parents:
		kwargs["removeParents"] = previous_parents
	if shared_drive_id:
		kwargs["supportsAllDrives"] = True

	max_retries = 5
	for attempt in range(max_retries):
		try:
			folder = service.files().update(**kwargs).execute()
			return folder.get("id"), folder.get("webViewLink")
		except HttpError as error:
			if error.resp.status in [403, 429] and attempt < max_retries - 1:
				time.sleep((2**attempt) + 1)
				continue
			raise error


def trash_folder(service, file_id, shared_drive_id=None):
	"""Move a Drive folder to the (recoverable) trash and return ``True``, or ``False``
	if it no longer exists (404).

	Uses ``files().update`` with ``trashed=True`` — never a hard ``files().delete`` — so
	an accidental cleanup can be restored from the Shared Drive trash. Retries up to 5
	times with exponential backoff on 403/429.
	"""
	kwargs = {"fileId": file_id, "body": {"trashed": True}, "fields": "id"}
	if shared_drive_id:
		kwargs["supportsAllDrives"] = True

	max_retries = 5
	for attempt in range(max_retries):
		try:
			service.files().update(**kwargs).execute()
			return True
		except HttpError as error:
			if error.resp.status == 404:
				return False
			if error.resp.status in [403, 429] and attempt < max_retries - 1:
				time.sleep((2**attempt) + 1)
				continue
			raise error


#: The subfolders every project folder gets when the settings' template table is empty (it is on
#: production). ``project_files`` also reads it: "Project Management/Pictures" is where a photo or
#: video sent with the Project form's Add Project Files button lands by default.
DEFAULT_PROJECT_FOLDER_TEMPLATE = (
	"Accounting & Legal",
	"Build",
	"Design",
	"Project Management",
	"Project Management/Pictures",
)


def project_folder_paths(project_type=None):
	"""The project subfolder paths, ``/``-separated: the settings' template rows (unscoped ones, plus
	those scoped to ``project_type``), or :data:`DEFAULT_PROJECT_FOLDER_TEMPLATE` when there are none."""
	settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
	rows = settings.get("project_folder_template") or []
	return [
		(row.folder_path or "").strip()
		for row in rows
		if (row.folder_path or "").strip()
		and (not row.project_type or (project_type and row.project_type == project_type))
	] or list(DEFAULT_PROJECT_FOLDER_TEMPLATE)


def create_project_subfolders(service, project_folder_id, shared_drive_id, project_type=None):
	"""Find-or-create the standard project subfolder tree inside a project folder.

	The set of subfolders comes from the ``Project Folder Google Drive Settings``
	template table when configured (rows optionally scoped to a Project Type),
	otherwise a built-in default set. Paths nest via ``/`` (e.g.
	``"Project Management/Pictures"``). Each path segment is **find-or-created**,
	so the call is idempotent and safe to run against a folder that already holds
	some structure or files — e.g. a renamed Opportunity folder.

	Args:
		service: Authenticated Drive v3 service.
		project_folder_id: Drive id of the project folder to populate.
		shared_drive_id: Configured Shared Drive id (enables Shared Drive support).
		project_type: When set, includes template rows scoped to this Project Type
			in addition to the unscoped rows.

	Returns:
		dict: Mapping of each path (e.g. ``"Project Management/Pictures"``) to its
		Drive folder id.

	Side effects:
		Multiple Google Drive API calls (list / create folders).
	"""
	paths = project_folder_paths(project_type)

	created = {}
	for path in paths:
		parent = project_folder_id
		partial = []
		for part in [p.strip() for p in path.split("/") if p.strip()]:
			partial.append(part)
			key = "/".join(partial)
			if key not in created:
				folder_id = find_folder(service, part, parent, shared_drive_id)
				if not folder_id:
					folder_id, _ = create_folder(service, part, parent, shared_drive_id)
				created[key] = folder_id
			parent = created[key]
	return created


def provision_project_folders(project_name_full, party_name, project_type=None):
	"""Create the full Drive folder tree for a new project and return its root.

	Layout created inside the configured Shared Drive::

		<Shared Drive>/
		  <party_name>/                      (reused if it already exists)
		    <project_name_full>/             (the project folder, always created)
		      Accounting & Legal/
		      Build/
		      Design/
		      Project Management/
		        Pictures/

	The customer folder is looked up first and only created if missing; the
	project folder and its subfolders are always created fresh.

	Args:
		project_name_full: Display name for the project folder (e.g.
			``"<project id> <project name>"``).
		party_name: Customer name used as the top-level grouping folder.

	Returns:
		tuple: ``(project_folder_id, web_view_link)`` for the new project folder.
		The caller stores ``project_folder_id`` on ``Project.custom_drive_folder_id``.

	Raises:
		frappe.ValidationError: via ``frappe.throw`` if the Shared Drive ID is not
			configured.

	Side effects:
		Multiple Google Drive API calls (create/list folders).
	"""
	service, shared_drive_id = get_drive_service()

	if not shared_drive_id:
		frappe.throw("Shared Drive ID not configured in Project Folder Google Drive Settings")

	# 1. Resolve Customer Directory
	customer_folder_id = find_folder(service, party_name, shared_drive_id, shared_drive_id)

	if not customer_folder_id:
		customer_folder_id, _ = create_folder(service, party_name, shared_drive_id, shared_drive_id)

	# 2. Create Project Directory
	project_folder_id, web_view_link = create_folder(
		service, project_name_full, customer_folder_id, shared_drive_id
	)

	# 3. Create the standard project subfolder tree inside the project folder.
	create_project_subfolders(service, project_folder_id, shared_drive_id, project_type=project_type)

	return project_folder_id, web_view_link


def provision_project_folder_for_opportunity(
	opp_folder_id, project_folder_name, party_name, project_type=None
):
	"""Provision the Drive folder for a Project created from an Opportunity.

	When the source Opportunity already has a Drive folder (``opp_folder_id`` —
	its ``custom_drive_folder_id``), that folder is **renamed in place** to
	``project_folder_name`` (e.g. ``CRM-OPP-2026-00112 - Smith Residence`` →
	``PRJ-00123 - Smith Residence``) so any files uploaded during the opportunity
	stage stay put, then the standard project subfolder tree is added inside it.
	If the Opportunity has no folder — or its stored id is stale (the folder was
	deleted/moved, surfacing as a 404) — a fresh project folder tree is created
	under the customer instead via :func:`provision_project_folders`.

	Args:
		opp_folder_id: The Opportunity's ``custom_drive_folder_id`` (may be falsy).
		project_folder_name: Target folder name (``"<Project ID> - <Name>"``).
		party_name: Customer name, used as the top-level grouping folder when a
			fresh folder must be created.
		project_type: Optional Project Type for subfolder-template scoping.

	Returns:
		tuple: ``(folder_id, web_view_link)`` for the project folder.

	Side effects:
		Google Drive API calls (rename / list / create folders).
	"""
	service, shared_drive_id = get_drive_service()
	if not shared_drive_id:
		frappe.throw("Shared Drive ID not configured in Project Folder Google Drive Settings")

	if opp_folder_id:
		try:
			folder_id, web_view_link = rename_folder(
				service, opp_folder_id, project_folder_name, shared_drive_id
			)
			create_project_subfolders(
				service, folder_id, shared_drive_id, project_type=project_type
			)
			return folder_id, web_view_link
		except HttpError as error:
			# 404 = the opportunity folder was deleted/moved; fall back to a fresh
			# project folder. Anything else is a real error — re-raise it.
			if error.resp.status != 404:
				raise
			frappe.log_error(
				title="Project Drive Folder",
				message=f"Opportunity Drive folder {opp_folder_id} not found (404); "
				"creating a new project folder instead.",
			)

	return provision_project_folders(project_folder_name, party_name, project_type=project_type)


def enqueue_opportunity_folder(doc, method=None):
	"""Opportunity ``after_insert`` doc_event: queue Drive folder creation when
	enabled (Project Folder Google Drive Settings → Create Opportunity
	Folders). Only Customer-party opportunities get folders (Leads have no
	customer folder to nest under). Best-effort — never blocks the insert."""
	try:
		if (doc.get("opportunity_from") or "") != "Customer" or not doc.get("party_name"):
			return
		settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
		if not cint(settings.get("create_opportunity_folders")):
			return
		if not (settings.get("service_account_json") and settings.get("shared_drive_id")):
			return
		frappe.enqueue(
			"erpnext_enhancements.google_drive.drive_utils.provision_opportunity_folder",
			queue="long",
			opportunity=doc.name,
			enqueue_after_commit=True,
		)
	except Exception:
		frappe.log_error(title="Opportunity Drive Folder enqueue", message=frappe.get_traceback())


def provision_opportunity_folder(opportunity):
	"""Background job: find-or-create ``<Customer>/<Opportunity ID - Name>`` in
	the Shared Drive (e.g. ``CRM-OPP-2026-00112 - Pool Reno``) and store its id on
	``Opportunity.custom_drive_folder_id``."""
	from erpnext_enhancements.google_drive.drive_sync import log_sync

	try:
		if not frappe.db.exists("Opportunity", opportunity):
			return
		opp = frappe.db.get_value(
			"Opportunity", opportunity, ["party_name", "title", "custom_opportunity_name", "opportunity_from"], as_dict=True
		)
		if opp.opportunity_from != "Customer" or not opp.party_name:
			return
		customer_label = (
			frappe.db.get_value("Customer", opp.party_name, "customer_name") or opp.party_name
		)
		service, shared_drive_id = get_drive_service()
		if not shared_drive_id:
			return
		customer_folder_id = find_folder(service, customer_label, shared_drive_id, shared_drive_id)
		if not customer_folder_id:
			customer_folder_id, _ = create_folder(
				service, customer_label, shared_drive_id, shared_drive_id
			)
		# Folder name: "<Opportunity ID> - <Opportunity Name>", e.g.
		# "CRM-OPP-2026-00112 - Smith Residence". Prefer the custom Opportunity
		# Name, falling back to the built-in title, then the bare ID.
		opp_label = opp.custom_opportunity_name or opp.title
		folder_name = f"{opportunity} - {opp_label}".strip(" -") if opp_label else opportunity
		folder_id = find_folder(service, folder_name, customer_folder_id, shared_drive_id)
		if not folder_id:
			folder_id, _ = create_folder(service, folder_name, customer_folder_id, shared_drive_id)
		if folder_id and frappe.db.has_column("Opportunity", "custom_drive_folder_id"):
			frappe.db.set_value(
				"Opportunity", opportunity, "custom_drive_folder_id", folder_id,
				update_modified=False,
			)
		log_sync(
			"Provision Folder", "Success",
			reference_doctype="Opportunity", reference_name=opportunity,
			file_name=folder_name, drive_file_id=folder_id,
		)
	except Exception:
		frappe.log_error(
			f"Opportunity Drive folder failed for {opportunity}\n{frappe.get_traceback()}",
			"Opportunity Drive Folder",
		)


def resweep_missing_drive_folders():
	"""Daily: re-enqueue Drive-folder provisioning for Customers/Opportunities that never
	got a folder.

	``enqueue_customer_folder`` / ``enqueue_opportunity_folder`` fire ``after_commit``, but a
	prod deploy still FLUSHDBs the queue redis between commit and execution and destroys the
	queued job — the confirmed cause of the historical "batch of Drive folders never created"
	incident. A job lost that way writes no Drive Sync Log row, so ``retry_failed_syncs`` never
	sees it, and ``reconcile_drive_links`` only detects folders that existed and were deleted.
	Both provisioners are find-or-create, so re-enqueuing is idempotent.
	"""
	try:
		settings = frappe.get_cached_doc("Project Folder Google Drive Settings")
	except Exception:
		return
	if not (settings.get("service_account_json") and settings.get("shared_drive_id")):
		return

	if cint(settings.get("create_customer_folders")) and frappe.db.has_column(
		"Customer", "custom_drive_folder_id"
	):
		for name in frappe.get_all(
			"Customer",
			filters={"custom_drive_folder_id": ["in", ["", None]]},
			pluck="name",
			limit_page_length=100,
		):
			frappe.enqueue(
				"erpnext_enhancements.google_drive.drive_utils.provision_customer_folder",
				queue="long",
				customer=name,
			)

	if cint(settings.get("create_opportunity_folders")) and frappe.db.has_column(
		"Opportunity", "custom_drive_folder_id"
	):
		for name in frappe.get_all(
			"Opportunity",
			filters={
				"custom_drive_folder_id": ["in", ["", None]],
				"opportunity_from": "Customer",
				"party_name": ["is", "set"],
			},
			pluck="name",
			limit_page_length=100,
		):
			frappe.enqueue(
				"erpnext_enhancements.google_drive.drive_utils.provision_opportunity_folder",
				queue="long",
				opportunity=name,
			)
