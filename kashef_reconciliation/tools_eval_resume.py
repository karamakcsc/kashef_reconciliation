"""Resume a reading measurement (tools_eval.run) that stopped part way, for
example when the provider refused for lack of credit.

tools_eval keeps its readings in memory only, so a second run would read
everything again. This keeps the results that succeeded (no errors) in a JSON
file, runs only the groups that are missing, and stops before a group when the
money spent in this run would pass a budget. Setups that share a reading (a
reading and the same reading with a zoomed check) go in one group, so the
reading is made once.

bench --site <site> execute kashef_reconciliation.tools_eval_resume.resume \
    --kwargs "{'results': '/path/rq_<sample>.json', 'sample': '<sample>', 'budget': 4.5}"

With no groups given it runs the reading-quality plan of 2026-12-05
(DESIGN_NOTES, "Reading quality"). Only for measurement: nothing here is used
by the app.
"""

import json

KEYS = (
	"label", "silent_errors", "silent_policy", "flagged_correct", "wrong_lines", "fully_correct",
	"field_accuracy", "seconds", "cost_usd", "calls", "errors", "verify", "details", "fit",
	"ambiguous_flagged", "sum_read",
)  # fmt: skip


def reading_quality_groups(provider="Claude Reader"):
	"""[(setups, repeats, first number)]: the plan measured on 2026-12-05. The
	baseline starts at #2 when #1 is already stored (start is the first label
	number given to this group's readings)."""
	opus = {"provider": provider, "model": "claude-opus-5-5", "mode": "split"}
	son = {"provider": provider, "model": "claude-sonnet-5-5", "mode": "split"}
	fit = {"fit": "Adaptive"}
	glyphs = {"fit": "Adaptive", "glyphs": True}
	return [
		([{"label": "a Opus split (baseline)", "primary": opus}], 3, 1),
		([{"label": "b Opus +L1 fit", "primary": {**opus, **fit}}], 2, 1),
		(
			[
				{"label": "c Opus +L1+L2 glyphs", "primary": {**opus, **glyphs}},
				{"label": "d Opus c + verify flagged", "primary": {**opus, **glyphs}, "verify": "Flagged only"},
				{"label": "e Opus c + verify flagged+risky", "primary": {**opus, **glyphs}, "verify": "Flagged + risky"},
			],
			2,
			1,
		),
		([{"label": "s1 Sonnet +L1", "primary": {**son, **fit}}], 2, 1),
		(
			[
				{"label": "s2 Sonnet +L1+L2", "primary": {**son, **glyphs}},
				{"label": "s3 Sonnet s2 + verify flagged+risky", "primary": {**son, **glyphs}, "verify": "Flagged + risky"},
			],
			2,
			1,
		),
	]


def missing(done, setups, repeats, start):
	"""The label numbers of this group still to read, as a contiguous run
	(first, count): readings already stored are not read again. Pure."""
	numbers = [n for n in range(start, start + repeats) if all(f"{s['label']} #{n}" not in done for s in setups)]
	if not numbers:
		return None
	return numbers[0], numbers[-1] - numbers[0] + 1


def renumber(label, first):
	"""tools_eval numbers repeats from #1; shift them to start at first. Pure."""
	base, _, n = label.rpartition(" #")
	return f"{base} #{int(n) + first - 1}" if n.isdigit() else label


def new_money(res, setups):
	"""What a group really cost. A setup's cost_usd includes its reading even
	when an earlier setup of the group made it (the zoomed-check setups reuse
	the reading), so a reading is counted once per (reader, repeat). Pure."""
	primary = {s["label"]: json.dumps(s.get("primary") or {}, sort_keys=True) for s in setups}
	reading_cost, total = {}, 0.0
	for r in res:
		base, _, n = r["label"].rpartition(" #")
		key = (primary.get(base), n)
		cost = r.get("cost_usd") or 0
		if key in reading_cost:
			total += max(0.0, cost - reading_cost[key])  # only the check's calls
		else:
			reading_cost[key] = cost
			total += cost
	return total


def resume(results, sample, budget=4.5, groups=None, per_reading=None, spent=0.0):
	"""Run what is missing from the results file for one sample. Returns the
	money spent (for the next sample's budget). per_reading: an estimate in
	USD of one reading, to stop before a group would pass the budget."""
	from kashef_reconciliation import tools_eval

	groups = groups or reading_quality_groups()
	per_reading = per_reading or 0.3
	try:
		rows = [r for r in json.load(open(results)) if not r.get("errors")]
	except FileNotFoundError:
		rows = []
	for setups, repeats, start in groups:
		todo = missing({r["label"] for r in rows}, setups, repeats, start)
		if not todo:
			continue
		first, count = todo
		estimate = per_reading * count * len(setups)
		if spent + estimate > budget:
			print(f"STOP before {setups[0]['label']} on {sample}: spent ${spent:.2f}, next ~${estimate:.2f}")
			break
		res = tools_eval.run(sample, setups, save=True, repeats=count)
		spent += new_money(res, setups)
		failed = False
		for r in res:
			r["label"] = renumber(r["label"], first)
			if r.get("errors"):
				failed = True
				print("ERROR", sample, r["label"], str(r["errors"])[:200])
			rows.append({k: r.get(k) for k in KEYS})
		json.dump(rows, open(results, "w"), ensure_ascii=False, default=str, indent=1)
		print(f"{sample}: {[s['label'] for s in setups]} #{first}..#{first + count - 1}, spent ${spent:.2f}")
		if failed:
			print("STOP: errors")
			break
	json.dump(rows, open(results, "w"), ensure_ascii=False, default=str, indent=1)
	return spent
