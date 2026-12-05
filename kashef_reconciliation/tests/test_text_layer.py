"""PDF text layer (use_pdf_text_layer) and the reading schema. Pure: a small
PDF made with PyMuPDF, a fake provider. Run from the app folder:
../../env/bin/python -m unittest kashef_reconciliation.tests.test_text_layer
"""

import io
import json
import unittest
from unittest import mock

import fitz
from PIL import Image, ImageDraw

from kashef_chat.utils import file_reader
from kashef_reconciliation.services import extract

ROWS = [("115", "28/04/2026", "150"), ("116", "16/04/2026", "480"), ("117", "02/05/2026", "400")]


def pdf_bytes():
	"""Page 1: a printed table (a text layer). Page 2: a scan (an image only)."""
	doc = fitz.open()
	page = doc.new_page()
	y = 72
	page.insert_text((72, y), "Statement of account  Invoice  Date  Amount", fontsize=11)
	for _ in range(3):
		for inv, d, amount in ROWS:
			y += 18
			page.insert_text((72, y), f"Invoice {inv}    {d}    {amount}.000 JOD", fontsize=11)
	scan = Image.new("RGB", (600, 800), "white")
	ImageDraw.Draw(scan).rectangle((100, 100, 500, 140), fill="black")
	buf = io.BytesIO()
	scan.save(buf, "PNG")
	png = buf.getvalue()
	page2 = doc.new_page()
	page2.insert_image(page2.rect, stream=png)
	return doc.tobytes()


class _Fake:
	def __init__(self):
		self.sent = []

	def send(self, messages, response_schema=None, max_tokens=None):
		self.sent.append(messages[0])
		return {"parsed": {"header": {}, "columns_raw": [], "rows": [], "written_totals": []}}


class TestTextLayer(unittest.TestCase):
	def test_text_page_is_read_without_an_image(self):
		content = pdf_bytes()
		count, texts = file_reader.pdf_page_texts(content)
		self.assertEqual(count, 2)
		self.assertIn("Invoice 116", texts[0])
		self.assertIsNone(texts[1], "a scanned page has no usable text layer")

		fake = _Fake()
		images = [Image.new("RGB", (800, 1100), "white") for _ in range(2)]
		reader = {"row": None, "model": "m", "timeout": 30, "mode": "split", "strips": 2}
		with mock.patch.object(extract, "get_provider", lambda row, model=None, timeout=None: fake):
			pages = extract.read_pages(images, reader, texts)
		self.assertEqual([p["error"] for p in pages], [None, None])
		by_text = {("<page_text>" in m["content"]): m for m in fake.sent}
		self.assertEqual(by_text[True]["images"], [])
		self.assertIn("Invoice 116", by_text[True]["content"])
		self.assertTrue(by_text[False]["images"], "the scanned page is sent as images")


class TestReadingSchema(unittest.TestCase):
	def test_digits_count_was_removed(self):
		# A per-cell digit count made the reader add digits (300 read as 3800);
		# amount accuracy fell from 0.74-0.77 to 0.59-0.69 (DESIGN_NOTES).
		self.assertNotIn("digits", json.dumps(extract.PAGE_SCHEMA))


if __name__ == "__main__":
	unittest.main()
