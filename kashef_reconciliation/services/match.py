"""Deterministic matching, ported from the Phase 0 spike (passes 1-3, period
scope, hints). Pure: no frappe import. One-to-many (clearing groups) is Phase 3.

Review policy (Phase 0): only a supplier row that matches our books on invoice
no + date + amount, with no failed check, is auto-accepted. In 12 spike
readings no misread row ever landed there: the SAP side acts as an independent
second reader for those rows. Every other row goes to review, and the gap is
not final while any row is pending.

`unexplained` is reported but it is NOT a check: gap = paired differences +
only-supplier - only-ours is an identity, so it is 0 for any reading, however
wrong. Only a written total or a running balance is an independent check.
"""

import hashlib
import json
from decimal import Decimal

from kashef_reconciliation.services import plausibility
from kashef_reconciliation.services.normalize import with_year

# Doubts about how a line was READ. A pair that matches our books exactly on
# invoice no. + date + amount is an independent confirmation of the reading,
# so on such a pair these are shown to the reviewer but don't force review:
# the second reader disagreeing, a value outside its column, and every
# plausibility doubt except duplicate_from_reading (the same invoice no. read
# twice means one of the two lines is really another invoice). Failed checks
# (year_implausible, amount_missing, balance_break, invoice_is_amount) still
# force review. The glyphs disagreeing with the value and the zoomed check
# disagreeing (2026-12-05) are reading doubts of the same kind as the second
# reader disagreeing: the acceptance policy is unchanged. So are the shape and
# closed checks' doubts (a count of dots or loops that differs from the value
# read).
VALUE_CHECK_FLAGS = ("zero_count_mismatch", "loop_dot_mismatch", "closed_check_disagree")
INFO_ON_EXACT_MATCH = frozenset(
	{
		*plausibility.CHECKS,
		"readers_disagree",
		"value_outside_column",
		"glyph_value_mismatch",
		"verify_disagree",
		*VALUE_CHECK_FLAGS,
	}
	- {"duplicate_from_reading"}
)

DEFAULT_CFG = {
	"amount_tol": Decimal("0.005"),
	"date_tol_days": 0,
	"suggest_days": 45,
	# Pass 3's window when both rows carry a different, unrelated numeric invoice
	# no. (KRC-2026-00028: 265 on 30/8 paired with 186 on 26/7, 35 days apart, on
	# the amount alone). See _amount_only_window.
	"amount_only_window_days": 7,
	# The misread hints (digit_confusion / transposition on a date or an amount,
	# amount_separator_shift, date_day_month_swap) describe handwriting misreads.
	# run_matching sets this from the supplier statement's source; the default is
	# True so a caller that says nothing keeps every hint.
	"supplier_handwritten": True,
	"confusables": [{"2", "3"}, {"7", "8"}, {"0", "5"}, {"6", "2"}, {"1", "9"}, {"6", "9"}, {"4", "3"}],
	"limit_to_our_period": True,
}

MATCHED = "Matched"
DIFF = "Matched with Differences"
SUGGESTED = "Suggested Match"
ONLY_S = "Only on Supplier Statement"
ONLY_O = "Only in Our Books"
EXCLUDED = "Excluded"


def parse_confusables(text):
	"""'23,78,05' -> [{'2','3'}, {'7','8'}, {'0','5'}]"""
	pairs = []
	for token in (text or "").split(","):
		token = token.strip()
		if len(token) == 2 and token.isdigit() and token[0] != token[1]:
			pairs.append({token[0], token[1]})
	return pairs or DEFAULT_CFG["confusables"]


def _days(a, b):
	return abs((a["doc_date"] - b["doc_date"]).days) if a.get("doc_date") and b.get("doc_date") else 9999


def _window_days(s, o):
	"""Distance used to LOOK for candidates (passes 2-3). When the supplier
	row's year failed the plausibility check, the year is the misread part
	(٢٠٢٦ read as 2023 on poc), so only day and month are compared. Flags on
	the resulting pair still use the real dates."""
	if not (s.get("doc_date") and o.get("doc_date")):
		return 9999
	if "year_implausible" in (s.get("check_flags") or []):
		return abs((with_year(s["doc_date"], o["doc_date"].year) - o["doc_date"]).days)
	return _days(s, o)


def _related_numbers(a, b, confusables):
	"""One number is the other with a digit misread, two digits swapped, or a
	prefix/suffix added (285 and our 900285 on KRC-2026-00028). The shorter
	number needs two digits: a lone "1" would be a prefix of half the ledger."""
	if digit_variant(a, b, confusables):
		return True
	short, long = sorted((a, b), key=len)
	return len(short) >= 2 and (long.startswith(short) or long.endswith(short))


def _amount_only_window(s, o, cfg):
	"""Pass 3's window for a pair. Two different numeric invoice numbers with no
	relation between them are evidence AGAINST the pair, so the amount alone may
	only bridge amount_only_window_days (KRC-2026-00028: 265 on 30/8 and 186 on
	26/7, both 191.40, 35 days apart, were suggested). When either side has no
	usable number (empty, or the amount written as the number), nothing argues
	against the pair and the suggestion window applies."""
	a, b = s.get("invoice_no") or "", o.get("invoice_no") or ""
	if a.isdigit() and b.isdigit() and a != b and not _related_numbers(a, b, cfg["confusables"]):
		return min(cfg["amount_only_window_days"], cfg["suggest_days"])
	return cfg["suggest_days"]


def digit_variant(a, b, confusables):
	"""'digit_confusion' (one confusable digit), 'transposition' (two adjacent
	digits swapped) or None."""
	if not a or not b or a == b or len(a) != len(b):
		return None
	diff = [i for i in range(len(a)) if a[i] != b[i]]
	if len(diff) == 1 and {a[diff[0]], b[diff[0]]} in confusables:
		return "digit_confusion"
	if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
		return "transposition"
	return None


def _amount_str(x):
	return f"{x:.2f}".replace(".", "")


def hints(s, o, cfg):
	"""Why two paired rows differ. The misread hints are for handwriting only: on
	KRC-2026-00028 (Excel against SAP) invoice 1, dated 4/2 by the supplier and
	3/2 by us, said "digit_confusion", which means nothing for typed dates."""
	out = []
	handwritten = cfg.get("supplier_handwritten", True)
	if (
		handwritten
		and s.get("amount") is not None
		and o.get("amount") is not None
		and abs(s["amount"] - o["amount"]) > cfg["amount_tol"]
	):
		h = digit_variant(_amount_str(s["amount"]), _amount_str(o["amount"]), cfg["confusables"])
		if h:
			out.append(h)
		elif _amount_str(s["amount"]).rstrip("0") == _amount_str(o["amount"]).rstrip("0"):
			# Same digits, decimal separator elsewhere: "297,50" read as "2975,0" (Phase 0).
			out.append("amount_separator_shift")
	sd, od = s.get("doc_date"), o.get("doc_date")
	if sd and od and sd != od and (sd.day, sd.month) == (od.day, od.month):
		# Phase 1 on poc: a re-encoded copy of the same photo had ٢٠٢٦ read as 2023
		# on 16 rows. Day and month agree, so the reviewer sees it's the year only.
		out.append("year_only")
	elif handwritten and sd and od and sd != od:
		h = digit_variant(
			f"{sd.day:02d}{sd.month:02d}{sd.year}", f"{od.day:02d}{od.month:02d}{od.year}", cfg["confusables"]
		)
		if h:
			out.append(h)
		elif sd.day == od.month and sd.month == od.day and sd.year == od.year:
			out.append("date_day_month_swap")
	return out


def fingerprint(s, o):
	"""Inputs that decided an item. A reviewer's decision survives a re-run only
	while this is unchanged."""
	key = [
		[
			(l or {}).get("ref"),
			(l or {}).get("invoice_no"),
			str((l or {}).get("doc_date")),
			str((l or {}).get("amount")),
		]
		for l in (s, o)
	]
	return hashlib.sha1(json.dumps(key).encode()).hexdigest()[:16]


def reconcile(S, O, cfg=None, rejected_pairs=(), period=None, excluded=()):
	"""S, O: lists of line dicts with ref, invoice_no, doc_date, amount, and
	optionally struck, check_flags (list), row_type.
	rejected_pairs: iterable of (s_ref, o_ref) a reviewer said are NOT the same line.
	period: (from, to) to scope supplier-only lines; None = derive from O.
	excluded: line refs a reviewer excluded (an opening balance, another
	period's invoice...). They take no part in matching or in the totals, and
	come back as EXCLUDED items so the decision stays visible and reversible."""
	cfg = {**DEFAULT_CFG, **(cfg or {})}
	rejected = {tuple(p) for p in rejected_pairs}
	excluded = set(excluded or ())
	S = [l for l in S if not l.get("struck")]
	O = list(O)
	items, used_s, used_o = [], set(), set()
	excluded_items = [
		{
			"result": EXCLUDED,
			"flags": [],
			"reasons": [],
			"pass": None,
			"s": l,
			"o": None,
			"needs_review": False,
		}
		for l in S
		if l.get("ref") in excluded
	] + [
		{
			"result": EXCLUDED,
			"flags": [],
			"reasons": [],
			"pass": None,
			"s": None,
			"o": l,
			"needs_review": False,
		}
		for l in O
		if l.get("ref") in excluded
	]
	S = [l for l in S if l.get("ref") not in excluded]
	O = [l for l in O if l.get("ref") not in excluded]

	def dup_keys(lines):
		seen, dups = set(), set()
		for l in lines:
			if l.get("invoice_no") in seen:
				dups.add(l["invoice_no"])
			seen.add(l.get("invoice_no"))
		return dups

	dup_s, dup_o = dup_keys(S), dup_keys(O)

	def amount_fits(a, b):
		return (
			a.get("amount") is not None
			and b.get("amount") is not None
			and abs(a["amount"] - b["amount"]) <= cfg["amount_tol"]
		)

	def allowed(i, j):
		return j not in used_o and (S[i].get("ref"), O[j].get("ref")) not in rejected

	def pair(i, j, pass_no, suggested_reason=None, force_review=False):
		s, o = S[i], O[j]
		flags = []
		if (
			s.get("amount") is None
			or o.get("amount") is None
			or abs(s["amount"] - o["amount"]) > cfg["amount_tol"]
		):
			flags.append("amount")
		if _days(s, o) > cfg["date_tol_days"]:
			flags.append("date")
		reasons = hints(s, o, cfg)
		if suggested_reason:
			reasons.insert(0, suggested_reason)
		if suggested_reason:
			result = SUGGESTED
		else:
			result = MATCHED if not flags else DIFF
		if s.get("invoice_no") in dup_s and result != MATCHED:
			# On an exact three-field match the repeat is the OTHER row's problem.
			reasons.append("duplicate")
		reasons += list(s.get("check_flags") or [])
		items.append(
			{
				"result": result,
				"flags": flags,
				"reasons": reasons,
				"pass": pass_no,
				"s": s,
				"o": o,
				# Phase 0 review policy: exact 3-field match and no failed check, else
				# review (reading doubts don't count on an exact match:
				# INFO_ON_EXACT_MATCH). force_review: a pairing by a later pass is
				# reviewed even if its values happen to agree within tolerance.
				"needs_review": result != MATCHED
				or force_review
				or any(f not in INFO_ON_EXACT_MATCH for f in s.get("check_flags") or []),
			}
		)
		used_s.add(i)
		used_o.add(j)

	# Pass 1: exact normalized key, unique on both sides.
	for i, s in enumerate(S):
		if not s.get("invoice_no") or s["invoice_no"] in dup_s:
			continue
		cands = [
			j
			for j, o in enumerate(O)
			if allowed(i, j) and o.get("invoice_no") == s["invoice_no"] and o["invoice_no"] not in dup_o
		]
		if len(cands) == 1:
			pair(i, cands[0], 1)

	# Pass 1b: an invoice no. repeated on either side still pairs when exactly
	# one row on each side agrees on invoice no + date + amount. On poc a misread
	# (69 read as 79) repeated "79", and the real 79, identical to our books on
	# all three fields, fell to a pass-3 suggestion.
	def same_key_exact(a, b):
		return (
			a.get("invoice_no") == b.get("invoice_no")
			and a.get("amount") is not None
			and b.get("amount") is not None
			and abs(a["amount"] - b["amount"]) <= cfg["amount_tol"]
			and _days(a, b) <= cfg["date_tol_days"]
		)

	for i, s in enumerate(S):
		if i in used_s or not s.get("invoice_no"):
			continue
		if s["invoice_no"] not in dup_s and not any(o.get("invoice_no") == s["invoice_no"] for o in O):
			continue
		cands = [j for j, o in enumerate(O) if allowed(i, j) and same_key_exact(s, o)]
		if len(cands) != 1:
			continue
		back = [k for k, s2 in enumerate(S) if k not in used_s and same_key_exact(s2, O[cands[0]])]
		if back == [i]:
			pair(i, cands[0], 1)

	# Pass 1c: same invoice no. and amount, date within the suggestion window,
	# unique both ways among the rows still free. KRC-2026-00028: the supplier
	# repeats 4, 5, 6 and 15 (e.g. 5 · 60.00 on 13/5 and 5 · 247.50 on 21/7), so
	# pass 1 skipped them, and their true pairs, 1-5 days apart, fell to pass 3
	# as "amount and date only" although the number agreed too. A dated
	# difference is a difference: DIFF with the date flag, always reviewed.
	def same_key_amount(a, b):
		return (
			a.get("invoice_no")
			and a.get("invoice_no") == b.get("invoice_no")
			and amount_fits(a, b)
			and _window_days(a, b) <= cfg["suggest_days"]
		)

	for i, s in enumerate(S):
		if i in used_s or not s.get("invoice_no"):
			continue
		cands = [j for j, o in enumerate(O) if allowed(i, j) and same_key_amount(s, o)]
		if len(cands) != 1:
			continue
		back = [k for k, s2 in enumerate(S) if k not in used_s and same_key_amount(s2, O[cands[0]])]
		if back == [i]:
			pair(i, cands[0], 1, force_review=True)

	def amount_and_date(max_window, reason):
		"""Pair on amount + date alone, a unique candidate both ways -> suggestion.
		max_window(s, o): the largest date distance allowed for that pair."""
		for i, s in enumerate(S):
			if i in used_s or s.get("amount") is None:
				continue
			cands = [
				j
				for j, o in enumerate(O)
				if allowed(i, j) and amount_fits(s, o) and _window_days(s, o) <= max_window(s, o)
			]
			if len(cands) != 1:
				continue
			j = cands[0]
			back = [
				k
				for k, s2 in enumerate(S)
				if k not in used_s
				and amount_fits(s2, O[j])
				and _window_days(s2, O[j]) <= max_window(s2, O[j])
			]
			if back == [i]:
				pair(i, j, 3, suggested_reason=reason)

	# Same amount AND same date, before any approximate pass. KRC-2026-00028:
	# "٦٥ف" (25/5) was paired with EIN00056 (24/4) by pass 2 as 65<->56, and then
	# "١٩١.٤٠ف" (24/4) with EIN00057 (25/5): crossed, when each had a row of the
	# same amount on its own date. (This is pass 3's window 0, moved up; on poc it
	# already split two supplier rows of 50.)
	amount_and_date(lambda s, o: 0, "same_amount_and_date")

	# Pass 2: confusable/transposed key + amount within tolerance + date in window
	# -> suggestion only. Several candidates are ranked by date distance instead
	# of all being refused, and the pair is refused when another free supplier
	# row with the same amount is closer in date to our row (the both-ways check
	# of pass 3; the crossed pair above is what it prevents).
	for i, s in enumerate(S):
		if i in used_s or s.get("amount") is None:
			continue
		cands = []
		for j, o in enumerate(O):
			if not allowed(i, j) or o.get("amount") is None:
				continue
			h = digit_variant(s.get("invoice_no"), o.get("invoice_no"), cfg["confusables"])
			if h and amount_fits(s, o) and _window_days(s, o) <= cfg["suggest_days"]:
				cands.append((_window_days(s, o), j, h))
		if not cands:
			continue
		cands.sort()
		if len(cands) > 1 and cands[0][0] == cands[1][0]:
			continue  # two candidates equally close: nothing to choose by
		distance, j, h = cands[0]
		if any(
			k != i and k not in used_s and amount_fits(s2, O[j]) and _window_days(s2, O[j]) < distance
			for k, s2 in enumerate(S)
		):
			continue
		pair(i, j, 2, suggested_reason=h)

	# Pass 3: amount + date within a window, unique candidate both ways ->
	# suggestion only. Same date first, then the window: on poc two supplier rows
	# of 50 (31/3 and 15/4) and one of our rows of 50 (15/4) were ambiguous within
	# 45 days, but only one of them has the same day and month.
	amount_and_date(lambda s, o: 0, "amount_and_date_only")
	amount_and_date(lambda s, o: _amount_only_window(s, o, cfg), "amount_and_date_only")

	if period is None and cfg.get("limit_to_our_period"):
		dates = [o["doc_date"] for o in O if o.get("doc_date")]
		period = (min(dates), max(dates)) if dates else None
	for i, s in enumerate(S):
		if i in used_s:
			continue
		reasons = []
		if period and s.get("doc_date") and not (period[0] <= s["doc_date"] <= period[1]):
			reasons.append("outside_period")
		if s.get("invoice_no") in dup_s:
			reasons.append("duplicate")
		reasons += list(s.get("check_flags") or [])
		items.append(
			{
				"result": ONLY_S,
				"flags": [],
				"reasons": reasons,
				"pass": None,
				"s": s,
				"o": None,
				"needs_review": True,
			}
		)
	for j, o in enumerate(O):
		if j not in used_o:
			items.append(
				{
					"result": ONLY_O,
					"flags": [],
					"reasons": ["duplicate"] if o.get("invoice_no") in dup_o else [],
					"pass": None,
					"s": None,
					"o": o,
					"needs_review": True,
				}
			)

	items += excluded_items
	for it in items:
		it["fingerprint"] = fingerprint(it["s"], it["o"])

	def amt(line):
		return (line or {}).get("amount") or Decimal(0)

	s_total = sum((amt(l) for l in S), Decimal(0))
	o_total = sum((amt(l) for l in O), Decimal(0))
	excluded_s = sum((amt(it["s"]) for it in excluded_items if it["s"]), Decimal(0))
	excluded_o = sum((amt(it["o"]) for it in excluded_items if it["o"]), Decimal(0))
	paired = sum((amt(it["s"]) - amt(it["o"]) for it in items if it["s"] and it["o"]), Decimal(0))
	only_s = sum((amt(it["s"]) for it in items if it["result"] == ONLY_S), Decimal(0))
	only_o = sum((amt(it["o"]) for it in items if it["result"] == ONLY_O), Decimal(0))
	counts = {}
	for it in items:
		counts[it["result"]] = counts.get(it["result"], 0) + 1
	return {
		"items": items,
		"period": period,
		"counts": counts,
		"supplier_total": s_total,
		"our_total": o_total,
		"gap": s_total - o_total,
		"paired_differences": paired,
		"only_supplier": only_s,
		"only_ours": only_o,
		"excluded_supplier": excluded_s,
		"excluded_ours": excluded_o,
		"unexplained": (s_total - o_total) - (paired + only_s - only_o),
		"review_rows": sum(1 for it in items if it["needs_review"]),
	}
