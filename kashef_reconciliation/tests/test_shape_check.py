"""Pure tests of the shape check (services/shape_check.py) on pages drawn with
Pillow: invented strokes, not samples. A "one" is a slanted stroke, a zero a
small filled dot, a five a small ring, a date separator a taller slanted
stroke, a decimal comma a short stroke reaching below the line."""

import unittest

from PIL import Image, ImageDraw

from kashef_reconciliation.services import shape_check as sc

H = 36  # digit height, px
PEN = 4
ROW_TOP, ROW_H = 110, 70
# Three columns, left to right: amount, date, invoice no. (columns_raw runs
# right to left: invoice no., date, amount).
RULES_X = (50, 300, 550, 850)
ROLES = {"amount": 2, "doc_date": 1}


def one(d, x, base):
	d.line([(x + 4, base - H), (x - 3, base)], fill=0, width=PEN)
	return x + 22


def dot(d, x, base):
	d.ellipse([x, base - 10, x + 10, base], fill=0)
	return x + 18


def ring(d, x, base):
	d.ellipse([x, base - 26, x + 26, base], outline=0, width=PEN)
	return x + 34


def slash(d, x, base):
	d.line([(x + 10, base - int(1.3 * H)), (x - 6, base + 2)], fill=0, width=PEN)
	return x + 24


def comma(d, x, base):
	d.line([(x + 3, base - 6), (x - 4, base + 13)], fill=0, width=PEN)
	return x + 16


def write(d, x, base, symbols):
	for draw in symbols:
		x = draw(d, x, base)


def page(amounts, dates, rules=True, dotted=True, dust=False, rows=None):
	"""A page with one table row per amount/date (lists of symbol drawers)."""
	img = Image.new("L", (900, 1200), 255)
	d = ImageDraw.Draw(img)
	n = len(amounts)
	bottom = ROW_TOP + (rows or n) * ROW_H
	if rules:
		for x in RULES_X:
			d.line([(x, 60), (x, bottom)], fill=0, width=2)
		for y in [60, ROW_TOP, *[ROW_TOP + (k + 1) * ROW_H for k in range(rows or n)]]:
			d.line([(RULES_X[0], y), (RULES_X[-1], y)], fill=0, width=2)
	for x0, _x1 in zip(RULES_X, RULES_X[1:], strict=False):  # column titles
		write(d, x0 + 60, ROW_TOP - 8, [one, one, one, one])
	for k, (amount, date) in enumerate(zip(amounts, dates, strict=True)):
		base = ROW_TOP + k * ROW_H + 52
		if dotted:  # a dotted rule just above the handwriting
			for x in range(RULES_X[0], RULES_X[-1], 7):
				d.rectangle([x, base - H - 9, x + 1, base - H - 8], fill=0)
		write(d, 120, base, amount)
		write(d, 320, base, date)
		write(d, 640, base, [one, one])
		if dust:
			for x in range(110, 290, 23):
				d.point((x, base - 20), fill=0)
	return img


def lines_for(amounts_raw, dates_raw):
	from kashef_reconciliation.services import normalize

	return [
		{
			"page": 1,
			"amount_raw": a,
			"amount": normalize.parse_amount(a),
			"doc_date_raw": dt,
			"doc_date": normalize.parse_date(dt),
		}
		for a, dt in zip(amounts_raw, dates_raw, strict=True)
	]


DATE_15 = [one, one, one, one, slash, one, one, slash, one, ring]  # 1111/11/15
DATE_11 = [one, one, one, one, slash, one, one, slash, one, one]  # 1111/11/11


@unittest.skipUnless(sc.available(), "opencv not installed")
class TestShapeCheck(unittest.TestCase):
	def check(self, img, amounts_raw, dates_raw):
		lines = lines_for(amounts_raw, dates_raw)
		info = {1: {"roles_index": ROLES, "n_columns": 3}}
		return sc.check_lines([img], info, lines)

	def test_trailing_dots_are_counted_after_rule_removal(self):
		img = page([[one, dot, dot], [one, one, dot]], [DATE_11, DATE_11])
		res = self.check(img, ["100", "110"], ["1111/11/11", "1111/11/11"])
		self.assertEqual(res["skipped"], {})
		for i in (0, 1):
			r = res["results"][i]["amount"]
			self.assertEqual(r["status"], "ok", r)
		self.assertEqual(res["results"][0]["amount"]["dots"], 2)
		self.assertEqual(res["results"][1]["amount"]["dots"], 1)

	def test_an_extra_or_missing_zero_is_a_doubt_with_the_count(self):
		img = page([[one, dot, dot], [one, one, dot]], [DATE_11, DATE_11])
		res = self.check(img, ["1000", "11"], ["1111/11/11", "1111/11/11"])
		extra, missing = res["results"][0]["amount"], res["results"][1]["amount"]
		self.assertEqual((extra["status"], extra["code"], extra["suggest"]), ("mismatch", "zero_count_mismatch", "100"))
		self.assertEqual((missing["status"], missing["suggest"]), ("mismatch", "110"))

	def test_a_digit_read_where_a_dot_is_written(self):
		img = page([[one, dot, dot]], [DATE_11])
		r = self.check(img, ["180"], ["1111/11/11"])["results"][0]["amount"]
		self.assertEqual((r["status"], r["suggest"]), ("mismatch", "100"))

	def test_a_loop_read_as_zero_in_the_day(self):
		img = page([[one, one]], [DATE_15])
		ok = self.check(img, ["11"], ["1111/11/15"])["results"][0]["doc_date"]
		self.assertEqual(ok["status"], "ok", ok)
		bad = self.check(img, ["11"], ["1111/11/10"])["results"][0]["doc_date"]
		self.assertEqual((bad["status"], bad["code"]), ("mismatch", "loop_dot_mismatch"))
		self.assertEqual(bad["suggest"], {"day": "15"})

	def test_a_dot_read_as_five_in_the_day(self):
		img = page([[one, one]], [[one, one, one, one, slash, one, one, slash, one, dot]])
		bad = self.check(img, ["11"], ["1111/11/15"])["results"][0]["doc_date"]
		self.assertEqual((bad["status"], bad["suggest"]), ("mismatch", {"day": "10"}))

	def test_a_decimal_comma_is_not_a_zero(self):
		img = page([[one, one, comma, ring]], [DATE_11])
		with_decimals = self.check(img, ["11,5"], ["1111/11/11"])["results"][0]["amount"]
		self.assertEqual(with_decimals["status"], "ok", with_decimals)
		self.assertEqual(with_decimals["dots"], 0)
		without = self.check(img, ["110"], ["1111/11/11"])["results"][0]["amount"]
		self.assertEqual(without["status"], "low_confidence")

	def test_dust_is_ignored(self):
		img = page([[one, dot, dot]], [DATE_11], dust=True)
		r = self.check(img, ["100"], ["1111/11/11"])["results"][0]["amount"]
		self.assertEqual((r["status"], r["dots"]), ("ok", 2))

	def test_no_column_rules_skips_the_page(self):
		img = page([[one, dot]], [DATE_11], rules=False)
		res = self.check(img, ["10"], ["1111/11/11"])
		self.assertEqual(res["results"], {})
		self.assertIn("column rules", res["skipped"][1])

	def test_rows_that_do_not_match_the_lines_are_skipped(self):
		img = page([[one, dot], [one, one]], [DATE_11, DATE_11])
		res = self.check(img, ["10", "11", "12"], ["1111/11/11"] * 3)
		self.assertTrue(all(r["amount"]["status"] == "skipped" for r in res["results"].values()))


class TestDecisions(unittest.TestCase):
	"""check_amount / check_date on mark lists (no image)."""

	@staticmethod
	def mark(kind, x, w=10, h=36, y=0, area=None):
		return {"kind": kind, "x": x, "y": y, "w": w, "h": h, "cx": x + w / 2, "cy": y + h / 2,
		        "area": area if area is not None else w * h}  # fmt: skip

	def test_amount_counts_dots_from_the_right(self):
		m = [self.mark("digit", 0), self.mark("digit", 20), self.mark("dot", 40, 9, 9, 27, 60)]
		self.assertEqual(sc.check_amount(m, 36, "140")["status"], "ok")
		r = sc.check_amount(m, 36, "1400")
		self.assertEqual((r["status"], r["suggest"]), ("mismatch", "140"))

	def test_dots_of_different_size_say_nothing(self):
		m = [self.mark("digit", 0), self.mark("dot", 20, 10, 10, 26, 80), self.mark("dot", 40, 5, 4, 32, 12)]
		self.assertEqual(sc.check_amount(m, 36, "10")["status"], "low_confidence")

	def test_unexpected_symbol_count_is_low_confidence(self):
		m = [self.mark("digit", 0), self.mark("digit", 20)]
		self.assertEqual(sc.check_amount(m, 36, "5")["status"], "low_confidence")

	def test_date_parts_put_the_year_first(self):
		self.assertEqual(sc.date_parts("15/12/2025"), ["2025", "12", "15"])
		self.assertEqual(sc.date_parts("2025/12/15"), ["2025", "12", "15"])

	def test_flags_of(self):
		res = {3: {"amount": {"status": "mismatch", "code": "zero_count_mismatch"}, "doc_date": {"status": "ok"}}}
		self.assertEqual(sc.flags_of(res), {3: [("zero_count_mismatch", "amount")]})


class TestWithoutOpencv(unittest.TestCase):
	def test_the_check_skips_itself_and_says_why(self):
		saved = sc.cv2
		try:
			sc.cv2 = None
			self.assertFalse(sc.available())
			cells, skipped = sc.locate([Image.new("L", (10, 10), 255)], {}, [{"page": 1}])
			self.assertEqual(cells, {})
			self.assertIn("not installed", skipped["all"])
		finally:
			sc.cv2 = saved
