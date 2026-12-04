"""Approximate line crops (services/crops.py) on synthetic pages. Pure: no
site. Run from the app folder:
../../env/bin/python -m unittest kashef_reconciliation.tests.test_crops
"""

import unittest

from PIL import Image, ImageDraw

from kashef_reconciliation.services import crops

W, H = 1200, 1700
TOP, ROW = 400, 60  # table top (header row), row height


def page(rows=12, blank_rows=0, tilt=0, ruled=True):
	"""A letterhead, then a table: a header row and `rows` written rows (a
	thick mark in the middle of each), `blank_rows` empty rows below. Returns
	the image and the y centre of each written row."""
	im = Image.new("L", (W, H), 255)
	d = ImageDraw.Draw(im)
	d.rectangle((200, 80, 1000, 160), fill=0)  # letterhead
	bottom = TOP + ROW * (1 + rows + blank_rows)
	if ruled:
		for x in (150, 450, 750, 1050):  # column rules, tilted by `tilt` px
			d.line((x, TOP, x + tilt, bottom), fill=0, width=2)
		d.line((150, TOP, 1050, TOP), fill=0, width=2)
		d.line((150, bottom, 1050, bottom), fill=0, width=2)
	centres = []
	for k in range(rows):
		y = TOP + ROW * (k + 1) + ROW // 2
		d.rectangle((500, y - 8, 700, y + 8), fill=0)
		centres.append(y)
	d.rectangle((300, H - 90, 900, H - 60), fill=0)  # footer
	return im, centres


class TestRowBox(unittest.TestCase):
	def test_even_slots_with_margin(self):
		box = crops.row_box((W, H), (0, 100, W, 1100), 4, 10, margin=1)
		self.assertEqual(box, (0, 100 + 3 * 100, W, 100 + 6 * 100))

	def test_clipped_to_page(self):
		# 20 rows: 85 px each, under the height cap.
		self.assertEqual(crops.row_box((W, H), (0, 0, W, H), 0, 20)[1], 0)
		self.assertEqual(crops.row_box((W, H), (0, 0, W, H), 19, 20)[3], H)

	def test_row_height_capped(self):
		# Two lines in a tall table start at its top, not spread over it.
		box = crops.row_box((W, H), (0, 400, W, 1600), 0, 2, margin=0)
		self.assertLessEqual(box[3] - box[1], crops.ROW_MAX_SHARE * H + 1)


class TestTableArea(unittest.TestCase):
	def test_ruled_table_leaves_out_letterhead_and_footer(self):
		im, _ = page()
		left, top, right, bottom, header = crops.table_area(im)
		self.assertEqual(header, 1)
		self.assertLess(abs(top - TOP), 15)
		self.assertLess(abs(bottom - (TOP + ROW * 13)), 15)

	def test_tilted_rules_still_found(self):
		im, _ = page(tilt=25)
		self.assertEqual(crops.table_area(im)[4], 1)

	def test_no_rules_falls_back_to_written_area(self):
		im, _ = page(ruled=False)
		self.assertEqual(crops.table_area(im)[4], 0)


class TestPageCrops(unittest.TestCase):
	def assert_each_row_inside(self, im, centres):
		left, top, right, bottom, header = crops.table_area(im)
		for k, y in enumerate(centres):
			box = crops.row_box(im.size, (0, top, im.width, bottom), k + header, len(centres) + header)
			self.assertTrue(box[1] < y < box[3], (k, y, box))

	def test_every_row_in_its_crop(self):
		self.assert_each_row_inside(*page())

	def test_blank_rows_at_the_foot(self):
		self.assert_each_row_inside(*page(rows=10, blank_rows=2))

	def test_few_lines_in_a_tall_table(self):
		self.assert_each_row_inside(*page(rows=2, blank_rows=16))

	def test_one_crop_per_line_and_width_capped(self):
		im, centres = page()
		big = im.resize((2400, 3400))
		out = crops.page_crops(big, len(centres))
		self.assertEqual(len(out), len(centres))
		self.assertTrue(all(c.width <= crops.MAX_WIDTH for c in out))


if __name__ == "__main__":
	unittest.main()
