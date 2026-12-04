"""Pure-Python tests for services/normalize.py and services/match.py on the
Phase 0 fixtures. No site needed:

    cd apps/kashef_reconciliation   # from the bench root
    ../../env/bin/python -m unittest kashef_reconciliation.tests.test_normalize_match -v

Fixtures (tests/fixtures/): ground_truth.json (the 22 handwritten rows, as
confirmed by a person on 2026-11-04; anonymized), sap_fbl1n_sample.xlsx (the SAP export),
readings/*.json (the 12 Phase 0 model readings, header anonymized, gpt-4.1-mini and gpt-4.1,
whole page and split).
"""

import glob
import json
import os
import unittest
from datetime import date
from decimal import Decimal
from typing import ClassVar

import openpyxl

from kashef_reconciliation.services import chat_text, company, match, normalize, rowsync, side

HERE = os.path.dirname(__file__)
# Anonymized fixtures by default; KASHEF_RECON_FIXTURES points at real samples
# kept outside the repo (same file names), see README "Tests".
FIX = os.environ.get("KASHEF_RECON_FIXTURES") or os.path.join(HERE, "fixtures")
APP = os.path.dirname(HERE)
TODAY = date(2026, 11, 4)


def load_json(path):
	with open(path) as fh:
		return json.load(fh)


def sap_profile():
	fixture = load_json(os.path.join(APP, "fixtures", "kashef_statement_format.json"))[0]
	return {**fixture, "column_map": json.loads(fixture["column_map"])}


def our_lines():
	workbook = openpyxl.load_workbook(
		os.path.join(FIX, "sap_fbl1n_sample.xlsx"), read_only=True, data_only=True
	)
	rows = list(workbook.worksheets[0].iter_rows(values_only=True))
	workbook.close()
	lines, info = normalize.sheet_lines(rows, sap_profile())
	for i, line in enumerate(lines):
		line["ref"] = f"o{i}"
	return lines, info


def ground_truth(row18="140.1"):
	gt = load_json(os.path.join(FIX, "ground_truth.json"))["rows"]
	lines = []
	for r in gt:
		lines.append(
			{
				"ref": f"s{r['n']}",
				"n": r["n"],
				"invoice_no": normalize.parse_invoice(r["invoice_no"]),
				"doc_date": normalize.parse_date(r["date"]),
				"amount": normalize.parse_amount(row18 if r["n"] == 18 else r["amount"]),
				"accept": {normalize.parse_amount(a) for a in r.get("amount_accept", [r["amount"]])},
			}
		)
	return lines


def reading_lines(path):
	rec = load_json(path)
	lines, _ = normalize.lines_from_reading(rec["output"])
	if rec["mode"] == "split":
		lines, _ = normalize.dedup_overlap(lines)
	for i, line in enumerate(lines):
		line["ref"] = f"r{i}"
		if normalize.year_implausible(line["doc_date"], TODAY):
			line["check_flags"] = ["year_implausible"]
	return rec, lines


class TestNormalize(unittest.TestCase):
	def test_amounts(self):
		self.assertEqual(normalize.parse_amount("٢٩٧,٥٠"), Decimal("297.500"))
		self.assertEqual(normalize.parse_amount("414,60"), Decimal("414.600"))
		self.assertEqual(normalize.parse_amount("1,401"), Decimal("1401.000"))
		self.assertEqual(normalize.parse_amount("4,125.20"), Decimal("4125.200"))
		self.assertEqual(normalize.parse_amount(-297.05), Decimal("-297.050"))
		self.assertIsNone(normalize.parse_amount(""))

	def test_dates_and_invoices(self):
		self.assertEqual(normalize.parse_date("٢٣/٢/٢٠٢٦"), date(2026, 2, 23))
		self.assertEqual(normalize.parse_date("2023/3/3"), date(2023, 3, 3))
		self.assertIsNone(normalize.parse_date("31/2/2026"))
		self.assertEqual(normalize.parse_invoice("EIN00068", r"^EIN0*(\d+)$"), "68")
		self.assertEqual(normalize.parse_invoice("١٠٨"), "108")

	def test_sap_profile(self):
		lines, info = our_lines()
		self.assertEqual(len(lines), 16)
		self.assertEqual(info["total_row"], Decimal("2938.050"))
		self.assertTrue(info["total_check"])
		self.assertEqual(normalize.header_signature(info["headers"]), sap_profile()["header_signature"])
		by_no = {l["invoice_no"]: l for l in lines}
		self.assertEqual(by_no["56"]["amount"], Decimal("297.050"))
		self.assertEqual(by_no["104"]["doc_date"], date(2026, 3, 31))
		self.assertTrue(all(l["cleared"] for l in lines))

	def test_roles_survive_label_shift(self):
		# gpt-4.1-mini labelled every value one column to the right in Phase 0.
		rec = load_json(os.path.join(FIX, "readings", "gpt-4.1-mini__whole__r1.json"))
		lines, roles = normalize.lines_from_reading(rec["output"])
		self.assertTrue(roles["label_shift"])
		self.assertEqual(len(lines), 22)
		self.assertEqual(lines[0]["invoice_no"], "91")
		self.assertEqual(lines[0]["amount"], Decimal("125.000"))

	def test_amount_column_with_currency_word(self):
		out = {
			"columns_raw": ["رقم الفاتورة", "تاريخ الفاتورة", "المبلغ"],
			"rows": [
				{
					"cells": [
						{"column": "رقم الفاتورة", "value": "٧٧"},
						{"column": "تاريخ الفاتورة", "value": "٢٠٢٦/٣/١٠"},
						{"column": "المبلغ", "value": "٣٨٠٠ دينار"},
					]
				},
				{
					"cells": [
						{"column": "رقم الفاتورة", "value": "٩"},
						{"column": "تاريخ الفاتورة", "value": "٢٠٢٥/٨/١٠"},
						{"column": "المبلغ", "value": "٢٥٠٠ دينار"},
					]
				},
			],
		}
		lines, roles = normalize.lines_from_reading(out)
		self.assertEqual(roles["amount"], "المبلغ")
		self.assertEqual([l["amount"] for l in lines], [Decimal("3800.000"), Decimal("2500.000")])
		self.assertEqual(lines[0]["doc_date"], date(2026, 3, 10))

	def test_running_balance(self):
		lines = [
			{"amount": Decimal(a), "balance": Decimal(b)}
			for a, b in [(100, 100), (50, 150), (25, 175), (10, 185), (5, 999)]
		]
		self.assertEqual(normalize.running_balance_breaks(lines), [4])
		self.assertIsNone(normalize.running_balance_breaks(lines[:2]))


class TestMatchGroundTruth(unittest.TestCase):
	def run_gt(self, row18):
		o, _ = our_lines()
		return match.reconcile(ground_truth(row18), o)

	def test_expected_result(self):
		res = self.run_gt("140.1")
		self.assertEqual(res["counts"], {match.MATCHED: 14, match.DIFF: 2, match.ONLY_S: 6})
		by_no = {(it["s"] or it["o"])["invoice_no"]: it for it in res["items"]}
		self.assertEqual(by_no["104"]["result"], match.DIFF)
		self.assertEqual(by_no["104"]["flags"], ["date"])
		self.assertIn("transposition", by_no["104"]["reasons"])
		self.assertEqual(by_no["56"]["result"], match.DIFF)
		self.assertEqual(by_no["56"]["flags"], ["amount"])
		only = {it["s"]["invoice_no"]: it for it in res["items"] if it["result"] == match.ONLY_S}
		self.assertEqual(set(only), {"110", "105", "98", "9", "40", "69"})
		self.assertEqual({k for k, it in only.items() if "outside_period" in it["reasons"]}, {"9", "40"})
		self.assertEqual(res["gap"], Decimal("1187.150"))
		self.assertEqual(res["unexplained"], Decimal(0))
		self.assertEqual(res["review_rows"], 8)

	def test_row18_as_1401(self):
		self.assertEqual(self.run_gt("1401")["gap"], Decimal("2448.050"))

	def test_rejected_pair_splits(self):
		o, _ = our_lines()
		gt = ground_truth()
		ref104 = next(l["ref"] for l in gt if l["invoice_no"] == "104")
		o104 = next(l["ref"] for l in o if l["invoice_no"] == "104")
		res = match.reconcile(gt, o, rejected_pairs=[(ref104, o104)])
		results = {
			it["result"]
			for it in res["items"]
			if (it["s"] or {}).get("ref") == ref104 or (it["o"] or {}).get("ref") == o104
		}
		self.assertEqual(results, {match.ONLY_S, match.ONLY_O})

	def test_year_only_hint(self):
		s = {"amount": Decimal("125"), "doc_date": date(2023, 2, 23)}
		o = {"amount": Decimal("125"), "doc_date": date(2026, 2, 23)}
		self.assertEqual(match.hints(s, o, match.DEFAULT_CFG), ["year_only"])

	def test_idempotent(self):
		o, _ = our_lines()
		a = match.reconcile(ground_truth(), o)
		b = match.reconcile(ground_truth(), o)
		self.assertEqual([it["fingerprint"] for it in a["items"]], [it["fingerprint"] for it in b["items"]])


class TestDuplicatesAndExclusions(unittest.TestCase):
	def misread_69_as_79(self):
		"""The poc reading: row 21 (69 · 414.60) read as 79 · 416.6, so "79"
		appears twice on the supplier side."""
		gt = ground_truth()
		row = next(l for l in gt if l["invoice_no"] == "69")
		row["invoice_no"], row["amount"] = "79", Decimal("416.600")
		return gt, row["ref"]

	def test_repeated_number_still_pairs_the_exact_row(self):
		o, _ = our_lines()
		gt, misread = self.misread_69_as_79()
		res = match.reconcile(gt, o)
		by_ref = {(it["s"] or {}).get("ref"): it for it in res["items"] if it["s"]}
		real = next(l["ref"] for l in gt if l["invoice_no"] == "79" and l["ref"] != misread)
		self.assertEqual(by_ref[real]["result"], match.MATCHED)
		self.assertFalse(by_ref[real]["needs_review"])
		self.assertNotIn("duplicate", by_ref[real]["reasons"])
		self.assertEqual(by_ref[misread]["result"], match.ONLY_S)
		self.assertIn("duplicate", by_ref[misread]["reasons"])
		self.assertTrue(by_ref[misread]["needs_review"])

	def test_exclusion_leaves_totals_and_is_reported(self):
		o, _ = our_lines()
		gt = ground_truth()
		ref9 = next(l["ref"] for l in gt if l["invoice_no"] == "9")
		base = match.reconcile(gt, o)
		res = match.reconcile(gt, o, excluded={ref9})
		amount9 = next(l["amount"] for l in gt if l["ref"] == ref9)
		self.assertEqual(res["supplier_total"], base["supplier_total"] - amount9)
		self.assertEqual(res["gap"], base["gap"] - amount9)
		self.assertEqual(res["excluded_supplier"], amount9)
		self.assertEqual(res["counts"][match.EXCLUDED], 1)
		self.assertEqual(res["unexplained"], Decimal(0))
		item = next(it for it in res["items"] if it["result"] == match.EXCLUDED)
		self.assertEqual(item["s"]["ref"], ref9)
		self.assertFalse(item["needs_review"])

	def test_excluding_our_side_of_a_pair_frees_the_supplier_line(self):
		o, _ = our_lines()
		gt = ground_truth()
		o104 = next(l["ref"] for l in o if l["invoice_no"] == "104")
		res = match.reconcile(gt, o, excluded={o104})
		s104 = next(it for it in res["items"] if (it["s"] or {}).get("invoice_no") == "104")
		self.assertEqual(s104["result"], match.ONLY_S)
		self.assertEqual(res["excluded_ours"], next(l["amount"] for l in o if l["ref"] == o104))


class TestSecondReadingShown(unittest.TestCase):
	def test_only_plausible_pairs(self):
		first = {"invoice_no": "79", "doc_date": date(2026, 1, 19), "amount": Decimal("416.600")}
		# The poc misread: the second reader had it right.
		self.assertTrue(
			normalize.plausible_same_line(
				first, {"invoice_no": "69", "doc_date": "2023-01-19", "amount": "414.600"}
			)
		)
		# Row-order misalignments seen on poc: never shown.
		nine = {"invoice_no": "9", "doc_date": date(2025, 9, 6), "amount": Decimal("141.100")}
		self.assertFalse(
			normalize.plausible_same_line(
				nine, {"invoice_no": "40", "doc_date": "2025-06-10", "amount": "140.100"}
			)
		)
		self.assertFalse(
			normalize.plausible_same_line(
				{"invoice_no": "105", "doc_date": date(2026, 3, 31), "amount": Decimal("50")},
				{"invoice_no": "121", "doc_date": "2023-04-17", "amount": "130.000"},
			)
		)
		self.assertTrue(
			normalize.plausible_same_line(first, {"invoice_no": "79", "doc_date": None, "amount": None})
		)
		self.assertFalse(normalize.plausible_same_line(first, None))


LEDGER_HEADER = ["الرصيد", "دائن له", "مدين عليه", "", "تفاصيل", "", "التاريخ", "\ufee1"]


def ledger_rows():
	"""A made-up ledger shaped like the poc file: letterhead rows, two accounts
	one after another (each with its own running balance), a payment, a pasted
	copy of the second account, and a total row that covers the first only."""
	rows = [[None, None, None, None, None, "اسم الحساب -: شركة مثال"], [None] * 8]
	rows.append(LEDGER_HEADER)
	rows += [
		[-100, 0, 100, None, "١٠ف", None, "2025-01-05", 1],
		[-150, 0, 50, None, "١١ف", None, "2025-02-05", 2],
		[-30, 120, 0, None, "شك تحويل", None, "2025-02-10", 3],
		[-55.5, 0, 25.5, None, "١٢ف", None, "2025-03-01", 4],
		[-20, 0, 20, None, "٢٢٣ف", None, "2025-04-01", 5],
		[-45, 0, 25, None, "٢٩٤ف", None, "2025-05-01", 6],
	]
	rows += [list(r) for r in rows[-2:]]  # the pasted copy
	rows.append([None, 120, 175.5, None, ": إجمالي العمليات", None, None, None])
	return rows


class TestLedger(unittest.TestCase):
	def test_debit_credit_ledger(self):
		self.assertTrue(normalize.is_debit_credit_ledger(LEDGER_HEADER))
		self.assertTrue(normalize.is_debit_credit_ledger(["Date", "Ref", "Debit", "Credit", "Balance"]))

	def test_not_a_ledger(self):
		self.assertFalse(
			normalize.is_debit_credit_ledger(["Reference", "Document Date", "Amount in local currency"])
		)
		self.assertFalse(normalize.is_debit_credit_ledger(["رقم الفاتورة", "التاريخ", "المبلغ"]))
		self.assertFalse(normalize.is_debit_credit_ledger(["مدين", "Amount"]))

	def test_lines_as_they_are(self):
		lines, info = normalize.ledger_lines(ledger_rows())
		self.assertEqual(info["copies_skipped"], 2)
		self.assertEqual(
			[(l["invoice_no"], l["amount"]) for l in lines],
			[
				("10", Decimal("100.000")),
				("11", Decimal("50.000")),
				("شكتحويل", Decimal("-120.000")),
				("12", Decimal("25.500")),
				("223", Decimal("20.000")),
				("294", Decimal("25.000")),
			],
		)
		self.assertEqual(lines[0]["doc_date"], date(2025, 1, 5))
		self.assertEqual(info["total_row"], Decimal("55.500"))
		self.assertFalse(info["total_check"])

	def test_sections_and_breaks(self):
		lines, _ = normalize.ledger_lines(ledger_rows())
		sections, breaks = normalize.ledger_sections(lines)
		self.assertEqual(
			[(a, b, x) for a, b, x in sections], [(0, 3, Decimal("55.500")), (4, 5, Decimal("45.000"))]
		)
		self.assertEqual(breaks, [])
		lines[2]["balance"] = Decimal("-31")  # a misread balance is a real break
		self.assertEqual(normalize.ledger_sections(lines)[1], [2, 3])


class TestZeroSilentErrors(unittest.TestCase):
	"""Phase 0 acceptance criterion: no misread row is ever auto-accepted."""

	def test_spike_readings(self):
		o, _ = our_lines()
		gt = ground_truth()
		paths = sorted(glob.glob(os.path.join(FIX, "readings", "*.json")))
		self.assertEqual(len(paths), 12)
		for path in paths:
			_rec, lines = reading_lines(path)
			res = match.reconcile(lines, o)
			pairs = normalize.align(gt, lines)
			truth_of = {lines[j]["ref"]: gt[i] for i, j in pairs.items()}
			for it in res["items"]:
				if it["needs_review"] or not it["s"]:
					continue
				truth = truth_of.get(it["s"]["ref"])
				with self.subTest(reading=os.path.basename(path), invoice=it["s"]["invoice_no"]):
					self.assertIsNotNone(truth, "an extra (hallucinated) row was auto-accepted")
					self.assertEqual(it["s"]["invoice_no"], truth["invoice_no"])
					self.assertEqual(it["s"]["doc_date"], truth["doc_date"])
					self.assertIn(it["s"]["amount"], truth["accept"])

	def test_best_and_worst(self):
		o, _ = our_lines()
		_, best = reading_lines(os.path.join(FIX, "readings", "gpt-4.1-mini__split__r1.json"))
		res = match.reconcile(best, o)
		self.assertEqual(res["counts"].get(match.MATCHED), 13)
		self.assertEqual(res["review_rows"], 9)
		_, worst = reading_lines(os.path.join(FIX, "readings", "gpt-4.1__whole__r3.json"))
		res = match.reconcile(worst, o)
		# Every year was read as 2021-2023, so nothing is auto-accepted.
		self.assertEqual(res["review_rows"], len(res["items"]))


def year_misread_lines():
	"""Supplier lines of a real reading (anonymized) of a re-encoded copy of the
	photo, where ٢٠٢٦ was read as 2023 on 16 rows."""
	lines = load_json(os.path.join(FIX, "year_misread_lines.json"))
	for line in lines:
		line["doc_date"] = normalize.parse_date(line["doc_date"])
		line["amount"] = (
			None
			if "amount_missing" in (line["check_flags"] or "")
			else Decimal(str(line["amount"])).quantize(normalize.Q3)
		)
		line["check_flags"] = [f for f in (line["check_flags"] or "").split(",") if f]
	return lines


class TestYearMisreads(unittest.TestCase):
	def test_pass3_compares_day_and_month(self):
		o, _ = our_lines()
		res = match.reconcile(year_misread_lines(), o)
		pairs = {(it["s"] or {}).get("invoice_no"): it for it in res["items"] if it["s"] and it["o"]}
		for s_no, o_no in (("142", "114"), ("133", "113")):
			with self.subTest(supplier=s_no):
				it = pairs[s_no]
				self.assertEqual(it["o"]["invoice_no"], o_no)
				self.assertEqual(it["result"], match.SUGGESTED)
				self.assertTrue(it["needs_review"])
				self.assertIn("year_only", it["reasons"])
		self.assertFalse(
			any(
				it["result"] == match.MATCHED and "year_implausible" in (it["s"] or {}).get("check_flags", [])
				for it in res["items"]
			)
		)

	def test_with_year(self):
		self.assertEqual(normalize.with_year(date(2023, 4, 15), 2026), date(2026, 4, 15))
		self.assertEqual(normalize.with_year(date(2024, 2, 29), 2026), date(2026, 2, 28))

	def test_fixing_the_year_restores_matches(self):
		o, _ = our_lines()
		lines = year_misread_lines()
		for line in lines:
			if "year_implausible" in line["check_flags"] and line["doc_date"]:
				line["doc_date"] = normalize.with_year(line["doc_date"], 2026)
				line["check_flags"] = [f for f in line["check_flags"] if f != "year_implausible"]
		res = match.reconcile(lines, o)
		self.assertGreaterEqual(res["counts"].get(match.MATCHED, 0), 10)


TYPED = {**match.DEFAULT_CFG, "supplier_handwritten": False}


def ledger_supplier(*rows):
	"""Supplier lines from a debit/credit ledger: rows of (details, date, debit)."""
	sheet = [LEDGER_HEADER]
	balance = 0
	for n, (details, day, debit) in enumerate(rows, 1):
		balance -= debit
		sheet.append([balance, 0, debit, None, details, None, day, n])
	lines, _ = normalize.ledger_lines(sheet)
	for i, line in enumerate(lines):
		line["ref"] = f"s{i}"
	return lines


def sap(*rows):
	"""Our lines: (reference, date, amount) as normalized from SAP FBL1N."""
	return [
		{
			"ref": f"o{i}",
			"invoice_no": normalize.parse_invoice(ref, r"^EIN0*(\d+)$"),
			"doc_date": normalize.parse_date(day),
			"amount": Decimal(str(amount)).quantize(normalize.Q3),
		}
		for i, (ref, day, amount) in enumerate(rows)
	]


def pairs_of(res):
	return {
		(it["s"]["invoice_no_raw"], it["o"]["ref"]): it for it in res["items"] if it["s"] and it["o"]
	}


class TestKRC28(unittest.TestCase):
	"""KRC-2026-00028 on demo: a supplier's Excel ledger against SAP FBL1N."""

	def test_amount_as_invoice_and_same_date_first(self):
		# "١٩١.٤٠ف" (the amount typed as the number) and "٦٥ف" were crossed with
		# EIN00057 and EIN00056; each has our row of the same amount on its date.
		s = ledger_supplier(("١٩١.٤٠ف", "2025-04-24", 191.40), ("٦٥ف", "2025-05-25", 191.40))
		self.assertIsNone(s[0]["invoice_no"])
		self.assertEqual(s[0]["invoice_no_raw"], "١٩١.٤٠ف")
		self.assertEqual(s[0]["check_flags"], ["invoice_is_amount"])
		self.assertEqual(s[1]["invoice_no"], "65")
		o = sap(("EIN00056", "2025-04-24", 191.40), ("EIN00057", "2025-05-25", 191.40))
		res = match.reconcile(s, o, TYPED)
		pairs = pairs_of(res)
		self.assertEqual(set(pairs), {("١٩١.٤٠ف", "o0"), ("٦٥ف", "o1")})
		for it in pairs.values():
			self.assertEqual(it["result"], match.SUGGESTED)
			self.assertIn("same_amount_and_date", it["reasons"])
			self.assertTrue(it["needs_review"])
		self.assertIn("invoice_is_amount", pairs[("١٩١.٤٠ف", "o0")]["reasons"])

	def test_invoice_is_amount_rule(self):
		self.assertTrue(normalize.invoice_is_amount("١٩١.٤٠ﻑ", Decimal("191.4")))  # presentation-form ف
		self.assertTrue(normalize.invoice_is_amount("297,50", Decimal("-297.5")))
		self.assertFalse(normalize.invoice_is_amount("١٩١.٤٠ف", Decimal("100")))  # not this line's amount
		self.assertFalse(normalize.invoice_is_amount("٦٥ف", Decimal("65")))  # no decimals: a number
		self.assertFalse(normalize.invoice_is_amount("12.5", Decimal("12.5")))  # one decimal only

	def test_amount_alone_does_not_bridge_unrelated_numbers(self):
		# 265 (30/8) and our 186 (26/7): same 191.40, 35 days, numbers unrelated.
		s = ledger_supplier(("٢٦٥ف", "2025-08-30", 191.40))
		o = sap(("EIN00186", "2025-07-26", 191.40))
		res = match.reconcile(s, o, TYPED)
		self.assertEqual(
			sorted(it["result"] for it in res["items"]), sorted([match.ONLY_S, match.ONLY_O])
		)

	def test_prefixed_number_still_suggested(self):
		# 285 and our 900285, same date: still a suggestion.
		s = ledger_supplier(("٢٨٥ف", "2024-11-02", 42))
		o = sap(("900285", "2024-11-02", 42))
		(it,) = match.reconcile(s, o, TYPED)["items"]
		self.assertEqual(it["result"], match.SUGGESTED)
		self.assertTrue(it["needs_review"])

	def test_repeated_number_pairs_on_number_and_amount(self):
		# The supplier repeats 5: 5 · 60.00 on 13/5 and 5 · 247.50 on 21/7.
		s = ledger_supplier(("٥", "2025-05-13", 60), ("٥ف", "2025-07-21", 247.5))
		o = sap(("5", "2025-05-14", 60), ("0005", "2025-07-21", 247.5))
		res = match.reconcile(s, o, TYPED)
		pairs = pairs_of(res)
		exact = pairs[("٥ف", "o1")]
		self.assertEqual(exact["result"], match.MATCHED)
		self.assertFalse(exact["needs_review"])
		dated = pairs[("٥", "o0")]
		self.assertEqual(dated["result"], match.DIFF)
		self.assertEqual(dated["flags"], ["date"])
		self.assertIn("duplicate", dated["reasons"])
		self.assertTrue(dated["needs_review"])

	def test_no_misread_hints_on_typed_files(self):
		# Invoice 1: 4/2 on the supplier's Excel, 3/2 in SAP. A typed date is not
		# a misread, so no digit_confusion; a handwritten one keeps the hint.
		s = ledger_supplier(("١ف", "2025-02-04", 249.2))
		o = sap(("0001", "2025-02-03", 249.2))
		(typed,) = match.reconcile(s, o, TYPED)["items"]
		self.assertEqual(typed["result"], match.DIFF)
		self.assertEqual(typed["flags"], ["date"])
		self.assertNotIn("digit_confusion", typed["reasons"])
		(handwritten,) = match.reconcile(s, o)["items"]
		self.assertIn("digit_confusion", handwritten["reasons"])

	def test_pass2_refuses_when_another_row_is_closer(self):
		# 65 and 56 are transposed, but another supplier row of the same amount
		# is closer to our 56: no 65<->56 suggestion.
		s = ledger_supplier(("٦٥ف", "2025-05-25", 100), ("٧٧٧ف", "2025-05-22", 100))
		o = sap(("EIN00056", "2025-05-21", 100))
		self.assertNotIn(("٦٥ف", "o0"), pairs_of(match.reconcile(s, o, TYPED)))

	def test_pass2_ranks_candidates_by_date(self):
		s = ledger_supplier(("٦٥ف", "2025-05-25", 100))
		o = sap(("EIN00056", "2025-05-10", 100), ("EIN00056", "2025-05-23", 100))
		pairs = pairs_of(match.reconcile(s, o, TYPED))
		self.assertEqual(set(pairs), {("٦٥ف", "o1")})
		self.assertEqual(pairs[("٦٥ف", "o1")]["result"], match.SUGGESTED)


class TestPartyName(unittest.TestCase):
	def test_letterhead_on_one_line(self):
		letterhead = "سامر محمد الخطيب كافة اشغال الالمنيوم - مطابخ الالمنيوم - شبابيك ابواب - اباجورات - ستائر معدنية حي المثال - خلف المسجد الكبير - خلوي 0790000000"
		self.assertEqual(normalize.party_name(letterhead), "سامر محمد الخطيب")

	def test_multiline_and_long(self):
		self.assertEqual(normalize.party_name("شركة الأمل\nعمان - الأردن"), "شركة الأمل")
		long = " ".join(["اسم"] * 40)
		self.assertLessEqual(len(normalize.party_name(long)), 60)
		self.assertEqual(normalize.party_name(""), "")


class TestRowSync(unittest.TestCase):
	FIELDS: ClassVar = {"invoice_no": "Data", "doc_date": "Date", "amount": "Currency", "struck": "Check"}

	def rows(self):
		return [
			{"name": "a", "invoice_no": "56", "doc_date": date(2025, 12, 31), "amount": 297.5, "struck": 0},
			{"name": "b", "invoice_no": "68", "doc_date": date(2026, 1, 19), "amount": 241.0, "struck": 0},
		]

	def test_same_values_in_client_format_are_no_change(self):
		client = [
			{"name": "a", "invoice_no": "56", "doc_date": "2025-12-31", "amount": "297.500", "struck": "0"},
			{"name": "b", "invoice_no": "68", "doc_date": "2026-01-19", "amount": 241, "struck": None},
		]
		self.assertEqual(rowsync.row_changes(self.rows(), client, self.FIELDS), [])

	def test_edit_add_remove_reorder_are_changes(self):
		edited = self.rows()
		edited[0]["amount"] = 2975
		self.assertEqual(rowsync.row_changes(self.rows(), edited, self.FIELDS), ["row a: amount"])
		self.assertIn("row b removed", rowsync.row_changes(self.rows(), self.rows()[:1], self.FIELDS))
		self.assertTrue(
			any(
				"added" in c
				for c in rowsync.row_changes(self.rows(), [*self.rows(), {"name": None}], self.FIELDS)
			)
		)
		self.assertIn(
			"rows reordered", rowsync.row_changes(self.rows(), list(reversed(self.rows())), self.FIELDS)
		)

	def test_plan_items_reuses_unchanged_pairs(self):
		existing = [
			{"name": "i1", "key": ("s1", "o1")},
			{"name": "i2", "key": ("s2", "")},
			{"name": "i3", "key": ("", "o3")},
		]
		new = [{"key": ("s1", "o1")}, {"key": ("s2", "o3")}]
		plan, remove = rowsync.plan_items(existing, new)
		self.assertEqual([name for name, _row in plan], ["i1", None])
		self.assertEqual(sorted(remove), ["i2", "i3"])

	def test_review_state(self):
		self.assertEqual(rowsync.review_state(False, None, True), (0, "Not Required"))
		self.assertEqual(rowsync.review_state(True, "Confirmed", True), (0, "Confirmed"))
		self.assertEqual(rowsync.review_state(True, "Rejected", True), (0, "Rejected"))
		self.assertEqual(rowsync.review_state(True, "Confirmed", False), (1, "Pending"))
		self.assertEqual(rowsync.review_state(True, None, True), (1, "Pending"))


def visual(text):
	"""Arabic as a PDF->Excel conversion stores it: presentation-form glyphs."""
	import arabic_reshaper

	return arabic_reshaper.reshape(text)


class TestSide(unittest.TestCase):
	def test_unknown_spreadsheet_has_no_side(self):
		self.assertEqual(side.resolve("auto", "Spreadsheet"), (None, "unknown", []))
		self.assertEqual(
			side.resolve(None, "Spreadsheet", format_side=None, signals=[]), (None, "unknown", [])
		)

	def test_given_format_and_signals(self):
		self.assertEqual(side.resolve("our_books", "Spreadsheet")[:2], ("Our Books", "given"))
		self.assertEqual(
			side.resolve("auto", "Spreadsheet", format_side="Our Books")[:2], ("Our Books", "format")
		)
		self.assertEqual(
			side.resolve("auto", "Spreadsheet", signals=["debit_credit_balance"]),
			("Supplier Statement", "medium", ["debit_credit_balance"]),
		)
		self.assertEqual(side.resolve("auto", "Image/PDF")[:2], ("Supplier Statement", "medium"))

	def test_signals_on_a_converted_supplier_statement(self):
		rows = [
			(visual("شركة المثال") + "-:  " + visual("اسم الحساب"),),
			("-: " + visual("العنوان"),),
			("الرصيد", "دائن له", "مدين عليه", "تفاصيل", "التاريخ", visual("م")),
			(-208.9, 0, 208.9, "969", "2024-01-06", 1),
		]
		signals, party = normalize.sheet_side_signals(rows)
		self.assertEqual(set(signals), {"presentation_forms", "account_name_header", "debit_credit_balance"})
		self.assertEqual(party, "شركة المثال")

	def test_plain_text_account_header(self):
		signals, party = normalize.sheet_side_signals(
			[("اسم الحساب: مؤسسة النور",), ("رقم", "تاريخ", "مبلغ")]
		)
		self.assertEqual(signals, ["account_name_header"])
		self.assertEqual(party, "مؤسسة النور")

	def test_our_sap_export_has_no_signals(self):
		workbook = openpyxl.load_workbook(
			os.path.join(FIX, "sap_fbl1n_sample.xlsx"), read_only=True, data_only=True
		)
		rows = list(workbook.worksheets[0].iter_rows(values_only=True))
		workbook.close()
		self.assertEqual(normalize.sheet_side_signals(rows), ([], None))

	def test_format_side_beats_a_guess(self):
		self.assertEqual(
			side.resolve("supplier_statement", "Spreadsheet", "Our Books"),
			("Our Books", "format", ["given_side_overridden_by_format"]),
		)
		self.assertEqual(side.resolve("our_books", "Spreadsheet", "Our Books"), ("Our Books", "format", []))
		self.assertEqual(side.resolve("our_books", "Spreadsheet", None), ("Our Books", "given", []))
		self.assertEqual(side.resolve("our_books", "Image", None)[0], "Our Books")

	def test_side_lock(self):
		for status in ("Queued", "Reading", "Ready", "Needs Review"):
			self.assertTrue(side.locked(status))
		for status in ("Draft", "Needs Side", "Needs Format", "Failed"):
			self.assertFalse(side.locked(status))

	def test_relink_plan(self):
		# moved to Our Books, our side free -> moves across
		self.assertEqual(
			side.relink_plan("KST1", "Our Books", "KST1", None),
			{"supplier_statement": None, "our_statement": "KST1"},
		)
		# our side taken -> only unlinked
		self.assertEqual(side.relink_plan("KST1", "Our Books", "KST1", "KST2"), {"supplier_statement": None})
		self.assertEqual(
			side.relink_plan("KST2", "Supplier Statement", None, "KST2"),
			{"our_statement": None, "supplier_statement": "KST2"},
		)
		# not linked on the side it left -> nothing
		self.assertEqual(side.relink_plan("KST1", "Supplier Statement", "KST1", "KST2"), {})


class TestCompany(unittest.TestCase):
	def test_pick(self):
		self.assertEqual(company.pick("KCSC", None, "KCSC"), "KCSC")
		self.assertIsNone(company.pick(None, "", None))
		with self.assertRaises(company.CompanyConflict) as e:
			company.pick("Company A", "Company A (Demo)")
		self.assertEqual(e.exception.args[0], ["Company A", "Company A (Demo)"])

	def test_mismatches(self):
		# As found on the POC site: reconciliation of company A, statements of its demo company
		linked = [("KST-2026-00003", "Company A (Demo)"), ("KST-2026-00002", "Company A (Demo)")]
		self.assertEqual(company.mismatches("Company A", linked), linked)
		self.assertEqual(company.mismatches("Company A", [("KST-2026-00005", "Company A"), (None, None)]), [])


class TestChatText(unittest.TestCase):
	SUMMARY: ClassVar = {
		"reconciliation": "KRC-2026-00003",
		"status": "Review",
		"gap_is_final": False,
		"independent_check": "None",
		"counts": {
			"matched": 1,
			"matched_with_differences": 12,
			"suggested": 2,
			"only_on_supplier_statement": 7,
			"only_in_our_books": 1,
			"pending_review": 22,
		},
		"totals": {"supplier": 4166.3, "ours": 2938.05, "gap": 1228.25},
		"rows_needing_attention": [
			{
				"invoice_no": "142",
				"result": "Suggested Match",
				"supplier_amount": 50.0,
				"our_amount": 50.0,
				"differences": "date",
				"reasons": "amount_and_date_only,year_only",
				"review": "Pending",
			},
			{
				"invoice_no": "110",
				"result": "Only on Supplier Statement",
				"supplier_amount": 176.0,
				"our_amount": None,
				"differences": None,
				"reasons": None,
				"review": "Pending",
			},
		],
		"more_rows": 12,
	}

	def test_arabic_summary(self):
		md = chat_text.summary_markdown(self.SUMMARY, "ar", 3, "JOD")
		self.assertIn("إجمالي كشف المورد", md)
		self.assertIn("**KRC-2026-00003** · قيد المراجعة", md)
		self.assertIn("4,166.300 JOD", md)
		self.assertIn("قبل المراجعة", md)
		self.assertIn("أسطر تحتاج انتباه", md)
		self.assertIn(
			"| 142 | مطابقة مقترحة | 50.000 JOD | 50.000 JOD | التاريخ مختلف · مقترنة بالمبلغ والتاريخ فقط · السنة فقط مختلفة | بانتظار المراجعة |",
			md,
		)
		self.assertIn("| 110 | في كشف المورد فقط | 176.000 JOD | — | — | بانتظار المراجعة |", md)
		self.assertNotIn("None", md)
		self.assertNotRegex(md, r"\(\d+\)?\s*$")

	def test_english_and_precision(self):
		md = chat_text.summary_markdown(self.SUMMARY, "en", 2, "USD")
		self.assertIn("Supplier total | 4,166.30 USD", md)
		self.assertIn("Independent check | none", md)
		self.assertIn("Rows needing attention", md)
		self.assertIn("Date differs · Paired by amount and date only · Only the year differs", md)
		self.assertNotIn("amount_and_date_only", md)
		self.assertNotIn("None", md)

	def test_open_list(self):
		cands = [
			{
				"type": "reconciliation",
				"name": "KRC-2026-00003",
				"status": "Review",
				"has_supplier_statement": True,
				"has_our_statement": True,
				"why": ["same chat", "same company"],
			},
			{
				"type": "statement",
				"name": "KST-2026-00006",
				"side": "Supplier Statement",
				"status": "Ready",
				"why": [],
			},
		]
		md = chat_text.open_list_markdown(cands, "ar")
		self.assertLess(md.index("مطابقات مفتوحة"), md.index("كشوفات جاهزة غير مربوطة"))
		self.assertIn(
			"- **KRC-2026-00003** — قيد المراجعة · فيها كشف المورد · فيها دفاترنا · نفس المحادثة · نفس الشركة",
			md,
		)
		self.assertIn("- **KST-2026-00006** — كشف مورد · جاهز", md)
		self.assertNotIn("(", md)
		empty = chat_text.open_list_markdown([], "ar")
		self.assertEqual(empty.count("- لا يوجد"), 2)


if __name__ == "__main__":
	unittest.main()
