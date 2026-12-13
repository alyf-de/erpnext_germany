// Copyright (c) 2024, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.ui.form.on("Employment Contract", {
	refresh(frm) {
		if (frm.is_new() && !frm.doc.working_time_per_weekday?.length) {
			frm.trigger("prefill_working_days");
		}

		if (frm.doc.docstatus === 1) {
			frm.add_custom_button(__("Create Revision"), () => frm.trigger("create_revision"));
		}
	},
	create_revision(frm) {
		// dates, revision and status are not copied
		const revision = frappe.model.copy_doc(frm.doc);
		revision.contract_type = "Revision";
		frappe.set_route("Form", revision.doctype, revision.name);
	},
	async distribute(frm) {
		if (!frm.doc.working_time_per_week) {
			frappe.show_alert(__("Please set the working time per week"));
			return;
		}

		if (!frm.doc.working_time_per_weekday?.length) {
			await frm.trigger("prefill_working_days");
		}

		for (const row of frm.doc.working_time_per_weekday) {
			frappe.model.set_value(
				row.doctype,
				row.name,
				"working_time",
				frm.doc.working_time_per_week / frm.doc.working_time_per_weekday.length
			);
		}
	},
	prefill_working_days(frm) {
		frm.clear_table("working_time_per_weekday");
		const working_days = frm
			.get_docfield("working_time_per_weekday", "weekday")
			.options.split("\n")
			.slice(0, 5);
		for (const day of working_days) {
			frm.add_child("working_time_per_weekday", { weekday: day });
		}
		frm.refresh_field("working_time_per_weekday");
	},
});
