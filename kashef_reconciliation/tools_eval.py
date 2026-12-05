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

from kashef_reconciliation.services import normalize, plausibility

FIELDS = ("invoice_no", "doc_date", "amount")
# Flags that force review in the pipeline (review.MATCH_FLAGS); the rest
# (uncertain cell, second reader disagreeing) are shown to a reviewer but do not
# by themselves stop an exact three-field match from being accepted.
POLICY_FLAGS = (
	"year_implausible",
	"balance_break",
	"amount_missing",
	"invoice_is_amount",
	"struck",
	"value_outside_column",
	"readers_disagree",
	"glyph_value_mismatch",
	"verify_disagree",
	"zero_count_mismatch",
	"loop_dot_mismatch",
	"closed_check_disagree",
)

# ---- Prices: the only place to edit them. -----------------------------------
# USD per 1M tokens (input, output), public list prices as of 2026-12-05; they
# are not read from any account. Check the real price on the provider's account
# and edit here. The longest key contained in the model name wins
# (claude-sonnet-5-5 before claude-sonnet).
# Every cost tools_eval prints is an ESTIMATE:
# - providers return only a total token count, so the input/output split is
#   estimated from the JSON returned (_cost);
# - thinking tokens (Claude 5.x thinks by default and bills them as output) are
#   not in the returned JSON, so they are counted at the input price. A Claude
#   cost is therefore a lower bound.
PRICES = {
	"gpt-4.1-mini": (0.40, 1.60),
	"gpt-4.1": (2.00, 8.00),
	"gpt-4o-mini": (0.15, 0.60),
	"gpt-4o": (2.50, 10.00),
	"claude-sonnet-5-5": (2.00, 10.00),
	"claude-opus-5-5": (4.00, 20.00),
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
			# Fields written ambiguously: not an error when the reader marked them uncertain.
			"ambiguous": r.get("ambiguous_if_uncertain") or [],
		}
		for r in gt["rows"]
	]


def _same(field, a, b):
	if a is None or b is None:
		return a is None and b is None
	if field == "amount":
		return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal("0.005")
	return str(a) == str(b)


def line_flags(
	lines,
	second_lines=None,
	today=None,
	window_days=730,
	handwritten=True,
	statement_date=None,
	checks=plausibility.CHECKS,
):
	"""[set of flag names] per line, as the pipeline would raise them."""
	today = today or date.today()
	extra = plausibility.check(lines, statement_date, checks) if checks else {}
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
		f.update(extra.get(i) or [])
		if second_lines is not None:
			sv = second_values.get(i, {})
			bad = [k for k in FIELDS if not _same(k, l.get(k), sv.get(k))]
			if bad:
				f.add("second_disagrees:" + ",".join(bad))
		out.append(f)
	return out


def _policy(flags):
	return {f for f in flags if f in POLICY_FLAGS or f in plausibility.CHECKS}


def score(
	lines, gt, second_lines=None, today=None, written_totals=(), statement_date=None, checks=plausibility.CHECKS
):
	"""Compare read lines with the ground truth, page by page (row-order alignment,
	the same Needleman-Wunsch the pipeline uses between two readers)."""
	truth = truth_lines(gt)
	flags = line_flags(lines, second_lines, today, statement_date=statement_date, checks=checks)
	n_truth = len(truth)
	field_ok = dict.fromkeys(FIELDS, 0)
	res = {
		"truth_lines": n_truth,
		"read_lines": len(lines),
		"fully_correct": 0,
		"wrong_lines": 0,
		"flagged_wrong": 0,
		"silent_errors": 0,
		"silent_policy": 0,
		"flagged_correct_policy": 0,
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
			ambiguous_ok = bool(wrong) and set(wrong) <= set(t.get("ambiguous") or []) <= set(
				l.get("uncertain_fields") or []
			)
			if ambiguous_ok:
				# Its flag is warranted: neither an error nor a needless doubt.
				res["ambiguous_flagged"] = res.get("ambiguous_flagged", 0) + 1
				wrong = []
			for f in FIELDS:
				field_ok[f] += f not in wrong
			if t["annotation"] and (l.get("remarks") or l.get("annotation")):
				res["annotation_seen"] += 1
			if not wrong:
				res["fully_correct"] += 1
				if not ambiguous_ok:
					res["flagged_correct"] += bool(flags[ri])
					res["flagged_correct_policy"] += bool(_policy(flags[ri]))
				continue
			res["wrong_lines"] += 1
			if flags[ri]:
				res["flagged_wrong"] += 1
			else:
				res["silent_errors"] += 1
			res["silent_policy"] += not _policy(flags[ri])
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
			res["silent_policy"] += not _policy(flags[ri])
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


def statement_date_of(info):
	"""The date written on the statement: the latest one any page header gives
	(a misread date that is too early would flag correct lines; one too late only
	weakens the check)."""
	dates = [normalize.parse_date((i.get("header") or {}).get("date_raw") or "") for i in info]
	dates = [d for d in dates if d]
	return max(dates) if dates else None


def score_statement(statement, sample, save=True, use_second=True, checks=plausibility.CHECKS):
	"""Score a statement's stored reading (primary + second as stored, or the
	primary alone with use_second=False). No API call."""
	import frappe

	st = frappe.get_doc("Kashef Statement", statement)
	raw = json.loads(st.reading_raw or "{}")
	_folder, gt, _ = load_sample(sample)
	lines, info, written = lines_of_outputs(raw.get("primary") or [])
	second = lines_of_outputs(raw["second"])[0] if raw.get("second") and use_second else None
	written = [normalize.parse_amount(w) for w in written]
	res = score(lines, gt, second, frappe.utils.getdate(st.creation), written, statement_date_of(info), checks)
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
					meter.calls.append(
						{
							"model": model,
							"tokens": reply.get("tokens_used"),
							"out_chars": out_chars,
							"input_tokens": reply.get("input_tokens"),
							"output_tokens": reply.get("output_tokens"),
						}
					)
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
	"""USD at list price. With the provider's own input/output split (kashef_chat
	since 2026-12-05) the cost is exact, thinking counted as output. Without it
	(older kashef_chat), output is estimated from the JSON returned (~3
	characters per token) and the rest is taken as input: about 25% low on a
	model that thinks (Opus 5.5)."""
	total = Decimal(0)
	for c in calls:
		price = _price(c["model"])
		if not price or not c["tokens"]:
			return None
		if c.get("input_tokens") is not None and c.get("output_tokens") is not None:
			in_t, out_t = c["input_tokens"], c["output_tokens"]
		else:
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


def apply_consensus(lines, second_lines, third_lines):
	"""As ingest._lines_from_raw does in Tie-break mode."""
	lines, disagree, _votes = normalize.consensus(lines, second_lines, third_lines)
	for i in disagree:
		lines[i]["check_flags"] = [*(lines[i].get("check_flags") or []), "readers_disagree"]
	return lines


def _reader(spec, base, adaptive=False):
	if not spec:
		return None
	if "row" in spec:
		return {
			**spec,
			"adaptive": adaptive or spec.get("adaptive", False),
			"fit": spec.get("fit") or "Fixed",
			"glyphs": bool(spec.get("glyphs")),
		}
	from kashef_reconciliation.services import settings

	row = settings._provider_row(spec["provider"]) if spec.get("provider") else base["row"]
	return {
		"row": row,
		"model": spec.get("model") or row.model,
		"mode": spec.get("mode") or "split",
		"timeout": spec.get("timeout") or base["timeout"],
		"strips": spec.get("strips") or base["strips"],
		"adaptive": adaptive,
		"fit": spec.get("fit") or "Fixed",
		"glyphs": bool(spec.get("glyphs")),
		"offset": spec.get("offset") or 0.0,
	}


def _truth_index(lines, gt):
	"""{line index: truth line}, aligned page by page as score() does."""
	truth = truth_lines(gt)
	out = {}
	for page in sorted({t["page"] for t in truth} | {l.get("page") or 1 for l in lines}):
		t_idx = [i for i, t in enumerate(truth) if t["page"] == page]
		r_idx = [i for i, l in enumerate(lines) if (l.get("page") or 1) == page]
		for a, b in normalize.align([truth[i] for i in t_idx], [lines[i] for i in r_idx]).items():
			out[r_idx[b]] = truth[t_idx[a]]
	return out


def verify_stats(lines, picked, answers, gt):
	"""What the zoomed check did, cell by cell, against the ground truth
	(measurement only): agreed on a right / wrong value, disagreed and would
	fix / would break the value if it were taken automatically, unread."""
	from kashef_reconciliation.services import verify

	truth_of = _truth_index(lines, gt)
	by_key = {(a.get("id"), a.get("field")): a for a in answers or []}
	keys = ("agreed_right", "agreed_wrong", "would_fix", "both_wrong", "would_break", "unread", "no_truth")
	out = dict.fromkeys(keys, 0)
	out["checked"] = len(picked)
	out["examples"] = []
	for i, f in picked:
		line, t = lines[i], truth_of.get(i)
		value = verify.parsed_answer(by_key.get((f"L{i}", f)), f, line)
		if t is None:
			out["no_truth"] += 1
			continue
		first_ok = _same(f, t[f], line.get(f))
		if value is None:
			kind = "unread"
		elif verify.same(f, value, line.get(f)):
			kind = "agreed_right" if first_ok else "agreed_wrong"
		elif first_ok:
			kind = "would_break"
		else:
			kind = "would_fix" if _same(f, t[f], value) else "both_wrong"
		out[kind] += 1
		if kind != "agreed_right":
			out["examples"].append(
				f"{kind}: inv {t['invoice_no']} {f}: truth {t[f]}, first {line.get(f)}, zoomed {value}"
			)
	return out


def run(sample, setups=None, save=True, repeats=1, primary_alone=False):
	"""Read the sample with each setup and score it; prints a table, returns the
	results. Fresh API calls: pages x parts... one request per page per reader.
	A reading (same reader, mode, preprocessing, repeat) is made once and shared
	by every setup that uses it; each setup still reports the time and cost it
	would have alone. repeats: independent readings per setup (the success
	criterion is zero silent errors on every one). primary_alone: also score
	each setup's first reader on its own (no extra call).

	setup = {"label", "primary": reader, "second": reader | None,
	         "third": reader | None (tie-break), "preprocess": bool, "text_layer": bool}
	reader = {"provider": "<row name>" (default: primary's), "model", "mode", "strips"}"""
	from kashef_reconciliation.services import extract, settings

	_folder, gt, statement = load_sample(sample)
	content = open(statement, "rb").read()
	ext = statement.rsplit(".", 1)[-1].lower()
	images_by_fit = {}

	def plain_for(fit):
		if fit not in images_by_fit:
			images_by_fit[fit] = extract.page_images(content, ext, fit)[1]
		return images_by_fit[fit]

	prepared, texts_all = None, None
	base = settings.reader("primary")
	cache = {}

	def stored(ps):
		return [{"page": p["page"], "parts": len(p["parts"]), "output": p["output"], "fit": p.get("fit")} for p in ps]

	def read(reader, images, texts, pre, rep):
		row = reader["row"].provider_name
		key = (
			row, reader["model"], reader["mode"], reader["strips"], pre, bool(texts), rep,
			reader.get("fit"), reader.get("glyphs"), reader.get("offset"),
		)
		if key not in cache:
			t0 = time.monotonic()
			with _Meter() as meter:
				pages = extract.read_pages(images, reader, texts)
			cache[key] = {"pages": pages, "calls": meter.calls, "seconds": time.monotonic() - t0}
		return cache[key]

	results = []
	verify_cache = {}
	for setup in setups or current_setups():
		pre = bool(setup.get("preprocess"))
		primary_fit = (setup.get("primary") or setup).get("fit") or "Fixed"
		plain = plain_for(primary_fit)
		if pre and prepared is None:
			prepared = extract.prepare_images(plain, True)
		images = prepared if pre else plain
		texts = None
		if setup.get("text_layer") and ext == "pdf":
			if texts_all is None:
				from kashef_chat.utils import file_reader

				texts_all = file_reader.pdf_page_texts(content)[1]
			texts = texts_all
		primary = _reader(setup.get("primary") or setup, base, pre)
		second = _reader(setup.get("second"), base, pre)
		third = _reader(setup.get("third"), base, pre)
		for rep in range(1, int(setup.get("repeats") or repeats) + 1):
			used = [read(primary, images, texts, pre, rep)]
			if second:
				used.append(read(second, images, texts, pre, rep))
			if third and second:
				used.append(read(third, images, texts, pre, rep))
			errors = [p["error"] for u in used for p in u["pages"] if p["error"]]
			outputs = [stored(u["pages"]) for u in used]
			lines, info, written = lines_of_outputs(outputs[0])
			written = [normalize.parse_amount(w) for w in written]
			stated = statement_date_of(info)
			ok = [not any(p["error"] for p in u["pages"]) for u in used]
			second_lines = lines_of_outputs(outputs[1])[0] if second and ok[1] else None
			if third and second_lines is not None and ok[2]:
				lines = apply_consensus(lines, second_lines, lines_of_outputs(outputs[2])[0])
				second_lines = None  # the vote replaces the second reader's highlight
			calls = [c for u in used for c in u["calls"]]
			seconds = sum(u["seconds"] for u in used)
			vstats = None
			if setup.get("verify") in ("Flagged only", "Flagged + risky"):
				from kashef_reconciliation.services import plausibility, verify

				vreader = _reader(setup.get("verify_reader"), base) or primary
				picked = verify.select(lines, setup["verify"], plausibility.check(lines, stated))
				vkey = (id(used[0]), setup["verify"], vreader["model"], rep)
				if vkey not in verify_cache:
					verify_cache[vkey] = verify.run(images, lines, picked, vreader, extract.SHAPE_RULES) if picked else {
						"answers": [], "calls": [], "seconds": 0.0, "errors": []
					}
				got = verify_cache[vkey]
				vstats = verify_stats(lines, picked, got["answers"], gt)
				verify.decide(lines, picked, got["answers"])
				vstats.update({"seconds": got["seconds"], "calls": len(got["calls"]), "errors": got["errors"]})
				calls = calls + got["calls"]
				seconds += got["seconds"]
			label = setup.get("label") or f"{primary['model']} ({primary['mode']})"
			res = score(lines, gt, second_lines, date.today(), written, stated)
			res.update(
				{
					"label": f"{label} #{rep}",
					# Readers run one after another in the pipeline.
					"seconds": round(seconds, 1),
					"verify": vstats,
					"fit": [p.get("fit") for p in used[0]["pages"]],
					"calls": len(calls),
					"tokens": sum(c["tokens"] or 0 for c in calls),
					"cost_usd": _cost(calls),
					"errors": errors,
					"raw": dict(zip(("primary", "second", "third"), outputs, strict=False)),
				}
			)
			results.append(res)
			if primary_alone and second:
				alone = lines_of_outputs(outputs[0])[0]
				r1 = score(alone, gt, None, date.today(), written, stated)
				r1.update(
					{
						"label": f"{label} #{rep}: first reader alone",
						"seconds": round(used[0]["seconds"], 1),
						"calls": len(used[0]["calls"]),
						"tokens": sum(c["tokens"] or 0 for c in used[0]["calls"]),
						"cost_usd": _cost(used[0]["calls"]),
						"errors": [],
					}
				)
				results.append(r1)
	if save:
		_save(sample, results)
	print(table(results))
	print("~USD is an estimate from tools_eval.PRICES (list prices; Claude: lower bound, see PRICES).")
	print(
		f"API calls made: {sum(len(v['calls']) for v in cache.values()) + sum(len(v['calls']) for v in verify_cache.values())}"
	)
	return results


# ---------------------------------------------------------------- output


def _wrong_keys(res, kind):
	"""{(invoice, field)} of wrong cells of a score, silent (kind "SILENT") or flagged ("wrong")."""
	return {
		(d["truth"][0], f) for d in res["details"] if d.get("kind") == kind and d.get("truth") for f in d.get("wrong") or []
	}


def check_stored(
	sample,
	readings,
	mode="Flagged + risky",
	verify_spec=None,
	subsets=("Flagged only",),
	dry_run=False,
	second_outputs=None,
	answers=None,
):
	"""The zoomed check (layer 3) over readings already made: no new reading.

	readings: [{"label", "outputs": the primary's stored page outputs, "seconds",
	"cost_usd"}] (a fresh run's raw["primary"], or a statement's reading_raw).
	The check runs once per reading in mode; each of subsets (a narrower mode)
	is scored from the same answers on its own cells, so "Flagged only" costs
	nothing extra (its questions are asked among more of them: a small
	difference from running it alone). verify_spec: the checking reader (default
	the primary reader of the settings). dry_run: only which cells would be
	checked, no call.

	Per reading and mode: the score before and after, the check's cell counts
	(verify_stats), caught (silent wrong cells now flagged), made_silent
	(flagged wrong cells whose doubt the check cleared: must stay empty) and the
	added time and cost.

	second_outputs: a second reading's stored page outputs. Its disagreements
	are checked in every mode (verify.disagree_cells) and count as flags in the
	score, as in the pipeline. answers: answers already given for these cells
	(no call); cells without one count as unread."""
	import copy

	from kashef_reconciliation.services import extract, settings, verify

	_folder, gt, statement = load_sample(sample)
	content = open(statement, "rb").read()
	ext = statement.rsplit(".", 1)[-1].lower()
	images = extract.page_images(content, ext, "Fixed")[1]
	base = settings.reader("primary")
	vreader = _reader(verify_spec, base) or {**base, "fit": "Fixed", "glyphs": False}
	rows = []
	for reading in readings:
		lines, info, written = lines_of_outputs(reading["outputs"])
		written = [normalize.parse_amount(w) for w in written]
		stated = statement_date_of(info)
		extra = plausibility.check(lines, stated)
		second_lines = lines_of_outputs(second_outputs)[0] if second_outputs else None
		disagree = verify.disagree_cells(lines, second_lines)
		before = score(lines, gt, second_lines, date.today(), written, stated)
		picked = verify.select(lines, mode, extra, disagree)
		truth_of = _truth_index(lines, gt)

		def cells(pk, lines=lines, truth_of=truth_of):
			return [
				(str(truth_of[i]["invoice_no"]) if i in truth_of else f"?{lines[i].get('invoice_no')}", f) for i, f in pk
			]

		if dry_run:
			rows.append(
				{
					"label": reading["label"],
					"silent": sorted(_wrong_keys(before, "SILENT")),
					"flagged_wrong": sorted(_wrong_keys(before, "wrong")),
					"picked": {m: cells(verify.select(lines, m, extra, disagree)) for m in (mode, *subsets)},
				}
			)
			continue
		if answers is not None:
			got = {"answers": answers(lines) if callable(answers) else answers, "calls": [], "seconds": 0.0, "errors": []}
		elif picked:
			got = verify.run(images, lines, picked, vreader, extract.SHAPE_RULES)
		else:
			got = {"answers": [], "calls": [], "seconds": 0.0, "errors": []}
		calls = got["calls"]
		for m in (mode, *subsets):
			pk = picked if m == mode else [c for c in verify.select(lines, m, extra, disagree) if c in picked]
			after_lines = copy.deepcopy(lines)
			stats = verify_stats(after_lines, pk, got["answers"], gt)
			verify.decide(after_lines, pk, got["answers"], disagree)
			after = score(after_lines, gt, second_lines, date.today(), written, stated)
			rows.append(
				{
					"label": reading["label"],
					"mode": m,
					"model": vreader["model"],
					"before": {k: before[k] for k in ("silent_errors", "flagged_correct", "wrong_lines", "fully_correct", "field_accuracy")},
					"after": {k: after[k] for k in ("silent_errors", "flagged_correct", "wrong_lines", "fully_correct", "field_accuracy")},
					"caught": sorted(_wrong_keys(before, "SILENT") - _wrong_keys(after, "SILENT")),
					"made_silent": sorted(_wrong_keys(after, "SILENT") - _wrong_keys(before, "SILENT")),
					"still_silent": sorted(_wrong_keys(after, "SILENT")),
					"needless_flags_added": after["flagged_correct"] - before["flagged_correct"],
					"verify": stats,
					"checked_cells": len(pk),
					"seconds_reading": reading.get("seconds"),
					"cost_reading": reading.get("cost_usd"),
					"seconds_check": got["seconds"],
					"calls_check": len(got["calls"]),
					"cost_check": _cost(calls) if m == mode else 0.0,
					"errors": got["errors"],
					"crops": len({i for i, _f in pk}),
					"answers": got["answers"] if m == mode else None,
					"details_after": after["details"],
				}
			)
	return rows


def table(results):
	head = (
		"setup | silent (policy) | correct flagged (policy) | inv/date/amount acc | wrong (flagged) | "
		"missing | extra | fully correct | sum read / expected | written totals | s | tokens | ~USD (estimate)"
	)
	rows = [head, "-" * len(head)]
	for r in results:
		acc = r["field_accuracy"]
		rows.append(
			" | ".join(
				str(x)
				for x in (
					r["label"],
					f"{r['silent_errors']} ({r['silent_policy']})",
					f"{r['flagged_correct']} ({r['flagged_correct_policy']})",
					f"{acc['invoice_no']}/{acc['doc_date']}/{acc['amount']}",
					f"{r['wrong_lines']} ({r['flagged_wrong']})",
					r["missing"],
					f"{r['extra']} ({r['extra_unflagged']} unflagged)",
					f"{r['fully_correct']}/{r['truth_lines']}",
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
