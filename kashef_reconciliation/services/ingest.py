"""Turning an uploaded file into a Kashef Statement.

- The user must be able to read the source File (kashef_chat's
  get_readable_file → File.has_permission("read")) and create a Statement.
- The user's own File record is never modified. The statement gets a NEW
  private File (same bytes) attached to it, so the statement's permissions
  govern that copy.
- Same bytes + same side + a statement the user can already read → that
  statement is reused instead of a duplicate (chat and Desk land on the same
  document).
- Spreadsheets are read synchronously (deterministic, < 1 s). Images and PDFs
  run in a background job on the long queue, because a handwritten page with a
  second read takes ~20-40 s and gunicorn kills requests at 120 s.
- Nothing here ever writes to the chat's AICHAT_V1 Note.
"""

import base64
import hashlib
import io
import json
from collections import Counter
from decimal import Decimal

import frappe
from frappe import _
from kashef_chat.utils import file_reader

from kashef_reconciliation.services import books, crops, extract, normalize, permissions, plausibility, settings
from kashef_reconciliation.services import side as sides
from kashef_reconciliation.services.permissions import RECON, STATEMENT

REALTIME_EVENT = "kashef_recon_progress"


def ingest_file(
	user,
	file_url,
	side="auto",
	supplier=None,
	company=None,
	party_label=None,
	chat_session=None,
	chat_turn_id=None,
):
	file_doc = file_reader.get_readable_file(file_url, user=user)
	if not file_doc:
		permissions.deny()
	permissions.require(STATEMENT, "create", user)

	ext = file_reader.file_extension(file_doc.file_name or file_url)
	kind = extract.kind_of(ext)
	if not kind:
		frappe.throw(_("Files of type .{0} can't be read as a statement").format(ext or "?"))
	# Never let Frappe's insert defaults fill an empty company: that silently put
	# the demo company on statements of real-company reconciliations on poc.
	company_name, company_candidates = permissions.resolve_company(user, company)
	if not company_name:
		return needs_company(company_candidates, given=company)
	content = file_reader.read_file_bytes(file_doc)
	file_hash = hashlib.sha256(content).hexdigest()
	side, side_confidence, side_reasons, party_hint = _resolve_side(side, kind, content, ext)

	existing = _existing_statement(user, file_hash, side, company_name)
	if existing:
		st = frappe.get_doc(STATEMENT, existing)
		writable = permissions.can(STATEMENT, "write", user, doc=st)
		if chat_session and not st.chat_session and writable:
			st.db_set("chat_session", chat_session)
		if writable and side and not st.side:
			# The person has now chosen the side of a file that was waiting for it.
			st.side = side
			st.party_label = st.party_label or party_hint
			st.flags.kashef_service = True
			st.save(ignore_permissions=True)
			start_reading(user, st, content, ext)
		elif writable and (
			st.extraction_status == "Failed"
			or (st.extraction_status == "Needs Format" and st.source_type == "Spreadsheet")
		):
			# Uploading it again tries again: the format may have been approved
			# since, or (a debit/credit ledger) is now recognised as unsupported.
			start_reading(user, st, content, ext)
		return _only_company(
			describe(
				st, reused=True, side_confidence=side_confidence if side else "unknown", side_reasons=side_reasons
			),
			company,
		)

	st = frappe.new_doc(STATEMENT)
	st.update(
		{
			"side": side,
			"source_type": kind,
			"extraction_status": "Draft",
			"company": company_name,
			"supplier": _resolve(permissions.resolve_supplier, user, supplier),
			"party_label": (party_label or "").strip()[:140] or party_hint,
			"chat_session": chat_session,
			"chat_turn_id": chat_turn_id,
		}
	)
	st.owner = user
	st.flags.kashef_service = True
	st.insert(ignore_permissions=True)
	_attach_private_copy(st, file_doc, content, file_hash)
	start_reading(user, st, content, ext)
	return _only_company(describe(st, side_confidence=side_confidence, side_reasons=side_reasons), company)


def _only_company(out, given):
	"""No company given and the user can access only one: it was taken, and the
	reply says which (the company is never filled in silently)."""
	if not given and out.get("company"):
		out["company_chosen"] = "only_company"
		out["reply_instructions"] = (
			f"Say that the company is {out['company']} (the only company the user can access). "
			+ (out.get("reply_instructions") or "")
		)
	return out


def needs_company(candidates, given=None):
	"""Nothing created: the company must be chosen first. Candidates come from the
	database (companies the user can read), never from the file."""
	return {
		"statement": None,
		"status": "Needs Company",
		"needs_company": True,
		"company_given": (given or "")[:140] or None,
		"company_candidates": candidates[:10],
		"reply_instructions": "The company could not be determined (none or several match). Ask the user which company, "
		"then call the tool again with company set. Nothing was created or read.",
	}


def _existing_statement(user, file_hash, side, company):
	"""The same bytes already read (or waiting for a side) for the same company,
	readable by the user: same side first, then one still without a side; with
	no side given, any. The same file under another company is a new statement."""
	rows = frappe.get_list(
		STATEMENT,
		filters={"file_hash": file_hash, "company": company},
		fields=["name", "side"],
		order_by="creation desc",
		limit_page_length=20,
		user=user,
	)
	for wanted in [side, None] if side else [None, *sides.SIDES]:
		for row in rows:
			if (row.side or None) == wanted:
				return row.name
	return None


def read_statement(user, name):
	"""Desk "Read File" on a statement created by hand with source_file attached."""
	st = permissions.get_doc(STATEMENT, name, "write", user)
	if not st.source_file:
		frappe.throw(_("Attach the statement file first"))
	if not st.side:
		frappe.throw(
			_("Choose the side first: is this the supplier's statement or our books?"),
			title=_("Side required"),
		)
	if not st.company:
		frappe.throw(_("Choose the company first"), title=_("Company required"))
	if st.extraction_status in ("Queued", "Reading"):
		return describe(st)
	file_doc = file_reader.get_readable_file(st.source_file, user=user)
	if not file_doc:
		permissions.deny()
	ext = file_reader.file_extension(file_doc.file_name or st.source_file)
	kind = extract.kind_of(ext)
	if not kind:
		frappe.throw(_("Files of type .{0} can't be read as a statement").format(ext or "?"))
	content = file_reader.read_file_bytes(file_doc)
	file_hash = hashlib.sha256(content).hexdigest()
	st.source_type = kind
	st.flags.kashef_service = True
	st.save(ignore_permissions=True)
	_attach_private_copy(st, file_doc, content, file_hash)
	start_reading(user, st, content, ext)
	return describe(st)


def start_reading(user, st, content, ext):
	if not st.side:
		# Nothing is read until a person chooses the side (chat: the agent asks;
		# Desk: the side field, then Read File).
		_set_status(st, "Needs Side")
		return
	if st.source_type == "Spreadsheet":
		read_spreadsheet(user, st, content, ext)
		from kashef_reconciliation.services import review

		review.on_statement_ready(user, st.name)
		return
	_set_status(st, "Queued")
	frappe.enqueue(
		"kashef_reconciliation.services.ingest.run_image_job",
		queue="long",
		timeout=1800,
		job_id=f"kashef_recon_read::{frappe.local.site}::{st.name}",
		deduplicate=True,
		enqueue_after_commit=True,
		statement=st.name,
		user=user,
	)


# ---------------------------------------------------------------- spreadsheets


LEDGER_UNREADABLE = (
	"This file is a debit/credit ledger (مدين / دائن / رصيد), but its debit, credit and date columns could not "
	"be found, so nothing was read from it."
)


def _read_ledger(st, rows, header_index):
	lines, info = normalize.ledger_lines(rows, header_index)
	cols = info["columns"]
	if not lines or not {"debit", "credit", "doc_date"} <= set(cols):
		return _fail(st, LEDGER_UNREADABLE)
	sections, breaks = normalize.ledger_sections(lines) if "balance" in cols else ([], [])
	notes = []
	written, total = info["total_row"], info["sum_lines"]
	if written is None:
		check = "None"
		notes.append(_("No total row in the file"))
	elif abs(written - total) <= Decimal("0.005"):
		check = "OK"
		notes.append(_("Total row {0} equals the sum of lines").format(written))
	else:
		check = "Mismatch"
		covered = [k + 1 for k, sec in enumerate(sections) if abs(sec[2] - written) <= Decimal("0.005")]
		notes.append(
			_("Total row {0}, sum of lines {1}").format(written, total)
			+ (
				"; " + _("the total row covers section {0} only").format(", ".join(map(str, covered)))
				if covered
				else ""
			)
		)
	if len(sections) > 1:
		notes.append(
			_("{0} running-balance sections: {1}").format(
				len(sections),
				"; ".join(
					_("rows {0}-{1} = {2}").format(lines[a]["row_index"], lines[b]["row_index"], amount)
					for a, b, amount in sections
				),
			)
		)
	if breaks:
		check = "Mismatch"
		notes.append(_("running balance breaks on {0} rows").format(len(breaks)))
	elif sections:
		notes.append(_("running balance consistent"))
	if info["copies_skipped"]:
		notes.append(_("{0} repeated rows (exact copies) skipped").format(info["copies_skipped"]))
	st.format_profile = None
	_store_lines(
		st, lines, written_total=written, check=(check, "; ".join(notes)), balance_breaks=set(breaks)
	)
	st.error_message = None
	_set_status(st, "Ready")


def read_spreadsheet(user, st, content, ext):
	rows = extract.sheet_rows(content, ext)
	if not rows:
		return _fail(st, _("The spreadsheet is empty"))
	header_index = normalize.find_header_row(rows)
	headers = [("" if h is None else str(h).strip()) for h in rows[header_index]]
	signature, fmt = extract.find_format(headers)
	if not fmt and st.format_profile:
		fmt = frappe.get_doc("Kashef Statement Format", st.format_profile)
	if not (fmt and fmt.status == "Approved") and normalize.is_debit_credit_ledger(headers):
		# Read as it is, deterministically, instead of proposing a column map
		# (the model's proposal for such a file on poc was wrong).
		return _read_ledger(st, rows, header_index)
	if not fmt:
		fmt = _propose_format(headers, rows, header_index, signature)
	st.format_profile = fmt.name
	if fmt.status != "Approved":
		st.error_message = _(
			"New spreadsheet layout: an Accounts Manager must check and approve format {0}, then read the file again."
		).format(fmt.name)
		_set_status(st, "Needs Format")
		return

	lines, info = normalize.sheet_lines(rows, extract.profile_of(fmt), header_index)
	codes = Counter(l["party_code"] for l in lines if l.get("party_code"))
	currencies = Counter(l["currency"] for l in lines if l.get("currency"))
	if codes and not st.external_party_code:
		st.external_party_code = codes.most_common(1)[0][0][:140]
	if currencies and not st.currency and frappe.db.exists("Currency", currencies.most_common(1)[0][0]):
		st.currency = currencies.most_common(1)[0][0]
	if info["total_check"] is None:
		check, detail = "None", _("No total row in the file")
	else:
		check = "OK" if info["total_check"] else "Mismatch"
		detail = _("Total row {0}, sum of lines {1}").format(info["total_row"], info["sum_lines"])
	_store_lines(st, lines, written_total=info["total_row"], check=(check, detail))
	st.error_message = None
	_set_status(st, "Ready")


def company_codes_from_source(st):
	"""{unit_label: company code} from a spreadsheet statement's own file, for
	lines read before company_code was stored on the line. Reads only: the
	lines are not changed (books.py uses the codes for its warning)."""
	try:
		file_doc = frappe.get_doc("File", {"file_url": st.source_file, "attached_to_name": st.name})
		content = file_reader.read_file_bytes(file_doc)
		rows = extract.sheet_rows(content, file_reader.file_extension(file_doc.file_name or st.source_file))
	except Exception:
		frappe.log_error(title=f"Kashef Reconciliation: company codes of {st.name}")
		return {}
	if not rows:
		return {}
	header_index = normalize.find_header_row(rows)
	headers = [("" if h is None else str(h).strip()) for h in rows[header_index]]
	cmap = (
		json.loads(frappe.db.get_value("Kashef Statement Format", st.format_profile, "column_map") or "{}")
		if st.format_profile
		else {}
	)
	idx = normalize.company_code_column(headers, cmap)
	if idx is None:
		return {}
	return {
		f"Row {n}": str(row[idx]).strip()
		for n, row in enumerate(rows[header_index + 1 :], header_index + 2)
		if idx < len(row) and row[idx] not in (None, "")
	}


def _propose_format(headers, rows, header_index, signature):
	"""A Proposed format from the model's column map. Approval is a person's job."""
	proposal = extract.propose_format(headers, rows, header_index, settings.reader("primary"))
	fmt = frappe.new_doc("Kashef Statement Format")
	fmt.update(
		{
			"format_name": f"Proposed {signature}",
			"source_system": _("Proposed from an uploaded file"),
			# No default side: the approver chooses it (see api.approve_format).
			"default_side": None,
			"status": "Proposed",
			"header_signature": signature,
			"headers_raw": json.dumps(headers, ensure_ascii=False),
			"column_map": json.dumps(proposal["column_map"], indent=1, ensure_ascii=False),
			"invoice_no_regex": proposal["invoice_no_regex"],
			"sign_convention": proposal["sign_convention"],
		}
	)
	fmt.flags.kashef_service = True
	fmt.insert(ignore_permissions=True)
	return fmt


# ---------------------------------------------------------------- images / PDFs (background)


def run_image_job(statement, user):
	st = frappe.get_doc(STATEMENT, statement)
	if not permissions.can(STATEMENT, "write", user, doc=st):
		return
	try:
		_read_images(user, st)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			title=f"Kashef Reconciliation: reading {statement} failed", message=frappe.get_traceback()
		)
		st = frappe.get_doc(STATEMENT, statement)
		_fail(st, _("Reading failed. Check the reader settings and try again."))
		frappe.db.commit()
		_publish(user, st, "failed")
		from kashef_reconciliation.services import chat_link

		chat_link.post_statement_failed(user, statement)
		return
	frappe.db.commit()
	_publish(user, st, "done")
	from kashef_reconciliation.services import review

	review.on_statement_ready(user, st.name, background=True)
	frappe.db.commit()


def _read_images(user, st):
	_set_status(st, "Reading")
	frappe.db.commit()
	_publish(user, st, "reading", 5)

	content, ext, images = _statement_images(st)
	cfg = settings.get()
	texts = file_reader.pdf_page_texts(content)[1] if ext == "pdf" and cfg.get("use_pdf_text_layer") else None

	primary = settings.reader("primary")
	pages = extract.read_pages(images, primary, texts)
	failed = [p for p in pages if p["error"]]
	if failed:
		for p in failed:
			frappe.log_error(
				title=f"Kashef Reconciliation: page {p['page']} of {st.name}", message=p["error"]
			)
		frappe.throw(_("{0} of {1} pages could not be read").format(len(failed), len(pages)))
	_publish(user, st, "primary_done", 50)

	st.reader_model = f"{primary['row'].provider_name}: {primary['model']} ({primary['mode']})"
	_save_units(st, pages, "primary")

	second_outputs = third_outputs = None
	st.second_reader_model = None
	consensus = settings.consensus_mode()
	if consensus in ("Second only", "Tie-break"):
		second_reader = settings.reader("second")
		pages2 = extract.read_pages(images, second_reader, texts)
		if any(p["error"] for p in pages2):
			# The second read only highlights cells; losing it is not fatal.
			frappe.log_error(
				title=f"Kashef Reconciliation: second read of {st.name}",
				message=json.dumps([p["error"] for p in pages2]),
			)
		else:
			second_outputs = [
				{
					"page": p["page"],
					"parts": len(p["parts"]),
					"output": p["output"],
					"fit": p.get("fit"),
					"strip_offset": second_reader.get("offset") or 0.0,
				}
				for p in pages2
			]
			shifted = ", strips shifted by half" if second_reader.get("offset") else ""
			st.second_reader_model = f"{second_reader['model']} ({second_reader['mode']}{shifted})"
		_publish(user, st, "second_done", 85)

	if consensus == "Tie-break" and second_outputs:
		third_reader = settings.reader("third")
		pages3 = extract.read_pages(images, third_reader, texts)
		if any(p["error"] for p in pages3):
			# Without the third reading the lines fall back to "Second only".
			frappe.log_error(
				title=f"Kashef Reconciliation: third read of {st.name}",
				message=json.dumps([p["error"] for p in pages3]),
			)
		else:
			third_outputs = [
				{"page": p["page"], "parts": len(p["parts"]), "output": p["output"]} for p in pages3
			]
			st.second_reader_model += f"; tie-break {third_reader['model']} ({third_reader['mode']})"
		_publish(user, st, "third_done", 92)

	# Every page output is kept as read, so a better normalization rule can be
	# re-applied later without paying for the reading again (renormalize()).
	st.reading_raw = json.dumps(
		{
			"primary": [
				{"page": p["page"], "parts": len(p["parts"]), "output": p["output"], "fit": p.get("fit")}
				for p in pages
			],
			"second": second_outputs,
			"third": third_outputs,
		},
		ensure_ascii=False,
	)
	_lines_from_raw(user, st, images=images)
	_save_crops(st, images)


def _statement_images(st):
	"""(file bytes, extension, page images as the reader sees them) of an image
	statement's own private copy."""
	file_doc = frappe.get_doc("File", {"file_url": st.source_file, "attached_to_name": st.name})
	content = file_reader.read_file_bytes(file_doc)
	ext = file_reader.file_extension(file_doc.file_name or st.source_file)
	_page_count, images = extract.page_images(content, ext, settings.get().get("image_fit") or "Fixed")
	return content, ext, extract.prepare_images(images, settings.get().get("image_preprocessing"))


def _save_crops(st, images):
	"""An approximate crop of the page around each line (crops.py), for the
	reviewer. Private and not attached (like the page units): served only by
	api.line_crop after the statement's read check. Written with db_set, so
	no new version of the statement. A failure costs the crops, never the
	reading."""
	try:
		old = frappe.get_all(
			"File",
			filters={"file_name": ["like", f"{st.name}-line-%"], "attached_to_name": ["is", "not set"]},
			pluck="name",
		)
		for name in old:
			frappe.delete_doc("File", name, ignore_permissions=True, force=True)
		by_page = {}
		for line in st.lines:
			by_page.setdefault(line.page or 1, []).append(line)
		for page, lines in by_page.items():
			if not 0 < page <= len(images):
				continue
			lines.sort(key=lambda l: l.line_no)
			for line, crop in zip(lines, crops.page_crops(images[page - 1], len(lines)), strict=False):
				buf = io.BytesIO()
				crop.convert("RGB").save(buf, "JPEG", quality=crops.JPEG_QUALITY)
				f = frappe.get_doc(
					{
						"doctype": "File",
						"file_name": f"{st.name}-line-{line.line_no}.jpg",
						"content": buf.getvalue(),
						"is_private": 1,
					}
				).insert(ignore_permissions=True)
				line.db_set("crop_url", f.file_url, update_modified=False)
	except Exception:
		frappe.log_error(title=f"Kashef Reconciliation: line crops of {st.name}", message=frappe.get_traceback())


def _lines_from_raw(user, st, images=None):
	"""Lines from the stored reading. images: the page images of a fresh read,
	for the zoomed check (verify_mode); without them (renormalize) the stored
	answers of an earlier check are applied again, with no model call."""
	raw = json.loads(st.reading_raw)

	def lines_of(outputs):
		pages = [
			{"page": o["page"], "output": o["output"], "parts": [None] * o["parts"], "error": None}
			for o in outputs
		]
		return extract.lines_from_pages(pages)

	lines, info = lines_of(raw["primary"])
	header = next((i["header"] for i in info if i.get("header")), {})
	st.header_raw = json.dumps(
		{"header": header, "pages": [{k: v for k, v in i.items() if k != "header"} for i in info]},
		ensure_ascii=False,
		default=str,
	)
	second = (
		{"lines": lines_of(raw["second"])[0], "model": st.second_reader_model} if raw.get("second") else None
	)
	if second and raw.get("third"):
		# Tie-break: the value two of three readers agree on; lines where they
		# don't all agree get readers_disagree (review unless matched exactly).
		lines, disagree, votes = normalize.consensus(lines, second["lines"], lines_of(raw["third"])[0])
		for i in disagree:
			lines[i]["check_flags"] = [*(lines[i].get("check_flags") or []), "readers_disagree"]
		second["votes"] = votes

	# On poc the model returned the whole letterhead (name, activity, address,
	# mobile) as the party name, so the name is cut out here and the full
	# letterhead kept in its own field.
	letterhead = (header.get("letterhead_raw") or "").strip() or (header.get("party_name_raw") or "").strip()
	st.letterhead_raw = letterhead[:2000] or None
	if not st.party_label and header.get("party_name_raw"):
		st.party_label = normalize.party_name(header["party_name_raw"]) or None
	if not st.supplier and st.party_label:
		name, _cands = permissions.resolve_supplier(user, st.party_label)
		st.supplier = name

	written = next((i["written_total"] for i in info if i.get("written_total") is not None), None)
	# The latest date any page header gives: a misread too early would flag
	# correct lines as after the statement; one too late only weakens the check.
	stated = [normalize.parse_date(i.get("header", {}).get("date_raw") or "") for i in info]
	stated = max((d for d in stated if d), default=None)
	balance_breaks = set()
	for page in {l["page"] for l in lines}:
		idx = [i for i, l in enumerate(lines) if l["page"] == page]
		breaks = normalize.running_balance_breaks([lines[i] for i in idx])
		if breaks is not None:
			balance_breaks.update(idx[b] for b in breaks)
	checks = _value_checks(st, raw, lines, fresh=images is not None)
	_verify(st, raw, lines, stated, balance_breaks, images, second)
	if checks:
		stored = json.loads(st.verify_json or "{}")
		stored["checks"] = checks
		st.verify_json = json.dumps(stored, ensure_ascii=False, default=str)
	_store_lines(
		st, lines, written_total=written, balance_breaks=balance_breaks, second=second, statement_date=stated
	)
	_set_status(st, "Ready")


def _original_images(st):
	"""The statement's pages as rendered, before any preparation for the reader
	(the shape check measures the handwriting as written)."""
	file_doc = frappe.get_doc("File", {"file_url": st.source_file, "attached_to_name": st.name})
	content = file_reader.read_file_bytes(file_doc)
	ext = file_reader.file_extension(file_doc.file_name or st.source_file)
	return extract.page_images(content, ext, settings.get().get("image_fit") or "Fixed")[1]


def _value_checks(st, raw, lines, fresh):
	"""The shape and closed checks (services/shape_check.py, closed_check.py),
	before the zoomed check, so the cells they doubt join it. They never change
	a value: a doubt adds zero_count_mismatch / loop_dot_mismatch /
	closed_check_disagree on the line and a suggestion for the reviewer.
	On a fresh read their results are kept in reading_raw; on renormalize the
	kept results are applied again when the lines are the same, with no model
	call. Returns {line_no: {field: {"value", "suggest", "why", "source"}}}."""
	from kashef_reconciliation.services import closed_check, shape_check

	shape_on, closed_on = settings.shape_check_on(), settings.closed_check_on()
	if fresh:
		raw.pop("shape_check", None)
		raw.pop("closed_check", None)
		if shape_on or closed_on:
			try:
				_run_value_checks(st, raw, lines, shape_on, closed_on)
			except Exception:
				frappe.log_error(title=f"Kashef Reconciliation: shape/closed check of {st.name}", message=frappe.get_traceback())
			st.reading_raw = json.dumps(raw, ensure_ascii=False, default=str)
	suggestions = {}

	def suggest(i, field, value, why, source):
		parsed = normalize.parse_amount(value) if field == "amount" else normalize.parse_date(value)
		if parsed is None:
			return
		suggestions.setdefault(str(i + 1), {})[field] = {"value": parsed, "suggest": value, "why": why, "source": source}

	def doubt(i, flag, field):
		line = lines[i]
		if flag not in (line.get("check_flags") or []):
			line["check_flags"] = [*(line.get("check_flags") or []), flag]
		own = line.setdefault("flag_fields", {})
		own[flag] = sorted({*own.get(flag, []), field})

	kept = raw.get("shape_check") or {}
	results = {}
	if kept.get("line_count") == len(lines):
		results = {int(i): per for i, per in (kept.get("results") or {}).items()}
		if kept.get("on"):
			for i, per in results.items():
				for field, res in per.items():
					if res.get("status") != "mismatch":
						continue
					doubt(i, res["code"], field)
					value = res.get("suggest")
					if isinstance(value, dict):
						value = closed_check._date_suggestion(lines[i], value)
					if value:
						suggest(i, field, value, res.get("why") or "", "shape")
	kept = raw.get("closed_check") or {}
	if kept.get("line_count") == len(lines):
		got = closed_check.decide(
			lines, [tuple(p) for p in kept["picked"]], kept["answers"], results if (raw.get("shape_check") or {}).get("on") else None
		)
		for (i, field), s in got["suggestions"].items():
			doubt(i, "closed_check_disagree", field)
			why = s["why"] + ("; the shape check counts the same" if s["with_shape"] else "")
			if s["suggest"]:
				suggest(i, field, s["suggest"], why, "closed")
	return suggestions


def _run_value_checks(st, raw, lines, shape_on, closed_on):
	"""Locate the cells and run the checks that are on; results into raw."""
	from kashef_reconciliation.services import closed_check, shape_check

	if not shape_check.available():
		raw["shape_check"] = {"on": shape_on, "line_count": len(lines), "skipped": {"all": "opencv (cv2) or numpy not installed"}, "results": {}}
		return
	pages = _original_images(st)
	info = {o["page"]: shape_check.roles_from_output(o["output"]) for o in raw["primary"] if o.get("output")}
	cells, skipped = shape_check.locate(pages, info, lines)
	results = shape_check.check_lines(pages, info, lines, cells)["results"]
	raw["shape_check"] = {
		"on": shape_on,
		"line_count": len(lines),
		"skipped": skipped,
		"results": {str(i): per for i, per in results.items()},
	}
	if not closed_on:
		return
	picked = closed_check.targets(lines, cells, results if shape_on else None)
	if not picked:
		return
	reader = settings.closed_check_reader()
	got = closed_check.run(lines, cells, picked, reader)
	for err in got["errors"]:
		frappe.log_error(title=f"Kashef Reconciliation: closed check of {st.name}", message=err)
	raw["closed_check"] = {
		"model": f"{reader['row'].provider_name}: {reader['model']}",
		"line_count": len(lines),
		"picked": picked,
		"share": closed_check.share(lines, picked),
		"answers": got["answers"],
		"seconds": got["seconds"],
		"calls": got["calls"],
	}


def _verify(st, raw, lines, stated, balance_breaks, images, second=None):
	"""The zoomed check of risky cells (services/verify.py), before the lines are
	stored. It only clears "uncertain" or adds verify_disagree; values read are
	never replaced, and the readers disagreeing is never cleared (verify.decide).
	Cells where the second reader (or the tie-break vote) disagrees are always
	checked, and the zoomed value is kept for them even when it agrees with the
	first reading: the reviewer sees three readings side by side. Answers are
	kept in reading_raw["verify"]; the zoomed values for the reviewer in
	verify_json ({line_no: {field: value}})."""
	from kashef_reconciliation.services import verify

	st.verify_json = None
	stored = raw.get("verify") or {}
	disagree = verify.disagree_cells(lines, second["lines"] if second else None, (second or {}).get("votes"))
	if images is not None:
		mode = settings.verify_mode()
		if mode == "Off":
			return
		extra = plausibility.check(lines, stated)
		for i in balance_breaks:
			extra.setdefault(i, []).append("balance_break")
		picked = verify.select(lines, mode, extra, disagree)
		if not picked:
			return
		reader = settings.verify_reader()
		try:
			got = verify.run(images, lines, picked, reader, extract.SHAPE_RULES)
		except Exception:
			frappe.log_error(title=f"Kashef Reconciliation: zoomed check of {st.name}", message=frappe.get_traceback())
			return
		for err in got["errors"]:
			frappe.log_error(title=f"Kashef Reconciliation: zoomed check of {st.name}", message=err)
		stored = {
			"mode": mode,
			"model": f"{reader['row'].provider_name}: {reader['model']}",
			"line_count": len(lines),
			"picked": picked,
			"answers": got["answers"],
			"seconds": got["seconds"],
			"calls": len(got["calls"]),
		}
		raw["verify"] = stored
		st.reading_raw = json.dumps(raw, ensure_ascii=False, default=str)
	elif not stored or stored.get("line_count") != len(lines):
		# Re-normalized into different lines: the answers no longer fit them.
		return
	result = verify.decide(lines, [tuple(p) for p in stored["picked"]], stored["answers"], disagree)
	st.verify_json = json.dumps(
		{
			"model": stored["model"],
			"mode": stored["mode"],
			"seconds": stored["seconds"],
			"calls": stored["calls"],
			"checked": len(stored["picked"]),
			"agreed": len(result["agreed"]),
			"disagreed": len(result["disagreed"]),
			"unread": len(result["unread"]),
			"lines": {str(i + 1): l["verify_values"] for i, l in enumerate(lines) if l.get("verify_values")},
		},
		ensure_ascii=False,
	)


def renormalize(user, name):
	"""Rebuild an image statement's lines from its stored model reading with the
	current normalization rules. No model call. Refused once a person has
	corrected a line, because their correction would be lost."""
	st = permissions.get_doc(STATEMENT, name, "write", user)
	if st.source_type != "Image/PDF" or not st.reading_raw:
		frappe.throw(
			_(
				"Only an image/PDF statement with a stored reading can be re-normalized; read the file again instead"
			)
		)
	if any(l.corrected_by for l in st.lines):
		frappe.throw(
			_(
				"Lines of this statement were corrected by hand; re-normalizing would discard those corrections"
			)
		)
	_lines_from_raw(user, st)
	# The lines are new rows: their crops are made again from the stored file.
	_save_crops(st, _statement_images(st)[2])
	frappe.db.commit()
	from kashef_reconciliation.services import review

	review.on_statement_ready(user, st.name)
	return describe(st)


def _save_units(st, pages, reader):
	"""Each part image the reader saw, as a private File attached to the statement
	("View source page" shows them; the statement's permissions govern them)."""
	st.set("units", [r for r in st.units if r.reader != reader])
	for page in pages:
		for (part, _img), jpeg in zip(page["parts"], page["jpegs"], strict=False):
			# Private and NOT attached: attached files show (and can be deleted) in
			# the statement's attachments sidebar. They are served only through
			# api.source_image, which checks the statement's permission.
			f = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": f"{st.name}-p{page['page']}-{part.replace(' ', '')}.jpg",
					"content": base64.b64decode(jpeg["data"]),
					"is_private": 1,
				}
			).insert(ignore_permissions=True)
			st.append(
				"units",
				{
					"unit_label": f"Page {page['page']}",
					"page": page["page"],
					"part": part,
					"reader": reader,
					"file_url": f.file_url,
				},
			)


# ---------------------------------------------------------------- storing


def _store_lines(
	st, lines, written_total=None, check=None, balance_breaks=(), second=None, statement_date=None
):
	today = frappe.utils.getdate(st.creation)
	window = settings.get().year_window_days or 730
	# Doubts a person would have scanning the page (plausibility.py). Readings
	# only: a spreadsheet's values are exact.
	doubts = plausibility.check(lines, statement_date) if st.source_type == "Image/PDF" else {}
	st.set("lines", [])
	second_values = normalize.second_read_values(lines, second["lines"]) if second else {}
	second_json = {}
	for i, l in enumerate(lines):
		flags = []
		if l.get("amount") is None:
			# Float columns can't hold NULL; this flag is how "unreadable" survives.
			flags.append("amount_missing")
		# The year check is for handwriting (٢٠٢٦ read as 2023); a spreadsheet's
		# dates are exact, and a ledger going back years is normal (poc).
		if (
			st.side == "Supplier Statement"
			and st.source_type != "Spreadsheet"
			and normalize.year_implausible(l.get("doc_date"), today, window)
		):
			flags.append("year_implausible")
		if i in balance_breaks:
			flags.append("balance_break")
		# Flags normalize already raised on the line (invoice_is_amount).
		flags += [f for f in (l.get("check_flags") or []) if f not in flags]
		flags += [f for f in doubts.get(i, []) if f not in flags]
		row = st.append(
			"lines",
			{
				"line_no": i + 1,
				"page": l.get("page") or 1,
				"unit_label": l.get("unit_label"),
				"invoice_no_raw": (l.get("invoice_no_raw") or "")[:140],
				"invoice_no": (l.get("invoice_no") or "")[:140] or None,
				"doc_date_raw": (l.get("doc_date_raw") or "")[:140],
				"doc_date": l.get("doc_date"),
				"amount_raw": (l.get("amount_raw") or "")[:140],
				"amount": float(l["amount"]) if l.get("amount") is not None else 0,
				"posting_date": l.get("posting_date"),
				"external_doc_no": (l.get("external_doc_no") or "")[:140],
				"clearing_ref": (l.get("clearing_ref") or "")[:140],
				"company_code": (l.get("company_code") or "")[:140] or None,
				"cleared": 1 if l.get("cleared") else 0,
				"struck": 1 if l.get("struck") else 0,
				"description": (l.get("description") or "")[:500],
				"remarks": (l.get("remarks") or "")[:500],
				"annotation": (l.get("annotation") or "")[:500] or None,
				"uncertain_fields": ",".join(l.get("uncertain_fields") or []),
				"check_flags": ",".join(flags),
			},
		)
		if second:
			second_json[row.line_no] = {
				k: (str(v) if v is not None else None) for k, v in second_values.get(i, {}).items()
			}
			if (second.get("votes") or {}).get(i):
				# [primary, second, third] per disputed field, for the reviewer.
				second_json[row.line_no]["votes"] = second["votes"][i]
	st.second_read_json = json.dumps({"model": second["model"], "lines": second_json}) if second else None
	refresh_totals(st, written_total=written_total, check=check, fresh=True)


def refresh_totals(st, written_total=None, check=None, fresh=False):
	"""Totals, period and the independent check, from the current (possibly
	corrected) lines. `fresh` = right after a reading, when a missing written
	total really means the document has none."""
	amounts = [
		Decimal(str(l.amount))
		for l in st.lines
		if not l.struck and "amount_missing" not in (l.check_flags or "")
	]
	total = sum(amounts, Decimal(0))
	dates = [frappe.utils.getdate(l.doc_date) for l in st.lines if l.doc_date]
	st.line_count = len(st.lines)
	st.total_extracted = float(total)
	st.period_from, st.period_to = (min(dates), max(dates)) if dates else (None, None)
	if written_total is not None:
		st.total_written = float(written_total)
		st.has_written_total = 1
	elif fresh:
		# A fresh reading without a total: the column can't hold NULL, so the
		# flag hides the 0 instead of showing it as a written total.
		st.total_written = 0
		st.has_written_total = 0
	if check:
		st.check_status, st.check_detail = check
	elif st.has_written_total:
		ok = abs(Decimal(str(st.total_written)) - total) <= Decimal("0.005")
		st.check_status = "OK" if ok else "Mismatch"
		st.check_detail = _("Written total {0}, sum of lines {1}").format(st.total_written, total)
	elif any("balance_break" in (l.check_flags or "") for l in st.lines):
		st.check_status, st.check_detail = (
			"Mismatch",
			_("Running balance does not follow the amounts on some rows"),
		)
	elif (
		st.source_type == "Image/PDF" and st.header_raw and '"balance"' in st.header_raw and _has_balance(st)
	):
		st.check_status, st.check_detail = "OK", _("Running balance consistent")
	else:
		st.check_status, st.check_detail = "None", _("No written total or running balance on the document")


def _has_balance(st):
	try:
		return any(p.get("roles", {}).get("balance") for p in json.loads(st.header_raw).get("pages", []))
	except ValueError:
		return False


def _attach_private_copy(st, file_doc, content, file_hash):
	if not (
		file_doc.attached_to_doctype == STATEMENT
		and file_doc.attached_to_name == st.name
		and file_doc.is_private
	):
		copy = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_doc.file_name,
				"content": content,
				"is_private": 1,
				"attached_to_doctype": STATEMENT,
				"attached_to_name": st.name,
				"attached_to_field": "source_file",
			}
		).insert(ignore_permissions=True)
		st.original_file_url = file_doc.file_url
		st.source_file = copy.file_url
	st.file_hash = file_hash
	st.flags.kashef_service = True
	st.save(ignore_permissions=True)


def _set_status(st, status):
	st.extraction_status = status
	st.flags.kashef_service = True
	st.save(ignore_permissions=True)


def _fail(st, message):
	st.error_message = message
	_set_status(st, "Failed")


def _publish(user, st, stage, percent=None):
	frappe.publish_realtime(
		REALTIME_EVENT,
		{
			"doctype": STATEMENT,
			"name": st.name,
			"stage": stage,
			"percent": percent,
			"status": st.extraction_status,
		},
		user=user,
		after_commit=True,
	)


def _resolve(resolver, user, text):
	return resolver(user, text)[0] if text else None


def _resolve_side(given, kind, content, ext):
	"""(side or None, confidence, reasons, party hint). See services/side.py."""
	format_side, signals, party = None, [], None
	if kind == "Spreadsheet" and sides.canonical(given) not in sides.SIDES:
		rows = extract.sheet_rows(content, ext)
		if rows:
			headers = [("" if h is None else str(h).strip()) for h in rows[normalize.find_header_row(rows)]]
			_sig, fmt = extract.find_format(headers)
			if fmt and fmt.status == "Approved":
				format_side = fmt.default_side
			signals, party = normalize.sheet_side_signals(rows)
	elif kind == "Spreadsheet":
		# A given side is kept; the signals only feed a warning (side.resolve).
		rows = extract.sheet_rows(content, ext)
		if rows:
			signals, party = normalize.sheet_side_signals(rows)
	side, confidence, reasons = sides.resolve(given, kind, format_side, signals)
	return side, confidence, reasons, party


def describe(st, reused=False, side_confidence=None, side_reasons=None):
	"""What tools and endpoints return about a statement: status and numbers only,
	never line text or anything read from the file (prompt-injection containment)."""
	out = {
		"statement": st.name,
		"side": st.side or "unknown",
		"side_confidence": side_confidence,
		"side_reasons": side_reasons or [],
		"status": st.extraction_status,
		"reused_existing": reused,
		"supplier": st.supplier,
		"company": st.company,
		"line_count": st.line_count or 0,
		"period": [
			str(st.period_from) if st.period_from else None,
			str(st.period_to) if st.period_to else None,
		],
		"total_of_lines": st.total_extracted,
		"independent_check": st.check_status,
		"format": st.format_profile,
		"needs_format_approval": st.extraction_status == "Needs Format",
		"needs_side": not st.side,
		"warnings": books.statement_warnings(
			st.side,
			[
				{
					"cleared": l.cleared,
					"struck": l.struck,
					"check_flags": l.check_flags,
					"uncertain_fields": l.uncertain_fields,
				}
				for l in st.lines
			]
			if st.extraction_status == "Ready"
			else [],
			st.check_status,
			side_reasons or [],
		),
	}
	if not st.side:
		out["reply_instructions"] = (
			"The side of this file is unknown and nothing was read. Ask the user whether it is the SUPPLIER'S "
			"statement or OUR books, then call kashef_recon_ingest_file again with the same file_url and side."
		)
	elif st.extraction_status == "Needs Format":
		# On poc the agent asked "shall I approve the format?" and then promised
		# a result "automatically within minutes"; neither was possible.
		out["reply_instructions"] = (
			"Nothing was read from this file: its spreadsheet layout is new. Only an Accounts Manager can check "
			f"and approve the proposed format ({st.format_profile}) in Desk and then read the file again. You "
			"cannot approve it: do not offer to. Tell the user exactly this. A reconciliation can still be "
			"started; its result will be posted to this chat only after that approval and re-read."
		)
	elif st.extraction_status == "Failed":
		out["error"] = st.error_message
		out["reply_instructions"] = (
			"Nothing usable was read from this file. Tell the user the reason given in `error`, in their language, "
			"and do not start a reconciliation with this statement or say a result will follow. Do not offer to "
			"convert, re-map or retry this file yourself: you can't. The only way forward is a file in a supported "
			"layout (a photo or PDF of the statement, or a spreadsheet)."
		)
	elif out["warnings"]:
		out["reply_instructions"] = (
			"Tell the user each entry of `warnings` (computed from the file, in their language) before anything "
			"else. The file was kept, not refused: if a side looks wrong, they can change it in Desk (Change Side); "
			"doubtful lines are checked and corrected by them in Desk. Don't call any result final."
		)
	return out


def change_side(user, name, new_side, reason=None):
	"""The only way to move a statement that was read to the other side. Every
	draft reconciliation using it is re-linked (services/side.relink_plan) and
	re-run; a completed one blocks the change. Recorded as a comment and in the
	version log."""
	new_side = sides.canonical(new_side)
	if new_side not in sides.SIDES:
		frappe.throw(_("Side must be Supplier Statement or Our Books"))
	st = permissions.get_doc(STATEMENT, name, "write", user)
	if st.side == new_side:
		return describe(st)
	links = frappe.get_all(
		RECON,
		or_filters={"supplier_statement": name, "our_statement": name},
		fields=["name", "docstatus", "supplier_statement", "our_statement"],
	)
	done = [l.name for l in links if l.docstatus != 0]
	if done:
		frappe.throw(_("Completed reconciliations use this statement: {0}").format(", ".join(done)))
	for l in links:
		if not permissions.can(RECON, "write", user, doc=l.name):
			frappe.throw(
				_("You can't change a reconciliation that uses this statement: {0}").format(l.name),
				frappe.PermissionError,
			)

	old_side = st.side
	st.side = new_side
	today = frappe.utils.getdate(st.creation)
	window = settings.get().year_window_days or 730
	for line in st.lines:
		# The year check applies to supplier statements only.
		flags = [f for f in (line.check_flags or "").split(",") if f and f != "year_implausible"]
		if (
			new_side == "Supplier Statement"
			and st.source_type != "Spreadsheet"
			and normalize.year_implausible(
				frappe.utils.getdate(line.doc_date) if line.doc_date else None, today, window
			)
		):
			flags.append("year_implausible")
		line.check_flags = ",".join(flags)
	st.flags.kashef_service = True
	st.save(ignore_permissions=True)
	st.add_comment(
		"Edit",
		_("Side changed from {0} to {1} by {2}. {3}").format(old_side or "-", new_side, user, reason or ""),
	)

	from kashef_reconciliation.services import review

	relinked = []
	for l in links:
		updates = sides.relink_plan(name, new_side, l.supplier_statement, l.our_statement)
		if not updates:
			continue
		rec = frappe.get_doc(RECON, l.name)
		rec.update(updates)
		rec.flags.kashef_service = True
		rec.save(ignore_permissions=True)
		rec.add_comment("Edit", _("{0} moved to {1}: links updated").format(name, new_side))
		review.run_matching(user, l.name)
		relinked.append({"reconciliation": l.name, **{k: v for k, v in updates.items()}})
	out = describe(st)
	out["relinked"] = relinked
	return out
