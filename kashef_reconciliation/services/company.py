"""Company rules. Pure (no frappe import), tested in tests/test_normalize_match.py.

A statement and the reconciliation that uses it must belong to the same
company. The company is never filled in silently. On poc, an empty company
was filled from a stale stored default (the demo company) by Frappe's insert
defaults, while every reconciliation belonged to the real company. When the company can't be determined,
the caller asks (chat: needs_company; Desk: the field is mandatory).
"""


class CompanyConflict(Exception):
	pass


def pick(*companies):
	"""The one company all non-empty values agree on, None if there is none, or
	CompanyConflict if they disagree."""
	found = sorted({c for c in companies if c})
	if len(found) > 1:
		raise CompanyConflict(found)
	return found[0] if found else None


def mismatches(rec_company, statements):
	"""[(statement, company)] for linked statements whose company differs from
	the reconciliation's. statements: [(name, company)], empty names ignored."""
	return [(name, company) for name, company in statements if name and company != rec_company]


def _words(text):
	import re
	import unicodedata

	return re.findall(r"\w+", unicodedata.normalize("NFKC", str(text or "")).lower())


def named_in(text, companies):
	"""Names of the companies the text names. companies: {name: [labels]}
	(name, company_name, abbr). A label counts as whole words; a match inside a
	longer company's match doesn't count, so "KCSC (Demo)" names KCSC (Demo)
	only, not KCSC as well."""
	words = _words(text)
	spans = []  # (start, end, name)
	for name, labels in companies.items():
		for label in labels:
			w = _words(label)
			if not w:
				continue
			for i in range(len(words) - len(w) + 1):
				if words[i : i + len(w)] == w:
					spans.append((i, i + len(w), name))
	named = set()
	for s, e, name in spans:
		inside_longer = any(
			other != name and a <= s and e <= b and (b - a) > (e - s) for a, b, other in spans
		)
		if not inside_longer:
			named.add(name)
	return named
