# LedgerPDF Advanced Native PDF Editing Platform — Architecture

## 1. Design Principles & Non-Negotiable Guarantees

- **100% Local Processing:** All PDF inspection, font reconstruction, layout analysis, preview rasterization, atomic publication, and comparison run offline inside the local Python sidecar (`engine/workpaper_engine/native_editor/`) and Electron main/MCP hosts.
- **Copy-Never-Overwrite:** Source documents are read-only. Every mutation writes to a private staging file (`tempfile.mkdtemp` / `createEditCopyStage`) and publishes atomically only after SHA-256, file identity (`dev`/`ino`), and output digest verification succeed.
- **Portable Engine Boundary (Desktop Today, iPad-Ready Interface):** All core operations consume pure-bytes or file paths with structured JSON-serializable dataclasses (`models.py`) and visual-coordinate geometry (`Rect`, `PageGeom`), with zero Qt/GTK/AppKit/Electron dependencies inside `engine/workpaper_engine/native_editor/`. A future Swift/iPadOS bridge can invoke the same pure-Python or portable schema contract directly.
- **Explicit Refusal Over Silent Rasterization:** Encrypted, XFA, digitally signed, malformed-tagged, colliding, overflowing, un-encodable subset, or Form XObject-wrapped targets fail explicitly with typed `NativeEditRefusal(code, message, details)` errors and zero byte mutation.
- **Retained Edit History Disclosure:** Every inspect, preview, apply, and compare payload carries `retainedHistoryNotice` distinguishing ordinary native editing from permanent redaction (`Redact a copy`).

## 2. Layered Module Architecture

### 2.1 Engine Layer (`engine/workpaper_engine/native_editor/`)

| Module | Responsibilities | Key Public Entry Points |
|---|---|---|
| [models.py](../../engine/workpaper_engine/native_editor/models.py) | Versioned schema dataclasses (`PageModel`, `Glyph`, `TextRun`, `TextLine`, `Paragraph`, `Column`, `ImageObject`, `VectorObject`, `TextBoxObject`), typed `NativeEditRefusal`, `Rect` overlap/intersection math | `PageModel.to_public_dict`, `NativeEditRefusal` |
| [content_parser.py](../../engine/workpaper_engine/native_editor/content_parser.py) | Full PDF graphics state & text state machine (`Tj`, `TJ`, `'`, `"`, `Tc`, `Tw`, `Tz`, `Ts`, `Tf`, `Tm`, `T*`, `Td`, `TD`), nested Form XObjects, `q/Q` stacks, `CropBox`/`/Rotate` + inherited `/Parent` rotation normalization, shared-resource isolation (`occurrence_path`), `/ToUnicode` & `/Differences` decoding, deterministic hit testing | `inspect_page`, `validate_editable_pdf`, `resolve_page_geometry`, `visual_pt_to_user` |
| [fonts.py](../../engine/workpaper_engine/native_editor/fonts.py) | Bounded TrueType (`\x00\x01\x00\x00` & Apple `'true'`) & OpenType/CFF/Type1C parser, `glyf`/`loca` composite glyph transitive closure, `OS/2` `fsType` license verification, subset-to-reference verification, Type0 Identity-H + `/W` + `/ToUnicode` builder, 4-tier policy (`exact-preservation`, `verified-subset-extension`, `approved-substitution`, refusal) | `TrueTypeFace`, `inspect_cff_bytes`, `inspect_font_capabilities`, `resolve_font_plan`, `embed_type0_truetype` |
| [layout.py](../../engine/workpaper_engine/native_editor/layout.py) | Segment splitting, non-overlapping band-aware multi-column clustering, paragraph boundary & alignment inference (`left`/`center`/`right`/`justify`), indentation/leading extraction, inline style span extraction, obstacle collection | `build_page_layout`, `extract_paragraph_spans`, `collect_page_obstacles` |
| [paragraph_editor.py](../../engine/workpaper_engine/native_editor/paragraph_editor.py) | Greedy word wrapping, alignment & justification (`TJ` space adjustments), mixed inline formatting, insert/delete/replace/split/join, column collision & overflow enforcement, PDFium unauthorized-pixel guard | `replace_paragraph_bytes`, `insert_in_paragraph_bytes`, `delete_in_paragraph_bytes`, `split_paragraph_bytes`, `join_paragraphs_bytes` |
| [textbox_editor.py](../../engine/workpaper_engine/native_editor/textbox_editor.py) | Rich editable text boxes (`Liberation Sans`, `Bitstream Vera Sans`), bold/italic/underline/strike, RGB + alpha `ExtGState`, bullet/numbered lists, indent, tab stops, arbitrary rotation, persistent `/LedgerPDFObj` reopen/re-edit metadata | `insert_text_box_bytes`, `update_text_box_bytes`, `duplicate_text_box_bytes`, `delete_text_box_bytes` |
| [object_editor.py](../../engine/workpaper_engine/native_editor/object_editor.py) | PNG RGBA `/SMask` + lossless verbatim JPEG `/DCTDecode` pass-through, normalized crop clips, rotation & flips, shared XObject occurrence isolation, vectors (`rectangle`, `rounded_rectangle`, `circle`, `ellipse`, `line`, `polyline`, `polygon`, `path`), align/distribute/z-order, pixel verification | `insert_image_bytes`, `transform_image_bytes`, `insert_vector_bytes`, `align_objects_bytes`, `distribute_objects_bytes`, `reorder_objects_bytes` |
| [tagged_editor.py](../../engine/workpaper_engine/native_editor/tagged_editor.py) | `/StructTreeRoot` & `/ParentTree` traversal, `MCID` stream mapping, reading order preservation, accessible paragraph/textbox/image+`/Alt` edits, strict malformed-tree refusal, honest before/after validator (`pdfUaClaimed: false`) | `inspect_structure_tree`, `validate_tagged_consistency`, `replace_tagged_paragraph_bytes`, `insert_tagged_textbox_bytes`, `insert_tagged_image_bytes` |
| [session_manager.py](../../engine/workpaper_engine/native_editor/session_manager.py) | Multi-level in-memory `EditSession` undo/redo stacks + safe publication preserving provenance & accounting session state | `EditSession` |
| [api.py](../../engine/workpaper_engine/native_editor/api.py) | CLI command handlers wired into `cli.py`, preview ID canonical hashing, accounting evidence impact analyzer, side-by-side PNG preview + diff generation, byte-level provenance, approved-root enforcement | `native_edit_{inspect,inspect_fonts,inspect_accessibility,preview,apply,compare}` |
| [verifier.py](../../engine/workpaper_engine/native_editor/verifier.py) | Post-edit verification guards: unchanged other pages (stream + pixels), PDFium and Poppler dual-reader text check, visible-ink and pre-edit occlusion checks | `verify_other_pages_unchanged`, `verify_text_present_dual_readers`, `verify_paragraph_visible_before_edit`, `verify_region_has_ink`, `verify_edit_result` |

### 2.2 Desktop Electron UI & IPC Layer

- **Shared Types:** [native-editor.ts](../../app/src/shared/native-editor.ts) defines canonical DTOs for page models, edit operations, preview responses, and tool modes (`select`, `paragraph`, `textbox`, `image`, `shape`).
- **Main Process Bridge:** [native-editor.ts](../../app/src/main/native-editor.ts) registers `nativeEditor:*` IPC channels (`choosePdf`, `inspect`, `inspectFonts`, `inspectAccessibility`, `preview`, `apply`, `continueCopy`, `compare`, `chooseImage`, `cancelPreview`, `close`, `handoffList`, `handoffResolve`) behind strict Zod validation, `bigint` inode identity pinning, approved-root verification, and save-dialog destination gating (`showSaveDialog`, copy-only write).
- **Preload Exposure:** [preload/index.ts](../../app/src/preload/index.ts) exposes typed `window.wpt.nativeEditor*` methods.
- **Renderer Workspace:** Integrated cleanly into existing `App.tsx` as the review row's **Edit PDF** button. It opens the open document itself (`openOriginal` with `inDocument`); `apply` with `toDocument` writes a private version beside the document, tracked by [document-edits.ts](../../app/src/main/document-edits.ts), and `replaceSourceFile` in `session.ts` swaps it in as one undoable step:
  - [NativeEditorToolbar.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorToolbar.tsx)
  - [NativeEditorInspector.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorInspector.tsx)
  - [NativeEditorWorkspace.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorWorkspace.tsx)
  - Supports multi-level undo/redo (`Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z`), zoom-aware overlay selection handles, inline paragraph editor, rich text box creator, PNG/JPEG/shape insertion, alignment/z-order, font substitution prompt, accessibility panel, before/after comparison view, and evidence-impact warnings.

### 2.3 Public MCP Integration Layer

- [mcp/native-editor.ts](../../app/src/mcp/native-editor.ts) wired into [mcp/server.ts](../../app/src/mcp/server.ts) exposes 12 tools under the `pdf` tool group:
  - Read-only inspection: `pdf_inspect_editable_content`, `pdf_inspect_fonts`, `pdf_inspect_accessibility_structure`, `pdf_compare_edited_copy`
  - Two-phase preview/apply pairs: `pdf_preview_paragraph_edit` / `pdf_apply_paragraph_edit`, `pdf_preview_insert_text_box` / `pdf_apply_insert_text_box`, `pdf_preview_insert_object` / `pdf_apply_insert_object`
  - Human-approval handoff queue: `pdf_handoff_propose`, `pdf_handoff_list`
- **Security Controls:**
  - Enforces `resolveApprovedReadFile` and `resolveApprovedOutputPath` (including pinned image-asset SHA-256 digests and live approved-root re-verification in both Node and Python).
  - Refuses direct writes while the desktop live binder endpoint is active (`assertNoActiveLiveEndpoint()`).
  - Rejects stale revisions across processes using `sha256FileSync` + device/inode identity checks.
  - Issues single-use server-held random `previewId` values (`mcpprev_<uuid>`, 15-min TTL) consumed before executing `apply`, requiring `userConfirmed: true`.
  - Refuses direct MCP apply when `invalidatedLinkCount > 0` (`EVIDENCE_APPROVAL_REQUIRED`); those edits must be queued via `pdf_handoff_propose` and approved in the desktop app after reviewing the fresh preview.
  - Recursively strips all base64 preview images (`*PngDataUrl`, `dataUrl`, `data:image/*`) and internal tracebacks from MCP text responses.
