# Known Limitations & Explicit Refusal Boundaries

LedgerPDF refuses unsupported constructs with typed `NativeEditRefusal` codes rather than silently rasterizing pages, corrupting PDF structure, or overwriting financial figures.

## 1. Unsupported Document & Text Constructs (Refused Safely)

- **Encrypted / password-protected PDFs:** Refused (`UNSUPPORTED_ENCRYPTED`) prior to inspection or mutation.
- **Digitally signed PDFs (ByteRange signatures, including direct `/V` dicts):** Refused (`UNSUPPORTED_SIGNED`) via `has_signed_field` to avoid invalidating cryptographic signatures.
- **XFA / Dynamic XML Forms:** Refused (`XFA_UNSUPPORTED`).
- **Text inside Nested Form XObjects:** Inspected cleanly with `occurrence_path` tracking, but paragraph reflow inside shared Form XObjects is refused (`UNSUPPORTED_FORM_XOBJECT`) to prevent mutating external or shared form templates silently.
- **ActualText spans (`BDC` `/ActualText`):** Refused on both tagged and untagged paths (`PARAGRAPH_UNEDITABLE` / `TAGGED_ACTUAL_TEXT_CONFLICT`) so copy/search cannot silently retain stale replacement text.
- **Clipped or occluded paragraphs:** Expanding past a clipping rectangle or editing inside a non-rectangular clip is refused (`PARAGRAPH_CLIPPED`); editing text with zero visible contrasting ink before the edit (such as white-boxed text) is refused (`PARAGRAPH_OCCLUDED`).
- **Growing text:** A one-line paragraph grows sideways, up to the page margin, while the space beside it is empty. A paragraph of several lines keeps its width and wraps again. Shadings and inline images prevent sideways growth. Under an open page transform, they also prevent downward expansion (`PARAGRAPH_COLLISION`) because the editor cannot establish clear space around them.
- **Paragraphs read as one:** Paragraphs that sit close together, often under a heading, can open as one. In PDFs printed from a browser, you cannot edit justified text or paragraphs with uneven line spacing (`PARAGRAPH_UNEDITABLE`). Two-line blocks keep their line break because a label and an address can look like a wrapped sentence. Longer blocks keep their breaks unless every line appears to run on into the next. Removing a protected break is refused. Only lines containing text count toward the required breaks. Check longer blocks where a separate text starts with a lowercase letter. In other PDFs, saving an edit runs such paragraphs together and wraps them again.
- **Paint order:** Edits under an open page transform are refused (`PARAGRAPH_UNEDITABLE`) if the replacement cannot be written in the original reading and drawing order. When a paragraph spans separate text objects under that transform, a filled shape, stroke, or image XObject painted between them can cause a collision refusal (`PARAGRAPH_COLLISION`). Text that stays inside the clear interior of a rectangular outline can be edited.
- **Browser header and footer artifacts:** Browser-added text, such as the date in the page header, uses tight clipping rectangles. A replacement that extends past the clip is refused (`PARAGRAPH_CLIPPED`).
- **Tagged paragraphs in several pieces:** A tagged paragraph made of more than one marked piece, such as a browser page with a bold word inside a sentence, is refused (`TAGGED_MULTI_MCID_UNSUPPORTED`). Its one-piece neighbors can be edited.
- **Soft masks and blend modes:** Text and existing images drawn through a soft mask or a blend mode other than Normal are refused (`PARAGRAPH_UNEDITABLE` / `UNSUPPORTED_NATIVE_IMAGE_TRANSFORM`), because the edited copy would lose the effect.
- **Damaged working binder sessions:** PDFs carrying an embedded binder session that is corrupt, mismatched in geometry, or has stale links are refused for editing (`DAMAGED_BINDER_SESSION`).
- **Complex native image transforms:** Pure translation of native images preserves orientation, mirroring, opacity, and rectangular clips; non-rectangular clips or non-translation transforms on rotated/mirrored/clipped native images are refused (`UNSUPPORTED_NATIVE_IMAGE_TRANSFORM`).
- **Post-edit verification failures:** Operations that alter another page (`UNAUTHORIZED_OTHER_PAGE_CHANGE`), fail PDFium/Poppler text readback (`TEXT_VERIFICATION_FAILED`), or resolve outside approved folders (`PATH_OUTSIDE_ROOT`) are refused with no output written.
- **Corrupt / truncated PDF streams:** Refused (`CORRUPT_PDF` / `CORRUPT_CONTENT_STREAM`) with zero output mutation.

## 2. Fonts & Subset Extension Boundaries

- **New characters come from the same font when it is installed:** A subset embedded in the PDF is extended from the matching font on this computer. The name must agree, and every glyph the PDF uses, including ligatures, must have the same advance and outline as the installed font's. For CFF, the PDF's recorded advances must also agree within rounding. TrueType (`glyf`) and CFF fonts (Type1C, CIDFontType0C and OpenType) are supported, from `.ttf`, `.otf`, `.ttc` and `.otc` files.
- **Without that font, the edit asks first:** The preview is refused (`FONT_GLYPH_UNAVAILABLE`) and the window names the characters and offers Liberation Sans or Bitstream Vera Sans. A yes covers that one edit and only the characters the original font lacks. If the original font cannot be reused at all, the question says all of that text would change font. Text typed into a substitute from an earlier LedgerPDF save without the original font name asks again. Unchanged characters keep their existing font. An agent must ask the person before it sends `approvedSubstitution`.
- **License-restricted fonts:** Fonts whose TrueType or OpenType CFF `OS/2 fsType` indicates Restricted License (`0x0002`), No Subsetting (`0x0100`), Bitmap-Only (`0x0200`), or Preview & Print (`0x0004`) are refused for editable subset extension (`FONT_LICENSE_RESTRICTED`, `FONT_LICENSE_NO_SUBSETTING`, `FONT_LICENSE_BITMAP_ONLY`, `FONT_LICENSE_PREVIEW_PRINT`), requiring explicit user-approved substitution.
- **Fonts that are not extended:** Type 3 fonts and CFF fonts without `/ToUnicode` or a standard encoding stay read-only. CFF fonts with unusual scaling or accents built from two glyphs (`seac`) can be edited with the characters they already have, and any other character asks first. Installed CFF fonts that exceed the charstring work or outline memory limit may also require substitution. If a font can't be read at all (damaged, over 8 MB, or with its own code table), every edit to its text asks first, and a yes puts all of the edited text in the similar font.

## 3. Tagged PDF & Accessibility Disclaimer

- `validate_tagged_consistency()` verifies `/MarkInfo /Marked`, `/StructTreeRoot`, `/ParentTree` bijections, stream `MCID` pairing, reading-order continuity, and `/Figure /Alt` alternative text before and after edits.
- **Does NOT claim full PDF/UA certification (`pdfUaClaimed: false`):** Formal PDF/UA-1 / PDF/UA-2 compliance certification requires an external dedicated PDF/UA validator (e.g., veraPDF) outside this scope.
- **Malformed structure trees:** If a tagged PDF has mismatched `/ParentTree` entries or orphaned stream MCIDs prior to editing, structural edits are refused (`TAGGED_STRUCTURE_UNSAFE` / `CORRUPT_STRUCTURE_TREE`).

## 4. Retained Edit History vs Permanent Redaction

- Ordinary native editing (`Edit PDF (Native Workspace)…` and `pdf_apply_*` MCP tools) **may leave prior objects in PDF incremental history or unreferenced indirect objects**.
- Confidential removal MUST continue to use LedgerPDF's dedicated permanent redaction flow (`Redact a copy`), which permanently blacks out areas and purges underlying content streams.
- UI, IPC, and MCP payloads explicitly surface `retainedHistoryNotice` to preserve this distinction.

## 5. Desktop / Cross-Platform Environment Notes

- `app/scripts/verify-native-editor-ui.mjs` runs fast headless React SSR markup, ARIA role, undo-stack, and coordinate conversion checks (no Electron window). Real compiled hidden Chromium Electron UI acceptance tests are run by `app/scripts/verify-native-editor-desktop-workflow.cjs` with `WPT_DEV_SHOW_WINDOW='0'`; on headless Linux CI without an X11/Wayland display server, wrap Electron runs in `xvfb-run -a`.
- Apple `Quartz` verification in `tools/validation/` runs natively on macOS and skips gracefully on Windows and Linux where PDFium + Poppler remain primary validators.
