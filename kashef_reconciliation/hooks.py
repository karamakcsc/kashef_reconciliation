app_name = "kashef_reconciliation"
app_title = "Kashef Reconciliation"
app_publisher = "KCSC"
app_description = "Supplier statement reconciliation for Kashef (Desk + chat tools)"
app_email = "claude@kcsc.com.jo"
app_license = "mit"
app_logo_url = "/assets/kashef_reconciliation/icons/reconciliation.svg"
app_home = "/desk/reconciliation"

# The Apps menu (sidebar header) and the apps screen list only apps that
# declare this; without it the app is installed but missing from both.
add_to_apps_screen = [
	{
		"name": app_name,
		"logo": app_logo_url,
		"title": app_title,
		"route": app_home,
		# erpnext is a required app; its check hides the app from website users only.
		"has_permission": "erpnext.check_app_permission",
	}
]

# kashef_chat provides the file reader, the LLM providers and the chat;
# erpnext provides Supplier and Company; the chat tools subclass Frappe
# Assistant Core's BaseTool directly. Written as org/repo so a missing app
# fails with "App <name> not in apps.txt" instead of a bare
# InvalidRemoteException (kashef_chat's hooks.py explains). All three must
# already be fetched into the bench: required_apps installs them on the site,
# it does not download them.
required_apps = [
	"buildswithpaul/frappe_assistant_core",
	"karamakcsc/kashef_chat",
	"frappe/erpnext",
]

# Chat tools, loaded by Frappe Assistant Core's ToolRegistry only while its
# `custom_tools` plugin is enabled. Through FAC they reach both the Desk chat
# and the mobile app (MCP).
assistant_tools = [
	"kashef_reconciliation.tools.IngestFileTool",
	"kashef_reconciliation.tools.FindOpenTool",
	"kashef_reconciliation.tools.StartTool",
	"kashef_reconciliation.tools.GetSummaryTool",
]

# A new chat's Note only exists after the turn; fill in chat_session on what
# the turn's tools created (see services/chat_link.py).
kashef_chat_on_turn_saved = ["kashef_reconciliation.services.chat_link.on_turn_saved"]

# In Kashef chat, references to these open the real Desk form instead of the
# generic Document Viewer (which offers Save/Submit and shows header fields only;
# review and completion belong in the form).
kashef_chat_open_in_desk = ["Kashef Reconciliation", "Kashef Statement"]

# Statements and ledger exports attached in a chat: their content never goes
# into the chat model's message; the model gets the file_url and a note to use
# the tools (see services/chat_claims.py).
kashef_chat_attachment_claims = ["kashef_reconciliation.services.chat_claims.claim_attachment"]

fixtures = [{"dt": "Kashef Statement Format", "filters": [["name", "in", ["SAP FBL1N"]]]}]
