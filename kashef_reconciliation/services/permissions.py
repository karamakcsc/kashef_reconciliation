"""Permission helpers. Every service takes an explicit `user` and checks it
here itself; callers (tools, whitelisted endpoints, jobs) are never trusted to
have checked. "Not found" and "not permitted" raise the same error, so a name
guessed by a model or another user doesn't reveal that the document exists.
"""

import frappe
from frappe import _

STATEMENT = "Kashef Statement"
RECON = "Kashef Reconciliation"


def deny():
	frappe.throw(_("Not found or not permitted"), frappe.PermissionError)


def can(doctype, ptype, user, doc=None):
	return bool(frappe.has_permission(doctype, ptype, doc=doc, user=user))


def require(doctype, ptype, user, doc=None):
	if not can(doctype, ptype, user, doc=doc):
		deny()


def get_doc(doctype, name, ptype, user):
	if not name or not isinstance(name, str) or not frappe.db.exists(doctype, name):
		deny()
	doc = frappe.get_doc(doctype, name)
	require(doctype, ptype, user, doc=doc)
	return doc


def resolve_supplier(user, text):
	"""(name, candidates) for a supplier name/code, through get_list so the
	user's own User Permissions on Supplier apply. Only a single unambiguous
	hit is returned as `name`; otherwise the caller asks."""
	text = (text or "").strip()
	if not text:
		return None, []
	if frappe.db.exists("Supplier", text) and can("Supplier", "read", user, doc=text):
		return text, [text]
	rows = frappe.get_list(
		"Supplier",
		or_filters={"name": ["like", f"%{text}%"], "supplier_name": ["like", f"%{text}%"]},
		pluck="name",
		limit_page_length=5,
		user=user,
	)
	return (rows[0] if len(rows) == 1 else None), rows


def resolve_company(user, text):
	text = (text or "").strip()
	if not text:
		rows = frappe.get_list("Company", pluck="name", limit_page_length=2, user=user)
		return (rows[0] if len(rows) == 1 else None), rows
	# Exact name first: "Company A" must not be ambiguous with "Company A (Demo)".
	if frappe.db.exists("Company", text) and can("Company", "read", user, doc=text):
		return text, [text]
	rows = frappe.get_list(
		"Company",
		or_filters={"name": ["like", f"%{text}%"], "company_name": ["like", f"%{text}%"]},
		pluck="name",
		limit_page_length=5,
		user=user,
	)
	return (rows[0] if len(rows) == 1 else None), rows
