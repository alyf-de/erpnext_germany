# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

"""
Collect the files of the accounting documents for the tax advisor in a ZIP file.

A document is part of the ZIP file once. Later runs skip it, unless *Allow
Duplicates* is set. Documents without attachments are not included and are
therefore considered again in the next run. Selecting by "in the period and not
included yet" catches documents that were submitted after the previous export was
created, as long as the From Date reaches back far enough. The From Date is
mandatory, so the Documents table does not grow with the age of the company.
"""

import hashlib
import os
import zipfile
from collections import defaultdict
from urllib.parse import quote

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import DocType

from erpnext_germany.erpnext_germany.doctype.gdpdu_export.gdpdu_export import PERIOD_FIELDS, get_period_field

PRINT_FORMAT = "Accountant Export Cancelled Documents"
ATTACH_FIELDTYPES = ("Attach", "Attach Image")
DATE_FIELDTYPES = ("Date", "Datetime")
# DocTypes whose date is not found by `get_period_field`
DATE_FIELDS = {"Asset": "purchase_date", "Business Trip": "to_date"}
BUILT_IN_DOCTYPES = (
	"Asset",
	"Business Trip",
	"Delivery Note",
	"Expense Claim",
	"Journal Entry",
	"Payment Entry",
	"Purchase Invoice",
	"Purchase Receipt",
	"Sales Invoice",
)


class AccountantExport(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext_germany.erpnext_germany.doctype.accountant_export_cancelled_document.accountant_export_cancelled_document import (  # noqa: E501
			AccountantExportCancelledDocument,
		)
		from erpnext_germany.erpnext_germany.doctype.accountant_export_doctype.accountant_export_doctype import (  # noqa: E501
			AccountantExportDocType,
		)
		from erpnext_germany.erpnext_germany.doctype.accountant_export_document.accountant_export_document import (  # noqa: E501
			AccountantExportDocument,
		)

		allow_duplicates: DF.Check
		amended_from: DF.Link | None
		cancelled_documents: DF.Table[AccountantExportCancelledDocument]
		company: DF.Link
		doctypes: DF.Table[AccountantExportDocType]
		documents: DF.Table[AccountantExportDocument]
		from_date: DF.Date
		to_date: DF.Date
		zip_file: DF.Link | None
	# end: auto-generated types

	def before_insert(self):
		if not self.doctypes:
			self.extend("doctypes", get_default_doctypes())

		# the mandatory check runs later, without a period the query would cover all documents
		if self.from_date and self.to_date:
			self.fill_documents()

	def validate(self):
		self.validate_from_to_dates("from_date", "to_date")

		validate_doctypes(self.doctypes)

		# set if the documents were just filled, e.g. by "Refresh Documents"
		documents_filled = self.flags.pop("documents_filled", False)
		if not self.is_new() and not documents_filled:
			if self.docstatus == 0 and self.filters_changed():
				self.fill_documents()
			else:
				self.keep_documents()

		if self.docstatus == 0:
			self.show_other_drafts()

	def filters_changed(self) -> bool:
		"""Return whether the documents table is based on other filters than the current ones."""
		before = self.get_doc_before_save()
		if not before:
			return False

		def get_filters(doc):
			return (
				doc.from_date and str(doc.from_date),
				doc.to_date and str(doc.to_date),
				bool(doc.allow_duplicates),
				[(row.reference_doctype, row.attach_field or None) for row in doc.doctypes],
			)

		return get_filters(before) != get_filters(self)

	def keep_documents(self):
		"""Only the server sets the documents. Ignore the rows that the client sends."""
		before = self.get_doc_before_save()
		if not before:
			return

		for fieldname in ("documents", "cancelled_documents"):
			self.set(fieldname, [row.as_dict() for row in before.get(fieldname)])

	def show_other_drafts(self):
		"""Two drafts can contain the same documents. Only the first one submitted should export them."""
		other_drafts = frappe.get_all(
			"Accountant Export",
			filters={"company": self.company, "docstatus": 0, "name": ("!=", self.name)},
			pluck="name",
		)
		if not other_drafts:
			return

		frappe.msgprint(
			_(
				"There are other draft Accountant Exports for {0}: {1}. They may contain the same documents. Please submit or delete them first, and refresh the documents of this one afterwards."  # noqa: E501
			).format(self.company, ", ".join(other_drafts)),
			title=_("Other Drafts"),
			indicator="orange",
		)

	@frappe.whitelist()
	def refresh_documents(self):
		if self.docstatus != 0:
			frappe.throw(_("Documents can only be refreshed before submitting."))

		self.check_permission("write")
		self.fill_documents()
		self.save()

	def before_submit(self):
		self.update_attachment_counts()
		self.validate_not_empty()
		self.validate_not_included_yet()
		self.validate_cancellations_not_reported_yet()
		self.validate_still_eligible()

	def on_submit(self):
		# Building the ZIP file can take longer than a web request may run. "Queue in
		# Background" therefore submits in a worker. If the submit fails, the rollback
		# removes the incomplete ZIP file.
		self.create_zip_file()

	def on_cancel(self):
		# A later export may list this one as Previous Accountant Export. For static
		# links, `ignore_links_on_delete` applies on delete only, not on cancel.
		self.ignore_linked_doctypes = ("Accountant Export",)

	def fill_documents(self):
		"""Find the documents to be exported, as well as the cancelled ones."""
		validate_doctypes(self.doctypes)

		documents = []
		for row in self.doctypes:
			names = self.get_document_names(row.reference_doctype)
			attachments = get_attachments(row.reference_doctype, names, row.attach_field)
			documents.extend(
				{
					"reference_doctype": row.reference_doctype,
					"reference_name": name,
					"attachments": len(attachments.get(name, [])),
				}
				for name in names
			)

		# stable sort: within the same count, the documents stay ordered by DocType and date
		documents.sort(key=lambda document: document["attachments"])
		self.set("documents", documents)
		self.set("cancelled_documents", self.get_cancelled_documents())
		self.show_documents_without_attachments()
		self.flags.documents_filled = True

	def get_document_names(self, doctype: str) -> list[str]:
		"""
		Return the submitted documents between From Date and To Date, in order of their date.

		The accountant needs the full picture, so the documents are not limited by
		the user's permissions. Instead, only Accounts Manager and System Manager
		have access to Accountant Export (and its ZIP file).
		"""
		date_field = get_date_field(doctype)
		filters = {
			"company": self.company,
			"docstatus": 1,
			date_field: ("between", [self.from_date, self.to_date]),
		}

		names = frappe.get_all(doctype, filters=filters, pluck="name", order_by=f"{date_field} asc, name asc")

		if self.allow_duplicates:
			return names

		included = get_included_documents(doctype)
		return [name for name in names if name not in included]

	def get_cancelled_documents(self) -> list[dict]:
		"""
		Return the documents that were included in a previous export and have been cancelled since.

		This includes deleted documents: a submitted document has to be cancelled before it can be deleted.
		"""
		cancelled = []
		for doctype, included in get_included_documents_by_doctype(self.company).items():
			reported = get_reported_cancelled_documents(doctype)
			names = get_no_longer_submitted_documents(doctype, self.company)
			cancelled.extend(
				{
					"reference_doctype": doctype,
					"reference_name": name,
					"previous_accountant_export": included[name],
				}
				for name in sorted(names)
				if name in included and name not in reported
			)

		return cancelled

	def show_documents_without_attachments(self):
		counts = defaultdict(int)
		for row in self.documents:
			if not row.attachments:
				counts[row.reference_doctype] += 1

		if not counts:
			return

		frappe.msgprint(
			_(
				"There are {0} without attachments. They are not included in the ZIP file and will be considered again in the next Accountant Export."  # noqa: E501
			).format(
				", ".join(
					_("{0} documents of type {1}").format(count, _(doctype))
					for doctype, count in counts.items()
				)
			),
			title=_("Documents without Attachments"),
			indicator="orange",
		)

	def update_attachment_counts(self):
		"""Files may have been added or removed since the documents were refreshed."""
		attach_fields = {row.reference_doctype: row.attach_field for row in self.doctypes}

		for doctype, rows in self.get_documents_by_doctype().items():
			if doctype not in attach_fields:
				frappe.throw(_("{0} is not selected in the DocTypes table.").format(_(doctype)))

			attachments = get_attachments(
				doctype, [row.reference_name for row in rows], attach_fields[doctype]
			)
			for row in rows:
				row.attachments = len(attachments.get(row.reference_name, []))

	def validate_not_empty(self):
		"""Without attachments and cancelled documents, the ZIP file would be empty."""
		if self.cancelled_documents or any(row.attachments for row in self.documents):
			return

		frappe.throw(
			_("There are no attachments and no cancelled documents to export."),
			title=_("Nothing to Export"),
		)

	def validate_not_included_yet(self):
		"""Another export, e.g. a second draft, may have included the same documents in the meantime."""
		if self.allow_duplicates:
			return

		for doctype, rows in self.get_documents_by_doctype(with_attachments_only=True).items():
			included = get_included_documents(doctype)
			if duplicates := [row.reference_name for row in rows if row.reference_name in included]:
				frappe.throw(
					_(
						"These documents of type {0} are already included in another Accountant Export: {1}. Please refresh the documents."  # noqa: E501
					).format(_(doctype), ", ".join(duplicates)),
					title=_("Already Included"),
				)

	def validate_cancellations_not_reported_yet(self):
		"""Another export, e.g. a second draft, may have reported the same cancellations in the meantime."""
		cancelled = defaultdict(list)
		for row in self.cancelled_documents:
			cancelled[row.reference_doctype].append(row.reference_name)

		for doctype, names in cancelled.items():
			reported = get_reported_cancelled_documents(doctype)
			if duplicates := [name for name in names if name in reported]:
				frappe.throw(
					_(
						"The cancellation of these documents of type {0} is already reported in another Accountant Export: {1}. Please refresh the documents."  # noqa: E501
					).format(_(doctype), ", ".join(duplicates)),
					title=_("Already Reported"),
				)

	def validate_still_eligible(self):
		"""Documents may have been cancelled or changed since the documents were refreshed."""
		for doctype, rows in self.get_documents_by_doctype(with_attachments_only=True).items():
			eligible = set(self.get_document_names(doctype))
			if ineligible := [row.reference_name for row in rows if row.reference_name not in eligible]:
				frappe.throw(
					_(
						"These documents of type {0} no longer match the filters, for example because they were cancelled: {1}. Please refresh the documents."  # noqa: E501
					).format(_(doctype), ", ".join(ineligible)),
					title=_("Documents Changed"),
				)

	def get_documents_by_doctype(self, with_attachments_only: bool = False) -> dict[str, list]:
		documents = defaultdict(list)
		for row in self.documents:
			if with_attachments_only and not row.attachments:
				continue

			documents[row.reference_doctype].append(row)

		return documents

	def create_zip_file(self):
		attach_fields = {row.reference_doctype: row.attach_field for row in self.doctypes}
		file_name = get_unique_file_name(f"{self.name}.zip")
		path = frappe.get_site_path("private", "files", file_name)
		frappe.db.after_rollback.add(lambda: os.path.exists(path) and os.remove(path))

		with zipfile.ZipFile(path, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
			arcnames = set()
			for doctype, rows in self.get_documents_by_doctype(with_attachments_only=True).items():
				names = [row.reference_name for row in rows]
				attachments = get_attachments(doctype, names, attach_fields.get(doctype))
				for name in names:
					for file in attachments.get(name, []):
						arcname = get_unique_arcname(
							f"{doctype}/{quote(name, safe='')}/{file.file_name}", arcnames
						)
						archive.write(get_full_path(doctype, file), arcname=arcname)

			if self.cancelled_documents:
				archive.writestr(
					f"{_('Cancelled Documents')}.pdf",
					# printing flags the document as `in_print`, which turns `save` into a no-op
					frappe.get_print(
						self.doctype, self.name, PRINT_FORMAT, doc=frappe.get_doc(self.as_dict()), as_pdf=True
					),
				)

		file_url = f"/private/files/{file_name}"
		file_size = os.path.getsize(path)
		content_hash = get_content_hash(path)
		# Frappe removes a file from disk only if no other File has the same hash. A second,
		# identical ZIP file would therefore remain on disk, so the existing one is shared.
		if existing_file_url := get_existing_file_url(content_hash):
			os.remove(path)
			file_url = existing_file_url

		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_name,
				"file_url": file_url,
				"file_size": file_size,
				"is_private": 1,
				"attached_to_doctype": self.doctype,
				"attached_to_name": self.name,
			}
		)
		# the archive is already on disk, it must not be read into memory (and limited
		# by the maximum upload size) again
		file.flags.copy_from_existing_file = True
		# this skips the content hash, without it the file is not removed from disk on delete
		file.content_hash = content_hash
		file.insert(ignore_permissions=True)
		self.db_set("zip_file", file.name)


@frappe.whitelist()
def get_allowed_doctypes() -> list[str]:
	"""Return the built-in DocTypes and the ones added in ERPNext Germany Settings."""
	settings = frappe.get_single("ERPNext Germany Settings")
	doctypes = []
	for doctype in (
		*BUILT_IN_DOCTYPES,
		*(row.reference_doctype for row in settings.accountant_export_doctypes),
	):
		# a DocType may have been deleted or changed since it was added to the settings
		if doctype and doctype not in doctypes and not get_ineligibility_reason(doctype):
			doctypes.append(doctype)

	return doctypes


def get_ineligibility_reason(doctype: str) -> str | None:
	"""Return why the documents of a DocType cannot be exported, or None if they can."""
	if doctype == "Accountant Export":
		return _("{0} cannot export itself.").format(_(doctype))

	# Expense Claim is part of HRMS, which may not be installed
	if not frappe.db.exists("DocType", doctype):
		return _("{0} does not exist.").format(doctype)

	meta = frappe.get_meta(doctype)
	if meta.istable or meta.issingle or meta.is_virtual:
		return _("{0} is a child table, a single or a virtual DocType.").format(_(doctype))

	if not meta.is_submittable:
		return _("{0} is not submittable.").format(_(doctype))

	company = meta.get_field("company")
	if not company or company.fieldtype != "Link" or company.options != "Company":
		return _("{0} has no field {1} that links to a Company.").format(_(doctype), "company")

	if not get_date_field(doctype):
		return _("{0} has none of the date fields {1}.").format(_(doctype), ", ".join(PERIOD_FIELDS))

	return None


def get_date_field(doctype: str) -> str | None:
	"""Return the date that decides whether a document is in the period, e.g. Asset has no posting date."""
	meta = frappe.get_meta(doctype)
	fieldname = DATE_FIELDS.get(doctype) or get_period_field(meta)
	df = fieldname and meta.get_field(fieldname)
	return fieldname if df and df.fieldtype in DATE_FIELDTYPES else None


@frappe.whitelist()
def get_default_doctypes() -> list[dict]:
	"""Return the DocTypes marked as default in ERPNext Germany Settings, or all built-in ones."""
	frappe.has_permission("Accountant Export", "create", throw=True)
	allowed = get_allowed_doctypes()
	settings = frappe.get_single("ERPNext Germany Settings")
	defaults = [
		{"reference_doctype": row.reference_doctype, "attach_field": row.attach_field}
		for row in settings.accountant_export_doctypes
		if row.is_default and row.reference_doctype in allowed
	]

	return defaults or [{"reference_doctype": doctype} for doctype in allowed if doctype in BUILT_IN_DOCTYPES]


def validate_doctypes(rows):
	"""Validate the DocTypes table of an Accountant Export against the allowed DocTypes."""
	allowed = get_allowed_doctypes()
	for row in rows:
		if row.reference_doctype not in allowed:
			frappe.throw(
				_("Row {0}: {1} is not supported. Please select one of {2}.").format(
					row.idx, _(row.reference_doctype), ", ".join(_(doctype) for doctype in allowed)
				)
			)

	validate_doctype_rows(rows)


def validate_eligible_doctypes(rows):
	"""Validate the DocTypes table of ERPNext Germany Settings, which extends the allowed DocTypes."""
	for row in rows:
		if reason := get_ineligibility_reason(row.reference_doctype):
			frappe.throw(_("Row {0}: {1}").format(row.idx, reason))

	validate_doctype_rows(rows)


def validate_doctype_rows(rows):
	seen = set()
	for row in rows:
		if row.reference_doctype in seen:
			frappe.throw(
				_("Row {0}: {1} is selected more than once.").format(row.idx, _(row.reference_doctype))
			)

		seen.add(row.reference_doctype)

		if row.attach_field:
			df = frappe.get_meta(row.reference_doctype).get_field(row.attach_field)
			if not df or df.fieldtype not in ATTACH_FIELDTYPES:
				frappe.throw(
					_("Row {0}: {1} is not an attach field of {2}.").format(
						row.idx, row.attach_field, _(row.reference_doctype)
					)
				)


def get_attachments(doctype: str, names: list[str], attach_field: str | None = None) -> dict[str, list]:
	"""
	Return the files attached to the given documents, by document name.

	If an attach field is set, only the file referenced in that field is returned.
	Files stored elsewhere, e.g. in S3, are returned as well: the document must not be
	marked as exported without them, so `get_full_path` stops the submission.
	"""
	if not names:
		return {}

	files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": doctype, "attached_to_name": ("in", names), "is_folder": 0},
		fields=["name", "attached_to_name", "file_name", "file_url", "is_private"],
		order_by="creation asc",
	)

	if attach_field:
		values = dict(
			frappe.get_all(
				doctype,
				filters={"name": ("in", names)},
				fields=["name", attach_field],
				as_list=True,
			)
		)
		files = [
			file for file in files if file.file_url and file.file_url == values.get(file.attached_to_name)
		]

	attachments = defaultdict(list)
	for file in files:
		attachments[file.attached_to_name].append(file)

	return attachments


def get_included_documents(doctype: str) -> set[str]:
	"""Return the documents that are part of the ZIP file of a submitted Accountant Export."""
	document = DocType("Accountant Export Document")
	export = DocType("Accountant Export")
	return set(
		frappe.qb.from_(document)
		.join(export)
		.on(document.parent == export.name)
		.select(document.reference_name)
		.where(
			(export.docstatus == 1)
			& (document.parenttype == "Accountant Export")
			& (document.parentfield == "documents")
			& (document.reference_doctype == doctype)
			& (document.attachments > 0)
		)
		.run(pluck=True)
	)


def get_included_documents_by_doctype(company: str) -> dict[str, dict[str, str]]:
	"""Return {doctype: {name: latest Accountant Export}} for everything included for the company."""
	document = DocType("Accountant Export Document")
	export = DocType("Accountant Export")
	rows = (
		frappe.qb.from_(document)
		.join(export)
		.on(document.parent == export.name)
		.select(document.reference_doctype, document.reference_name, export.name)
		.where(
			(export.docstatus == 1)
			& (export.company == company)
			& (document.parenttype == "Accountant Export")
			& (document.parentfield == "documents")
			& (document.attachments > 0)
		)
		.orderby(export.creation)
		.run()
	)

	included = defaultdict(dict)
	for doctype, name, export_name in rows:
		included[doctype][name] = export_name

	return included


def get_no_longer_submitted_documents(doctype: str, company: str) -> set[str]:
	"""
	Return the documents included for the company that are cancelled or do not exist anymore.

	This uses the current status of each document, not *Deleted Document*: a deleted
	draft can have the same name as a document that was submitted and exported later.
	"""
	document = DocType("Accountant Export Document")
	export = DocType("Accountant Export")
	query = (
		frappe.qb.from_(document)
		.join(export)
		.on(document.parent == export.name)
		.select(document.reference_name)
		.distinct()
		.where(
			(export.docstatus == 1)
			& (export.company == company)
			& (document.parenttype == "Accountant Export")
			& (document.parentfield == "documents")
			& (document.reference_doctype == doctype)
			& (document.attachments > 0)
		)
	)

	# A DocType added in ERPNext Germany Settings may have been deleted, with all its
	# documents. Frappe keeps the table of a deleted DocType, with documents that look submitted.
	if not frappe.db.exists("DocType", doctype) or not frappe.db.table_exists(doctype):
		return set(query.run(pluck=True))

	source = DocType(doctype)
	return set(
		query.left_join(source)
		.on(source.name == document.reference_name)
		.where(source.name.isnull() | (source.docstatus == 2))
		.run(pluck=True)
	)


def get_reported_cancelled_documents(doctype: str) -> set[str]:
	"""Return the cancelled documents that are already listed in a submitted Accountant Export."""
	cancelled = DocType("Accountant Export Cancelled Document")
	export = DocType("Accountant Export")
	return set(
		frappe.qb.from_(cancelled)
		.join(export)
		.on(cancelled.parent == export.name)
		.select(cancelled.reference_name)
		.where(
			(export.docstatus == 1)
			& (cancelled.parenttype == "Accountant Export")
			& (cancelled.reference_doctype == doctype)
		)
		.run(pluck=True)
	)


def get_full_path(doctype: str, file) -> str:
	if not (file.file_url or "").startswith(("/files/", "/private/files/")):
		frappe.throw(
			_(
				"The file {0} attached to {1} {2} is not stored on this server, for example because it is in S3. It cannot be added to the ZIP file."  # noqa: E501
			).format(file.file_name, _(doctype), file.attached_to_name),
			title=_("File not Readable"),
		)

	path = os.path.realpath(frappe.get_doc("File", file.name).get_full_path())
	files_dirs = (
		os.path.realpath(frappe.get_site_path("public", "files")),
		os.path.realpath(frappe.get_site_path("private", "files")),
	)
	if not any(os.path.commonpath([path, files_dir]) == files_dir for files_dir in files_dirs):
		frappe.throw(
			_("The file {0} attached to {1} {2} is not located in the files folder of this site.").format(
				file.file_name, _(doctype), file.attached_to_name
			),
			title=_("File not Readable"),
		)

	if not os.path.exists(path):
		frappe.throw(
			_("The file {0} attached to {1} {2} does not exist on disk.").format(
				file.file_name, _(doctype), file.attached_to_name
			),
			title=_("File not Readable"),
		)

	return path


def get_existing_file_url(content_hash: str) -> str | None:
	"""Return the URL of a private file on disk with the same content, if there is one."""
	for file_url in frappe.get_all(
		"File",
		filters={"content_hash": content_hash, "is_private": 1, "is_folder": 0},
		pluck="file_url",
		order_by="creation asc",
	):
		if not (file_url or "").startswith("/private/files/"):
			continue

		file_name = file_url.removeprefix("/private/files/")
		if "/" not in file_name and os.path.exists(frappe.get_site_path("private", "files", file_name)):
			return file_url

	return None


def get_content_hash(path: str) -> str:
	"""Same hash as `frappe.core.doctype.file.utils.get_content_hash`, but read in chunks.

	Only used for the archive created in `create_zip_file`, whose path is built from the
	site's private files folder and the server-generated document name.
	"""
	with open(path, "rb") as f:  # nosemgrep
		return hashlib.file_digest(f, lambda: hashlib.md5(usedforsecurity=False)).hexdigest()


def get_unique_file_name(file_name: str) -> str:
	if not os.path.exists(frappe.get_site_path("private", "files", file_name)):
		return file_name

	stem, extension = os.path.splitext(file_name)
	return f"{stem}-{frappe.generate_hash(length=6)}{extension}"


def get_unique_arcname(arcname: str, arcnames: set[str]) -> str:
	"""Two files of one document may share a name, the second one must not overwrite the first."""
	stem, extension = os.path.splitext(arcname)
	candidate = arcname
	counter = 1
	while candidate in arcnames:
		candidate = f"{stem} ({counter}){extension}"
		counter += 1

	arcnames.add(candidate)
	return candidate
