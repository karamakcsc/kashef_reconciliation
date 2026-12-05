"""Pure tests of the measurement resume helpers (tools_eval_resume)."""

import unittest

from kashef_reconciliation import tools_eval_resume as t


class TestResumeHelpers(unittest.TestCase):
	def test_stored_readings_are_not_read_again(self):
		setups = [{"label": "a X"}]
		self.assertEqual(t.missing({"a X #1"}, setups, 3, 1), (2, 2))
		self.assertIsNone(t.missing({"a X #1", "a X #2"}, setups, 2, 1))
		self.assertEqual(t.missing(set(), setups, 2, 1), (1, 2))

	def test_a_group_counts_as_read_only_when_all_its_setups_are(self):
		setups = [{"label": "c X"}, {"label": "d Y"}]
		self.assertEqual(t.missing({"c X #1"}, setups, 2, 1), (2, 1))

	def test_renumber(self):
		self.assertEqual(t.renumber("a X #1", 2), "a X #2")
		self.assertEqual(t.renumber("a X", 2), "a X")

	def test_shared_reading_counted_once(self):
		setups = [{"label": "c X", "primary": {"m": 1}}, {"label": "d Y", "primary": {"m": 1}, "verify": "v"}]
		res = [
			{"label": "c X #1", "cost_usd": 0.10},
			{"label": "d Y #1", "cost_usd": 0.13},
			{"label": "c X #2", "cost_usd": 0.11},
			{"label": "d Y #2", "cost_usd": 0.12},
		]
		self.assertAlmostEqual(t.new_money(res, setups), 0.10 + 0.03 + 0.11 + 0.01)

	def test_plan_has_three_baselines(self):
		setups, repeats, start = t.reading_quality_groups()[0]
		self.assertEqual((repeats, start), (3, 1))
