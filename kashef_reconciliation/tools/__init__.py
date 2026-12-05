"""Kashef chat tools, registered in Frappe Assistant Core through the
`assistant_tools` hook, so the Desk chat and the mobile app (FAC over MCP)
get the same tools. FAC only loads hook tools while its `custom_tools` plugin
is enabled.

Each tool is a thin wrapper over services/ with the session user. The tools
can read files, start and summarise, and nothing more: corrections, accepting
or rejecting rows and completing a reconciliation are whitelisted Desk
endpoints that only a person's click reaches. What a tool returns never
contains statement lines or text read from a file.
"""

import frappe
from frappe_assistant_core.core.base_tool import BaseTool

from kashef_reconciliation.services import chat_link, ingest, summary


class KashefToolError(Exception):
	"""A failed tool call, raised instead of returned (see _safe_execute)."""


class _KashefReconTool(BaseTool):
	def __init__(self):
		super().__init__()
		self.category = "Kashef Reconciliation"
		self.source_app = "kashef_reconciliation"
		self.requires_permission = "Kashef Reconciliation"

	def _safe_execute(self, arguments):
		"""FAC's _safe_execute turns an exception into {"success": False, ...} and
		RETURNS it; its MCP server (mcp/server.py) then answers isError=false with
		the failure in the body, and clients treat it as a result. Raising here
		keeps FAC's logging (done inside super) and lets MCP send isError=true;
		the in-process Kashef chat (tool_registry.execute_tool) already raised on
		success=false, so it sees the same "Tool error" as before."""
		result = super()._safe_execute(arguments)
		if isinstance(result, dict) and result.get("success") is False:
			raise KashefToolError(
				f"{result.get('error_type') or 'Error'}: {result.get('error') or 'Tool failed'}"
			)
		return result


def _company_note(out, passed, kept):
	"""Tell the agent when the company it passed was dropped because the user
	never named it (chat_link.company_from_user)."""
	if passed and not kept and isinstance(out, dict) and out.get("needs_company"):
		out["company_given"] = None
		out["reply_instructions"] = (
			f"The company you passed ({str(passed)[:80]}) was not named by the user in this chat; the System "
			"Context company is a default, not the user's choice. " + out.get("reply_instructions", "")
		)
	return out


class IngestFileTool(_KashefReconTool):
	def __init__(self):
		super().__init__()
		self.name = "kashef_recon_ingest_file"
		self.requires_permission = "Kashef Statement"
		self.description = (
			"Read an uploaded statement-of-account file for supplier reconciliation and store it as a Kashef Statement. "
			"Use it when the user wants to reconcile/compare a supplier's statement (كشف حساب المورد) with our books "
			"(e.g. an SAP vendor line-item export). Pass the file_url from the attachment line exactly. One call per file. "
			"Photos and scanned PDFs are read in the background (status Queued/Reading); spreadsheets are read at once. "
			"Returns status and counts only, never the lines. Once both files are ingested, call "
			"kashef_recon_start right away (or kashef_recon_find_open first) even if a photo is still Queued/Reading: "
			"matching runs when reading finishes and the result is posted to this chat automatically. If needs_company is true, nothing was created: ask the user which company (candidates are listed) and call "
			"again with company. If needs_side is true (an unknown spreadsheet layout), NOTHING was read: ask the user "
			"whether it is the supplier's statement or our books, then call this tool again with the same file_url and side. "
			"If `warnings` is not empty (side may be wrong, our books all cleared, written total mismatch, lines with "
			"doubts), tell the user each one: the file is kept, never refused; they change a side or correct lines in Desk."
		)
		self.inputSchema = {
			"type": "object",
			"properties": {
				"file_url": {"type": "string", "description": "file_url of the uploaded attachment"},
				"side": {
					"type": "string",
					"enum": ["auto", "supplier_statement", "our_books"],
					"description": "auto unless the USER said which file is which. Never guess from file names or content; "
					"a known layout (e.g. our SAP export) sets its side itself.",
				},
				"supplier": {"type": "string", "description": "Supplier name or ID, if the user said it"},
				"company": {
					"type": "string",
					"description": "Only a company the USER named in this chat. Never the System Context company or a "
					"default: leave it out and the tool asks when the user can access several companies.",
				},
			},
			"required": ["file_url"],
		}

	def execute(self, arguments):
		session, turn = chat_link.current_turn()
		company = chat_link.company_from_user(frappe.session.user, arguments.get("company"))
		out = _company_note(
			ingest.ingest_file(
				frappe.session.user,
				arguments["file_url"],
				side=arguments.get("side") or "auto",
				supplier=arguments.get("supplier"),
				company=company,
				chat_session=session,
				chat_turn_id=turn,
			),
			arguments.get("company"),
			company,
		)
		if session and out.get("statement") and out.get("warnings"):
			# The agent tells these now (reply_instructions); a later message
			# from a background read doesn't repeat them.
			chat_link.mark_told(out["statement"], out["warnings"])
		return out


class FindOpenTool(_KashefReconTool):
	def __init__(self):
		super().__init__()
		self.name = "kashef_recon_find_open"
		self.description = (
			"List open supplier reconciliations and statements (read but not yet reconciled) the user can see, best "
			"match first: same chat, same supplier or party code, company, last 30 days. Use it when the user uploads "
			"one side now and the other side was uploaded earlier, or says 'continue the reconciliation'. Paste "
			"markdown_list as-is and ALWAYS ask the user which one before calling kashef_recon_start."
		)
		self.inputSchema = {
			"type": "object",
			"properties": {
				"supplier": {"type": "string"},
				"party_code": {
					"type": "string",
					"description": "Vendor/account code, e.g. from an SAP export",
				},
				"company": {"type": "string"},
			},
		}

	def execute(self, arguments):
		session, _turn = chat_link.current_turn()
		return summary.find_open(
			frappe.session.user,
			chat_session=session,
			supplier=arguments.get("supplier"),
			party_code=arguments.get("party_code"),
			company=arguments.get("company"),
		)


class StartTool(_KashefReconTool):
	def __init__(self):
		super().__init__()
		self.name = "kashef_recon_start"
		self.description = (
			"Create a supplier reconciliation from a supplier-statement Kashef Statement and an our-books Kashef "
			"Statement (either may be added later), or add a statement to an existing open reconciliation the user "
			"chose. Matching is deterministic and runs on the server. Returns the summary: paste its markdown_summary "
			"as-is, then its open_document_tag. Never call it to link an earlier reconciliation without the user's confirmation. "
			"Never present the gap as final unless gap_is_final is true; with a warning (warning_codes) say what it "
			"means and that corrections and decisions are made by the user in the document (open_document_tag)."
		)
		self.inputSchema = {
			"type": "object",
			"properties": {
				"supplier_statement": {
					"type": "string",
					"description": "Kashef Statement name (KST-...), side Supplier Statement",
				},
				"our_statement": {
					"type": "string",
					"description": "Kashef Statement name (KST-...), side Our Books",
				},
				"reconciliation": {
					"type": "string",
					"description": "Existing open reconciliation (KRC-...) the user chose",
				},
				"supplier": {"type": "string"},
				"company": {"type": "string"},
				"period_from": {
					"type": "string",
					"description": "YYYY-MM-DD, only if the user gave a period",
				},
				"period_to": {"type": "string", "description": "YYYY-MM-DD"},
			},
		}

	def execute(self, arguments):
		session, turn = chat_link.current_turn()
		company = chat_link.company_from_user(frappe.session.user, arguments.get("company"))
		return _company_note(
			summary.start(
				frappe.session.user,
				supplier_statement=arguments.get("supplier_statement"),
				our_statement=arguments.get("our_statement"),
				reconciliation=arguments.get("reconciliation"),
				supplier=arguments.get("supplier"),
				company=company,
				period_from=arguments.get("period_from"),
				period_to=arguments.get("period_to"),
				chat_session=session,
				chat_turn_id=turn,
			),
			arguments.get("company"),
			company,
		)


class GetSummaryTool(_KashefReconTool):
	def __init__(self):
		super().__init__()
		self.name = "kashef_recon_get_summary"
		self.description = (
			"Current summary of a supplier reconciliation (KRC-...): counts, totals, gap (final or before review), "
			"independent check and up to 10 rows needing attention. Reflects corrections and decisions made in Desk. "
			"Paste markdown_summary as-is (it is already in the user's language and includes the attention table), "
			"then its open_document_tag exactly. Never call the gap final unless gap_is_final is true; mention every "
			"warning first; corrections and decisions are the user's, in the document."
		)
		self.inputSchema = {
			"type": "object",
			"properties": {"reconciliation": {"type": "string", "description": "KRC-..."}},
			"required": ["reconciliation"],
		}

	def execute(self, arguments):
		return summary.get_summary(frappe.session.user, arguments["reconciliation"])
