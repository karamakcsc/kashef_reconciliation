"""Running the match on a reconciliation, and the reviewer's actions.

- run_matching is synchronous, deterministic and idempotent: same lines + same
  settings + same rejected pairs -> same items. A reviewer's decision survives
  a re-run while the item's inputs (fingerprint) are unchanged.
- Corrections change a statement line's normalized value. The raw value stays,
  and the first normalized value is kept in original_values. Nothing is ever
  corrected automatically.
- The second reading is compared only for rows that end up in review. Rows
  matched on all three fields are already confirmed by our books.
- The gap is final only when no row is pending review.
"""

import json
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import formatdate, getdate, now_datetime

from kashef_reconciliation.services import (
	books,
	ingest,
	match,
	normalize,
	permissions,
	plausibility,
	rowsync,
	settings,
)
from kashef_reconciliation.services.permissions import RECON, STATEMENT

DECIDED = ("Confirmed", "Rejected")
EXCLUDED = "Excluded"
FIELD_LABELS = {"invoice_no": "invoice_no", "doc_date": "doc_date", "amount": "amount"}


def _statement(name, user):
	return permissions.get_doc(STATEMENT, name, "read", user) if name else None


# Flags carried into matching. They send a pair to review; on an exact match
# only those outside match.INFO_ON_EXACT_MATCH do (failed checks and
# duplicate_from_reading).
MATCH_FLAGS = (
	"year_implausible",
	"balance_break",
	"amount_missing",
	"invoice_is_amount",
	"value_outside_column",
	"readers_disagree",
	"glyph_value_mismatch",
	"verify_disagree",
	*match.VALUE_CHECK_FLAGS,
	*plausibility.CHECKS,
)


def _line_dict(line):
	flags = [f for f in (line.check_flags or "").split(",") if f]
	d = {
		"ref": line.name,
		"line_no": line.line_no,
		"invoice_no": line.invoice_no or None,
		"invoice_no_raw": line.invoice_no_raw,
		"doc_date": getdate(line.doc_date) if line.doc_date else None,
		"amount": None if "amount_missing" in flags else Decimal(str(line.amount)).quantize(normalize.Q3),
		"struck": bool(line.struck),
		"check_flags": [f for f in flags if f in MATCH_FLAGS],
		"unit_label": line.unit_label,
	}
	if "invoice_is_amount" in d["check_flags"]:
		d["invoice_no"] = None
	elif "invoice_no" not in json.loads(line.original_values or "{}"):
		# Lines read before invoice_is_amount existed (KRC-2026-00028 holds
		# "١٩١.٤٠ف" as invoice no. 19140) get the same treatment at matching time;
		# the stored line changes only when the file is read again. A person's
		# correction of the invoice no. is never overridden.
		normalize.drop_amount_invoice(d)
	return d


def run_matching(user, name, rec=None):
	"""`rec` lets a reviewer action pass its in-memory document, so the decision
	and the re-run are saved together (one version in the activity log)."""
	pending_edit = rec is not None
	rec = rec or permissions.get_doc(RECON, name, "write", user)
	if rec.docstatus != 0:
		frappe.throw(_("This reconciliation is already completed"))
	s_st, o_st = _statement(rec.supplier_statement, user), _statement(rec.our_statement, user)
	if not (s_st and o_st and s_st.extraction_status == "Ready" and o_st.extraction_status == "Ready"):
		status = "Processing" if (s_st or o_st) else "Awaiting Files"
		rec.flags.kashef_changed = rec.status != status
		if rec.status != status:
			rec.status = status
			_save(rec)
		rec.flags.kashef_not_ready = True
		return rec

	cfg = settings.match_cfg()
	# The misread hints are for handwriting: an Excel statement's typed dates
	# and amounts are not misread (see match.hints).
	cfg["supplier_handwritten"] = s_st.source_type == "Image/PDF"
	period = (getdate(rec.period_from), getdate(rec.period_to)) if rec.period_from and rec.period_to else None
	rejected = json.loads(rec.rejected_pairs or "[]")
	exclusions = {e["ref"]: e for e in _exclusions(rec)}
	res = match.reconcile(
		[_line_dict(l) for l in s_st.lines],
		[_line_dict(l) for l in o_st.lines],
		cfg,
		rejected,
		period,
		excluded=exclusions,
	)

	second = json.loads(s_st.second_read_json or "{}").get("lines", {})
	# Values the zoomed check read differently (services/verify.py), for the reviewer.
	stored_checks = json.loads(s_st.get("verify_json") or "{}")
	zoomed = stored_checks.get("lines", {})
	# What the shape and closed checks suggest (ingest._value_checks), likewise.
	check_hints = stored_checks.get("checks", {})
	corrected = {l.name: set(json.loads(l.original_values or "{}")) for l in s_st.lines}
	mismatch_by_line = {}
	new_rows = []
	for it in res["items"]:
		s, o = it["s"] or {}, it["o"] or {}
		mismatch, second_values = [], None
		if it["needs_review"] and s:
			values = second.get(str(s["line_no"]))
			if values:
				mismatch = [
					f
					for f in normalize.FIELDS
					if f not in corrected.get(s["ref"], set()) and str(s.get(f)) != str(values.get(f))
				]
				# The values themselves, not just which fields differ: on poc the
				# second reader had 69 / 414.600 for a line the first read as
				# 79 / 416.6, and the row only said "invoice_no,amount".
				if normalize.plausible_same_line(s, values):
					second_values = {f: values.get(f) for f in normalize.FIELDS}
			mismatch_by_line[s["ref"]] = mismatch
		zoomed_values = None
		if s:
			zoomed_values = {
				f: v
				for f, v in (zoomed.get(str(s["line_no"])) or {}).items()
				if f not in corrected.get(s["ref"], set())
			} or None
		hints = None
		if s:
			hints = {
				f: v
				for f, v in (check_hints.get(str(s["line_no"])) or {}).items()
				if f not in corrected.get(s["ref"], set())
			} or None
		new_rows.append(
			{
				"key": (s.get("ref") or "", o.get("ref") or ""),
				"it": it,
				"mismatch": mismatch,
				"second": second_values,
				"zoomed": zoomed_values,
				"hints": hints,
				"exclusion": exclusions.get(s.get("ref") or o.get("ref"))
				if it["result"] == match.EXCLUDED
				else None,
			}
		)

	# Rows whose (supplier line, our line) pair is unchanged are updated in place;
	# only new pairs are added and vanished ones removed (see rowsync.plan_items).
	existing = {r.name: r for r in rec.items}
	plan, removed = rowsync.plan_items(
		[{"name": r.name, "key": (r.supplier_line_ref or "", r.our_line_ref or "")} for r in rec.items],
		new_rows,
	)
	item_types = {
		df.fieldname: df.fieldtype
		for df in frappe.get_meta("Kashef Reconciliation Item").fields
		if df.fieldtype not in frappe.model.no_value_fields
	}
	rows, changed = [], bool(removed)
	for name, row in plan:
		prev = existing.get(name)
		values = _item_values(
			row["it"], row["mismatch"], prev, row["second"], row["exclusion"], row["zoomed"], row.get("hints")
		)
		if prev:
			if rowsync.field_changes(prev.as_dict(), values, {f: item_types[f] for f in values}):
				prev.update(values)
				changed = True
			rows.append(prev)
		else:
			rows.append(values)
			changed = True
	if [r.name for r in rows if not isinstance(r, dict)] != [
		r.name for r in rec.items if r.name not in removed
	]:
		changed = True
	if changed:
		rec.set("items", rows)
		# Reused rows keep their old idx on set(); without renumbering, the stored
		# order never matched the new one and every re-run looked like a change.
		for idx, row in enumerate(rec.items, 1):
			row.idx = idx

	if permissions.can(STATEMENT, "write", user, doc=s_st):
		lines_changed = False
		for line in s_st.lines:
			value = ",".join(mismatch_by_line.get(line.name, []))
			if (line.second_read_mismatch_fields or "") != value:
				line.second_read_mismatch_fields = value
				lines_changed = True
		if lines_changed:
			s_st.flags.kashef_service = True
			s_st.save(ignore_permissions=True)

	counts = res["counts"]
	pending = sum(1 for it in rec.items if it.review_decision == "Pending")
	# Pairs on the invoice number (passes 1, 1b and 1c all record pass 1).
	same_number = sum(1 for it in res["items"] if it.get("pass") == 1 and it["result"] != match.EXCLUDED)
	warnings = _books_warnings(s_st, o_st, exclusions, same_number)
	header = {
		"supplier_total": float(res["supplier_total"]),
		"our_total": float(res["our_total"]),
		"gap": float(res["gap"]),
		"explained_by_pairs": float(res["paired_differences"]),
		"only_supplier_amount": float(res["only_supplier"]),
		"only_ours_amount": float(res["only_ours"]),
		"matched_count": counts.get(match.MATCHED, 0),
		"diff_count": counts.get(match.DIFF, 0),
		"suggested_count": counts.get(match.SUGGESTED, 0),
		"only_supplier_count": counts.get(match.ONLY_S, 0),
		"only_ours_count": counts.get(match.ONLY_O, 0),
		"excluded_count": counts.get(match.EXCLUDED, 0),
		"excluded_supplier_amount": float(res["excluded_supplier"]),
		"excluded_our_amount": float(res["excluded_ours"]),
		"pending_review_count": pending,
		"books_warnings": json.dumps(warnings) if warnings else None,
		# When the two files don't cover the same invoices or period the gap
		# can't be explained by them, so it is never "final", even with nothing
		# pending.
		"gap_is_final": 1 if pending == 0 and not any(w["code"] in books.UNEXPLAINABLE for w in warnings) else 0,
		"check_status": s_st.check_status or "None",
		"check_detail": _check_detail(s_st, o_st),
		"status": "Review" if pending else "Ready to Complete",
		"settings_snapshot": settings.snapshot(cfg),
		"currency": o_st.currency
		or s_st.currency
		or (frappe.get_cached_value("Company", rec.company, "default_currency") if rec.company else None),
	}
	for field in ("supplier", "company", "external_party_code"):
		if not rec.get(field):
			header[field] = s_st.get(field) or o_st.get(field)
	if not rec.party_label:
		header["party_label"] = s_st.party_label or o_st.party_label
	header_types = {f: rec.meta.get_field(f).fieldtype for f in header}
	if rowsync.field_changes(rec.as_dict(), header, header_types):
		changed = True
	rec.flags.kashef_changed = changed
	if not changed and not pending_edit and rec.last_run_on:
		# Nothing changed: no save, no new version in the activity log.
		return rec
	rec.update(header)
	rec.last_run_on = now_datetime()
	_save(rec)
	return rec


def _books_warnings(s_st, o_st, exclusions, same_number_pairs=None):
	"""books.warnings for this pair of statements (struck and excluded lines
	left out). Company codes of a spreadsheet read before they were stored on
	the line come from its file (ingest.company_codes_from_source)."""
	ours = [l for l in o_st.lines if not l.struck and l.name not in exclusions]
	codes = {}
	if o_st.source_type == "Spreadsheet" and ours and not any(l.company_code for l in ours):
		codes = ingest.company_codes_from_source(o_st)
	profile = books.profile(
		[
			{
				"invoice_no": l.invoice_no,
				"cleared": l.cleared,
				"company_code": l.company_code or codes.get(l.unit_label),
				"doc_date": l.doc_date,
				"posting_date": l.posting_date,
			}
			for l in ours
		]
	)
	theirs = books.profile(
		[
			{"invoice_no": l.invoice_no, "doc_date": l.doc_date}
			for l in s_st.lines
			if not l.struck and l.name not in exclusions
		]
	)
	return books.warnings(profile, theirs, same_number_pairs)


def _exclusions(rec):
	return json.loads(rec.excluded_lines or "[]")


def _item_values(it, mismatch, prev, second=None, exclusion=None, zoomed=None, hints=None):
	s, o = it["s"] or {}, it["o"] or {}
	same_inputs = bool(prev) and prev.input_fingerprint == it["fingerprint"]
	needs_review, decision = rowsync.review_state(
		it["needs_review"], prev.review_decision if prev else None, same_inputs
	)
	kept = same_inputs and decision in DECIDED
	if exclusion:
		decision_fields = {
			"needs_review": 0,
			"review_decision": EXCLUDED,
			"reviewed_by": exclusion.get("by"),
			"reviewed_on": exclusion.get("on"),
			"decision_detail": exclusion.get("detail"),
			"review_comment": exclusion.get("reason"),
		}
	else:
		decision_fields = {
			"needs_review": needs_review,
			"review_decision": decision,
			"reviewed_by": prev.reviewed_by if kept else None,
			"reviewed_on": prev.reviewed_on if kept else None,
			"decision_detail": prev.decision_detail if kept else None,
			"review_comment": prev.review_comment if kept else None,
		}
	return {
		"result": it["result"],
		"invoice_no": s.get("invoice_no") or o.get("invoice_no"),
		"s_invoice_no": s.get("invoice_no"),
		"s_date": s.get("doc_date"),
		"s_amount": float(s["amount"]) if s.get("amount") is not None else None,
		"o_invoice_no": o.get("invoice_no"),
		"o_date": o.get("doc_date"),
		"o_amount": float(o["amount"]) if o.get("amount") is not None else None,
		"amount_diff": float(s["amount"] - o["amount"])
		if s.get("amount") is not None and o.get("amount") is not None
		else None,
		"date_diff_days": (s["doc_date"] - o["doc_date"]).days
		if s.get("doc_date") and o.get("doc_date")
		else None,
		"diff_flags": ",".join(it["flags"]),
		"reason_code": ",".join(dict.fromkeys(it["reasons"])),
		"match_pass": it["pass"],
		**decision_fields,
		"second_read_mismatch": ",".join(mismatch),
		"second_read_values": json.dumps(second, default=str) if second else None,
		"verify_values": json.dumps(zoomed, default=str) if zoomed else None,
		"check_suggestions": json.dumps(hints, default=str, ensure_ascii=False) if hints else None,
		"unit_label": s.get("unit_label"),
		"supplier_line_ref": s.get("ref"),
		"our_line_ref": o.get("ref"),
		"input_fingerprint": it["fingerprint"],
	}


def _check_detail(s_st, o_st):
	lines = [
		_("Supplier statement: {0} — {1}").format(s_st.check_status or "None", s_st.check_detail or ""),
		_("Our books: {0} — {1}").format(o_st.check_status or "None", o_st.check_detail or ""),
	]
	v = json.loads(s_st.get("verify_json") or "{}")
	if v:
		# The extra time and calls of the zoomed check (services/verify.py).
		lines.append(
			_("Zoomed check ({0}, {1}): {2} cells, {3} agreed, {4} read differently, {5} unread; {6} s, {7} calls").format(
				v.get("mode"), v.get("model"), v.get("checked"), v.get("agreed"), v.get("disagreed"),
				v.get("unread"), v.get("seconds"), v.get("calls"),
			)
		)
	return "\n".join(lines)


def _save(rec):
	rec.flags.kashef_service = True
	rec.save(ignore_permissions=True)


def on_statement_ready(user, statement, background=False):
	"""After a statement finishes reading: re-run every draft reconciliation the
	user can write that uses it. From a background read (a photo), the result is
	also posted to the chat that started it; within a chat turn the agent reports
	it itself."""
	names = frappe.get_list(
		RECON,
		filters={"docstatus": 0},
		or_filters={"supplier_statement": statement, "our_statement": statement},
		pluck="name",
		user=user,
	)
	from kashef_reconciliation.services import chat_link

	# Post to the chat unless this runs inside a chat turn (the agent reports
	# there itself): a background read, or a person reading the file again in
	# Desk after approving its format or choosing its side.
	background = background or not getattr(frappe.local, "kashef_chat_turn", None)
	for name in names:
		if permissions.can(RECON, "write", user, doc=name):
			previous = frappe.db.get_value(RECON, name, "status")
			rec = run_matching(user, name)
			_publish(user, rec)
			if background:
				frappe.db.commit()
				chat_link.post_reconciliation_ready(user, name, previous)
	if background and not names:
		chat_link.post_statement_read(user, statement)


def _publish(user, rec):
	frappe.publish_realtime(
		ingest.REALTIME_EVENT,
		{"doctype": RECON, "name": rec.name, "stage": "matched", "status": rec.status},
		user=user,
		after_commit=True,
	)


# ---------------------------------------------------------------- Desk "Read Files"


def read_files(user, name):
	rec = permissions.get_doc(RECON, name, "write", user)
	if rec.docstatus != 0:
		frappe.throw(_("This reconciliation is already completed"))
	if not rec.company:
		frappe.throw(_("Choose the company first"), title=_("Company required"))
	out = {}
	for side, attach, link in (
		("Supplier Statement", "supplier_file", "supplier_statement"),
		("Our Books", "our_file", "our_statement"),
	):
		url = rec.get(attach)
		if not url:
			continue
		current = (
			frappe.db.get_value(STATEMENT, rec.get(link), ["source_file", "original_file_url"])
			if rec.get(link)
			else None
		)
		if current and url in current:
			continue
		info = ingest.ingest_file(
			user, url, side=side, supplier=rec.supplier, company=rec.company, party_label=rec.party_label
		)
		if not info.get("statement"):
			frappe.throw(_("Company {0} could not be used").format(rec.company))
		if info.get("side") not in (side, "unknown"):
			# A known layout keeps its side (side.resolve): never link our books as
			# the supplier's statement or the other way round.
			frappe.throw(
				_(
					"This file is {0} (its layout says so), not {1}. Attach it in the other file field."
				).format(_(info.get("side")), _(side)),
				title=_("Wrong file field"),
			)
		rec.set(link, info["statement"])
		out[side] = info
	_save(rec)
	run_matching(user, name)
	return out


# ---------------------------------------------------------------- reviewer actions


def _item(rec, item_name):
	for it in rec.items:
		if it.name == item_name:
			return it
	frappe.throw(_("Row not found"))


def _open_rec(user, name):
	rec = permissions.get_doc(RECON, name, "write", user)
	if rec.docstatus != 0:
		frappe.throw(_("This reconciliation is already completed"))
	return rec


def decide(user, name, item_name, decision, comment=None):
	if decision not in DECIDED:
		frappe.throw(_("Decision must be Confirmed or Rejected"))
	rec = _open_rec(user, name)
	it = _item(rec, item_name)
	if it.review_decision == "Not Required":
		frappe.throw(_("This row was matched exactly and needs no review"))
	if it.review_decision != "Pending":
		# A second click (the form looked frozen on poc) must not re-stamp it.
		frappe.throw(_("This row was already decided: {0}").format(_(it.review_decision)))
	if decision == "Rejected":
		if not (it.supplier_line_ref and it.our_line_ref):
			frappe.throw(_("Only a paired row can be rejected; confirm a one-sided row instead"))
		pairs = json.loads(rec.rejected_pairs or "[]")
		pairs.append([it.supplier_line_ref, it.our_line_ref])
		rec.rejected_pairs = json.dumps(pairs)
	else:
		it.review_decision = "Confirmed"
		it.needs_review = 0
		it.reviewed_by = user
		it.reviewed_on = now_datetime()
		it.decision_detail = confirm_detail(it, rec.currency)
		it.review_comment = (comment or "").strip() or None
	# A decided row keeps its decision on the re-run only if the stored row says
	# so; with the in-memory rec the change is saved once, with the re-run.
	return run_matching(user, name, rec=rec)


def _money(value, currency):
	# The currency's own precision (JOD = 3), as in the form and the chat summary.
	# fmt_money follows the site's number format (2 decimals on poc).
	from kashef_reconciliation.services import chat_text
	from kashef_reconciliation.services.summary import _precision

	return chat_text.money(value or 0, _precision(currency), currency)


def _line_text(invoice_no, date, amount, currency):
	return " · ".join([invoice_no or "—", formatdate(date) if date else "—", _money(amount, currency)])


def confirm_detail(it, currency):
	"""What a Confirm means for this row, in words, fixed at the time of the
	decision. On poc a reviewer confirmed rows with differences and could not
	tell afterwards what had been accepted."""
	s = _line_text(it.s_invoice_no, it.s_date, it.s_amount, currency) if it.supplier_line_ref else None
	o = _line_text(it.o_invoice_no, it.o_date, it.o_amount, currency) if it.our_line_ref else None
	if s and o:
		parts = [_("Confirmed as the same invoice. Supplier: {0}. Our books: {1}.").format(s, o)]
		if it.amount_diff:
			parts.append(
				_("The amount difference of {0} is accepted and stays in the gap.").format(
					_money(it.amount_diff, currency)
				)
			)
		if it.date_diff_days:
			parts.append(_("The date difference of {0} days is accepted.").format(abs(it.date_diff_days)))
		if it.s_invoice_no != it.o_invoice_no:
			parts.append(
				_("The invoice numbers differ: {0} and {1}. They are accepted as the same invoice.").format(
					it.s_invoice_no or "—", it.o_invoice_no or "—"
				)
			)
		return " ".join(parts)
	if s:
		return _(
			"Confirmed: {0} is on the supplier statement and not in our books. It stays in the gap as an open item."
		).format(s)
	return _(
		"Confirmed: {0} is in our books and not on the supplier statement. It stays in the gap as an open item."
	).format(o)


def exclude(user, name, item_name, sides=None, reason=None):
	"""Take a line out of the reconciliation (an opening balance, another
	period's invoice, a line that isn't an invoice). Recorded on this
	reconciliation, not on the statement, so the same statement stays whole
	elsewhere. Reversible with include()."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Give a reason for excluding this line"))
	rec = _open_rec(user, name)
	it = _item(rec, item_name)
	if it.review_decision == EXCLUDED:
		frappe.throw(_("This row is already excluded"))
	if isinstance(sides, str):
		sides = json.loads(sides) if sides.startswith("[") else [sides]
	available = {"supplier": it.supplier_line_ref, "ours": it.our_line_ref}
	sides = [x for x in (sides or available) if available.get(x)]
	if not sides:
		frappe.throw(_("Choose the side to exclude"))
	log = _exclusions(rec)
	on = str(now_datetime())
	for side in sides:
		if side == "supplier":
			text = _line_text(it.s_invoice_no, it.s_date, it.s_amount, rec.currency)
			detail = _("Excluded from the reconciliation: supplier statement line {0}.").format(text)
		else:
			text = _line_text(it.o_invoice_no, it.o_date, it.o_amount, rec.currency)
			detail = _("Excluded from the reconciliation: our books line {0}.").format(text)
		log.append(
			{"ref": available[side], "side": side, "by": user, "on": on, "reason": reason, "detail": detail}
		)
	rec.excluded_lines = json.dumps(log, ensure_ascii=False)
	return run_matching(user, name, rec=rec)


def include(user, name, item_name):
	rec = _open_rec(user, name)
	it = _item(rec, item_name)
	if it.review_decision != EXCLUDED:
		frappe.throw(_("This row is not excluded"))
	refs = {it.supplier_line_ref, it.our_line_ref} - {None, ""}
	rec.excluded_lines = json.dumps([e for e in _exclusions(rec) if e["ref"] not in refs], ensure_ascii=False)
	return run_matching(user, name, rec=rec)


def _line_of(rec, it, side, user):
	line_ref = it.supplier_line_ref if side == "supplier" else it.our_line_ref
	st_name = rec.supplier_statement if side == "supplier" else rec.our_statement
	if not line_ref or not st_name:
		frappe.throw(_("This row has no {0} line to correct").format(side))
	st = permissions.get_doc(STATEMENT, st_name, "write", user)
	line = next((l for l in st.lines if l.name == line_ref), None)
	if not line:
		frappe.throw(_("Row not found"))
	return st, line


def _apply_correction(st, line, new, user):
	"""A person's correction: the raw value stays, the first normalized value is
	kept in original_values, corrected_by/on are set, and the checks re-run."""
	original = json.loads(line.original_values or "{}")
	flags = [f for f in (line.check_flags or "").split(",") if f]
	for field, value in new.items():
		original.setdefault(
			field, str(line.get(field)) if not (field == "amount" and "amount_missing" in flags) else None
		)
		if field == "amount":
			line.amount = float(value)
			flags = [f for f in flags if f != "amount_missing"]
		elif field == "invoice_no":
			line.set(field, value)
			# A person wrote the number: the cell no longer holds the amount.
			flags = [f for f in flags if f != "invoice_is_amount"]
		else:
			line.set(field, value)
		# A person read this field: the doubts about it are settled.
		flags = [f for f in flags if f not in plausibility.FIELD_CHECKS.get(field, ())]
		if field == "doc_date":
			flags = [f for f in flags if f != "year_implausible"]
			if (
				st.side == "Supplier Statement"
				and st.source_type != "Spreadsheet"
				and normalize.year_implausible(
					value, getdate(st.creation), settings.get().year_window_days or 730
				)
			):
				flags.append("year_implausible")
	line.original_values = json.dumps(original)
	line.check_flags = ",".join(flags)
	line.corrected_by = user
	line.corrected_on = now_datetime()


def _save_statement(st):
	ingest.refresh_totals(st)
	st.flags.kashef_service = True
	st.save(ignore_permissions=True)


def correct(user, name, item_name, side="supplier", invoice_no=None, doc_date=None, amount=None):
	rec = _open_rec(user, name)
	st, line = _line_of(rec, _item(rec, item_name), side, user)
	new = {}
	if invoice_no not in (None, ""):
		new["invoice_no"] = normalize.parse_invoice(invoice_no)
	if doc_date not in (None, ""):
		new["doc_date"] = normalize.parse_date(doc_date)
		if not new["doc_date"]:
			frappe.throw(_("Not a valid date: {0}").format(doc_date))
	if amount not in (None, ""):
		new["amount"] = normalize.parse_amount(amount)
		if new["amount"] is None:
			frappe.throw(_("Not a valid amount: {0}").format(amount))
	if not new:
		frappe.throw(_("Nothing to correct"))
	_apply_correction(st, line, new, user)
	_save_statement(st)
	return run_matching(user, name)


def fix_year(user, name, item_names, year):
	"""Bulk correction for rows whose year failed the plausibility check: the
	person picks the year, each date keeps its day and month, every change is a
	recorded correction (raw kept), then one re-match."""
	try:
		year = int(year)
	except (TypeError, ValueError):
		frappe.throw(_("Pick a year"))
	today = getdate()
	if not (today.year - 5 <= year <= today.year):
		frappe.throw(_("The year must be between {0} and {1}").format(today.year - 5, today.year))
	if isinstance(item_names, str):
		item_names = json.loads(item_names)
	rec = _open_rec(user, name)
	st = (
		permissions.get_doc(STATEMENT, rec.supplier_statement, "write", user)
		if rec.supplier_statement
		else None
	)
	fixed, skipped = [], []
	for item_name in item_names:
		it = _item(rec, item_name)
		line = (
			next((l for l in st.lines if l.name == it.supplier_line_ref), None)
			if st and it.supplier_line_ref
			else None
		)
		if not line or not line.doc_date or "year_implausible" not in (line.check_flags or ""):
			skipped.append(it.invoice_no or it.name)
			continue
		_apply_correction(st, line, {"doc_date": normalize.with_year(getdate(line.doc_date), year)}, user)
		fixed.append(it.invoice_no or it.name)
	if fixed:
		_save_statement(st)
		run_matching(user, name)
	return {"fixed": fixed, "skipped": skipped}


def source_images(user, statement, line_name=None, page=None):
	"""Images of the page a line came from, for "View source page". The URLs go
	through api.source_image, which checks the statement's permission: the
	image Files are not attached to the statement (so they don't show up, and
	can't be deleted, in its attachments sidebar)."""
	st = permissions.get_doc(STATEMENT, statement, "read", user)
	if line_name:
		line = next((l for l in st.lines if l.name == line_name), None)
		if not line:
			frappe.throw(_("Row not found"))
		page = line.page
	return [
		{
			"label": f"{u.unit_label} · {u.part}",
			"url": f"/api/method/kashef_reconciliation.api.source_image?statement={st.name}&unit={u.name}",
		}
		for u in st.units
		if u.reader == "primary" and (page is None or u.page == int(page))
	]


def source_image_bytes(user, statement, unit):
	st = permissions.get_doc(STATEMENT, statement, "read", user)
	row = next((u for u in st.units if u.name == unit), None)
	if not row:
		permissions.deny()
	name = frappe.db.get_value("File", {"file_url": row.file_url, "is_folder": 0}, "name")
	if not name:
		permissions.deny()
	from kashef_chat.utils import file_reader

	return f"{st.name}-p{row.page}-{row.part}.jpg".replace(" ", ""), file_reader.read_file_bytes(
		frappe.get_doc("File", name)
	)


def line_crop_bytes(user, statement, line_name):
	"""(filename, jpeg) of a line's approximate crop (ingest._save_crops),
	after the statement's own read check; denied when there is none."""
	st = permissions.get_doc(STATEMENT, statement, "read", user)
	line = next((l for l in st.lines if l.name == line_name), None)
	if not line or not line.crop_url:
		permissions.deny()
	name = frappe.db.get_value("File", {"file_url": line.crop_url, "is_folder": 0}, "name")
	if not name:
		permissions.deny()
	from kashef_chat.utils import file_reader

	return f"{st.name}-line-{line.line_no}.jpg", file_reader.read_file_bytes(frappe.get_doc("File", name))
