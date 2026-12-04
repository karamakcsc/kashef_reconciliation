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
    no_overlap              our books and the supplier's statement cover date
                            ranges that don't meet: the gap is not explainable
                            from these files (it isn't final either)

Warnings never change a line, a pair, a total or the review policy. They are
stored on the reconciliation (books_warnings) and shown in Desk and the chat
(chat_text.WARNINGS), in English and Arabic.
"""

import re
from datetime import date

WARNINGS = ("our_books_all_cleared", "mixed_company_codes", "no_overlap")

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


def profile(lines):
	"""{"lines", "open", "cleared", "company_codes", "date_from", "date_to"} for
	our books' lines (dicts with cleared, company_code, doc_date, posting_date).
	Struck or excluded lines should be left out by the caller."""
	dates = [_d(l.get("doc_date")) or _d(l.get("posting_date")) for l in lines]
	dates = [d for d in dates if d]
	cleared = sum(1 for l in lines if l.get("cleared"))
	raw = {
		re.sub(r"\.0+$", "", str(l.get("company_code")).strip())  # 1000.0 from a numeric cell
		for l in lines
		if str(l.get("company_code") or "").strip()
	}
	codes = sorted(c if SAFE_CODE.match(c) else "?" for c in raw)
	return {
		"lines": len(lines),
		"open": len(lines) - cleared,
		"cleared": cleared,
		"company_codes": codes,
		"date_from": min(dates).isoformat() if dates else None,
		"date_to": max(dates).isoformat() if dates else None,
	}


def period(lines):
	"""(first, last) date of the lines, or None."""
	dates = [d for d in (_d(l.get("doc_date")) for l in lines) if d]
	return (min(dates).isoformat(), max(dates).isoformat()) if dates else None


def warnings(ours, supplier_period):
	"""[{"code", ...values}] for our books' profile and the supplier statement's
	(first, last) date."""
	out = []
	if ours["lines"] and ours["open"] == 0:
		out.append({"code": "our_books_all_cleared", "lines": ours["lines"], "cleared": ours["cleared"]})
	if len(ours["company_codes"]) > 1:
		out.append({"code": "mixed_company_codes", "codes": ours["company_codes"]})
	if supplier_period and ours["date_from"] and ours["date_to"]:
		s_from, s_to = supplier_period
		if s_to < ours["date_from"] or ours["date_to"] < s_from:
			out.append(
				{
					"code": "no_overlap",
					"ours": [ours["date_from"], ours["date_to"]],
					"supplier": [s_from, s_to],
				}
			)
	return out
