import frappe


def execute():
	"""A proposed format carries no default side: the approver chooses it. Clears
	the side on formats still awaiting approval; approves and deletes nothing."""
	frappe.reload_doc("kashef_reconciliation", "doctype", "kashef_statement_format")
	frappe.reload_doc("kashef_reconciliation", "doctype", "kashef_statement")
	frappe.db.sql("update `tabKashef Statement Format` set default_side=NULL where status='Proposed'")
