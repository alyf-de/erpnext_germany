// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.ui.form.on("Accountant Export", {
	setup(frm) {
		erpnext_germany.accountant_export.setup_doctypes_table(frm, "doctypes");
	},

	onload(frm) {
		// a new form starts with one empty row, which must not prevent the defaults
		if (!frm.is_new() || frm.doc.doctypes?.some((row) => row.reference_doctype)) {
			return;
		}

		frappe
			.xcall(
				"erpnext_germany.erpnext_germany.doctype.accountant_export.accountant_export.get_default_doctypes"
			)
			.then((doctypes) => {
				// the user may have selected DocTypes in the meantime, keep them
				const rows = (frm.doc.doctypes || [])
					.filter((row) => row.reference_doctype)
					.map(({ reference_doctype, attach_field }) => ({
						reference_doctype,
						attach_field,
					}));
				const selected = new Set(rows.map((row) => row.reference_doctype));
				frm.clear_table("doctypes");
				rows.forEach((row) => frm.add_child("doctypes", row));
				doctypes
					.filter((row) => !selected.has(row.reference_doctype))
					.forEach((row) => frm.add_child("doctypes", row));
				frm.refresh_field("doctypes");
				erpnext_germany.accountant_export.set_attach_field_options_for_all(
					frm,
					"doctypes"
				);
			});
	},

	refresh(frm) {
		erpnext_germany.accountant_export.hide_is_default_column(frm, "doctypes");
		erpnext_germany.accountant_export.set_attach_field_options_for_all(frm, "doctypes");
		frm.get_field("description_html").$wrapper.html(
			frappe.render_template("accountant_export_description")
		);

		if (frm.doc.docstatus === 1 && frm.doc.zip_file) {
			frm.add_custom_button(__("Download ZIP File"), async () => {
				const { message } = await frappe.db.get_value(
					"File",
					frm.doc.zip_file,
					"file_url"
				);
				window.open(message.file_url);
			});
		}
	},

	refresh_documents(frm) {
		frm.call({
			doc: frm.doc,
			method: "refresh_documents",
			freeze: true,
			freeze_message: __("Refreshing Documents..."),
		}).then(() => frm.refresh());
	},
});
