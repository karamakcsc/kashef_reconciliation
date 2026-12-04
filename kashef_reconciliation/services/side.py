"""Which side a file is on, and what changing it means. Pure (no frappe import),
tested in tests/test_normalize_match.py.

An unknown spreadsheet layout used to default to "Our Books". A real PDF->Excel
supplier statement came out that way, though its header reads «اسم الحساب: …» with
debit/credit/balance columns, which is how a supplier's statement to us looks.
Now an unknown layout with no supplier signal has NO side, and a person
chooses.
"""

SIDES = ("Supplier Statement", "Our Books")
ALIASES = {
	"supplier": "Supplier Statement",
	"supplier_statement": "Supplier Statement",
	"supplier statement": "Supplier Statement",
	"ours": "Our Books",
	"our_books": "Our Books",
	"our books": "Our Books",
}
# The side may change only through change_side() once the statement was read.
LOCKED_STATUSES = ("Queued", "Reading", "Ready", "Needs Review")


def canonical(side):
	side = (side or "").strip()
	return ALIASES.get(side.lower(), side) if side else None


def resolve(given, kind, format_side=None, signals=()):
	"""(side or None, confidence, reasons).
	confidence: given / format / medium / unknown."""
	given = canonical(given)
	if kind == "Spreadsheet" and format_side in SIDES:
		# An approved format's side was chosen by an Accounts Manager for every
		# file with that layout; it beats a guess. On poc the agent sent our SAP
		# export as the supplier statement and the supplier's file as our books.
		return (
			format_side,
			"format",
			(["given_side_overridden_by_format"] if given and given != format_side else []),
		)
	if given in SIDES:
		# Kept, never refused: the person may know better (a supplier's file
		# kept as our copy). But a spreadsheet that names a supplier/customer
		# party while called our books is worth a warning
		# (books.statement_warnings: side_may_be_wrong).
		if given == "Our Books" and kind == "Spreadsheet" and signals:
			return given, "given", ["given_side_contradicts_file", *signals]
		return given, "given", []
	if kind == "Spreadsheet":
		if signals:
			return "Supplier Statement", "medium", list(signals)
		return None, "unknown", []
	return "Supplier Statement", "medium", ["image_or_pdf"]


def locked(status):
	return status in LOCKED_STATUSES


def relink_plan(statement, new_side, supplier_statement, our_statement):
	"""Field updates on one reconciliation after `statement` moved to `new_side`.
	It moves to the matching field when that field is free; otherwise it is only
	unlinked, and the reconciliation waits for the right file."""
	updates = {}
	if new_side == "Our Books" and supplier_statement == statement:
		updates["supplier_statement"] = None
		if not our_statement:
			updates["our_statement"] = statement
	elif new_side == "Supplier Statement" and our_statement == statement:
		updates["our_statement"] = None
		if not supplier_statement:
			updates["supplier_statement"] = statement
	return updates
