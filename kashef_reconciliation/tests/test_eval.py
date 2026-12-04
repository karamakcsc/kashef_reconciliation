"""The reading-evaluation scorer (tools_eval.score) on an anonymized reading
of a 3-page handwritten statement. No site, no API call:

    ../../env/bin/python -m unittest kashef_reconciliation.tests.test_eval -v

Fixtures (tests/fixtures/handwritten_3p/): ground_truth.json (39 rows confirmed
by a person; invoice numbers, dates and amounts only) and two readings of the
same file by the 2026-12 default setup (gpt-4.1-mini split + gpt-4.1 whole),
header and remarks removed. The ground truth is for measurement only.
"""

import json
import os
import unittest
from datetime import date

from kashef_reconciliation import tools_eval

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "handwritten_3p")
TODAY = date(2026, 12, 5)


def load(name):
	with open(os.path.join(FIX, name), encoding="utf-8") as fh:
		return json.load(fh)


class TestEvalScorer(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.gt = load("ground_truth.json")
		cls.raw = load("stored_gpt-4.1-mini_split__gpt-4.1_whole.json")
		cls.primary, _info, cls.written = tools_eval.lines_of_outputs(cls.raw["primary"])
		cls.second = tools_eval.lines_of_outputs(cls.raw["second"])[0]

	def test_ground_truth_is_consistent(self):
		self.assertEqual(len(self.gt["rows"]), 39)
		self.assertEqual(sum(int(r["amount"]) for r in self.gt["rows"]), int(self.gt["expected_total"]))

	def test_perfect_reading_scores_perfect(self):
		lines = [{**t, "page": t["page"]} for t in tools_eval.truth_lines(self.gt)]
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["fully_correct"], r["silent_errors"], r["missing"], r["extra"]), (39, 0, 0, 0))

	def test_unflagged_wrong_line_is_silent(self):
		lines = [dict(t) for t in tools_eval.truth_lines(self.gt)]
		lines[0]["amount"] = lines[0]["amount"] * 10
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["wrong_lines"], r["silent_errors"]), (1, 1))
		lines[0]["uncertain_fields"] = ["amount"]
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["wrong_lines"], r["silent_errors"], r["flagged_wrong"]), (1, 0, 1))

	def test_dropped_and_invented_lines(self):
		lines = [dict(t) for t in tools_eval.truth_lines(self.gt)]
		del lines[5]
		lines.append({**lines[-1], "invoice_no": "999"})
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["missing"], r["extra"], r["extra_unflagged"]), (1, 1, 1))
		self.assertEqual(r["silent_errors"], 1)

	def test_baseline_with_second_reader(self):
		r = tools_eval.score(self.primary, self.gt, self.second, TODAY)
		self.assertEqual((r["fully_correct"], r["wrong_lines"], r["silent_errors"]), (22, 17, 0))
		# The second reader disagrees with almost every line, right or wrong:
		# no silent error, but no signal either.
		self.assertEqual(r["flagged_correct"], 20)

	def test_baseline_primary_alone(self):
		r = tools_eval.score(self.primary, self.gt, None, TODAY)
		self.assertEqual((r["fully_correct"], r["wrong_lines"], r["silent_errors"]), (22, 17, 14))


if __name__ == "__main__":
	unittest.main()
