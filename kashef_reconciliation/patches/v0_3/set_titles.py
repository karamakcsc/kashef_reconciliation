import frappe


def execute():
	"""title = party_label, else the document name (the new title_field)."""
	for doctype in ("Kashef Statement", "Kashef Reconciliation"):
		frappe.reload_doc("kashef_reconciliation", "doctype", frappe.scrub(doctype))
		table = f"tab{doctype}"
		frappe.db.sql(f"update `{table}` set title = coalesce(nullif(trim(party_label), ''), name)")
