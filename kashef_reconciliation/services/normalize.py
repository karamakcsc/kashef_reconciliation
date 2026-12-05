"""raw -> normalized, in Python, never by the model. Pure: no frappe import, so
tests/test_normalize_match.py runs without a site.

Phase 0 (handwritten statement spike, 2026-11-04) set these rules:
- The model returns cells as [{column, value, uncertain}]. A positional array
  failed: gpt-4.1-mini dropped the all-empty "ت" column in every row and
  shifted every value one column.
- Column roles come from CONTENT, not from the model's labels. In the same runs
  the model put the invoice number under "ت", the date under "رقم الفاتورة" and
  the amount under "تاريخها". The date column is the one whose values contain
  "/". The invoice column is the nearest numeric column BEFORE it in
  columns_raw order, the amount column the nearest one AFTER it. That survives
  a consistent label shift because the order is preserved.
- Raw values are kept forever; normalized values are derived and correctable.
"""

import hashlib
import re
import unicodedata
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from itertools import pairwise

from kashef_reconciliation.services import glyphs

DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
FIELDS = ("invoice_no", "doc_date", "amount")
Q3 = Decimal("0.001")


def to_ascii(s):
	return ("" if s is None else str(s)).translate(DIGITS).strip()


def parse_invoice(raw, regex=None):
	text = to_ascii(raw)
	if regex:
		m = re.match(regex, text)
		if m:
			text = m.group(1)
	digits = re.sub(r"\D", "", text)
	if digits:
		return str(int(digits))
	# Non-numeric references are kept as-is (minus spaces) so they can still pair.
	return re.sub(r"\s+", "", text) or None


# A "number" written with exactly two decimals: on KRC-2026-00028 (demo, a
# debit/credit ledger) the supplier typed the amount "١٩١.٤٠ف" into the details
# column, and parse_invoice turned it into invoice no. 19140.
AMOUNT_LIKE = re.compile(r"\d+(?:,\d{3})*[.٫]\d{2}|\d+,\d{2}")
INVOICE_SUFFIX = re.compile("[\u0641\ufed1-\ufed4\\s]")  # ف in any presentation form, spaces


def invoice_is_amount(raw, amount, tolerance=Decimal("0.005")):
	"""Whether an invoice cell holds the line's own amount instead of a number:
	a decimal separator followed by exactly two digits (after the trailing «ف»
	and spaces are dropped), worth the line's amount within `tolerance`."""
	if amount is None:
		return False
	text = INVOICE_SUFFIX.sub("", to_ascii(raw))
	if not AMOUNT_LIKE.fullmatch(text):
		return False
	value = parse_amount(text.replace("٫", "."))
	return value is not None and abs(abs(value) - abs(Decimal(str(amount)))) <= tolerance


def drop_amount_invoice(line):
	"""invoice_no = None and the `invoice_is_amount` flag when the invoice cell is
	the amount. invoice_no_raw is kept, so the reviewer still sees what was
	written. A flagged line always goes to review."""
	if line.get("invoice_no") and invoice_is_amount(line.get("invoice_no_raw"), line.get("amount")):
		line["invoice_no"] = None
		line["check_flags"] = [*(line.get("check_flags") or []), "invoice_is_amount"]
	return line


def parse_amount(raw):
	if isinstance(raw, int | float | Decimal):
		return Decimal(str(raw)).quantize(Q3, rounding=ROUND_HALF_UP)
	s = re.sub(r"[^\d,.\-]", "", to_ascii(raw))
	if not s or s in "-.,":
		return None
	if "," in s and "." in s:
		s = s.replace(",", "")
	elif "," in s:
		# Handwritten statements here use the comma as the decimal separator
		# ("297,50", "414,60"); a comma followed by exactly 3 digits is a
		# thousands separator instead.
		s = s.replace(",", "") if re.search(r",\d{3}$", s) else s.replace(",", ".")
	try:
		return Decimal(s).quantize(Q3, rounding=ROUND_HALF_UP)
	except InvalidOperation:
		return None


def parse_date(raw, fmt="auto"):
	if isinstance(raw, datetime):
		return raw.date()
	if isinstance(raw, date):
		return raw
	parts = [p for p in re.split(r"[/\-.\s]+", to_ascii(raw)) if p]
	if len(parts) != 3 or not all(p.isdigit() for p in parts):
		return None
	if fmt == "YMD" or (fmt == "auto" and len(parts[0]) == 4):
		y, m, d = parts
	elif fmt == "MDY":
		m, d, y = parts
	else:
		d, m, y = parts
	y = int(y) + (2000 if len(y) <= 2 else 0)
	try:
		return date(y, int(m), int(d))
	except ValueError:
		return None


# Amount cells often carry the currency ("٣٨٠٠ دينار" on a real statement, Phase 1).
# "Same as above" marks; a lone "/" is not one (invoice numbers are written "86/").
DITTO = re.compile(r"^\s*(〃|״|\"|''|“|”|//|=|-{2,}|ـ{2,})\s*$")
CURRENCY_WORDS = re.compile(r"(دينار|دينا\b|دنانير|د\.?\s?[اأ]\.?|فلس|ريال|درهم|دولار|jod|jd|usd|\$)", re.IGNORECASE)


# ---------------------------------------------------------------- side signals

PRESENTATION = re.compile("[\ufb50-\ufdff\ufe70-\ufefe]")
ACCOUNT_NAME = re.compile(r"اسم\s*الحساب")
LEDGER_WORDS = ("مدين", "دائن", "رصيد", "debit", "credit", "balance")


def unpresent(text):
	"""Arabic presentation-form glyphs (PDF->Excel conversions) -> ordinary letters."""
	import unicodedata

	text = "" if text is None else str(text)
	return PRESENTATION.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), text)


def sheet_side_signals(rows, scan=30):
	"""(signals, party) hinting that a spreadsheet is a SUPPLIER's statement:
	- account_name_header: a cell like «اسم الحساب: <party>» near the top
	  (party is what remains of that cell, in either visual order);
	- debit_credit_balance: at least two of debit/credit/balance in the header row;
	- presentation_forms: Arabic presentation-form text, i.e. a PDF->Excel
	  conversion of a document someone sent us.
	Our own ERP exports have none of these."""
	signals, party = [], None
	top = rows[:scan]
	for row in top:
		for cell in row:
			if cell in (None, ""):
				continue
			raw = str(cell)
			if "presentation_forms" not in signals and PRESENTATION.search(raw):
				signals.append("presentation_forms")
			text = unpresent(raw)
			if "account_name_header" not in signals and ACCOUNT_NAME.search(text):
				signals.append("account_name_header")
				rest = re.sub(r"[-:：\s]+", " ", ACCOUNT_NAME.sub(" ", text)).strip()
				party = rest[:140] or None
	header = rows[find_header_row(rows)] if rows else []
	header_text = " ".join(unpresent(h).lower() for h in header if h not in (None, ""))
	if sum(1 for w in LEDGER_WORDS if w in header_text) >= 2:
		signals.append("debit_credit_balance")
	return signals, party


def with_year(d, year):
	"""The same day and month in another year (29 Feb -> 28 Feb)."""
	try:
		return d.replace(year=int(year))
	except ValueError:
		return d.replace(year=int(year), day=28)


# Words that start the activity/address part of a letterhead, after the name.
LETTERHEAD_STOP = re.compile(
	r"\s(?:كافة|كافه|لتجارة|للتجارة|تجارة|لأعمال|لاعمال|أعمال|اعمال|أشغال|اشغال|مقاولات|لصناعة|صناعة|"
	r"توريد|خلوي|هاتف|تلفون|موبايل|جوال|ص\.ب|العنوان|شارع|خلف|بجانب|مقابل)\s"
)


def party_name(text, max_len=60):
	"""The party's name from a letterhead the model returned as one line
	("<name> كافة اشغال الالمنيوم - ... خلوي 079..." on a real statement): first
	line, first segment, cut where the activity/address words start, at most
	max_len characters on a word boundary."""
	text = (text or "").strip()
	if not text:
		return ""
	first = re.split(r"\s+[-–|•]\s+|[\n\r]+", text)[0].strip()
	m = LETTERHEAD_STOP.search(f" {first} ")
	if m and m.start() > 0:
		first = first[: m.start()].strip()
	if len(first) > max_len:
		first = first[:max_len].rsplit(" ", 1)[0].strip() or first[:max_len]
	return first


def _looks_numeric(v):
	text = CURRENCY_WORDS.sub("", to_ascii(v))
	return bool(re.search(r"\d", text)) and bool(re.fullmatch(r"[\d,.\s\-]+", text))


# ---------------------------------------------------------------- image readings


def assign_roles(output):
	"""Column roles for one page reading: {"date", "invoice", "amount", "balance", "label_shift"}."""
	columns = list(output.get("columns_raw") or [])
	values = {}
	for row in output.get("rows") or []:
		for cell in row.get("cells") or []:
			col = cell.get("column") or ""
			if col not in columns:
				columns.append(col)
			if (cell.get("value") or "").strip():
				values.setdefault(col, []).append(cell["value"])

	def share(col, test):
		vals = values.get(col) or []
		return sum(1 for v in vals if test(v)) / len(vals) if vals else 0

	roles = {"date": None, "invoice": None, "amount": None, "balance": None, "label_shift": False}
	if not columns:
		return roles
	date_col = max(columns, key=lambda c: share(c, lambda v: "/" in v))
	if share(date_col, lambda v: "/" in v) < 0.5:
		return roles
	numeric = [c for c in columns if c != date_col and share(c, _looks_numeric) >= 0.6]
	before = [c for c in numeric if columns.index(c) < columns.index(date_col)]
	after = [c for c in numeric if columns.index(c) > columns.index(date_col)]
	roles.update(
		date=date_col,
		invoice=before[-1] if before else None,
		amount=after[0] if after else None,
		balance=after[1] if len(after) > 1 else None,
		label_shift="تاريخ" not in date_col and "date" not in date_col.lower(),
	)
	return roles


def lines_from_reading(output, page=1, unit_label=None):
	"""Normalized lines from one page's structured reading."""
	roles = assign_roles(output)
	lines = []
	above = {}  # role -> the last value written, for ditto marks
	note_above = ""
	for idx, row in enumerate(output.get("rows") or [], 1):
		cells = {c.get("column"): c for c in row.get("cells") or []}

		def get(role, cells=cells):
			cell = cells.get(roles[role]) if roles[role] else None
			return (cell or {}).get("value") or "", bool((cell or {}).get("uncertain"))

		def value(role, raw):
			# A ditto mark means the value above; the raw keeps the mark.
			if DITTO.match(raw or ""):
				return above.get(role, "")
			if raw:
				above[role] = raw
			return raw

		inv_raw, inv_u = get("invoice")
		date_raw, date_u = get("date")
		amt_raw, amt_u = get("amount")
		bal_raw, _ = get("balance")
		if not (inv_raw or date_raw or amt_raw):
			continue
		inv_val, date_val, amt_val = value("invoice", inv_raw), value("date", date_raw), value("amount", amt_raw)
		outside = any(
			(cells.get(roles[r]) or {}).get("outside_column") for r in ("invoice", "date", "amount") if roles[r]
		)
		note = (row.get("annotation") or "").strip()
		if DITTO.match(note):
			note = note_above
		note_above = note
		used = {roles[r] for r in ("invoice", "date", "amount", "balance") if roles[r]}
		remarks = " ".join(
			(c.get("value") or "").strip()
			for col, c in cells.items()
			if col not in used and _is_remark(c.get("value"))
		)
		# Layer 2: the glyphs the reader listed must spell the value it wrote.
		glyph_mismatch = []
		for field, role, parse in (
			("invoice_no", "invoice", parse_invoice),
			("doc_date", "date", parse_date),
			("amount", "amount", parse_amount),
		):
			cell = cells.get(roles[role]) if roles[role] else None
			if cell and "glyphs" in cell and glyphs.disagrees(field, cell.get("glyphs"), cell.get("value"), parse):
				glyph_mismatch.append(field)
		flags = ["value_outside_column"] if outside else []
		if glyph_mismatch:
			flags.append("glyph_value_mismatch")
		lines.append(
			{
				"page": page,
				"unit_label": unit_label or f"Page {page}",
				"row_index": idx,
				"invoice_no_raw": inv_raw,
				"invoice_no": parse_invoice(inv_val),
				"doc_date_raw": date_raw,
				"doc_date": parse_date(date_val),
				"amount_raw": amt_raw,
				"amount": parse_amount(amt_val),
				"annotation": note[:500],
				"balance": parse_amount(bal_raw) if bal_raw else None,
				"uncertain_fields": [
					f for f, u in (("invoice_no", inv_u), ("doc_date", date_u), ("amount", amt_u)) if u
				],
				"struck": bool(row.get("struck")),
				"remarks": remarks[:500],
				"check_flags": flags,
				"glyph_mismatch_fields": glyph_mismatch,
			}
		)
		drop_amount_invoice(lines[-1])
	return lines, roles


def _is_remark(value):
	# A short index number in "ت" is not a remark.
	text = (value or "").strip()
	return bool(text) and not _looks_numeric(text)


def dedup_overlap(lines, window=4):
	"""Split/strip mode: a row whose normalized (invoice, date, amount) equals one
	of the previous `window` kept rows is the same row seen in two overlapping
	parts. window=4 because 2 x SPLIT_OVERLAP = 12% of the page height, about 4
	ruled rows. Exact-triple equality only, so two different rows are never
	merged; the cost is that a misread in one part keeps the duplicate. (In the
	Phase 0 runs the model merged the halves itself: 0 duplicates in 12 runs.)"""
	kept, dropped = [], 0
	for line in lines:
		key = tuple(line.get(f) for f in FIELDS)
		if any(key == tuple(k.get(f) for f in FIELDS) for k in kept[-window:]):
			dropped += 1
			continue
		kept.append(line)
	return kept, dropped


def align(a_lines, b_lines):
	"""Needleman-Wunsch on row order between two readings of the same page.
	Substitution score = equal fields + 0.5 so a same-position row with every
	field different still aligns instead of becoming two gaps. Returns
	{a_index: b_index}."""
	n, m = len(a_lines), len(b_lines)
	gap = -0.5

	def sub(i, j):
		return sum(a_lines[i].get(f) == b_lines[j].get(f) for f in FIELDS) + 0.5

	dp = [[0.0] * (m + 1) for _ in range(n + 1)]
	for i in range(1, n + 1):
		dp[i][0] = i * gap
	for j in range(1, m + 1):
		dp[0][j] = j * gap
	for i in range(1, n + 1):
		for j in range(1, m + 1):
			dp[i][j] = max(dp[i - 1][j - 1] + sub(i - 1, j - 1), dp[i - 1][j] + gap, dp[i][j - 1] + gap)
	i, j, pairs = n, m, {}
	while i > 0 and j > 0:
		if dp[i][j] == dp[i - 1][j - 1] + sub(i - 1, j - 1):
			pairs[i - 1] = j - 1
			i, j = i - 1, j - 1
		elif dp[i][j] == dp[i - 1][j] + gap:
			i -= 1
		else:
			j -= 1
	return pairs


def second_read_values(primary, second):
	"""{primary_index: {field: second_value}} for every aligned row; a primary
	row with no counterpart gets every field as None (the second reader didn't
	see it at all, which is itself a disagreement)."""
	pairs = align(primary, second)
	out = {}
	for i in range(len(primary)):
		j = pairs.get(i)
		out[i] = {f: (second[j].get(f) if j is not None else None) for f in FIELDS}
	return out


def consensus(primary, second, third):
	"""Tie-break by a third, independent reading (consensus_mode "Tie-break").
	Each reading is aligned to the primary by row order. Per field, the value two
	readers agree on wins; with no two agreeing the primary's value stays.
	Returns (lines, disagree, votes):
	  lines     copies of the primary lines with the winning values
	  disagree  indexes where the three readers did not all agree on every
	            field: these lines get "readers_disagree" (review unless
	            our books match them exactly, match.INFO_ON_EXACT_MATCH)
	  votes     {index: {field: [primary, second, third]}} for the reviewer
	The raw values stay the primary's, so a reviewer sees what it read."""
	s_vals = second_read_values(primary, second)
	t_vals = second_read_values(primary, third)
	out, disagree, votes = [], set(), {}
	for i, line in enumerate(primary):
		new = dict(line)
		for f in FIELDS:
			p, s, t = (line.get(f), s_vals[i].get(f), t_vals[i].get(f))
			ps, pt, st = _eq(p, s), _eq(p, t), _eq(s, t)
			if not (ps and pt):
				disagree.add(i)
				votes.setdefault(i, {})[f] = [_s(p), _s(s), _s(t)]
			if st and not ps and s is not None:
				new[f] = s
		out.append(new)
	return out, disagree, votes


def _eq(a, b):
	if a is None or b is None:
		return a is None and b is None
	return str(a) == str(b)


def _s(v):
	return None if v is None else str(v)


LEDGER_DEBIT = ("مدين", "debit")
LEDGER_CREDIT = ("دائن", "credit")


def is_debit_credit_ledger(headers):
	"""A statement with separate debit and credit columns (مدين / دائن, usually
	with a running balance). Read by ledger_lines, without a format: on poc
	such a file (الرصيد / دائن له / مدين عليه / تفاصيل / التاريخ) got a proposed
	format that mapped "details" to the invoice no. and the balance to a date."""
	cells = [unicodedata.normalize("NFKC", str(h or "")).strip().lower() for h in headers]
	debit = {i for i, c in enumerate(cells) if any(w in c for w in LEDGER_DEBIT)}
	credit = {i for i, c in enumerate(cells) if any(w in c for w in LEDGER_CREDIT)}
	return bool(debit and credit and debit != credit)


LEDGER_ROLES = {
	"debit": ("مدين", "debit"),
	"credit": ("دائن", "credit"),
	"balance": ("رصيد", "balance"),
	"doc_date": ("تاريخ", "date"),
	"invoice_no": (
		"تفاصيل",
		"البيان",
		"بيان",
		"رقم",
		"مستند",
		"فاتورة",
		"details",
		"reference",
		"ref",
		"doc",
	),
}
LEDGER_TOTAL_WORDS = ("اجمالي", "إجمالي", "مجموع", "total")


def ledger_columns(headers):
	"""{role: column index} for a debit/credit ledger, found by header words.
	No model and no approval: these five headers mean the same in every such
	ledger (on poc: الرصيد / دائن له / مدين عليه / تفاصيل / التاريخ)."""
	cells = [unicodedata.normalize("NFKC", str(h or "")).strip().lower() for h in headers]
	cols = {}
	for role, words in LEDGER_ROLES.items():
		for i, c in enumerate(cells):
			if c and i not in cols.values() and any(w in c for w in words):
				cols[role] = i
				break
	return cols


def ledger_lines(rows, header_index=None):
	"""Lines from a debit/credit ledger, as they are: every row with a debit or a
	credit is a line, amount = debit - credit. Invoices (debit, owed by us) come
	out positive and payments negative, the same convention as our normalized
	SAP lines (vendor invoices negated). The written total row (no date, a
	"total" label) is the check. Returns (lines, info) like sheet_lines, plus
	the running balance on each line for running_balance_breaks."""
	header_index = find_header_row(rows) if header_index is None else header_index
	headers = [("" if h is None else str(h).strip()) for h in rows[header_index]]
	cols = ledger_columns(headers)

	def cell(row, role):
		i = cols.get(role)
		return row[i] if i is not None and i < len(row) else None

	lines, total_row, seen, copies = [], None, set(), 0
	for n, row in enumerate(rows[header_index + 1 :], header_index + 2):
		debit, credit = parse_amount(cell(row, "debit")), parse_amount(cell(row, "credit"))
		if debit is None and credit is None:
			continue
		ref, raw_date = cell(row, "invoice_no"), cell(row, "doc_date")
		# In a running ledger two real rows can't share reference, date, debit,
		# credit AND balance: such a row is a pasted copy (on poc a whole section
		# was repeated below the data, across 16,384 columns).
		key = (str(ref), str(raw_date), debit, credit, parse_amount(cell(row, "balance")))
		if key in seen:
			copies += 1
			continue
		seen.add(key)
		label = unicodedata.normalize("NFKC", str(ref or "")).lower()
		doc_date = parse_date(raw_date)
		if doc_date is None and any(w in label for w in LEDGER_TOTAL_WORDS):
			total_row = (debit or Decimal(0)) - (credit or Decimal(0))
			continue
		amount = (debit or Decimal(0)) - (credit or Decimal(0))
		if amount == 0 and doc_date is None:
			continue
		lines.append(
			{
				"page": 1,
				"unit_label": f"Row {n}",
				"row_index": n,
				"invoice_no_raw": "" if ref is None else str(ref),
				"invoice_no": parse_invoice(ref),
				"doc_date_raw": "" if raw_date is None else str(raw_date),
				"doc_date": doc_date,
				"amount_raw": f"{debit or 0} - {credit or 0}",
				"amount": amount,
				"balance": parse_amount(cell(row, "balance")),
				"posting_date": None,
				"external_doc_no": "",
				"clearing_ref": "",
				"cleared": False,
				"description": "" if ref is None else str(ref),
				"party_code": "",
				"currency": "",
				"uncertain_fields": [],
				"struck": False,
				"remarks": "",
			}
		)
		drop_amount_invoice(lines[-1])
	total = sum((l["amount"] for l in lines), Decimal(0))
	return lines, {
		"total_row": total_row,
		"sum_lines": total,
		"total_check": None if total_row is None else abs(total_row - total) <= Decimal("0.005"),
		"headers": headers,
		"columns": cols,
		"copies_skipped": copies,
	}


def ledger_sections(lines, tolerance=Decimal("0.005")):
	"""Split a ledger into running-balance sections and find real breaks.
	A row whose balance equals its own amount while it doesn't continue the
	previous balance starts a new section (on poc one sheet held three
	accounts one after another); any other discontinuity is a break.
	Returns (sections, breaks): sections = [(first_index, last_index, sum)]."""
	sections, breaks, start, prev = [], [], 0, None
	for i, line in enumerate(lines):
		bal, amt = line.get("balance"), line.get("amount")
		if bal is None or amt is None:
			continue
		if prev is not None:
			continues = abs(abs(bal - prev) - abs(amt)) <= tolerance
			restarts = abs(abs(bal) - abs(amt)) <= tolerance
			if not continues:
				if restarts:
					sections.append(start)
					start = i
				else:
					breaks.append(i)
		prev = bal
	sections.append(start)
	bounds = [*sections[1:], len(lines)]
	return [
		(a, b - 1, sum((l["amount"] for l in lines[a:b] if l.get("amount") is not None), Decimal(0)))
		for a, b in zip(sections, bounds, strict=True)
		if b > a
	], breaks


def plausible_same_line(a, b):
	"""Whether two readings aligned by row order are really the same row, so the
	second one's values can be shown to a reviewer. align() pairs rows by
	position, and on poc the whole-page second reader skipped rows: invoice 9
	was paired with the second reader's "40" and 105 with "121". The misread it
	should help with (79 · 416.6 for 69 · 414.60) agrees on day+month and
	nearly on the amount. Same invoice no., or two of: invoice no., amount
	within 1%, day and month."""
	if not b:
		return False
	same_invoice = bool(a.get("invoice_no")) and a.get("invoice_no") == b.get("invoice_no")
	if same_invoice:
		return True
	x, y = a.get("amount"), b.get("amount")
	try:
		x, y = Decimal(str(x)), Decimal(str(y))
		close_amount = x != 0 and abs(x - y) <= abs(x) / 100
	except (InvalidOperation, TypeError, ValueError):
		close_amount = False
	da, db = a.get("doc_date"), b.get("doc_date")
	da, db = (_as_date(da), _as_date(db))
	same_day_month = bool(da and db and (da.day, da.month) == (db.day, db.month))
	return close_amount + same_day_month >= 2


def _as_date(value):
	if value is None or isinstance(value, date):
		return value
	try:
		return date.fromisoformat(str(value)[:10])
	except ValueError:
		return None


# ---------------------------------------------------------------- checks


def year_implausible(d, today, window_days=730):
	"""Phase 0: models read ٢٠٢٦ as 2023 or 2027 on whole pages and ignored the
	prompt's own "within ~2 years" rule, so the check is done here."""
	return d is None or d > today or (today - d).days > window_days


def running_balance_breaks(lines, tolerance=Decimal("0.005")):
	"""Indexes of lines whose balance != previous balance ± amount. None when the
	page has no balance column, or the balance doesn't follow the amounts in
	most rows (then it isn't a running balance)."""
	rows = [
		(i, l) for i, l in enumerate(lines) if l.get("balance") is not None and l.get("amount") is not None
	]
	if len(rows) < 3:
		return None
	breaks, consistent = [], 0
	for (_, prev), (i, cur) in pairwise(rows):
		delta = cur["balance"] - prev["balance"]
		if abs(abs(delta) - abs(cur["amount"])) <= tolerance:
			consistent += 1
		else:
			breaks.append(i)
	if consistent < 0.6 * (len(rows) - 1):
		return None
	return breaks


def written_total(output):
	"""The first non-empty written total on the page, or None. Since the reader
	also returns other numbers written outside the table, only those it marked
	is_total count; readings made before is_total existed count every entry."""
	for total in output.get("written_totals") or []:
		if total.get("is_total") is False:
			continue
		value = parse_amount(total.get("value_raw"))
		if value is not None:
			return value
	return None


# ---------------------------------------------------------------- spreadsheets


def header_signature(headers):
	"""Stable id for a spreadsheet layout: normalized, non-empty header names in order."""
	norm = [re.sub(r"\s+", " ", to_ascii(h)).lower() for h in headers]
	norm = [h for h in norm if h]
	return hashlib.sha1("|".join(norm).encode()).hexdigest()[:16]


def find_header_row(rows, max_scan=20):
	"""Index of the first row with at least 3 non-empty text cells."""
	for i, row in enumerate(rows[:max_scan]):
		cells = [c for c in row if c not in (None, "") and not isinstance(c, int | float)]
		if len(cells) >= 3:
			return i
	return 0


# Our company code column when a format doesn't map one (SAP "CoCd").
COMPANY_CODE_HEADERS = ("company code", "cocd", "comp. code", "رمز الشركة", "كود الشركة")


def company_code_column(headers, column_map=None):
	"""Index of the company code column: the format's company_code role, else a
	header named like one; None if there is none."""
	mapped = (column_map or {}).get("company_code")
	if mapped and mapped in headers:
		return headers.index(mapped)
	for i, h in enumerate(headers):
		if re.sub(r"\s+", " ", to_ascii(h or "")).strip().lower() in COMPANY_CODE_HEADERS:
			return i
	return None


def sheet_lines(rows, profile, header_index=None):
	"""Deterministic lines from a sheet using a format profile:
	profile = {column_map: {role: header}, invoice_no_regex, sign_convention, date_format, total_row_rule}.
	Returns (lines, info) with info = {total_row, sum_lines, total_check, headers}."""
	header_index = find_header_row(rows) if header_index is None else header_index
	headers = [("" if h is None else str(h).strip()) for h in rows[header_index]]
	col = {h: i for i, h in enumerate(headers) if h}
	cmap = dict(profile["column_map"])
	if not cmap.get("company_code"):
		cc = company_code_column(headers)
		if cc is not None:
			cmap["company_code"] = headers[cc]
	sign = Decimal(-1) if profile.get("sign_convention") == "Negate" else Decimal(1)

	def get(row, role):
		header = cmap.get(role)
		if not header or header not in col or col[header] >= len(row):
			return None
		return row[col[header]]

	lines, total_row = [], None
	for n, row in enumerate(rows[header_index + 1 :], header_index + 2):
		if not any(c not in (None, "") for c in row):
			continue
		ref, docno, amount = get(row, "invoice_no"), get(row, "external_doc_no"), get(row, "amount")
		if profile.get("total_row_rule", "No key columns") == "No key columns" and not ref and not docno:
			if amount not in (None, ""):
				total_row = parse_amount(amount) * sign
			continue
		amt = parse_amount(amount)
		clearing = get(row, "clearing_ref")
		lines.append(
			{
				"page": 1,
				"unit_label": f"Row {n}",
				"row_index": n,
				"invoice_no_raw": "" if ref is None else str(ref),
				"invoice_no": parse_invoice(ref, profile.get("invoice_no_regex")),
				"doc_date_raw": "" if get(row, "doc_date") is None else str(get(row, "doc_date")),
				"doc_date": parse_date(get(row, "doc_date"), profile.get("date_format") or "auto"),
				"amount_raw": "" if amount is None else str(amount),
				"amount": amt * sign if amt is not None else None,
				"posting_date": parse_date(get(row, "posting_date")),
				"external_doc_no": "" if docno is None else str(docno),
				"clearing_ref": "" if clearing is None else str(clearing),
				"cleared": bool(clearing),
				"description": "" if get(row, "description") is None else str(get(row, "description")),
				"party_code": "" if get(row, "party_code") is None else str(get(row, "party_code")).strip(),
				"company_code": "" if get(row, "company_code") is None else str(get(row, "company_code")).strip(),
				"currency": "" if get(row, "currency") is None else str(get(row, "currency")).strip(),
				"uncertain_fields": [],
				"struck": False,
				"remarks": "",
			}
		)
		drop_amount_invoice(lines[-1])
	total = sum((l["amount"] for l in lines if l["amount"] is not None), Decimal(0))
	return lines, {
		"total_row": total_row,
		"sum_lines": total,
		"total_check": None if total_row is None else abs(total_row - total) <= Decimal("0.005"),
		"headers": headers,
	}
