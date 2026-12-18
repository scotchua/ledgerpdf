# License Inventory — Delivery Preparation Branch

All dependencies used by `gemini/pdf-delivery-prep` are existing, free, appropriately licensed redistributable components. **Zero paid SDKs, zero commercial licenses, zero AGPL (`PyMuPDF`/`fitz`/`MuPDF`) dependencies were added.**

| Package | Version | License | Role in Delivery Prep |
|---|---|---|---|
| `pikepdf` | `10.11.0` | MPL-2.0 (bundles qpdf, Apache-2.0) | PDF parsing, content stream excision, PDF/A-2b, XFDF, tags |
| `pypdfium2` | `5.12.1` | BSD-3-Clause / Apache-2.0 | Independent text extraction, rendering, bounding boxes |
| `pypdf` | `7.3.1` | BSD-3-Clause | Fallback independent text extraction |
| `pdfplumber` | `0.11.10` | MIT | Existing approved engine dependency (unchanged) |
| `cryptography` | `51.0.1` | Apache-2.0 / BSD-3-Clause | SIG-01 CMS/X.509 verification & SIG-02 ephemeral RSA-2048 signing |
| `lxml` | `6.1.1` | BSD-3-Clause | Strictly offline XFDF XML parsing (`no_network=True`, `resolve_entities=False`) |
| `Pillow` | `12.3.0` | HPND | ICC sRGB profile generation (`ImageCms.createProfile("sRGB")`) & pixel verification |
| `numpy` | `2.5.1` | BSD-3-Clause | Pixel-diff verification outside redaction boxes |
| `reportlab` | `5.0.0` | BSD-3-Clause | Synthetic test fixture generation only |
| `LiberationSans-Regular.ttf` | bundled | SIL OFL 1.1 | Existing bundled font for embedded-font test fixtures |

Note: `engine/requirements.lock` and `app/package-lock.json` were left completely untouched.
