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
| [api.py](../../engine/workpaper_engine/native_editor/api.py) | CLI command handlers wired into `cli.py`, preview ID canonical hashing, accounting evidence impact analyzer, side-by-side PNG preview + diff generation, byte-level provenance | `native_edit_{inspect,inspect_fonts,inspect_accessibility,preview,apply,compare}` |

### 2.2 Desktop Electron UI & IPC Layer

- **Shared Types:** [native-editor.ts](../../app/src/shared/native-editor.ts) defines canonical DTOs for page models, edit operations, preview responses, and tool modes (`select`, `paragraph`, `textbox`, `image`, `shape`).
- **Main Process Bridge:** [native-editor.ts](../../app/src/main/native-editor.ts) registers `workpaper:native-edit-*` IPC channels (`inspect`, `inspect-fonts`, `inspect-accessibility`, `preview`, `apply`, `compare`, `choose-image`, `cancel-preview`) behind strict Zod validation, `bigint` inode identity pinning, and save-dialog destination gating (`showSaveDialog`, copy-only write).
- **Preload Exposure:** [preload/index.ts](../../app/src/preload/index.ts) exposes typed `window.wpt.nativeEdit*` methods.
- **Renderer Workspace:** Integrated cleanly into existing `App.tsx` via `PdfToolsMenu` ("Edit PDF (Native Workspace)…"):
  - [NativeEditorToolbar.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorToolbar.tsx)
  - [NativeEditorInspector.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorInspector.tsx)
  - [NativeEditorWorkspace.tsx](../../app/src/renderer/src/components/NativeEditor/NativeEditorWorkspace.tsx)
  - Supports multi-level undo/redo (`Cmd/Ctrl+Z`, `Cmd/Ctrl+Shift+Z`), zoom-aware overlay selection handles, inline paragraph editor, rich text box creator, PNG/JPEG/shape insertion, alignment/z-order, font substitution prompt, accessibility panel, before/after comparison view, and evidence-impact warnings.

### 2.3 Public MCP Integration Layer

- [mcp/native-editor.ts](../../app/src/mcp/native-editor.ts) wired into [mcp/server.ts](../../app/src/mcp/server.ts) exposes 10 tools under the `pdf` tool group:
  - Read-only inspection: `pdf_inspect_editable_content`, `pdf_inspect_fonts`, `pdf_inspect_accessibility_structure`, `pdf_compare_edited_copy`
  - Two-phase preview/apply pairs: `pdf_preview_paragraph_edit` / `pdf_apply_paragraph_edit`, `pdf_preview_insert_text_box` / `pdf_apply_insert_text_box`, `pdf_preview_insert_object` / `pdf_apply_insert_object`
- **Security Controls:**
  - Enforces `resolveEditCopyPdf`, `resolveAllowedPath` (including pinned image-asset SHA-256 digests), and `resolveNewEditCopyPdf` (never overwrites existing files or source).
  - Refuses while desktop live binder endpoint is active (`assertNoActiveLiveEndpoint()`).
  - Rejects stale revisions across processes using `sha256FileSync` + device/inode identity checks.
  - Requires caller-asserted `userApproved: true` AND exact `approvalBinding = sha256(expectedSha256 + ":" + previewId + ":" + canonicalOpsDigest + ":" + canonicalOutputPath)` on every `apply` call (and preview returns `canonicalOutputPath` + `approvalBinding` context cleanly). Note: this cryptographically binds `apply` to one exact source SHA, preview, operation payload, and canonical destination; human confirmation is governed by the MCP host's tool-approval UX rather than an out-of-band server secret.
  - Recursively strips all base64 preview images (`*PngDataUrl`, `dataUrl`, `data:image/*`) and internal tracebacks from MCP text responses.
