"""The symbols of a handwritten value, as the reader lists them before the
value (layer 2, per reader, setting <reader>_glyph_fields), and the check that
the two agree. Pure.

The reader writes e.g. glyphs "٣ ٧ •" and value "370". The value is rebuilt
from the glyphs by a fixed rule (each digit maps to itself, a dot-zero • to 0,
the separators kept) and parsed like the value. When the two differ, the line
gets glyph_value_mismatch: a doubt for the reviewer. The value read is kept;
nothing is chosen between them here.

A per-cell digit count (digits_count) made gpt-4.1-mini add digits in Phase 1,
so this is measured per model before it is turned on (DESIGN_NOTES).
"""

DIGITS = {**{c: str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")}, **{c: str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")}}
DOT_ZERO = {"•", "·", "∙", "●", "."}
DECIMAL = {",": ",", "،": ",", "٫": ","}
DATE_SEP = {"/": "/", "-": "/", "\\": "/"}


def value_from_glyphs(glyphs):
	"""The value the glyphs spell, or None if a token is not a digit, a dot-zero
	or a separator (a word, a ditto mark: nothing to compare)."""
	tokens = (glyphs or "").split()
	if not tokens:
		return None
	out = []
	for tok in tokens:
		for ch in tok:
			if ch.isdigit() and ch in "0123456789":
				out.append(ch)
			elif ch in DIGITS:
				out.append(DIGITS[ch])
			elif ch in DOT_ZERO:
				out.append("0")
			elif ch in DECIMAL:
				out.append(DECIMAL[ch])
			elif ch in DATE_SEP:
				out.append(DATE_SEP[ch])
			else:
				return None
	return "".join(out)


def disagrees(field, glyphs, value, parse):
	"""True when the glyphs spell a different value than the one read. parse:
	the field's parser (normalize.parse_amount / parse_date / parse_invoice).
	No glyphs, or glyphs that don't parse, are not a disagreement."""
	built = value_from_glyphs(glyphs)
	if built is None or not (value or "").strip():
		return False
	a, b = parse(built), parse(value)
	if a is None:
		return False
	return a != b


def has_glyphs(output):
	"""True if a page reading carries glyphs (the reader ran with them)."""
	return any(
		"glyphs" in c for row in (output or {}).get("rows") or [] for c in row.get("cells") or []
	)

