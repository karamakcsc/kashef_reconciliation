# Design notes

Why the app is shaped this way, and the evidence for each choice. Phase 0 was
a reading-accuracy spike on one real handwritten Arabic statement (22 rows) and
a real SAP FBL1N export for the same supplier. Phase 1 was the build, verified
on a POC site. Where the first design and Phase 0 disagreed, Phase 0 won.
Real names, account numbers and companies are left out here and in the
fixtures.

## Architecture

- **One service layer, thin entry points.** Everything lives in `services/`.
  - `api.py` (Desk endpoints) and `tools/` (Frappe Assistant Core tools) only
    pass the session user through.
  - Every service takes an explicit `user` and checks permissions itself
    (`services/permissions.py`).
  - "Not found" and "not permitted" raise the same error, so a guessed name
    doesn't reveal a document.
- **A separate app.** kashef_chat doesn't depend on erpnext, and this app needs
  Supplier and Company and has its own lifecycle (submittable, audited). It
  uses only generic kashef_chat extension points, each documented in
  kashef_chat's INTEGRATION_NOTES:
  - the public `file_reader` API;
  - provider options (`response_schema`, `timeout`, model override);
  - `kashef_chat_on_turn_saved`;
  - `kashef_chat_open_in_desk`;
  - display blocks.
- **Statement ≠ Reconciliation.** A file becomes a Kashef Statement before any
  reconciliation exists. Separate uploads (another chat, another day, Desk or
  chat) become a lookup, not a merge. The same bytes, side and company reuse
  the statement, so one correction shows in every reconciliation that uses it.

## Reading

Phase 0 rules:
- **Cells are named:** `cells: [{column, value, uncertain}]`. A positional
  array failed: one model dropped the all-empty "ت" column in every row and
  shifted every value.
- **Columns are mapped by content** (`normalize.assign_roles`), because the
  same model put each value under its neighbour's label:
  - the column whose values contain "/" is the date;
  - the nearest numeric column before it is the invoice number;
  - the next one after it is the amount;
  - a further numeric column may be a running balance.

  A number followed by a currency word (e.g. «٣٨٠٠ دينار») counts as numeric.
- **Normalization is in Python.** Raw values are stored forever; the first
  normalized value is kept when a person corrects it.
- **`uncertain` is stored, never used.** 12 readings, 0 flags, dozens of wrong
  cells.
- **Year plausibility is a deterministic check.** Models read ٢٠٢٦ as 2023 and
  ignored the prompt's rule about it.
- **The model's reading is kept** (`reading_raw`). **Re-normalize** applies new
  rules without paying for the reading again.
- **Second read.** A second model or image mode reads in the same job. It's
  compared only for rows that end up in review; a row matched on all three
  fields is already confirmed by our books.
- **Readers are settings:** (Providers row, model override, image mode).

Phase 0 accuracy, one handwritten page:

| Reader | Image | Invoice | Date | Amount | Rows fully right |
|---|---|---|---|---|---|
| gpt-4.1-mini | split | 100% | 86% | 86% | 18/22 |
| gpt-4.1-mini | whole | 95% | 5% | 91% | 1/22 |
| gpt-4.1 | split | 82% | 0% | 61% | 0/22 |
| gpt-4.1 | whole | 59% | 5% | 45% | 0/22 |

- At temperature 0, the three runs of the best setup were identical, so the
  same model reading twice catches nothing.
- A second reading by another model or mode caught 61–89% of the remaining
  cell errors in review rows, at the cost of flagging many cells.
- Claude readers were not measured yet (no key was available).

### Reading changes of 2026-12-05 (real supplier statements)

Measured with `tools_eval` on a 3-page handwritten statement (39 rows, KRC-2026-00029)
and re-checked on the 12 Phase 0 readings. Numbers: "Reading evaluation" below.

- **Plausibility checks** (`services/plausibility.py`, pure). A model misreads
  a digit with `uncertain: false`, and a second model may misread it the same
  way. These checks compare a line with its neighbours and the statement,
  the way a person scanning the page notices that something is off. A check
  never changes a value. Every doubt is in `review.MATCH_FLAGS` and sends a
  non-exact pair to review. On a pair that matches our books exactly on
  invoice no. + date + amount, the doubts are shown as information only
  (`match.INFO_ON_EXACT_MATCH`), because our books confirm the reading
  independently. The same holds for the second reader disagreeing,
  `readers_disagree`, `uncertain` and `value_outside_column`. Only
  `duplicate_from_reading` still forces review there: the same invoice no.
  read twice means one of the lines is really another invoice. Measured on
  2026-12-05 on the 12 Phase 0 readings: automatic acceptance on the best
  reading went from 11 to 13 of 22, correct lines held only by a doubt went
  from 2 to 0, and still no wrong line was accepted on any reading (12 Phase 0
  readings and 14 of the 3-page statement). A correction of a
  field clears the doubts about that field (`FIELD_CHECKS`). The checks:
  - `amount_outlier`: the amount is ≥ 5× or ≤ 1/5 of the statement's median.
  - `sequence_break`: across all pages, when the invoice numbers mostly
    increase, a number outside its two neighbours.
  - `duplicate_from_reading`: the same invoice no. read twice.
  - `date_order`: on a page whose dates mostly run forward, a date outside
    its two neighbours, when those two neighbours are in order with each other.
    - So a run of two or more older dates is not flagged: KST-2026-00008 page 3,
      invoices 127-135, which are written so on the statement. The run's first
      line has neighbours out of order, and the lines inside it run forward.
    - Measured on 2026-12-05 on 53 readings (81 scorings, with and without the
      second reader): the Phase 0 and Phase 1 readings, every tools_eval run,
      and KST-8 / KRC-29.
      - On KST-8, the correct lines flagged are single outliers on the
        statement: 77 (first line), 82, 128 (inside the run) and the pair
        106/107 (21 then 16 April).
      - A wrong pair has the same shape: 105/106 read as 14 then 11 April, in
        13 readings.
      - 57 wrong lines across the readings were caught by date_order alone.
      - Two variants were tried. Each took KST-8 from 6 to 4 correct lines
        flagged, and the total from 679 to 625, but added silent errors:
        - not flagging two adjacent lines: silent errors 238 -> 266, on 14
          readings;
        - flagging only a date more than 7 days from both neighbours: 238 ->
          275, on 18 readings.
      - The rule is unchanged; a test locks in the run behaviour.
  - `year_outlier`: a single row whose year differs from both its neighbours.
    Islands of up to 3 rows were tried: the Phase 0 statement really has 3 such
    rows, so that version doubted correct values.
  - `after_statement_date`: a date later than the latest date written on the
    statement's header.
  - `columns_swapped`: the amount fits the invoice-number sequence where the
    row's own number doesn't.
- **Prompt.** The "today is …" hint is gone: on the 3-page statement it pulled
  2025 rows to 2026, and a 2025 row read as 2026 is still plausible to
  `year_implausible`. The schema now asks for:
  - per row: `annotation`, the handwritten note or mark beside the row (✓,
    «مدفوع», «غير موجود», ditto marks). It is stored on the line and shown,
    never matched on;
  - per cell: `outside_column`, which gives `value_outside_column`, a doubt;
  - every number written outside the table (`written_totals` with
    `is_total`). Only labelled totals feed the independent check; the rest go
    to `header_raw` for the reviewer.

  Ditto marks in a cell take the value above, and the raw keeps the mark.

  Two prompt changes were measured and dropped:
  - **A per-cell digit count (`digits`, for a `digits_count` check).** It made
    the reader *add* digits: 300 read as 3800, 250 as 2500. Amount accuracy
    fell from 0.74–0.77 to 0.59–0.69. Removed.
  - **Dropping "today"** did not stop 2025 being read as 2026: 5 rows in one
    of two readings. `after_statement_date` catches those rows when the
    statement's date is written.

  The shape descriptions («c.c7» = 2026) were copied literally by one reader,
  so the prompt now says they are never output.
- **Text layer** (`use_pdf_text_layer`, off by default). A PDF page with a
  real text layer is read from that text, with no image, through kashef_chat's
  public `file_reader.pdf_page_texts`. That function uses the same rule as the
  chat. Scanned pages are still read as images.
- **Preprocessing** (`image_preprocessing`, off by default and not
  recommended; `preprocess.py`, Pillow only). On the sample it made amounts
  worse: accuracy 0.31 against 0.69, in 2 of 2 readings. It does a contrast stretch, deskews (±5°, the angle with the
  sharpest row profile) and crops to the written area, never cutting more than
  a quarter of the page. Strip cuts are placed at the least-inked row near
  each even cut, with the vertical rules masked out.
- **Consensus** (`consensus_mode`):
  - **Off.**
  - **Second only** (the default, the behaviour before).
  - **Tie-break.** A third reader reads every page, by default in zoomed
    strips. Per field, the value two readers agree on wins; with no
    majority, the primary's value stays (`normalize.consensus`). A line where
    the three don't all agree gets `readers_disagree` and goes to review,
    unless it matches our books exactly.
    The votes are kept in `second_read_json`.

  Per-line crops were tried first. Rows could not be found reliably with
  Pillow alone on the sample: 37, 2 and 15 ink bands for 19, 2 and 18 rows.
  The third reader therefore reads zoomed strips of the page, not single
  lines.

#### Measurement, 2026-12-05 (3-page handwritten statement, 39 rows; 60 API calls)

Each setup was read twice unless noted. The three criteria come first:
- **silent**: a wrong or invented line with no signal at all; in brackets, with
  no flag that forces review;
- **correct flagged**: correct lines flagged anyway, the review load;
- **accuracy**: invoice / date / amount.

All rows include the plausibility checks.

| Setup | Silent (policy) | Correct flagged | Accuracy | s | ~USD |
|---|---|---|---|---|---|
| Phase 0 prompt, first reader alone, no checks | 14, 15 | 1, 0 | .92/.85/.77 | 32 | 0.018 |
| Phase 0 prompt, first reader alone, with checks | 7, 6 | 3, 4 | same | 32 | 0.018 |
| Final prompt (v2c), first reader alone | 11, 6 | 2, 2 | .92/.85–.77/.69–.77 | 26 | 0.017 |
| mini split + 4.1 whole, Second only (prompt with digits) | 2 (8), 2 (13) | 18, 16 | .92/.85/.69 | 46–49 | 0.07–0.08 |
| mini split + 4.1 **split**, Second only (prompt with digits) | 0 (8), 1 (13) | 19, 19 | .92/.85/.69 | 43 | 0.074 |
| + preprocessing (prompt with digits) | 2 (3), 3 (4) | 5, 4 | .92/.85/**.31** | 41–47 | 0.07 |
| Tie-break, + 4.1 strips (whole / split second) | 0 (0) ×4 | 21, 21, 23, 22 | .92/.85/.69–.77 | 57–63 | 0.14 |
| Tie-break, mini split + 4.1 whole + mini strips (once) | 0 (0) | 19 | .97/.77/.64 | 82 | 0.094 |

Findings:
- **The checks halve the first reader's silent errors at no cost.** What
  remains is a digit misread that looks right in place: 200→500, 700→750,
  a day 12→14. No single-reader check can see those.
- **Tie-break had no silent error in 5 of 5 readings.** But the OpenAI
  readers rarely agree all three, so nearly every line not matched exactly
  goes to review.
  It is not a default until a stronger independent reader (Claude) is
  measured.
- **A second reader in split mode still let one wrong line through** (30
  read as 300 by both).
- **Written totals were never read.** Annotations were seen on 8–25 of the
  38 annotated rows, varying from run to run.

## Spreadsheets and sides

- **Formats.** A Kashef Statement Format is matched by header signature; SAP
  FBL1N is a fixture. For an unknown layout the model sees the headers and 5
  sample rows only.
  - Proposed date and amount columns are checked by content: without a balance
    role, the model mapped a balance column to posting date.
  - An Accounts Manager approves the format and chooses its side. In one test
    the model still proposed a credit column as the invoice number, so this
    step stays essential.
- **Side of a file**, in this order:
  1. a side the caller gives;
  2. an approved format's default side;
  3. supplier signals: a «اسم الحساب: …» header, debit/credit/balance columns,
     or Arabic presentation-form text (a PDF→Excel conversion);
  4. otherwise a spreadsheet has **no side** and nothing is read until a person
     chooses. A photo or PDF is a supplier statement.

  The old default ("Our Books") had put a real supplier statement on the wrong
  side.
- **Side lock.** The side is locked once reading starts. **Change Side** re-links
  and re-runs the draft reconciliations that use the statement, is refused
  while a completed one uses it, and is recorded.

## Matching (`services/match.py`, pure Python)

- **Passes**, in this order:
  1. Exact normalized invoice number. If the number repeats on either side,
     the row still pairs when exactly one row on each side agrees on invoice
     no + date + amount (pass 1b, below).
  2. Pass 1c: same invoice no. and amount, date within the suggestion window,
     unique both ways. Matched with Differences (date), reviewed.
  3. Same amount and same date, unique both ways. A suggestion
     (`same_amount_and_date`).
  4. Pass 2: one confusable digit or two adjacent digits swapped, with the
     same amount and a date in the window. Candidates are ranked by date
     distance. The pair is refused when another free supplier row of the same
     amount is closer to our row. A suggestion.
  5. Pass 3: amount + date only, unique both ways, same date tried first. A
     suggestion. When both rows carry different, unrelated numeric invoice
     numbers, the window is `amount_only_window_days` (7), not the suggestion
     window.

  For a row whose year failed the check, the date comparisons in 1c, 2 and 3
  use day and month only. Items 2 and 3 are stored as pass 1 and pass 3. See
  "Typed ledgers against SAP" below.
- **Reasons:** digit_confusion, transposition, amount_separator_shift ("297,50"
  read as "2975,0"), date_day_month_swap, year_only, year_implausible,
  outside_period, duplicate, balance_break, amount_missing,
  amount_and_date_only, same_amount_and_date, invoice_is_amount. These are stored
  codes. Users only see words: `chat_text.REASONS` in English and Arabic,
  sent to the form through `onload`, so Desk and chat say the same.
- **Review policy:** only an exact three-field match with no failed check is
  accepted automatically. On the 12 Phase 0 readings, no misread row was
  accepted (a unit test).
- **"Unexplained" is an identity, not a check.** Only a written total or a
  running balance is independent.
- **Re-runs are idempotent and quiet:** rows whose pair is unchanged are
  updated in place, an identical re-run saves nothing, and a decision survives
  while the row's inputs are unchanged.

Expected result on the anonymized ground truth (a unit test):
- 14 matched;
- one row with a date difference (13 vs 31, a transposition);
- one row with an amount difference only (.50 vs .05);
- six rows only on the supplier statement, two of them outside our books'
  period;
- gap 1,187.15, or 2,448.05 when one ambiguous cell is read the other way.

## Typed ledgers against SAP (KRC-2026-00028, demo site, 2026-12-05)

The first real ledger-against-SAP run had correct totals but several wrong
pairings. The supplier sent an Excel debit/credit ledger: 59 lines, three
accounts one after another. Our side was SAP FBL1N: 48 lines. The totals were
7,021.61 and 7,483.18, with a gap of −461.57.

**Crossed pairs.** Supplier "٦٥ف" (25/5, 191.40) was paired with our EIN00056
(24/4) by pass 2 as a transposition (65↔56). Supplier "١٩١.٤٠ف" (24/4) was then
paired with our EIN00057 (25/5) by pass 3. Each of them had a row of the same
amount on its own date. Pass 2 accepted any date in the 45-day window, and it
ran before anything tried an exact date.
- Fix: same amount and same date now run before pass 2. This is pass 3's
  window 0, moved up.
- Pass 2 ranks several candidates by date distance instead of refusing all of
  them.
- Pass 2 refuses a pair when another free supplier row of the same amount is
  closer to our row.

**The amount typed as the number.** "١٩١.٤٠ف" became invoice no. 19140.
- Fix: a cell whose text (without «ف» and spaces) is a number with exactly two
  decimals, worth the line's own amount, gives `invoice_no = None` and the
  check flag `invoice_is_amount`. The raw value is kept. This applies in
  `ledger_lines`, `sheet_lines` and `lines_from_reading`.
- A flagged line is always reviewed.
- `review._line_dict` applies the same rule at matching time to lines read
  before this change. The stored line changes only when the file is read
  again, and a person's correction of the number is never overridden.

**A suggestion on the amount alone.** Supplier 265 (30/8) was suggested
against our 186 (26/7). Both are 191.40, 35 days apart, and the two numbers
have nothing in common. Two different numbers are evidence against the pair.
- Fix: when both numbers are numeric, differ, and are neither a digit variant
  nor a prefix or suffix of each other, pass 3 may bridge only
  `amount_only_window_days`. That is a new setting, 7 days by default.
- 285 against our 900285 (a prefix) is still suggested.
- A row with no usable number keeps the 45-day window.

**Repeated numbers.** The supplier repeats 4, 5, 6 and 15, for example 5 at
60.00 on 13/5 and 5 at 247.50 on 21/7. Pass 1 skips repeated numbers. Their
true pairs, 1 to 5 days apart, fell to pass 3 as "amount and date only",
although the number agreed too.
- Fix: pass 1c (same number and amount, a date in the window, unique both
  ways). The result is Matched with Differences, with the date flag.

**Misread hints on typed files.** Invoice 1, dated 4/2 by the supplier and
3/2 by us, said `digit_confusion`.
- These hints exist for handwriting misreads: digit_confusion and
  transposition on a date or an amount, amount_separator_shift and
  date_day_month_swap.
- Fix: `run_matching` sets `cfg["supplier_handwritten"]` from the supplier
  statement's source (Image/PDF). The hints run only then.
- year_only and year_implausible are unchanged.
- The pure default is True, so a caller that passes no setting keeps every
  hint, as the Phase 0 tests do.

**The review policy is unchanged.** Only an exact three-field match with no
failed check is accepted automatically. Every pair these changes add or move
is reviewed.

**Effect on the Phase 0 evidence.** The ground truth, the best reading and the
worst reading give the same items as before, and the zero-silent-errors test
passes. In three gpt-4.1 split readings the misread 105 is no longer
suggested against our 115 (the ground truth has 105 only on the supplier
statement). The misread 79 now comes from pass 1c rather than pass 3. Both
are still reviewed.

## What our books' file can't explain (`services/books.py`, 2026-12-05)

On KRC-2026-00029 the gap was 13,050, and no matching could explain it:
- every one of our 20 lines was cleared, because the export held paid items,
  not open ones;
- the file mixed two company codes, 2000 and 3000.

Nothing told the reviewer. Run Reconciliation now profiles our books (open
and cleared counts, company codes, date range) and stores the warnings on the
reconciliation (`books_warnings`, JSON). Desk shows them at the top of the
summary, and the chat summary and the "ready" message list them first. Both
use the English and Arabic texts in `chat_text.WARNINGS`.

- `our_books_all_cleared`: every line (not struck, not excluded) is cleared.
  A file with no clearing column has none cleared, so it never warns.
- `mixed_company_codes`: more than one company code. The code comes from the
  format's `company_code` role. SAP FBL1N now maps "Company Code"; any other
  file falls back to a header named like one
  (`normalize.COMPANY_CODE_HEADERS`). It is stored on the line, so lines read
  before that have no code. For those, the code is taken from the
  statement's own file by row (`ingest.company_codes_from_source`, read
  only). A code is file content: only a value shaped like a code
  (`books.SAFE_CODE`) is shown, anything else shows as "?".
- `no_overlap`: the two files cover different sets of invoices. It is raised
  when all three hold:
  - the date ranges overlap;
  - the invoice-number ranges overlap (the last run of digits in each number;
    at least `MIN_NUMBERED` numbered lines per side);
  - fewer than `NO_OVERLAP_SHARE` (10%) of the smaller side's lines pair on
    the invoice number (passes 1, 1b and 1c, all recorded as pass 1).

  Amount + date suggestions don't count, because they are not evidence that
  the files hold the same invoices.
- `periods_dont_overlap`: our date range and the supplier statement's don't
  meet, so the files are for different periods. When this is raised,
  no_overlap is not checked.

With either of these (`books.UNEXPLAINABLE`):
- the gap is shown as "not explainable from these files";
- `gap_is_final` stays 0 even with nothing pending.

Submit is unchanged; it depends only on pending rows.

Correction (2026-12-05): the first version called the period case
`no_overlap`. That name now means the different-invoice-sets case, as
intended.

Warnings change no line, pair, total or review decision.
- KRC-2026-00029: all cleared, company codes 2000 and 3000, and no_overlap
  (0 of 20 lines pair on the number; 112↔109 is an amount + date suggestion).
- KRC-2026-00028: no warning (36 of 48 pair on the number); 20/16/5/18/7 and
  gap −461.57 unchanged.

## Line crops and both entry points (Phase 3, 2026-12-05)

### Approximate line crops (`services/crops.py`)

After a reading, each line of an image or PDF statement gets a crop of its
page: the line plus `MARGIN_ROWS` (3) rows above and below, at the page's full
width.
- Shown at the top of the line's form (Kashef Statement) and of the item's
  form (Kashef Reconciliation), labelled "approximate".
- A private File, not attached, served only by `api.line_crop` after the
  statement's own read check. Guest and an unknown line are denied.
- Written with `db_set`, so a statement gets no new version.
- Made again after `renormalize`, from the statement's stored file.
- A failure is logged and costs the crops, never the reading.

**Why by row order.** The model returns no coordinates, and finding rows from
ink bands failed in Phase 1. So a line's place is estimated from its order
among the lines read from its page, inside the table.

**How the table is found.** The table is the span of its vertical rules
(column borders), which leaves out the letterhead and the footer:
- The page is binarized at full size before shrinking, so 1-2 px rules
  survive.
- Each rule is traced one pixel sideways per row, because a tilted page moves
  it ~7 px.
- Only the long rules count. The table runs from the highest start to the
  lowest end among them.
- Slot 0 is the column titles.
- A row is at most `ROW_MAX_SHARE` (6%) of the page height, so a page with
  two lines starts at the table's top.
- A page without rules uses its written area.

**Checked on KST-2026-00008**, with the images viewed:
- the first, middle and last line of pages 1 and 3, and both lines of page 2,
  are in their crops;
- the middle lines are near the centre;
- 136, the last line before two blank rows, is inside.
- An earlier version that spread rows over the written area put the
  letterhead in line 1's crop.
- Cost: 2.1 s for 3 pages (39 crops, ~78 KB each).
- Tests (pure, synthetic pages): `tests/test_crops.py`.

### Warnings in both entry points

- **One statement, before matching** (`books.statement_warnings`):
  - side_may_be_wrong;
  - side_set_by_format;
  - our_books_all_cleared;
  - written_total_mismatch;
  - lines_with_doubts (count).

  They are computed values only. They come back from every tool call that
  describes a statement (`ingest.describe`, with a reply instruction), and in
  the background message when a statement is read (`post_statement_read`).
  `post_reconciliation_ready` already carries the summary: warnings first,
  the independent check, and the pending count.
- **A file on the wrong side is kept, never refused.** When the user gives
  "our books" for a spreadsheet whose own signals say supplier statement (a
  party is named), the side is kept with `given_side_contradicts_file`, and
  the user is told they can use Change Side.
  - An approved format still sets the side (side_set_by_format, now told).
  - On the stored files, the SAP FBL1N exports give no signal, so there's no
    false warning; the supplier's ledger KST-2026-00005 gives three.
- **Tool descriptions:** the agent tells the user every warning, never calls
  the gap final unless `gap_is_final`, and leaves corrections and decisions
  to the user in the document.
- **The summary's instruction words no_overlap and periods_dont_overlap
  separately.** On KRC-2026-00030 the agent had turned no_overlap into "the
  periods and numbers don't overlap".

### Reading time (3-page KST-2026-00008)

| | reading | whole job |
|---|---|---|
| before: gpt-4.1-mini split + gpt-4.1 whole, one after the other | 46-49 s (tools_eval) | - |
| after: Opus 5.5 split alone | ~30 s (tools_eval) | ~40 s, with rendering, crops (2.1 s), saving and matching |

- Pages are read in parallel (`PAGE_WORKERS` = 4), and the job timeout stays
  1800 s.
- A third reader on disputed lines only was not built. Tie-break measured no
  better (Reader choice), and consensus is off with Opus alone.

## Reading quality: handwritten Arabic-Indic digits (2026-12-05)

Three layers, all off by default (Kashef Reconciliation Settings, section
Reading quality). Measured with `tools_eval` on handwritten_pdf_3p (39 lines,
3 pages, 200 dpi) and handwritten_photo_1p (22 lines, phone photo 1200x1600);
the stored readings are re-checked with `tools_eval.check_stored` (no new
reading) and stopped runs resume with `tools_eval_resume`. Costs are exact
(SDK usage, input/output at list price); `tools_eval`'s own estimate counts
Opus 5.5's thinking as input and is about 25% low.

**What the providers receive** (`services/vision.py`). Anthropic, Opus 4.7+ and
Sonnet 5+: up to 2576 px long edge and 4784 visual tokens (claude-api skill,
shared/model-migration.md). OpenAI detail high: fit 2048, short side 768
(community posts, unconfirmed). Neither sample is downscaled by Anthropic;
digits are ~16 px (photo) and ~32 px (PDF), under one 28 px patch.

**Opus split alone is not stable.** Photo, three readings: 2, 1 and 3 silent
errors (a date 15 read 10 in all three; then 2 read 3 in an amount, 9 read 4 in
a day, an amount with a tenfold zero, each in one reading). PDF, five readings:
0, 0, 1, 0, 0 (a 4 read 8 once). Which cell goes wrong changes between
readings of the same image, so no rule on the first reading's values can find
them; a second, independent look can.

**Layer 1, adaptive fit (upscale + parts).** Photo, 2 readings: 2 and 2 silent
(a new amount error, 4 read 9), against 1-3 for the fixed split; $0.127 a
reading against $0.095. No gain on the photo; the PDF was not measured (it is
not downscaled either). Stays Fixed.

**Layer 2, glyphs before values.** gpt-4.1-mini: the year misread went away
but silent errors went up (photo 3-4, PDF 3-10, against 0-1 and 9-17 without):
it adds zeros (50 -> 5, 297.5 -> 2975). Off for mini. Opus/Sonnet: not
measured yet (budget).

**Layer 3, zoomed check** (`services/verify.py`). Every stored Opus reading,
checked again with enlarged line crops; the check never sees the value read.

| reading | checker | cells | silent before -> after | needless flags (lines) | made silent | check time | check cost |
|---|---|---|---|---|---|---|---|
| photo #1 | Opus | 59 | 2 -> 1 | 3 -> 3 | 0 | 33 s | $0.31 |
| photo site | Opus | 59 | 3 -> 0 | 4 -> 3 | 0 | 31 s | $0.28 |
| PDF #1 | Opus | 116 | 1 -> 0 | 7 -> 6 | 0 | 23 s | $0.54 |
| PDF earlier #1 | Opus | 116 | 0 -> 0 | 6 -> 6 | 0 | 24 s | $0.53 |
| PDF earlier #2 | Opus | 116 | 0 -> 0 | 9 -> 6 | 0 | 21 s | $0.53 |
| PDF site | Opus | 116 | 0 -> 0 | 6 -> 6 | 0 | 23 s | $0.52 |
| photo #1 | Sonnet | 59 | 2 -> 0 | 3 -> 4 | 0 | 93 s | $0.24 |
| photo site | Sonnet | 59 | 3 -> 1 | 4 -> 3 | 0 | 104 s | $0.22 |
| PDF #1 | Sonnet | 116 | 1 -> 0 | 7 -> 10 | 0 | 39 s | $0.31 |

- Opus as checker: 5 of the 6 silent errors became visible doubts, 4 of them
  with the right value offered ("zoomed reading"); one (a date 15 read 10) was
  read the same way by the check. On correct cells it disagreed once (an
  invoice number, on a line already wrong). Cleared doubts never hid an error:
  "made silent" is 0 everywhere, and needless flags went down (28 -> 24 lines
  over the four PDF readings), because an agreeing check clears "uncertain".
- Sonnet as checker: cheaper, 3x slower on the photo, and it disagreed with 8
  correct cells (dates 30 -> 31, invoice numbers off by one row): more needless
  doubts. It agreed with one wrong amount that Opus caught.
- "Flagged only" caught none of them: a silent error has, by definition, no
  flag to select it. It only clears needless doubts.
- **"Flagged + risky" is not a selective check.** The risky rule (amount
  ending in 0, with decimals or starting with 2/3/4; a day or month with
  0/2/3/4/5/9; invoice digits in the confusable groups) selects about 90% of
  the cells in practice: 59 of 66 on the photo (89%), 116 of 117 on the PDF
  (99%). Handwritten values are mostly made of the confusable digits. So
  layer 3 is a second, zoomed reading of nearly every line, priced as such:
  about 3x the reading on the photo (one dense page) and about 2x on the PDF.
  A narrower rule would miss the errors: every one of the six was a "risky"
  cell and none had a flag.
- First run lost a whole request: 20 crops x 3 questions, and Opus's thinking
  hit max_tokens 4000. Now 10 crops a request and 16000 tokens; a lost request
  changes nothing (its cells count as unread).

**Layer 2 on Opus (glyphs, Fixed fit), one reading per sample.** Photo:
1 silent (the date 15 read 10 again), but two other misreads came back marked
uncertain instead of silent; no cell broken that the plain readings had right.
PDF: 0 silent, all cells right. Cost $0.145 against $0.095 (photo), 49 s against
27 s. Layer 3 over it: the 15/10 date was read the same way by the zoomed
check. Glyphs do not fix that misread. Not enabled.

**A second full Opus reading on shifted strips** (`split_parts(offset=0.5)`:
cuts at 1/4 and 3/4, three parts). One shifted reading per sample was paired as
the second reader with every stored Opus reading (scored like the pipeline's
second read: a disagreement is a flag).

| first reading | alone: silent / needless | + shifted second: silent / needless | + layer 3 (Opus): silent / needless |
|---|---|---|---|
| photo #1 | 2 / 3 | 0 / 6 | 1 / 3 |
| photo #2 | 1 / 3 | 0 / 7 | not run |
| photo site | 3 / 4 | 0 / 6 | 0 / 3 |
| photo glyphs | 1 / 5 | 0 / 6 | 1 / 3 |
| PDF earlier #1 | 0 / 6 | 0 / 7 | 0 / 6 |
| PDF earlier #2 | 0 / 9 | 0 / 10 | 0 / 6 |
| PDF #1 | 1 / 7 | 0 / 8 | 0 / 6 |
| PDF site | 0 / 6 | 0 / 7 | 0 / 6 |
| PDF glyphs | 0 / 6 | 0 / 7 | 0 / 6 |

Exact cost per page: shifted second reading $0.12 (photo), $0.10 (PDF);
layer 3 $0.28-0.31 (photo), $0.18 (PDF). Time: +29-38 s per statement when
the second reader runs after the first.

- The shift is what matters, not a second reading as such. All four plain Opus
  readings of the photo read the same date 15 as 10. Paired with each other
  they still leave 1-3 silent errors (computed from the stored readings, no
  call). The shifted reading read that row right. Rows near a cut seem to be
  read worse, and the same cut gives the same misread.
- A second reading only flags; it adds 1-4 needless doubts per statement.
  Layer 3 removes some (it clears "uncertain" when it agrees), and it offers a
  value, which can be wrong (one suggestion read 247 as 3472).
- One shifted reading per sample: its own variation is not measured. On the
  PDF it misread one date, which only added a needless doubt.

**Shifted second reading, three readings per sample, and the zoomed check
under the new rule** (2026-12-05, $1.12). Setting `second_strip_offset`
(Off / Half strip, default Off); with a second reader the zoomed check clears
"uncertain" only, never a flag, and always looks at the cells the readers
disagree on (`verify.decide`, `verify.disagree_cells`).

- Shifted readings alone: photo 0, 0, 1 silent; PDF 1, 0, 0. Each paired with
  every stored Opus reading (photo 4 x 3, PDF 5 x 3): silent 0 in 25 of 27
  pairs. The two others: shifted #3 read an amount 247 as 347, as two of the
  first readings did. Needless doubts added: photo +1 to +4, PDF 0 to +1.
- First + shifted + zoomed check "Flagged only" (real calls, three pairs):
  6-11 cells, 6-10 crops, silent unchanged (it only looks at flagged cells, and
  those are already flagged), needless doubts -1 to 0. But on the photo the
  check read 6 of 14 correct amounts with an extra digit (295 -> 2952, 241 ->
  2413), the same rows where the shifted reading had added one: the reviewer
  would see two readings agreeing on a wrong value. Cost $0.07-0.12 per photo
  page, $0.04 per PDF page; 10-35 s.
- First + shifted + "Flagged + risky": silent 0 in all 27 pairs, needless
  doubts -0 to -3. Computed from the answers the earlier checks gave, no new
  call. The "Flagged only" calls show that answers change with the batch they
  are asked in, so treat this as an estimate. Cost as layer 3 alone: $0.29
  per photo page, $0.18 per PDF page.
- Answers rebuilt from another batch are not valid for a narrower check: the
  rebuilt "Flagged only" agreed on the cells the real calls misread.

**Recommendation.** On demo-reconcile (decided 2026-12-05): verify_mode
"Flagged + risky", verify model Opus 5.5 (Claude Reader), image fit Fixed,
glyphs off. Measured since: an Opus second reader on shifted strips catches
every silent error here, including the one layer 3 misses, at about half
layer 3's cost, with more needless doubts. That needs a setting for the
second reader's offset, which does not exist yet.

**Known limits.** Two samples only, one photo, one shifted reading each. A
cell the zoomed check misreads the same way stays silent (1 of 6 here).
Layer 3 costs more than the reading. Layer 1 on the PDF and Sonnet as the
reader are not measured; glyphs on Opus once per sample.

## Shape and closed checks: zeros and fives (2026-12-05)

Two misreads keep coming back in handwritten Arabic-Indic digits. First, the
trailing zeros of an amount: a zero is written as a dot, and a dot at the end
of a number has nothing on its right to hold it, so 140 is read as 1400. Zeros
between digits (104, 109) are read right. Second, a round five read as a zero:
the photo's day 15 was read as 10 by about 8 readings, both readers and the
zoomed check included. Two checks aim at these. Both settings default to Off.
Neither changes a value: a doubt adds a flag and a suggestion that the reviewer
sees with the crop.

**Shape check** (`services/shape_check.py`, setting `shape_check`). This check
is deterministic and calls no model; it needs numpy and opencv (pyproject),
and without them it skips itself and records why. On the original page it
does the following:
- It thresholds adaptively; Otsu takes a photo's dark background for ink.
- It fits the column rules with a Hough transform, so leaning and broken rules
  are found.
- It places each mark in a column by its centre, the columns matched to the
  roles of `columns_raw`, right to left. The scan's edge is never a rule.
- It groups the marks into written lines and checks them against the lines
  read; any mismatch skips the column. The title row is above the first row
  rule.
- It removes rules from the ink only:
  - solid rules: the thin runs across a fitted rule (a stroke that crosses the
    rule stays whole);
  - dotted rules: the marks no bigger than that line's own dots (2× their
    median), so a zero on the line stays.
- It classifies each mark relative to the cell's digit height and pen width:
  - loop: has a hole;
  - dot: small, compact, at least a pen dab of ink, not high;
  - comma: reaches below the baseline;
  - digit, or dust.
- Amount: it counts the trailing dots of the number, without the word written
  beside it. Different counts give `zero_count_mismatch`; a digit read where a
  dot is written (180 read for ١٠٠) too.
- Date: it matches the day (the month only when every symbol matches) and
  finds a 0 read on a full-size mark, or a 5 read on a clear dot, giving
  `loop_dot_mismatch`.
- Anything ambiguous gets no verdict (low_confidence or skipped): a symbol
  count that doesn't add up, dots of different sizes, an unclear mark after
  the digits.

It runs before the zoomed check, and the cells it doubts join it. On the
original page it takes 0.5-0.7 s per page.

S1 over every stored reading (no call; a sample has a 22-line photo and a
3-page PDF of 39 lines):

| sample | readings | silent errors (zero/five) caught | correct cells flagged | low confidence / skipped |
|---|---|---|---|---|
| photo | 9 (Opus split x5, shifted x3 + site KST-2026-00016 x2 counted apart) | the day 15 read 10 in all 6 readings that had it; 140 read 1400 in both that had it | 0 | 10-13 of 44 cells |
| PDF | 8 | none to catch (the 400 read 480 sits on page 2, skipped: its amounts are written outside the table) | 0 | 16 + 4 of 78 cells |

Thresholds are shares of the cell's digit height or pen width, set on what
the cells showed, not on a given cell. Debug images of the flagged cells are
in `local_samples/shape_check_debug/` (measurement only).

**Closed check** (`services/closed_check.py`, settings `closed_check`,
`closed_check_provider`, `closed_check_model_override`). It asks only the
targets, and only those the shape check located:
- amounts whose whole part ends in 0;
- days and months holding a 0 or a 5;
- cells the shape check doubts.

That is 30% of the cells on the photo and 70% on the PDF, where almost every
amount ends in 0; "risky" picks about 90%. The cell alone is cleaned of rules,
dust and the word beside it, and enlarged 3×. Up to 10 crops go in one
request with a required schema and closed questions: the dots after the last
full-size digit and a decimal comma, or dot_zero / round_five / other per
symbol of the day and month. The value read is never sent. A disagreeing
answer gives `closed_check_disagree`; an agreeing one clears nothing.

Measured with Opus 5.5, real calls, $0.745 in all:
- Round 1 (the first prompt and crops): it agreed with both photo errors and
  flagged 7 correct PDF amounts. Leftover specks in the crop were counted as
  dots, and ticks were not counted as "dots".
- Round 2 (number-only crops, zeros described as dots or short ticks):
  - photo: 140 read 1400 fixed (in agreement with the shape check) on both
    readings; the day 15 read 10 still agreed with; one correct day 15 flagged
    as 10 on one of the two runs (113, a small round five);
  - PDF: 0 flagged, 0 fixed.
  - Cost per page: photo $0.053-0.068, PDF $0.080-0.087; 11-18 s per
    statement.

**Final table** (silent errors after the checks, per reading; correct cells
flagged: the policy count, the shape check adds 0):

| setup | photo silent | PDF silent | correct flagged (lines) | extra cost / page |
|---|---|---|---|---|
| a. Opus alone + S1 | 1, 0, 2, 0, 2 (was 2, 1, 3, 1, 3) | 0, 0, 1, 0, 0 (unchanged) | photo 3-5, PDF 6-9 | $0 |
| b. a + S2 | as a | as a | as a, +1 on one photo run | +$0.05-0.09 |
| c. two readers (shifted) + zoomed check + S1 | pairs: 0 in 13 of 15 (247 read 347 in the 2 others); site KST-2026-00016: 0 (was 1: the day 15, missed by both readers and the zoomed check) | 0 in all 15 pairs | photo 4-7, PDF 6-10 | $0 |
| d. c + S2 | as c | as c | as c, +1 on one photo run | +$0.05-0.09 |

c for the pairs is first + shifted without the zoomed check (only rebuilt
answers exist for those, which are not valid); KST-2026-00016 is the real
current setup with its own zoomed answers.

**Conclusion.** Opus alone + S1 doesn't reach zero silent errors: what is left
(247 read 347, a date of 68) is not a zero or five, so the second reader and
the zoomed check can't be dropped on this evidence. S1 catches the systematic
error that every other layer missed, at no cost and with no needless flag
here. S2 adds nothing over S1, costs $0.05-0.09 per page and gave a needless
flag.

**Decision (2026-12-05).** On demo-reconcile, `shape_check` was set On; the
settings before the change are in
`local_samples/settings_before_shape_check.json`. `closed_check` stays Off,
and its code stays in the repository for a later measurement. The second
reader and the zoomed check are unchanged. Why the closed check was not
turned on (round 2, the better round):
- It caught nothing the shape check missed. The one error it fixed, 140 read
  1400 on both photo readings, the shape check had already flagged with the
  same suggestion.
- It missed the error that matters most. It agreed with the day 15 read 10 on
  both photo readings, and every other layer misses that error too; only the
  shape check catches it.
- It flagged a correct cell: on one of the two photo runs, line 113 has a
  correct day 15, written as a small round five, and the check suggested 10.
  The shape check flagged 0 correct cells over 17 readings.
- It costs $0.053-0.068 per photo page and $0.080-0.087 per PDF page, and it
  asks about 30-70% of the cells. Round 1 was worse: it agreed with both
  photo errors and flagged 7 correct PDF amounts.

**Known limits.** One photo and one PDF, from two hands. 23-33% of the cells
get no verdict. Thresholds were set while looking at these cells, so a new
hand may need them measured again.

## Review usability (from the first real review on the POC site, 2026-11-05)

A person reviewed a reconciliation in Desk and reported seven problems. What
each one was, and what changed:

1. **A misread (69 · 414.60 read as 79 · 416.6) looked like a duplicate
   invoice.**
   - The second reader had read it right (69 · 414.600), but the row only
     listed which fields differed. The row form now shows the second reading's
     values, and Correct has "Use second reading for invoice no. and amount".
   - The values are shown only when `normalize.plausible_same_line` holds:
     - the same invoice no.; or
     - the amount within 1% **and** the same day and month.

     The two readings are aligned by row order, and on the POC site the
     whole-page second reader skipped rows, so invoice 9 was paired with its
     "40" and 105 with "121". Showing those would mislead.
   - "duplicate" now reads "Invoice No. appears more than once on the
     statement, check the reading".
   - **Pass 1b:** the real 79 (identical to our books on all three fields) had
     dropped to a pass-3 suggestion because the misread repeated its number.
     It now pairs when exactly one row on each side agrees on invoice no + date
     + amount. That is still the policy's exact three-field match. The
     zero-silent-errors test over the 12 Phase 0 readings still passes.
2. **Confirm froze the page.**
   - Frappe's row form puts a dark backdrop (`frappe.dom.freeze`) over the
     page. After Confirm, the "Needs Review" filter hid the decided row with
     its form still open, so `hide_form()` never ran and the backdrop stayed.
     The version log shows the reviewer then clicked Confirm a second time.
   - Every row action now closes the row form first and disables its buttons.
     The grid never hides a row whose form is open.
   - The server refuses a second decision on a decided row.
3. **What a Confirm meant was unclear.**
   - Confirm opens a dialog that states it: the values on each side and the
     differences being accepted (or, for a one-sided row, that it stays in the
     gap as an open item). It also has an optional comment.
   - The server stores the same statement in `decision_detail`, with the
     comment, user and time, and the row form shows it.
4. **Reasons were codes** (`amount_and_date_only`). Now words, in English and
   Arabic, everywhere: grid, row form, chat summary.
5. **Run Reconciliation gave no feedback** when nothing changed (an identical
   re-run saves nothing, by design). It now always says what happened:
   - updated;
   - nothing changed;
   - or the statements aren't ready.

   In each case it gives the pending count.
6. **No way to leave a line out.**
   - **Exclude** works on any row, for the supplier line, our line, or both.
   - A reason is required. It is recorded on the reconciliation
     (`excluded_lines`: who, when, why), not on the statement, which stays
     whole for other reconciliations.
   - Excluded lines take no part in matching, both totals or the gap, and the
     summary shows their count and amounts.
   - **Include Again** undoes it. Excluding one side of a pair frees the other
     line for matching.

## The result comes back to the chat (`services/chat_link.py`)

A photo is read in a background job on the `long` queue, the same queue as
the chat turn. On the POC bench one long worker serves every site, so the
reading starts only after the turn that asked for it has ended. Before this,
the chat said "reading in the background", and the result then showed only in
Desk.

- **The agent doesn't wait.** The tools tell it to call `kashef_recon_start`
  right after ingesting both files, even while the photo is Queued or Reading.
  `start` on a reconciliation that is still Processing returns no summary
  table, and tells the agent to say the result will appear in this chat.
- **The result is posted.** When a background read finishes,
  `review.on_statement_ready(..., background=True)` re-runs matching. For a
  reconciliation started from a chat that has just left Processing, it posts
  the summary tables and the document card to that chat through kashef_chat's
  `post_to_session`. That's the same text the tools produce, in the chat's
  language (taken from the user's last message, not the site language), with
  no model call.
- **Other outcomes** are posted too:
  - a failed reading posts its error;
  - a statement read with no reconciliation yet posts "read: N lines, ask me
    to reconcile".
- **Inside a turn nothing is posted** (spreadsheets are read at once): the
  agent reports there itself.
- **Statement warnings are told once (2026-12-05).**
  - **The gap:** a photo that finishes reading after its reconciliation exists
    never had a message of its own. On demo-reconcile, its
    `lines_with_doubts` was never told.
  - **The fix:** the reconciliation message now adds the statement warnings
    of both statements, as ⚠️ lines naming the statement: side may be wrong,
    written total mismatch, lines with doubts.
  - **What it skips:**
    - codes already told in the chat, recorded in the hidden field
      `warnings_told`. It is filled from the ingest reply in a chat turn, from
      the "read: N lines" message, and from this message;
    - codes the reconciliation shows itself (our_books_all_cleared).
  - **Tests:** `tests/test_company_choice.py`.

Verified on the POC site (2026-11-08):
1. A new chat with a fresh copy of the photo plus the SAP export.
2. Turn 2 («نعم») created KRC-2026-00009 as Processing and said the result
   would follow.
3. 48 s after that turn ended, the Arabic summary and the card were in the
   chat, and the realtime event reached the user.

## Never promise a result that can't come (POC site, 2026-11-08)

A user reconciled a supplier's spreadsheet (sample 3) with our SAP export from
the chat, waited, and got nothing. Four causes, all fixed:

1. **The file was a debit/credit ledger** (الرصيد / دائن له / مدين عليه /
   تفاصيل / التاريخ), a layout this version can't read.
   - It got a proposed format mapping "details" to the invoice no. and the
     balance to a date, and the statement sat in Needs Format.
   - Such a file is now recognised (`normalize.is_debit_credit_ledger`) and
     read as it is. See "Debit/credit ledgers" below.
   - Uploading the same file again re-reads a Needs Format spreadsheet, which
     also picks up a format approved since.
2. **The agent offered to approve the format, then promised the result "within
   minutes".**
   - `describe()` now says that only an Accounts Manager approves formats, in
     Desk.
   - `start()` on a reconciliation blocked by Needs Format, Needs Side or
     Failed says what a person must do, and forbids promising a result.
   - A failed file must not be offered for "conversion".
   - After a person approves the format and reads the file again in Desk, the
     result is posted to the chat. Posting now happens whenever matching runs
     outside a chat turn.
3. **The agent swapped the sides.** It sent our SAP export as the supplier
   statement.
   - An approved format's side, chosen by an Accounts Manager, now beats any
     given side (`side.resolve`; the conflict is reported).
   - The tool asks for `auto` unless the user said which file is which.
   - Desk "Read Files" refuses a file attached in the wrong field.
4. **The first reply took 70–136 s** because kashef_chat's reading guide made
   the model retype every row of both spreadsheets before calling any tool.
   - The guide now says: if a tool performs the requested action on the file,
     call it and don't reproduce the content.
   - The same three-turn conversation then took 24 s, 47 s.

## Debit/credit ledgers (`normalize.ledger_lines`, 2026-11-08)

The user asked to match the two files "as they are". A ledger with
مدين / دائن / رصيد columns is read deterministically, without a format,
model or approval. The columns are found by their header words:
debit, credit, balance, date, and details as the invoice no.

- **Every row with a debit or a credit is a line, and amount = debit − credit.**
  Invoices come out positive and payments negative. That is the same
  convention as our normalized SAP lines, so matching is unchanged.
  - A payment has no usable number ("شك تحويل"). The chat calls it «دفعة»
    (Payment) and still never shows the file's own text.
- **Exact copies are skipped.** A row identical to an earlier one in
  reference, date, debit, credit and balance can only be a copy in a running
  ledger. In the POC file a whole section was pasted again across 16,384
  columns (10 rows).
- **Sections.** A running balance that restarts (the balance equals the row's
  own amount) starts a new section; any other discontinuity is a break. The
  POC file held three accounts one after another:
  - 4,465.05;
  - 256.32;
  - 2,300.24.

  Its written total (6,079.55 − 1,614.50) covers the first one only. The
  check says exactly that: "Mismatch: the total row covers section 1 only",
  with each section's sum and "running balance consistent".
- **The year-plausibility check now applies to photos and PDFs only.** It
  exists for handwriting (٢٠٢٦ read as 2023). On a spreadsheet ledger going
  back to 2024 it flagged real dates and sent rows to review.
- **The chat tables use the chat's language** (from the user's words), not
  the site language.

On the POC site, sample 3 against SOA 3 through the chat gave:
- supplier 7,021.61 (59 lines) against ours 7,483.18 (48 lines);
- gap −461.57 before review;
- 20 matched, 10 with differences, 12 suggested, 17 only on the supplier's
  side, 6 only in our books, 45 pending review.

## Phase 1 evidence (POC site)

- **Desk flow.** Photo + SAP export. The web request returned in 0.67 s, and
  the photo was read in the background in about 20 s. After review (four
  corrections, then confirmations) the result equalled the ground truth
  exactly. Submit was refused while rows were pending.
- **Chat flows** (both files in one message, separate chats, Desk→chat,
  chat→Desk) produced the same documents.
- **A re-encoded copy of the same photo** had ٢٠٢٦ read as 2023 on 16 rows.
  Only the one correct row was accepted automatically; Fix Year then restored 9
  more matches as recorded corrections.
- **Permissions:** an unauthenticated user was denied at every entry point,
  including the page images.
- **Live chat:** with display blocks, the reply and the saved chat matched the
  tool's markdown byte for byte, and the document card survived reopening the
  chat from History.

## Security

- **Files.**
  - Every read goes through `get_readable_file` (`File.has_permission` for the
    explicit user).
  - The statement gets a new private copy of the file; the user's own File
    record is never changed.
  - Page images are private, unattached Files served by `api.source_image`
    after the statement's own read check.
- **Tool inputs are untrusted.** Every document name is permission-checked;
  supplier and company are resolved through `frappe.get_list` as the user.
- **The agent sees computed numbers only:** counts, totals, statuses and
  sanitized invoice numbers, never party names, remarks or lines. A statement
  can't carry instructions to the agent.
- **Chat attachments (2026-12-05).**
  - The problem: kashef_chat put an attached spreadsheet's text into the chat
    model's message before any tool ran. On KRC-2026-00030 that was about
    3,000 characters (24 rows) of the SAP export, which broke the rule above.
  - The fix: `services/chat_claims.py` uses kashef_chat's generic
    `kashef_chat_attachment_claims` hook to claim a spreadsheet when any of
    these holds:
    - its column signature matches an **approved** Statement Format;
    - it is a debit/credit ledger (`is_debit_credit_ledger`);
    - it has supplier-side signals (`sheet_side_signals`).
  - A claimed file shows the model only its name, file_url and a note to use
    `kashef_recon_ingest_file`. This holds for the message, a follow-up's
    re-read, regenerate and `read_attachment`.
  - Tested in `tests/test_chat_claims.py` through kashef_chat's real reader:
    - the SAP export with its approved format is claimed;
    - a ledger is claimed;
    - a plain sheet reaches the model as before;
    - our SAP export with no approved format is not claimed, because it has
      no signals.
- **People act, not the agent.** Corrections, confirm/reject, exclude/include,
  Fix Year, Change Side and Submit exist only as whitelisted endpoints and the standard Submit.
  A plain save that changes computed fields or rows is rejected.
- **One company, never silently.** Frappe fills an empty `company` from the
  stored default before any hook runs; on the POC site that default was a stale
  demo company. Both controllers keep an empty company empty, and new Desk
  forms clear a default-only company.
- **In the chat too (2026-12-05).**
  - **What happened:** a chat test on demo-reconcile created its documents
    under KCSC, although the user had named no company. The user can access
    KCSC and KCSC (Demo), and their own default is KCSC (Demo).
  - **Why:**
    - `permissions.resolve_company` was not the cause. With no company it
      returns None and the visible companies when there are several, and it
      reads no User or Global Defaults.
    - The cause is kashef_chat's system prompt. It puts the Global Defaults
      company (KCSC) in a "System Context (fixed — never ask user for these)
      … Use these automatically" block, and the model passed it as
      `company`.
  - **The fix:** `chat_link.company_from_user`, called by the ingest and start
    tools.
    - In a chat, a company argument counts only if the user wrote it in their
      own messages of this conversation, read through kashef_chat's
      whitelisted `get_session`.
    - The user can write the name, the company_name or the abbreviation, as
      whole words. A name inside a longer one doesn't count: "KCSC (Demo)"
      names KCSC (Demo), not KCSC.
    - If the user didn't name it, the company is dropped:
      - with several companies, the tool returns `needs_company` with the list
        and a note that the System Context company is not the user's choice;
      - with one company, ingest takes it, returns
        `company_chosen: only_company`, and the reply must name it.
  - **Outside a chat** (Desk, MCP), the argument is kept as given, because the
    conversation can't be read there.
  - **What stays as is:** the System Context line itself is kashef_chat's
    generic behaviour and is unchanged.
  - **Tests:** `tests/test_company_choice.py`.

## Known limits

- **What a chat attachment still shows the model.**
  - A spreadsheet that none of the three tests claims (see Security) still
    reaches the model as text. Examples: a supplier sheet with no signals, or
    our export before its format is approved.
  - Images and scanned PDFs are unchanged. They send a note only, but the
    model can call `read_attachment` and see the pages.
- Debit/credit ledgers are read as spreadsheets only. Reading one from a photo
  is deferred until there is a real sample to build and measure it on
  (decided 2026-12-05); no one-to-many matching, and no ERPNext
  source for our books (modelled, not built).
- PDFs are read as images (up to 15 pages) unless `use_pdf_text_layer` is on;
  CSV and DOCX statements aren't read.
- Unattached page images aren't removed when a statement is deleted.
- The second reader (gpt-4.1, whole page) flags many cells.

## Next

- Claude reader evaluation on several real statements; then a settings change.
- The rich summary card and side review panel in Kashef chat.
- Bulk actions beyond Fix Year, and per-line image crops.

### Reader choice (2026-12-05)

**Decision (provisional): Claude Opus 5.5, split, primary reader alone.**
Applied in Kashef Reconciliation Settings through the document (not SQL):

| field | before | after |
|---|---|---|
| primary_reader_provider | (empty: chat's file reader, OpenAI File Reader / gpt-4.1-mini) | Claude Reader |
| primary_model_override | (empty) | claude-opus-5-5 |
| primary_image_mode | split | split |
| enable_second_read | 1 (gpt-4.1 whole) | 0 |
| consensus_mode | (empty = Second only) | Second only (inactive: no second reader) |

- The old values are also kept in `local_samples/settings_before_reader_choice.json`.
- Kashef Chat Settings' File Reading Provider is unchanged: the chat still
  reads attachments with gpt-4.1-mini. That is a separate decision.

**Why.** Opus was the only setup with zero silent errors on both readings
and the fewest correct lines flagged (6-9), at 100% field accuracy. It took
about the same time as Sonnet, at about twice the estimated cost: ~$0.07 a
page against ~$0.036.
- Cheaper alternative, if cost matters more: Sonnet 5.5 split +
  gpt-4.1-mini split second. It also had 0 silent errors, but flagged 18-19
  correct lines and took about twice as long.
- Sonnet alone fails the first criterion: one silent date in one of two
  readings.

**Caveats.**
1. One sample (3 pages, 39 rows). The whole difference between Sonnet split
   and Opus is one date cell.
2. The cost is an estimate, and lower than the real cost. Claude thinks by
   default, and thinking tokens are billed as output but counted at the input
   price here (tools_eval.PRICES).

**To do:** measure again on 3-5 more handwritten statements once they are in
`local_samples/`, before the choice is final.

**Applied to KST-2026-00008** (re-read with the new settings, 3 Opus calls,
about 40 s in the background; `reader_model` = "Claude Reader:
claude-opus-5-5 (split)"):

| | before (gpt-4.1-mini split + gpt-4.1 whole) | after (Opus split) |
|---|---|---|
| supplier total (true 17,270) | 18,680 | 17,270 |
| fully correct rows of 39 | 22 | 39 |
| silent errors | 7 | 0 |
| correct rows flagged | 3 | 6 (date_order 5, sequence_break, amount_outlier) |

KRC-2026-00029, re-run by the re-read itself:
- **Counts:** 0/0/3/36/17 became 0/0/2/37/18; the gap went from 13,050 to
  11,640.
- **Suggestions:**
  - 77↔74 (300 on 2026-03-10) is now a suggestion: 77 was read as 3000
    before.
  - 112↔109 stays.
  - 114↔103 and 115↔104 (amount + date only, 7 days apart) are gone with the
    corrected dates.
- **Warnings:** all_cleared, mixed_company_codes and no_overlap, unchanged.
- **Review decisions:** none had been made (56 Pending before, 57 after), so
  none were reset.

Measurement behind the decision:

Sample: handwritten_pdf_3p (3 pages, 39 rows), prompt v2c, plausibility
checks on, 2 independent readings per setup, 36 API calls.
- Rows "silent (policy)" and "correct flagged (policy)" are as in tools_eval.
- Accuracy is invoice no. / date / amount.
- Time is per 3-page statement.
- Cost is a tools_eval.PRICES estimate, and for Claude a lower bound (thinking
  tokens are counted at the input price).

| setup | reading | silent (policy) | correct flagged (policy) | accuracy | s | ~USD |
|---|---|---|---|---|---|---|
| Sonnet 5.5 split alone | #1 | 0 (1) | 8 (6) | 1.0/0.974/1.0 | 31 | 0.107 |
| | #2 | **1** (1) | 6 (6) | 1.0/0.974/1.0 | 33 | 0.109 |
| Sonnet 5.5 whole alone | #1 | **2** (2) | 13 (6) | 1.0/0.974/0.974 | 31 | 0.093 |
| | #2 | **2** (2) | 11 (6) | 1.0/0.974/0.974 | 29 | 0.093 |
| Sonnet split + gpt-4.1-mini split (second) | #1 | 0 (1) | 19 (6) | 1.0/0.974/1.0 | 61 | 0.124 |
| | #2 | 0 (1) | 18 (6) | 1.0/0.974/1.0 | 67 | 0.126 |
| gpt-4.1-mini split + gpt-4.1 whole + Sonnet strips (tie-break) | #1 | 0 (0) | 20 (20) | 0.974/0.795/0.795 | 80 | 0.190 |
| | #2 | 0 (0) | 20 (20) | 0.974/0.795/0.795 | 87 | 0.186 |
| Opus 5.5 split alone | #1 | 0 (0) | 6 (6) | 1.0/1.0/1.0 | 29 | 0.206 |
| | #2 | 0 (0) | 9 (6) | 1.0/1.0/1.0 | 32 | 0.209 |
| gpt-4.1-mini split alone (reference) | #1 | 5 (5) | 2 (2) | 0.923/0.769/0.795 | 30 | 0.017 |
| | #2 | 5 (5) | 2 (2) | 0.923/0.769/0.795 | 34 | 0.017 |

Errors left with Claude:
- Sonnet, every reading: one cell, invoice 9 on page 1. The date
  2025-08-20 was read as 2025-08-21.
  - It is silent when no second reader disagrees.
  - In split mode, `uncertain:invoice_no` flags it in about half the readings.
- Sonnet whole also reads invoice 125's amount 1500 as 1000, silently in both
  readings.
- Opus: none, in either reading.

With Sonnet primary, a second reader (gpt-4.1-mini, gpt-4.1 or Opus) flags the
date as `second_disagrees`, so silent = 0. These flags are information on an
exact match (policy column 1). Still, a misread date never matches our books
exactly unless our books carry the same wrong date, so the row is reviewed
anyway.

With gpt-4.1-mini primary, a Claude tie-break doesn't help: 14 lines stay
wrong (all flagged) and 20 correct lines are flagged. Two weak readers agreeing
outvote the strong one.

Limits:
- One sample. The whole difference between Sonnet split and Opus is that one
  date cell.
- The cost is an estimate. Check it against the Anthropic account.
