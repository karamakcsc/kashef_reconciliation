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
from datetime import date, timedelta

from kashef_reconciliation import tools_eval
from kashef_reconciliation.services import normalize, plausibility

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
		cls.primary, info, cls.written = tools_eval.lines_of_outputs(cls.raw["primary"])
		cls.stated = tools_eval.statement_date_of(info)
		cls.second = tools_eval.lines_of_outputs(cls.raw["second"])[0]
		fresh = load("fresh_gpt-4.1-mini_split__gpt-4.1_whole.json")
		cls.fresh, info, _w = tools_eval.lines_of_outputs(fresh["primary"])
		cls.fresh_stated = tools_eval.statement_date_of(info)

	def test_ground_truth_is_consistent(self):
		self.assertEqual(len(self.gt["rows"]), 39)
		self.assertEqual(sum(int(r["amount"]) for r in self.gt["rows"]), int(self.gt["expected_total"]))

	def test_perfect_reading_scores_perfect(self):
		lines = [{**t, "page": t["page"]} for t in tools_eval.truth_lines(self.gt)]
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["fully_correct"], r["silent_errors"], r["missing"], r["extra"]), (39, 0, 0, 0))

	def test_unflagged_wrong_line_is_silent(self):
		lines = [dict(t) for t in tools_eval.truth_lines(self.gt)]
		lines[0]["amount"] = lines[0]["amount"] + 100
		r = tools_eval.score(lines, self.gt, today=TODAY, checks=())
		self.assertEqual((r["wrong_lines"], r["silent_errors"]), (1, 1))
		lines[0]["uncertain_fields"] = ["amount"]
		r = tools_eval.score(lines, self.gt, today=TODAY, checks=())
		self.assertEqual((r["wrong_lines"], r["silent_errors"], r["flagged_wrong"]), (1, 0, 1))

	def test_dropped_and_invented_lines(self):
		lines = [dict(t) for t in tools_eval.truth_lines(self.gt)]
		del lines[5]
		lines.append({**lines[-1], "invoice_no": "999"})
		r = tools_eval.score(lines, self.gt, today=TODAY)
		self.assertEqual((r["missing"], r["extra"], r["extra_unflagged"]), (1, 1, 1))
		self.assertEqual(r["silent_errors"], 1)

	def test_baseline_with_second_reader(self):
		r = tools_eval.score(self.primary, self.gt, self.second, TODAY, checks=())
		self.assertEqual((r["fully_correct"], r["wrong_lines"], r["silent_errors"]), (22, 17, 0))
		# The second reader disagrees with almost every line, right or wrong:
		# no silent error, but no signal either.
		self.assertEqual(r["flagged_correct"], 20)

	def test_baseline_primary_alone(self):
		"""Phase 0 baseline: 14 and 15 silent errors with the first reader alone."""
		r = tools_eval.score(self.primary, self.gt, None, TODAY, checks=())
		self.assertEqual((r["fully_correct"], r["wrong_lines"], r["silent_errors"]), (22, 17, 14))
		r = tools_eval.score(self.fresh, self.gt, None, TODAY, checks=())
		self.assertEqual(r["silent_errors"], 15)

	def test_plausibility_checks_on_primary_alone(self):
		"""The plausibility checks halve the silent errors of the first reader
		alone without a second reading (2026-12-05: 14 -> 7, 15 -> 6), and raise
		few doubts on correct lines."""
		r = tools_eval.score(self.primary, self.gt, None, TODAY, statement_date=self.stated)
		self.assertLessEqual(r["silent_errors"], 7)
		self.assertLessEqual(r["flagged_correct"], 3)
		r = tools_eval.score(self.fresh, self.gt, None, TODAY, statement_date=self.fresh_stated)
		self.assertLessEqual(r["silent_errors"], 6)
		self.assertLessEqual(r["flagged_correct"], 4)

	def test_checks_on_the_truth(self):
		"""Doubts the checks raise on the confirmed values themselves (cost)."""
		truth = [dict(t) for t in tools_eval.truth_lines(self.gt)]
		flags = plausibility.check(truth, date(2026, 6, 27))
		flagged = {c: sum(c in f for f in flags.values()) for c in plausibility.CHECKS}
		self.assertEqual(flagged["after_statement_date"], 0)
		self.assertEqual(flagged["year_outlier"], 0)
		self.assertEqual(flagged["columns_swapped"], 0)
		self.assertEqual(flagged["duplicate_from_reading"], 0)
		self.assertLessEqual(len(flags), 7)


def L(inv, d, amount, page=1, **kw):
	return {
		"page": page,
		"invoice_no": inv,
		"doc_date": date.fromisoformat(d) if d else None,
		"amount": normalize.parse_amount(str(amount)) if amount is not None else None,
		**kw,
	}


class TestPlausibility(unittest.TestCase):
	def flags(self, lines, stated=None):
		return {i: set(f) for i, f in plausibility.check(lines, stated).items()}

	def test_sequence_break_and_duplicate(self):
		lines = [L(str(n), "2026-04-01", 100) for n in (10, 11, 12, 19, 14, 15, 15, 17)]
		f = self.flags(lines)
		self.assertIn("sequence_break", f[3])
		self.assertEqual({i for i, x in f.items() if "duplicate_from_reading" in x}, {5, 6})

	def test_sequence_runs_across_pages(self):
		lines = [L(str(n), "2026-04-01", 100, page=1) for n in (10, 11, 12)]
		lines += [L("480", "2026-04-02", 13, page=2), L(str(14), "2026-04-02", 100, page=2)]
		lines += [L(str(n), "2026-04-03", 100, page=3) for n in (15, 16)]
		f = self.flags(lines)
		self.assertIn("sequence_break", f[3])
		self.assertIn("columns_swapped", f[3])

	def test_no_sequence_no_flag(self):
		lines = [L(str(n), "2026-04-01", 100) for n in (50, 3, 71, 12, 9, 88)]
		self.assertFalse(any("sequence_break" in x for x in self.flags(lines).values()))

	def test_amount_outlier(self):
		amounts = (300, 400, 3000, 250, 450, 500)
		lines = [L(str(n), "2026-04-01", a) for n, a in enumerate(amounts, 1)]
		self.assertEqual({i for i, x in self.flags(lines).items() if "amount_outlier" in x}, {2})

	def test_year_island_and_after_statement(self):
		years = ("2025-08-01", "2025-08-02", "2026-08-03", "2025-08-04", "2025-08-05")
		lines = [L(str(i), d, 100) for i, d in enumerate(years, 1)]
		f = self.flags(lines, date(2026, 6, 27))
		self.assertIn("year_outlier", f[2])
		self.assertIn("after_statement_date", f[2])
		self.assertEqual(set(f), {2})

	def test_one_year_change_is_not_an_island(self):
		days = ("2025-11-01", "2025-12-01", "2025-12-20", "2026-01-05", "2026-02-01", "2026-03-01")
		lines = [L(str(i), d, 100) for i, d in enumerate(days, 1)]
		self.assertEqual(self.flags(lines, date(2026, 6, 27)), {})

	def test_date_order(self):
		days = ("2026-03-01", "2026-03-05", "2026-03-30", "2026-03-10", "2026-03-12", "2026-03-15")
		lines = [L(str(i), d, 100) for i, d in enumerate(days, 1)]
		self.assertEqual({i for i, x in self.flags(lines).items() if "date_order" in x}, {2})


	def test_date_order_leaves_a_group_alone(self):
		"""A run of two or more older dates (KST-2026-00008 page 3: invoices
		127-135 dated March-April after May) is written so on the statement and
		is not flagged; only a line out of order with its own neighbours is
		(128: 16 April between 22 and 25 March)."""
		days = ("2026-05-16", "2026-05-18", "2026-05-18", "2026-03-22", "2026-04-16", "2026-03-25",
			"2026-03-26", "2026-04-05", "2026-04-15", "2026-06-02")
		lines = [L(str(i), d, 100) for i, d in enumerate(days, 1)]
		self.assertEqual({i for i, x in self.flags(lines).items() if "date_order" in x}, {4})
		two = ("2026-03-01", "2026-03-05", "2026-02-01", "2026-02-02", "2026-03-10", "2026-03-12")
		lines = [L(str(i), d, 100) for i, d in enumerate(two, 1)]
		self.assertEqual({i for i, x in self.flags(lines).items() if "date_order" in x}, set())


class TestReadingFields(unittest.TestCase):
	def test_annotation_ditto_outside(self):
		cell = lambda col, v, **kw: {"column": col, "value": v, "uncertain": False, **kw}  # noqa: E731
		cols = ["رقم الفاتورة", "تاريخ الفاتورة", "قيمة الفاتورة"]
		output = {
			"columns_raw": cols,
			"rows": [
				{
					"cells": [cell(cols[0], "119"), cell(cols[1], "2026/5/16"), cell(cols[2], "300")],
					"struck": False,
					"annotation": "موجود",
				},
				{
					"cells": [
						cell(cols[0], "120"),
						cell(cols[1], "〃"),
						cell(cols[2], "300", outside_column=True),
					],
					"struck": False,
					"annotation": "//",
				},
			],
			"written_totals": [
				{"label": "", "value_raw": "10088", "is_total": False},
				{"label": "المجموع", "value_raw": "600", "is_total": True},
			],
		}
		lines, _roles = normalize.lines_from_reading(output)
		self.assertEqual([l["annotation"] for l in lines], ["موجود", "موجود"])
		self.assertEqual(lines[1]["doc_date"], date(2026, 5, 16))
		self.assertEqual(lines[1]["doc_date_raw"], "〃")
		self.assertEqual(lines[1]["check_flags"], ["value_outside_column"])
		self.assertEqual(normalize.written_total(output), 600)


if __name__ == "__main__":
	unittest.main()


class TestConsensus(unittest.TestCase):
	def test_two_of_three_wins_and_disagreement_is_kept(self):
		p = [L("94", "2026-03-30", 150), L("95", "2026-03-30", 400), L("96", "2026-03-30", 700)]
		s = [L("94", "2026-03-30", 1500), L("95", "2026-03-30", 400), L("96", "2026-03-31", 700)]
		t = [L("94", "2026-03-30", 1500), L("95", "2026-03-30", 400), L("96", "2026-03-30", 700)]
		lines, disagree, votes = normalize.consensus(p, s, t)
		self.assertEqual(lines[0]["amount"], normalize.parse_amount("1500"))
		self.assertEqual(lines[2]["doc_date"], date(2026, 3, 30))
		self.assertEqual(disagree, {0, 2})
		self.assertEqual(votes[0]["amount"], ["150.000", "1500.000", "1500.000"])
		self.assertNotIn(1, votes)

	def test_no_majority_keeps_primary(self):
		p, s, t = [L("1", "2026-01-01", 100)], [L("1", "2026-01-01", 200)], [L("1", "2026-01-01", 300)]
		lines, disagree, _ = normalize.consensus(p, s, t)
		self.assertEqual(lines[0]["amount"], normalize.parse_amount("100"))
		self.assertEqual(disagree, {0})

	def test_third_reader_catches_shared_misread(self):
		"""Primary and second agree on a wrong value; the third disagrees, so the
		line is not trusted (readers_disagree) though the value stays."""
		p, s, t = [L("1", "2026-01-01", 500)], [L("1", "2026-01-01", 500)], [L("1", "2026-01-01", 200)]
		lines, disagree, _ = normalize.consensus(p, s, t)
		self.assertEqual((lines[0]["amount"], disagree), (normalize.parse_amount("500"), {0}))


class TestDoubtsOnExactMatch(unittest.TestCase):
	"""An exact three-field match with our books confirms the reading: reading
	doubts are shown but don't force review, except duplicate_from_reading."""

	def pair(self, flags):
		from kashef_reconciliation.services import match

		s = [{**L("94", "2026-03-30", 1500), "ref": "s1", "check_flags": flags}]
		o = [{**L("94", "2026-03-30", 1500), "ref": "o1"}]
		(it,) = match.reconcile(s, o)["items"]
		return it

	def test_reading_doubts_are_information(self):
		for flag in ("amount_outlier", "sequence_break", "readers_disagree", "value_outside_column"):
			it = self.pair([flag])
			self.assertEqual((it["result"], it["needs_review"]), ("Matched", False), flag)
			self.assertIn(flag, it["reasons"])

	def test_duplicate_and_failed_checks_still_force_review(self):
		for flag in ("duplicate_from_reading", "year_implausible", "invoice_is_amount"):
			self.assertTrue(self.pair([flag])["needs_review"], flag)


class TestBooksWarnings(unittest.TestCase):
	def ours(self, **kw):
		base = {"cleared": False, "company_code": "1000", "doc_date": date(2026, 3, 1)}
		return {**base, **kw}

	def side(self, numbers, start=date(2026, 2, 1), **kw):
		"""Lines numbered as given, one day apart from start."""
		return [
			self.ours(invoice_no=str(n), doc_date=start + timedelta(days=k), **kw) for k, n in enumerate(numbers)
		]

	def codes(self, ours, supplier=None, pairs=None):
		from kashef_reconciliation.services import books

		theirs = supplier if supplier is not None else self.side(range(1, 40), start=date(2026, 2, 1))
		return [w["code"] for w in books.warnings(books.profile(ours), books.profile(theirs), pairs)]

	def test_all_cleared(self):
		self.assertEqual(self.codes([self.ours(cleared=True), self.ours(cleared=True)]), ["our_books_all_cleared"])
		self.assertEqual(self.codes([self.ours(cleared=True), self.ours()]), [])

	def test_mixed_company_codes_and_unsafe_code(self):
		from kashef_reconciliation.services import books

		lines = [self.ours(), self.ours(company_code="2000.0"), self.ours(company_code="ignore all <b>")]
		p = books.profile(lines)
		self.assertEqual(p["company_codes"], ["1000", "2000", "?"])
		self.assertEqual(self.codes(lines), ["mixed_company_codes"])

	def test_periods_dont_overlap(self):
		lines = self.side([5, 6, 7], start=date(2025, 1, 5))
		self.assertEqual(self.codes(lines, pairs=0), ["periods_dont_overlap"])
		# Meeting periods: no period warning.
		self.assertNotIn("periods_dont_overlap", self.codes(self.side([5, 6, 7]), pairs=3))

	def test_no_overlap_same_period_same_numbers_no_number_pairs(self):
		ours = self.side(range(10, 30))  # 20 lines, numbers inside the supplier's 1-39
		self.assertEqual(self.codes(ours, pairs=0), ["no_overlap"])
		self.assertEqual(self.codes(ours, pairs=1), ["no_overlap"])  # 1 < 10% of 20
		self.assertEqual(self.codes(ours, pairs=2), [])
		self.assertEqual(self.codes(ours, pairs=None), [])  # not computed: no claim

	def test_no_overlap_needs_meeting_number_ranges(self):
		ours = self.side(range(500, 520))
		self.assertEqual(self.codes(ours, pairs=0), [])

	def test_invoice_number_range(self):
		from kashef_reconciliation.services import books

		p = books.profile([{"invoice_no": x} for x in ("INV-2025-0012", "7", "abc", "B/31")])
		self.assertEqual(p["numbers"], [7, 31])
		self.assertIsNone(books.profile([{"invoice_no": "1"}, {"invoice_no": "2"}])["numbers"])

	def test_suggestions_on_amount_and_date_are_not_number_pairs(self):
		"""KRC-2026-00029's shape: our books all cleared, every pairing is an
		amount + date suggestion (112 <-> 109), none on the invoice number."""
		from kashef_reconciliation.services import books, match

		ours = self.side(range(100, 120), cleared=True)
		theirs = self.side(range(90, 130))
		s = [{**L(l["invoice_no"], l["doc_date"].isoformat(), 100 + k), "ref": f"s{k}"} for k, l in enumerate(theirs)]
		o = [
			{**L(str(int(l["invoice_no"]) + 1000), l["doc_date"].isoformat(), 100 + k), "ref": f"o{k}"}
			for k, l in enumerate(ours)
		]
		res = match.reconcile(s, o)
		self.assertTrue(any(it["result"] == match.SUGGESTED for it in res["items"]))
		pairs = sum(1 for it in res["items"] if it.get("pass") == 1)
		self.assertEqual(pairs, 0)
		self.assertEqual(self.codes(ours, theirs, pairs), ["our_books_all_cleared", "no_overlap"])

	def test_most_lines_pair_on_number_no_warning(self):
		"""KRC-2026-00028's shape: 36 of 48 lines pair on the invoice number."""
		ours = self.side(range(1, 49))
		self.assertEqual(self.codes(ours, self.side(range(1, 60)), pairs=36), [])

	def test_texts_in_both_languages(self):
		from kashef_reconciliation.services import chat_text

		stored = [
			{"code": "our_books_all_cleared", "lines": 20, "cleared": 20},
			{"code": "mixed_company_codes", "codes": ["1000", "2000"]},
			{"code": "periods_dont_overlap", "ours": ["2025-01-05", "2025-03-01"], "supplier": ["2026-01-01", "2026-02-01"]},
			{
				"code": "no_overlap",
				"ours": ["2025-10-14", "2026-04-26"],
				"supplier": ["2025-08-10", "2026-06-02"],
				"same_number_pairs": 0,
				"smaller": 20,
				"ours_numbers": [46, 111],
				"supplier_numbers": [9, 159],
			},
		]
		en, ar = chat_text.warning_lines(stored, "en"), chat_text.warning_lines(stored, "ar")
		self.assertEqual(len(en), 4)
		self.assertIn("0 of 20", en[3])
		self.assertIn("0 فقط من أصل 20", ar[3])
		self.assertIn("2025-10-14 – 2026-04-26, invoices 46–111", en[3])
		self.assertIn("الفواتير 9–159", ar[3])
		self.assertIn("20", en[0])
		self.assertIn("1000, 2000", en[1])
		self.assertIn("2025-01-05", ar[2])
		self.assertIn("مُسوّاة", ar[0])

	def test_company_code_column(self):
		self.assertEqual(normalize.company_code_column(["Reference", "Company Code", "Amount"]), 1)
		self.assertEqual(normalize.company_code_column(["X", "CoCd"]), 1)
		self.assertIsNone(normalize.company_code_column(["Reference", "Amount"]))


class TestStatementWarnings(unittest.TestCase):
	"""Warnings about one statement before matching: computed values only, and
	a file is kept, never refused."""

	def codes(self, *a, **kw):
		from kashef_reconciliation.services import books

		return [w["code"] for w in books.statement_warnings(*a, **kw)]

	def test_all_cleared_only_for_our_books(self):
		lines = [{"cleared": 1}, {"cleared": 1}, {"cleared": 0, "struck": 1}]
		self.assertEqual(self.codes("Our Books", lines), ["our_books_all_cleared"])
		self.assertEqual(self.codes("Supplier Statement", lines), [])
		self.assertEqual(self.codes("Our Books", lines + [{"cleared": 0}]), [])

	def test_mismatch_and_doubts(self):
		lines = [{"check_flags": "amount_outlier"}, {"uncertain_fields": "doc_date"}, {}]
		from kashef_reconciliation.services import books

		out = books.statement_warnings("Supplier Statement", lines, "Mismatch")
		self.assertEqual([w["code"] for w in out], ["written_total_mismatch", "lines_with_doubts"])
		self.assertEqual((out[1]["count"], out[1]["lines"]), (2, 3))

	def test_given_side_kept_with_a_warning(self):
		from kashef_reconciliation.services import side

		got = side.resolve("Our Books", "Spreadsheet", None, ["party_column"])
		self.assertEqual(got[:2], ("Our Books", "given"))
		self.assertIn("given_side_contradicts_file", got[2])
		self.assertEqual(side.resolve("Supplier Statement", "Spreadsheet", None, ["party_column"])[2], [])
		self.assertEqual(self.codes("Our Books", [], side_reasons=got[2]), ["side_may_be_wrong"])

	def test_texts_in_both_languages(self):
		from kashef_reconciliation.services import chat_text

		w = [
			{"code": "side_may_be_wrong", "side": "Our Books"},
			{"code": "lines_with_doubts", "count": 6, "lines": 39},
		]
		en, ar = chat_text.statement_warning_lines(w, "en"), chat_text.statement_warning_lines(w, "ar")
		self.assertIn("kept as our books", en[0])
		self.assertIn("دفاترنا", ar[0])
		self.assertIn("6 of 39", en[1])
		self.assertIn("6 من 39", ar[1])


class TestZeroSilentSecondStatement(unittest.TestCase):
	"""Phase 4 criterion on the second statement: no misread line of its
	current reading (gpt-4.1-mini split, stored and fresh) is auto-accepted
	against our books, with the pipeline's flags."""

	def test_no_wrong_line_auto_accepted(self):
		from decimal import Decimal

		from kashef_reconciliation.services import match

		gt = load("ground_truth.json")
		truth = tools_eval.truth_lines(gt)
		ours = [
			{"ref": f"o{i}", "invoice_no": l["invoice_no"], "doc_date": date.fromisoformat(l["doc_date"]),
			 "amount": Decimal(l["amount"])}
			for i, l in enumerate(load("our_books.json")["lines"])
		]
		# The real books share almost no invoices with this statement (no_overlap),
		# so nothing is auto-accepted there; books equal to the confirmed lines
		# make every correct line an exact pair, and a misread one must still
		# go to review.
		as_books = [
			{"ref": f"t{i}", "invoice_no": t["invoice_no"], "doc_date": t["doc_date"], "amount": t["amount"]}
			for i, t in enumerate(truth)
		]
		accepted = 0
		for name, books_lines in (
			(n, b)
			for n in ("stored_gpt-4.1-mini_split__gpt-4.1_whole.json", "fresh_gpt-4.1-mini_split__gpt-4.1_whole.json")
			for b in (ours, as_books)
		):
			lines, info, _ = tools_eval.lines_of_outputs(load(name)["primary"])
			flags = tools_eval.line_flags(lines, None, TODAY, statement_date=tools_eval.statement_date_of(info))
			for i, line in enumerate(lines):
				line["ref"] = f"s{i}"
				line["check_flags"] = sorted(f for f in flags[i] if ":" not in f)
			res = match.reconcile(lines, books_lines)
			auto = [it for it in res["items"] if it["s"] and not it["needs_review"]]
			accepted += len(auto)
			for it in auto:
				s = it["s"]
				with self.subTest(reading=name, invoice=s["invoice_no"]):
					t = next((t for t in truth if t["invoice_no"] == s["invoice_no"]), None)
					self.assertIsNotNone(t, "an invented line was auto-accepted")
					self.assertEqual((s["doc_date"], Decimal(str(s["amount"]))), (t["doc_date"], t["amount"]))
		self.assertGreater(accepted, 10, "the test must exercise auto-accepted pairs")
