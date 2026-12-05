"""Pure tests of the closed check (services/closed_check.py), the cells the
value checks point the zoomed check at, and the ÷10 / ×10 help of the Correct
dialog. Invented values."""

import os
import shutil
import subprocess
import unittest

import numpy as np

from kashef_reconciliation.services import closed_check as cc
from kashef_reconciliation.services import normalize, verify


def line(amount="140", date="2025/12/15", **kw):
	return {
		"page": 1,
		"amount_raw": amount,
		"amount": normalize.parse_amount(amount),
		"doc_date_raw": date,
		"doc_date": normalize.parse_date(date),
		**kw,
	}


def amount_answer(i, dots, comma=False, found=True):
	return {"id": cc.cell_id(i, "amount"), "kind": "amount", "found": found, "trailing_dots": dots,
	        "decimal_comma": comma, "day": [], "month": []}  # fmt: skip


def date_answer(i, month, day):
	return {"id": cc.cell_id(i, "doc_date"), "kind": "date", "found": True, "trailing_dots": -1,
	        "decimal_comma": False, "day": day, "month": month}  # fmt: skip


class TestSelection(unittest.TestCase):
	def test_targets_are_narrow(self):
		self.assertTrue(cc.is_target("amount", line("140")))
		self.assertTrue(cc.is_target("amount", line("1500,25")))
		self.assertFalse(cc.is_target("amount", line("147")))
		self.assertTrue(cc.is_target("doc_date", line(date="2025/12/15")))
		self.assertTrue(cc.is_target("doc_date", line(date="2025/10/7")))
		self.assertFalse(cc.is_target("doc_date", line(date="2026/12/17")))

	def test_cells_the_shape_check_doubts_join_and_unlocated_cells_drop(self):
		lines = [line("147", "2026/12/17"), line("147", "2026/12/17"), line("140", "2026/12/17")]
		cells = {(0, "amount"): {"crop": None}, (1, "amount"): {"crop": None}, (2, "amount"): None}
		shape = {1: {"amount": {"status": "mismatch"}}}
		self.assertEqual(cc.targets(lines, cells, shape), [(1, "amount")])
		self.assertEqual(cc.share(lines, [(1, "amount")]), round(1 / 6, 3))


class TestDecision(unittest.TestCase):
	def test_agreement_clears_nothing(self):
		lines = [line("140", check_flags=["amount_outlier"], uncertain_fields=["amount"])]
		out = cc.decide(lines, [(0, "amount")], [amount_answer(0, 1)])
		self.assertEqual(out["agree"], [(0, "amount")])
		self.assertEqual(lines[0]["check_flags"], ["amount_outlier"])
		self.assertEqual(lines[0]["uncertain_fields"], ["amount"])

	def test_disagreement_is_a_doubt_with_a_suggestion_and_keeps_the_value(self):
		lines = [line("1400")]
		out = cc.decide(lines, [(0, "amount")], [amount_answer(0, 1)])
		self.assertEqual(out["disagree"], [(0, "amount")])
		self.assertIn("closed_check_disagree", lines[0]["check_flags"])
		self.assertEqual(out["suggestions"][(0, "amount")]["suggest"], "140")
		self.assertFalse(out["suggestions"][(0, "amount")]["with_shape"])
		self.assertEqual(lines[0]["amount"], normalize.parse_amount("1400"))

	def test_agreeing_with_the_shape_check_against_the_reading_is_said(self):
		lines = [line("1400")]
		shape = {0: {"amount": {"status": "mismatch", "code": "zero_count_mismatch", "suggest": "140"}}}
		out = cc.decide(lines, [(0, "amount")], [amount_answer(0, 1)], shape)
		self.assertTrue(out["suggestions"][(0, "amount")]["with_shape"])

	def test_a_round_mark_read_as_zero_in_the_day(self):
		lines = [line(date="2025/12/10")]
		out = cc.decide(lines, [(0, "doc_date")], [date_answer(0, ["other", "other"], ["other", "round_five"])])
		self.assertEqual(out["suggestions"][(0, "doc_date")]["suggest"], "2025/12/15")
		shape = {0: {"doc_date": {"status": "mismatch", "code": "loop_dot_mismatch", "suggest": {"day": "15"}}}}
		lines = [line(date="2025/12/10")]
		out = cc.decide(lines, [(0, "doc_date")], [date_answer(0, ["other", "other"], ["other", "round_five"])], shape)
		self.assertTrue(out["suggestions"][(0, "doc_date")]["with_shape"])

	def test_a_dot_read_as_five(self):
		verdict, suggest, _why = cc.judge("doc_date", line(date="2025/5/3"), date_answer(0, ["dot_zero"], ["other"]))
		self.assertEqual((verdict, suggest), ("disagree", "2025/0/3"))

	def test_an_answer_that_doesnt_fit_says_nothing(self):
		self.assertEqual(cc.judge("doc_date", line(), date_answer(0, ["other"], ["other"]))[0], "unread")
		self.assertEqual(cc.judge("amount", line(), amount_answer(0, 7))[0], "unread")
		self.assertEqual(cc.judge("amount", line(), amount_answer(0, 1, found=False))[0], "unread")
		self.assertEqual(cc.judge("amount", line(), None)[0], "unread")

	def test_a_decimal_comma_disagreeing(self):
		verdict, suggest, _ = cc.judge("amount", line("140"), amount_answer(0, 1, comma=True))
		self.assertEqual((verdict, suggest), ("disagree", None))


class TestRequest(unittest.TestCase):
	def test_the_value_read_is_never_sent(self):
		lines = [line("98760", "2031/10/25")]
		crop = np.full((30, 60), 255, np.uint8)
		crop[10:20, 10:50] = 0
		cells = {(0, "amount"): {"crop": crop}, (0, "doc_date"): {"crop": crop}}
		jobs = cc.jobs(lines, cells, [(0, "amount"), (0, "doc_date")])
		self.assertEqual(len(jobs), 1)
		_page, prompt, jpegs = jobs[0]
		self.assertEqual(len(jpegs), 2)
		for read in ("98760", "9876", "2031", "10/25", "25"):
			self.assertNotIn(read, prompt)

	def test_crops_are_enlarged(self):
		crop = np.full((30, 60), 255, np.uint8)
		img = cc.crop_image({"crop": crop})
		self.assertGreaterEqual(img.height, 3 * 30)


class TestCellsForTheZoomedCheck(unittest.TestCase):
	def test_value_check_doubts_point_at_their_cell(self):
		l = line(check_flags=["closed_check_disagree"], flag_fields={"closed_check_disagree": ["doc_date"]})
		self.assertEqual(verify.flagged_fields(l), {"doc_date"})
		self.assertEqual(verify.flagged_fields(line(check_flags=["zero_count_mismatch"])), {"amount"})
		self.assertEqual(verify.flagged_fields(line(check_flags=["loop_dot_mismatch"])), {"doc_date"})
		picked = verify.select([line(check_flags=["zero_count_mismatch"])], "Flagged only")
		self.assertEqual(picked, [(0, "amount")])


JS = os.path.join(
	os.path.dirname(os.path.dirname(__file__)), "kashef_reconciliation", "doctype", "kashef_reconciliation", "kashef_reconciliation.js"
)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestScaleHint(unittest.TestCase):
	"""scale_hint() of the Correct dialog, run with node."""

	def hint(self, row):
		import json
		import re

		src = open(JS, encoding="utf-8").read()
		fn = re.search(r"function scale_hint\(row\) \{.*?\n\}\n", src, re.S).group(0)
		script = f"const flt = (v) => parseFloat(v) || 0;\n{fn}\nconsole.log(JSON.stringify(scale_hint({json.dumps(row)})));"
		out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
		return json.loads(out)

	def row(self, s, o, s_inv="77", o_inv="77"):
		return {"supplier_line_ref": "a", "our_line_ref": "b", "s_invoice_no": s_inv, "o_invoice_no": o_inv,
		        "s_amount": s, "o_amount": o}  # fmt: skip

	def test_factors(self):
		self.assertEqual(self.hint(self.row(1400, 140)), {"label": "÷10", "value": 140})
		self.assertEqual(self.hint(self.row(150, 1500)), {"label": "×10", "value": 1500})
		self.assertEqual(self.hint(self.row(30000, 300))["label"], "÷100")
		self.assertEqual(self.hint(self.row(3, 300))["label"], "×100")

	def test_no_hint_without_the_same_invoice_or_an_exact_factor(self):
		self.assertIsNone(self.hint(self.row(1400, 140, o_inv="78")))
		self.assertIsNone(self.hint(self.row(1401, 140)))
		self.assertIsNone(self.hint(self.row(140, 140)))
		self.assertIsNone(self.hint({**self.row(1400, 140), "our_line_ref": None}))
