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

from kashef_reconciliation.services.normalize import with_year

DEFAULT_CFG = {
	"amount_tol": Decimal("0.005"),
	"date_tol_days": 0,
	"suggest_days": 45,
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
	out = []
	if (
		s.get("amount") is not None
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
	elif sd and od and sd != od:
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

	def allowed(i, j):
		return j not in used_o and (S[i].get("ref"), O[j].get("ref")) not in rejected

	def pair(i, j, pass_no, suggested_reason=None):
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
				# Phase 0 review policy: exact 3-field match and no failed check, else review.
				"needs_review": result != MATCHED or bool(s.get("check_flags")),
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

	# Pass 2: confusable/transposed key + amount within tolerance + date in window -> suggestion only.
	for i, s in enumerate(S):
		if i in used_s or s.get("amount") is None:
			continue
		cands = []
		for j, o in enumerate(O):
			if not allowed(i, j) or o.get("amount") is None:
				continue
			h = digit_variant(s.get("invoice_no"), o.get("invoice_no"), cfg["confusables"])
			if (
				h
				and abs(s["amount"] - o["amount"]) <= cfg["amount_tol"]
				and _window_days(s, o) <= cfg["suggest_days"]
			):
				cands.append((j, h))
		if len(cands) == 1:
			pair(i, cands[0][0], 2, suggested_reason=cands[0][1])

	# Pass 3: amount + date only, unique candidate both ways -> suggestion only.
	# Same date first, then the window: on poc two supplier rows of 50 (31/3 and
	# 15/4) and one of our rows of 50 (15/4) were ambiguous within 45 days, but
	# only one of them has the same day and month.
	def amount_fits(a, b):
		return (
			a.get("amount") is not None
			and b.get("amount") is not None
			and abs(a["amount"] - b["amount"]) <= cfg["amount_tol"]
		)

	for window in (0, cfg["suggest_days"]):
		for i, s in enumerate(S):
			if i in used_s or s.get("amount") is None:
				continue
			cands = [
				j
				for j, o in enumerate(O)
				if allowed(i, j) and amount_fits(s, o) and _window_days(s, o) <= window
			]
			if len(cands) != 1:
				continue
			j = cands[0]
			back = [
				k
				for k, s2 in enumerate(S)
				if k not in used_s and amount_fits(s2, O[j]) and _window_days(s2, O[j]) <= window
			]
			if back == [i]:
				pair(i, j, 3, suggested_reason="amount_and_date_only")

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
