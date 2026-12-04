"""Chat attachments this app reads itself (kashef_chat_attachment_claims hook).

Without this, kashef_chat puts an attached spreadsheet's rows into the chat
model's message before any tool runs: an SAP export reached the model as
about 3,000 characters, although the reconciliation tools give it computed
values only. A claimed file shows the model its name, file_url and NOTE.

Only spreadsheets are judged. Images and PDFs keep kashef_chat's behaviour (a
note, no text: photos are read on demand), so a scanned statement is unchanged.
"""

import frappe

from kashef_reconciliation.services import extract, normalize

NOTE = (
	"This is a statement of account or a ledger export. Don't read it: "
	"use the kashef_recon_* tools (kashef_recon_ingest_file) with this file_url."
)


def decide(headers, rows, format_status=None):
	"""The reason to claim a sheet, or None. Pure: format_status is the status
	of the Statement Format matching the header signature (None if none)."""
	if format_status == "Approved":
		return "approved_format"
	if normalize.is_debit_credit_ledger(headers):
		return "debit_credit_ledger"
	if normalize.sheet_side_signals(rows)[0]:
		return "supplier_signals"
	return None


def claim_attachment(file_doc=None, content=None, ext=None, user=None):
	"""kashef_chat_attachment_claims: claim a spreadsheet that is a statement
	or a ledger export. Errors are left to kashef_chat (logged, file read as
	before)."""
	ext = (ext or "").lower().lstrip(".")
	if not content or extract.kind_of(ext) != "Spreadsheet":
		return None
	rows = extract.sheet_rows(content, ext)
	if not rows:
		return None
	headers = [("" if h is None else str(h).strip()) for h in rows[normalize.find_header_row(rows)]]
	_sig, fmt = extract.find_format(headers)
	if decide(headers, rows, fmt.status if fmt else None):
		return {"claim": True, "note": NOTE}
	return None
