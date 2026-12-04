# Copyright (c) 2026, KCSC and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from kashef_reconciliation.services import company as companies
from kashef_reconciliation.services import rowsync
from kashef_reconciliation.services.permissions import STATEMENT

# Written only by services/review.py (flags.kashef_service). A save from the
# form, the Document Viewer's "Save Draft" or the REST API that changes any of
# these is rejected, so items and totals change only through Run
# Reconciliation and the review endpoints.
COMPUTED = (
	"status",
	"items",
	"supplier_total",
	"our_total",
	"gap",
	"gap_is_final",
	"pending_review_count",
	"matched_count",
	"diff_count",
	"suggested_count",
	"only_supplier_count",
	"only_ours_count",
	"explained_by_pairs",
	"only_supplier_amount",
	"only_ours_amount",
	"check_status",
	"check_detail",
	"books_warnings",
	"last_run_on",
	"settings_snapshot",
	"rejected_pairs",
	"excluded_lines",
	"excluded_count",
	"excluded_supplier_amount",
	"excluded_our_amount",
	"chat_session",
	"chat_turn_id",
	"currency",
)


def reject_computed_changes(doc, before, computed, tables):
	"""Shared by both controllers: throw if a non-service save changed a computed
	field or any row of a computed child table."""
	scalars = {
		f: doc.meta.get_field(f).fieldtype for f in computed if f not in tables and doc.meta.get_field(f)
	}
	problems = rowsync.field_changes(before.as_dict(), doc.as_dict(), scalars)
	for table in tables:
		child = frappe.get_meta(doc.meta.get_field(table).options)
		fields = {
			df.fieldname: df.fieldtype
			for df in child.fields
			if df.fieldtype not in frappe.model.no_value_fields
		}
		problems += [
			f"{table}: {c}"
			for c in rowsync.row_changes(
				[r.as_dict() for r in before.get(table)], [r.as_dict() for r in doc.get(table)], fields
			)
		]
	if problems:
		frappe.throw(
			_(
				"These fields change only through the reconciliation's own actions (Read Files, Run Reconciliation, Correct, Confirm, Reject Pair, Exclude): {0}"
			).format("; ".join(problems[:5])),
			title=_("Not editable"),
		)


def check_company(rec, before=None):
	"""Reject a link (or a company change) that puts statements of another
	company on this reconciliation. Links that didn't change are left alone, so
	older inconsistent data stays editable until it is fixed."""
	changed = not before or any(
		rec.get(f) != before.get(f) for f in ("company", "supplier_statement", "our_statement")
	)
	if not changed:
		return
	statements = [
		(n, frappe.db.get_value(STATEMENT, n, "company"))
		for n in (rec.supplier_statement, rec.our_statement)
		if n
	]
	bad = companies.mismatches(rec.company, statements)
	if bad:
		frappe.throw(
			_("Statement {0} belongs to company {1}, not {2}").format(
				bad[0][0], bad[0][1] or "-", rec.company or "-"
			),
			title=_("Company mismatch"),
		)


class NoDefaultCompany:
	"""Frappe's insert fills an empty `company` from the user/global default
	before any hook runs (Document._set_defaults); on poc that stored default
	was a stale demo company. Here an empty company stays empty, so the
	mandatory check asks for it instead."""

	def _set_defaults(self):
		company = self.get("company")
		super()._set_defaults()
		if not company and self.is_new():
			self.company = None


class KashefReconciliation(NoDefaultCompany, Document):
	def onload(self):
		# Reason codes in words, in the user's language: the same labels the chat
		# summary uses (services/chat_text.py), so Desk and chat agree.
		from kashef_reconciliation.services import chat_text

		self.set_onload(
			"reason_labels",
			{code: chat_text.reason_label(code, frappe.local.lang) for code in chat_text.REASONS},
		)
		self.set_onload("books_warnings", chat_text.warning_lines(self.books_warnings, frappe.local.lang))

	def validate(self):
		# The title is the party, else the document name: an empty party_label as
		# title_field showed "undefined" in the sidebar and the name twice.
		self.title = (self.party_label or "").strip() or self.name
		if not self.flags.kashef_service:
			self._guard_computed()
			self._check_links()

	def _guard_computed(self):
		before = self.get_doc_before_save()
		if not before:
			self.set("items", [])
			for field in COMPUTED:
				if field != "items" and self.meta.get_field(field):
					self.set(field, self.meta.get_field(field).default)
			self.status = "Awaiting Files"
			return
		reject_computed_changes(self, before, COMPUTED, ("items",))

	def _check_links(self):
		"""A statement linked by hand must be readable by the person linking it,
		on the right side, and of the reconciliation's company."""
		before = self.get_doc_before_save()
		check_company(self, before)
		for field, side in (("supplier_statement", "Supplier Statement"), ("our_statement", "Our Books")):
			name = self.get(field)
			if not name or (before and before.get(field) == name):
				continue
			if not frappe.has_permission(STATEMENT, "read", doc=name):
				frappe.throw(_("Not found or not permitted"), frappe.PermissionError)
			if frappe.db.get_value(STATEMENT, name, "side") != side:
				frappe.throw(_("{0} is not a {1}").format(name, side))

	def before_submit(self):
		if not self.last_run_on or not self.items:
			frappe.throw(_("Run the reconciliation before completing it"))
		pending = sum(1 for it in self.items if it.review_decision == "Pending")
		if pending:
			frappe.throw(_("{0} rows are still pending review; the gap is not final yet").format(pending))

	def on_submit(self):
		self.db_set("status", "Completed")

	def on_cancel(self):
		self.db_set("status", "Cancelled")
