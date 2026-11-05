# Copyright (c) 2026, KCSC and contributors
# For license information, please see license.txt

import frappe
from frappe import _


def execute(filters=None):
	filters = filters or {}
	conditions = {"docstatus": ["!=", 2]}
	for field in ("company", "supplier", "status"):
		if filters.get(field):
			conditions[field] = filters[field]
	# A reconciliation counts in the range when its last run falls in it.
	start = filters.get("from_date") or "1900-01-01"
	end = f"{filters['to_date']} 23:59:59" if filters.get("to_date") else "9999-12-31 23:59:59"
	if filters.get("from_date") or filters.get("to_date"):
		conditions["last_run_on"] = ["between", [start, end]]

	# get_list, not get_all: owner-only users see only their own reconciliations.
	rows = frappe.get_list(
		"Kashef Reconciliation",
		filters=conditions,
		fields=[
			"name",
			"status",
			"supplier",
			"party_label",
			"company",
			"period_from",
			"period_to",
			"supplier_total",
			"our_total",
			"gap",
			"gap_is_final",
			"matched_count",
			"diff_count",
			"suggested_count",
			"only_supplier_count",
			"only_ours_count",
			"pending_review_count",
			"check_status",
			"last_run_on",
		],
		order_by="modified desc",
		limit_page_length=0,
	)
	for row in rows:
		row["gap_state"] = _("Final") if row.gap_is_final else _("Before review")
	return columns(), rows


def columns():
	def col(fieldname, label, fieldtype="Data", width=110, options=None):
		c = {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "width": width}
		if options:
			c["options"] = options
		return c

	return [
		col("name", _("Reconciliation"), "Link", 150, "Kashef Reconciliation"),
		col("status", _("Status"), width=120),
		col("supplier", _("Supplier"), "Link", 150, "Supplier"),
		col("party_label", _("Party"), width=150),
		col("company", _("Company"), "Link", 120, "Company"),
		col("period_from", _("From"), "Date", 95),
		col("period_to", _("To"), "Date", 95),
		col("supplier_total", _("Supplier Total"), "Float", 120),
		col("our_total", _("Our Total"), "Float", 120),
		col("gap", _("Gap"), "Float", 110),
		col("gap_state", _("Gap State"), width=110),
		col("matched_count", _("Matched"), "Int", 80),
		col("diff_count", _("Differences"), "Int", 90),
		col("suggested_count", _("Suggested"), "Int", 85),
		col("only_supplier_count", _("Only Supplier"), "Int", 100),
		col("only_ours_count", _("Only Ours"), "Int", 85),
		col("pending_review_count", _("Pending"), "Int", 80),
		col("check_status", _("Check"), width=90),
		col("last_run_on", _("Last Run"), "Datetime", 150),
	]
