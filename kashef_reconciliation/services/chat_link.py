"""Links statements/reconciliations created by a chat turn to that chat's Note.

On a brand-new chat the tools run before the Note exists, so they only know
the turn id (frappe.local.kashef_chat_turn). kashef_chat calls
kashef_chat_on_turn_saved once the Note is saved, and the session is filled in
here. Only on documents owned by the same user; the Note itself is never touched.
"""

import frappe

from kashef_reconciliation.services.permissions import RECON, STATEMENT


def current_turn():
	turn = getattr(frappe.local, "kashef_chat_turn", None) or {}
	return turn.get("session"), turn.get("turn_id")


def on_turn_saved(session_name=None, turn_id=None):
	if not (session_name and turn_id):
		return
	user = frappe.session.user
	for doctype in (STATEMENT, RECON):
		for name in frappe.get_all(
			doctype,
			filters={"chat_turn_id": turn_id, "owner": user, "chat_session": ["is", "not set"]},
			pluck="name",
		):
			frappe.db.set_value(doctype, name, "chat_session", session_name, update_modified=False)
