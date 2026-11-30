// Copyright (c) 2024, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.ui.form.on("Business Letter", {
	setup(frm) {
		frm.set_query("department", function (doc) {
			return {
				filters: {
					company: doc.company,
				},
			};
		});

		frm.set_query("employee", function (doc) {
			return {
				filters: {
					company: doc.company,
					status: "Active",
					...(doc.department && { department: doc.department }),
				},
			};
		});
	},
	onload(frm) {
		set_html_data(frm);
	},
	template: function (frm) {
		if (frm.doc.template) {
			frappe.call({
				method: "get_template",
				doc: frm.doc,
				callback: function (r) {
					if (r.message) {
						apply_template_values(frm, r.message);
					}
				},
			});
		}
	},
	address: function (frm) {
		erpnext.utils.get_address_display(frm, "address");
	},
});

function apply_template_values(frm, values) {
	// Fill empty fields right away. Ask before we overwrite a field that has a different value.
	const conflicting_fields = [];
	for (const [fieldname, value] of Object.entries(values)) {
		const current_value = frm.doc[fieldname];
		if (!current_value) {
			frm.set_value(fieldname, value);
		} else if (current_value !== value) {
			conflicting_fields.push(fieldname);
		}
	}

	if (!conflicting_fields.length) {
		return;
	}

	const labels = conflicting_fields.map((fieldname) => __(frm.fields_dict[fieldname].df.label));
	frappe.confirm(
		__("Overwrite {0} with the values from the template?", [frappe.utils.comma_and(labels)]),
		() => {
			for (const fieldname of conflicting_fields) {
				frm.set_value(fieldname, values[fieldname]);
			}
		}
	);
}

function set_html_data(frm) {
	const html_notice = `<div class="form-message orange"><div>${__(
		"Unsaved changes. Save the document first to get a preview."
	)}</div></div>`;

	frm.get_field("html_notice").$wrapper.html(html_notice);
	frm.get_field("html_help").$wrapper.html(`<div>${erpnext_germany.business_letter.get_help_text()}</div>`);
}
