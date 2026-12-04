"""Links statements/reconciliations created by a chat turn to that chat's Note.

On a brand-new chat the tools run before the Note exists, so they only know
the turn id (frappe.local.kashef_chat_turn). kashef_chat calls
kashef_chat_on_turn_saved once the Note is saved, and the session is filled in
here. Only on documents owned by the same user; the Note itself is never touched.
"""

import re

import frappe

from kashef_reconciliation.services import books, chat_text
from kashef_reconciliation.services.permissions import RECON, STATEMENT

ARABIC = re.compile(r"[\u0600-\u06FF]")
NOT_READY = ("Awaiting Files", "Processing")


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


# ---------------------------------------------------------------- results posted back to the chat
#
# A photo is read in a background job on the `long` queue, the same queue as
# the chat turn, so it starts only after the turn that asked for it has ended
# (on poc there is one long worker for every site). The tool can't wait for it,
# and before this the result showed only in Desk: the chat said "reading" and
# then nothing. kashef_chat.api.chat.post_to_session adds the result to the
# chat afterwards, without a model call.


def chat_language(session_name, user):
	"""The chat's language, from the user's last message: the site language
	was English on poc while the user wrote Arabic."""
	from kashef_chat.history import notes_store

	try:
		messages = notes_store.get_session(session_name, user)["messages"]
	except (frappe.DoesNotExistError, frappe.PermissionError):
		frappe.clear_last_message()
		return None
	last = next((m.get("t") or "" for m in reversed(messages) if m.get("r") == "user"), "")
	return "ar" if ARABIC.search(last) else "en"


def _post(session_name, user, text):
	from kashef_chat.api.chat import post_to_session

	try:
		return post_to_session(session_name, user, text)
	except Exception:
		# Posting is a courtesy: the documents are already saved and shown in Desk.
		frappe.log_error(
			title="Kashef Reconciliation: posting to chat failed", message=frappe.get_traceback()
		)
		return False


def post_reconciliation_ready(user, rec_name, previous_status):
	"""Once, when a reconciliation started from a chat first gets its result."""
	from kashef_reconciliation.services import summary

	rec = frappe.db.get_value(RECON, rec_name, ["chat_session", "status", "owner"], as_dict=True)
	if not rec or not rec.chat_session or rec.owner != user:
		return False
	if previous_status not in NOT_READY or rec.status in NOT_READY:
		return False
	lang = chat_language(rec.chat_session, user)
	if not lang:
		return False
	out = summary.get_summary(user, rec_name, lang=lang)
	markdown = out.get("markdown_summary") or (out.get("display_block") or {}).get("markdown", "")
	lead = chat_text.t("The reconciliation is ready. The files were read and matched:", lang)
	tail = chat_text.t("Review the pending rows in the document; the gap is final only after review.", lang)
	parts = [lead, markdown]
	if out.get("open_document_tag") and out["open_document_tag"] not in markdown:
		parts.append(out["open_document_tag"])
	if any(w.get("code") in books.UNEXPLAINABLE for w in out.get("warning_codes") or []):
		parts.append(chat_text.t("The gap can't be explained from these files; see the warnings above.", lang))
	elif not out.get("gap_is_final"):
		parts.append(tail)
	return _post(rec.chat_session, user, "\n\n".join(p for p in parts if p))


def post_statement_failed(user, statement):
	st = frappe.db.get_value(STATEMENT, statement, ["chat_session", "owner", "error_message"], as_dict=True)
	if not st or not st.chat_session or st.owner != user:
		return False
	lang = chat_language(st.chat_session, user)
	if not lang:
		return False
	text = chat_text.t("Reading {0} failed: {1}", lang).format(statement, st.error_message or "—")
	return _post(st.chat_session, user, f"⚠️ {text}\n\n{_open_tag(STATEMENT, statement)}")


def post_statement_read(user, statement):
	"""A statement from a chat finished reading, but no reconciliation uses it
	yet (the agent didn't start one): say so, so the user can ask to reconcile."""
	st = frappe.db.get_value(
		STATEMENT,
		statement,
		["chat_session", "owner", "side", "line_count", "extraction_status"],
		as_dict=True,
	)
	if not st or not st.chat_session or st.owner != user or st.extraction_status != "Ready":
		return False
	lang = chat_language(st.chat_session, user)
	if not lang:
		return False
	text = chat_text.t(
		"{0} was read: {1} lines. Ask me to reconcile it with the other statement.", lang
	).format(statement, st.line_count or 0)
	# The warnings a person needs before going on (all cleared, written total
	# mismatch, lines with doubts): computed values only.
	from kashef_reconciliation.services import ingest

	warnings = ingest.describe(frappe.get_doc(STATEMENT, statement))["warnings"]
	notes = "".join(f"\n⚠️ {w}" for w in chat_text.statement_warning_lines(warnings, lang))
	return _post(st.chat_session, user, f"{text}{notes}\n\n{_open_tag(STATEMENT, statement)}")


def _open_tag(doctype, name):
	return f'<open_document doctype="{doctype}" docname="{name}"/>'
