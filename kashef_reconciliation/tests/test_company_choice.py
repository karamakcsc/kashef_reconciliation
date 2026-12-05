"""The company is never filled in silently, in the chat too. Pure: no site;
frappe lookups and the chat conversation are patched. Run from the app folder:
../../env/bin/python -m unittest kashef_reconciliation.tests.test_company_choice
"""

import types
import unittest
from unittest import mock

from kashef_reconciliation.services import chat_link, ingest, permissions
from kashef_reconciliation.services import company as companies

COMPANIES = {"KCSC": ["KCSC", "KCSC", "KC"], "KCSC (Demo)": ["KCSC (Demo)", "KCSC (Demo)", "KD"]}


def rows(names):
	return [types.SimpleNamespace(name=n, company_name=n, abbr=COMPANIES[n][2]) for n in names]


class TestNamedIn(unittest.TestCase):
	def test_longer_name_wins(self):
		self.assertEqual(companies.named_in("طابق الكشف لشركة KCSC (Demo)", COMPANIES), {"KCSC (Demo)"})

	def test_short_name(self):
		self.assertEqual(companies.named_in("الشركة KCSC", COMPANIES), {"KCSC"})

	def test_not_named(self):
		self.assertEqual(companies.named_in("طابق كشف المورد هذا مع دفاترنا من SAP", COMPANIES), set())

	def test_whole_words_only(self):
		self.assertEqual(companies.named_in("KCSCX", COMPANIES), set())


class TestResolveCompany(unittest.TestCase):
	def resolve(self, visible):
		with mock.patch.object(permissions.frappe, "get_list", lambda *a, **kw: list(visible)):
			return permissions.resolve_company("u@example.com", None)

	def test_several_companies_and_none_given_asks(self):
		self.assertEqual(self.resolve(["KCSC", "KCSC (Demo)"]), (None, ["KCSC", "KCSC (Demo)"]))

	def test_one_company_is_taken(self):
		self.assertEqual(self.resolve(["KCSC (Demo)"]), ("KCSC (Demo)", ["KCSC (Demo)"]))


class TestCompanyFromUser(unittest.TestCase):
	def keep(self, passed, user_messages, in_chat=True, visible=("KCSC", "KCSC (Demo)")):
		from kashef_chat.api import chat

		session = {"messages": [{"r": "user", "t": t} for t in user_messages] + [{"r": "assistant", "t": "KCSC"}]}
		with (
			mock.patch.object(chat_link, "current_turn", lambda: ("s1", "t1") if in_chat else (None, None)),
			mock.patch.object(chat, "get_session", lambda name: session),
			mock.patch.object(chat_link.frappe, "get_list", lambda *a, **kw: rows(visible)),
			mock.patch.object(
				permissions, "resolve_company", lambda user, text: (text, [text]) if text in visible else (None, [])
			),
		):
			return chat_link.company_from_user("u@example.com", passed)

	def test_system_context_company_is_dropped(self):
		# The 2026-12-05 case: the user named no company, the model passed the
		# Global Defaults company.
		self.assertIsNone(self.keep("KCSC", ["طابق كشف المورد هذا مع دفاترنا من SAP", "نعم"]))

	def test_shorter_name_inside_the_users_choice_is_dropped(self):
		self.assertIsNone(self.keep("KCSC", ["للشركة KCSC (Demo)"]))

	def test_company_the_user_named_is_kept(self):
		self.assertEqual(self.keep("KCSC (Demo)", ["للشركة KCSC (Demo)"]), "KCSC (Demo)")
		self.assertEqual(self.keep("KCSC (Demo)", ["طابق", "KD"]), "KCSC (Demo)")

	def test_assistant_text_doesnt_count(self):
		self.assertIsNone(self.keep("KCSC", ["طابق"]))

	def test_outside_a_chat_kept_as_given(self):
		self.assertEqual(self.keep("KCSC", [], in_chat=False), "KCSC")


class TestReplies(unittest.TestCase):
	def test_only_company_is_named_in_the_reply(self):
		out = ingest._only_company({"company": "KCSC (Demo)", "reply_instructions": "X"}, None)
		self.assertEqual(out["company_chosen"], "only_company")
		self.assertTrue(out["reply_instructions"].startswith("Say that the company is KCSC (Demo)"))
		self.assertNotIn("company_chosen", ingest._only_company({"company": "KCSC"}, "KCSC"))

	def test_dropped_company_is_explained(self):
		from kashef_reconciliation import tools

		out = tools._company_note(ingest.needs_company(["KCSC", "KCSC (Demo)"]), "KCSC", None)
		self.assertIn("was not named by the user", out["reply_instructions"])
		self.assertEqual(out["company_candidates"], ["KCSC", "KCSC (Demo)"])


if __name__ == "__main__":
	unittest.main()


class TestStatementWarningsInReconciliationMessage(unittest.TestCase):
	"""A photo read in the background after its reconciliation was created had
	no message of its own: its warnings join the reconciliation's, once."""

	def notes(self, told, shown=()):
		warnings = {
			"KST-1": [{"code": "lines_with_doubts", "count": 6, "lines": "77, 82"}],
			"KST-2": [{"code": "our_books_all_cleared", "side": "Our Books", "count": 20}],
		}
		marked = {}
		with (
			mock.patch.object(chat_link.frappe, "db", types.SimpleNamespace(get_value=lambda *a, **kw: types.SimpleNamespace(supplier_statement="KST-1", our_statement="KST-2"))),
			mock.patch.object(chat_link.permissions, "can", lambda *a, **kw: True),
			mock.patch.object(chat_link.frappe, "get_doc", lambda dt, n: types.SimpleNamespace(name=n, extraction_status="Ready")),
			mock.patch.object(ingest, "describe", lambda st: {"warnings": warnings[st.name]}),
			mock.patch.object(chat_link, "told_codes", lambda n: set(told.get(n, ()))),
			mock.patch.object(chat_link, "mark_told", lambda n, w: marked.setdefault(n, [x["code"] for x in w])),
		):
			out = chat_link._statement_notes("u@example.com", "KRC-1", set(shown), "ar")
		return out, marked

	def test_untold_warnings_join_and_are_marked(self):
		out, marked = self.notes({}, shown={"our_books_all_cleared"})
		self.assertEqual(len(out), 1)
		self.assertTrue(out[0].startswith("⚠️ KST-1:"))
		self.assertEqual(marked, {"KST-1": ["lines_with_doubts"]})

	def test_told_before_is_not_repeated(self):
		out, marked = self.notes({"KST-1": ["lines_with_doubts"]}, shown={"our_books_all_cleared"})
		self.assertEqual((out, marked), ([], {}))
