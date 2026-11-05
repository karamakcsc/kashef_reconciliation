# Copyright (c) 2026, KCSC and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kashef_reconciliation.kashef_reconciliation.doctype.kashef_reconciliation.kashef_reconciliation import (
	NoDefaultCompany,
	reject_computed_changes,
)
from kashef_reconciliation.services import side as sides

# Written only by services/ (flags.kashef_service). Lines are corrected through
# the reconciliation's review endpoints, which keep original_values and
# corrected_by; a plain save that changes any of these is rejected.
COMPUTED = (
	"source_type",
	"extraction_status",
	"original_file_url",
	"file_hash",
	"reader_model",
	"second_reader_model",
	"chat_session",
	"chat_turn_id",
	"period_from",
	"period_to",
	"line_count",
	"total_extracted",
	"total_written",
	"check_status",
	"check_detail",
	"error_message",
	"lines",
	"units",
	"header_raw",
	"second_read_json",
	"reading_raw",
	"has_written_total",
	"letterhead_raw",
)


class KashefStatement(NoDefaultCompany, Document):
	def validate(self):
		# The title is the party, else the document name: an empty party_label as
		# title_field showed "undefined" in the sidebar and the name twice.
		self.title = (self.party_label or "").strip() or self.name
		if self.flags.kashef_service:
			return
		before = self.get_doc_before_save()
		if not before:
			for field in COMPUTED:
				if field in ("lines", "units"):
					self.set(field, [])
				elif self.meta.get_field(field):
					self.set(field, self.meta.get_field(field).default)
			return
		reject_computed_changes(self, before, COMPUTED, ("lines", "units"))
		if self.side != before.side and (sides.locked(before.extraction_status) or before.lines):
			# Lines, checks and linked reconciliations depend on the side.
			frappe.throw(
				_(
					"The side is locked once the file is read. Use Change Side, which re-runs the linked reconciliations."
				),
				title=_("Side locked"),
			)
		if before.lines and self.source_file != before.source_file:
			frappe.throw(_("The file can't change after the statement was read; create a new statement"))
