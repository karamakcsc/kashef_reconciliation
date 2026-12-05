"""Reading quality, 2026-12-05: image fit (services/vision.py), glyphs before
values (services/glyphs.py, normalize), the zoomed check (services/verify.py).
Pure: no site, a fake provider. Values are invented. Run from the app folder:
../../env/bin/python -m unittest kashef_reconciliation.tests.test_reading_quality
"""

import json
import types
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from PIL import Image, ImageDraw

from kashef_reconciliation.services import extract, glyphs, normalize, verify, vision

ANTHROPIC = types.SimpleNamespace(provider_type="Anthropic", model="claude-opus-5-5")
OPENAI = types.SimpleNamespace(provider_type="OpenAI", model="gpt-4.1")


def handwriting(width=1200, height=1600, glyph=18, rows=20):
	"""A page with `rows` lines of digit-like strokes `glyph` px tall."""
	im = Image.new("L", (width, height), 255)
	d = ImageDraw.Draw(im)
	for r in range(rows):
		y = 200 + r * (glyph * 3)
		for x in range(150, width - 150, glyph):
			d.line((x, y, x + 3, y + glyph), fill=0, width=3)
	return im


class TestVision(unittest.TestCase):
	def test_provider_limits(self):
		self.assertEqual(vision.provider_scale("anthropic", 2000, 1500), 1.0)
		self.assertLess(vision.provider_scale("anthropic", 3000, 1000), 1.0)  # long edge over 2576
		self.assertLess(vision.provider_scale("anthropic", 2500, 2500), 1.0)  # over 4784 tokens
		self.assertAlmostEqual(vision.provider_scale("openai", 1651, 1307), 768 / 1307, places=3)
		self.assertEqual(vision.provider_scale("openai", 1651, 700), 1.0)

	def test_glyph_height_estimate(self):
		g = vision.glyph_height(handwriting(glyph=18))
		self.assertTrue(18 <= g <= 30, g)

	def test_small_digits_upscaled_and_parts_not_shrunk(self):
		for kind in ("anthropic", "openai"):
			parts, record = vision.fit_parts(handwriting(glyph=18), kind)
			self.assertGreater(record["upscale"], 1.0)
			self.assertLessEqual(record["upscale"], vision.MAX_UPSCALE)
			self.assertTrue(all(not s["downscaled"] for s in record["sent"]), (kind, record))
			self.assertGreaterEqual(len(parts), 2)

	def test_large_digits_left_alone(self):
		_parts, record = vision.fit_parts(handwriting(glyph=50), "anthropic", glyph_px=50)
		self.assertEqual(record["upscale"], 1.0)
		self.assertEqual(record["parts"], 2)

	def test_never_wider_than_the_provider_reads(self):
		p = vision.plan(2400, 3400, 15, "anthropic")
		self.assertLessEqual(2400 * p["upscale"], vision.ANTHROPIC_LONG_EDGE + 1)

	def test_dpi_for_small_digits(self):
		self.assertEqual(vision.dpi_for(45, 200, 1651, None), 200)
		self.assertEqual(vision.dpi_for(20, 200, 1651, None), 400)
		self.assertEqual(vision.dpi_for(30, 200, 1651, None), 266)

	def test_fixed_record_shows_the_openai_shrink(self):
		parts = extract.split_parts(Image.new("L", (1651, 2335), 255), "split")
		record = vision.fixed_record(parts, "openai", 30)
		self.assertTrue(record["sent"][0]["downscaled"])
		self.assertLess(record["sent"][0]["glyph_px"], 20)


class TestGlyphs(unittest.TestCase):
	def test_value_from_glyphs(self):
		self.assertEqual(glyphs.value_from_glyphs("٣ ٧ •"), "370")
		self.assertEqual(glyphs.value_from_glyphs("١ ٢ ، ٥"), "12,5")
		self.assertEqual(glyphs.value_from_glyphs("٩ / ٤ / ٢ • ٢ ٦"), "9/4/2026")
		self.assertIsNone(glyphs.value_from_glyphs("مدفوع"))
		self.assertIsNone(glyphs.value_from_glyphs(""))

	def test_disagreement(self):
		# A dot counted twice: the glyphs say 370, the value says 3700.
		self.assertTrue(glyphs.disagrees("amount", "٣ ٧ •", "3700", normalize.parse_amount))
		self.assertFalse(glyphs.disagrees("amount", "٣ ٧ •", "370", normalize.parse_amount))
		# A circle read as zero in the day: glyphs 15/3, value 10/3.
		self.assertTrue(glyphs.disagrees("doc_date", "١ ٥ / ٣ / ٢ • ٢ ٦", "10/3/2026", normalize.parse_date))
		self.assertFalse(glyphs.disagrees("amount", "", "370", normalize.parse_amount))

	def test_normalize_flags_the_line(self):
		output = {
			"columns_raw": ["رقم الفاتورة", "التاريخ", "المبلغ"],
			"rows": [
				{"cells": [
					{"column": "رقم الفاتورة", "glyphs": "٤ ٧", "value": "47", "uncertain": False, "outside_column": False},
					{"column": "التاريخ", "glyphs": "٣ / ٣ / ٢ • ٢ ٦", "value": "3/3/2026", "uncertain": False, "outside_column": False},
					{"column": "المبلغ", "glyphs": "٣ ٧ •", "value": "3700", "uncertain": False, "outside_column": False},
				], "struck": False, "annotation": ""},
				{"cells": [
					{"column": "رقم الفاتورة", "glyphs": "٤ ٨", "value": "48", "uncertain": False, "outside_column": False},
					{"column": "التاريخ", "glyphs": "٤ / ٣ / ٢ • ٢ ٦", "value": "4/3/2026", "uncertain": False, "outside_column": False},
					{"column": "المبلغ", "glyphs": "٦ ٥", "value": "65", "uncertain": False, "outside_column": False},
				], "struck": False, "annotation": ""},
			],
		}
		lines, _roles = normalize.lines_from_reading(output)
		self.assertEqual(lines[0]["glyph_mismatch_fields"], ["amount"])
		self.assertIn("glyph_value_mismatch", lines[0]["check_flags"])
		self.assertEqual(lines[0]["amount"], Decimal("3700.000"))  # the value read is kept
		self.assertEqual(lines[1]["check_flags"], [])

	def test_schema_variant(self):
		self.assertNotIn("glyphs", json.dumps(extract.page_schema(False)))
		cell = extract.page_schema(True)["properties"]["rows"]["items"]["properties"]["cells"]["items"]
		self.assertEqual(cell["required"][:3], ["column", "glyphs", "value"])
		self.assertIs(extract.page_schema(False), extract.PAGE_SCHEMA)


def L(inv, d, amount, page=1, **kw):
	return {
		"page": page,
		"invoice_no": inv,
		"invoice_no_raw": inv,
		"doc_date": date.fromisoformat(d),
		"amount": Decimal(amount),
		"amount_raw": amount,
		"uncertain_fields": [],
		"check_flags": [],
		**kw,
	}


class TestSelect(unittest.TestCase):
	def test_risky(self):
		self.assertTrue(verify.risky("amount", L("19", "2026-01-19", "190")))
		self.assertTrue(verify.risky("amount", L("19", "2026-01-19", "12.5")))
		self.assertFalse(verify.risky("amount", L("19", "2026-01-19", "197")))
		self.assertTrue(verify.risky("doc_date", L("19", "2026-01-15", "197")))
		self.assertFalse(verify.risky("doc_date", L("19", "2026-11-17", "197")))
		self.assertTrue(verify.risky("doc_date", L("19", "2026-11-19", "197")))  # 9 / 4
		self.assertTrue(verify.risky("amount", L("19", "2026-01-19", "317")))  # leading 3
		self.assertTrue(verify.risky("amount", L("19", "2026-01-19", "-217")))
		self.assertFalse(verify.risky("amount", L("19", "2026-01-19", "3")))  # one digit: not off by a third
		self.assertFalse(verify.risky("amount", L("19", "2026-01-19", "617")))
		self.assertFalse(verify.risky("invoice_no", L("99", "2026-11-19", "197")))
		self.assertTrue(verify.risky("invoice_no", L("96", "2026-11-19", "197")))

	def test_flagged_only(self):
		lines = [
			L("91", "2026-11-19", "197", uncertain_fields=["doc_date"]),
			L("92", "2026-11-19", "1970"),
			L("93", "2026-11-19", "197", check_flags=["glyph_value_mismatch"], glyph_mismatch_fields=["amount"]),
			L("94", "2026-11-19", "197", struck=True, uncertain_fields=["amount"]),
		]
		picked = verify.select(lines, "Flagged only", {1: ["amount_outlier"]})
		self.assertEqual(picked, [(0, "doc_date"), (1, "amount"), (2, "amount")])

	def test_flagged_and_risky_and_off(self):
		lines = [L("99", "2026-11-17", "190")]
		self.assertEqual(verify.select(lines, "Flagged + risky"), [(0, "amount")])
		self.assertEqual(verify.select(lines, "Off"), [])


class TestQuestions(unittest.TestCase):
	def test_value_checked_is_never_given(self):
		lines = [L("47", "2026-03-15", "370")]
		order, text = verify.questions(lines, [(0, "amount"), (0, "doc_date")])
		self.assertEqual(order, [(0, ["amount", "doc_date"])])
		joined = "\n".join(text)
		self.assertNotIn("370", joined)
		self.assertNotIn("2026", joined)
		self.assertIn("invoice number reads 47", joined)
		_, text = verify.questions(lines, [(0, "invoice_no")])
		self.assertNotIn("reads 47", text[0])


class _Fake:
	def __init__(self, answer):
		self.answer, self.sent = answer, []

	def send(self, messages, response_schema=None, max_tokens=None):
		self.sent.append(messages[0])
		return {"parsed": {"answers": self.answer(messages[0]["content"])}, "tokens_used": 100}


class TestRun(unittest.TestCase):
	def test_one_call_per_page_and_chunks(self):
		pages = [Image.new("L", (1200, 1600), 255) for _ in range(2)]
		lines = [L(str(40 + k), "2026-03-15", "370", page=1 if k < 25 else 2) for k in range(27)]
		picked = [(i, "amount") for i in range(27)]
		fake = _Fake(lambda prompt: [])
		reader = {"row": None, "model": "m", "timeout": 30}
		with mock.patch("kashef_chat.llm.factory.get_provider", lambda row, model=None, timeout=None: fake):
			got = verify.run(pages, lines, picked, reader, extract.SHAPE_RULES)
		# Page 1: 25 crops in chunks of 10 -> 3 calls; page 2: 1 call.
		self.assertEqual(len(fake.sent), 4)
		self.assertEqual(sorted(len(m["images"]) for m in fake.sent), [2, 5, 10, 10])
		self.assertEqual(got["errors"], [])
		self.assertTrue(all("370" not in m["content"] for m in fake.sent))


class TestDecide(unittest.TestCase):
	def test_agreement_clears_uncertain_only(self):
		lines = [L("47", "2026-03-15", "370", uncertain_fields=["amount"],
			check_flags=["glyph_value_mismatch", "amount_outlier"], glyph_mismatch_fields=["amount"])]
		out = verify.decide(lines, [(0, "amount")], [{"id": "L0", "field": "amount", "found": True, "glyphs": "٣ ٧ •", "value": "370"}])
		self.assertEqual(out["agreed"], [(0, "amount")])
		self.assertEqual(lines[0]["uncertain_fields"], [])
		# No flag goes: the plausibility doubt and the glyph mismatch both stay.
		self.assertEqual(lines[0]["check_flags"], ["glyph_value_mismatch", "amount_outlier"])

	def test_readers_disagreeing_survives_an_agreeing_check(self):
		# Three readers: the vote flag stays though the check agrees with the first.
		lines = [L("40", "2025-12-10", "111", uncertain_fields=["doc_date"], check_flags=["readers_disagree"])]
		disagree = verify.disagree_cells(lines, votes={0: {"doc_date": ["2025-12-10", "2025-12-15", "2025-12-10"]}})
		self.assertEqual(disagree, {0: {"doc_date"}})
		answer = [{"id": "L0", "field": "doc_date", "found": True, "glyphs": "١ ٠ / ١ ٢", "value": "10/12"}]
		out = verify.decide(lines, [(0, "doc_date")], answer, disagree)
		self.assertEqual(out["agreed"], [(0, "doc_date")])
		self.assertIn("readers_disagree", lines[0]["check_flags"])
		self.assertNotIn("verify_disagree", lines[0]["check_flags"])
		# The zoomed value is kept as a third reading for the reviewer.
		self.assertEqual(lines[0]["verify_values"], {"doc_date": "2025-12-10"})

	def test_second_reading_disagreement_is_always_checked(self):
		first = [L("40", "2025-12-10", "111"), L("41", "2025-12-11", "65")]
		second = [L("40", "2025-12-15", "111"), L("41", "2025-12-11", "65")]
		disagree = verify.disagree_cells(first, second)
		self.assertEqual(disagree, {0: {"doc_date"}})
		# Even in "Flagged only", with no flag on the line.
		self.assertEqual(verify.select(first, "Flagged only", {}, disagree), [(0, "doc_date")])
		self.assertEqual(verify.select(first, "Off", {}, disagree), [])

	def test_no_flag_is_ever_removed(self):
		flags = ["readers_disagree", "amount_outlier", "glyph_value_mismatch", "balance_break"]
		lines = [L("47", "2026-03-15", "370", uncertain_fields=["amount", "doc_date"], check_flags=list(flags))]
		picked = [(0, "amount"), (0, "doc_date"), (0, "invoice_no")]
		answers = [
			{"id": "L0", "field": "amount", "found": True, "glyphs": "", "value": "370"},
			{"id": "L0", "field": "doc_date", "found": True, "glyphs": "", "value": "16/3/2026"},
			{"id": "L0", "field": "invoice_no", "found": False, "glyphs": "", "value": ""},
		]
		verify.decide(lines, picked, answers, {0: {"amount"}})
		self.assertTrue(set(flags) <= set(lines[0]["check_flags"]))
		self.assertEqual(lines[0]["uncertain_fields"], ["doc_date"])  # only the agreed cell's

	def test_disagreement_keeps_the_value_and_flags(self):
		lines = [L("47", "2026-03-15", "3700")]
		out = verify.decide(lines, [(0, "amount")], [{"id": "L0", "field": "amount", "found": True, "glyphs": "٣ ٧ •", "value": "370"}])
		self.assertEqual(len(out["disagreed"]), 1)
		self.assertEqual(lines[0]["amount"], Decimal("3700"))
		self.assertIn("verify_disagree", lines[0]["check_flags"])
		self.assertEqual(lines[0]["verify_values"], {"amount": "370.000"})

	def test_date_without_year_and_unread(self):
		lines = [L("47", "2026-03-10", "370"), L("48", "2026-03-11", "65")]
		answers = [
			{"id": "L0", "field": "doc_date", "found": True, "glyphs": "١ ٥ / ٣", "value": "15/3"},
			{"id": "L1", "field": "doc_date", "found": False, "glyphs": "", "value": ""},
		]
		out = verify.decide(lines, [(0, "doc_date"), (1, "doc_date")], answers)
		self.assertEqual(lines[0]["verify_values"], {"doc_date": "2026-03-15"})
		self.assertEqual(out["unread"], [(1, "doc_date")])
		self.assertEqual(lines[1]["check_flags"], [])


class TestPolicy(unittest.TestCase):
	def test_new_doubts_are_reading_doubts(self):
		from kashef_reconciliation.services import match

		self.assertIn("verify_disagree", match.INFO_ON_EXACT_MATCH)
		self.assertIn("glyph_value_mismatch", match.INFO_ON_EXACT_MATCH)
		s = [{**L("47", "2026-03-15", "370", check_flags=["verify_disagree"]), "ref": "s0"}]
		o = [{"ref": "o0", "invoice_no": "47", "doc_date": date(2026, 3, 15), "amount": Decimal("370")}]
		(it,) = match.reconcile(s, o)["items"]
		self.assertFalse(it["needs_review"])  # an exact match confirms the reading, as before
		o[0]["amount"] = Decimal("380")
		(it,) = match.reconcile(s, o)["items"]
		self.assertTrue(it["needs_review"])


if __name__ == "__main__":
	unittest.main()


class TestShiftedSplit(unittest.TestCase):
	def test_half_offset_moves_the_cuts(self):
		image = Image.new("L", (1000, 1600), 255)
		plain = extract.split_parts(image, "split")
		shifted = extract.split_parts(image, "split", offset=0.5)
		self.assertEqual(len(plain), 2)
		self.assertEqual(len(shifted), 3)  # cuts at 1/4 and 3/4
		pad = int(1600 * extract.SPLIT_OVERLAP)
		self.assertEqual([p.height for _, p in shifted], [400 + pad, 800 + 2 * pad, 400 + pad])

	def test_no_offset_is_unchanged(self):
		image = Image.new("L", (1000, 1600), 255)
		self.assertEqual(
			[p.size for _, p in extract.split_parts(image, "split", offset=0.0)],
			[p.size for _, p in extract.split_parts(image, "split")],
		)
