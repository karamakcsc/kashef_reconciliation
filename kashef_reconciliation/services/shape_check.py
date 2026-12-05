"""Shape check of handwritten amounts and dates (setting shape_check, Off by
default). Deterministic, no model.

Two misreads keep coming back in handwritten Arabic-Indic digits:
- the trailing zeros of an amount: a zero is written as a dot, and a dot at the
  END of a number has no digit on its right to hold it in place (140 read 1400,
  1500 read 150). Zeros between digits (104, 109) are read right.
- a round five (a small loop) read as a zero (a dot), or the other way: a day
  15 read as 10. On one photo every reading made that one, the zoomed check
  included (2026-12-05).

So for each line the amount and date cells are cut from the page, the table
rules are removed, and the marks are counted: dots (filled, small, low) and
loops (a mark with a hole). A count that differs from the value read gives a
doubt (zero_count_mismatch, loop_dot_mismatch) and a suggestion for the
reviewer. The value read is never changed, and our books play no part.

Every threshold is relative to the height of the digits in the cell (or on the
page), never a pixel count from a sample. When the table can't be found, the
rows can't be matched to the lines read, or the marks don't add up to the digits
read, the cell is skipped and says why (shape_check_skipped,
shape_check_low_confidence: information, not doubts).

Pure: numpy and opencv (cv2) when installed; without cv2 nothing is checked
and the reason is recorded.
"""


try:
	import numpy as np
except Exception:  # pragma: no cover - depends on the environment
	np = None
try:
	import cv2
except Exception:  # pragma: no cover - depends on the environment
	cv2 = None

FIELDS = ("doc_date", "amount")
# Marks, relative to the height of the digits in the cell (H).
DOT_MIN, DOT_MAX = 0.15, 0.5  # a dot's (a written zero's) larger side
DOT_ASPECT = 4.0  # a dot (or a zero's short tick) is at most this many times longer than wide
BIG = 0.6  # marks at least this share of the tallest set the digit height H (median) and the baseline
HAIR = 0.5  # a mark thinner than this x the pen's stroke width is not handwriting
DOT_INK = 0.16  # a dot's ink (square root of its area) is at least this x H
DOT_PEN = 0.7  # a dot's smaller side is at least this x the pen's stroke width
DOTS_ALIKE = 2.0  # the zeros of one number are written alike: dots differing more (sqrt of ink) say nothing
PART_OVERLAP = 0.5  # a small mark this much within a digit's width is part of it
FULL = 0.6  # a mark whose larger side is at least this x H is a full-size digit, not a zero's dot
CLEAR_DOT = 0.3  # a dot no larger than this x H is clearly a zero, not a small five
SEP_TALL = 1.1  # a date separator is at least this many times taller than the day's digits
ROUND = 0.6  # a full-size mark at least this wide for its height is round (a five, not a one)
DOT_LOW = 0.25  # a dot's centre is below this share of the digits' band (from the top line)
COMMA_BELOW = 0.2  # a mark reaching this x H below the baseline is a comma
COMMA_MAX = 0.8  # ... and is no taller than this x H
DUST = 0.08  # smaller marks are ignored
LOOP_HOLE = 0.10  # a loop's hole is at least this share of its box
LOOP_MIN = 0.25  # a loop is at least this share of H tall (smaller: a dot with a speck)
DIGIT_MIN = 0.45  # a mark at least this share of H tall is a digit-sized symbol
GROUP_GAP = 1.6  # a gap wider than this x H separates the number from words beside it
# Table rules and rows, relative to the page's digit height (g).
VRULE_MIN = 3.0  # a vertical rule segment is at least this x g long
RULE_KEEP = 0.25  # a rule's total length is at least this share of the longest rule's
RULE_REACH = 0.25  # ink this x g either side of a fitted rule is looked at
RULE_THICK = 0.2  # a run across the rule no longer than this x g is the rule's own ink
HRULE_LEN = 4.0  # a solid horizontal rule is at least this x g long
DOTTED_LEN = 8.0  # a dotted one, once its gaps are bridged, at least this x g
DOTTED_DOT = 0.3  # a dotted rule's dots are at most this x g
DOTTED_SPREAD = 2.0  # ... and at most this many times their median size on the line
DOTTED_COVER = 0.7  # a line with ink on less than this share of its length is dotted
DOTTED_REACH = 0.5  # marks this x g either side of a fitted dotted rule are looked at
DOT_BRIDGE = 0.5  # gaps up to this x g are bridged to find dotted rules
ROW_SEED = 0.6  # a line is started only by a mark at least this x g tall
ROW_MERGE = 0.5  # lines closer than this x the line pitch are one line
ROW_OVERLAP = 0.5  # digit-sized marks overlapping in height by this share of the shorter are on one line
MARGIN = 0.25  # a cell's padding, x g
HEADER_MIN = 0.8  # the rule under the titles is at least this x g below the table's top
MIN_MARKS = 8  # fewer mid-sized marks on a page: too little ink to measure
RULE_THIN = 0.12  # a mark thinner than this x g (and longer) is a piece of a rule
RULE_FLAT_LEN, RULE_FLAT_RATIO = 1.2, 6  # a mark this x g wide and this many times wider than tall too


def available():
	"""numpy and opencv are installed (pyproject); without them nothing is
	checked and the reason is recorded."""
	return cv2 is not None and np is not None


# ---------------------------------------------------------------- page level


def binarize(gray):
	"""Ink mask (uint8 0/255): an adaptive threshold, so a photo's dark
	background and uneven light aren't taken for ink."""
	block = max(15, (gray.shape[1] // 30) | 1)
	return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, block, 12)


def digit_height(mask):
	"""Typical height of a written mark on the page (px): the median height of
	the mid-sized ink components. None with too little ink."""
	h, w = mask.shape
	_n, _labels, stats, _c = cv2.connectedComponentsWithStats(mask, 8)
	hs, ws = stats[1:, 3], stats[1:, 2]
	mid = hs[(hs > 0.006 * h) & (hs < 0.05 * h) & (ws < 0.05 * w)]
	return float(np.median(mid)) if mid.size >= MIN_MARKS else None


def _lines(mask, g, min_len, group_tol, keep=None):
	"""[(a, b, lo, hi, length)]: straight lines in a mask whose rules run down
	the page, as x = a*y + b over rows lo..hi. A rule may lean and break: its
	segments are found with a Hough transform and joined by their position."""
	found = cv2.HoughLinesP(mask, 1, np.pi / 360, threshold=max(10, int(min_len / 2)), minLineLength=max(10, int(min_len)),
	                        maxLineGap=max(3, int(1.5 * g)))  # fmt: skip
	segs = [s for s in (found.reshape(-1, 4).tolist() if found is not None else []) if abs(s[2] - s[0]) < 0.1 * abs(s[3] - s[1])]
	if not segs:
		return []
	mid = mask.shape[0] / 2

	def x_at(s, y):
		return s[0] + (s[2] - s[0]) * (y - s[1]) / ((s[3] - s[1]) or 1)

	segs.sort(key=lambda s: x_at(s, mid))
	groups = []
	for s in segs:
		if groups and abs(x_at(s, mid) - x_at(groups[-1][-1], mid)) < group_tol:
			groups[-1].append(s)
		else:
			groups.append([s])
	out = []
	for grp in groups:
		ys = np.array([y for s in grp for y in (s[1], s[3])], float)
		xs = np.array([x for s in grp for x in (s[0], s[2])], float)
		a, b = np.polyfit(ys, xs, 1) if np.ptp(ys) > 0 else (0.0, float(xs.mean()))
		out.append((float(a), float(b), int(ys.min()), int(ys.max()), sum(abs(s[3] - s[1]) for s in grp)))
	longest = max(r[4] for r in out)
	keep = RULE_KEEP if keep is None else keep
	return [r for r in out if r[4] >= keep * longest]


def vertical_rules(mask, g):
	"""[(a, b, top, bottom)]: the table's column rules as x = a*y + b, left to
	right."""
	fat = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)))
	vert = cv2.morphologyEx(fat, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(5, int(2 * g)))))
	width = mask.shape[1]
	found = [r[:4] for r in _lines(vert, g, VRULE_MIN * g, g)]
	# A line along the page's edge is the scan's border, not the table's.
	return [r for r in found if g <= r[0] * (r[2] + r[3]) / 2 + r[1] <= width - g]


def horizontal_rules(mask, g):
	"""([solid], [dotted]): the row rules as (a, b, left, right), y = a*x + b.
	Dotted ones are found once their gaps are bridged, and must be much longer
	than a written number, so a number's own baseline is never taken for one."""
	t = np.ascontiguousarray(mask.T)
	fat = cv2.dilate(t, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)))
	solid = cv2.morphologyEx(fat, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(5, int(2 * g)))))
	solid_lines = [r[:4] for r in _lines(solid, g, HRULE_LEN * g, 0.5 * g)]
	bridged = cv2.morphologyEx(t, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, int(DOT_BRIDGE * g)))))
	# No share of the longest here: the solid rules are among these and are
	# far longer; DOTTED_LEN is the guard.
	dotted = [r[:4] for r in _lines(bridged, g, DOTTED_LEN * g, 0.5 * g, keep=0.0)]
	return solid_lines, [r for r in dotted if _cover(mask, r) < DOTTED_COVER]


def _cover(mask, line):
	"""Share of a horizontal line's length (y = a*x + b) with ink on it (1 px
	either side): near 1 for a solid rule, well below for a dotted one."""
	a, b, lo, hi = line
	h, w = mask.shape
	xs = np.arange(max(0, lo), min(w, hi + 1))
	if xs.size == 0:
		return 1.0
	ys = np.clip(np.round(a * xs + b).astype(int), 1, h - 2)
	on = (mask[ys - 1, xs] > 0) | (mask[ys, xs] > 0) | (mask[ys + 1, xs] > 0)
	return float(on.mean())


def _erase_dots(ink, mask, lines, g):
	"""Remove a dotted rule's dots: along each line, the marks no bigger than
	the line's own dots (their median size there, at most DOTTED_DOT x g). A
	written zero on the line is bigger than the printed dots and stays."""
	n, labels, stats, _c = cv2.connectedComponentsWithStats(mask, 8)
	h, w = mask.shape
	reach = max(2, int(DOTTED_REACH * g))
	for a, b, lo, hi in lines:  # y = a*x + b over x in lo..hi
		ids = set()
		for x in range(max(0, lo), min(w, hi + 1)):
			y = int(round(a * x + b))
			ids.update(int(v) for v in labels[max(0, y - reach) : min(h, y + reach + 1), x] if v)
		sizes = {i: max(stats[i][2], stats[i][3]) for i in ids}
		if not sizes:
			continue
		limit = min(DOTTED_DOT * g, DOTTED_SPREAD * float(np.median(list(sizes.values()))))
		for i, size in sizes.items():
			if size <= limit:
				x0, y0, ww, hh = stats[i][:4]
				ink[y0 : y0 + hh, x0 : x0 + ww][labels[y0 : y0 + hh, x0 : x0 + ww] == i] = 0
	return ink


def _erase_along(ink, mask, lines, g, across):
	"""Remove a rule's ink from `ink`: along each fitted line, the ink runs
	across it no longer than a rule is thick. A stroke that crosses the rule
	makes a longer run and is kept whole. across: 1 = vertical rules (runs
	along x), 0 = horizontal rules (runs along y, on the transposed arrays)."""
	if across == 0:
		ink, mask = ink.T, mask.T
	h, w = mask.shape
	reach, thick = max(2, int(RULE_REACH * g)), max(3, int(RULE_THICK * g))
	for a, b, lo, hi in lines:
		for y in range(max(0, lo - int(g)), min(h, hi + int(g) + 1)):
			x = int(round(a * y + b))
			x0, x1 = max(0, x - reach), min(w, x + reach + 1)
			row = mask[y, x0:x1] > 0
			k = 0
			while k < len(row):
				if not row[k]:
					k += 1
					continue
				start = k
				while k < len(row) and row[k]:
					k += 1
				left, right = x0 + start, x0 + k  # extend the run beyond the window
				while left > 0 and mask[y, left - 1]:
					left -= 1
				while right < w and mask[y, right]:
					right += 1
				if right - left <= thick:
					ink[y, left:right] = 0
	return ink.T if across == 0 else ink


def clean(mask, g, vrules=None, hrules=None):
	"""The ink without the table rules; nothing else is done to the ink."""
	vrules = vertical_rules(mask, g) if vrules is None else vrules
	ink = mask.copy()
	ink = _erase_along(ink, mask, vrules, g, 1)
	solid, dotted = horizontal_rules(mask, g) if hrules is None else hrules
	ink = _erase_along(ink, mask, solid, g, 0)
	return _erase_dots(ink, mask, dotted, g)


def rule_piece(w, h, g):
	"""A leftover of a table rule the opening missed (a leaning or broken rule):
	a hairline much thinner than a pen stroke, or a flat line longer than a
	digit is wide. A zero written as a short dash is shorter than this."""
	thin = min(w, h) <= RULE_THIN * g and max(w, h) >= 0.3 * g
	flat = w >= RULE_FLAT_LEN * g and w >= RULE_FLAT_RATIO * h
	return thin or flat


def col_centre(rules_, k, n_columns, width, y):
	"""x of the middle of column k (left to right) at height y, or None."""
	edges = [a * y + b for a, b, _t, _b in rules_]
	if len(edges) == n_columns:
		edges = [0.0, *edges] if edges[0] > width - edges[-1] else [*edges, float(width)]
	if len(edges) != n_columns + 1 or not 0 <= k < n_columns:
		return None
	return (edges[k] + edges[k + 1]) / 2


def header_rule(hrules, x, top, g):
	"""y, at x, of the first row rule below the table's top border (the line
	under the column titles), or None when there is none."""
	if x is None:
		return None
	ys = [a * x + b for a, b, lo, hi in [*hrules[0], *hrules[1]] if lo - g <= x <= hi + g]
	below = [y for y in ys if y > top + HEADER_MIN * g]
	return min(below) if below else None


def column_of(x, y, rules_, n_columns, width):
	"""Index (left to right) of the column holding point (x, y), or None:
	n_columns + 1 rules give n_columns columns; with one rule fewer the page
	edge on the wider side stands in for the missing border."""
	edges = [a * y + b for a, b, _t, _b in rules_]
	if len(edges) == n_columns:
		edges = [0.0, *edges] if edges[0] > width - edges[-1] else [*edges, float(width)]
	elif len(edges) != n_columns + 1:
		return None
	for k in range(n_columns):
		if edges[k] <= x < edges[k + 1]:
			return k
	return None


# ---------------------------------------------------------------- marks


def components(cell):
	"""Marks of a cleaned cell mask: [{x, y, w, h, area, hole, cx, cy}]: area in
	pixels, hole = the largest hole's share of the box (0 = filled)."""
	contours, hierarchy = cv2.findContours(cell, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
	if hierarchy is None:
		return []
	hierarchy = hierarchy[0]
	out = []
	for i, c in enumerate(contours):
		if hierarchy[i][3] != -1:  # a hole, handled with its parent
			continue
		x, y, w, h = cv2.boundingRect(c)
		hole, child = 0.0, hierarchy[i][2]
		while child != -1:
			hole = max(hole, float(cv2.contourArea(contours[child])) / max(1.0, w * h))
			child = hierarchy[child][0]
		shape = np.zeros((h, w), np.uint8)
		cv2.drawContours(shape, [c - [x, y]], -1, 255, -1)
		area = float(np.count_nonzero(shape & cell[y : y + h, x : x + w]))
		# Stroke width of a pen line: twice the area over the perimeter.
		pen = 2 * area / max(1.0, cv2.arcLength(c, True))
		out.append({"x": x, "y": y, "w": w, "h": h, "area": area, "hole": hole, "cx": x + w / 2, "cy": y + h / 2, "pen": pen})
	return out


def classify(marks):
	"""Each mark gets "kind", relative to H (the height of the digit-sized marks)
	and to their baseline and top line:
	- loop: a clear hole (a round five, also a nine's head: harmless here);
	- dot: small, about as wide as tall, sitting low and not below the baseline
	  (a written zero: a dot or a short tick);
	- comma: a mark reaching well below the baseline (the decimal comma);
	- digit: any other digit-sized mark (a separator «/» too);
	- small: anything else that is not dust.
	Returns (marks without dust, left to right; H)."""
	if not marks:
		return [], None
	top = max(m["h"] for m in marks)
	big = [m for m in marks if m["h"] >= BIG * top]
	H = float(np.median([m["h"] for m in big]))
	base = float(np.median([m["y"] + m["h"] for m in big]))
	line_top = float(np.median([m["y"] for m in big]))
	pen = float(np.median([m.get("pen", 0) for m in big])) if big else 0.0
	out = []
	for m in marks:
		size = max(m["w"], m["h"])
		if size < DUST * H or min(m["w"], m["h"]) < HAIR * pen:  # dust, or a hairline left of a rule
			continue
		aspect = size / max(1, min(m["w"], m["h"]))
		bottom = m["y"] + m["h"]
		if m["hole"] >= LOOP_HOLE and m["h"] >= LOOP_MIN * H:
			kind = "loop"
		elif (
			DOT_MIN * H <= size <= DOT_MAX * H
			and aspect <= DOT_ASPECT
			and min(m["w"], m["h"]) >= DOT_PEN * pen  # a written dot is no thinner than the pen
			and m["area"] ** 0.5 >= DOT_INK * H  # ... and holds a pen's dab of ink, more than a printed dot
			and m["cy"] >= line_top + DOT_LOW * (base - line_top)
		):
			kind = "dot"
		elif bottom > base + COMMA_BELOW * H and size <= COMMA_MAX * H:
			kind = "comma"
		elif m["h"] >= DIGIT_MIN * H:
			kind = "digit"
		else:
			kind = "small"
		out.append({**m, "kind": kind})
	# A small mark under a digit (mostly within its width) is a piece of that
	# digit: a stroke end, or ink cut off where the digit crossed a rule. A
	# written zero sits beside the digit before it, not under it.
	full = [m for m in out if m["kind"] in ("digit", "loop")]

	def inside(m, d):
		return min(m["x"] + m["w"], d["x"] + d["w"]) - max(m["x"], d["x"]) >= PART_OVERLAP * m["w"]

	out = [m for m in out if m["kind"] in ("digit", "loop") or not any(inside(m, d) for d in full)]
	out.sort(key=lambda m: m["cx"])
	return out, H


def number_group(marks, H):
	"""The rightmost run of marks with no gap wider than GROUP_GAP x H: the
	number, without a word written beside it."""
	if not marks:
		return []
	group = [marks[-1]]
	for m in reversed(marks[:-1]):
		if group[0]["x"] - (m["x"] + m["w"]) > GROUP_GAP * H:
			break
		group.insert(0, m)
	return group


def number_marks(raw):
	"""classify() on the number alone: the marks are classified once to find
	the number (number_group), then again on its marks only, so the letters of
	a word written beside it (the currency) don't set the digit height or the
	baseline."""
	marks, H = classify(raw)
	if not marks:
		return [], None
	keep = {(m["x"], m["y"], m["w"], m["h"]) for m in number_group(marks, H)}
	return classify([m for m in raw if (m["x"], m["y"], m["w"], m["h"]) in keep])


# ---------------------------------------------------------------- decisions (pure)


SYMBOLS = ("digit", "dot", "loop")


def check_amount(marks, H, amount_raw):
	"""{"status", "dots", "loops", "symbols", ...} for an amount cell.
	The marks before the decimal comma (if one is written) are the integer
	part, left to right. Its trailing dots are counted and compared with the
	trailing zeros read. The marks before those dots must match the digits read
	before the zeros one for one, or nothing is said (low_confidence)."""
	group = number_group(marks, H)
	kinds = [m["kind"] for m in group]
	digits_raw = str(amount_raw or "")
	whole, sep, frac = digits_raw.replace("،", ",").replace(".", ",").partition(",")
	whole = "".join(ch for ch in whole if ch.isdigit())
	frac = "".join(ch for ch in frac if ch.isdigit())
	info = {"loops": kinds.count("loop"), "symbols": sum(k in SYMBOLS for k in kinds), "marks": len(group)}
	if not whole:
		return {**info, "dots": 0, "status": "low_confidence", "why": "no digits read"}
	commas = [k for k, kind in enumerate(kinds) if kind == "comma"]
	if commas and not any(kind in ("digit", "loop") for kind in kinds[commas[-1] + 1 :]):
		# A decimal comma has digits after it: a mark like one at the end is
		# something else (a zero's tick written low): nothing is said.
		return {**info, "dots": 0, "status": "low_confidence", "why": "a comma-like mark at the end"}
	if frac and not commas:
		return {**info, "dots": 0, "status": "low_confidence", "why": "a decimal part read, no comma seen"}
	if commas and not frac:
		return {**info, "dots": 0, "status": "low_confidence", "why": "a comma seen, no decimal part read"}
	integer_marks = kinds[: commas[-1]] if commas else kinds
	last = max((k for k, kind in enumerate(integer_marks) if kind in ("digit", "loop")), default=-1)
	if any(kind not in SYMBOLS for kind in integer_marks[last + 1 :]):
		return {**info, "dots": 0, "status": "low_confidence", "why": "an unclear mark after the digits"}
	integer = [k for k in integer_marks if k in SYMBOLS]
	dots = 0
	for k in reversed(integer):
		if k != "dot":
			break
		dots += 1
	info["dots"] = dots
	if dots >= 2:
		ink = [m["area"] ** 0.5 for m in [g_ for g_ in group if g_["kind"] in SYMBOLS][len(integer) - dots : len(integer)]]
		if max(ink) > DOTS_ALIKE * min(ink):
			return {**info, "status": "low_confidence", "why": "the dots differ in size"}
	head_read = whole.rstrip("0")
	zeros_read = len(whole) - len(head_read)
	if len(integer) == len(whole) and dots > zeros_read:
		# As many symbols as digits read, but a digit read where a dot is
		# written (a zero read as another digit).
		suggest = whole[: len(whole) - dots] + "0" * dots + (f",{frac}" if frac else "")
		return {**info, "status": "mismatch", "code": "zero_count_mismatch", "suggest": suggest,
		        "why": f"{dots} dot(s) written at the end, {zeros_read} zero(s) read"}  # fmt: skip
	if len(integer) - dots != len(head_read):
		return {**info, "status": "low_confidence", "why": f"{len(integer) - dots} marks before the dots for {len(head_read)} digits read"}
	if dots == zeros_read:
		return {**info, "status": "ok"}
	suggest = head_read + "0" * dots + (f",{frac}" if frac else "")
	return {**info, "status": "mismatch", "code": "zero_count_mismatch", "suggest": suggest,
	        "why": f"{dots} dot(s) written, {zeros_read} zero(s) read"}  # fmt: skip


def date_parts(raw):
	"""The digit groups of a date as read, in the order they sit on the page
	left to right: the year first (a date's digits run left to right, its
	parts right to left from the day)."""
	parts = [p for p in "".join(ch if ch.isdigit() else " " for ch in str(raw or "")).split()]
	if len(parts) == 3 and len(parts[-1]) == 4 and len(parts[0]) <= 2:
		parts = parts[::-1]
	return parts


def check_date(marks, H, date_raw):
	"""{"status", "loops", "dots", ...} for a date cell.

	The symbols are matched to the date read: all of them when their count
	matches (day and month are checked), otherwise the day alone, from the
	right, when the mark before it is a separator (taller than the day's
	digits). Then a 0 read where a full-size mark is written, or a 5 read
	where a clear dot is, is a doubt (loop_dot_mismatch). A small round five
	and a large zero dot overlap in size, so neither direction is said on a
	mark between the two."""
	syms = [m for m in marks if m["kind"] in SYMBOLS]
	parts = date_parts(date_raw)
	info = {"loops": sum(m["kind"] == "loop" for m in syms), "dots": sum(m["kind"] == "dot" for m in syms), "symbols": len(syms)}
	if len(parts) != 3:
		return {**info, "status": "low_confidence", "why": "date not read in three parts"}
	year, month, day = parts
	checks = []
	if len(syms) == sum(len(p) for p in parts) + 2:
		checks.append(("month", month, syms[len(year) + 1 : len(year) + 1 + len(month)]))
		checks.append(("day", day, syms[-len(day) :]))
	elif len(syms) > len(day) and syms[-len(day) - 1]["h"] >= SEP_TALL * max(m["h"] for m in syms[-len(day) :]):
		checks.append(("day", day, syms[-len(day) :]))
	else:
		return {**info, "status": "low_confidence", "why": f"{len(syms)} symbols for {date_raw}, no separator before the day"}
	found, suggest = [], {}
	for name, digits, pm in checks:
		new = list(digits)
		for k, (ch, m) in enumerate(zip(digits, pm, strict=True)):
			if ch == "0" and m["kind"] in ("loop", "digit") and max(m["w"], m["h"]) >= FULL * H:
				if m["kind"] == "loop" or m["w"] >= ROUND * m["h"]:
					new[k] = "5"
				found.append(f"{name}: a full-size {'loop' if m['kind'] == 'loop' else 'mark'} written, 0 read")
			elif ch == "5" and m["kind"] == "dot" and max(m["w"], m["h"]) <= CLEAR_DOT * H:
				new[k] = "0"
				found.append(f"{name}: a dot written, 5 read")
		if new != list(digits):
			suggest[name] = "".join(new)
	if not found:
		return {**info, "status": "ok"}
	return {**info, "status": "mismatch", "code": "loop_dot_mismatch", "why": "; ".join(found), "suggest": suggest}


# ---------------------------------------------------------------- one page


def text_lines(ids, stats, cents, g):
	"""Group a column's marks (component ids) into written lines, top to
	bottom: digit-sized marks whose heights overlap by at least ROW_OVERLAP of
	the shorter one form a line; a smaller mark (a dot, a comma) joins the line
	whose band holds its centre, or is dropped."""
	big = sorted((i for i in ids if stats[i][3] >= ROW_SEED * g), key=lambda i: stats[i][1])
	rows = []  # [top, bottom, [ids]]
	for i in big:
		t, b = stats[i][1], stats[i][1] + stats[i][3]
		if rows:
			rt, rb, members = rows[-1]
			if min(b, rb) - max(t, rt) >= ROW_OVERLAP * min(b - t, rb - rt):
				rows[-1] = [min(t, rt), max(b, rb), [*members, i]]
				continue
		rows.append([t, b, [i]])
	# Pieces of a word written beside the number (its dots, a letter above the
	# line) start lines of their own: a line closer than ROW_MERGE x the line
	# pitch to its neighbour joins it. The pitch is taken from the larger gaps,
	# which the pieces don't shrink.
	while len(rows) >= 3:
		centres = [(r[0] + r[1]) / 2 for r in rows]
		gaps = np.diff(centres)
		pitch = float(np.percentile(gaps, 75))
		k = int(np.argmin(gaps))
		if gaps[k] >= ROW_MERGE * pitch:
			break
		a, b = rows[k], rows[k + 1]
		rows[k : k + 2] = [[min(a[0], b[0]), max(a[1], b[1]), a[2] + b[2]]]
	for i in ids:
		if stats[i][3] >= ROW_SEED * g:
			continue
		y = cents[i][1]
		near = min(rows, key=lambda r: 0 if r[0] <= y <= r[1] else min(abs(y - r[0]), abs(y - r[1])), default=None)
		if near and (near[0] - 0.25 * g) <= y <= (near[1] + 0.25 * g):
			near[2].append(i)
	return [r[2] for r in rows]


def page_cells(image, roles_index, n_columns, lines_on_page):
	"""Cut the amount and date cells of the lines read from one page.

	image: the page (PIL, full resolution). roles_index: {"amount": column
	index, "doc_date": column index} in columns_raw order (right to left on an
	Arabic page). lines_on_page: [(line index, has_amount, has_date)].
	Returns ({(line index, field): {"mask": the cell's marks (uint8), "box":
	(x0, y0, x1, y1) on the page, "crop": the page's grey there with
	everything but those marks white}, or None when the rows couldn't be
	matched}, skipped reason or None)."""
	gray = np.asarray(image.convert("L"))
	mask = binarize(gray)
	g = digit_height(mask)
	if not g:
		return {}, "too little ink"
	rules_ = vertical_rules(mask, g)
	if len(rules_) not in (n_columns, n_columns + 1):
		return {}, f"{len(rules_)} column rules for {n_columns} columns"
	# The table's rows: from the highest rule top to the middle rule bottom (a
	# leaning border or one drawn on under the table goes lower).
	top, bottom = min(r[2] for r in rules_), sorted(r[3] for r in rules_)[len(rules_) // 2]
	hrules = horizontal_rules(mask, g)
	ink = clean(mask, g, rules_, hrules)
	n, labels, stats, cents = cv2.connectedComponentsWithStats(ink, 8)
	width = mask.shape[1]
	by_col = {}
	for i in range(1, n):
		x, y, w, h, _a = stats[i]
		if max(w, h) < DUST * g or h > 3 * g or not (top <= cents[i][1] <= bottom + g) or rule_piece(w, h, g):
			continue
		col = column_of(cents[i][0], cents[i][1], rules_, n_columns, width)
		if col is not None:
			by_col.setdefault(n_columns - 1 - col, []).append(i)  # columns_raw runs right to left
	pad = max(2, int(MARGIN * g))
	out = {}
	for field, col in roles_index.items():
		if col is None:
			continue
		wanted = [li for li, has_amount, has_date in lines_on_page if (has_amount if field == "amount" else has_date)]
		ids = by_col.get(col, [])
		# The column's title sits inside the rules, above the first row rule.
		head = header_rule(hrules, col_centre(rules_, n_columns - 1 - col, n_columns, width, top), top, g)
		if head is not None:
			ids = [i for i in ids if cents[i][1] > head]
		clusters = text_lines(ids, stats, cents, g)
		if head is None and len(clusters) == len(wanted) + 1:  # no row rule: the title is the extra line
			clusters = clusters[1:]
		if len(clusters) != len(wanted):
			for li in wanted:
				out[(li, field)] = None
			continue
		for li, c in zip(wanted, clusters, strict=True):
			x0 = min(stats[i][0] for i in c) - pad
			y0 = min(stats[i][1] for i in c) - pad
			x1 = max(stats[i][0] + stats[i][2] for i in c) + pad
			y1 = max(stats[i][1] + stats[i][3] for i in c) + pad
			x0, y0 = max(0, x0), max(0, y0)
			cell = np.isin(labels[y0:y1, x0:x1], c).astype(np.uint8) * 255
			# The handwriting alone, in its own grey: rules and the neighbours' ink white.
			crop = gray[y0:y1, x0:x1].copy()
			crop[cell == 0] = 255
			out[(li, field)] = {"mask": cell, "box": (int(x0), int(y0), int(x1), int(y1)), "crop": crop}
	return out, None


def locate(images, outputs_info, lines):
	"""The amount and date cells of every line: ({(line index, field): cell
	(see page_cells) or None}, {page: why skipped}). images: page images (PIL,
	1-based page = index + 1), the original pages. outputs_info: {page:
	roles_from_output(...)}. lines: normalized lines in reading order."""
	if not available():
		return {}, {"all": "opencv (cv2) or numpy not installed"}
	cells, skipped = {}, {}
	for page_no, image in enumerate(images, 1):
		on_page = [(i, l) for i, l in enumerate(lines) if (l.get("page") or 1) == page_no and not l.get("struck")]
		if not on_page:
			continue
		info = outputs_info.get(page_no)
		if not info:
			skipped[page_no] = "column roles not found"
			continue
		got, why = page_cells(
			image,
			info["roles_index"],
			info["n_columns"],
			[(i, l.get("amount") is not None, l.get("doc_date") is not None) for i, l in on_page],
		)
		if why:
			skipped[page_no] = why
		cells.update(got)
	return cells, skipped


def check_cell(field, cell, line):
	"""The check of one located cell: a result dict (status ok / mismatch /
	low_confidence / skipped, and for a mismatch code, why, suggest) and the
	marks found (for debugging)."""
	if cell is None:
		return {"status": "skipped", "why": "rows not matched to the lines read"}, []
	marks, H = number_marks(components(cell["mask"]))
	if not marks:
		return {"status": "skipped", "why": "empty cell"}, []
	if field == "amount":
		return check_amount(marks, H, line.get("amount_raw") or line["amount"]), marks
	return check_date(marks, H, line.get("doc_date_raw") or ""), marks


def check_lines(images, outputs_info, lines, cells=None):
	"""Run the check on every line (cells: locate()'s result, to reuse it).

	Returns {"results": {line index: {field: result}}, "skipped": {page: why},
	"cells": {(i, field): (mask, marks, box)} (for debugging only)}."""
	skipped = {}
	if cells is None:
		cells, skipped = locate(images, outputs_info, lines)
	results, debug = {}, {}
	for (i, field), cell in cells.items():
		res, marks = check_cell(field, cell, lines[i])
		results.setdefault(i, {})[field] = res
		if cell is not None:
			debug[(i, field)] = (cell["mask"], marks, cell["box"])
	return {"results": results, "skipped": skipped, "cells": debug}


def roles_from_output(output):
	"""{"roles_index", "n_columns"} for one page reading, from its column roles
	(normalize.assign_roles), or None when the columns can't be placed: the
	labels shifted, or a role missing."""
	from kashef_reconciliation.services import normalize

	roles = normalize.assign_roles(output)
	columns = list(output.get("columns_raw") or [])
	if roles.get("label_shift") or not columns:
		return None
	idx = {}
	for field, role in (("amount", "amount"), ("doc_date", "date")):
		col = roles.get(role)
		idx[field] = columns.index(col) if col in columns else None
	if all(v is None for v in idx.values()):
		return None
	return {"roles_index": idx, "n_columns": len(columns)}


def flags_of(results):
	"""{line index: [(flag, field)]} for the doubts in check_lines results."""
	out = {}
	for i, per in results.items():
		for field, res in per.items():
			if res.get("status") == "mismatch":
				out.setdefault(i, []).append((res["code"], field))
	return out


def debug_image(mask, marks):
	"""A colour picture of a cleaned cell with each mark boxed by kind
	(measurement only; never stored by the app)."""
	colours = {"dot": (0, 0, 255), "loop": (0, 160, 0), "comma": (255, 0, 255), "digit": (150, 150, 150), "small": (0, 200, 255)}
	img = cv2.cvtColor(255 - mask, cv2.COLOR_GRAY2BGR)
	img = cv2.resize(img, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
	for m in marks:
		cv2.rectangle(img, (m["x"] * 3, m["y"] * 3), ((m["x"] + m["w"]) * 3, (m["y"] + m["h"]) * 3),
		              colours.get(m["kind"], (0, 0, 0)), 2)  # fmt: skip
	return img
