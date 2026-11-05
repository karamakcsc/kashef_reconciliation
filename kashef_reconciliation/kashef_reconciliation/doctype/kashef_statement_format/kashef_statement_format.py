# Copyright (c) 2026, KCSC and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.document import Document

REQUIRED_ROLES = ("invoice_no", "doc_date", "amount")


class KashefStatementFormat(Document):
	def validate(self):
		try:
			column_map = json.loads(self.column_map or "{}")
		except ValueError:
			frappe.throw(_("Column Map must be valid JSON"))
		missing = [r for r in REQUIRED_ROLES if not column_map.get(r)]
		if missing:
			frappe.throw(_("Column Map needs: {0}").format(", ".join(missing)))
		if self.headers_raw:
			headers = set(json.loads(self.headers_raw))
			unknown = [v for v in column_map.values() if v and v not in headers]
			if unknown:
				frappe.throw(_("These columns are not in the file's headers: {0}").format(", ".join(unknown)))
		before = self.get_doc_before_save()
		if self.status == "Approved" and not self.default_side:
			frappe.throw(
				_("Choose the side files with this layout are on before approving"), title=_("Side required")
			)
		if self.status == "Approved" and (not before or before.status != "Approved"):
			# Approving a layout decides how every future file of that layout is read.
			if (
				not self.flags.in_install
				and not frappe.flags.in_import
				and not set(frappe.get_roles()) & {"Accounts Manager", "System Manager"}
			):
				frappe.throw(
					_("Only an Accounts Manager can approve a statement format"), frappe.PermissionError
				)
			self.approved_by = frappe.session.user
			self.approved_on = frappe.utils.now_datetime()
