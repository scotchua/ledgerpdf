# app — Electron shell

Electron + React + TypeScript front end. **PDF.js renders; it never writes.**
Every byte written to disk goes through the Python engine (`../engine`) over a
JSON sidecar. See `../DATA-FLOW.md` for the security and process boundaries.

## Run it

```bash
npm ci
npm run dev        # copies pdfjs assets, then launches
```

The engine venv must exist (`../engine/.venv`) — created by the Phase 0 spike:
`engine/.venv/bin/python spike/run_spike.py` (`engine\.venv\Scripts\python` on
Windows). Packaging also needs the hashed build lock in
`../engine/requirements-build.lock`.

**Do not disable install scripts.** Electron 43 ships
no `postinstall` of its own — the binary download moved to an explicit
`install-electron` bin — so `package.json` calls it as our own `postinstall`.
Without it `node_modules/electron` installs with no `dist/`, and everything that
touches Electron fails with `Error: Electron uninstall`, naming nothing useful.
A `node_modules` predating the 43.x bump keeps working and hides this, which is
exactly how it went unnoticed until a clean Windows checkout hit it.

## Verify it

```bash
npm run verify     # typecheck + model verification + GUI smoke test
```

| Script | What it proves |
|---|---|
| `typecheck` | main/preload and renderer both typecheck |
| `verify:persistence` | 17 checks proving atomic session replacement, private POSIX permissions, recovery, serialized user preferences, clamped per-mark sizes, temporary-file cleanup, and shell-independent installed MCP registration |
| `verify:model` | 302 checks on the pure session model, ending in **real engine exports + re-probes** (including source-integrity, owner-only working copies, atomic-output failure paths, reorder, rotation, bookmarks, links across reopen, marks, date stamps, custom stamps, flattening, and review/preflight decisions) |
| `verify:text` | 68 checks that extracted/OCR text lands where the text actually is — against fixture coordinates and rendered pixels, including hostile page geometry |
| `verify:live` | 20 checks that an agent and the running app share ONE binder, plus document identity, socket permissions, authentication, approved roots, refusing direct live `binder_save` writes (current path, omitted path, and Save As), follow behavior, and forged-push containment |
| `verify:closed-window` | 4 macOS checks that mount-gap requests queue until ready, dirty-close calls name the open dialog, closing the binder ends live access, and no blank replacement window inherits it (other platforms quit when their last window closes) |
| `verify:mcp` | more than 100 checks driving the **MCP server** as a real client through a whole binder build, its filesystem guardrails, and its page-text privacy disclosure |
| `smoke` | drives the **actual Electron app** headlessly: imports two PDFs, a receipt photo and a two-sheet workbook → renders → places marks incl. a custom stamp → exports through IPC + engine → asserts page count, nested/retargeted bookmarks, mark coordinates in pdfium, `qpdf --check`, and snapshots the window to a PNG |
| `verify:package` | reads every Electron fuse from the packaged binary, launches the packaged main process, pings its frozen engine, checks required PDF.js assets in ASAR, confirms the renderer loaded from `ledgerpdf://app`, renders a synthetic PDF, and captures the native window — **asserting the binder that loaded is the expected 3 pages from 1 source, and that a real export completed through the frozen sidecar**, because a failed import or export still paints a window, still screenshots, and still exits 0 |

For a local ad-hoc macOS package, run
`engine/.venv/bin/python spike/check_background_verification.py --packaged`
from the repository root to run the packaged UI and agent verification in the
background. The helper inspects the built app, verifies its signature, then
creates a private background-only copy with a separate bundle identifier.
It checks the copy's contents, monitors macOS focus and window events during
the tests, and compares both bundles again afterward. Add `--prepare-only`
to check the copy without launching it. This uses the macOS test environment
with PyObjC installed.

All suites use synthetic fixtures only — **never client documents**.

## Package it

The desktop package includes a platform-native, one-folder PyInstaller engine;
the destination machine needs neither Python nor this repository. Build on each
target OS because native Python dependencies are deliberately not cross-compiled.

```bash
# Once per build environment (Windows: ..\engine\.venv\Scripts\python):
../engine/.venv/bin/python -m pip install \
  --require-hashes -r ../engine/requirements.lock
../engine/.venv/bin/python -m pip install \
  --require-hashes -r ../engine/requirements-build.lock

# Local macOS/Windows directory build — for verification only, not distribution:
npm run package:dir
npm run verify:package
```

`package:dir` is explicitly ad-hoc/unsigned. `npm run dist` refuses to produce a
distributable unless `WPT_SIGNED_RELEASE=true`; electron-builder then requires a
valid platform identity and `forceCodeSigning` prevents an unsigned artifact.

For macOS, use a Developer ID Application certificate plus ONE of these three
credential sets, all checked before the build starts rather than at the notarize
step at the end of it:

```text
APPLE_KEYCHAIN_PROFILE                                   # preferred — see below
APPLE_ID  APPLE_APP_SPECIFIC_PASSWORD  APPLE_TEAM_ID     # an app-specific password
APPLE_API_KEY  APPLE_API_KEY_ID  APPLE_API_ISSUER        # App Store Connect key
```

**Prefer the keychain profile.** Store the credential once:

```bash
xcrun notarytool store-credentials ledgerpdf-notary \
  --apple-id you@example.com --team-id YOURTEAMID
```

It prompts for the app-specific password without echoing it, and the secret then
lives in the login keychain. The build needs only
`APPLE_KEYCHAIN_PROFILE=ledgerpdf-notary`. The other two sets put a live
credential in the environment, where it is inherited by every child process of
the build and recorded by any shell history that captured the command — for a
credential that can submit software to Apple under your name, that is a
meaningful difference.

The app-specific password itself is generated at appleid.apple.com under
Sign-In and Security, named per app. LedgerPDF needed none until now because no
notarized release had been cut: `package:dir` passes `-c.mac.notarize=false`, so
`notarytool` had never run. An App Store Connect key is the better choice for
CI — revocable on its own, and not tied to one person's Apple ID.

The release config enables hardened runtime, notarization, and the Electron JIT
entitlements; verify the result with `codesign`, `spctl`, and `xcrun stapler
validate` before distribution.

For Windows, create the release on Windows x64. The config uses Azure Trusted
Signing when these product-specific values are set:

```text
WPT_AZURE_PUBLISHER_NAME
WPT_AZURE_ENDPOINT
WPT_AZURE_CERTIFICATE_PROFILE
WPT_AZURE_SIGNING_ACCOUNT
```

Azure authentication itself uses its standard `AZURE_TENANT_ID`,
`AZURE_CLIENT_ID`, and `AZURE_CLIENT_SECRET` environment variables. No signing
secret or certificate is stored in the repository.

The bundle identifier is currently `co.ledgerlabs.ledgerpdf` and the
visible product name is still the working name “LedgerPDF.” Decide the
real product name before issuing certificates or giving a build to a design
partner; changing identity later disrupts OS trust and update continuity.

## Layout

```
src/main/       main process — ALL filesystem + subprocess access
src/mcp/        local MCP server — agents drive the same model + engine
src/preload/    the entire renderer API surface (contextBridge)
src/renderer/
  src/session.ts    the binder model: stable page ids, bookmarks, export spec (pure)
  src/pdf.ts        PDF.js rendering, image-page painting, render cancellation
  src/App.tsx       state, undo/redo, keyboard
  src/components/   ThumbnailRail · PageView · BookmarkPanel · MarkLayer · MarkInspector
                    TapeLayer · ShapeLayer · ShapeInspector
scripts/        asset copy, model verification, smoke test
```

## Security posture

This app holds client tax documents, so the boundaries are deliberate:

- `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`
- The renderer can only read/probe paths the **user explicitly chose this
  session** (`allowedInputs`) and only write to a path from a **save dialog**
  (`allowedOutputs`). There is no generic "read any file" IPC.
- Every privileged IPC call is accepted only from the registered main frame of
  the app window. Navigation, webviews, popups, and browser permissions are
  denied. Drag/drop paths are extracted from genuine OS `File` objects inside
  preload; the renderer cannot authorize an arbitrary path string.
- The packaged renderer is served from the restricted `ledgerpdf://app` origin,
  not Electron's privileged `file://` scheme. Its handler resolves only bundled
  assets beneath `out/renderer`; CSP permits no remote origin at all.
  `wasm-unsafe-eval` is present only for PDF.js's JBIG2/JPEG2000 decoders.
- Packaged binaries carry an explicit, complete Electron fuse policy: Node
  options and inspector flags are disabled, app code must come from the
  integrity-checked ASAR, and `file://` receives no extra privileges. Run-as-Node
  remains enabled only because the installed MCP server uses the app binary as
  its bundled Node runtime.
- No telemetry. Nothing leaves the machine.
- Source files are opened read-only; a binder is always written to a new file.
  Images are converted in memory at export — the original is never rewritten.
- Every imported source is SHA-256 fingerprinted. Reopen verifies the same
  bytes (and offers a relink dialog when a file moved, or **Locate original** in
  an open binder, which adopts a file only on an exact SHA-256, size, kind and
  page-count match and changes nothing otherwise); export checks again
  before and after materialization, so old marks can never silently land on a
  replacement document at the same path.
- The Python PDF sidecar receives a minimal environment (no inherited API keys),
  is limited to five minutes and 16 MB of protocol output per command, and is
  killed if either bound is exceeded.
- Packaged builds run that engine as a frozen, platform-native executable from
  the app's sealed resources; they never discover or invoke a workstation's
  ambient Python installation.

## Memos as pages (Markdown and Word)

Most of what an agent produces for an engagement is prose — a memo, a summary
of positions taken, a list of what was reconciled. `.md`, `.markdown` and
`.docx` import like any other source.

**They are typeset, not dumped.** Dropping the raw file in would put
`## Heading` and `**bold**` on the page as literal characters, and a workpaper
that looks like source code is not support for anything. Headings read as
headings, lists as lists, tables as tables, with real word wrap.

- **reportlab, not our own text drawing.** Prose needs real font metrics to
  wrap; the sheet renderer dodges that with monospace, which is right for a
  column of figures and wrong for a paragraph. Standard-14 faces, so nothing is
  embedded.
- **Times-Roman body, 1-inch margins** — the firm's own document standard, so a
  rendered memo sits beside a Word deliverable without looking foreign.
- **No header or footer.** The binder numbers its own pages and the bookmark
  names the document; repeating either would fight it.
- The file name is a fallback title only — a memo that opens with its own `#`
  heading does not get the file name stamped above it.

Because the text is really drawn, extraction reads it exactly, so **a figure
quoted in a memo is addressable and tickable like any other**. Every block type
carries a check: the failure mode is silent — an unhandled construct does not
error, it vanishes from the page — and a workpaper quietly missing a paragraph
is worse than one that fails to import.

## Spreadsheets as pages

Excel is the format most workpapers actually arrive in — trial balances, lead
sheets, depreciation schedules. `.xlsx`, `.xlsm` and `.csv` import like any
other source: the session keeps pointing at the untouched workbook and the
pages are built in memory at export, exactly as images are.

- **We lay the grid out ourselves** rather than shelling out to LibreOffice or
  Excel. A 500 MB office suite cannot be bundled, and requiring an install
  repeats the problem OCR has. The honest cost: this renders the **data**, not
  Excel's print layout — no merged-cell art, conditional formatting or charts.
  For a trial balance that is fine and arguably more legible; print a formatted
  client-facing schedule to PDF first.
- **Courier, not Helvetica.** Standard-14 so nothing is embedded, and every
  glyph is exactly 0.6 em — column fitting becomes exact arithmetic instead of
  a font-metrics table, and figures line up the way an accountant reads them.
- **Uncalculated formulas are shown, not hidden.** `data_only` gives the value
  Excel last *calculated*; a workbook written by a tool that never calculated
  has none, and a blank where a number belongs is the worst outcome in a
  workpaper. Those cells render as their formula and the import warns.
- **One sheet is one page whenever it can still be read.** The largest type
  that fits everything on a single page is found first, and the page SHAPE is
  chosen per sheet — a tall narrow transaction register fits portrait, a short
  wide trial balance landscape. Fixing the orientation is what turned an 86-row
  register into a full page plus a **13-row orphan**.
- Only when one page would need type below ~4.5pt does it paginate, because two
  readable pages beat one nobody can read. Columns too wide even then split onto
  continuation pages rather than being truncated: a binder that silently drops a
  column is worse than one that runs on.

Because the cells are really drawn into the page, the ordinary text extraction
reads them **exactly** — no OCR anywhere in the path — so a figure off a trial
balance is addressable and tickable like any other.

**But an agent should read `binder_read_cells`, not the page.** The rendered
page is for a human, and flattening a row loses the blanks: a trial balance row
becomes `1001 Cash 7,412.68 5,310.40 4,982.15 7,740.93`, where nothing says
which figure is a beginning balance and which is an ending one. On a trial
balance that IS the meaning. `binder_read_cells` hands over the parsed grid —
header row, column names, every cell including the empty ones — because "this
column is blank for this account" is a fact a reconciliation depends on.

Two related rules in the renderer:

- **Number formatting follows the workbook**, not a guess. Account 1001 was
  being drawn as `1,001`; an agent searching for account 1001 would never find
  it. Grouping now happens only when the cell's own format asks for it.
- **Numeric columns right-align.** Accountants read a column of figures down
  its right edge; left-aligned money is why a rendered trial balance looked
  scattered.

The renderer draws with PDF.js, so `fs:readSource` hands it the pages a sheet
*becomes* rather than the workbook's own bytes — a ZIP got "Invalid PDF
structure" on every page while import, text and export all worked, and only the
thing a person looks at was broken. The window therefore shows exactly the pages
the export writes, which cannot drift from the binder. The GUI smoke now carries
a workbook for this reason.

## Reading scanned pages (OCR)

A large share of real workpaper source material is scanned or photographed, and
those pages carry no text layer — so the tie-out layer was blind on exactly the
documents a preparer most wants help with.

`binder_read_page` and `binder_find` take `ocr: true`. Two rules are treated as
non-negotiable:

- **OCR is a guess; a workpaper is evidence.** A misread digit that reaches a
  tie-out is worse than no reading, because it is wrong *confidently*. So every
  OCR word carries its confidence, hits are labelled `OCR 96.5%`, page reads
  end with "a machine reading of a picture, not the document's own text", and
  nothing is ever presented as the document's own text layer. Words below 40%
  confidence are dropped rather than shown as figures.
- **A page that HAS text is never OCR'd by ordinary read/search.** Its text
  layer can still include invisible or covered words, so extracted text alone
  does not establish what was printed. OCR is a machine guess, not a guarantee
  that a scanned figure was read correctly.

Coordinates come back in the same normalized display space as everything else,
so a figure read off a scan can be ticked where it sits.

**Backends, in preference order** (the one used is reported with every reading,
so a reviewer knows which engine read a figure):

| Backend | Notes |
|---|---|
| `macos-vision` | On-device Apple Vision. **Nothing to bundle, sign or notarize.** On the same fixture: every figure at confidence 1.000 in 0.49s, against tesseract's 92.9% average in ~2–3s. |
| `tesseract` | The portable fallback (Apache-2.0 — well clear of the MuPDF/AGPL line the licence guard protects), included in the Windows app, otherwise found on `PATH` or via `WPT_TESSERACT`. Shelled out to, so the engine gains no Python dependency. |
| none | Pages report `source: "none"` and say why — the same honest answer as before, not a failure. |

`WPT_OCR_ENGINE` pins one, which is how the cross-engine checks run both.

Two things about Vision that are not obvious, and are the reasons its port is
not a five-line wrapper: it is **line-oriented**, so per-word boxes come from
`boundingBoxForRange`; and its coordinates are **bottom-left origin, y up** —
the opposite of every other coordinate in this engine. Getting that backwards
puts a tick at the mirror image of the figure it read, near enough to look
plausible and be wrong. Two independent engines are asserted to place the same
figure within 0.02, which is what catches it — the same reason the viewer
conformance runs pdfium *and* poppler.

> **`Windows.Media.Ocr` is not used.** It is Windows' equivalent of Vision and is
> also on-device, but it reports **no per-word confidence**, so it cannot
> honour the confidence rule the way these two do. That difference has to be
> surfaced rather than papered over — decide it deliberately.

**The Windows app brings its own Tesseract**, so nobody has to install one.
`scripts/build-tesseract.mjs` compiles it from pinned, hash-checked sources with
only zlib, libpng and Leptonica, and no network code. `build:engine` puts it
beside the packaged engine, which uses that copy and no other: `WPT_TESSERACT`
and a copy found on the computer are ignored there. If it is damaged, the app
says to reinstall LedgerPDF. English and page orientation data are included. macOS needs nothing shipped, and Linux still uses an installed copy.

## Tie-out

The split is deliberate: **the agent decides what should tie to what; the tool
does the arithmetic and leaves the evidence.** A model doing money arithmetic is
exactly where it should not be trusted, and a verdict in a chat log is not
support for anything.

- **`binder_tie`** checks a figure on one page against a figure on another. When
  they agree it ticks both and cross-references each to the other's page; when
  they do not, it notes both with the difference and flags both as open items.
- **`binder_foot`** adds a column and checks it against the stated total. **The
  tape it leaves IS the evidence** — it shows every addend, so a reviewer sees
  what was added rather than taking the sum on trust. Stamps `F` when it foots,
  notes and flags when it does not. When equal amounts sit in separate columns
  of one printed row, each `sources` entry (and `statedSource`) may carry an
  optional `columnNx`: the exact display `nx` that `binder_find` printed for that
  hit, beside its row `context`. It is checked against the verified figure, the
  chosen hit and its row, and breaks a tie only for non-overlapping columns on a
  single printed row. Without it, every earlier success and refusal is unchanged.
  - **The row is the printed row.** Row and column decisions use the source
    page's upright frame (the frame the engine groups rows in), recovered from the
    source PDF's `/Rotate`, which the engine reads from the verified bytes, plus
    the binder rotation. The two turns combine, so turns that cancel (source 90,
    binder 270) behave as upright. Physical geometry is never inferred from where
    candidates happen to sit.
  - **Breaking a tie at a quarter turn requires `columnPx`.** At 90 or 270
    degrees, figures on the same printed row can share a display `nx`.
    A unique row label still works at these turns. `binder_find` prints
    `px` beside each selectable figure (its centre
    along the printed row, five decimals); pass it as `columnPx` together with
    `columnNx`. It is checked exactly against the raw bare amount and must pick
    exactly one of the distinct, ink-validated columns. Swapped, wrong or missing
    coordinates refuse. At 0 and 180 degrees `columnNx` alone still suffices
    for a tie. At any turn a tie requires a verified source rotation in both
    native text reads. An older engine response missing that field refuses the tie.
  - **A column can break a tie only within one printed row.** When the same
    context matches equal amounts on separate rows, the request is refused
    even if their printed column positions differ. A unique row label can
    still identify an occurrence.
  - `columnPx` takes part in the request digest, so a retry with the same
    `requestId` is idempotent only for the same choices.
- Both take a `toleranceCents`, defaulting to **0 — exact**. What is material is
  the reviewer's call, not the tool's.

**Money is read in whole cents by `parseMoney`, never floats**, and it handles
what a workpaper actually writes: `(350.67)` is a negative — the accounting
convention, which the tape's own `parseAmount` reads as nothing at all —
along with currency symbols, thousands separators, trailing minus, and unicode
dashes. Anything it cannot read with certainty is **refused rather than
guessed**: a figure guessed wrong in a tie-out does not fail, it *agrees
confidently*.

Rounding is integer arithmetic end to end. `Number('1.005') * 100` is
`100.4999…`, so rounding the product gives 1.00 where a workpaper says 1.01 — a
systematic error at exactly the boundary money rounds on. 21 shapes of figure
are pinned down in `verify:model`.

When the tool reads a figure a person might read differently, it says so:
`(1,230.00): read as a negative — parentheses`.

## Point it at a folder

`binder_add_folder` imports everything in an engagement folder that a binder can
hold, in the order a person would file it: subfolders in turn, and **"9" before
"10"** rather than after — lexical sort puts `10 - Notes` before `2 -
Deductions`, which is not how anyone reads a numbered folder.

`dryRun: true` lists what it would take without touching the binder.

**Every skip carries a reason**, because "skipped 3 files" tells a reviewer
nothing and a document missing because a tool quietly ignored it is the worst
outcome this app has. Empty files, unsupported types, and unreadable folders are
all named.

One skip is a real signal rather than noise: an Office **lock file** (`~$…`)
means that workbook is **open right now**, so the copy on disk may be missing
unsaved changes. That is worth a preparer knowing before they build a binder out
of it, so it is reported by name. Dotfiles and `.DS_Store` stay silent — those
are OS noise, and reporting them would bury the signal.

Subfolders are listed back so an agent can bookmark by section afterwards.

## Where every document ended up

`binder_inventory` answers "I pointed you at a folder — what did you do with it
all?": one row per source, what it was, **how many of its pages made it in**,
where they sit in the binder right now, and what is marked on them.

A source that lost pages says so — `2 of 3 page(s) in the binder ⚠ 1 NOT
included` — because a document quietly left out is the thing a reviewer most
needs to notice.

**It never goes stale.** Pages are tracked by permanent id, not page number, so
a run that reads `p.4-6` today reads `p.9-11` after you reorder, with no linking
to maintain. That is the same mechanism that already keeps bookmarks and marks
attached to their pages.

The **printed** copy in the cover memo is a different matter: it is ink, and a
snapshot cannot follow a reorder. So the session records the page order at the
moment the cover was written, and `binder_status` says **"the cover memo is OUT
OF DATE"** when they diverge. Re-running `binder_add_cover` with the same path
refreshes it and reuses the narrative, so the reasoning does not have to be
retyped.

## The binder's own account of itself

A reviewer who did not do the work needs the context the worker had. The
journal answers *what changed*; this answers *what happened and why*.

`binder_summary` produces a brief, and `binder_add_cover` writes it to a real
markdown file and inserts it typeset as **page 1** — so the context arrives in
the binder, ahead of the evidence, rather than in a chat window the reviewer
will not have later.

**The split is deliberate: the facts are read from the binder, the narrative is
the agent's.** What was ingested, how it is organized, marks by kind, tapes with
their totals, what is still outstanding, and every agent action in order — none
of that is the agent's to assert. Same principle as the tape: the conclusion
arrives carrying its evidence.

Two things that are easy to get wrong and are checked:

- **Page references count the cover.** Inserting it at the front shifts every
  page number in it; references a reviewer cannot follow are worse than none. The
  cover is typeset first to learn its own length, then renumbered against the
  binder as delivered.
- **Re-running replaces the cover**, rather than stacking another. A binder with
  three covers has none.

`binder_current_page` tells an agent which page the reviewer is looking at, so
"why did you flag this one?" resolves without reading a page id off the screen.
It needs live agent access; standalone there is no window to look at.

## Review notes and flagging

An agent that finds a problem needs somewhere to put it that a human will see;
otherwise the finding dies in a chat log.

- **`binder_add_note`** leaves a comment at a spot on a page. It exports as a
  PDF **Text** annotation — the subtype Acrobat collects into its Comments pane
  — so a reviewer finds it where they already look, and it survives to anyone
  who opens the exported binder rather than only inside this app.
- **`note` is its own mark kind**, not a comment hung off a tick. A tick means
  *agreed*; putting one on something an agent is questioning tells a reviewer
  the opposite of what was meant, and a reviewer scanning a binder reads the
  glyph, not the hover text. Amber, because a note asks for attention without
  asserting a fault the way the cross does.
- **`binder_set_status`** gives agents the page statuses the app already had —
  `reviewed` / `open` / `na`, or a firm's own legend — so a flag an agent sets
  shows in the thumbnail rail and bookmark tree while a person scrolls.
- **`binder_review_queue`** lists everything waiting on a person, in binder
  order, with the note text and who left it. A page marked reviewed with
  nothing outstanding stays out of it only when a person applied that status.
  An agent may propose Reviewed/N/A, but the page stays in the queue until a
  human confirms it. Human-applied Reviewed/N/A resolves findings that existed
  when the status was applied; a later note or cross reopens the page, so a new
  agent finding cannot hide behind an older reviewer decision.
- **`binder_disposition_footing_exception`** records an AI-attributed Resolve or
  Waive *proposal* on one footing exception. Only a person can close a finding,
  with Resolve or Waive, a required reason and initials, and a confirmation in
  the Review center. The proposal leaves the finding open and marked "AI
  proposal"; a decided finding is listed apart from the open ones in
  `binder_review_queue`, `binder_tape_rows` and the exception count, and its
  original variance, tape, source anchors and follow-ups are unchanged. Repeating
  the identical call is a no-op; a stale (`seenFollowUps`), unknown or
  conflicting call is refused. Decision notes are private: the generated cover,
  send-out preview and internal workbook carry a count or only open findings.
  A saved decision needs binder format 14, so older builds refuse the file
  rather than drop the decision.

Notes carry attribution like every other agent artifact, so the exported
annotation reads `ABC (AI)`.

## Section sign-off

The Review center's Coverage tab lists each top-level bookmarked section with
its preparer and reviewer sign-off. A person signs with a role, initials and a
date.

Only a person can sign:

- No agent tool signs.
- The only way to sign is the Review center control in the app window.
- The saved record has no agent form.
- A live agent update that would add, change or remove a sign-off is refused.

The app also refuses to sign while its own session has an AI run open
(`activeRun`). That run marker is local to one process. It is not set in the
app window while an agent is connected through MCP, so it does not detect a
connected agent. It is a backstop, not the control that keeps signing human.

- A sign-off belongs to the exact pages of the section, in order, and to each
  page's source fingerprint and page index. Bookmark keys, titles and positions
  only locate the section on screen. Renaming a section, moving a whole section
  or rotating a page keeps the sign-off current.
- Adding, removing or reordering a section's pages marks the sign-off as
  changed. So does changed page evidence found at reopen. It is never moved to
  another section. Send-out review lists it as needing attention. Signing the
  section again requires confirming which earlier sign-off it replaces. The
  earlier record is kept and marked superseded.
- Every page a sign-off names is checked at reopen, whether or not a tape links
  to it. Save records each signed page's printed text and positions. Reopen
  compares them. LedgerPDF's own Edit a copy history (text and image
  replacements) is compared too. An unchanged save and reopen keeps each page's
  original evidence identity, so its sign-offs stay current. Only the changed
  pages get a new identity, so only the sign-offs covering them need attention.
  A changed signed page with no linked tape does not disable source jumps or
  block another Edit a copy.
- Binders signed before this check have no text record for signed pages that
  no tape links to. They reopen current. Their Edit a copy history still flags
  a later LedgerPDF edit, and the next Save records the text.
- Signing is refused, with nothing recorded, when the binder could not then be
  saved or reopened. That covers more than 10,000 sign-off records, more than
  1,000 earlier sign-offs replaced by one, and an exhausted ID counter.
- A sign-off is separate from page status (including Reviewed), marks, footing
  decisions and open exceptions. None of them changes the others.
- A signed binder uses format 15, so older builds refuse the file rather than
  drop the sign-off.

## Print a workpaper index for the recipient

When preparing a flattened recipient copy, select **Printable workpaper index**
and review the entries before saving. The appendix prints your bookmark titles,
page labels and physical page numbers. Recipients can click an entry or use its
page number on paper. The appendix follows the original pages, so existing page
references stay valid. Review the list for titles you intend to share.

Changing the binder or the bookmark page-count option requires a fresh preview.
LedgerPDF identifies any character its bundled print font cannot reproduce.
Agents can call `binder_bookmark_index_preview` and pass the returned
`preview_id` as `bookmarkIndexPreviewId` to `binder_export` with `flatten: true`.

Agents can also look at one recipient page before exporting. The read-only
`binder_recipient_page_preview` tool renders physical page `page` of the
flattened copy through the same exporter and returns one PNG plus its page
numbers. Pass the same `includeVariance`, `pageCounts` and
`bookmarkIndexPreviewId` choices you would give `binder_export`; index pages
appear after the binder pages and only with a current index preview. `maxEdge`
sets the longer image side (256 to 1600, default 1200). The picture can show
client data, so it follows the same approved-folder rules as other reads, and
nothing is written or recorded.

Direct engine callers of `recipient_page_preview` must now bind every source that
contributes a page to its raw-byte SHA-256. Run the `probe` command on each
source and keep its `fingerprint` under that source's id in the plan's
`source_fingerprints`, as binder import and open already do. The preview never
computes a digest from the current path, so a plan that carries only paths is
refused with `RECIPIENT_PREVIEW_SOURCE_IDENTITY_REQUIRED` before any export,
and a malformed digest is refused as `INVALID_BINDER`. A source whose bytes no
longer match is refused as `SOURCE_CHANGED`, and a byte-identical replacement is
accepted. Export that same bound plan afterwards: its `source_fingerprints` are
what make the exporter refuse a source replaced between the preview and the
export. The MCP tool and the desktop app already supply these, so they are
unchanged. Ordinary export of a plan without fingerprints behaves as before.

## Bookmarks move sections, not just labels

Dragging a bookmark in the panel moves **the pages it owns**, as one block, in
one undo step.

Acrobat's bookmark drag reorders the outline and leaves the pages where they
were. In a workpaper a bookmark is a tab divider, so moving one has to take its
section with it — otherwise the outline and the binder disagree, which is worse
than not being able to drag at all.

A bookmark owns the pages from its own page up to the page before the next
bookmark at the same or shallower depth — exactly the span the **"(N pages)"**
label already describes, so what a preparer reads is what moves. Nested
bookmarks come along because their pages are inside that run.

Dropping a section on itself, or inside itself, is a no-op rather than a
scramble; a landing strip at the bottom of the list moves a section to the end.
The span and move semantics carry direct checks in `verify:model`, because
getting them wrong reorders a binder silently.

## Agent attribution

A workpaper is evidence, so a reviewer must be able to tell automated work from
their own — and take it back out.

- Anything an agent creates is stamped `by: 'agent'` with the **run** it belongs
  to. Human work carries no extra fields, so a hand-made session is identical to
  one written before attribution existed.
- The session keeps a **journal** of every agent action, in order, in the
  reviewer's language. It travels with the file and is never pruned.
  Deliberately agent-only: journaling every human keystroke would turn an
  engagement record into an input log without answering the question anyone
  asks of it.
- The status bar says **"N AI-created items"** on open, and the mark inspector
  names the placer. Clicking the count opens the Review Center directly on the
  run history. Nobody has to go looking.
- In the exported PDF the visible author becomes `ABC (AI)` — the raw initials
  stay in `/WPT_Data`. Without this an agent placing marks under the reviewer's
  initials would appear in Acrobat as the reviewer: a person's signature on work
  they did not do.
- `binder_history` reads the journal back — what the agent did, in order, with
  the structural steps marked as things a revert cannot undo. It is how a
  reviewer answers "what did the AI actually change?" without diffing the file.
- `binder_revert_run` removes everything a run added. It is **not** a snapshot
  restore, deliberately: rolling the binder back would also discard whatever a
  person did alongside the agent, and would mean storing a copy of the
  engagement record inside itself. The cost is that reordering, rotation and
  deletion are not undone — so the result says exactly which ones survived
  rather than looking complete. Deletions name the pages they removed, because
  nothing else can bring them back.
- `activeRun` is process state and is stripped before writing. A file on disk
  must never claim an agent is working in it.

Session format **2** carries this. The version was bumped rather than added
quietly: a build predating attribution would open a v2 session, ignore the
journal, and drop it on the next save — silently destroying an audit trail. The
guard makes such a build refuse the file instead, which is the right failure for
a record.

## Live agent access

Off by default. Turn it on from the status bar and an agent works on the binder
you have open, instead of its own copy.

Before this, the MCP server kept its own session and the file was the handoff —
so with the app open, its autosave silently overwrote whatever the agent wrote.
A lost update on an engagement record is not an acceptable failure mode.

- **The protocol stays on stdio.** MCP already works there and is fully tested;
  moving it gains nothing. Only the session crosses, which makes this channel
  **three verbs: pull, push and withdraw** (an agent taking back its own
  waiting change), rather than an endpoint speaking arbitrary MCP. Far less to
  get wrong, and far less to attack.
- **A unix socket (POSIX) or named pipe (Windows), never a TCP port.** There is
  no network surface at all, not even loopback. POSIX applies `0600` to the
  socket and endpoint file. On Windows the endpoint file inherits the per-user
  `%APPDATA%` ACL, Node's machine-wide pipe options stay disabled, and the
  randomized pipe still requires the same 256-bit per-launch token.
- **A 32-byte per-launch token** must be the first line a client sends;
  anything else and the connection ends.
- **The same `mcp-server.cjs`** an MCP client already spawns becomes live
  automatically when the app is listening, and falls back to its own binder
  when it is not. `binder_status` says which — **LIVE** or **Standalone** —
  because editing a private copy while believing you are editing the open
  window is the confusion this exists to remove.
- **Changes arrive through the same `apply` a click does**, so an agent's edit
  lands on the undo stack and autosaves like any other: nothing appears that a
  person cannot take back with the undo they already know.
- **The desktop app owns disk saves.** During live access, `binder_save` is
  refused for the current binder path, an omitted path, and Save As so an agent
  cannot write a stale snapshot over a newer desktop save. Use Save or Save As
  in the app; standalone mode (live access off) retains direct `binder_save`.
- **A person can hold each change.** With *Ask me before each change* on, a push
  waits in the main process (`src/main/live-approval.ts`) until the person
  decides that one change. `applyLivePush` in `src/main/index.ts` is the only way
  an agent change reaches the window, so a batch, a run undo and a single tick
  are held alike. The card's words come from comparing the two binders
  (`src/shared/live-approval.ts`), never from the agent. A waiting change is
  refused as soon as the binder moves on, because ids inside it were minted from
  the earlier binder. So approving one agent's change makes another agent's
  waiting change ask again. A new tool that changes the binder must be added to
  `src/mcp/live-write-tools.ts`; `verify:live-approval` fails until it is.
- The endpoint lives in a **product-name-independent** directory
  (`src/shared/live-endpoint.ts`). Electron's userData is named after the
  display name, which is still a working title — a rename would have silently
  stopped the agent finding the app and left it working on a copy.

The status-bar indicator is driven by the main process, not by the button, so
it cannot read "off" while the socket is open.

## Session durability

The session is the editable engagement record, not a disposable preference
file. After its first manual save:

- edits autosave after 1.5 seconds of inactivity;
- every write is flushed to a same-directory temporary file and atomically
  renamed over the destination;
- the previous complete generation is retained as
  `*.recovery.wptsession.json`;
- a damaged primary automatically opens from that recovery generation and
  requires Save As, preserving both originals;
- closing or opening another binder with unsaved changes is guarded; and
- session and recovery files are owner-only (`0600`) on POSIX systems.

An engagement that has never been manually saved has no user-approved storage
location, so it cannot autosave. The status bar says `unsaved changes`, and the
native close/open guard prevents accidental loss until the user chooses Save.

## Keyboard

| Keys | Action |
|---|---|
| `⌘/Ctrl +` `−` | zoom in / out |
| `⌘/Ctrl 0` · `9` | fit width · fit page |
| `⌘/Ctrl` + scroll | continuous zoom |
| `↑` `↓` | go to the previous / next page |
| `⌘/Ctrl ↑ ↓` | **move** the selected page(s) within the binder |
| `[` `]` | rotate left / right |
| `⌫` | delete (undoable — no confirmation dialog, per DESIGN.md) |
| `⌘/Ctrl Z` / `⇧⌘Z` | undo / redo |
| `T` `X` `F` | arm the tick / cross / footed mark tool |
| `C` | arm the calculator tape |
| `R` `O` `L` `A` | rectangle · ellipse · line · arrow (drag to draw) |
| `H` `N` | highlighter · text note |
| `⇧` while drawing | constrain to square / circle / 45° |
| `V` or `Esc` | back to the select tool |
| `+` `−` | resize the selected mark |
| `⌫` | delete the selected mark or shape (else the selected pages) |
| `⌘/Ctrl B` | add a bookmark on the current page |
| `⌘/Ctrl I` · `E` · `S` · `O` | add files · export PDF · save session · open session |

Click selects, `⌘/Ctrl`-click toggles, `⇧`-click selects a range. Drag thumbnails
to reorder; drop PDFs or images onto the window to import.

While the cursor is in a text field, the field owns the keyboard — none of the
single-key shortcuts fire. Without that, typing initials armed the `F` stamp and
`⌫` deleted a binder page.

## Scrolling

The page area is a **continuous column** — scroll straight through the binder
with the wheel or a trackpad, as in any PDF reader. The page number tracks what
you are reading, taken a third of the way down the viewport rather than at the
very top, so at a page boundary it names the page filling the screen rather
than the one you have mostly scrolled past.

**Only pages near the viewport are rendered.** A 62-page master file cannot
hold 62 live canvases. Unrendered pages still occupy their exact height, taken
from the page size recorded at import (`BinderPage.w/h`), so scrolling past
them never reflows the column under the cursor — which is why the size is in
the model rather than measured from a canvas that may not exist yet.

Every page carries its own annotation layers, sized to its own canvas. That is
what preserves the invariant everything depends on: coordinates are normalized
**per page**, so a mark placed on page 40 exports to page 40 at the same spot.
Clicking with a tool armed acts on the page you clicked, not on "the current
page".

**Navigating vs. moving are different actions.** `‹ 3 / 62 ›` in the page bar
navigates (and the page number is editable — type to jump). The `Move ↑` /
`Move ↓` toolbar buttons reorder the selected page and deliberately leave you on
it; they disable at the ends of the binder rather than silently doing nothing.
The thumbnail rail draws the pages near the visible part of the list. Jumping
to page 500 goes directly to its thumbnail. A long binder keeps its physical
page order, logical labels, selection and review marks as you scroll. Focus
the rail to navigate with the arrow keys, Home, End, Page Up or Page Down.
Choose **Move to…** to place the selected pages at a physical position in
one step. **Use last position** moves them together to the end.

## Default folder for file dialogs

By default, **Save binder as** and **Save a copy to send out** start in the
folder of the last binder you saved, then the folder of the documents you added
this session, then your home folder. **Open binder**, **Add files**, **Locate** (relink
a missing source) and **Approve a folder for agent access** name no folder, so
the operating system opens wherever its dialog last was.

| Env var | Effect |
|---|---|
| `WPT_DOCUMENTS_DIR` | every file dialog above starts in this folder, ahead of the last-binder and this-session guesses |

It must be an existing absolute folder; anything else is ignored and the
defaults above apply unchanged. It changes only where a dialog **starts** — the
suggested file name is the same, you can still browse anywhere, and it grants no
access by itself. It is useful when one machine keeps two separate sets of files
(a synthetic demo set and real engagements, each launched with its own
`XDG_CONFIG_HOME`), so a dialog's shared memory cannot open the wrong set, and
for anyone who keeps all client work under one folder. Unlike the dev seams
below, it is honoured by packaged builds too.

```bash
WPT_DOCUMENTS_DIR="$HOME/Documents/binders" npm run dev
```

Dev builds log the folder at startup: `[dev] file dialogs default to …`.

## Dev seams

Dev builds only (ignored when packaged), used by `npm run smoke`:

| Env var | Effect |
|---|---|
| `WPT_DEV_OPEN` | `path`-delimited PDFs/images to import at startup |
| `WPT_DEV_EXPORT` | export to this path (pre-authorized, no dialog) |
| `WPT_DEV_SHOT` | capture the window to this PNG once loaded |
| `WPT_DEV_EXIT` | quit after capturing |

The packaged app ignores all of the above. It has its own set, honoured **only**
when launched with the `--wpt-package-ui-smoke` argv flag — one no shipped app
is ever started with — and used by `npm run verify:package`:

| Env var | Effect |
|---|---|
| `WPT_PACKAGE_SMOKE_OPEN` | `path`-delimited sources to import at startup |
| `WPT_PACKAGE_SMOKE_EXPORT` | export to this path (pre-authorized, no dialog) |
| `WPT_PACKAGE_SMOKE_SHOT` | capture the window to this PNG, then quit |

Both sets still go through `allowedInputs`/`allowedOutputs`, so the seam widens
what a *test* can reach without widening what the renderer may ask for.
`WPT_PACKAGE_SMOKE_EXPORT` exists because it is the only automated path that
exercises the **frozen** sidecar writing a binder — the rest of the suite goes
through the venv Python, which is how a Windows-only export bug survived every
check the project had.

## Review marks (Phase 2)

Use **Ruler** above the page to follow a printed row as you scroll through a
table. Drag its handle or move it with the arrow keys. Choose **Pin row** to
keep the guide on that row while you check another page. **Go to pinned row**
returns to it after scrolling, page reordering or rotation. **Unpin** releases
the row. The guide is a temporary viewing aid and stays out of saved PDFs.

Arm a tool in the toolbar palette, then click the page. Marks are dragged to
move, `+`/`−` to resize, `⌫` to delete, and every change is undoable. Your
initials (Status ▸ Options) are stamped as the mark's author along with an ISO
timestamp — part of the review record, carried into the PDF as private metadata
alongside a standard `/Stamp` annotation. Initials are set in **Status ▸
Options**, next to the stamp that displays them most visibly; the same initials
author every mark, tape and shape.

Kinds: `tick` (agreed), `cross` (does not agree), `text` (a short lettered stamp
— `F` for footed, or your initials), and `date`. A date mark stores both the
full UTC placement timestamp and the local calendar date shown on the page; the
visible date is not an editable text field and cannot be supplied by an agent.
Adding another *kind* is an appearance stream in
`engine/workpaper_engine/appearance.py` plus a palette entry; adding another
*letter* needs no code at all (see custom stamps below).

**Custom stamps.** Every firm has its own tick-mark legend, so the fixed palette
can't be the whole story. Hit `+` at the end of the mark palette, type a stamp
(`TB`, `PY`, `A/R`, up to 8 characters), and it is saved on the session and armed
immediately — saved stamps sit in the palette alongside the fixed tools, because
it's the same gesture: arm it, click the page. The legend lives in the binder, so
it travels with it. Removing a stamp (`×`) never touches marks already placed
with it.

**Mark inspector.** Select a mark and the side panel exposes its letters (when
applicable), size, author and note for editing after the fact — a review record
has to be correctable without deleting and re-placing the mark. The timestamp
and a date stamp's visible calendar date are not editable: a record you can
backdate is not a record.

**An armed stamp becomes the cursor.** Arm the tick and the pointer is a tick,
drawn at the point of aim rather than only shown in the toolbar — including
your custom stamps, which use their own letters. Point-placed marks only: a
rectangle or ellipse is *dragged out*, so its cursor stays a crosshair marking
the corner you are starting from. A glyph there would sit where nothing is
about to appear.

The cursor is a 32×32 SVG data URI with a white halo so it reads over dark
scans as well as white paper, hotspot at the centre because a mark is centred
on the click. 32px is deliberate — macOS silently ignores larger cursors — and
lettered stamps shrink to fit. Every cursor falls back to `crosshair`, so a
tool is never invisible.

**Coordinates are the whole ballgame.** Marks are stored normalized against the
page *as displayed* (CropBox-relative, rotation applied) — exactly what a click
on the rendered canvas produces and exactly what the engine's geometry module
consumes, so there is no conversion step to get wrong. `npm run smoke` asserts
the round trip: a mark placed at (0.72, 0.30) must render at (0.72, 0.30) in the
exported PDF, checked in pdfium. If that ever drifts, a reviewer's tick moves to
the wrong number, which is worse than no tick at all.

The thumbnail rail shows a colored dot per mark plus a count badge, so review
coverage across a 60-page binder is visible without paging through it. Dots, not
glyphs: at rail scale a ✓ is illegible, and sizing one correctly would need page
dimensions the rail doesn't have — a dot answers "reviewed, and roughly where"
without implying precision it doesn't have.

## Images as pages

PNG, JPEG, TIFF, GIF, BMP and WebP can be dropped in alongside PDFs — a phone
photo of a receipt or a screenshot is a workpaper page like any other. Each
image becomes **one Letter page, auto-oriented** (portrait image → portrait
page), with the picture centred inside an 18pt margin. A binder is a document,
not a photo album: mixed sources have to print and paginate consistently.

**Conversion happens at export, in memory.** The session keeps pointing at
`receipt.png` untouched, exactly like every other source — no derived files, no
hidden state, and the invariant the whole app rests on (session = JSON +
untouched sources, a PDF exists only at export) is preserved. `engine/images.py`
is the single place that knows how; the rest of the codebase sees an ordinary
page and orders, marks, tapes, bookmarks and flattens it unchanged.

**A JPEG goes in byte-for-byte.** Its compressed data is embedded raw as
`/DCTDecode`, so the receipt in the binder is the file the client sent rather
than a recompression of it — and **EXIF rotation is honoured through the page's
`/Rotate`**, so a photo taken with the phone held sideways lands upright without
touching a pixel. Only cases PDF genuinely can't consume fall back to
re-encoding (losslessly, as Flate): PNG and other non-JPEG formats, CMYK,
progressive scans, and mirrored EXIF orientations. `probe` reports which
happened and why, so it is never a silent downgrade.

The app draws image pages itself rather than through PDF.js, which means the
Letter framing exists **twice** — `imageLayout()` in `session.ts` and `_layout()`
in `images.py`. If those ever disagree, a tick placed over a receipt exports
somewhere else, silently. `verify:model` compares the two implementations
directly rather than trusting them to agree; keep it that way.

## Page status

A small legend the firm defines — Reviewed, Open item, N/A out of the box —
applied from the **Status** dropdown in the toolbar. It sits there rather than
in the side pane because applying a status is an *action on the selection*,
like rotating or deleting; the side pane is for navigation and for inspecting
what is already there. The button carries a dot showing the current page's
status, so it reports as well as acts. It works on the selection, so a
range of pages can be marked at once, and applying a second status **replaces**
the first: a page is in one state, not several.

One status draws three things, each independently switchable under *Options*:

- a **stamp** carrying your initials and the time you applied it, in one of the
  four page corners so it can dodge content
- a **colored page border**, width adjustable
- a **colored, bold bookmark** for that page

That last one is real PDF, not a UI trick — outline entries carry a color and
bold/italic flags, so the coverage map shows up in Acrobat's bookmark panel
too, not just here. The thumbnail rail frames each page in its status color, so
a 62-page binder reads as done / not done at a glance, and the panel counts
double as a progress readout.

**Statuses are generated at export, never stored as shapes.** Change the
legend, recolor it, or switch a part off and the next export simply draws it
differently. Storing them as ordinary annotations would leave stale artwork on
pages whose status had moved on — the one failure mode that would make the
whole feature untrustworthy.

Removing a status from the legend clears it from every page holding it, rather
than leaving those pages pointing at something that no longer exists.

## Review Center

Choose **Preview internal workbook…** to review the saved footing findings and
their follow-ups before writing a separate Excel workbook. Each finding and
response carries the same exception ID. The workbook distinguishes a current
physical page from a former page and keeps the finding open after review,
follow-up or page removal. A saved blank page label has its own label state.
Reviewer names and follow-up text are included, so the workbook is for the
engagement team. The recipient PDF workflow stays separate.

Agents can preview the same rows with `binder_exception_register_preview`.
For a standalone session, pass its `previewId` and a new approved `.xlsx`
path to `binder_export_exception_register`. The workbook stores findings as
literal text and opens in spreadsheet readers without macros.

The status bar always names how many pages have open review work. Clicking it
opens one reviewer pass with three views, all derived from the saved session:

- **Needs attention** walks notes and crosses in binder order, preserves the
  full note text, and can jump to the page or mark it Reviewed/N/A in place.
- **Coverage** accounts for imported source pages, page-status progress, stale
  cover text, incomplete connectors, and page items missing reviewer initials.
- **AI work** groups the journal by run and makes the exact surviving Undo count
  visible beside the actions and any structural changes that cannot be undone.

The desktop view, `binder_review_queue`, generated cover summary, and send-out
preflight all call the same pure `reviewSnapshot()`. This is the important part:
four review surfaces cannot quietly develop four definitions of "open."

Removing a page retains each open footing exception and its follow-up history.
The Review center shows the former physical page number and label. Follow-up
continues under the same exception ID, including after save and reopen. A page
that later occupies the same position gets its own identity. Keep at least one
page in the binder so the open findings can be saved in the PDF. A binder with
removed-page findings requires a LedgerPDF reader that supports format 11.
An already saved binder from an older release can only show the findings it
still contains.

The agent's working summary includes historical findings. A newly generated
cover gives the count of these open exceptions and leaves their financial
details and journal entries in the editable binder. Refresh an existing cover
after removing pages if you plan to send it.

## Drawn annotations

Rectangle, ellipse, line, arrow, highlighter and text note — drag to draw. Hold
`⇧` for a true square, circle or 45° line. Keys: `R` `O` `L` `A` `H` `N`, with
`V`/`Esc` back to select. A selected shape drags to move, `⌫` deletes it, and
the side inspector edits color, stroke weight and note after the fact.

**A shape tool disarms after one shape**, unlike the mark tools. A tick is
placed dozens of times in a row; a rectangle is drawn once and then adjusted.
Staying armed meant every click meant to *grab* a shape drew another one on top
of it. The new shape is left selected with its handles showing, so it can be
moved or resized straight away; press the tool's key again to draw another.

**Selecting and editing.** Drag a shape to move it, drag a corner handle to
resize — endpoints for a line or arrow, four corners for everything else. `⌫`
deletes. `V`/`Esc` returns to the select arrow if a tool is armed.

Every shape carries an **invisible fat hit area** underneath it. SVG
hit-testing follows what is painted, so a `fill="none"` outline is only
clickable on its stroke — a 2pt arrow meant hitting a 2px line exactly, and the
inside of a circled figure was not a target at all. Shapes also stop
intercepting the pointer while any tool is armed, so a tick aimed inside a
circled figure lands on the page rather than selecting the circle.

Color is a fixed six (red, green, blue, black, orange, grey) rather than a free
picker: red-for-problem and green-for-agreed already mean something in review
work, and an arbitrary color has no legend to explain it. The color button sits in the
toolbar and also recolors the selected shape, so picking a color before *or*
after drawing both work.

Geometry is two normalized corners on the page *as displayed*, the same
convention marks and tapes use, so what you draw is what exports — pixel-checked
in pdfium by `verify:model`.

Two engine details worth knowing before touching `engine/shapes.py`, because
both produce **invalid PDFs** rather than ugly ones:

- **Degenerate drags.** A perfectly horizontal line has zero height. A
  zero-height `/BBox` makes the viewer's BBox→Rect fit divide by zero. Every
  shape is padded by its stroke width so the box always has real extent.
- **Stroke overflow.** A stroke straddles its path, so a rectangle drawn on the
  BBox edge is clipped in half. The same padding gives it room.

The highlighter is a translucent multiply-blend fill, not a stroke — multiply so
the number underneath stays readable. A highlight that hides what it marks is
worse than none.

**Text notes** are placed, not sized: a plain click gives a default box rather
than nothing, since a drag is the wrong gesture for a note. A new note takes
the caret immediately — without that, the single-key tool shortcuts eat every
letter you type (`n` re-arms the note tool, `r` arms rectangle…), which is
exactly how it failed first time round.

Only the SELECTED note takes the pointer. Unselected, the hit area underneath
handles click-to-select and drag-to-move; a `<textarea>` sitting on top would
swallow both. Auto-focus is limited to empty notes, so selecting an existing
one to move it doesn't steal the caret.

They render through a real `<textarea>` so wrapping and editing behave like
text; the engine re-wraps with Helvetica metrics at export. Base-14 fonts only,
so nothing is embedded — same rule as the lettered stamps.

## Calculator tape (Phase 3)

To foot a tape against the original PDF, open the tape, choose **Choose stated
figure…**, and select the printed amount by page and row. **Foot tape** records
the signed amount and its exact source. Typing over the selected amount
switches to manual entry. On a checked tape, **View stated source** takes you
back to the printed figure. **Back to tape** returns to the calculation.
The agent can provide the same evidence through `binder_foot.statedSource`
using an occurrence returned by `binder_find`. When numeric variance is
included, the exported tape has a separate clickable stated-total row.

You can also start from **Find in binder** on desktop or touch. Select the
exact printed amount, choose an editable destination tape, then choose
**Compare tape to this figure…**. Check the page and row when an amount appears
twice. The preview shows the signed tape total, printed amount and difference.
Expand **Inspect tape lines** to see which figures have a verified PDF source
and which were keyed manually.

**Save comparison** checks the linked figures again and records the result.
Even a single linked line can be checked against a different printed figure.
A difference stays open in the Review Center when you mark its page reviewed.
Use **Open checked tape** to revisit either figure. If someone edits the binder
while the comparison is open, preview the updated figures before saving.

`Tape` in the palette (or `C`), then click the page. A **10 Key panel** opens
beside it with the tape's lines and a keypad.

**Binder memory** is shared by the tapes in one working binder. **M+** adds
the typed amount to memory and **M−** subtracts it. With an empty input, both
use the tape's displayed total. **MR** puts the saved amount into an editable
input and keeps the pending operator. Press an operator or Enter to commit
the figure. **MC** clears the register. The display distinguishes an empty
register from a stored zero. A footed tape can supply its total to memory.

Agents can use `binder_calculator_memory` to read or change the same register.
For a change, supply the exact decimal from the last read as `expected`
(`null` for empty). Whole-cent arithmetic preserves the sign and rejects
excess precision. The keypad explains when a very large saved amount exceeds
the precision of a tape entry.

A working binder with stored memory uses format 10, including when the
register contains zero. Clear the register and save to use format 8 again
for a text-only binder or format 9 for a binder with graphic stamps.
Flattened recipient PDFs omit calculator memory.

Choose **Grand total** on the 10-key calculator to sum up to 100 placed tapes.
Select each tape you want to include. The result lists its contribution,
physical page, binder page label and any saved open findings. The current
difference compares today's tape result to its recorded footing target. An
earlier finding stays visible even if the tape moves or the difference becomes
zero. Amounts still in the keypad input are outside the selection.

Agents can use `binder_tape_grand_total` with the stable tape IDs in the order
they want to inspect. The decimal string preserves the signed total in cents.
This calculation reads the binder without adding a journal entry.

The tape is an adding-machine grid, the format a preparer recognises:

```
Repairs
1 - 0 |         |          |
1 - 1 | Jan fee | 1,200.00 | +
1 - 2 |         |   340.00 | +
1 - 3 | credit  |    50.00 | -
1 - T | Total   | 1,490.00 | *
```

Section-and-line labels make every figure addressable — that is what lets a
reviewer point at `1 - 3` rather than "the third number". Each line carries an
optional note and its operator.

| Keys | Action |
|---|---|
| `0`–`9` `.` `00` | key into the current figure |
| `+` `-` | **postfix**, adding-machine style: add / subtract *this* figure, committed immediately |
| `*` `/` | **infix**, calculator style: arm × or ÷ for the *next* figure |
| `=` or `Enter` | close the calculation with the armed operator |
| `±` | flip the sign of what is being keyed |
| `⌫` | take back the keystroke — or, once empty, the last committed line |
| `C` / `CE` | clear everything / clear the current figure |
| `Esc` | put the tape down (an untouched tape deletes itself) |

The two conventions coexist because both are muscle memory and neither alone is
enough: `1200 + 340 + 50 -` foots a column, while `5 × 5 =` gives 25 and
`…subtotal… × 0.35 =` applies a rate. Pressing `×` with a figure already keyed
commits it as an addend first, which is what makes all three work. The armed
operator is shown to the left of the display, so `×` is never silently pending.

**The numeric keypad works, and so does typing anywhere in the window.** Keys
are routed at the window level rather than from the tape card, because the
moment you touch a keypad button focus leaves the card and card-level handling
goes dead — which it did.

**Click a tape to pick it back up.** Any tape on the page reopens the 10 Key
panel on that tape, so a total can be corrected later without rebuilding it.
Closing the panel puts the tape down as well — an "active" tape with no visible
keypad is a mode you cannot see.

While a tool is armed, tapes let the pointer through, so a tick aimed near one
lands on the page rather than opening the calculator. Same rule as shapes.

**Every button routes through the same key handler as the keyboard**, and the
transition itself is a pure function in the model (`tapeKeyPress`), so the
panel, the keyboard and the tests all exercise one implementation. The
panel is a second way in, not the primary one — typing is faster than clicking
digits.

In the panel every part of a line is editable — **click an amount and retype
it**, edit its note, click the operator to cycle `+ − × ÷`, or delete just that
line. The total and every running Result re-foot immediately. A mis-key in the
middle should never mean retyping the tape, and correcting a figure against the
source document is the normal case, not an edge case.

An amount keeps a local draft while you type, so a half-entered figure ("3",
"30.") never reaches the model and momentarily wrecks the total; Enter or click
away commits, Escape reverts. An unparseable entry is discarded rather than
zeroed — silently turning a mis-key into 0.00 would be worse than ignoring it.

**Chain semantics.** Every operator applies to the **running total**, exactly
like a physical 10-key — `1,200 + 340` then `× 0.35` gives `539.00`, because
the `×` acts on `1,540.00`, not on a column of independent addends. The first
line seeds the total, so a tape that opens with `×` isn't silently zero.

**Arithmetic is carried in integer cents and rounded at every step.** That is
what makes the tape auditable: each printed line is exact, so the figures shown
always foot to the total shown. The visible consequence is that
`100 ÷ 3 × 3` prints `99.99`, not `100.00` — the tape shows what it actually
did. Carrying full precision and rounding only at the end would print lines
that don't add up to their own total, which is indefensible in a workpaper.
Dividing by zero is refused at the keypad, and leaves the total untouched if
one ever reaches the model from a hand-edited or agent-written session.

The **Result** column appears only on tapes that use `×` or `÷`. An operand
alone (`0.35`) says nothing without the running value it acted on; on an
add-only tape the amounts already foot by eye and a second number column is
just noise.

**Entries are stored structurally, not as the rendered text.** A total on a
workpaper with no addends is an assertion; a total with its addends is
evidence. Both go into the PDF: the drawn lines are what any viewer shows, and
the entries, operators, notes and total ride along in `/WPT_Data` — the seam
the AI tie-out layer reads.

The card's geometry mirrors `engine/workpaper_engine/appearance.py` (`TAPE_*`),
and the card is built from the model's `tapeLines()` — the same strings the
engine draws — so the preview and the PDF cannot drift. `npm run smoke`
pixel-checks the tape's position in pdfium.

## Page numbering

**Options** in the toolbar turns on binder page numbers, in three styles:
plain (`1, 2, 3…`), `Page 14 of 62`, or **Bates** with a prefix and zero-padding
(`WP-000014`). Start number, corner and size are all settable, and the menu
shows what the first and last pages will actually print so the settings can be
checked before committing to an export.

**Numbers are computed at export from each page's FINAL position, never stored
per page.** This is the whole design: store a number and the first reorder
leaves a binder reading 1, 2, 5, 3, 4 — worse than no numbers at all, because
it still looks authoritative. `verify:model` pins it: move page 1 to the end and
it prints the last number, not a stale 1.

Numbering is off by default. An export should never silently stamp something
onto a client's pages that wasn't asked for.

## Flatten on export

The **Flatten marks** toggle in **Options** paints marks into the page content
stream instead of attaching them as `/Stamp` annotations. For a binder that
leaves the building: nothing a recipient can select, drag, or delete, and nothing
for a viewer to silently reposition (see the Preview finding in `spike/README.md`).

It reuses the very same appearance Form XObject the annotation would have used,
placed with the matrix a viewer would compute from `/Matrix`, `/BBox` and `/Rect`
(PDF 2.0 §12.5.5) — so a flattened mark is pixel-identical to the annotated one,
including on rotated pages. `verify:model` proves both halves: identical
centroids in pdfium, and the flattened binder still renders its marks with
annotation drawing turned **off** while the annotated one goes blank.

The trade is deliberate and one-way: flattened marks carry no `/WPT_Data`, so
that PDF can never be re-edited. **The session file stays the editable master** —
flatten is for the copy you send out, not the copy you keep.

## Agent access (MCP server)

`app/src/mcp/` is a local MCP server that lets Claude — or any MCP client —
build binders: import PDFs, order pages, bookmark, place marks and tapes, and
export. It is a **second front door onto the same session model and the same
Python engine** the desktop app drives, not a reimplementation, so the two can't
drift.

```bash
npm run build:mcp     # bundles to out/mcp-server.cjs
npm run verify:mcp    # drives it as a real MCP client through a whole build
```

Registered for Claude Code. **From a source checkout:**

```bash
claude mcp add ledgerpdf --scope user -- node <repo>/app/out/mcp-server.cjs
```

**From an installed app** — and this is the form that matters, because it is the
only one most users can run:

```bash
claude mcp add ledgerpdf --scope user -e ELECTRON_RUN_AS_NODE=1 -- \
  /Applications/LedgerPDF.app/Contents/MacOS/LedgerPDF \
  /Applications/LedgerPDF.app/Contents/Resources/app.asar/out/mcp-server.cjs
```

`out/mcp-server.cjs` ships inside `app.asar`, and a system `node` cannot read
inside an asar — so the first command cannot launch an installed build. Electron
IS node and can read its own archive, which is why the app binary runs the bundle
itself. It also means the machine needs no Node install, which matters when the
audience is accountants. The app shows this command, correct for wherever it is
installed, under **Agent access** in the status bar.

The `-e ELECTRON_RUN_AS_NODE=1` option belongs to Claude Code rather than to a
shell, so this command shape works in macOS shells, PowerShell, and `cmd.exe`.

Notice that neither command supplies folder paths. Approved folders are chosen
in the app, and that visible list is authoritative. There is no environment
override that can silently replace it; verification uses an isolated synthetic
user profile containing the same approval file the app writes.

**Two modes, and `binder_status` names which one is in effect.** When the app is
listening, the agent edits the binder you already have open and you watch it
happen — see *Live agent access* above. Standalone, the saved binder is the
handoff: the agent assembles one, calls `binder_save`, and you open it in the
app to review and finish. An agent can also `binder_export` straight to PDF
when no review is wanted.

`binder_export` may safely reuse one stable output name. After a successful
export it records that file's canonical path and SHA-256 in the binder journal;
the next export may replace it only if the bytes at that path still match. A
human-edited copy, an unrelated file, a symlink, or a file changed while the new
PDF is being built is refused. There is deliberately no `overwrite: true`
escape hatch: replacement authority comes from measured provenance, not an
agent's promise.

The orange switch controls **only the binder on screen**. Approved folders are
the separate, persistent permission for standalone work: an agent may read
documents and create or update LedgerPDF files there even while open-binder
access is off or the app is closed. The panel states both facts rather than
using "agent access off" as an accidental master-switch claim.

One saved binder has one writer. The desktop app and standalone MCP processes
hold the same cross-process lease while a binder is open; a second process is
refused until the first closes it. Live pushes also carry the revision they
read, so a user edit or another agent change that lands first makes the stale
push fail and retry instead of replacing newer work. In live mode, the app owns
the document on disk: `binder_new`, `binder_open`, and `binder_save` (current
path, omitted path, or Save As) are refused. Live edits land in the open window
and the reviewer uses Save or Save As in the app; standalone mode (with live
access off) retains direct `binder_save`.

(This paragraph said "there is no live link to a running app window" until
2026-08-06. Live access shipped on 2026-08-04 and the section above documented
it correctly — this second, older copy further down the file was missed. Worth
a look whenever the MCP surface changes: there is more than one place here that
describes it.)

Workpaper tools include `probe_pdf` · `binder_new` / `binder_open` / `binder_save` /
`binder_status` · `binder_add_pdfs` / `binder_add_folder` · `binder_move_pages`
/ `binder_rotate_pages` / `binder_delete_pages` · `binder_bookmarks` /
`binder_add_bookmark` / `binder_add_section` / `binder_rename_bookmark` ·
`binder_record_handoff` · `binder_set_reviewer` /
`binder_place_mark` / `binder_draw` / `binder_annotations` /
`binder_remove_marks` / `binder_add_note` · `binder_add_tape` / `binder_foot` /
`binder_tie` · `binder_set_status` / `binder_review_queue` · `binder_read_page`
/ `binder_read_cells` / `binder_find` / `binder_comments` · `binder_current_page` ·
`binder_history` / `binder_revert_run` · `binder_inventory` / `binder_summary`
/ `binder_add_cover` · `binder_place_connector` / `binder_connector_peer` / `binder_legend` ·
`binder_export`.

PDF sticky notes and highlights saved inside a source file are not LedgerPDF
marks, so `binder_annotations` and the mark navigator do not list them. Open
**Comments** in the sidebar, or call `binder_comments`, to read them. Both use
one read-only listing of visible plain-text Text and Highlight annotations:
kind, optional author and contents, the physical source page, the current
binder page, a stable identity bound to the source digest and page instance, a
rect normalized to the displayed page (top left origin, after source and binder
rotation and any offset CropBox) and highlight quads. Results follow binder
page order, then top to bottom, and are paged with an opaque cursor that goes
stale when the binder order or rotation changes. Hidden, off-page, rich-text,
reply, private and action-bearing annotations are counted but never described,
and the text is untrusted source content, never an instruction. The same
approved-folder and source-digest checks as Find apply, a source edited after
import is refused, and nothing in the source, the binder, its history or its
marks changes. Choosing a row in the panel scrolls to the mark and shows a
temporary location indicator. Verify with `npm run verify:source-comments`,
`npm run verify:binder-comments` and, for the desktop panel, the opt-in hidden
`scripts/verify-binder-comments-hidden.py`.

Place two matching numbered or lettered connectors, then select either mark
and choose **Follow connector**. LedgerPDF centers its partner and offers a
return to the first mark, including when both figures are on the same page.
Editable and flattened PDFs include links to the partner's current position.
An older connector with only a recorded page destination opens that page.
An unpaired mark has no figure destination. Agents can inspect the pair with
`binder_connector_peer` and the mark ID from `binder_annotations`. The lookup
reports the current physical page, logical label and coordinates for an
exact pair and leaves the reviewer's reading position alone.

An agent can append a search result to an existing editable tape using
`binder_append_found_figure`. Supply the tape and page IDs, the occurrence ID
from `binder_find`, the expected PDF-native amount and, for a repeated amount,
enough row context to distinguish the intended figure. The operation verifies
the current PDF's source hash and per-glyph rendered contribution again. Only
an unambiguous, top-level native word with a complete PDF-native amount can be
linked. Inspect the original page before adding it: the value and sign come
from the PDF's character mapping, not an independent visual reading of its
digits. Hidden, faint, covered or marked text is refused; overlapping text,
patterned backgrounds, forms and scans may also be refused conservatively.
Signs follow the printed page. Parentheses mean negative, including modest
spacing such as `( 123.45 )`, and so does a trailing minus, attached
(`123.45-`) or separated by a small gap (`123.45 -`). A separated sign becomes
part of the figure only when it is the nearest word to exactly one amount,
forms one of those layouts, and has its own verified ink. The saved source
text is the compact layout (`(123.45)`, `123.45-`) and its rectangle covers
just those sign tokens and the amount. A figure with a sign token that is
ambiguous, contradictory, hidden, clipped, drawn as a graphic, overlapping,
too far to attribute, or shared with a tightly adjacent column is refused, and
a bare amount is never linked in its place. A detached leading minus, and a
`CR` or `DR` marker, are refused: whether a credit is negative depends on the
schedule and LedgerPDF has no sign-convention evidence to apply, so neither a
row label nor a matching amount elsewhere can choose a polarity. State the
amount with its sign as printed, for example `(125.00)`, `( 125.00 )` or
`125.00 -`. OCR hits remain read-only and their correctness is not guaranteed.
A checked tape or one with 1,000 lines cannot accept another figure. Adding a line to an
existing tape is recorded with its source tuple in the agent journal as an
in-place change. Run reversal does not remove that line.

**Edit a copy** is also available in the desktop and touch interfaces. Choose a
saved PDF, then use its page, printed row and highlighted bounds to identify the
exact text. Choose **Replace text** to change it or **Remove text run** to
delete that occurrence from the page. Preview shows the affected area before
and after the change. The original text remains in the new file's edit history.
To remove the underlying text in a selected area, use **Redact a PDF copy**.
For a PDF with an embedded subset font, enable the optional font-substitution
choice to see eligible text runs. Select a run and confirm **Bitstream Vera Sans**
for regular text, **Bitstream Vera Sans Bold** for bold, **Bitstream Vera Sans Oblique** for italic, or **Bitstream Vera Sans Bold Oblique** for bold italic
to preview the same occurrence in the bundled font. Compare the letter shapes,
weight, spacing and fit in the two images before saving. The replacement uses
an embedded font so readers can display it offline. This supports horizontal
text with a verified font face and verified glyphs. The agent uses the same explicit
`fontStrategy: "substitute-vera"` for discovery, preview and apply.

Saving creates a new file. Scanned text, signed or tagged
PDFs, forms and unsupported fonts or text layouts are outside this first version.
The agent can use `edit_copy_targets`, `edit_copy_preview`, `edit_copy_apply`
and `edit_copy_restore`. For removal, send `operation: "remove"` and omit
`replacement` in both preview and apply. Creating files requires standalone folder access.
Restoring requires the exact PDF the selected copy was edited from and a new
destination. These files use restrictive permissions on POSIX systems.

In **Edit a copy**, choose **Image** to replace one occurrence of a page image.
Select the occurrence on the page, choose an opaque 8-bit RGB PNG with the same
proportions, and check the before and after previews. Saving creates a separate
PDF. Other occurrences keep their original image. Masks, transparency, optional
layers, and images nested inside a form object are outside this tool's scope.
Review any calculator evidence on the changed page before linking it again.
Use **Redact a PDF copy** to mask a selected area in a separate image-only PDF.

After a text or image edit is saved, **Continue editing this copy** (next to
**Done**) reopens the saved PDF on the page you just edited, without a file
chooser. Keyboard focus moves to the first available text run or image on that
page unless you already moved it elsewhere. Main recorded the file's identity and SHA-256 at save time and
proves both again before opening it, then keeps every read, preview and save pinned
to that digest. The window only holds opaque ids, never a path. A changed, missing,
replaced or superseded copy is refused with a message and nothing is written. Each
continuation loads fresh targets, drops the earlier preview and asks for a new
preview and a new output file; the first output and the original stay as saved.
**Restore original as a new copy…** still returns the immediate parent PDF.
For hidden development runs only, `WPT_DEV_EDIT_COPY_SAVE_SEQUENCE` can hold a JSON
array of 1 to 8 distinct absolute paths, used in order for text and image saves, so one
window can be scripted through two edits. It overrides `WPT_DEV_EDIT_COPY_SAVE` and
`WPT_DEV_IMAGE_COPY_SAVE` only when set. `npm run verify:edit-copy-continue` checks
the IPC rules without a window.

Agents can use `image_copy_targets`, `image_copy_preview`, and `image_copy_apply`
with file access to the source PDF and the replacement PNG. The preview returns
the selected occurrence and file revisions as text. The image stays on the
machine. Use `edit_copy_restore` with the exact parent PDF to undo the edit.

**Fill a form** opens a saved interactive PDF from **PDF tools** on desktop or from the touch
Tools menu. Choose a field on the page, type a value, select a dropdown or radio option, or change a checkbox,
then add it to the queue. You can change up to 24 distinct fields across pages.
Review the old and new values together, open a before-and-after crop for any
row, and save the whole set in one new interactive PDF. The app supports
simple single-line printable ASCII fields, checkboxes with saved appearances,
fixed single-selection dropdowns and same-page radio groups with distinct saved states.
For a radio group, tap a printed button or choose its named option in the
field editor. The preview shows the former and new selection together.
When the printed label and stored value differ, the form shows both, as in
**February (FEB)**. If a field is protected or its widget configuration is
unsupported, the app explains why it cannot fill that PDF.
Encrypted, signed, scripted and private LedgerPDF review binders are excluded.

Agents can list a page's fields with `form_fields`, preview a selected value
with `form_fill_preview`, and save a new PDF with `form_fill_apply`. Apply
requires the source revision, field ID and preview ID. To fill several fields
together, use `form_batch_preview` with the ordered changes, then
`form_batch_apply` with those changes and the returned preview ID.
For dropdowns and radio groups, supply the listed option's `value`. The new PDF stores that
value and displays its label. Authorized agents can read field values and
dropdown choices and radio option locations. Page images stay in the desktop app.

Agents can add blank fields to an ordinary static PDF with `form_author_preview`
and `form_author_apply`. A plan lists up to 100 `text` (single-line) or
`checkbox` fields, each with a unique printable-ASCII `name` (no periods),
a 1-based `pageNumber` and a `rect` of `[left, top, width, height]` as
fractions of the displayed page, the same coordinates `form_fields` reports.
`previewPageNumber` picks the page drawn in the returned PNG. Apply takes the
same plan, the returned `previewId` and a new `output` path, and returns
`outputPath`, `outputSha256`, `pageCount` and `fields`. Encrypted, signed,
scripted, layered and private-binder PDFs are refused, as are text fields on
rotated pages. Fill the new fields with the form fill tools above.

**Extract pages** creates a separate PDF from a saved ordinary document. Enter
physical pages in output order, such as `5, 2-3`, then review their original
labels. The preview reports how many bookmarks and links lose their targets.
Retained destinations continue to point to their original location, including
within rotated pages. Extract up to 100 distinct pages from a source of up to
500 pages or 128 MiB. Signed, encrypted, interactive, tagged and layered PDFs,
working review binders and unsupported annotations require a different workflow.
Agents use `extract_info`, `extract_preview` and `extract_apply`. Page
extraction preserves native PDF resources and is unsuitable for redaction.

For a document with top-level bookmarks that begin on distinct whole pages,
**Bookmark section** lists each title alongside its physical page range.
Choose one section to review its pages, original labels, and the bookmarks
and links that will be omitted. Pages before the first bookmark belong to
no section. The final section extends through the end of the PDF. When
bookmarks start mid-page, overlap, or arrive out of order, enter the desired
physical pages manually. Agents can pass a listed `section_id` as the
`sectionId` argument to preview and save the same range into a new file.

Choose **Crop a page** in the page tools workspace to set margins on a saved
PDF. Enter the points to remove from each edge as the page appears on screen
(72 points per inch). Preview the result and save a separate file. The crop
changes the visible area of that physical page. Text, images and links beyond
the new edges remain in the PDF and can still be recovered.

The corresponding agent tools are `crop_page_info`, `crop_page_preview` and
`crop_page_apply`. They return physical dimensions, native page boxes and the
chosen margins. The agent's preview contains no page image.

Choose **Add note…** in the **Comments** panel to put an ordinary sticky note
on a separate copy of the page you are viewing. Enter the full author name and
the note text, click the rendered page where the note should sit (the click is
the note center, and a note near an edge is moved inward), check the preview,
and save to a new file. Page rotation, an offset CropBox and a binder rotation
are applied for you. Cancel, or a destination that already exists, leaves
every file unchanged. The original PDF and the open binder are never edited.
The copy shows the note in any PDF reader. It is not a LedgerPDF review mark,
so it carries no private binder data, and `binder_comments` lists it once the
copy is added to a binder. Prior annotations and page content are kept.

The corresponding agent tools are `native_note_info`, `native_note_preview` and
`native_note_apply`. They take the source SHA-256, a 1-based physical page, the
note center as normalized displayed coordinates (`nx` left to right, `ny` top
to bottom), an author of 1 to 120 characters and note text of 1 to 2,000
characters. Apply also needs the preview ID and a new `output` path, and it is
unavailable during live access. An agent's author is always shown with
"(AI)". Their results contain no page image. Documents with scripts,
signatures, layers or attachments are refused.

Check it with `npm run verify:native-note` (public MCP), `pytest
tests/test_native_note_copy.py` in `engine/` (engine), and, on a machine that
allows a hidden desktop, `scripts/verify-native-note-hidden.py` (real window).

Choose **Highlight text…** in the **Comments** panel to put a standard PDF
highlight on the printed words you choose, in a separate copy of the page you
are viewing. Enter the full author name (and an optional comment), then click
the first word on the rendered page and the last one. The range may cross a
line break: one highlight rectangle is drawn per line, never one stretched over
several. To pick one occurrence of a repeated word, type it under **Find
repeated words**; each occurrence is listed with its line and the words around
it. Check the preview, which is drawn from the new copy, and save to a new
file. Words that are hidden, covered by other content, rotated, overlapping or
off the visible page are dimmed and cannot be chosen, and a scan with no
printed text cannot be highlighted. Page rotation, an offset CropBox and a
binder rotation are applied for you. Cancel, a destination that already
exists, or a source that changed after the preview leaves every file
unchanged. The original PDF and the open binder are never edited, earlier
annotations and page content are kept, and `binder_comments` lists the
highlight, with its quads, once the copy is added to a binder. It is not a
LedgerPDF review mark and not the drawn highlighter (`H`), which is unchanged.

The renderer only sends word positions and the text it expects. The engine reads
the page text from the exact bytes whose SHA-256 you opened, derives each line's
quadrilateral from pdfium's character geometry through the same CropBox and
rotation mapping the marks use, and checks the saved copy three ways: the
earlier annotations and page content serialize unchanged, the comment reader
returns exactly one new Highlight with the planned quads, and an independent
render changes only inside the chosen lines.

The corresponding agent tools are `text_highlight_find`,
`text_highlight_preview` and `text_highlight_apply`. `text_highlight_find` takes
a 1-based physical page and 1 to 32 words, and returns at most 25 matches per
call (`offset` continues), each with `start_word` and `end_word` (positions in
the page's word sequence, so repeated words are different matches), its
occurrence N of M, line, the words around it, a displayed rect and whether it is
selectable. Preview and apply take the source SHA-256, the page, `startWord`,
`endWord`, the `expectedText` of that range, an author of 1 to 120 characters,
an optional comment and a color; apply also needs the preview ID and a new
`output` path, and it is unavailable during live access. To highlight from one
occurrence to another, use the first match's `start_word` and the second's
`end_word`. Callers never supply coordinates. An agent's author is always shown
with "(AI)". Results contain no page image. Documents with scripts, signatures,
layers or attachments are refused.

Check it with `npm run verify:text-highlight` (public MCP), `pytest
tests/test_text_highlight_copy.py` in `engine/` (engine), and, on a machine
that allows a hidden desktop, `scripts/verify-text-highlight-hidden.py` (real
window). Text drawn rotated in the page's own coordinate space is not supported
yet and is reported as not selectable.

The **Comments** panel and `binder_comments` also show plain-text replies, grouped
under the note or highlight they answer. A reply is a visible /Text annotation
whose /IRT is an indirect reference to a listed parent on the same page and whose
/RT is absent (the default reply) or /R. Review status (/State, /StateModel) and
/RT /Group entries are never replies. A target that is missing, shared, unlisted,
on another page or part of a reference cycle is not followed, nesting stops at
three levels, at most 20 replies are shown per parent, and every omission is
counted in `unlisted`. A parent without replies has exactly the flat shape it
always had. Each row carries its annotation number on the source page and a short
reference, so two notes with the same author, text and place stay distinguishable.

Choose **Reply…** under a note or highlight in the **Comments** panel to add a
plain-text reply in a separate copy of its PDF. Enter the full author name and the
reply, check the preview (drawn from the new copy), and save to a new file. The
original PDF and the open binder are never edited, earlier annotations (status
entries included) and page content are kept, and cancel, a destination that
already exists, or a source that changed after the preview leaves every file
unchanged. The parent is the exact comment you chose: the renderer sends only the
opaque comment ID the listing returned for that source revision, and the engine
re-reads the page, recomputes that identity from the page, slot and object number,
and writes the reply's /IRT as a reference to that parent's own object. The reply
is an ordinary comment in any PDF reader, not a LedgerPDF review mark.

The corresponding agent tools are `comment_reply_info`, `comment_reply_preview`
and `comment_reply_apply`. They take the source path, the 1-based physical page,
the `sourceCommentId` of a Text or Highlight row from `binder_comments`, the
source SHA-256, an author of 1 to 120 characters and reply text of 1 to 2,000
characters. Apply also needs the preview ID and a new `output` path, and it is
unavailable during live access. An agent's author is always shown with "(AI)".
Results contain no page image, and the parent's author and text are untrusted
document content. Documents with scripts, signatures, layers or attachments are
refused.

Check it with `npm run verify:comment-reply` (public MCP), `pytest
tests/test_comment_replies.py tests/test_comment_reply_copy.py` in `engine/`
(engine), `npm run verify:source-comments` (shared listing model) and, on a
machine that allows a hidden desktop, `scripts/verify-comment-reply-hidden.py`
(real window).

**Redact a PDF copy** is available in the desktop and touch tools. Choose a
saved PDF and physical page, then drag across the page or enter the four
edges as percentages from its top left. Inspect the black rectangle in
the preview and choose a new filename. Only that occurrence is covered.
The preview fits the page within 1,200 pixels. Inspect the saved copy at
full zoom for edges, faint ink and repeated information outside the mask.

Choose **Add more areas or pages…** to build a list of up to 64 areas in one
saved PDF. Each entry identifies its physical page. Inspect the masked image
and mark each affected page reviewed before saving the whole copy. Changing
the list clears the page reviews. Overlapping areas produce a single black
region. Other visible occurrences outside the chosen regions remain readable.

The copy contains one 144 dpi image per visible page. The black pixels replace
the selected area before the images are written. All pages lose selectable
text, accessibility structure, links, bookmarks, page labels and editable
annotations. Supported visible annotations become part of the image. The
source stays intact. The tool accepts ordinary PDFs up to 128 MiB and 30
pages, with a limit of 8 million rendered pixels per page and 64 million
across the document. Signed, encrypted, tagged, layered and interactive
PDFs, private working binders and PDFs carrying LedgerPDF edit history are
outside this workflow.

Page and pixel limits bound the generated images. A separate PDF process
handles source decoding with a time limit. Complex source images can
require additional working memory.

Agents use `redaction_copy_info`, `redaction_copy_preview` and
`redaction_copy_apply`. They receive dimensions and the exact pixel mask.
Apply requires the same source revision, physical page, rectangle and preview
ID. Standalone folder access must cover the input and the new destination.

For multiple areas, call `redaction_batch_preview` on each affected physical
page with the same ordered list and source hash. Each area takes a 1-based
`pageNumber` and normalized `rect` edges. Pass the resulting `batchId` and
each page's `pagePreviewId` in `reviewedPages` to `redaction_batch_apply`.
The agent receives pixel coordinates and programmatic receipts. Desktop page
reviews belong to the person using the preview.

**Make searchable copy** adds a searchable text layer to one scanned page
of a saved PDF. Choose the physical page, then compare the recognized words,
their positions and confidence with the scan. OCR runs locally using an
available backend and omits words below its confidence floor. Saving keeps
the image and writes the accepted layer into a separate PDF. LedgerPDF shows
those words as OCR estimates when the file is reopened.

The public agent tools are `searchable_copy_info`, `searchable_copy_preview`
and `searchable_copy_apply`. Apply requires the exact PDF revision, physical
page, OCR backend and preview ID. The preview returns text and coordinates.
In standalone agent mode, folder access granted under Agent access permits the
agent to create a new copy there. The preview ID binds the recognized words
and their positions. Confidence scores depend on the selected OCR backend.
Current output supports printable WinAnsi characters, including accented
Latin names, the euro and pound signs. A recognized word outside that set,
or a page with more than 800 eligible words, prevents saving the layer.
Use the original scan to check figures.

For a read-only comparison of saved PDFs, use `compare_pdf_info` on each file
to get its revision and page count, then call `compare_pdf_pages` with both
revisions and the two physical page numbers. Results distinguish changes in
the native text layer, page geometry and sampled appearance. A scan with
no native text can still be compared visually. Select **Compare pages** in
LedgerPDF to see the two page images and a difference view.

The document comparison overview checks corresponding physical positions.
A page inserted in the middle can shift every later pair. Open a paired row
to inspect the two page images or choose different page numbers manually.
A remaining page in the longer PDF is shown as present only on that side.
The overview reports how many positions it checked. Each comparison uses the
selected PDF revisions, and small appearance changes can fall below its
sampling resolution. An incomplete native-text check is marked separately.
Agents can use `compare_pdf_range` with both revisions, a one-based
`startPageNumber` and a limit of up to eight positions per call. The range
response contains counts and change flags. It can be used without returning
PDF text or images.

Page ids (`pg_*`) are permanent and are how binder tools refer to pages, so an
agent reads them once from `binder_status` and they stay valid across reordering.

### What crosses the boundary

This matters more here than anywhere else in the app, so it is stated plainly.

**Does cross:** file paths, file names, page counts, page order and rotation,
bookmark titles, mark/tape metadata (positions, letters, notes, totals), **and
the page text itself** via `binder_read_page`, `binder_find` and the edit-copy tools.

**Page text crossing is new, and it is the largest disclosure in this app.**
Until text extraction shipped, the worst case was a model learning a client's
name from a file name; the engine probed structure and could not report what a
page said. Now a model can be handed the figures off a return — wages,
balances, and on a 1040 the taxpayer's SSN. That was a deliberate trade: an
agent that cannot read a page cannot tie one out, and every mark it places has
to be positioned by hand, which defeats the point. But it changes the §7216
question from *metadata* to *content*, and it deserves a fresh decision rather
than inheriting the old one.

Two mitigations, neither of which is a substitute for that decision. Text is
only readable from folders the user approved under Agent access. Nothing is
approved by default.
And **whether the model is local or hosted is the part only you know** — a
local model keeps this on the machine and is the honest way to have both.

**File names and bookmark titles also routinely carry client names** — a real
62-page master file had `Revenue – Triland Partners LLC` in its outline. Pointing an
agent at real client files is therefore an IRC §7216
disclosure decision. File access is **disabled by default**. The practitioner
must approve one or more engagement folders in LedgerPDF; reads, binder
opens/saves, and exports outside those canonical roots are refused,
including symlink escapes. This limits accidental reach but does not redact
identifying strings inside an allowed engagement. A future client-safe mode can
add handle mapping in `src/mcp/server.ts` before those strings reach transport.

Within an approved folder, standalone access is read/write rather than
read-only. New binders, exports and cover memos may be created there. An MCP
save/export refuses to overwrite an unrelated existing file, and opening an
existing binder requires its exclusive lease; updating the binder already held
by that same standalone session remains supported.

Note this does not change the *product's* local-only claim: the app still has no
telemetry and reaches no network. What leaves the machine is whatever the agent
you point at it chooses to send to its own model.

## Inspect PDF accessibility

Choose **PDF tools**, then **Inspect PDF…**, on desktop or **Inspect PDF accessibility…** in the touch Tools menu. Select a saved PDF to see four document signals and the first ten physical pages. Use **Next** and **Previous** to inspect the rest. The inspection reads the selected file locally and leaves the PDF and the open binder unchanged.

The document signals describe a nonblank document-information title, a catalog language entry, the marked-content declaration, and the immediate children of the structure tree. The report displays the state of each entry. It does not read XMP titles or judge whether a title is descriptive, a language is correct, or tags express the reading order. W3C describes how authors and reviewers can check the title and language in context. [Document language](https://www.w3.org/WAI/WCAG21/Techniques/pdf/PDF16) · [Document title](https://www.w3.org/WAI/WCAG21/Techniques/pdf/PDF18)

Each page reports whether its existing text layer yields extractable characters. An invisible OCR layer can yield text. Blank and image-only pages can both yield none. A failed or incomplete sample can appear as **Could not determine**. These observations help plan a manual review. They do not establish PDF/UA or WCAG conformance.

Agents can call `inspect_pdf_accessibility` with a PDF in an approved folder. The default is ten pages, with a maximum of twenty per call. Pass the returned `sha256` as `expectedSha256` together with the returned `nextPageNumber` as `startPageNumber` to read the next window. The result contains scalar observations, page numbers and a revision fingerprint. File contents and metadata values stay local to the inspection.

## Correct a PDF title or language

Choose **PDF tools**, then **PDF title/language…**, on desktop or **Edit PDF title/language…** in the touch Tools menu. Select a saved PDF and choose the properties to change. **Preview changes** shows the current and proposed values. **Save edited copy…** creates a new file at an unused filename. The original PDF and the open binder stay as they were.

The editor updates the document-information title and the catalog default language. The viewer preference for displaying a document title carries over. Language entries accept a two- or three-letter lowercase language code, an optional title-case script, and an optional uppercase region or three-digit region, such as `fr`, `en-US`, or `zh-Hant-TW`. The editor checks this format. It does not determine the language of the page contents.

This first version supports ordinary standalone PDFs. It refuses documents with XMP metadata, protection, signatures, editable binder records, forms, outlines, linearization or an incremental revision history. The copy is a full PDF rewrite. LedgerPDF checks the saved properties, page contents and geometry before publication.

The standalone agent workflow uses `inspect_document_properties_for_copy`, `preview_document_properties_copy`, and `save_document_properties_copy`. Inspection returns the revision and property-presence flags. The preview returns the names of changed fields and a single-use review ID. Saving requires that ID in the same process, the same source revision, and a new destination in an approved folder.

## Viewer conformance

Every annotation this tool writes is a **hand-authored appearance stream**. That
is the core risk in the whole design: a viewer that reads `/Matrix` or `/BBox`
differently, or synthesises its own appearance, would put a reviewer's tick
somewhere other than where it was placed — and a tick pointing at the wrong
number is worse than no tick.

```bash
# from the repo root; on Windows: engine\.venv\Scripts\python spike\make_conformance.py
engine/.venv/bin/python spike/make_conformance.py   # build the fixture
npm run verify:viewers                              # check it in two engines (from app/)
```

`spike/make_conformance.py` builds a six-page binder carrying every kind —
tick, lettered stamp, rectangle, ellipse, arrow, highlight, text note, tape,
status stamp, page border, page number, coloured bookmarks — across the page
geometries that actually break things: a normal page, one where **CropBox ≠
MediaBox**, one with **`/Rotate 90`**, and a legal-size page that already
carries annotations from its source. Page 6 repeats page 1's marks **flattened**
into page content.

`spike/verify_viewers.py` renders it in **pdfium** (what Chrome and Edge use)
and **poppler** (an unrelated codebase) and asserts every mark's centroid.
Agreement across two independent implementations makes the geometry a property
of the PDF rather than of one renderer's interpretation. Neither is shipped —
both are dev-only subprocesses, the same posture as pypdfium2, and the
MuPDF/AGPL guard in the engine requirements is untouched. poppler comes from
`brew install poppler`.

One rule the harness depends on: **at most one asserted colour per page.** Two
objects of the same colour average into a centroid that proves nothing — which
is exactly what an orange arrow sharing a page with the brown tape did the
first time.

**Acrobat is a separate, manual pass** and is not automated. Acrobat DC opens
the fixture, renders the streams, and its Comments panel enumerates exactly the
annotations in the file. A page-by-page visual check is still a human job; see
`spike/ACROBAT-CHECKLIST.md`.

## Save, and Save a copy to send out

**The binder PDF is the document.** One Save. Double-click to reopen. This is
Acrobat's model, and the tool is sold as an alternative to Acrobat, so every
departure from it is something a preparer has to be taught.

- **Save** writes the binder: pages assembled, bookmarks retargeted, marks and
  tapes applied as real PDF annotations so any viewer displays them — *and* the
  editable session stored inside the file. Reopen it and every tick is still a
  tick with its author and timestamp, not pixels.
- **Save a copy to send out** writes the copy that leaves the firm: marks
  flattened into the page content, nothing a recipient can drag or delete, and
  **no session inside**. It is a different destination, never the working
  binder, and it cannot be reopened for editing. Before the file picker opens,
  a preflight names open findings, incomplete connectors, a stale cover,
  source-page differences, unset statuses, and missing initials. Attention
  items take a deliberate second confirmation to send anyway; advisories remain
  professional judgment rather than hard blocks. That is the point of it.

If someone later opens that send-out copy in LedgerPDF, the app identifies it
before importing and explains that the existing marks and note icons are
permanent ink. Opening it anyway starts a new binder where newly added marks are
editable; it does not make the flattened marks editable again. Copies created
before the explicit marker was added are recognized from their LedgerPDF page
resources, so the safeguard also covers already-delivered files.

This replaced a two-file model — a `.wptsession.json` master plus an exported
binder. The buttons had already been renamed once, from "Save"/"Export" to
"Save session"/"Export PDF", because "Save" is what anyone reaches for when
they want their document and they got a `.json`. The rename fixed the labels; it
did not fix the model, and the model was what confused. The first real packaged
workflow exposed it (issue #3).

**Where the session lives inside the PDF is not arbitrary.**
`spike/CARRIER-SPIKE.md` measured six candidate locations against seven
rewriters and found that every single-anchor location has a rewriter that
destroys it. So it is written twice — as a document-level attachment *and* as a
page-level associated file. A document-level one is lost when an editor rebuilds
the file from its pages; a page-level one is lost when the user deletes that
page. Neither failure takes out both.

**Surviving is not the same as being right.** A binder also records a
fingerprint of its own page geometry — page count, order, box sizes, rotation.
If another program rewrites the file and moves the pages, the session still
loads perfectly and every mark on a moved page is now in the wrong place, which
is worse than losing it because the binder reopens looking fine. Opening one
that fails this check says so, in those words.

### While a binder is open

Two siblings appear beside it, both hidden and both deleted on a clean close:

- `.<name>.wpt-working.pdf` — the binder with our marks stripped out. The app
  renders from this and draws its own interactive layer on top; without it every
  tick would appear twice, once from the PDF and once from the app. Annotations
  that arrived on the client's original PDF are **not** stripped and still show.
- `.<name>.wpt-recovery.json` — the autosave. Rewriting a several-hundred-page
  PDF after every edit is not something to do on a timer, so edits land here and
  are folded into the binder when you save. Finding one at open time means the
  app did not close cleanly.

Both sit **beside the binder, not in the OS temp directory**. A working copy of
a binder is client data, and an engagement folder is somewhere a firm has already
decided is appropriate for it. "A de-marked copy of client workpapers is written
to the user's Temp folder" is not a sentence anyone wants in a WISP.

### Older `.wptsession.json` files

Still open, once. Saving converts them to a binder; the old file is left where it
is and never written to again.

## Window layout

**The toolbar has a deliberate responsive contract.** At the 1440px design
window it is one row, with measured spare width for small rendering differences.
At the supported 1100px minimum it wraps into two complete rows rather than
clipping controls. Document actions lead the row, annotation tools follow, and
file actions remain visible at the end. Adding a tool must preserve both layouts
or move an existing group into a menu; abbreviating labels to buy pixels is not
an acceptable fix.

Three columns: **bookmarks** on the left (where a reader looks for a contents
pane), the **page** in the middle, the **thumbnail rail** on the right. Drag the
divider to widen the bookmark pane — real workpaper titles are long.

The side pane holds only navigation and the selected mark's inspector.
Everything that is a *control* lives in the toolbar: the mark palette (including
your custom stamps), reviewer initials, and `Flatten` beside Export binder,
where an export option belongs. Everything that is a *readout* — pages, sources,
selected, marks, tapes — lives in the status bar. The toolbar wraps rather than
clipping on a narrow window.

## Bookmark behavior

- One bookmark per source file, with that source's own imported outline nested
  beneath and retargeted to final binder positions.
- The file-level wrapper is **suppressed** when a single source supplies the
  whole binder and already has its own outline — otherwise it's a dead level.
- `.pdf` is stripped from file-level titles.
- **Page counts** (`counts` toggle, on by default) append `(N pages)` to **leaf**
  bookmarks only — the span from that bookmark's page to the next one. Leaves
  only because in real workpaper files the count describes a *document*, not a
  section heading; a heading whose first child shares its page would otherwise
  read "(1 page)" while covering a dozen. A hand-typed `(N pages)` in an imported
  title is replaced, never doubled.
- **Add** a bookmark on the current page with `+ Add` or `⌘/Ctrl B`; it opens
  straight into rename, so it's add → type → Enter. Hover a user bookmark for
  `⇤`/`⇥` to outdent/indent (indenting nests it under the entry above) and `×`
  to remove. User bookmarks are anchored to a page id, so they move with their
  page, and they merge into any imported outline by binder page order.
- **Rename** any bookmark by double-clicking it; `↺` reverts to the imported
  title. Renames are keyed to the bookmark's *origin* (`f:<source>` or
  `o:<source>:<outline path>`), never its position, so they survive reordering,
  rotation, deletion of other pages, and save/reopen. A renamed title still gets
  a generated page count appended if counts are on.
- **Re-assign** a bookmark to another page: go to the page you want, hover the
  bookmark row, and click the `→ 7` button — labelled with the destination page
  rather than an icon, because "→ 7" says exactly where it lands. A bookmark
  added on the wrong page previously had to be deleted and retyped, and an
  imported one whose destination was wrong could not be fixed at all.
  Re-targeting an imported bookmark stores an **override** (`bookmarkPages`,
  the page-level twin of `titles`) rather than rewriting the source outline, so
  the original destination is never lost — `⇱` sends it home. An override onto
  a page that is later deleted is dropped, and the bookmark falls back to its
  imported destination rather than dangling.

- A bookmark whose target page is deleted is dropped and its children hoisted —
  and those children keep their own renames.

## Real-world PDF quirks handled

Findings from dogfooding actual tax-software output, each pinned by a test:

- **NUL-terminated bookmark titles.** One package ends every outline title with
  `U+0000`. Invisible, but it defeats `$`-anchored matching (page-count suffixes
  never stripped, so generated counts doubled) and survives `.trim()`. All text
  decoded from a PDF is now scrubbed of control characters — in the engine on
  both read and write, and again at the app's model boundary.
- **Hand-typed page counts** in a variety of shapes (`(2 pages)`, `(6 pgs)`,
  `(1 page.)`, non-breaking spaces) are recognized and replaced rather than
  doubled. A parenthetical that isn't a count — `Form 1120S (2024)` — is left
  alone.

## Known gaps

- Unsigned macOS arm64 and Windows x64 packages, PDF.js rendering from the
  restricted `ledgerpdf://app` origin, the Electron fuse policy, the frozen
  engine, and packaged import/export are verified in CI. Signed and
  notarized release artifacts still require the platform credentials described
  in `../RELEASING.md` and final clean-machine installation checks.
- The packaged Windows app reads scans with its own Tesseract only. It checks
  those files again when their size or modified time changes, and a damaged copy
  means reinstalling. A Windows build run from source needs Tesseract installed.
- Paired connectors support exact cross-references. The amount-comparison
  tool `binder_tie` creates page-level links. There is no
  general-purpose link inspector or arbitrary link-rectangle authoring yet.
- A tape's caption and drag position change the binder as you type or drag, and
  each focused caption edit or each drag is one shared undo step. A tap, a
  caption left unchanged, a drag back to where it began, or a cancelled drag adds
  no step and leaves the undo and redo history exactly as it was. Another edit,
  a new gesture, or undo or redo ends the step, so typing afterwards starts a
  new one. Tape lines, printed-figure links and open footing exceptions are not
  touched by either gesture.
- Flatten burns **our** marks only; annotations that came in on a source page
  stay annotations. Deliberate for now — worth revisiting when a binder first
  goes to someone outside the firm.
- Recovery retains one previous generation, not a configurable history. There
  is not yet a recent-engagement/recovery browser.
