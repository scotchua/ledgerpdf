# Repairs & Verification Review Brief (`b8f3f04` -> Current HEAD)

Concise review handoff for **Codex** & **Claude** covering all repairs and verification criteria on branch `gemini/native-editor-repairs`.

## 1. Revisions & Scope Compliance

- **Starting Baseline (`b8f3f04`):** `b8f3f04b06b1edc5e61f8295428607a14f4cb183`
- **Original `main` Base:** `e5a530ef19abf3fce231345e496b9525f4e52932`
- **Untouched Shared Paths Confirmed:**
  - `app/scripts/build-engine.mjs` (build/font packaging scope — untouched)
  - [docs/DESKTOP-PROGRESS.md](../DESKTOP-PROGRESS.md) (remains untouched at **66/100**)
  - Primary shared checkout & `main` branch (untouched)

## 2. Key Repairs & Verification Delivered

1. **Full Review Finding Disposition (`NE-1-1`..`NE-15-11` + `P0-1`..`P0-5` + `C1`..`C5`):** Every finding is tracked in [REPAIR-DISPOSITION.md](REPAIR-DISPOSITION.md) (`0` missing IDs).
2. **UI & Desktop Reliability (`3110b9c`, `0d40e4e`, `f3dbb0d`):** Fixed Shift-click paragraph target vs multi-select race (`selectedIdsRef`), preview snapshot race & `cancelPreview` cancellation, busy-flag split, modal gating (`escape`), omit redundant alignment on unchanged tagged paragraphs, controlled `tbDraft` + `Apply Text`, and explicit prior-session close on source switches.
3. **IPC / MCP / API Output & Provenance Safety (`0878758`):** Pinned image-asset byte SHA-256 into `previewId` and `approvalBinding`, canonical ops digest in MCP `approvalBinding`, recursive stripping of nested `data:image/*` / `*DataUrl`, `bigint` inode pinning, destination overwrite/live-binder refusal, explicit `evidenceImpact` acknowledgement gate, confidential provenance disclosure, and strict Zod IPC schema validation.
4. **Tagged PDF, Shared Resources & Deterministic `/ID` (`210eaad`, `0d40e4e`):** Fixed tagged textbox `update`/`delete` + structure routing, `TAGGED_UNMARKED_INSERT_FORBIDDEN`, shared-MCID collision checks, `/ActualText` & `/Alt` updates, PNG/JPEG resource validation & asymmetric shared-image occurrence deletion (`P0-5`), `sha256` deterministic object IDs, and `pikepdf.save(..., deterministic_id=True)` eliminating wall-clock `/ID[1]` preview/apply drift.
5. **Engine Fonts, Content Parser, Layout & Paragraph Reflow (`7b0c12a`, `e373c45`):** Corrected `OS/2 fsType` bit mapping (`0x0100` No Subsetting, `0x0200` Bitmap Only, `0x0004` Preview & Print refused for edit/extension), allowlisted bundled open-source ReportLab `Bitstream Vera Sans`, fixed `_standard_widths` via `reportlab.pdfbase._fontdata.widthsByFontGlyph`, bounded TrueType `fmt12` & composite glyph closure, numeric/tabular line splitting & symmetric nested centered paragraph grouping, `/Rotate`-relative angle check, `0 Tc 0 Tw 100 Tz 0 Ts 0 Tr` reset, and shared `/Contents` cloning.
6. **Validation Lab v3, Multi-Reader Fix (`P0-4`) & Poisoned Controls (`C1–C5`) (`f7f9929`):** Whole-token financial verification (`Decimal`), `pdftotext -enc UTF-8`, same-reader before/after schedule coordinates, untouched-page check, strict `--strict-portable` & `--require-readers pdfium,pypdf,poppler,quartz`, **36,261** reconciled v3 ops (`0` failed, `0` unexpected, `0` disagreements), and **57/57** pytest passing.
