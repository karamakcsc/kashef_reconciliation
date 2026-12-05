"""What our books' file can and can't explain, before any line is matched.
Pure: no frappe import (the tests run without a site).

A reconciliation compares the supplier's statement with OUR open items. Three
things about our file make the gap unexplainable whatever the matching does,
and a reviewer should see them first:

    our_books_all_cleared   every line in our books is cleared (settled): the
                            export holds paid items, not open ones, so nothing
                            in it can explain an open balance (KRC-2026-00029:
                            20 of 20 lines cleared)
    mixed_company_codes     our lines come from more than one company code:
                            another company's items are in the totals
    no_overlap              the two files overlap in dates and in invoice-number
                            range, yet almost no line pairs on the invoice
                            number (passes 1, 1b, 1c: fewer than NO_OVERLAP_SHARE
                            of the smaller side's lines), even if amount + date
                            suggestions exist. They hold different sets of
                            invoices: the gap is not explainable from these files
                            (KRC-2026-00029: 0 of 20, three suggestions only)
    periods_dont_overlap    our books and the supplier's statement cover date
                            ranges that don't meet: the files are for different
                            periods, and the gap is not explainable either

Warnings never change a line, a pair, a total or the review policy. They are
stored on the reconciliation (books_warnings) and shown in Desk and the chat
(chat_text.WARNINGS), in English and Arabic.
"""

import re
from datetime import date

WARNINGS = ("our_books_all_cleared", "mixed_company_codes", "no_overlap", "periods_dont_overlap")
# With either of these the gap can't be explained from the two files, so it is
# never final (review.py gap_is_final) and the summary says so.
UNEXPLAINABLE = frozenset({"no_overlap", "periods_dont_overlap"})

# no_overlap: same-number pairs below this share of the smaller side's lines.
NO_OVERLAP_SHARE = 0.10
# A side needs this many numbered lines for its invoice-number range to count.
MIN_NUMBERED = 3

# A company code is file content: only a value shaped like a code is ever
# shown (the chat agent sees computed values only). Anything else counts as
# a distinct code but is shown as "?".
SAFE_CODE = re.compile(r"^[A-Za-z0-9_-]{1,12}$")


def _d(value):
	if value is None or isinstance(value, date):
		return value
	try:
		return date.fromisoformat(str(value)[:10])
	except ValueError:
		return None


def _number(invoice_no):
	"""The invoice number's last run of digits as an int (INV-2025-0012 -> 12),
	or None. Only used for the range, never to pair lines."""
	runs = re.findall(r"\d+", str(invoice_no or ""))
	return int(runs[-1]) if runs and len(runs[-1]) <= 12 else None


def profile(lines):
	"""{"lines", "open", "cleared", "company_codes", "date_from", "date_to",
	"numbers"} for one side's lines (dicts with invoice_no, cleared,
	company_code, doc_date, posting_date). numbers: [lowest, highest] invoice
	number, or None. Struck or excluded lines should be left out by the caller."""
	dates = [_d(l.get("doc_date")) or _d(l.get("posting_date")) for l in lines]
	dates = [d for d in dates if d]
	cleared = sum(1 for l in lines if l.get("cleared"))
	raw = {
		re.sub(r"\.0+$", "", str(l.get("company_code")).strip())  # 1000.0 from a numeric cell
		for l in lines
		if str(l.get("company_code") or "").strip()
	}
	codes = sorted(c if SAFE_CODE.match(c) else "?" for c in raw)
	numbers = sorted(n for n in (_number(l.get("invoice_no")) for l in lines) if n is not None)
	return {
		"lines": len(lines),
		"open": len(lines) - cleared,
		"cleared": cleared,
		"company_codes": codes,
		"date_from": min(dates).isoformat() if dates else None,
		"date_to": max(dates).isoformat() if dates else None,
		"numbers": [numbers[0], numbers[-1]] if len(numbers) >= MIN_NUMBERED else None,
	}


def _meet(a, b):
	return a[0] <= b[1] and b[0] <= a[1]


def warnings(ours, theirs, same_number_pairs=None):
	"""[{"code", ...values}] for our books' profile and the supplier statement's
	profile (both from profile()). same_number_pairs: pairs the matching made on
	the invoice number (passes 1, 1b, 1c); None skips no_overlap."""
	out = []
	if ours["lines"] and ours["open"] == 0:
		out.append({"code": "our_books_all_cleared", "lines": ours["lines"], "cleared": ours["cleared"]})
	if len(ours["company_codes"]) > 1:
		out.append({"code": "mixed_company_codes", "codes": ours["company_codes"]})
	o_dates, s_dates = (ours["date_from"], ours["date_to"]), (theirs["date_from"], theirs["date_to"])
	if not (all(o_dates) and all(s_dates)):
		return out
	if not _meet(o_dates, s_dates):
		out.append({"code": "periods_dont_overlap", "ours": list(o_dates), "supplier": list(s_dates)})
		return out
	smaller = min(ours["lines"], theirs["lines"])
	if (
		same_number_pairs is not None
		and smaller
		and ours.get("numbers")
		and theirs.get("numbers")
		and _meet(ours["numbers"], theirs["numbers"])
		and same_number_pairs < NO_OVERLAP_SHARE * smaller
	):
		out.append(
			{
				"code": "no_overlap",
				"ours": list(o_dates),
				"supplier": list(s_dates),
				"same_number_pairs": same_number_pairs,
				"smaller": smaller,
				"ours_numbers": ours["numbers"],
				"supplier_numbers": theirs["numbers"],
			}
		)
	return out


# ---------------------------------------------------------------- one statement

STATEMENT_WARNINGS = (
	"side_may_be_wrong",
	"side_set_by_format",
	"our_books_all_cleared",
	"written_total_mismatch",
	"lines_with_doubts",
)


def statement_warnings(side, lines, check_status=None, side_reasons=()):
	"""[{"code", ...values}] about one statement, before any matching: computed
	values only (the agent and the chat see these, never the lines). lines:
	dicts with cleared, struck, check_flags, uncertain_fields. A file is never
	refused for these; the person decides (Change Side, a new export, Desk
	corrections)."""
	out = []
	if "given_side_contradicts_file" in (side_reasons or ()):
		out.append({"code": "side_may_be_wrong", "side": side})
	if "given_side_overridden_by_format" in (side_reasons or ()):
		out.append({"code": "side_set_by_format", "side": side})
	live = [l for l in lines if not l.get("struck")]
	if side == "Our Books" and live and all(l.get("cleared") for l in live):
		out.append({"code": "our_books_all_cleared", "lines": len(live), "cleared": len(live)})
	if check_status == "Mismatch":
		out.append({"code": "written_total_mismatch"})
	doubts = sum(1 for l in live if (l.get("check_flags") or "").strip() or (l.get("uncertain_fields") or "").strip())
	if doubts:
		out.append({"code": "lines_with_doubts", "count": doubts, "lines": len(live)})
	return out


def untold(statement_warnings, told_codes=(), shown_codes=()):
	"""The statement warnings a later chat message still has to tell: not told
	before (told_codes) and not already shown by the reconciliation itself
	(shown_codes, e.g. our_books_all_cleared is both)."""
	skip = set(told_codes) | set(shown_codes)
	return [w for w in statement_warnings or [] if w.get("code") not in skip]
