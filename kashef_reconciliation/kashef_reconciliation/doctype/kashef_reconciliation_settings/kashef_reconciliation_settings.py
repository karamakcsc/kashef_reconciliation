# Copyright (c) 2026, KCSC and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class KashefReconciliationSettings(Document):
	def validate(self):
		names = {row.provider_name for row in frappe.get_single("Kashef Chat Settings").providers}
		for field in ("primary_reader_provider", "second_reader_provider"):
			if self.get(field) and self.get(field) not in names:
				frappe.throw(
					_("{0} is not a row in Kashef Chat Settings → Providers").format(self.get(field))
				)
		if (self.strips_count or 0) < 2:
			self.strips_count = 2
