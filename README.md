# Kashef Reconciliation

Supplier statement reconciliation for Frappe/ERPNext, inside Kashef. You
upload the supplier's statement of account (كشف حساب), often a handwritten
photo or a scanned PDF, and your own books for the same supplier (an SAP
FBL1N vendor line-item export in this version). Kashef reads both, stores
every line, matches them deterministically, and stores the result line by
line with a summary.

It builds on [kashef_chat](https://github.com/karamakcsc/kashef_chat) (file
reader, LLM providers, chat), Frappe Assistant Core (chat tools), and
ERPNext (Supplier, Company). The decisions behind the design, with their
evidence, are in [DESIGN_NOTES.md](DESIGN_NOTES.md).

## Two ways in, one set of documents

- **Desk:** `/app/kashef-reconciliation`
  1. Create a reconciliation, choose the company, attach both files, and click
     **Read Files**.
  2. Photos and PDFs are read in the background, with progress shown on the
     form. Matching runs when both sides are ready.
  3. Review the rows, then Submit.

  A **Kashef Statement** can also be created and read on its own.
- **Kashef chat (and the mobile app over MCP):** four tools.
  - `kashef_recon_ingest_file`
  - `kashef_recon_find_open`
  - `kashef_recon_start`
  - `kashef_recon_get_summary`

  A photo is read in the background after the chat turn ends. When it
  finishes, the summary and the document card are posted to the same chat
  automatically, in the chat's language.

  The agent never sees statement lines or file text, and it can't correct,
  confirm or complete anything. In the Desk chat, the summary tables and the
  document card are inserted verbatim (kashef_chat display blocks), and the
  card opens the Desk form.

Both entry points call the same services, so either can continue what the
other started:
- the same file on the same side and company reuses its statement;
- `find_open` finds reconciliations started in Desk;
- the summary reflects review done in Desk.

## Install (per site)

```bash
# 1. Fetch the required apps into the bench first (skip any already there;
#    erpnext must be on the same major version as frappe)
bench get-app https://github.com/buildswithpaul/Frappe_Assistant_Core --branch main
bench get-app https://github.com/karamakcsc/kashef_chat.git --branch master
# 2. Fetch this app (private repo: needs GitHub access on the server)
bench get-app https://github.com/karamakcsc/kashef_reconciliation.git --branch master
# 3. Install on the site: frappe_assistant_core, kashef_chat and erpnext are
#    installed first automatically if the site doesn't have them yet
bench --site <site> install-app kashef_reconciliation
bench --site <site> migrate                       # loads the SAP FBL1N format fixture, workspace, sidebar and icon
bench restart                                     # no JS bundle to build: form scripts are served as they are
```

After `migrate` the app shows in the **Apps** menu (sidebar header) and on the
apps screen, opening `/desk/reconciliation`. That entry comes from
`add_to_apps_screen` in `hooks.py`; frappe 16 lists only apps that declare it.

Required apps: `frappe_assistant_core`, `kashef_chat`, `erpnext`. This app has
no Python packages of its own; `kashef_chat`'s are installed by its own
`bench get-app`. `required_apps` installs the required apps on the site but
never downloads them: if one isn't in the bench, `install-app` stops with
`App <name> not in apps.txt`.

### Chat tools

1. **Enable the plugin:** in **FAC Plugin Configuration**, enable `custom_tools`.
   Frappe Assistant Core loads hook-registered tools only while that plugin is on.
2. **Restrict the tools:** in **FAC Tool Configuration**, for each of the four
   `kashef_recon_*` tools, set **Role Access Mode = Restrict to Listed Roles**
   and add *Accounts User* and *Accounts Manager* under **Role Access**. The
   tools check document permissions themselves too, but there's no reason to
   offer them to anyone else.

### Settings: Kashef Reconciliation Settings

- **Readers.** Each reader is a Providers row in Kashef Chat Settings, plus an
  optional model override (same credentials), plus an image mode.
  - **Primary:** empty = Kashef Chat's File Reading Provider; mode `split`
    (top/bottom halves with overlap).
  - **Second:** the same row with model override `gpt-4.1`, mode `whole`. It
    only highlights cells in rows that need review.
  - **Image modes:** `whole`, `split`, `strips` (N horizontal strips).
  - Switching to another model (e.g. a Claude reader) is a settings change
    only.
- **Consensus mode.**
  - `Second only` (the default) works as before.
  - `Tie-break` adds a **third reader** (provider, model override, image mode,
    default `strips`) that reads every page. Per field, the value two readers
    agree on is used. A line where they don't all agree is flagged "readers
    disagree" and goes to review, unless it matches our books exactly.
  - `Off`: no second reading.
- **Image preprocessing** (off by default; it made amounts worse on the first
  real sample): contrast, deskew, crop to the written area, and strip cuts
  at blank rows.
- **Read PDF text layer** (off by default): a PDF page with real text is read
  from its text, without an image.
- **Plausibility checks** run on every photo or PDF reading and have no
  setting. They flag:
  - an amount far from the statement's usual amounts;
  - an invoice number out of sequence, or read twice;
  - a date out of order;
  - a year unlike its neighbours';
  - a date after the statement's own date;
  - invoice no. and amount swapped.

  A flagged line goes to review. The exception is a line that matches our
  books exactly on invoice no., date and amount: there the flag is shown to
  the reviewer as information only. "Invoice no. read twice" is the one flag
  that still sends such a line to review. A correction of the field clears its
  flags.
- **Matching:** amount tolerance (default 0.005), date tolerance (0 days),
  suggestion window (45 days), amount-only window (7 days: the most a pairing
  on amount and date alone may bridge when the two invoice numbers differ and
  are unrelated), plausible age of a date (730 days), limit to our books'
  period, confusable digit pairs, find-open window (30 days). The misread hints
  (a digit or two swapped in a date or amount, a moved decimal point) are shown
  only when the supplier statement is a photo or PDF.

### Statement formats

Spreadsheets are read deterministically through a **Kashef Statement Format**
matched by header signature. The app ships **SAP FBL1N** (vendor line items):
- `Reference EIN0*(\d+)` is the invoice number;
- `Document Date` is the date;
- `Amount in local currency` is the amount, negated, because SAP stores vendor
  invoices as negative;
- a row without Reference and Document Number is the total row, used as a
  check.

For an unknown layout, the model proposes a column map from the headers and 5
sample rows. An Accounts Manager approves it and chooses which side files with
that layout are on. A spreadsheet with an unknown layout and no supplier signal
gets **no side**, and nothing is read until a person chooses one.

## Review policy

- **Line crops.** Each line read from a photo or PDF shows an approximate crop
  of its page (the line and three rows around it) in its form, so the
  reviewer sees the handwriting next to the values.
- **A file is never refused for its side or content.** A side that looks
  wrong, our books all cleared, a written total that doesn't match, or lines
  with doubts are warnings, in Desk and in the chat.

- **Warnings about our books** come first, in Desk and in the chat, in the
  user's language:
  - every line in our books is cleared (the export has paid items, not open
    ones);
  - several company codes;
  - the two files cover the same period and invoice-number range, yet almost
    no line pairs on the invoice number (fewer than 10% of the smaller side;
    amount + date suggestions don't count): they hold different invoices;
  - our books and the supplier statement cover periods that don't overlap.

  With either of the last two, the gap is "not explainable from these files"
  and never final.

  Warnings change nothing in the matching.

- **Automatic acceptance.** Only a supplier row that matches our books on
  invoice no + date + amount, and fails no check, is accepted automatically.
  Every other row is **Pending**.
- **Grid.** Read-only. Reasons are shown in words, in the user's language.
  Click a row to see why it needs attention, what the second reader read (when
  it plausibly read the same line), and any earlier decision. Then act on it:
  - **Correct:** the normalized value changes; the value read from the file is
    kept. "Use second reading" fills in the second reader's invoice no. and
    amount.
  - **Confirm:** a dialog states exactly what is accepted (each side's values,
    the differences, or "stays in the gap as an open item"). An optional
    comment can be added. That statement stays on the row, with who and when.
  - **Reject Pair:** a wrong pairing.
  - **Exclude:** leave a line out of this reconciliation, for example an
    opening balance or another period. It's on either side, a reason is
    required, and it's out of both totals and the gap. **Include Again**
    undoes it.
  - **View Source Page.**
- **Run Reconciliation** always reports its outcome: updated, nothing changed,
  or the statements aren't ready.
- **Fix Year** corrects, as recorded corrections, rows where a year like ٢٠٢٦
  was read as 2023.
- **Gap and Submit.** While any row is pending, the gap is shown as **before
  review**, and Submit is hidden and refused by the server, in the form and in
  kashef_chat's Document Viewer alike.
- **Independent check.** Only a written total or a running balance on the
  document counts. "Unexplained = 0" is an identity, not a check.
- **One company.** A statement and its reconciliation must belong to the same
  company. The company is never filled in silently.

## Accuracy so far (Phase 0, one handwritten Arabic page, 22 rows)

| Reader | Image | Invoice no. | Date | Amount | Rows fully right |
|---|---|---|---|---|---|
| gpt-4.1-mini | split | 100% | 86% | 86% | 18 / 22 |
| gpt-4.1-mini | whole | 95% | 5% | 91% | 1 / 22 |
| gpt-4.1 | split | 82% | 0% | 61% | 0 / 22 |
| gpt-4.1 | whole | 59% | 5% | 45% | 0 / 22 |

- **No silent errors.** Across the 12 readings, no misread row was ever
  accepted automatically. That's a unit test.
- **No model flagged its own errors:** 0 `uncertain` flags. The flag is stored,
  never used.
- **Year misreads** are the main failure (٢٠٢٦ read as 2023), and they vary
  between two readings of the same photo.
- **Recommendation:** evaluate a Claude reader (a settings change) on several
  more real statements before relying on handwritten amounts. Printed and
  digital documents aren't affected.

## What ships as data

Everything a new site needs comes from files in this app, through
`install-app` / `migrate`:

| Data | Where |
|---|---|
| Statement format **SAP FBL1N** (approved) | fixture, `fixtures/kashef_statement_format.json` (`fixtures` in `hooks.py`) |
| Report **Statement Reconciliation Summary** | `kashef_reconciliation/report/` (standard report) |
| Workspace, sidebar, desktop icon, Apps-menu entry | see "Desk navigation" below |

Formats with status **Proposed** (`Proposed <hash>`) are site data. They
are created when an unknown spreadsheet is read, and an Accounts Manager
approves or rejects them on that site, so they are deliberately not
fixtures. The same goes for **Kashef Reconciliation Settings** (reader
models, matching rules): its defaults live in the doctype, and a site's own
values stay on that site.

The bench was checked on 2026-12-04. The apps' doctypes have no Custom Field,
Property Setter, Client Script, Server Script, Print Format, Notification or
Workflow that exists only in a site database.

## Permissions

| Role | Kashef Reconciliation | Kashef Statement | Statement Format | Settings |
|---|---|---|---|---|
| Accounts User | create, write, submit (**own only**) | create, write (**own only**) | read | none |
| Accounts Manager | everything incl. cancel/amend | create, write, delete | create, write, approve | read, write |
| System Manager | everything | everything | everything | everything |

"Own only" is `if_owner` on the doctype's permission row. A change made on a
site through **Role Permissions Manager** is stored as `Custom DocPerm`. It
overrides these rows on that site, and `migrate` leaves it in place.
**Reset to defaults** in Role Permissions Manager returns that doctype to
the app's rows.

## Desk navigation (shipped as files)

The app ships its own desk entry points, so a new site gets them from
`migrate`, without any manual setup:

| Record | File | Read by |
|---|---|---|
| Apps-menu entry | `add_to_apps_screen` in `hooks.py`, logo `public/icons/reconciliation.svg` | every frappe 16 |
| Workspace `Reconciliation` | `kashef_reconciliation/workspace/reconciliation/` | every frappe 16 |
| Desktop Icon `Reconciliation` | `desktop_icon/reconciliation.json` | every frappe 16 |
| Sidebar `Reconciliation` (`Sidebar` doctype) | `kashef_reconciliation/sidebar/reconciliation/` | frappe 16.6x and later |
| Sidebar `Reconciliation` (old `Workspace Sidebar`) | `workspace_sidebar/reconciliation.json` | frappe 16 before the `Sidebar` doctype |

Both sidebar files are kept on purpose. From around frappe 16.6x the sidebar
is a `Sidebar` record exported per module, and the old app-level
`workspace_sidebar/` folder is no longer imported. A `Sidebar` row marked
**standard** with no file in its app counts as an orphan, so `bench migrate`
deletes it, and the module falls back to a sidebar frappe generates on the
fly (different items, different order). Earlier frappe 16 releases have no
`Sidebar` doctype, so they skip that folder and still read
`workspace_sidebar/`.

The workspace file carries `"standard": 1`, as erpnext's do. Without it a
fresh site imports the workspace as its own page, not as app content.

To change any of these, edit them on a developer-mode site. frappe then
writes them back into these files. On a production site, an edit to a
standard workspace or sidebar is saved as that site's own customisation and
never reaches the files.

## Known limits

- Debit/credit/balance ledgers (مدين / دائن / رصيد) are read from spreadsheets
  (amount = debit − credit, copies skipped, sections checked), not from
  photos. Reading them from a photo waits for a real sample to build and
  measure it on.
- No one-to-many matching (one payment against a clearing group of invoices).
- "Our books from ERPNext" is modelled (`our_source = ERPNext`) but not built.
- PDFs are read as images (up to 15 pages) unless "Read PDF text layer" is on.
  CSV and DOCX statements aren't read.

## Tests

```bash
cd apps/kashef_reconciliation
../../env/bin/python -m unittest kashef_reconciliation.tests.test_normalize_match -v   # no site needed
../../env/bin/python -m unittest kashef_reconciliation.tests.test_eval -v              # no site needed
bench --site <site> execute kashef_reconciliation.tests.integration_checks.run       # rolled back
```

The fixtures are **anonymized**. Only invoice numbers, dates and amounts of a
real handwritten statement are kept; the SAP sample's identifiers and the
letterhead are made up. Real samples go in `local_samples/` at the repo root.
That folder is git-ignored, so keep its permissions at 700 and never commit
it. Use the same file names as `tests/fixtures/` and run the pure tests against
them:

```bash
cd apps/kashef_reconciliation
KASHEF_RECON_FIXTURES=local_samples ../../env/bin/python -m unittest kashef_reconciliation.tests.test_normalize_match
```

## Reading evaluation

`kashef_reconciliation/tools_eval.py` measures a reader setup against a
statement whose true lines are known. Each sample is a folder in
`local_samples/<sample>/` holding `statement.<ext>` and `ground_truth.json`
(rows of page, invoice_no, date, amount and annotation, plus `expected_total`
and `written_totals`). The ground truth is only for measuring: nothing in
`services/` reads it.

```python
# bench --site <site> console
from kashef_reconciliation import tools_eval
tools_eval.score_statement("KST-...", "<sample>")   # the stored reading, no API call
tools_eval.run("<sample>")                          # current settings, fresh API calls (pages x readers)
tools_eval.run("<sample>", setups=[{"label": "x", "primary": {"provider": "<row>", "model": "...", "mode": "split"},
                                    "second": None}])
```

The **silent error** count matters most. A silent error is a wrong or invented
line with no flag of any kind, so a reviewer would trust it. A flag here means
an uncertain cell, a check flag, a struck line, or the second reader
disagreeing. Next to it the tool reports:

- wrong lines, and how many of them were flagged
- missing and extra lines
- fully correct lines, and how many of them were flagged anyway (review load)
- accuracy per field
- the sum of the amounts read, against the expected total
- time, tokens and an approximate cost

Providers return only a token total, so the cost estimates the output share
from the JSON returned. Results are saved under `local_samples/<sample>/results/`.
`tests/test_eval.py` checks the scorer on an anonymized reading in
`tests/fixtures/handwritten_3p/`.

## License

MIT
# kashef_reconciliation
