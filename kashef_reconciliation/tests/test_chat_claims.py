"""Chat attachments this app claims (services/chat_claims.py), through
kashef_chat's real file reader. Pure: no site; the Statement Format lookup,
the File record and the cache are patched. Run from the app folder:
../../env/bin/python -m unittest kashef_reconciliation.tests.test_chat_claims
"""

import io
import os
import tempfile
import types
import unittest
from unittest import mock

import openpyxl

from kashef_chat.utils import file_reader
from kashef_reconciliation.services import chat_claims, extract

FIX = os.environ.get("KASHEF_RECON_FIXTURES") or os.path.join(os.path.dirname(__file__), "fixtures")
HOOK = "kashef_reconciliation.services.chat_claims.claim_attachment"


def xlsx_bytes(rows):
	wb = openpyxl.Workbook()
	for r in rows:
		wb.active.append(r)
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


def sap_bytes():
	with open(os.path.join(FIX, "sap_fbl1n_sample.xlsx"), "rb") as fh:
		return fh.read()


LEDGER = [
	["التاريخ", "البيان", "مدين", "دائن", "الرصيد"],
	["2026-01-03", "فاتورة 101", 500, None, 500],
	["2026-01-09", "دفعة", None, 300, 200],
]
PLAIN = [["Item", "Warehouse", "Qty"], ["Bolt M8", "Main", 120], ["Nut M8", "Main", 300]]


class _Cache:
	def get_value(self, *a, **kw):
		return None

	def set_value(self, *a, **kw):
		pass


class TestDecide(unittest.TestCase):
	def test_reasons(self):
		self.assertEqual(chat_claims.decide(["a", "b", "c"], [("a", "b", "c")], "Approved"), "approved_format")
		self.assertEqual(chat_claims.decide(LEDGER[0], [tuple(r) for r in LEDGER]), "debit_credit_ledger")
		self.assertIsNone(chat_claims.decide(PLAIN[0], [tuple(r) for r in PLAIN]))

	def test_unapproved_format_is_not_enough(self):
		self.assertIsNone(chat_claims.decide(PLAIN[0], [tuple(r) for r in PLAIN], "Draft"))


class TestClaimThroughFileReader(unittest.TestCase):
	"""kashef_chat's read_attachments with this app's hook registered."""

	def read(self, content, ext, fmt_status=None):
		fd, path = tempfile.mkstemp(suffix="." + ext)
		os.write(fd, content)
		os.close(fd)
		self.addCleanup(os.remove, path)
		doc = types.SimpleNamespace(file_name="f." + ext, validate_file_path=lambda: None, get_full_path=lambda: path)
		fmt = types.SimpleNamespace(status=fmt_status) if fmt_status else None
		with (
			mock.patch.object(file_reader, "_get_readable_file", return_value=doc),
			mock.patch.object(file_reader.frappe, "session", types.SimpleNamespace(user="u@example.com")),
			mock.patch.object(file_reader.frappe, "log_error", lambda **kw: self.fail(kw)),
			mock.patch.object(file_reader.frappe, "get_hooks", lambda name: [HOOK] if name == file_reader.CLAIM_HOOK else []),
			mock.patch.object(file_reader.frappe, "get_attr", lambda p: chat_claims.claim_attachment),
			mock.patch.object(file_reader.frappe, "cache", _Cache()),
			mock.patch.object(extract, "find_format", lambda headers: ("sig", fmt)),
		):
			return file_reader.read_attachments([{"name": "f." + ext, "mime": "x", "url": "/private/files/f." + ext}])[0]

	def test_sap_export_with_approved_format_is_claimed(self):
		context = self.read(sap_bytes(), "xlsx", "Approved")
		self.assertNotIn("<file_content", context)
		self.assertIn("kashef_recon_ingest_file", context)
		self.assertIn("/private/files/f.xlsx", context)

	def test_ledger_is_claimed_without_a_format(self):
		context = self.read(xlsx_bytes(LEDGER), "xlsx")
		self.assertNotIn("<file_content", context)
		self.assertNotIn("فاتورة 101", context)

	def test_plain_sheet_reaches_the_model_as_before(self):
		context = self.read(xlsx_bytes(PLAIN), "xlsx")
		self.assertIn("<file_content", context)
		self.assertIn("Bolt M8", context)

	def test_not_a_spreadsheet_is_left_alone(self):
		self.assertIsNone(chat_claims.claim_attachment(content=b"%PDF-1.4", ext="pdf"))


if __name__ == "__main__":
	unittest.main()
