import json

import frappe

from kashef_reconciliation.services.normalize import party_name


def execute():
	"""Data written before the Desk UI review fixes (2026-11-05). Updates only;
	nothing is deleted."""
	frappe.reload_doc("kashef_reconciliation", "doctype", "kashef_statement")
	frappe.reload_doc("kashef_reconciliation", "doctype", "kashef_reconciliation")

	# Written Total: a 0 now means "no written total" only when the flag is off.
	frappe.db.sql("update `tabKashef Statement` set has_written_total = (total_written != 0)")

	for st in frappe.get_all(
		"Kashef Statement",
		filters={"header_raw": ["is", "set"]},
		fields=["name", "party_label", "header_raw", "letterhead_raw"],
	):
		try:
			raw = (json.loads(st.header_raw).get("header") or {}).get("party_name_raw") or ""
		except ValueError:
			continue
		if not raw:
			continue
		updates = {}
		if not st.letterhead_raw:
			updates["letterhead_raw"] = raw[:2000]
		# Only labels that were copied from the letterhead; a label a person typed stays.
		if st.party_label and st.party_label in (raw[:140], raw.splitlines()[0].strip()[:140]):
			new_label = party_name(raw)
			updates["party_label"] = new_label
			frappe.db.sql(
				"update `tabKashef Reconciliation` set party_label=%s where party_label=%s and (supplier_statement=%s or our_statement=%s)",
				(new_label, st.party_label[:140], st.name, st.name),
			)
		if updates:
			frappe.db.set_value("Kashef Statement", st.name, updates, update_modified=False)

	# Page-part images: detach them from the statement so they leave its
	# attachments sidebar (served through api.source_image instead).
	urls = frappe.get_all("Kashef Statement Unit", pluck="file_url")
	if urls:
		for name in frappe.get_all(
			"File",
			filters={"file_url": ["in", urls], "attached_to_doctype": "Kashef Statement"},
			pluck="name",
		):
			frappe.db.set_value(
				"File",
				name,
				{"attached_to_doctype": None, "attached_to_name": None, "attached_to_field": None},
				update_modified=False,
			)
