"""Whitelisted endpoints for the Desk forms. Thin: each one passes the session
user to a service, which checks permissions itself. Corrections, decisions and
completing a reconciliation exist ONLY here (and the standard Submit), never
as agent tools."""

import frappe

from kashef_reconciliation.services import ingest, review, summary


@frappe.whitelist()
def read_files(reconciliation):
	return review.read_files(frappe.session.user, reconciliation)


@frappe.whitelist()
def read_statement(statement):
	return ingest.read_statement(frappe.session.user, statement)


@frappe.whitelist(methods=["POST"])
def renormalize_statement(statement):
	return ingest.renormalize(frappe.session.user, statement)


@frappe.whitelist()
def run_reconciliation(reconciliation):
	rec = review.run_matching(frappe.session.user, reconciliation)
	out = summary.get_summary(frappe.session.user, reconciliation)
	# The form says what happened: on poc a re-run that changed nothing looked
	# like the button did nothing at all.
	out["changed"] = bool(rec.flags.kashef_changed)
	out["not_ready"] = bool(rec.flags.kashef_not_ready)
	return out


@frappe.whitelist(methods=["POST"])
def correct_item(reconciliation, item, side="supplier", invoice_no=None, doc_date=None, amount=None):
	review.correct(
		frappe.session.user,
		reconciliation,
		item,
		side=side,
		invoice_no=invoice_no,
		doc_date=doc_date,
		amount=amount,
	)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def decide_item(reconciliation, item, decision, comment=None):
	review.decide(frappe.session.user, reconciliation, item, decision, comment=comment)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def exclude_item(reconciliation, item, reason, sides=None):
	review.exclude(frappe.session.user, reconciliation, item, sides=sides, reason=reason)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def include_item(reconciliation, item):
	review.include(frappe.session.user, reconciliation, item)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def fix_year(reconciliation, items, year):
	return review.fix_year(frappe.session.user, reconciliation, items, year)


@frappe.whitelist()
def source_images(statement, line=None, page=None):
	return review.source_images(frappe.session.user, statement, line_name=line, page=page)


@frappe.whitelist()
def source_image(statement, unit):
	"""One page-part image, inline, after the statement's own permission check."""
	filename, content = review.source_image_bytes(frappe.session.user, statement, unit)
	frappe.local.response.update(
		{
			"type": "download",
			"filename": filename,
			"filecontent": content,
			"content_type": "image/jpeg",
			"display_content_as": "inline",
		}
	)


@frappe.whitelist()
def line_crop(statement, line):
	"""A line's approximate crop, inline, after the statement's own permission check."""
	filename, content = review.line_crop_bytes(frappe.session.user, statement, line)
	frappe.local.response.update(
		{
			"type": "download",
			"filename": filename,
			"filecontent": content,
			"content_type": "image/jpeg",
			"display_content_as": "inline",
		}
	)


@frappe.whitelist(methods=["POST"])
def approve_format(format_name, side):
	"""The approver chooses the side; a proposed format carries none."""
	from kashef_reconciliation.services import side as sides

	doc = frappe.get_doc("Kashef Statement Format", format_name)
	doc.check_permission("write")
	if "Accounts Manager" not in frappe.get_roles() and "System Manager" not in frappe.get_roles():
		frappe.throw(
			frappe._("Only an Accounts Manager can approve a statement format"), frappe.PermissionError
		)
	side = sides.canonical(side)
	if side not in sides.SIDES:
		frappe.throw(frappe._("Choose the side files with this layout are on"))
	doc.default_side = side
	doc.status = "Approved"
	doc.save()
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def change_side(statement, side, reason=None):
	return ingest.change_side(frappe.session.user, statement, side, reason=reason)
