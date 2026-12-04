"""Plausibility checks on lines read from an image or PDF. Pure: no frappe
import, so the tests and the reading evaluation run without a site.

A model misreads a handwritten digit with full confidence ("uncertain": false)
and a second model may misread it the same way. These checks need no second
reading: each one compares a line with its neighbours on the same page or with
the statement, the way a person scanning the page would notice that something
is off. A check only raises a doubt. It never changes a value, and a line
with a doubt goes to review (review.MATCH_FLAGS) unless our books match it
exactly, where it is shown as information (match.INFO_ON_EXACT_MATCH).

Each check is general (no supplier, layout or file knowledge) and is measured
on its own with tools_eval (see DESIGN_NOTES "Plausibility checks").

    amount_outlier          amount at least OUTLIER_RATIO times the statement's
                            median, or at most 1/OUTLIER_RATIO of it (a digit
                            added or dropped: 300 read as 3000)
    sequence_break          on a statement whose invoice numbers mostly increase
                            (across pages), a number outside its two neighbours
                            (129 read as 159 between 128 and 130)
    duplicate_from_reading  the same invoice no. twice in one reading; both lines
    date_order              on a page whose dates mostly run forward, a date
                            outside its two neighbours
    year_outlier            a year different from the year both neighbours share
                            (a 2025 row read as 2026 between 2025 rows)
    after_statement_date    a date later than the date written on the statement
    columns_swapped         the amount fits the invoice-number sequence where the
                            row's own invoice no. does not (116 / 480 read as
                            invoice 480, amount 116)
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from statistics import median

CHECKS = (
	"amount_outlier",
	"sequence_break",
	"duplicate_from_reading",
	"date_order",
	"year_outlier",
	"after_statement_date",
	"columns_swapped",
)

# The checks a person's correction of a field settles (review._apply_correction).
FIELD_CHECKS = {
	"invoice_no": ("sequence_break", "duplicate_from_reading", "columns_swapped"),
	"doc_date": ("date_order", "year_outlier", "after_statement_date"),
	"amount": ("amount_outlier", "columns_swapped"),
}

OUTLIER_RATIO = 5
# A page counts as sequential (numbers or dates) when at least this share of
# adjacent pairs moves forward.
SEQUENTIAL_SHARE = Decimal(2) / 3
MIN_ROWS = 4


def _num(invoice_no):
	text = str(invoice_no or "").strip()
	return int(text) if text.isdigit() and len(text) <= 9 else None


def _amount(line):
	try:
		value = line.get("amount")
		return Decimal(str(value)) if value is not None else None
	except (InvalidOperation, TypeError, ValueError):
		return None


def _as_date(value):
	if value is None or isinstance(value, date):
		return value
	try:
		return date.fromisoformat(str(value)[:10])
	except ValueError:
		return None


def _forward_share(values, strict):
	pairs = [(a, b) for a, b in zip(values, values[1:], strict=False) if a is not None and b is not None]
	if len(pairs) < MIN_ROWS - 1:
		return Decimal(0)
	forward = sum(1 for a, b in pairs if (a < b if strict else a <= b))
	return Decimal(forward) / len(pairs)


def _outside_neighbours(values, strict):
	"""Indexes i whose two nearest known neighbours are in order with each other
	while values[i] is not between them. The first and last known values are
	checked against the next (previous) two."""
	known = [i for i, v in enumerate(values) if v is not None]
	out = set()

	def inside(lo, v, hi):
		return lo < v < hi if strict else lo <= v <= hi

	def ordered(a, b):
		return a < b if strict else a <= b

	for k, i in enumerate(known):
		v = values[i]
		if 0 < k < len(known) - 1:
			lo, hi = values[known[k - 1]], values[known[k + 1]]
			if ordered(lo, hi) and not inside(lo, v, hi):
				out.add(i)
		elif k == 0 and len(known) >= 3:
			a, b = values[known[1]], values[known[2]]
			if ordered(a, b) and not ordered(v, a):
				out.add(i)
		elif k == len(known) - 1 and len(known) >= 3:
			a, b = values[known[-3]], values[known[-2]]
			if ordered(a, b) and not ordered(b, v):
				out.add(i)
	return out


def _by_page(lines):
	pages = {}
	for i, line in enumerate(lines):
		pages.setdefault(line.get("page") or 1, []).append(i)
	return pages.values()


def check(lines, statement_date=None, checks=CHECKS):
	"""{line index: [check names]} for the lines (in reading order, with page,
	invoice_no, doc_date and amount)."""
	flags = {}

	def add(i, name):
		if name in checks:
			flags.setdefault(i, [])
			if name not in flags[i]:
				flags[i].append(name)

	amounts = [a for a in (_amount(l) for l in lines) if a is not None and a > 0]
	if len(amounts) >= MIN_ROWS:
		mid = median(amounts)
		for i, line in enumerate(lines):
			a = _amount(line)
			if a is not None and a > 0 and (a >= mid * OUTLIER_RATIO or a * OUTLIER_RATIO <= mid):
				add(i, "amount_outlier")

	seen = {}
	for i, line in enumerate(lines):
		key = str(line.get("invoice_no") or "").strip()
		if key:
			seen.setdefault(key, []).append(i)
	for idx in seen.values():
		if len(idx) > 1:
			for i in idx:
				add(i, "duplicate_from_reading")

	# Invoice numbering usually runs on from one page to the next (115 at the
	# foot of a page, 116 at the top of the next), so the sequence is checked
	# over the whole statement in reading order; a page whose first rows are
	# misread then still has neighbours.
	order = sorted(range(len(lines)), key=lambda i: (lines[i].get("page") or 1, i))
	numbers = [_num(lines[i].get("invoice_no")) for i in order]
	if _forward_share(numbers, strict=True) >= SEQUENTIAL_SHARE:
		breaks = _outside_neighbours(numbers, strict=True)
		for k in breaks:
			add(order[k], "sequence_break")
		for k in _swapped(numbers, [_amount(lines[i]) for i in order], breaks):
			add(order[k], "columns_swapped")

	stated = _as_date(statement_date)
	for page in _by_page(lines):

		dates = [_as_date(lines[i].get("doc_date")) for i in page]
		if _forward_share(dates, strict=False) >= SEQUENTIAL_SHARE:
			for k in _outside_neighbours(dates, strict=False):
				add(page[k], "date_order")

		years = [d.year if d else None for d in dates]
		for k in _year_outliers(years):
			add(page[k], "year_outlier")

		if stated:
			for k, d in enumerate(dates):
				if d and d > stated:
					add(page[k], "after_statement_date")
	return flags


def _swapped(numbers, amounts, breaks):
	"""Rows whose whole-number amount lies between the nearest in-sequence
	invoice numbers before and after the row while their own number does not."""
	good = [k for k, n in enumerate(numbers) if n is not None and k not in breaks]
	out = set()
	for k, amount in enumerate(amounts):
		if amount is None or amount != amount.to_integral_value():
			continue
		before = [numbers[g] for g in good if g < k]
		after = [numbers[g] for g in good if g > k]
		if not before or not after:
			continue
		lo, hi, own = before[-1], after[0], numbers[k]
		if lo < amount < hi and not (own is not None and lo < own < hi):
			out.add(k)
	return out


def _year_outliers(years, run=1):
	"""A row whose year differs from both nearest neighbours when they agree. A
	page that changes year once (2025 rows, then 2026 rows) is not flagged.
	run=1: on the Phase 0 statement three consecutive rows really carry another
	year, so flagging islands of up to 3 rows doubted correct values (3 of 22)."""
	known = [i for i, y in enumerate(years) if y is not None]
	out = set()
	k = 0
	while k < len(known):
		j = k
		while j + 1 < len(known) and years[known[j + 1]] == years[known[k]]:
			j += 1
		length = j - k + 1
		if 0 < k and j < len(known) - 1 and length <= run:
			before, after = years[known[k - 1]], years[known[j + 1]]
			if before == after != years[known[k]]:
				out.update(known[k : j + 1])
		k = j + 1
	return out
