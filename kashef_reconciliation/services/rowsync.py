"""Comparing and syncing document rows. Pure (no frappe import) so it is
unit-tested in tests/test_normalize_match.py.

- changes(): what a save would change in computed fields and child rows. The
  controllers reject a save from the form / Document Viewer / REST that changes
  lines or items: those change only through the review endpoints, which keep
  original_values and corrected_by.
- plan_items(): re-running matching updates rows whose pair is unchanged in
  place, and adds or removes only the rest. Replacing every row on every run
  flooded the activity log with deletes and inserts.
- review_state(): a Confirmed or Rejected row no longer needs review.
"""

from datetime import date, datetime
from decimal import Decimal

NUMERIC = ("Float", "Currency", "Percent")
INTEGER = ("Int", "Check")


def norm(value, fieldtype):
	"""One comparable value per field type, whatever shape the client sent."""
	if fieldtype in NUMERIC:
		try:
			return round(float(value or 0), 6)
		except (TypeError, ValueError):
			return value
	if fieldtype in INTEGER:
		try:
			return int(float(value or 0))
		except (TypeError, ValueError):
			return value
	if value is None or value == "":
		return ""
	if isinstance(value, datetime):
		return value.isoformat(sep=" ")[:19]
	if isinstance(value, date):
		return value.isoformat()
	if isinstance(value, Decimal):
		return str(value)
	text = str(value)
	if fieldtype == "Datetime":
		return text.replace("T", " ")[:19]
	return text


def field_changes(before, after, fields):
	"""fields: {fieldname: fieldtype}. Returns the names whose value differs."""
	return [f for f, t in fields.items() if norm(before.get(f), t) != norm(after.get(f), t)]


def row_changes(before_rows, after_rows, fields):
	"""Child rows keyed by name. Returns human-readable differences: added,
	removed, reordered or edited rows."""
	out = []
	before = {r.get("name"): r for r in before_rows}
	after = {r.get("name"): r for r in after_rows}
	for name in after:
		if name not in before:
			out.append(f"row added ({name or 'new'})")
	for name in before:
		if name not in after:
			out.append(f"row {name} removed")
	if [r.get("name") for r in before_rows if r.get("name") in after] != [
		r.get("name") for r in after_rows if r.get("name") in before
	]:
		out.append("rows reordered")
	for name, row in after.items():
		if name in before:
			changed = field_changes(before[name], row, fields)
			if changed:
				out.append(f"row {name}: {', '.join(changed)}")
	return out


def review_state(needs_review, prev_decision, same_inputs):
	"""(needs_review, review_decision) for an item after a run."""
	if not needs_review:
		return 0, "Not Required"
	if same_inputs and prev_decision in ("Confirmed", "Rejected"):
		# A person decided this row: it no longer needs review.
		return 0, prev_decision
	return 1, "Pending"


def plan_items(existing, new):
	"""existing: [{"name", "key", ...}], new: [{"key", ...}] in the new order.
	Returns [(existing_name or None, new_row)] in order, plus the names to remove.
	A row is reused when its (supplier line, our line) key is unchanged."""
	pool = {}
	for row in existing:
		pool.setdefault(row["key"], []).append(row["name"])
	plan = []
	for row in new:
		names = pool.get(row["key"])
		plan.append((names.pop(0) if names else None, row))
	remove = [n for names in pool.values() for n in names]
	return plan, remove
