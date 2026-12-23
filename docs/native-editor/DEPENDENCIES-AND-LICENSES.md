# Dependency & License Inventory

All capabilities added on branch `gemini/native-editor-repairs` (rooted from `gemini/advanced-native-pdf-editor`) were implemented directly on top of LedgerPDF's **existing locked dependencies** and bundled fonts.

## 1. Net New Package Additions

- **Python packages added to `engine/requirements.txt` / `engine/requirements.lock`:** **0**
- **Node/npm packages added to `app/package.json`:** **0**
- **Paid SDKs / cloud APIs / proprietary binaries:** **0**
- **AGPL dependencies (e.g., MuPDF / PyMuPDF):** **0** (LICENSE GUARD preserved intact)

## 2. Engine & App Dependencies Exercised

| Component | Version / Source | License | Usage in Native Editor | Compatibility w/ GPL-3.0-or-later |
|---|---|---|---|---|
| `pikepdf` (+ `qpdf`) | `>=10.10` (`requirements.lock`) | MPL-2.0 / Apache-2.0 | PDF object inspection, content stream parse/unparse, XObject/Font/StructTree mutations | Compatible |
| `pypdfium2` | `>=4` (`requirements.lock`) | BSD-3 / Apache-2.0 | Independent glyph/text extraction, before/after pixel rendering, unauthorized-pixel verification | Compatible |
| `pypdf` | `>=4` (`requirements.lock`) | BSD-3-Clause | Independent pure-Python PDF structure & text extraction verification | Compatible |
| `Pillow` | `>=10` (`requirements.lock`) | HPND | PNG RGBA/alpha `/SMask` splitting, JPEG raw stream metadata & dimensions, preview diff images | Compatible |
| `numpy` | `>=1.26` (`requirements.lock`) | BSD | Fast per-pixel diff containment verification | Compatible |
| `reportlab` | `>=4` (`requirements.lock`) | BSD-3-Clause | Deterministic validation test corpus generation | Compatible (test/validation only) |
| `Liberation Sans` (Regular, Bold, Italic, BoldItalic) | Bundled via `pdfjs-dist` (`app/node_modules/pdfjs-dist/standard_fonts/LiberationSans-*.ttf`; dev-tree path, see `DEF-13`) | SIL OFL 1.1 | Verified TrueType subset extension & editable text boxes; `OS/2 fsType = 0x0000` (Installable) | Compatible |
| `Bitstream Vera Sans` (Regular, Bold, Oblique, BoldOblique) | Bundled via `reportlab` (`reportlab/fonts/Vera*.ttf`) inside `engine/.venv` | Bitstream Vera License | Allowlisted explicit user-approved font substitution & textbox fallback (`get_bundled_font_face`); note raw `OS/2 fsType = 0x0004` is permitted exclusively for this bundled open-source face (`Vera License` grants free derivative/embedding/distribution rights), while third-party `0x0004` faces are refused (`FONT_LICENSE_PREVIEW_PRINT`) | Compatible |
| `Poppler` (`pdftotext`, `pdftoppm`) | Host test CLI tool (not bundled/linked in runtime) | GPL-2.0+ | Independent external reader verification in tests & Phase 11 lab | Test-only external CLI |
| Apple `Quartz` (`PyObjC`) | `pyobjc-framework-*` (`sys_platform == "darwin"`) | MIT (wrapper) / System | Validation lab macOS PDF generation & CoreGraphics cross-reader verification | Darwin validation/optional only; core engine runs cross-platform without Quartz |

## 3. Font Licensing Enforcement

- `TrueTypeFace._parse_os2_license()` inspects the SFNT `OS/2` table `fsType` bitfield before performing any subset extension:
  - `0x0002` (Restricted License embedding) -> `FONT_LICENSE_RESTRICTED` refusal
  - `0x0100` (No subsetting bit set) -> `FONT_LICENSE_NO_SUBSETTING` refusal
  - `0x0200` (Bitmap embedding only) -> `FONT_LICENSE_BITMAP_ONLY` refusal
  - `0x0004` (Preview & Print embedding) -> `FONT_LICENSE_PREVIEW_PRINT` refusal for edit / subset extension unless explicit user-approved font substitution is chosen (`get_bundled_font_face()` exempts only the bundled permissive open-source ReportLab `Bitstream Vera Sans` faces).
  - Installable (`0x0000`) or Editable (`0x0008`) without `0x0002`/`0x0100`/`0x0200`/`0x0004` restrictions -> permitted when matching a verified reference resource or explicit user substitution is approved.
