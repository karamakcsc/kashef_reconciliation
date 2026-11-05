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

- **Passes.**
  1. Exact normalized invoice number.
  2. One confusable digit or two adjacent digits swapped, with the same amount
     and a date in the window. A suggestion.
  3. Amount + date only, unique both ways, same date tried first. A suggestion.

  For a row whose year failed the check, passes 2–3 compare day and month only.
- **Reasons:** digit_confusion, transposition, amount_separator_shift ("297,50"
  read as "2975,0"), date_day_month_swap, year_only, year_implausible,
  outside_period, duplicate, balance_break, amount_missing.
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
- **People act, not the agent.** Corrections, confirm/reject, Fix Year, Change
  Side and Submit exist only as whitelisted endpoints and the standard Submit.
  A plain save that changes computed fields or rows is rejected.
- **One company, never silently.** Frappe fills an empty `company` from the
  stored default before any hook runs; on the POC site that default was a stale
  demo company. Both controllers keep an empty company empty, and new Desk
  forms clear a default-only company.

## Known limits

- No debit/credit/balance ledgers, no one-to-many matching, and no ERPNext
  source for our books (modelled, not built).
- PDFs are read as images (up to 15 pages); CSV and DOCX statements aren't read.
- Unattached page images aren't removed when a statement is deleted.
- The second reader (gpt-4.1, whole page) flags many cells.

## Next

- Claude reader evaluation on several real statements; then a settings change.
- The rich summary card and side review panel in Kashef chat.
- Bulk actions beyond Fix Year, and per-line image crops.
