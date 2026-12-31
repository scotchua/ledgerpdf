# OCR accuracy gate

One command reads 24 made-up scanned financial pages with the app's own OCR and
fails if any run falls short of the release criterion:

```
cd app && npm run verify:ocr-accuracy
```

`npm run verify` includes it, so it runs in every CI workflow and before every
release. `npm run verify:package` repeats it on the packaged engine.

The release criterion is Acrobat peer performance on signed amounts on these
pages: at least 1,115 of 1,170 exact on every run, plus the checks below. It
makes no general text parity claim. Stricter goals, including character accuracy,
are reported on every run. To fail on them too:

```
cd app && npm run verify:ocr-accuracy -- --strict
```

## What is measured

The app reads scans in two ways, and both are measured through the same JSON
commands the desktop app sends to its engine.

- **Page reading** feeds find and connected agents. Saved searchable copies use
  the same reading code.
- **Scan review** feeds the document review panel.

| Platform | OCR engine | Runs |
| --- | --- | --- |
| macOS | Apple Vision, plus Tesseract when the user has installed it | Page reading with Vision. Scan review with Vision and Tesseract. Scan review with Vision alone, which is what a Mac without Tesseract gets. |
| Windows | Tesseract, included in the app. A source checkout uses an installed copy. | Page reading, scan review |
| Linux | Tesseract, installed by the user | Page reading, scan review |

If the expected engine is missing, fails, or a different one answers, the gate
fails. It never skips.

## The pages

All pages are synthetic. `build_corpus.py` draws them from fixed seeds: trial
balances, financial statements, bank statements, invoices, tax-form style pages
and aging reports. They are then made to look scanned with tilt, blur, noise,
low contrast, shadow, fax-style black and white, specks and JPEG damage, at 150
to 300 dpi with type from 6.5 to 10.5 points. Negatives appear in parentheses, with a leading minus and
with a trailing minus.

- `corpus/scored`: 24 pages, 1,170 amounts, 24,669 characters. Only these decide
  pass or fail.
- `corpus/tuning`, `tuning-2`, `tuning-3` and `tuning-4`: 84 pages, 4,037 amounts.
  Use these to improve the engine. Names, seeds and figures differ from the scored pages.

**Never tune on the scored pages.** If a change needs a page to look at, look at
a tuning page. Once an engine change is based on a scored page, move that set to
tuning, build a replacement at the same difficulty, commit it unread, and add
the old result to the history below. `tuning-2` to `tuning-4` came from this.
The Acrobat count belongs to the current scored pages only. A replacement set
needs a new Acrobat measurement before the release criterion means anything.

`labels.json` holds what is printed on each page and where, plus a hash of each
PDF. `limits.json` holds the hash of each `labels.json`. A changed page or label
stops the gate. The committed files are the corpus. Rebuilding on another
machine may produce different bytes, because fonts and image libraries differ.

## How a page is graded

Every OCR word is matched to the printed cell it sits on, after undoing the
known tilt. The right amount in the wrong row is therefore wrong.

**Character accuracy** is 1 minus the edits needed to turn what was read into
what was printed, divided by the characters printed. Words read where nothing is
printed count as edits. Spaces between words of one cell count.

**Exact amount accuracy** is the share of printed amounts read with the right
value and sign, with no stray characters. Each printed amount gets one result:

| Result | Meaning | Counted as |
| --- | --- | --- |
| Exact | Right digits, right sign, clean | Exact |
| Digits changed | Reads as a different number, or was split into pieces that read as numbers | Wrong |
| Sign flipped | Right digits, lost or added negative | Wrong |
| Garbled | Plainly not a number, such as `570,06ął` | Not exact |
| Missed | Nothing numeric there | Not exact |

**Invented** amounts, read where no such figure is printed, also count as wrong.

Wrong and missed are reported apart because they do different harm. A missed or
garbled figure sends someone back to the page. A wrong one looks finished.

**Wrong with no review flag** is the worst case: a wrong amount the app did not
mark for checking.

## Limits, and why

### Release criterion

Each run must meet every line by itself. Runs are never averaged, and one short
run blocks the release.

| Measure | Limit on each run | Why |
| --- | --- | --- |
| Exact amounts | at least 1,115 of 1,170 | The saved Acrobat 26 Mac OCR of the same 24 pages got 1,115 exact. Whole counts are compared, with no rounding. |
| Amounts and characters graded | exactly 1,170 and 24,669 | A page left out or graded twice is not a result. |
| Correct amounts flagged anyway, page reading | at most 23 (2%) | Flags that appear everywhere get ignored, and flagging everything must not be a way to pass. |

A missing engine, a different engine answering, a changed page or label, or any
other measurement error also fails, in every mode.

### Stricter goals

| Measure | Goal on each run | Why |
| --- | --- | --- |
| Exact amount accuracy | at least 99% | A 50-line page has about one figure to fix by hand at most, usually none. Below that, retyping competes with checking. |
| Wrong amounts, flagged or not | at most 5 | Fewer than 1 in 200. A flag helps only if a person acts on it. |
| Wrong amounts with no review flag | 0 | This is the error that reaches a workpaper unseen. |
| Character accuracy | at least 99% | Names and labels must be good enough to search. |
| Character accuracy, worst page | at least 95% | An average must not hide one unreadable page. |

A missed goal prints `GOAL MISSED` with the run and the count, even when the
release criterion passes. `--strict` applies the release criterion and these
goals, and exits nonzero if either is missed.

**A release pass can include wrong amounts, lost signs and wrong amounts with no
review flag.** The release criterion does not cap them. Every wrong, garbled,
missed and invented amount is printed on every run. Read that list before
releasing.

**A release pass can also include weak text.** Neither overall nor worst-page
character accuracy blocks a release, so searching for names and labels may miss
matches. A page has fewer than 49 amounts on average, and a run may lose 55. One
page could therefore be read badly, or not at all, and still pass if the other
pages read well enough. Check every `GOAL MISSED` line for character accuracy.

### What changed

The values in `limits.json` were committed before any scored page was read and
have not changed. All of them used to block a release. The five goals above no
longer do. The release owner chose Acrobat peer performance on exact signed
amounts as the criterion after the readings below had been seen, so it is not a
blind limit. Do not lower a limit or a goal to get a pass. Improve the engine or
report the gap.

### Limits of the Acrobat comparison

- It covers one saved Acrobat 26 result on a Mac and these 24 synthetic pages. It
  says nothing about other products, other Acrobat versions or settings, or real
  client scans.
- It compares exact amounts only. Acrobat's wrong amounts, lost signs and
  character accuracy are not recorded here. A pass does not show that text is
  read or searched as well as in Acrobat.
- The saved Acrobat output is not in this repository. The gate uses the count
  1,115 as given and cannot check it.

## Measured results

These are past readings, not a release decision. Only a fresh run of the command
decides a release. "Original limits" means the release floors and the stricter
goals together, which is what `--strict` applies now.

**The original limits were met on macOS. They were not met with Tesseract alone**,
which is what Windows and Linux use. Current scored pages, first reading by this
engine, on an Apple M4 Max with macOS 27.3 and Tesseract 5.5.3:

| Run | Exact amounts | Wrong | Wrong, no flag | Characters | Worst page | Needless flags | Original limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Page reading, Vision | 99.40% | 1 | 0 | 99.64% | 97.60% | 6 | Passes |
| Scan review, Vision and Tesseract | 99.74% | 4 | 0 | 99.62% | 97.56% | 660 | Passes |
| Scan review, Vision alone | 99.40% | 2 | 0 | 99.59% | 97.56% | 755 | Passes |
| Page reading, Tesseract alone | 99.40% | **7** | **2** | 99.68% | 97.70% | 15 | Fails |
| Scan review, Tesseract alone | 99.15% | **10** | 0 | 99.68% | 98.02% | 796 | Fails |

The Tesseract runs were forced on a Mac to stand in for Windows and Linux. The
Windows workflow measures the Tesseract that ships in the Windows app on every
packaged build.

What is left: on the faxed, speckled trial balance Tesseract reads a 1 that lost
part of its stem as a 2, and every pass agrees (`193.79` as `293.79`). Printed
form and column cannot show that. The same fault left 2 unflagged errors in the
4,037 tuning amounts.

### History of scored readings

Passed and failed here mean the original limits.

| Reading | Engine | Outcome |
| --- | --- | --- |
| 1, now `tuning-2` | Repeated readings, ruled lines erased | Failed. Vision page reading 98.37%, 2 unflagged wrong. |
| 2, now `tuning-3` | Plus softening, speck removal, punctuation repair | Every macOS run passed. Tesseract alone failed: 2 unflagged wrong, 28 needless flags, junk text on one page. |
| 3, now `tuning-4` | Plus a fix for stray quote marks in Tesseract output | Failed. Vision page reading left 2 unflagged wrong. Tesseract alone left 7 and 8 wrong, 3 of them unflagged, and 31 needless flags. |
| 4, current | Plus checks of printed form, column and doubtful dollar signs | Table above. |

On the pages of reading 3, the engine before this work read 84.60% of amounts
with 5 unflagged wrong (page reading, Vision), 84.85% with 17 (page reading,
Tesseract) and 96.04% with 1 (scan review, both engines).

A pass is one sample of 24 pages, not proof of zero errors.

The three macOS runs take 75 to 100 seconds in total on the machine above.

If macOS cannot start Vision for a page, the app falls back to Tesseract and the
gate stops with "no measurement". That happened once. Run it again.

Scan review has no limit on needless flags. Its older consensus rules flag more
than half of the correct amounts. The count is printed on every run. Because of
it, "no unflagged wrong amounts" says little about scan review, and the goal for
all wrong amounts is the one that matters there. That goal is reported but does
not block a release.

## Tools

```
python tools/ocr-accuracy/measure.py --split tuning --report-only
python tools/ocr-accuracy/measure.py --engine path/to/workpaper-engine
python tools/ocr-accuracy/measure.py --strict --engine path/to/workpaper-engine
python tools/ocr-accuracy/build_corpus.py tuning
```

`--report-only` applies no limits and `--run` measures only the runs you name.
Neither gives a release result, and the release commands use neither.

`engine/tests/test_ocr_accuracy_gate.py` proves the original limits and the
measurement checks can fail. `engine/tests/test_ocr_release_gate.py` proves the
same for the release criterion and `--strict`, on made-up totals.
