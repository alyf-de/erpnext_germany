frappe.provide("erpnext_germany.accountant_export");

const ACCOUNTANT_EXPORT_METHOD =
	"erpnext_germany.erpnext_germany.doctype.accountant_export.accountant_export";

erpnext_germany.accountant_export = {
	/**
	 * Limit the selectable DocTypes. ERPNext Germany Settings can add any submittable
	 * DocType (the server checks for a company and a date field), an Accountant Export
	 * offers the allowed ones only.
	 */
	setup_doctypes_table(frm, fieldname, { any_eligible = false } = {}) {
		if (any_eligible) {
			frm.set_query("reference_doctype", fieldname, () => ({
				filters: {
					istable: 0,
					issingle: 0,
					is_virtual: 0,
					is_submittable: 1,
					name: ["!=", "Accountant Export"],
				},
			}));
			return;
		}

		frappe.xcall(`${ACCOUNTANT_EXPORT_METHOD}.get_allowed_doctypes`).then((doctypes) => {
			frm.set_query("reference_doctype", fieldname, () => ({
				filters: { name: ["in", doctypes] },
			}));
		});
	},

	/**
	 * "Is Default" is configured in ERPNext Germany Settings only. The row form hides
	 * it via `depends_on`, the list view needs an override of the docfields of this
	 * document. Call this on `refresh`, the grid must have its docfields already.
	 */
	hide_is_default_column(frm, fieldname) {
		const grid = frm.get_field(fieldname).grid;
		grid.update_docfield_property("is_default", "in_list_view", 0);
		// the grid caches its visible columns
		grid.reset_grid();
	},

	set_attach_field_options_for_all(frm, fieldname) {
		(frm.doc[fieldname] || []).forEach((row) =>
			erpnext_germany.accountant_export.set_attach_field_options(frm, row.doctype, row.name)
		);
	},

	async set_attach_field_options(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const options = [""];

		if (row.reference_doctype) {
			await frappe.model.with_doctype(row.reference_doctype);
			frappe
				.get_meta(row.reference_doctype)
				.fields.filter((df) => ["Attach", "Attach Image"].includes(df.fieldtype))
				.forEach((df) =>
					options.push({
						value: df.fieldname,
						label: `${__(df.label)} (${df.fieldname})`,
					})
				);
		}

		frappe.meta.get_docfield(cdt, "attach_field", cdn).options = options;
		frm.fields_dict[row.parentfield]?.grid
			.get_row(cdn)
			?.set_field_property("attach_field", "options", options);
	},
};

frappe.ui.form.on("Accountant Export DocType", {
	form_render(frm, cdt, cdn) {
		erpnext_germany.accountant_export.set_attach_field_options(frm, cdt, cdn);
	},

	reference_doctype(frm, cdt, cdn) {
		frappe.model.set_value(cdt, cdn, "attach_field", "");
		erpnext_germany.accountant_export.set_attach_field_options(frm, cdt, cdn);
	},
});
