"""Integration checks against a real site, using only the repo's fixtures. Each
check runs inside a transaction that is rolled back, so the site keeps no data.

    bench --site <site> execute kashef_reconciliation.tests.integration_checks.run

Needs: kashef_reconciliation installed, run as Administrator (bench execute
does), and at least two companies for the company checks (skipped otherwise).
No model call is made: only spreadsheets are read, and unknown layouts stop at
Needs Side before any reading.
"""

import io
import json

import frappe

from kashef_reconciliation import tools
from kashef_reconciliation.services import ingest, review, summary

SAP_FIXTURE = ("tests", "fixtures", "sap_fbl1n_sample.xlsx")


def _expect_error(fn, contains):
	try:
		fn()
	except frappe.ValidationError as e:
		assert contains.lower() in str(e).lower(), str(e)[:150]
		return
	raise AssertionError("no error raised")


def _upload(name, content):
	"""A private File attached to nothing, as the chat's upload creates."""
	return (
		frappe.get_doc({"doctype": "File", "file_name": name, "content": content, "is_private": 1})
		.insert()
		.file_url
	)


def _sap_url():
	with open(frappe.get_app_path("kashef_reconciliation", *SAP_FIXTURE), "rb") as fh:
		return _upload("sap_fbl1n_sample.xlsx", fh.read())


def _xlsx(rows):
	import openpyxl

	workbook = openpyxl.Workbook()
	for row in rows:
		workbook.active.append(row)
	buf = io.BytesIO()
	workbook.save(buf)
	return buf.getvalue()


def _confirm_all(name):
	while True:
		pending = [
			it
			for it in frappe.get_doc("Kashef Reconciliation", name).items
			if it.review_decision == "Pending"
		]
		if not pending:
			return
		review.decide("Administrator", name, pending[0].name, "Confirmed")


# ---------------------------------------------------------------- side


def unknown_layout_needs_side(company, _other):
	url = _upload(
		"unknown-layout.xlsx", _xlsx([["Ref", "When", "Value", "Note"], ["A1", "2026-01-01", 10, "x"]])
	)
	out = ingest.ingest_file("Administrator", url, side="auto", company=company)
	assert out["side"] == "unknown" and out["needs_side"] and out["status"] == "Needs Side", out
	assert not frappe.get_doc("Kashef Statement", out["statement"]).lines
	_expect_error(lambda: ingest.read_statement("Administrator", out["statement"]), "Choose the side")


def supplier_signals_decide_the_side(_company, _other):
	import arabic_reshaper

	rows = [
		(arabic_reshaper.reshape("شركة المثال") + "-:  " + arabic_reshaper.reshape("اسم الحساب"),),
		("الرصيد", "دائن له", "مدين عليه", "تفاصيل", "التاريخ", "م"),
		(-100, 0, 100, "١ف", "2026-01-06", 1),
	]
	side, confidence, reasons, party = ingest._resolve_side("auto", "Spreadsheet", _xlsx(rows), "xlsx")
	assert (side, confidence) == ("Supplier Statement", "medium"), (side, confidence)
	assert set(reasons) == {"presentation_forms", "account_name_header", "debit_credit_balance"}, reasons
	assert party == "شركة المثال", party


def proposed_format_needs_a_side_to_approve(_company, _other):
	doc = frappe.get_doc(
		{
			"doctype": "Kashef Statement Format",
			"format_name": "Integration check format",
			"status": "Proposed",
			"header_signature": "integration-check",
			"headers_raw": json.dumps(["Ref", "Date", "Amount"]),
			"column_map": json.dumps({"invoice_no": "Ref", "doc_date": "Date", "amount": "Amount"}),
		}
	).insert()
	assert not doc.default_side
	doc.status = "Approved"
	_expect_error(doc.save, "Choose the side")


def side_locked_once_read(company, _other):
	out = ingest.ingest_file("Administrator", _sap_url(), side="our_books", company=company)
	assert out["status"] == "Ready", out
	st = frappe.get_doc("Kashef Statement", out["statement"])
	st.side = "Supplier Statement"
	_expect_error(st.save, "Change Side")


def change_side_refused_by_completed_reconciliation(company, _other):
	url = _sap_url()
	ours = ingest.ingest_file("Administrator", url, side="our_books", company=company)["statement"]
	theirs = ingest.ingest_file("Administrator", url, side="supplier", company=company)["statement"]
	rec = summary.start("Administrator", supplier_statement=theirs, our_statement=ours)["reconciliation"]
	_confirm_all(rec)
	frappe.get_doc("Kashef Reconciliation", rec).submit()
	_expect_error(
		lambda: ingest.change_side("Administrator", ours, "Supplier Statement", "check"),
		"Completed reconciliations",
	)


def change_side_relinks_reruns_records(company, _other):
	url = _sap_url()
	ours = ingest.ingest_file("Administrator", url, side="our_books", company=company)["statement"]
	theirs = ingest.ingest_file("Administrator", url, side="supplier", company=company)["statement"]
	rec = summary.start("Administrator", supplier_statement=theirs, our_statement=ours)["reconciliation"]
	ingest.change_side("Administrator", theirs, "Our Books", "integration check")
	doc = frappe.get_doc("Kashef Reconciliation", rec)
	assert doc.supplier_statement is None and doc.our_statement == ours, (
		doc.supplier_statement,
		doc.our_statement,
	)
	assert doc.status == "Processing", doc.status
	assert frappe.db.exists(
		"Comment",
		{
			"reference_doctype": "Kashef Statement",
			"reference_name": theirs,
			"content": ["like", "%integration check%"],
		},
	)


# ---------------------------------------------------------------- company


def ingest_without_company_asks(_company, _other):
	before = frappe.db.count("Kashef Statement")
	out = tools.IngestFileTool().execute({"file_url": _sap_url()})
	assert out["needs_company"] and out["statement"] is None, out
	assert frappe.db.count("Kashef Statement") == before, "a statement was created"


def same_file_other_company_is_new(company, other):
	url = _sap_url()
	first = ingest.ingest_file("Administrator", url, side="our_books", company=company)
	again = ingest.ingest_file("Administrator", url, side="our_books", company=company)
	assert again["statement"] == first["statement"] and again["reused_existing"], again
	elsewhere = ingest.ingest_file("Administrator", url, side="our_books", company=other)
	assert elsewhere["statement"] != first["statement"] and not elsewhere["reused_existing"], elsewhere


def start_refuses_mixed_companies(company, other):
	url = _sap_url()
	ours = ingest.ingest_file("Administrator", url, side="our_books", company=company)["statement"]
	theirs = ingest.ingest_file("Administrator", url, side="supplier", company=other)["statement"]
	_expect_error(
		lambda: tools.StartTool().execute({"supplier_statement": theirs, "our_statement": ours}),
		"one company",
	)
	_expect_error(
		lambda: tools.StartTool().execute({"supplier_statement": theirs, "company": company}), "one company"
	)
	out = summary.start("Administrator", supplier_statement=theirs)
	assert frappe.db.get_value("Kashef Reconciliation", out["reconciliation"], "company") == other


def desk_rejects_mixed_links_and_needs_company(company, other):
	theirs = ingest.ingest_file("Administrator", _sap_url(), side="supplier", company=other)["statement"]
	rec = frappe.get_doc(
		{"doctype": "Kashef Reconciliation", "company": company, "supplier_statement": theirs}
	)
	_expect_error(rec.insert, "belongs to company")
	_expect_error(
		lambda: frappe.get_doc({"doctype": "Kashef Reconciliation", "party_label": "x"}).insert(), "company"
	)
	_expect_error(
		lambda: frappe.get_doc({"doctype": "Kashef Statement", "side": "Supplier Statement"}).insert(),
		"company",
	)


CHECKS = [
	("1 unknown layout -> Needs Side, nothing read, Read File refused", unknown_layout_needs_side, 1),
	(
		"3 supplier signals -> Supplier Statement (medium), party from the header",
		supplier_signals_decide_the_side,
		1,
	),
	("2 a proposed format can't be approved without a side", proposed_format_needs_a_side_to_approve, 1),
	("4 side locked once read", side_locked_once_read, 1),
	(
		"4 Change Side refused while a completed reconciliation uses the statement",
		change_side_refused_by_completed_reconciliation,
		1,
	),
	("4 Change Side re-links, re-runs and records", change_side_relinks_reruns_records, 1),
	("company: chat ingest without a company asks, creates nothing", ingest_without_company_asks, 2),
	("company: same file reused within a company, new under another", same_file_other_company_is_new, 2),
	(
		"company: start refuses mixed companies, takes the statements' company",
		start_refuses_mixed_companies,
		2,
	),
	(
		"company: Desk rejects mixed links; company is mandatory",
		desk_rejects_mixed_links_and_needs_company,
		2,
	),
]


def run():
	frappe.set_user("Administrator")
	companies = frappe.get_all("Company", pluck="name", order_by="creation")
	results = {}
	for label, fn, needs in CHECKS:
		if len(companies) < needs:
			results[label] = f"SKIP (needs {needs} companies)"
			continue
		try:
			fn(companies[0], companies[1] if len(companies) > 1 else None)
			results[label] = "PASS"
		except AssertionError as e:
			results[label] = f"FAIL: {e}"
		except Exception as e:
			results[label] = f"ERROR: {type(e).__name__}: {str(e)[:150]}"
		finally:
			frappe.db.rollback()
	for label, result in results.items():
		print(
			f"{result.split(':')[0]:<5} {label}"
			+ (f"  ({result})" if result not in ("PASS",) and not result.startswith("SKIP") else "")
		)
	return results
