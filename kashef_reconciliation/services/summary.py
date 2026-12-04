"""What the chat agent sees, and how chat finds/starts a reconciliation.

The agent never sees statement lines or any text read from a file (party
names, remarks, descriptions): only counts, totals, statuses and sanitized
invoice numbers computed here. That keeps file content out of the agent's
context (prompt-injection containment) and keeps every tool result far below
kashef_chat's MAX_TOOL_OUTPUT_CHARS (12,000).
"""

import json
import re
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from kashef_reconciliation.services import books, chat_text, ingest, permissions, review, settings
from kashef_reconciliation.services import company as companies
from kashef_reconciliation.services.permissions import RECON, STATEMENT

MAX_DIFF_ROWS = 10
OPEN_STATUSES = ("Needs Side", "Queued", "Reading", "Ready", "Needs Review", "Needs Format")


def _safe_ref(value):
	return re.sub(r"[^0-9A-Za-z/\-]", "", str(value or ""))[:20] or None


def _num(value):
	return None if value is None else round(float(value), 3)


def _lang():
	"""Inside a chat turn, the chat's language (from the user's own words): on
	poc the site language was English while the user wrote Arabic, and the
	tables came back in English."""
	turn = getattr(frappe.local, "kashef_chat_turn", None) or {}
	if turn.get("session"):
		from kashef_reconciliation.services import chat_link

		lang = chat_link.chat_language(turn["session"], frappe.session.user)
		if lang:
			return lang
	return getattr(frappe.local, "lang", None) or "en"


def _precision(currency):
	"""The currency's own precision from its number format (JOD #,###.### = 3)."""
	from frappe.utils.number_format import NumberFormat

	fmt = (
		(currency and frappe.db.get_value("Currency", currency, "number_format"))
		or frappe.db.get_default("number_format")
		or "#,###.##"
	)
	try:
		return NumberFormat.from_string(fmt).precision
	except KeyError:
		return 2


def _display_blocks_on():
	"""Set by kashef_chat for its own in-process turns only (not MCP / mobile)."""
	return bool(frappe.flags.get("kashef_chat_display_blocks"))


def open_document_tag(name):
	return f'<open_document doctype="{RECON}" docname="{name}"/>'


def get_summary(user, name, lang=None):
	rec = permissions.get_doc(RECON, name, "read", user)
	review_first = sorted(
		(it for it in rec.items if it.result != "Matched"),
		key=lambda it: (
			it.review_decision != "Pending",
			-abs(
				(it.amount_diff if it.supplier_line_ref and it.our_line_ref else 0)
				or it.s_amount
				or it.o_amount
				or 0
			),
		),
	)
	rows = [
		{
			"invoice_no": _safe_ref(it.invoice_no),
			"result": it.result,
			# Float columns store 0 for "no line on this side"; report it as absent.
			"supplier_amount": _num(it.s_amount) if it.supplier_line_ref else None,
			"our_amount": _num(it.o_amount) if it.our_line_ref else None,
			"differences": it.diff_flags or None,
			"reasons": it.reason_code or None,
			"review": it.review_decision,
		}
		for it in review_first[:MAX_DIFF_ROWS]
	]
	out = {
		"reconciliation": rec.name,
		"status": rec.status,
		"docstatus": rec.docstatus,
		"supplier": rec.supplier,
		"company": rec.company,
		"statements": {
			"supplier": _statement_state(rec.supplier_statement),
			"ours": _statement_state(rec.our_statement),
		},
		"counts": {
			"matched": rec.matched_count,
			"matched_with_differences": rec.diff_count,
			"suggested": rec.suggested_count,
			"only_on_supplier_statement": rec.only_supplier_count,
			"only_in_our_books": rec.only_ours_count,
			"pending_review": rec.pending_review_count,
			"excluded": rec.excluded_count,
		},
		"totals": {"supplier": _num(rec.supplier_total), "ours": _num(rec.our_total), "gap": _num(rec.gap)},
		"gap_is_final": bool(rec.gap_is_final),
		"independent_check": rec.check_status,
		# What our books' file can't explain (books.py): codes for logic, sentences for people.
		"warning_codes": json.loads(rec.books_warnings or "[]"),
		"warnings": chat_text.warning_lines(rec.books_warnings, lang or _lang()),
		"rows_needing_attention": rows,
		"more_rows": max(0, len(review_first) - MAX_DIFF_ROWS),
		"open_document_tag": open_document_tag(rec.name),
	}
	currency = rec.currency or (
		frappe.get_cached_value("Company", rec.company, "default_currency") if rec.company else None
	)
	markdown = chat_text.summary_markdown(out, lang or _lang(), _precision(currency), currency)
	codes = {w.get("code") for w in out["warning_codes"]}
	tail = (
		(
			# Each case in its own words: on KRC-2026-00030 the agent turned
			# no_overlap into "the periods and numbers don't overlap", the
			# opposite of what it means.
			"Say clearly that the gap can't be explained from these files and is not final: they cover the "
			"same period and the same range of invoice numbers but hold different invoices (almost none "
			"pair on the invoice number). Don't say the periods or numbers don't overlap. "
			if "no_overlap" in codes
			else "Say clearly that the gap can't be explained from these files and is not final: they are "
			"for different periods. "
			if "periods_dont_overlap" in codes
			else ("" if out["gap_is_final"] else "Say clearly that the gap is BEFORE REVIEW and not final. ")
		)
		+ ("Mention every warning in the summary first. " if out["warnings"] else "")
		+ "Corrections, accepting or rejecting rows and completing the reconciliation are done by the user in the document, not by you."
	)
	blocked = [
		f"{st['statement']}: {st['status']}"
		for st in out["statements"].values()
		if st and st.get("status") in ("Needs Format", "Needs Side", "Failed")
	]
	if rec.status in ("Awaiting Files", "Processing") and blocked:
		# Nothing runs by itself here: a person must act first. On poc the agent
		# promised a result "within minutes" for a statement awaiting format
		# approval, and the user waited for nothing.
		out["reply_instructions"] = (
			"The reconciliation was created but has NO result, and none will come by itself: "
			+ "; ".join(blocked)
			+ ". Needs Format = an Accounts Manager must approve the proposed format in Desk and read the file "
			"again (you cannot approve it). Needs Side = ask the user which side the file is. Failed = the file "
			"cannot be used; say why. Tell the user exactly what is needed, add open_document_tag exactly as "
			"given, and do NOT say the result will appear automatically."
		)
		return out
	if rec.status in ("Awaiting Files", "Processing"):
		# A photo is still being read in the background; it can't finish during
		# this turn (same job queue). The result is posted to the chat later
		# (chat_link.post_reconciliation_ready).
		out["reply_instructions"] = (
			"The reconciliation was created, but a file is still being read in the background, so there is no "
			"result yet. Tell the user briefly that the result will appear in this chat automatically when reading "
			"finishes (usually within a few minutes), and add open_document_tag exactly as given. Do not show a "
			"summary table, do not call any tool to wait or check, and do not ask the user to ask again."
		)
		return out
	if _display_blocks_on():
		# The chat inserts these exact tables and the document card itself.
		block_id = f"recon-summary-{rec.name}"
		out["display_block"] = {"id": block_id, "markdown": f"{markdown}\n\n{out['open_document_tag']}"}
		out["reply_instructions"] = (
			f'Write exactly <kashef_block id="{block_id}"/> on its own line where the summary goes; the chat shows '
			"the tables and the document card there. Do not retype the tables, the numbers or the open_document tag. "
			+ tail
		)
	else:
		out["markdown_summary"] = markdown
		out["reply_instructions"] = (
			"Paste markdown_summary as-is, including the attention table — do not rewrite, shorten or drop it. "
			"Then add open_document_tag exactly as given. " + tail
		)
	return out


def _statement_state(name):
	if not name:
		return None
	status, lines = frappe.db.get_value(STATEMENT, name, ["extraction_status", "line_count"])
	return {"statement": name, "status": status, "lines": lines or 0}


def find_open(user, chat_session=None, supplier=None, party_code=None, company=None):
	"""Open reconciliations and unlinked statements the user can read, best first:
	same chat session, then supplier / party code, company, recency (last N days).
	Only ever a list to ask the user about; never links anything."""
	days = settings.get().find_open_days or 30
	since = now_datetime() - timedelta(days=days)
	supplier_name = permissions.resolve_supplier(user, supplier)[0] if supplier else None
	company_name = permissions.resolve_company(user, company)[0] if company else None
	party_code = _safe_ref(party_code)

	recs = frappe.get_list(
		RECON,
		filters={"docstatus": 0, "modified": [">=", since]},
		fields=[
			"name",
			"status",
			"supplier",
			"company",
			"external_party_code",
			"chat_session",
			"supplier_statement",
			"our_statement",
			"modified",
		],
		order_by="modified desc",
		limit_page_length=50,
		user=user,
	)
	linked = {r.supplier_statement for r in recs} | {r.our_statement for r in recs}
	sts = frappe.get_list(
		STATEMENT,
		filters={"extraction_status": ["in", OPEN_STATUSES], "modified": [">=", since]},
		fields=[
			"name",
			"side",
			"extraction_status",
			"supplier",
			"company",
			"external_party_code",
			"chat_session",
			"modified",
		],
		order_by="modified desc",
		limit_page_length=50,
		user=user,
	)

	def score(d):
		s, why = 0, []
		if chat_session and d.chat_session == chat_session:
			s, why = s + 100, [*why, "same chat"]
		if supplier_name and d.supplier == supplier_name:
			s, why = s + 50, [*why, "same supplier"]
		if party_code and d.external_party_code == party_code:
			s, why = s + 40, [*why, "same party code"]
		if company_name and d.company == company_name:
			s, why = s + 10, [*why, "same company"]
		return s, why

	candidates = []
	for r in recs:
		s, why = score(r)
		candidates.append(
			{
				"type": "reconciliation",
				"name": r.name,
				"status": r.status,
				"supplier": r.supplier,
				"company": r.company,
				"has_supplier_statement": bool(r.supplier_statement),
				"has_our_statement": bool(r.our_statement),
				"score": s,
				"why": why,
				"modified": str(r.modified),
			}
		)
	for st in sts:
		if st.name in linked:
			continue
		s, why = score(st)
		candidates.append(
			{
				"type": "statement",
				"name": st.name,
				"side": st.side,
				"status": st.extraction_status,
				"supplier": st.supplier,
				"company": st.company,
				"score": s,
				"why": why,
				"modified": str(st.modified),
			}
		)
	# Newest first, then (stable) best score first.
	candidates.sort(key=lambda c: c["modified"], reverse=True)
	candidates = sorted(candidates, key=lambda c: -c["score"])[:10]
	markdown = chat_text.open_list_markdown(candidates, _lang())
	ask = "ASK the user which one to continue (or whether to start a new reconciliation) before calling kashef_recon_start. Never link without the user's answer."
	out = {"candidates": candidates, "window_days": days}
	if _display_blocks_on():
		out["display_block"] = {"id": "recon-open-list", "markdown": markdown}
		out["reply_instructions"] = (
			'Write exactly <kashef_block id="recon-open-list"/> on its own line where the list goes; the chat shows it. Do not retype the list. Then '
			+ ask
		)
	else:
		out["markdown_list"] = markdown
		out["reply_instructions"] = "Paste markdown_list as-is, then " + ask
	return out


def start(
	user,
	supplier_statement=None,
	our_statement=None,
	reconciliation=None,
	supplier=None,
	company=None,
	period_from=None,
	period_to=None,
	chat_session=None,
	chat_turn_id=None,
):
	"""Create a reconciliation (or fill an existing draft) from statements the user can read."""
	s_st = permissions.get_doc(STATEMENT, supplier_statement, "read", user) if supplier_statement else None
	o_st = permissions.get_doc(STATEMENT, our_statement, "read", user) if our_statement else None
	if s_st and s_st.side != "Supplier Statement":
		frappe.throw(_("{0} is not a supplier statement").format(s_st.name))
	if o_st and o_st.side != "Our Books":
		frappe.throw(_("{0} is not an our-books statement").format(o_st.name))

	existing_rec = permissions.get_doc(RECON, reconciliation, "write", user) if reconciliation else None
	given = None
	if company:
		given, candidates = permissions.resolve_company(user, company)
		if not given:
			return ingest.needs_company(candidates, given=company)
	linked = [
		frappe.db.get_value(STATEMENT, n, "company")
		for n in ((existing_rec.supplier_statement, existing_rec.our_statement) if existing_rec else ())
		if n
	]
	try:
		chosen = companies.pick(
			given,
			existing_rec.company if existing_rec else None,
			*(st.company for st in (s_st, o_st) if st),
			*linked,
		)
	except companies.CompanyConflict as e:
		frappe.throw(
			_("A reconciliation and its statements must belong to one company; these differ: {0}").format(
				", ".join(e.args[0])
			),
			title=_("Company mismatch"),
		)
	if not chosen:
		return ingest.needs_company(permissions.resolve_company(user, None)[1])

	if existing_rec:
		rec = existing_rec
		if rec.docstatus != 0:
			frappe.throw(_("This reconciliation is already completed"))
	else:
		permissions.require(RECON, "create", user)
		rec = frappe.new_doc(RECON)
		rec.owner = user
		rec.chat_session = chat_session
		rec.chat_turn_id = chat_turn_id

	if s_st:
		rec.supplier_statement = s_st.name
	if o_st:
		rec.our_statement = o_st.name
	supplier_candidates = []
	if supplier:
		rec.supplier, supplier_candidates = permissions.resolve_supplier(user, supplier)
	rec.company = chosen
	if period_from and period_to:
		rec.period_from, rec.period_to = getdate(period_from), getdate(period_to)

	rec.flags.kashef_service = True
	if rec.is_new():
		rec.insert(ignore_permissions=True)
	else:
		rec.save(ignore_permissions=True)
	review.run_matching(user, rec.name)
	out = get_summary(user, rec.name)
	if supplier and not rec.supplier:
		out["supplier_candidates"] = supplier_candidates
		out["reply_instructions"] += (
			" The supplier name matched several (or no) suppliers: ask the user which one."
		)
	return out
