"""Reading evaluation: how well a reader setup transcribes a statement whose
true lines are known.

Samples live in apps/kashef_reconciliation/local_samples/<sample>/ (git-ignored,
mode 700, real supplier files never leave the server):

    statement.pdf | .jpg | ...   the supplier statement as received
    ground_truth.json            {"rows": [{"page", "invoice_no", "date", "amount",
                                  "annotation"}], "expected_total", "written_totals"}

The ground truth is for measurement only: nothing in services/ reads it.

Metrics per reader setup (the most important first):

    silent_errors   lines a reviewer would trust although they are wrong: an
                    aligned line with any wrong field, or an extra line, with
                    no flag at all (no uncertain cell, no check flag, not
                    struck, and the second reader agrees on every field).
                    A silent error passes review unseen; everything else
                    reaches a person.
    wrong_lines / flagged_wrong, missing, extra, fully_correct, per-field
    accuracy, sum of the amounts read vs the expected total, written totals
    found, time, tokens, approximate cost.

"Flagged" uses the same signals the pipeline stores on a line
(ingest._store_lines + review's second-read mismatch), recomputed here
without writing anything.

Use from bench console:

    from kashef_reconciliation import tools_eval
    tools_eval.score_statement("KST-...", "handwritten_pdf_3p")    # stored reading, no API call
    tools_eval.run("handwritten_pdf_3p")                           # current settings, fresh calls
    tools_eval.run("handwritten_pdf_3p", setups=[{"label": "...", "provider": "<row>",
                   "model": "...", "mode": "split", "second": {...} | None}])
"""

import json
import os
import stat
import threading
import time
from datetime import date, datetime
from decimal import Decimal

from kashef_reconciliation.services import normalize

FIELDS = ("invoice_no", "doc_date", "amount")

# USD per 1M tokens (input, output), public list prices; edit when they change.
# Providers return only a total, so the split is estimated (see _cost).
PRICES = {
	"gpt-4.1-mini": (0.40, 1.60),
	"gpt-4.1": (2.00, 8.00),
	"gpt-4o-mini": (0.15, 0.60),
	"gpt-4o": (2.50, 10.00),
	"claude-sonnet": (3.00, 15.00),
	"claude-opus": (5.00, 25.00),
	"claude-haiku": (1.00, 5.00),
}


def samples_root():
	return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "local_samples")


def load_sample(sample):
	folder = os.path.join(samples_root(), sample)
	gt = json.load(open(os.path.join(folder, "ground_truth.json"), encoding="utf-8"))
	statement = next(
		(os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.startswith("statement.")), None
	)
	return folder, gt, statement


# ---------------------------------------------------------------- scoring (pure)


def truth_lines(gt):
	return [
		{
			"page": int(r.get("page") or 1),
			"invoice_no": normalize.parse_invoice(str(r["invoice_no"])),
			"doc_date": normalize.parse_date(r["date"]) if r.get("date") else None,
			"amount": normalize.parse_amount(str(r["amount"])) if r.get("amount") not in (None, "") else None,
			"annotation": r.get("annotation") or "",
		}
		for r in gt["rows"]
	]


def _same(field, a, b):
	if a is None or b is None:
		return a is None and b is None
	if field == "amount":
		return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal("0.005")
	return str(a) == str(b)


def line_flags(lines, second_lines=None, today=None, window_days=730, handwritten=True):
	"""[set of flag names] per line, as the pipeline would raise them."""
	today = today or date.today()
	second_values = normalize.second_read_values(lines, second_lines) if second_lines is not None else {}
	out = []
	for i, l in enumerate(lines):
		f = set()
		if l.get("uncertain_fields"):
			f.add("uncertain:" + ",".join(l["uncertain_fields"]))
		if l.get("struck"):
			f.add("struck")
		if l.get("amount") is None:
			f.add("amount_missing")
		if handwritten and normalize.year_implausible(l.get("doc_date"), today, window_days):
			f.add("year_implausible")
		f.update(l.get("check_flags") or [])
		if second_lines is not None:
			sv = second_values.get(i, {})
			bad = [k for k in FIELDS if not _same(k, l.get(k), sv.get(k))]
			if bad:
				f.add("second_disagrees:" + ",".join(bad))
		out.append(f)
	return out


def score(lines, gt, second_lines=None, today=None, written_totals=()):
	"""Compare read lines with the ground truth, page by page (row-order alignment,
	the same Needleman-Wunsch the pipeline uses between two readers)."""
	truth = truth_lines(gt)
	flags = line_flags(lines, second_lines, today)
	n_truth = len(truth)
	field_ok = dict.fromkeys(FIELDS, 0)
	res = {
		"truth_lines": n_truth,
		"read_lines": len(lines),
		"fully_correct": 0,
		"wrong_lines": 0,
		"flagged_wrong": 0,
		"silent_errors": 0,
		"missing": 0,
		"extra": 0,
		"extra_unflagged": 0,
		"flagged_correct": 0,
		"annotation_seen": 0,
		"annotated_truth": sum(1 for t in truth if t["annotation"]),
		"details": [],
	}
	for page in sorted({t["page"] for t in truth} | {l.get("page") or 1 for l in lines}):
		t_idx = [i for i, t in enumerate(truth) if t["page"] == page]
		r_idx = [i for i, l in enumerate(lines) if (l.get("page") or 1) == page]
		pairs = normalize.align([truth[i] for i in t_idx], [lines[i] for i in r_idx])
		used = set()
		for a, b in pairs.items():
			ti, ri = t_idx[a], r_idx[b]
			used.add(ri)
			t, l = truth[ti], lines[ri]
			wrong = [f for f in FIELDS if not _same(f, t[f], l.get(f))]
			for f in FIELDS:
				field_ok[f] += f not in wrong
			if t["annotation"] and (l.get("remarks") or l.get("annotation")):
				res["annotation_seen"] += 1
			if not wrong:
				res["fully_correct"] += 1
				res["flagged_correct"] += bool(flags[ri])
				continue
			res["wrong_lines"] += 1
			if flags[ri]:
				res["flagged_wrong"] += 1
			else:
				res["silent_errors"] += 1
			res["details"].append(
				{
					"kind": "wrong" if flags[ri] else "SILENT",
					"page": page,
					"truth": [str(t[f]) for f in FIELDS],
					"read": [str(l.get(f)) for f in FIELDS],
					"wrong": wrong,
					"flags": sorted(flags[ri]),
				}
			)
		res["missing"] += len(t_idx) - len(pairs)
		for a in set(range(len(t_idx))) - set(pairs):
			t = truth[t_idx[a]]
			res["details"].append({"kind": "missing", "page": page, "truth": [str(t[f]) for f in FIELDS]})
		for ri in set(r_idx) - used:
			res["extra"] += 1
			res["extra_unflagged"] += not flags[ri]
			res["details"].append(
				{
					"kind": "extra" if flags[ri] else "SILENT extra",
					"page": page,
					"read": [str(lines[ri].get(f)) for f in FIELDS],
					"flags": sorted(flags[ri]),
				}
			)
	res["silent_errors"] += res["extra_unflagged"]
	res["field_accuracy"] = {f: round(field_ok[f] / n_truth, 3) if n_truth else None for f in FIELDS}
	read_sum = sum(
		(Decimal(str(l["amount"])) for l in lines if l.get("amount") is not None and not l.get("struck")),
		Decimal(0),
	)
	res["sum_read"] = str(read_sum)
	res["sum_expected"] = str(gt.get("expected_total") or "")
	expected_written = {str(normalize.parse_amount(str(w["value"]))) for w in gt.get("written_totals") or []}
	found = [str(normalize.parse_amount(str(w))) for w in written_totals if w not in (None, "")]
	res["written_totals_read"] = found
	res["written_totals_matched"] = sorted(set(found) & expected_written)
	return res


# ---------------------------------------------------------------- readings → lines


def lines_of_outputs(outputs):
	"""Normalized lines from stored page outputs ([{"page", "parts", "output"}]),
	exactly as ingest._lines_from_raw builds them."""
	from kashef_reconciliation.services import extract

	pages = [
		{"page": o["page"], "output": o["output"], "parts": [None] * int(o.get("parts") or 1), "error": None}
		for o in outputs
		if o.get("output")
	]
	lines, info = extract.lines_from_pages(pages)
	written = [w.get("value_raw") for o in outputs for w in (o.get("output") or {}).get("written_totals") or []]
	return lines, info, written


def score_statement(statement, sample, save=True, use_second=True):
	"""Score a statement's stored reading (primary + second as stored, or the
	primary alone with use_second=False). No API call."""
	import frappe

	st = frappe.get_doc("Kashef Statement", statement)
	raw = json.loads(st.reading_raw or "{}")
	_folder, gt, _ = load_sample(sample)
	lines, _info, written = lines_of_outputs(raw.get("primary") or [])
	second = lines_of_outputs(raw["second"])[0] if raw.get("second") and use_second else None
	written = [normalize.parse_amount(w) for w in written]
	res = score(lines, gt, second, frappe.utils.getdate(st.creation), written)
	res.update(
		{
			"label": f"stored {statement}: {st.reader_model}"
			+ (f" + {st.second_reader_model}" if second is not None else " (primary only)"),
			"seconds": None,
			"tokens": None,
			"cost_usd": None,
		}
	)
	if save:
		_save(sample, [res])
	return res


# ---------------------------------------------------------------- fresh runs


class _Meter:
	"""Wraps extract.get_provider for one run to count calls and tokens."""

	def __init__(self):
		self.calls = []
		self.lock = threading.Lock()

	def __enter__(self):
		from kashef_reconciliation.services import extract

		self._extract = extract
		self._orig = extract.get_provider
		meter = self

		def wrapped(row, model=None, timeout=None):
			llm = meter._orig(row, model=model, timeout=timeout)
			send = llm.send

			def metered(*a, **kw):
				reply = send(*a, **kw)
				parsed = reply.get("parsed") or reply.get("content") or ""
				out_chars = len(json.dumps(parsed, ensure_ascii=False))
				with meter.lock:
					meter.calls.append({"model": model, "tokens": reply.get("tokens_used"), "out_chars": out_chars})
				return reply

			llm.send = metered
			return llm

		extract.get_provider = wrapped
		return self

	def __exit__(self, *exc):
		self._extract.get_provider = self._orig


def _price(model):
	m = (model or "").lower()
	for key in sorted(PRICES, key=len, reverse=True):
		if m.startswith(key) or key in m:
			return PRICES[key]
	return None


def _cost(calls):
	"""Approximate USD. Output tokens are estimated from the JSON returned
	(~3 characters per token for mixed Arabic/digits); the rest of the total
	is input."""
	total = Decimal(0)
	for c in calls:
		price = _price(c["model"])
		if not price or not c["tokens"]:
			return None
		out_t = min(c["tokens"], c["out_chars"] // 3)
		in_t = c["tokens"] - out_t
		total += (Decimal(in_t) * Decimal(str(price[0])) + Decimal(out_t) * Decimal(str(price[1]))) / 1_000_000
	return float(round(total, 4))


def current_setups():
	"""The reader setup the site runs today (primary + second if enabled)."""
	from kashef_reconciliation.services import settings

	p = settings.reader("primary")
	second = settings.reader("second") if settings.get().enable_second_read else None
	label = f"current: {p['model']} ({p['mode']})" + (
		f" + {second['model']} ({second['mode']})" if second else ""
	)
	return [{"label": label, "primary": p, "second": second}]


def _reader(spec, base):
	if not spec:
		return None
	if "row" in spec:
		return spec
	from kashef_reconciliation.services import settings

	row = settings._provider_row(spec["provider"]) if spec.get("provider") else base["row"]
	return {
		"row": row,
		"model": spec.get("model") or row.model,
		"mode": spec.get("mode") or "split",
		"timeout": spec.get("timeout") or base["timeout"],
		"strips": spec.get("strips") or base["strips"],
	}


def run(sample, setups=None, save=True):
	"""Read the sample with each setup (fresh API calls: pages x readers per
	setup) and score it. Returns the list of results; prints a table."""
	from kashef_reconciliation.services import extract, settings

	folder, gt, statement = load_sample(sample)
	content = open(statement, "rb").read()
	ext = statement.rsplit(".", 1)[-1].lower()
	_n, images = extract.page_images(content, ext)
	base = settings.reader("primary")
	results = []
	for setup in setups or current_setups():
		primary = _reader(setup.get("primary") or setup, base)
		second = _reader(setup.get("second"), base)
		t0 = time.monotonic()
		with _Meter() as meter:
			pages = extract.read_pages(images, primary)
			pages2 = extract.read_pages(images, second) if second else None
		seconds = round(time.monotonic() - t0, 1)
		errors = [p["error"] for p in pages + (pages2 or []) if p["error"]]
		def stored(ps):
			return [{"page": p["page"], "parts": len(p["parts"]), "output": p["output"]} for p in ps]

		outputs = stored(pages)
		lines, _info, written = lines_of_outputs(outputs)
		second_lines = None
		if pages2 and not any(p["error"] for p in pages2):
			second_lines = lines_of_outputs(stored(pages2))[0]
		res = score(lines, gt, second_lines, date.today(), [normalize.parse_amount(w) for w in written])
		res.update(
			{
				"label": setup.get("label") or f"{primary['model']} ({primary['mode']})",
				"seconds": seconds,
				"calls": len(meter.calls),
				"tokens": sum(c["tokens"] or 0 for c in meter.calls),
				"cost_usd": _cost(meter.calls),
				"errors": errors,
				"raw": {"primary": outputs, "second": stored(pages2) if pages2 else None},
			}
		)
		results.append(res)
	if save:
		_save(sample, results)
	print(table(results))
	return results


# ---------------------------------------------------------------- output


def table(results):
	head = (
		"setup | silent | wrong (flagged) | missing | extra | fully correct (flagged) | inv/date/amount acc | "
		"sum read / expected | written totals | s | tokens | ~USD"
	)
	rows = [head, "-" * len(head)]
	for r in results:
		acc = r["field_accuracy"]
		rows.append(
			" | ".join(
				str(x)
				for x in (
					r["label"],
					r["silent_errors"],
					f"{r['wrong_lines']} ({r['flagged_wrong']})",
					r["missing"],
					f"{r['extra']} ({r['extra_unflagged']} unflagged)",
					f"{r['fully_correct']}/{r['truth_lines']} ({r['flagged_correct']})",
					f"{acc['invoice_no']}/{acc['doc_date']}/{acc['amount']}",
					f"{r['sum_read']} / {r['sum_expected']}",
					",".join(r["written_totals_matched"]) or "-",
					r.get("seconds") if r.get("seconds") is not None else "-",
					r.get("tokens") or "-",
					r.get("cost_usd") if r.get("cost_usd") is not None else "-",
				)
			)
		)
	return "\n".join(rows)


def _save(sample, results):
	folder = os.path.join(samples_root(), sample, "results")
	os.makedirs(folder, mode=0o700, exist_ok=True)
	path = os.path.join(folder, datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
	with open(path, "w", encoding="utf-8") as f:
		json.dump(results, f, ensure_ascii=False, indent=1, default=str)
	os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
	return path
