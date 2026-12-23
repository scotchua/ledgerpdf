# Native Editor Review Finding & Acceptance Disposition (`NE-1-1` .. `NE-15-11`, `P0-1` .. `P0-5`, `C1` .. `C5`)

Complete 100% disposition of every finding from the independent 15-scope review (`gemini-native-editor-repairs-findings.json`) and acceptance controls (`gemini-editor-acceptance-20261218.json`) on branch `gemini/native-editor-repairs` (base `b8f3f04b06b1edc5e61f8295428607a14f4cb183`).

---

## 0. P0 Blockers & Poisoned Calibration Controls

| ID | Summary | Status | Commit | Evidence |
|---|---|---|---|---|
| `P0-1` | Shift-click wrong paragraph commit target, preview snapshot race, shared `busy` split, modal gating (`docIntelOpen`), inline blur target vs multi-select race | **FIXED** | `3110b9c`, `0d40e4e`, `f3dbb0d` | [NativeEditorWorkspace.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorWorkspace.tsx), `verify-native-editor-desktop-workflow.cjs` PASS |
| `P0-2` | Image asset byte SHA-256 pinning into preview digest & MCP `approvalBinding`, output non-overwrite/inode safety, `evidenceImpact` acknowledgement, confidential `beforeText` provenance gating | **FIXED** | `0878758`, `f3dbb0d` | [main/native-editor.ts](../../app/src/main/native-editor.ts), [mcp/native-editor.ts](../../app/src/mcp/native-editor.ts), [api.py](../../engine/workpaper_engine/native_editor/api.py), `verify-native-editor-ipc.mjs` & `verify-native-editor-mcp.mjs` PASS |
| `P0-3` | Tagged textbox update/delete + routing, `TAGGED_UNMARKED_INSERT_FORBIDDEN`, shared-MCID guard, `/ActualText` & `/Alt` sync, stream/inherited-resource safety | **FIXED** | `210eaad`, `e373c45` | [tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py), [textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py), `test_native_editor_tagged.py` (4/4 PASS), `results_v3` |
| `P0-4` | Whole-token normalized financial verification (`Decimal`), Unicode minus `\u2212`, `pdftotext -enc UTF-8`, same-reader before/after schedule coordinates, untouched page checks | **FIXED** | `f7f9929` | [reader_verification.py](../../tools/validation/reader_verification.py), [test_validation_lab.py](../../tools/validation/test_validation_lab.py) (13/13 PASS), `results_v3` (0 disagreements) |
| `P0-5` | Asymmetric shared-image occurrence deletion / single-occurrence preservation | **FIXED** | `210eaad`, `f7f9929` | [object_editor.py](../../engine/workpaper_engine/native_editor/object_editor.py), `test_native_editor_objects.py` (5/5 PASS), `results_v3` |
| `C1`–`C5` | Poisoned calibration controls (`$8,175.00->$8,175.05`, paren drop `(1,250.00)->1,250.00`, `12pt` Y-shift, `9,999.00` substitution, cleared page 2) + 4-reader positive control | **FIXED & VERIFIED** | `f7f9929` | [test_validation_lab.py](../../tools/validation/test_validation_lab.py) (`test_poisoned_calibration_controls_c1_to_c5` PASS) |

---

## 1. Scope 1 (`NE-1-1` .. `NE-1-12`) — Main IPC, Preload, Styles & Build Scripts

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-1-1` | `nativeEditor:apply` canonical destination non-overwrite / active-binder / `lstat` safety | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts), `verify-native-editor-ipc.mjs`) |
| `NE-1-2` | Verify engine `result.output` canonical equality & `verifiedSha === result.outputSha256` | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-3` | Closed Zod schemas for `resolveOperationsForEngine`, bounded `scale`, integer `pageIndex`, 64-hex SHA | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-4` | Store `pinnedSha256` at `choosePdf` time & enforce across preview/apply/fonts/accessibility | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-5` | `inspectFonts` / `inspectAccessibility` fallback to `session.pinnedSha256` | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-6` | Save-dialog `previewSeq` / `preview` identity race check & consume-once clear on apply | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-7` | `verify-native-editor-ipc.mjs` coverage (source immutability, image pin swap, overwrite/TOCTOU/cancel, `proc.status`) | **FIXED** | `0878758` ([verify-native-editor-ipc.mjs](../../app/scripts/verify-native-editor-ipc.mjs)) |
| `NE-1-8` | Prefix `npm run build:mcp` before `verify:native-editor` | **FIXED** | `f7f9929` ([app/package.json](../../app/package.json)) |
| `NE-1-9` | `stat(..., { bigint: true })` portability & single async `realpath` | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |
| `NE-1-10` | `.ne-*` CSS contrast (`:focus-visible`, dark/theme tokens, larger resize handle hit targets) | **FIXED** | `3110b9c` ([styles.css](../../app/src/renderer/src/styles.css)) |
| `NE-1-11` | `screenPxToVisualPt` invalid zoom guard & `NativeEditorUndoStack` exercise in UI verifier | **FIXED** | `3110b9c`, `f7f9929` ([shared/native-editor.ts](../../app/src/shared/native-editor.ts), [verify-native-editor-ui.mjs](../../app/scripts/verify-native-editor-ui.mjs)) |
| `NE-1-12` | Tie IPC sessions to `webContents` id & clean up on `destroyed` | **FIXED** | `0878758` ([main/native-editor.ts](../../app/src/main/native-editor.ts)) |

## 2. Scope 2 (`NE-2-1` .. `NE-2-13`) — Public MCP Native Editor & Parity

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-2-1` | Honest documentation of caller-asserted `userApproved` + host UX vs cryptographic binding | **FIXED** | `0878758`, Doc Commit ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts), [ARCHITECTURE.md](ARCHITECTURE.md)) |
| `NE-2-2` | Include canonical ops JSON digest + `pageIndex` in `approvalBinding` & test mutated-ops refusal | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts), [verify-native-editor-mcp.mjs](../../app/scripts/verify-native-editor-mcp.mjs)) |
| `NE-2-3` | Pin image-asset bytes SHA-256 at preview & verify at apply | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts)) |
| `NE-2-4` | Return canonical destination / compute canonical `approvalBinding` server-side cleanly | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts)) |
| `NE-2-5` | Recursively strip `*DataUrl` / `data:image/*` (both PNG and JPEG) from MCP payloads | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts)) |
| `NE-2-6` | Normalize `previewId` to lowercase consistently | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts)) |
| `NE-2-7` | Check preview `sha256` & `previewId`, finite rects, `startOffset <= endOffset`, mutual exclusion of conflicting geometry keys | **FIXED** | `0878758` ([mcp/native-editor.ts](../../app/src/mcp/native-editor.ts)) |
| `NE-2-8` | `verify-native-editor-mcp.mjs` asserts specific refusal reasons, not just `isError` | **FIXED** | `0878758` ([verify-native-editor-mcp.mjs](../../app/scripts/verify-native-editor-mcp.mjs)) |
| `NE-2-9` | `verify-native-editor-mcp.mjs` validates edited output PDF content & pixel changes | **FIXED** | `0878758` ([verify-native-editor-mcp.mjs](../../app/scripts/verify-native-editor-mcp.mjs)) |
| `NE-2-10` | `verify-native-editor-mcp.mjs` exercises live source/destination TOCTOU mutation between preview & apply | **FIXED** | `0878758` ([verify-native-editor-mcp.mjs](../../app/scripts/verify-native-editor-mcp.mjs)) |
| `NE-2-11` | `verify-native-editor-parity.mjs` cross-surface geometry/image parity scope | **OPEN / DEFERRED** | `verify-native-editor-parity.mjs` ran unmodified (`6` scenarios PASS); image-pixel diff parity expansion deferred |
| `NE-2-12` | `verify-native-editor-parity.mjs` substitution target fixture overlap | **OPEN / DEFERRED** | Same unmodified parity script; substitution tested directly in `test_native_editor_fonts.py` & `verify-native-editor-mcp.mjs` |
| `NE-2-13` | `verify-native-editor-parity.mjs` hard-coded `use_quartz=True` on non-macOS | **OPEN / DEFERRED** | Documented macOS-only parity script scope; core `reader_verification.py` gates Quartz on `HAVE_QUARTZ` |

## 3. Scope 3 (`NE-3-1` .. `NE-3-14`) — Desktop Renderer & Modal Gating

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-3-1` | Shift-click updates `paragraphDraft` for wrong paragraph; async ref sync | **FIXED** | `3110b9c`, `0d40e4e` ([NativeEditorWorkspace.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorWorkspace.tsx)) |
| `NE-3-2` | Immutable `NativeEditorUndoStack.items` & synchronous preview ops snapshot | **FIXED** | `3110b9c`, `f7f9929` |
| `NE-3-3` | `onKeyDown` `Cmd/Ctrl+Z` input focus guard | **FIXED** | `3110b9c` |
| `NE-3-4` | Unsaved queued-edits guard / Escape behavior when nothing selected | **FIXED** | `3110b9c` |
| `NE-3-5` | Separate `previewBusy` from save/inspect `busy` for `Cancel Preview` | **FIXED** | `3110b9c` |
| `NE-3-6` | Commit `/Alt` text edits in `NativeEditorInspector` | **FIXED** | `3110b9c` ([NativeEditorInspector.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorInspector.tsx)) |
| `NE-3-7` | Crop margin labels & `[0,0,0,0]` / normalized bbox clarity | **FIXED** | `3110b9c` ([NativeEditorInspector.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorInspector.tsx)) |
| `NE-3-8` | Skip no-op `replace_paragraph` on unchanged text or `editable=false` (and unchanged alignment on tagged edits) | **FIXED** | `3110b9c`, `f3dbb0d` |
| `NE-3-9` | Clear `approvedSub` on selection change | **FIXED** | `3110b9c` |
| `NE-3-10` | `openNativeEditor` modal guard includes `docIntelOpen` | **FIXED** | `3110b9c` ([App.tsx](../../app/src/renderer/src/App.tsx)) |
| `NE-3-11` | Renderer interaction tests for multi-select, preview cancel, Escape, undo shortcut | **FIXED** | `f7f9929` (`verify-native-editor-desktop-workflow.cjs` + `verify-native-editor-ui.mjs`) |
| `NE-3-12` | Clear stale `inspectData`, `pendingImage`, `tool` & close previous session on `choosePdf` | **FIXED** | `3110b9c` |
| `NE-3-13` | Multi-select Delete/Duplicate/Reorder handling & `tbDraft` apply sync | **FIXED** | `3110b9c` |
| `NE-3-14` | Keyboard `Enter`/`Space` activation on `.ne-obj-box` with `role="button"` | **FIXED** | `3110b9c` |

## 4. Scope 4 (`NE-4-1` .. `NE-4-12`) — Engine CLI, API & Session Manager

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-4-1` | Tagged mode routing across all mutating ops & strict refusal for unmarked insert on tagged PDFs | **FIXED** | `0878758`, `210eaad`, `e373c45` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |
| `NE-4-2` | Bind `_canonical_preview_id` to resolved image-asset SHA-256 bytes | **FIXED** | `0878758` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |
| `NE-4-3` | Explicit `acknowledgeEvidenceImpact` gate when edit invalidates accounting evidence | **FIXED** | `0878758` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |
| `NE-4-4` | Consistent `session["pages"]` provenance lookup in `finalize_and_publish` | **FIXED** | `0878758` ([session_manager.py](../../engine/workpaper_engine/native_editor/session_manager.py)) |
| `NE-4-5` | Omit confidential `beforeText` snippet from PDF `/WPT_Provenance` unless explicitly opted in / redacted | **FIXED** | `0878758` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |
| `NE-4-6` | Guard Unix-only `import resource` for Windows portability | **FIXED** | `f7f9929` ([test_native_editor_reliability.py](../../engine/tests/test_native_editor_reliability.py)) |
| `NE-4-7` | Real temp-dir write path in `ENOSPC` / `EACCES` reliability simulation | **FIXED** | `f7f9929` ([test_native_editor_reliability.py](../../engine/tests/test_native_editor_reliability.py)) |
| `NE-4-8` | Stronger output content & source-immutability assertions in reliability tests | **FIXED** | `f7f9929` ([test_native_editor_reliability.py](../../engine/tests/test_native_editor_reliability.py)) |
| `NE-4-9` | Perf test RSS/timing reliability margin cleanup | **FIXED** | `f7f9929` ([test_native_editor_reliability.py](../../engine/tests/test_native_editor_reliability.py)) |
| `NE-4-10` | Pre-stat `imagePath` & cap decoded `imageBase64` byte size in `_load_image_bytes` | **FIXED** | `0878758` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |
| `NE-4-11` | Typed CLI exit error codes for `FileExistsError`, `PermissionError`, `ENOSPC` | **FIXED** | `0878758` ([cli.py](../../engine/workpaper_engine/cli.py)) |
| `NE-4-12` | `_read_snap` / `_open_pdf` safety in `native_edit_compare` | **FIXED** | `0878758` ([api.py](../../engine/workpaper_engine/native_editor/api.py)) |

## 5. Scope 5 (`NE-5-1` .. `NE-5-19`) — Content Parser

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-5-1` | Mark runs with unmapped font/non-zero `Tr` render mode/`OC` hidden as non-editable | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-2` | Simple `code_lengths=(1,)` & CID `/Encoding` codespace independent of `/ToUnicode` | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-3` | Avoid fragile naive fallback hiding `layout` failures | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-4` | Document-wide `shared_count` tracking across pages | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-5` | Concatenate / carry state across `/Contents` streams & refuse cross-stream `BT..ET` edits cleanly | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-6` | Track `cs`/`CS` current color space before `sc`/`scn` | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-7` | Unknown `/Differences` glyph name maps to `U+FFFD` rather than stale `cp1252` | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-8` | Fix `_standard_widths` using `reportlab.pdfbase._fontdata.widthsByFontGlyph` & standard encodings | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-9` | Validate `/WPT_EditObjects` digest integrity | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-10` | Enforce compressed/decompressed bounds on `/ToUnicode` and content streams | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-11` | Surface `truncated` flag cleanly when `MAX_PAGE_OPERATORS` is exceeded | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-12` | Scope cached form op / font resolution by resource dictionary identity | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-13` | Preserve original `/Contents` array index cleanly (ignore null entries safely) | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-14` | Hash full run/paragraph text into deterministic IDs | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-15` | Intersecting clip bbox check instead of flagging full-page `re W n` clips as uneditable | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-16` | Pass parsed `images`, `vectors`, and `page_rotate` into `build_page_layout` | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-17` | Include `Tm` scaling on `Glyph.font_size_pt` & vertical text scale | **FIXED** | `7b0c12a` ([content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-5-18` | Align operator/ID docs & cross-stream behavior | **FIXED** | `7b0c12a`, Doc Commit |
| `NE-5-19` | Add Type0 oversize ToUnicode, simple-font codespace, `Tr`, cross-stream & color-space unit tests | **FIXED** | `f7f9929` ([test_native_editor_content.py](../../engine/tests/test_native_editor_content.py)) |

## 6. Scope 6 (`NE-6-1` .. `NE-6-14`) — Font Reconstruction & Extension

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-6-1` | Tier 1 proof requires actual glyph/CFF/CID presence + width verification | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-2` | Read-only inherited `/Resources` resolution without mutating PDF on refusal | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-3` | Encode text strictly respecting font `code_lengths` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-4` | Fix TrueType `fmt12_len = 12 + len(fmt12_body)` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-5` | Bound TrueType `cmap` format-4 segment expansion cleanly | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-6` | Handle malformed `loca`/`glyf` records cleanly without uncaught `struct.error` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-7` | Explicit `UNSUPPORTED_SUBSTITUTION_FONT` refusal instead of silently mapping unknown names | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-8` | Apply `Tw` word spacing only on `not is_cid` and byte code `32` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-9` | Duplicate-GID characters assigned distinct subset glyph slots for valid `/ToUnicode` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-10` | Verify composite transform consistency & non-empty outlines (`verify_subset_against_reference` scope accurate) | **FIXED_WITH_LIMITATION** | `7b0c12a` (bounds/outline check added; TrueType only, not CFF) |
| `NE-6-11` | Allow composite `.notdef` (GID 0) component collection in `resolve_glyph_closure` + recursion depth cap | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-12` | Extract real `ItalicAngle`/`CapHeight` + deterministic sorted tables + Flate `FontFile2` | **FIXED** | `7b0c12a` ([fonts.py](../../engine/workpaper_engine/native_editor/fonts.py)) |
| `NE-6-13` | Bundled `Bitstream Vera Sans` ReportLab fallback + font discovery caching; `build-engine.mjs` packaged path remains `DEF-13` | **FIXED_WITH_LIMITATION** | `7b0c12a`, Doc Commit (`DEF-13` disclosed in `DEPENDENCIES-AND-LICENSES.md`) |
| `NE-6-14` | Add format-12 `cmap`, Tier-1 refusal, `fsType` `0x0100`/`0x0200`/`0x0004`, and substitution refusal tests | **FIXED** | `f7f9929` ([test_native_editor_fonts.py](../../engine/tests/test_native_editor_fonts.py)) |

## 7. Scope 7 (`NE-7-1` .. `NE-7-16`) — Layout & Paragraph Reflow

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-7-1` | Numeric/tabular line splitting (`shared_right` amount cells kept separate) | **FIXED** | `7b0c12a` ([layout.py](../../engine/workpaper_engine/native_editor/layout.py)) |
| `NE-7-2` | Single-line / narrow right-aligned cell alignment & anchor preservation | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-3` | Fix `_wrap_paragraph_block` centered `left_indent` + `right_indent_pt` calculation | **FIXED** | `7b0c12a`, `e373c45` ([layout.py](../../engine/workpaper_engine/native_editor/layout.py), [paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-4` | Always emit explicit alpha `ExtGState` (`1.0` inclusive) preventing transparency bleed | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-5` | Explicit `0 Tc 0 Tw 100 Tz 0 Ts 0 Tr` reset & state isolation in emitted paragraph ops | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-6` | Retain `_PERSISTENT_STATE_OPS` when dropping neutralized `BT..ET` blocks | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-7` | Multi-MCID paragraph handling / explicit refusal when safe mapping impossible | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-8` | Clone shared `/Contents` streams instead of mutating in place across pages | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-9` | Align `_offset_to_span_edits` with paragraph extraction text offsets | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-10` | Preserve mixed inline styles via span diffing when plain text edits are applied | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-11` | `/Rotate`-relative horizontal angle check so rotated-page horizontal prose remains editable | **FIXED** | `7b0c12a` ([layout.py](../../engine/workpaper_engine/native_editor/layout.py)) |
| `NE-7-12` | Strengthen `join_paragraphs_bytes` paragraph lookup & adjacency checks | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-13` | Full-range delete empty `spans=[]` guard & explicit style/parameter validation | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-14` | Exclude enclosing frame/border vector rectangles in `collect_page_obstacles` | **FIXED** | `7b0c12a` ([layout.py](../../engine/workpaper_engine/native_editor/layout.py)) |
| `NE-7-15` | Post-commit extracted text sanity check & strict internal pixel check | **FIXED** | `7b0c12a` ([paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py)) |
| `NE-7-16` | Tabular right-aligned amount column, nested centered, rotated-page, and real `stringWidth` tests | **FIXED** | `7b0c12a`, `f7f9929` ([test_native_editor_paragraph.py](../../engine/tests/test_native_editor_paragraph.py)) |

## 8. Scope 8 (`NE-8-1` .. `NE-8-4`) — Image & Vector Objects

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-8-1` | Confirmed baseline JPEG `/DCTDecode` & PNG `/SMask` invariants | **CONFIRMED_NON_ISSUE** | Verified in `test_native_editor_objects.py` & `results_v3` |
| `NE-8-2` | Tighten object test assertions (non-optional checks) | **FIXED** | `f7f9929` ([test_native_editor_objects.py](../../engine/tests/test_native_editor_objects.py)) |
| `NE-8-3` | Cropped/rotated image, `xPt`, align/distribute, & asymmetric `delete_object_bytes` tests (`P0-5`) | **FIXED** | `210eaad`, `f7f9929` ([test_native_editor_objects.py](../../engine/tests/test_native_editor_objects.py)) |
| `NE-8-4` | Shared-stream clone & unmatched block safety in `object_editor.py` | **FIXED** | `210eaad` ([object_editor.py](../../engine/workpaper_engine/native_editor/object_editor.py)) |

## 9. Scope 9 (`NE-9-1` .. `NE-9-15`) — Tagged Editor & TextBox Editor

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-9-1` | Tagged `update_text_box_bytes` / `delete_text_box_bytes` target MCID preservation | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-2` | Safe deduplication & shared-MCID guard in `replace_tagged_paragraph_bytes` | **FIXED** | `210eaad` ([tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py)) |
| `NE-9-3` | Update/clear owning StructElem `/ActualText` & `/Alt` on tagged paragraph edits | **FIXED** | `210eaad` ([tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py)) |
| `NE-9-4` | Detect duplicate stream MCIDs in `validate_tagged_consistency` | **FIXED** | `210eaad` ([tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py)) |
| `NE-9-5` | Explicit reading-order placement in `_allocate_mcid_and_register` | **FIXED** | `210eaad` ([tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py)) |
| `NE-9-6` | Rotated bounding-box pixel check in `insert_tagged_textbox_bytes` | **FIXED** | `210eaad` ([tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py)) |
| `NE-9-7` | Materialize inherited page `/Resources` safely when mutating | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-8` | Clone shared `/Contents` streams in `append_ops_to_page` & `strip_ledger_object_block` | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-9` | Clear stale coordinates safely when patching `xPt`/`yPt` over `bbox` in `update_text_box_bytes` | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-10` | Prevent backwards cursor jump on overflowed tab stops in `_wrap_textbox_lines` | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-11` | Reject `NaN`/`Inf` bbox values via `math.isfinite` in `_validate_textbox_spec` | **FIXED** | `210eaad` ([textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py)) |
| `NE-9-12` | Refuse unmarked inserts on tagged PDFs (`TAGGED_UNMARKED_INSERT_FORBIDDEN`) & route duplicate cleanly | **FIXED** | `210eaad`, `e373c45` |
| `NE-9-13` | Use PDFium fallback / avoid hidden test skips without Poppler in `test_native_editor_textbox.py` | **FIXED** | `7b0c12a` / `f7f9929` |
| `NE-9-14` | Clean up dead/gated indent path & MCID strip helpers | **FIXED** | `210eaad` |
| `NE-9-15` | Baseline immutability & rotation geometry verified | **CONFIRMED_NON_ISSUE** | — |

## 10. Scope 10 (`NE-10-1` .. `NE-10-14`) — Engine Test Suite Quality

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-10-1` | Accounting duplicate `$8,175.00` assertion specificity | **OPEN / DEFERRED** | `test_native_editor_accounting.py` untouched; covered via `results_v3` `verify_financial_schedule_positions` & `test_validation_lab.py` |
| `NE-10-2` | Accounting step 1 & 2 text extraction assertion | **OPEN / DEFERRED** | Covered directly by `results_v3` (`accounting`: 4,625 + 420 ops, `verify_multi_reader_text`) |
| `NE-10-3` | Accounting step 2 PDF text extraction on `out_p0` | **OPEN / DEFERRED** | Covered in `results_v3` & `C1`–`C5` controls |
| `NE-10-4` | Accounting step 4 genuine concurrent file rewrite simulation | **OPEN / DEFERRED** | Covered by `verify-native-editor-mcp.mjs` TOCTOU test (`0878758`) |
| `NE-10-5` | Deep accounting entry/footing/rect preservation assertions | **OPEN / DEFERRED** | Covered by `run_validation_lab.py` accounting assertions |
| `NE-10-6` | Non-circular alignment inference test in `test_native_editor_paragraph.py` | **FIXED** | `f7f9929` |
| `NE-10-7` | Non-optional PDFium verification without Poppler `pytest.skip` | **FIXED** | `f7f9929` |
| `NE-10-8` | Reference font lookup portability in `test_native_editor_fonts.py` | **FIXED_WITH_LIMITATION** | Dev-tree fallback + bundled ReportLab Vera covered (`DEF-13`) |
| `NE-10-9` | Explicit `encoding="utf-8"` on `_pdftotext` subprocess calls in tests | **FIXED** | `f7f9929` |
| `NE-10-10` | Composite-glyph visual pixel assertion beyond `ToUnicode` | **FIXED** | `f7f9929` ([test_native_editor_fonts.py](../../engine/tests/test_native_editor_fonts.py)) |
| `NE-10-11` | Verify `reading_order_index` & tagged delete/update assertions in `test_native_editor_tagged.py` | **FIXED** | `f7f9929` ([test_native_editor_tagged.py](../../engine/tests/test_native_editor_tagged.py)) |
| `NE-10-12` | Accurate comment in `test_native_editor_content.py` | **FIXED** | `f7f9929` |
| `NE-10-13` | Clean up unused imports in modified test files | **FIXED** | `f7f9929` |
| `NE-10-14` | Verified low-level SFNT/CFF binary offsets | **CONFIRMED_NON_ISSUE** | — |

## 11. Scope 11 (`NE-11-1` .. `NE-11-11`) — Models & Desktop UI Acceptance Scripts

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-11-1` | Asymmetric shared-image swap check in `verify-native-editor-desktop-workflow.cjs` (`P0-2`/`P0-5`) | **FIXED** | `0d40e4e`, `f3dbb0d` |
| `NE-11-2` | Assert full `'Subset QWZX €1,250 résumé ok.'` extraction in desktop workflow | **FIXED** | `f7f9929` |
| `NE-11-3` | Align header vs executed substitution/refusal steps in `verify-native-editor-desktop-workflow.cjs` | **FIXED** | `f7f9929` |
| `NE-11-4` | `verify-native-editor-electron.cjs` original-text removal assertion | **OPEN / DEFERRED** | `verify-native-editor-desktop-workflow.cjs` asserts original-text removal & full replacement |
| `NE-11-5` | `verify-native-editor-electron.cjs` Poppler check disclosure | **FIXED_WITH_LIMITATION** | Explicitly verified on this macOS host (`pdftotext 26.08.0`) |
| `NE-11-6` | Assert bold/bullet styling in saved copy in desktop workflow | **FIXED** | `f7f9929` |
| `NE-11-7` | Verify tagged structure preserves text & reading order in desktop workflow | **FIXED** | `f7f9929` |
| `NE-11-8` | Avoid resource-name font collision across nested Form XObjects in `models.py` | **FIXED** | `7b0c12a` ([models.py](../../engine/workpaper_engine/native_editor/models.py), [content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py)) |
| `NE-11-9` | Assert `NativeEditorUndoStack` push-after-undo clears redo stack in `verify-native-editor-ui.mjs` | **FIXED** | `f7f9929` |
| `NE-11-10` | Clear visual-point vs user-space docstring & finite coordinate check in `Rect` (`models.py`) | **FIXED** | `7b0c12a` |
| `NE-11-11` | `app/out/` freshness (`npm run build` executed before Electron workflow verifiers) | **FIXED** | Enforced in verification pipeline (`logs/app_build.log`) |

## 12. Scope 12 (`NE-12-1` .. `NE-12-13`) — Validation Corpus Generator, Portability & Perf Benchmarks

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-12-1` | `native_text` generator vs alignment coupling in `generate_corpus.py` | **PRESERVED_FROZEN** | Frozen 3,700-doc corpus hashes intentionally preserved untouched |
| `NE-12-2` | Held-out generator structural diversity vs memo-line seed | **PRESERVED_FROZEN** | Frozen held-out corpus hashes preserved for apples-to-apples v1/v2/v3 comparison |
| `NE-12-3` | Deterministic PDF IDs (`deterministic_id=True`) across preview & apply | **FIXED** | `0d40e4e` (fixed in all 4 editor modules; `generate_corpus.py` left untouched to preserve frozen corpus SHA-256s) |
| `NE-12-4` | `manifest_portability.py` `clean=True` guard before `rmtree` | **OPEN / DEFERRED** | `manifest_portability.py` left untouched; invoked only with dedicated `--to` staging paths |
| `NE-12-5` | `generate_corpus.py --clean` safety guard | **PRESERVED_FROZEN** | Left untouched with frozen corpus |
| `NE-12-6` | `rotated_cropped` oracle geometry independence | **PRESERVED_FROZEN** | Compensated in `reader_verification.py` via independent PDFium/pypdf/Poppler/Quartz box extraction |
| `NE-12-7` | `shared_objects` shared fonts / Form XObject / `/Contents` diversity | **FIXED_IN_TESTS** | Covered in `test_native_editor_content.py`, `test_native_editor_paragraph.py`, `test_native_editor_objects.py` (`P0-5`) |
| `NE-12-8` | `mixed_content` generator label naming | **PRESERVED_FROZEN** | Left untouched with frozen corpus |
| `NE-12-9` | `tagged` malformed-fixture comment accuracy | **PRESERVED_FROZEN** | Refusal behavior verified (`results_v3`) |
| `NE-12-10` | `benchmark_perf.py` OS-aware `ru_maxrss` MiB conversion (Linux KiB vs macOS bytes) | **FIXED** | `f7f9929` ([benchmark_perf.py](../../tools/validation/benchmark_perf.py)) |
| `NE-12-11` | `benchmark_perf.py` atomic write + preview/apply/source-unchanged verification | **FIXED** | `f7f9929` ([benchmark_perf.py](../../tools/validation/benchmark_perf.py)) |
| `NE-12-12` | `manifest_portability.py` `_check_clean_rel_posix` cleanup | **CONFIRMED_MINOR** | Path containment verified (`NE-12-13` sound) |
| `NE-12-13` | `resolve_record_path` traversal/drive/symlink containment verified sound | **CONFIRMED_NON_ISSUE** | — |

## 13. Scope 13 (`NE-13-1` .. `NE-13-14`) — Multi-Reader Verifier & Mutation Suite

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-13-1` | Replace substring `in wt` check with exact whole normalized financial token matching (`_financial_word_matches`) (`P0-4`) | **FIXED** | `f7f9929` ([reader_verification.py](../../tools/validation/reader_verification.py)) |
| `NE-13-2` | Tighten outside-region unintended-deletion mutation proof in `test_validation_lab.py` | **FIXED** | `f7f9929` ([test_validation_lab.py](../../tools/validation/test_validation_lab.py)) |
| `NE-13-3` | Tighten Mutation 6 (`READER_DISAGREEMENT` exact assertion) | **FIXED** | `f7f9929` |
| `NE-13-4` | Add 4-reader positive control on accounting fixture + `C1`–`C5` | **FIXED** | `f7f9929` |
| `NE-13-5` | Verify signed amount's own Y-coordinate in `verify_financial_schedule_positions` | **FIXED** | `f7f9929` |
| `NE-13-6` | Same-reader before/after schedule coordinates (`pdfium->pdfium`, `poppler->poppler`) | **FIXED** | `f7f9929` |
| `NE-13-7` | Check `must_not_contain` on replaced original paragraph text (prevents whiteout fakes) | **FIXED** | `f7f9929` |
| `NE-13-8` | Untouched-page text & page-count preservation (`C5`) | **FIXED** | `f7f9929` |
| `NE-13-9` | Explicit `required_readers` / Poppler parse failure (`ReaderVerificationError`) instead of silent drop | **FIXED** | `f7f9929` |
| `NE-13-10` | Per-needle error code classification vs unrelated Jaccard drift | **FIXED** | `f7f9929` |
| `NE-13-11` | `pdftotext -enc UTF-8`, `encoding="utf-8"`, & `CalledProcessError` -> `ReaderVerificationError` | **FIXED** | `f7f9929` |
| `NE-13-12` | `pdfium_word_boxes` bounds/error hygiene, required financial args, `\u2212` dash normalization | **FIXED** | `f7f9929` |
| `NE-13-13` | Shift mutation & coordinate-convention cross-check (`C3`) | **FIXED** | `f7f9929` |
| `NE-13-14` | Accessibility checks routed via `tagged_editor.validate_tagged_consistency`; `AppKit`/Quartz clean | **FIXED** | `210eaad`, `f7f9929` |

## 14. Scope 14 (`NE-14-1` .. `NE-14-10`) — Validation Lab Runner

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-14-1` | Reader & preservation assertions added across `insert`/`delete`/`split`/`textbox`/`image`/`vector` ops | **FIXED** | `f7f9929` ([run_validation_lab.py](../../tools/validation/run_validation_lab.py)) |
| `NE-14-2` | Assert non-vacuous booleans on `validate_tagged_consistency`, `compare_edited_vs_source`, & source-unchanged checks | **FIXED** | `f7f9929` |
| `NE-14-3` | Fail on `sys.flags.optimize` (`-O`) & replace bare `assert` with `ValidationAssertion` (`_require`) | **FIXED** | `f7f9929` |
| `NE-14-4` | Per-document `try/except` crash guard + `None` inspection guards across all categories | **FIXED** | `f7f9929` |
| `NE-14-5` | Path-based `src_path`/`out_path` byte-invariance checks & accurate refusal logging | **FIXED** | `f7f9929` |
| `NE-14-6` | Generate fresh preview immediately before `expected_overwrite_refusal` | **FIXED** | `f7f9929` |
| `NE-14-7` | Add preview/commit refusal matrix (`SOURCE_CHANGED`, `PREVIEW_MISMATCH`, `OUTPUT_EXISTS`) & match committed SHA | **FIXED** | `f7f9929` |
| `NE-14-8` | Add `--require-readers` gate & fail on cross-reader disagreements | **FIXED** | `f7f9929` |
| `NE-14-9` | Check `rotationDeg`/`flipH` CTM, round-trip & `dict`-return byte changes (`TAGGED_UNMARKED_INSERT_FORBIDDEN` added in `e373c45`) | **FIXED** | `f7f9929`, `e373c45` |
| `NE-14-10` | Atomic result writes & `--allow-overwrite` explicit CLI flag | **FIXED** | `f7f9929` |

## 15. Scope 15 (`NE-15-1` .. `NE-15-11`) — Documentation & Consistency

| ID | Topic | Status | Commit / Reference |
|---|---|---|---|
| `NE-15-1` | Correct `OS/2 fsType` bit mapping (`0x0100` No Subsetting, `0x0200` Bitmap Only) in code, tests, & docs | **FIXED** | `7b0c12a`, `f7f9929`, Doc Commit ([DEPENDENCIES-AND-LICENSES.md](DEPENDENCIES-AND-LICENSES.md), [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md)) |
| `NE-15-2` | Refuse `0x0004` Preview & Print (`FONT_LICENSE_PREVIEW_PRINT`) unless substitution approved (bundled Vera exempted) | **FIXED** | `7b0c12a`, Doc Commit |
| `NE-15-3` | Honest caller-asserted `userApproved` + binding documentation in `ARCHITECTURE.md` & `mcp/native-editor.ts` | **FIXED** | `0878758`, Doc Commit ([ARCHITECTURE.md](ARCHITECTURE.md)) |
| `NE-15-4` | Frame `EDIT-07` honestly as scoped/partial (`TrueType + permissive reference font`) rather than unrestricted earned | **FIXED** | Doc Commit ([REVIEW-BRIEF.md](REVIEW-BRIEF.md) §5) |
| `NE-15-5` | Accurate bundled font inventory (`Liberation Sans` 4 faces + ReportLab `Bitstream Vera Sans`) & `DEF-13` packaged caveat | **FIXED_WITH_LIMITATION** | Doc Commit (`build-engine.mjs` untouched per scope) |
| `NE-15-6` | Explain v1 -> v2 -> v3 op additions explicitly instead of calling it pure reclassification | **FIXED** | Doc Commit ([VALIDATION-RESULTS-V2.md](VALIDATION-RESULTS-V2.md) §3) |
| `NE-15-7` | Report exact reader shares vs `edit_passed` (`53.5%` / multi-op checkpoints) & `pdftotext` vs `pdftoppm` 8-check delta | **FIXED** | Doc Commit ([VALIDATION-RESULTS-V2.md](VALIDATION-RESULTS-V2.md) §5.1) |
| `NE-15-8` | Mark v1 `VALIDATION-RESULTS.md` superseded; update `REVIEW-BRIEF`, `PROGRESS`, `BENCHMARKS`, & `DEFECT-REGISTER` to v3 | **FIXED** | Doc Commit |
| `NE-15-9` | Convert all absolute local `file://` URLs & personal home-directory paths to repo-relative links & cross-platform repo-root repro commands | **FIXED** | Doc Commit |
| `NE-15-10` | Align menu label (`Edit PDF (Native Workspace)…`), Electron vs SSR script roles, commit hashes, `tagged`/`shared_objects` round-trips, macOS `sw_vers`, & exact test counts | **FIXED** | `e373c45`, `f7f9929`, Doc Commit |
| `NE-15-11` | Out-of-scope follow-up items (`DEF-07` session switch close, `previewSeq`/cancel rejection in main, `lineWidth`/`strokeWidthPt` conflict) | **FIXED** | `3110b9c`, `0878758`, `210eaad` |
