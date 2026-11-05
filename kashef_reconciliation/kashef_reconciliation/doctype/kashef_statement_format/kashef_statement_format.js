// Copyright (c) 2026, KCSC and contributors
// For license information, please see license.txt

frappe.ui.form.on("Kashef Statement Format", {
	refresh(frm) {
		if (frm.doc.status === "Proposed") {
			frm.dashboard.set_headline_alert(
				__(
					"Proposed from an uploaded file. Check every column in Column Map against the headers before approving: every future file with this layout will be read this way."
				),
				"orange"
			);
			if (
				frappe.user.has_role("Accounts Manager") ||
				frappe.user.has_role("System Manager")
			) {
				frm.add_custom_button(__("Approve"), () =>
					// A proposed format has no side: the approver decides it here.
					frappe.prompt(
						[
							{
								fieldname: "side",
								fieldtype: "Select",
								label: __("Files with this layout are"),
								options: "\nSupplier Statement\nOur Books",
								reqd: 1,
							},
						],
						(v) =>
							frappe
								.call({
									method: "kashef_reconciliation.api.approve_format",
									args: { format_name: frm.doc.name, side: v.side },
									freeze: true,
								})
								.then(() => frm.reload_doc()),
						__("Approve Format"),
						__("Approve")
					)
				);
			}
		}
	},
});
