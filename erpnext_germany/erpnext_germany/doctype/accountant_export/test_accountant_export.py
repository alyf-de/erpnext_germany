# Copyright (c) 2026, ALYF GmbH and Contributors
# See license.txt

import glob
import os
import zipfile
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from erpnext.assets.doctype.asset.test_asset import create_asset
from erpnext.setup.doctype.employee.test_employee import make_employee
from frappe.desk.form.linked_with import get_submitted_linked_docs
from frappe.utils import add_days, today

from erpnext_germany.erpnext_germany.doctype.accountant_export.accountant_export import (
	BUILT_IN_DOCTYPES,
	PRINT_FORMAT,
	get_allowed_doctypes,
	get_date_field,
	get_default_doctypes,
	get_unique_arcname,
)
from erpnext_germany.tests.utils import ERPNextGermanyTestSuite

COMPANY = "_Test Company"


class IntegrationTestAccountantExport(ERPNextGermanyTestSuite):
	def setUp(self):
		self.with_file = make_journal_entry()
		attach_file(self.with_file, "invoice.txt")
		self.without_file = make_journal_entry()

	def test_documents_are_counted_and_ordered(self):
		export = make_export()
		counts = get_counts(export)

		self.assertEqual(counts[self.with_file.name], 1)
		self.assertEqual(counts[self.without_file.name], 0)
		attachments = [row.attachments for row in export.documents]
		self.assertEqual(attachments, sorted(attachments))

	def test_zip_file_holds_the_attachments(self):
		export = make_export()
		export.submit()

		names = get_zip_names(export)
		self.assertIn(f"Journal Entry/{self.with_file.name}/invoice.txt", names)
		self.assertFalse(any(self.without_file.name in name for name in names))

	def test_included_documents_are_skipped_later(self):
		make_export().submit()

		counts = get_counts(make_export())
		self.assertNotIn(self.with_file.name, counts)
		# without attachment it was not part of the ZIP file, so it is considered again
		self.assertEqual(counts[self.without_file.name], 0)

	def test_allow_duplicates(self):
		make_export().submit()

		counts = get_counts(make_export(allow_duplicates=1))
		self.assertEqual(counts[self.with_file.name], 1)

	def test_second_draft_cannot_include_the_same_documents(self):
		first, second = make_export(), make_export()
		first.submit()

		self.assertRaises(frappe.ValidationError, second.submit)

		attach_file(self.without_file, "receipt.txt")
		second.reload()
		second.refresh_documents()
		self.assertNotIn(self.with_file.name, get_counts(second))
		second.submit()

	def test_second_draft_with_duplicates_allowed_can_be_submitted(self):
		first, second = make_export(), make_export(allow_duplicates=1)
		first.submit()
		second.submit()

		self.assertIn(f"Journal Entry/{self.with_file.name}/invoice.txt", get_zip_names(second))

	def test_cancelled_document_cannot_be_submitted(self):
		export = make_export()
		self.with_file.reload()
		self.with_file.cancel()

		self.assertRaises(frappe.ValidationError, export.submit)

		attach_file(self.without_file, "receipt.txt")
		export.reload()
		export.refresh_documents()
		self.assertNotIn(self.with_file.name, get_counts(export))
		export.submit()

	def test_document_outside_the_period_cannot_be_submitted(self):
		export = make_export()
		frappe.db.set_value("Journal Entry", self.with_file.name, "posting_date", add_days(today(), 1))

		self.assertRaises(frappe.ValidationError, export.submit)

	def test_documents_sent_by_the_client_are_ignored(self):
		export = make_export()
		other = make_journal_entry()
		attach_file(other, "other.txt")
		export.append("documents", {"reference_doctype": "Journal Entry", "reference_name": other.name})
		export.documents = [row for row in export.documents if row.reference_name != self.with_file.name]
		export.save()

		counts = get_counts(export)
		self.assertIn(self.with_file.name, counts)
		self.assertNotIn(other.name, counts)

		export.append("documents", {"reference_doctype": "Journal Entry", "reference_name": other.name})
		export.submit()
		self.assertNotIn(other.name, get_counts(export))

	def test_late_submissions_are_included(self):
		"""A document dated before the previous export is picked up by the next one."""
		make_export().submit()
		late = make_journal_entry(posting_date=add_days(today(), -1))
		attach_file(late, "late.txt")

		self.assertEqual(get_counts(make_export())[late.name], 1)

	def test_from_date_limits_the_documents(self):
		counts = get_counts(make_export(from_date=add_days(today(), 1), to_date=add_days(today(), 1)))
		self.assertNotIn(self.with_file.name, counts)

	def test_from_date_is_mandatory(self):
		self.assertRaises(frappe.MandatoryError, make_export, from_date=None)

	def test_export_without_attachments_cannot_be_submitted(self):
		export = make_export()
		# "Protect Attached Files" prevents deleting them through the File document
		frappe.db.delete(
			"File", {"attached_to_doctype": "Journal Entry", "attached_to_name": self.with_file.name}
		)

		self.assertRaises(frappe.ValidationError, export.submit)

	def test_remote_file_stops_the_submit(self):
		"""A file in S3 must not be left out silently, the document would count as exported."""
		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "remote.pdf",
				"file_url": "https://example.com/remote.pdf",
				"attached_to_doctype": "Journal Entry",
				"attached_to_name": self.with_file.name,
			}
		).insert()

		export = make_export()
		self.assertEqual(get_counts(export)[self.with_file.name], 2)
		self.assertRaisesRegex(frappe.ValidationError, "remote.pdf", export.submit)

	def test_files_added_before_submit_are_counted(self):
		export = make_export()
		attach_file(self.without_file, "receipt.txt")
		export.submit()

		self.assertEqual(get_counts(export)[self.without_file.name], 1)
		self.assertIn(f"Journal Entry/{self.without_file.name}/receipt.txt", get_zip_names(export))

	def test_cancelled_documents_are_reported_once(self):
		previous = make_export()
		previous.submit()
		self.with_file.reload()
		self.with_file.cancel()

		export = make_export()
		cancelled = {row.reference_name: row for row in export.cancelled_documents}
		self.assertEqual(cancelled[self.with_file.name].previous_accountant_export, previous.name)

		html = frappe.get_print(
			export.doctype, export.name, PRINT_FORMAT, doc=frappe.get_doc(export.as_dict())
		)
		self.assertIn(self.with_file.name, html)

		# the print format is rendered in `on_submit`, only the PDF engine is replaced
		with patch_pdf_generator() as get_pdf:
			export.submit()

		self.assertIn(self.with_file.name, get_pdf.call_args.kwargs["html"])
		self.assertEqual(get_zip_content(export, "Cancelled Documents.pdf"), b"%PDF-1.4")

		later = make_export()
		self.assertNotIn(self.with_file.name, [row.reference_name for row in later.cancelled_documents])

	def test_second_draft_cannot_report_the_same_cancellation(self):
		make_export().submit()
		self.with_file.reload()
		self.with_file.cancel()

		first, second = make_export(), make_export()
		self.assertIn(self.with_file.name, [row.reference_name for row in second.cancelled_documents])
		with patch_pdf_generator():
			first.submit()

		self.assertRaises(frappe.ValidationError, second.submit)

		second.reload()
		second.refresh_documents()
		self.assertNotIn(self.with_file.name, [row.reference_name for row in second.cancelled_documents])

	def test_previous_export_can_be_cancelled(self):
		previous = make_export()
		previous.submit()
		self.with_file.reload()
		self.with_file.cancel()

		export = make_export()
		with patch_pdf_generator():
			export.submit()

		self.assertEqual(export.cancelled_documents[0].previous_accountant_export, previous.name)
		previous.reload()
		previous.cancel()

	def test_export_is_not_cancelled_with_its_documents(self):
		export = make_export()
		export.submit()

		linked = get_submitted_linked_docs("Journal Entry", self.with_file.name)
		self.assertNotIn("Accountant Export", [doc["doctype"] for doc in linked["docs"]])

	@ERPNextGermanyTestSuite.change_settings("Accounts Settings", {"delete_linked_ledger_entries": 1})
	def test_deleted_documents_are_reported(self):
		previous = make_export()
		previous.submit()
		self.with_file.reload()
		self.with_file.cancel()
		frappe.delete_doc("Journal Entry", self.with_file.name)

		cancelled = {row.reference_name: row for row in make_export().cancelled_documents}
		self.assertEqual(cancelled[self.with_file.name].previous_accountant_export, previous.name)

	def test_deleted_draft_with_the_same_name_is_not_reported(self):
		"""A deleted draft can share its name with a document that is submitted and exported later."""
		make_export().submit()
		frappe.get_doc(
			{
				"doctype": "Deleted Document",
				"deleted_doctype": "Journal Entry",
				"deleted_name": self.with_file.name,
				"data": "{}",
			}
		).insert(ignore_permissions=True)

		cancelled = [row.reference_name for row in make_export().cancelled_documents]
		self.assertNotIn(self.with_file.name, cancelled)

	def test_cancelled_documents_without_previous_export_are_ignored(self):
		self.with_file.reload()
		self.with_file.cancel()

		cancelled = [row.reference_name for row in make_export().cancelled_documents]
		self.assertNotIn(self.with_file.name, cancelled)

	def test_from_date_after_to_date_is_rejected(self):
		# e.g. an API update of one date: the other one is loaded as a date object
		export = frappe.get_doc("Accountant Export", make_export().name)
		export.from_date = add_days(today(), 1)
		self.assertRaises(frappe.ValidationError, export.save)

	def test_company_cannot_be_changed(self):
		export = make_export()
		export.company = frappe.db.get_value("Company", {"name": ("!=", COMPANY)})
		self.assertRaises(frappe.CannotChangeConstantError, export.save)

	def test_changed_filters_refresh_the_documents(self):
		export = make_export()
		self.assertIn(self.with_file.name, get_counts(export))

		export.from_date = export.to_date = add_days(today(), 1)
		export.save()
		self.assertNotIn(self.with_file.name, get_counts(export))

	def test_other_drafts_are_shown(self):
		draft = make_export()
		frappe.message_log.clear()
		make_export()

		self.assertTrue(any(draft.name in str(message) for message in frappe.message_log))

	def test_unsupported_doctype_is_rejected(self):
		export = make_export(doctypes=[{"reference_doctype": "Sales Order"}], insert=False)
		self.assertRaises(frappe.ValidationError, export.insert)

	def test_invalid_attach_field_is_rejected(self):
		export = make_export(
			doctypes=[{"reference_doctype": "Journal Entry", "attach_field": "remark"}], insert=False
		)
		self.assertRaises(frappe.ValidationError, export.insert)

	def test_attach_field_selects_the_file(self):
		asset = create_asset(
			asset_type="Existing Asset",
			purchase_date=today(),
			available_for_use_date=today(),
			submit=1,
		)
		attach_file(asset, "other.txt")
		image = attach_file(asset, "image.png")
		frappe.db.set_value("Asset", asset.name, "image", image.file_url)

		export = make_export(doctypes=[{"reference_doctype": "Asset", "attach_field": "image"}])
		self.assertEqual(get_counts(export)[asset.name], 1)

		export.submit()
		names = get_zip_names(export)
		self.assertIn(f"Asset/{asset.name}/image.png", names)
		self.assertNotIn(f"Asset/{asset.name}/other.txt", names)

	def test_expense_claim_depends_on_hrms(self):
		self.assertEqual("Expense Claim" in get_allowed_doctypes(), "hrms" in frappe.get_installed_apps())

	def test_every_allowed_doctype_has_a_date_field(self):
		for doctype in get_allowed_doctypes():
			date_field = get_date_field(doctype)
			self.assertIn(
				frappe.get_meta(doctype).get_field(date_field).fieldtype, ("Date", "Datetime"), msg=doctype
			)

	def test_all_allowed_doctypes_can_be_exported(self):
		export = make_export(doctypes=[{"reference_doctype": doctype} for doctype in get_allowed_doctypes()])
		self.assertIn(self.with_file.name, get_counts(export))

	def test_business_trip_is_dated_by_its_end(self):
		self.assertIn("Business Trip", get_allowed_doctypes())
		self.assertEqual(get_date_field("Business Trip"), "to_date")

	def test_business_trip_attachments_are_exported(self):
		trip = make_business_trip()
		attach_file(trip, "receipt.txt")
		export = make_export(doctypes=[{"reference_doctype": "Business Trip"}])
		self.assertEqual(get_counts(export), {trip.name: 1})

		export.submit()

		self.assertIn(f"Business Trip/{trip.name}/receipt.txt", get_zip_names(export))

	def test_settings_add_eligible_doctypes(self):
		self.assertNotIn("Sales Order", get_allowed_doctypes())
		set_settings_doctypes(self, [{"reference_doctype": "Sales Order", "is_default": 0}])
		self.assertIn("Sales Order", get_allowed_doctypes())
		make_export(doctypes=[{"reference_doctype": "Sales Order"}])

	def test_settings_reject_ineligible_doctypes(self):
		for doctype in (
			"Journal Entry Account",  # child table
			"Customer",  # not submittable
			"Packing Slip",  # no company
			"BOM",  # no date field
			"Accountant Export",
		):
			with self.subTest(doctype=doctype):
				self.assertRaises(
					frappe.ValidationError, set_settings_doctypes, self, [{"reference_doctype": doctype}]
				)

	def test_settings_default_doctypes(self):
		set_settings_doctypes(
			self,
			[
				{"reference_doctype": "Sales Invoice", "is_default": 0},
				{"reference_doctype": "Journal Entry", "attach_field": "", "is_default": 1},
			],
		)
		self.assertEqual(
			[row["reference_doctype"] for row in get_default_doctypes()],
			["Journal Entry"],
		)

	def test_without_default_settings_all_built_in_doctypes_are_preselected(self):
		set_settings_doctypes(self, [{"reference_doctype": "Sales Order", "is_default": 0}])
		defaults = [row["reference_doctype"] for row in get_default_doctypes()]
		self.assertNotIn("Sales Order", defaults)
		self.assertTrue(set(defaults) <= set(BUILT_IN_DOCTYPES))
		self.assertIn("Journal Entry", defaults)

	def test_documents_of_a_deleted_doctype_are_reported(self):
		make_export().submit()
		# Frappe deletes the DocType record, but keeps its table and documents
		delete_doctype_record(self, "Journal Entry")

		export = make_export(doctypes=[{"reference_doctype": "Sales Invoice"}])
		cancelled = [(row.reference_doctype, row.reference_name) for row in export.cancelled_documents]
		self.assertIn(("Journal Entry", self.with_file.name), cancelled)

		with patch_pdf_generator():
			export.submit()

		self.assertIn("Cancelled Documents.pdf", get_zip_names(export))

	def test_documents_of_a_dropped_table_are_reported(self):
		make_export().submit()

		table_exists = frappe.db.table_exists
		with patch.object(
			frappe.db,
			"table_exists",
			side_effect=lambda doctype, *args, **kwargs: (
				doctype != "Journal Entry" and table_exists(doctype, *args, **kwargs)
			),
		):
			later = make_export(from_date=add_days(today(), 1), to_date=add_days(today(), 1))

		self.assertIn(self.with_file.name, [row.reference_name for row in later.cancelled_documents])

	def test_submit_runs_in_the_background(self):
		self.assertTrue(frappe.get_meta("Accountant Export").queue_in_background)

	def test_failed_submit_removes_the_zip_file(self):
		export = make_export()
		pattern = frappe.get_site_path("private", "files", f"{export.name}*.zip")
		existing = set(glob.glob(pattern))
		with patch(
			"erpnext_germany.erpnext_germany.doctype.accountant_export.accountant_export.AccountantExport.db_set",
			side_effect=frappe.ValidationError,
		):
			self.assertRaises(frappe.ValidationError, export.submit)

		self.assertTrue(set(glob.glob(pattern)) - existing)
		frappe.db.rollback()
		self.assertFalse(set(glob.glob(pattern)) - existing)

	def test_deleted_export_removes_the_zip_file(self):
		export = make_export()
		export.submit()
		path = frappe.get_doc("File", export.zip_file).get_full_path()
		self.assertTrue(os.path.exists(path))

		export.cancel()
		frappe.delete_doc("Accountant Export", export.name)
		self.assertFalse(frappe.db.exists("File", export.zip_file))
		# the framework removes the file from disk after the commit
		frappe.db.after_commit.run()
		self.assertFalse(os.path.exists(path))

	def test_identical_zip_files_are_shared(self):
		"""Both ZIP files are removed from disk once both exports are deleted."""
		first, second = make_export(), make_export(allow_duplicates=1)
		first.submit()
		second.submit()

		first_file = frappe.get_doc("File", first.zip_file)
		second_file = frappe.get_doc("File", second.zip_file)
		self.assertEqual(first_file.file_url, second_file.file_url)
		path = first_file.get_full_path()

		for export in (first, second):
			export.cancel()
			frappe.delete_doc("Accountant Export", export.name)
			frappe.db.after_commit.run()

		self.assertFalse(os.path.exists(path))

	def test_unique_arcname(self):
		arcnames = set()
		self.assertEqual(get_unique_arcname("a/b.pdf", arcnames), "a/b.pdf")
		self.assertEqual(get_unique_arcname("a/b.pdf", arcnames), "a/b (1).pdf")


@contextmanager
def patch_pdf_generator():
	"""Replace the PDF engine, whichever one the site uses, and yield the mock that received the HTML."""
	with (
		patch("frappe.utils.pdf.get_chrome_pdf", return_value=b"%PDF-1.4") as get_chrome_pdf,
		patch(
			"frappe.utils.pdf.get_pdf",
			side_effect=lambda html, **kwargs: get_chrome_pdf(html=html, **kwargs),
		),
	):
		yield get_chrome_pdf


def make_export(insert=True, **kwargs):
	export = frappe.get_doc(
		{
			"doctype": "Accountant Export",
			"company": COMPANY,
			"from_date": add_days(today(), -30),
			"to_date": today(),
			"doctypes": [{"reference_doctype": "Journal Entry"}],
			**kwargs,
		}
	)
	return export.insert() if insert else export


def make_journal_entry(posting_date=None):
	journal_entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"company": COMPANY,
			"posting_date": posting_date or today(),
			"accounts": [
				{"account": "_Test Bank - _TC", "debit_in_account_currency": 100},
				{"account": "_Test Cash - _TC", "credit_in_account_currency": 100},
			],
		}
	)
	journal_entry.insert()
	journal_entry.submit()
	return journal_entry


def make_business_trip():
	employee = make_employee("accountant-export@example.com", company=COMPANY)
	trip = frappe.get_doc(
		{
			"doctype": "Business Trip",
			"employee": employee,
			"company": COMPANY,
			"title": "Accountant Export",
			"from_date": add_days(today(), -1),
			"to_date": today(),
			"region": frappe.db.get_value("Business Trip Region", {}, "name"),
		}
	)
	trip.insert()
	trip.submit()
	return trip


def delete_doctype_record(test_case, doctype):
	"""Delete the DocType record only, like Frappe does. The rollback after the test restores it."""
	record = frappe.db.sql("select * from `tabDocType` where name = %s", doctype, as_dict=True)[0]

	def restore():
		# in case the test committed, the rollback cannot restore the record
		if not frappe.db.exists("DocType", doctype):
			table = frappe.qb.DocType("DocType")
			frappe.qb.into(table).columns(*record).insert(*record.values()).run()
			frappe.db.commit()

		frappe.clear_cache(doctype=doctype)

	test_case.addCleanup(restore)
	frappe.db.delete("DocType", {"name": doctype})
	frappe.clear_cache(doctype=doctype)
	# the deletion happened in an earlier request, whose cached values are gone
	frappe.db.value_cache.clear()


def set_settings_doctypes(test_case, rows):
	"""Set the DocTypes in ERPNext Germany Settings, restore the previous ones after the test."""
	settings = frappe.get_single("ERPNext Germany Settings")
	previous = [
		{
			"reference_doctype": row.reference_doctype,
			"attach_field": row.attach_field,
			"is_default": row.is_default,
		}
		for row in settings.accountant_export_doctypes
	]

	def restore():
		settings.reload()
		settings.set("accountant_export_doctypes", previous)
		settings.save()

	test_case.addCleanup(restore)
	settings.set("accountant_export_doctypes", rows)
	settings.save()


def attach_file(doc, file_name):
	return frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			# files with the same content share their URL
			"content": file_name.encode(),
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
			"is_private": 1,
		}
	).insert()


def get_counts(export):
	return {row.reference_name: row.attachments for row in export.documents}


def get_zip_names(export):
	with open_zip_file(export) as archive:
		return archive.namelist()


def get_zip_content(export, name):
	with open_zip_file(export) as archive:
		return archive.read(name)


def open_zip_file(export):
	return zipfile.ZipFile(frappe.get_doc("File", export.zip_file).get_full_path())
