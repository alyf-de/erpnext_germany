# Copyright (c) 2024, ALYF GmbH and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.doctype.notification_log.notification_log import get_title
from frappe.model.document import Document


class BusinessLetter(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		address: DF.Link | None
		address_display: DF.TextEditor | None
		amended_from: DF.Link | None
		company: DF.Link | None
		contact: DF.Link | None
		content: DF.TextEditor | None
		content_preview: DF.TextEditor | None
		date: DF.Date | None
		department: DF.Link | None
		email_id: DF.Data | None
		employee: DF.Link | None
		employee_name: DF.Data | None
		link_document_type: DF.Link | None
		link_name: DF.DynamicLink | None
		link_title: DF.Data | None
		subject: DF.Data | None
		subject_preview: DF.Data | None
		template: DF.Link | None
	# end: auto-generated types

	def before_validate(self):
		self.set_subject_preview()
		self.set_content_preview()
		self.set_link_title()

	def set_subject_preview(self):
		self.subject_preview = (
			frappe.render_template(self.subject, self.get_context()) if self.subject else " "
		)

	def set_content_preview(self):
		self.content_preview = (
			frappe.render_template(self.content, self.get_context()) if self.content else " "
		)

	def set_link_title(self):
		self.link_title = get_title(self.link_document_type, self.link_name) if self.link_name else None

	def get_context(self):
		address = frappe.get_doc("Address", self.address) if self.address else None
		contact = frappe.get_doc("Contact", self.contact) if self.contact else None
		reference = frappe.get_doc(self.link_document_type, self.link_name) if self.link_name else None

		return {
			"address": address,
			"contact": contact,
			"reference": reference,
		}

	def on_submit(self):
		self.add_comments(
			_("submitted Business Letter {0}").format(
				f"<a href='/app/business-letter/{self.name}'><strong>{self.subject_preview}</strong></a>"
			)
		)

	def on_cancel(self):
		self.add_comments(
			_("cancelled Business Letter {0}").format(
				f"<a href='/app/business-letter/{self.name}'><strong>{self.subject_preview}</strong></a>"
			)
		)

	def add_comments(self, msg):
		if self.contact:
			frappe.get_doc("Contact", self.contact).add_comment("Info", msg)

		if self.address:
			frappe.get_doc("Address", self.address).add_comment("Info", msg)

		if self.link_name:
			frappe.get_doc(self.link_document_type, self.link_name).add_comment("Info", msg)

	@frappe.whitelist()
	def get_template(self):
		subject = frappe.get_value("Business Letter Template", self.template, "subject")
		content = frappe.get_value("Business Letter Template", self.template, "content")

		return {"subject": subject, "content": content}
