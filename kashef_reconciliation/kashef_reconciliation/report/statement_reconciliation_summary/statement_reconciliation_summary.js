// Copyright (c) 2026, KCSC and contributors
// For license information, please see license.txt

frappe.query_reports["Statement Reconciliation Summary"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{ fieldname: "supplier", label: __("Supplier"), fieldtype: "Link", options: "Supplier" },
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options:
				"\nAwaiting Files\nProcessing\nReview\nReady to Complete\nCompleted\nCancelled",
		},
		{ fieldname: "from_date", label: __("Run From"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date" },
	],
};
