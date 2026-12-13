// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.listview_settings["Employment Contract"] = {
	// only called for submitted contracts, the framework handles "Draft" and "Cancelled"
	get_indicator(doc) {
		const colors = {
			Planned: "blue",
			Active: "green",
			Ended: "gray",
			Superseded: "gray",
		};
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},
};
