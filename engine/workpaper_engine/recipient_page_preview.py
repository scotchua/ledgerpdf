"""One recipient-page preview, rendered from the real flattened export.

The preview is the page a recipient would see at one physical position of the
outgoing PDF. It is produced by running the ordinary flattened exporter into a
private temporary directory and rendering that file with PDFium. No marks,
index pages or links are re-created here, so the preview cannot drift from the
export.

Public contract (see app/src/shared/recipient-page-preview.ts):

    {"cmd": "recipient_page_preview", "binder": <export plan>, "page": 1,
     "max_edge": 1200}

`page` is the 1-based physical page of the outgoing PDF. Binder pages come
first, then any printable-index pages. An ordinary (unindexed) plan has no page
cap beyond the pages the outgoing PDF holds. The printable-index limits (5,000
binder pages and 64 appendix pages) apply to indexed plans only. The page is
rendered with PDFium's normal page render (white paper, annotations and
initialised forms) at a scale chosen so its long edge fits `max_edge`.
The reply carries only page numbers, the
page kind, the raster size and the PNG. No PDF bytes, paths, labels, user text
or parser diagnostics leave this module: every failure is a fixed
RECIPIENT_PREVIEW_<CODE> message.

Source identity. Every source that contributes a page must carry the raw-byte
SHA-256 the caller already holds, in `source_fingerprints` (the `fingerprint`
returned by the `probe` command, which binder import and open also supply). The
preview never computes a digest from the current path, because a file replaced
since the plan was made would then match its own fresh digest. The real exporter
checks each identity before and after it writes, so a changed source is refused
as SOURCE_CHANGED. A missing or empty identity is refused first as
SOURCE_IDENTITY_REQUIRED, and a malformed one as INVALID_BINDER, so no picture
is produced. Export the same bound plan afterwards: its `source_fingerprints`
are what make that export refuse a replaced file as well.

The binder plan is copied through an allowlist. A destination, output guard,
embedded session or any other field outside the export plan is ignored, the
engine chooses its own output inside its private directory, and the export is
always flattened.
"""
from __future__ import annotations

import base64
import math
from io import BytesIO
from pathlib import Path
import re
import tempfile

import pikepdf
import pypdfium2 as pdfium
from PIL import Image

from . import session_store
from .binder import export_binder
from .bookmark_index import MAX_BINDER_PAGES, MAX_INDEX_PAGES
from .compare_pages import _geometry, _verify_pdfium
from .pdf_snapshot import MAX_SOURCE_BYTES


DEFAULT_MAX_EDGE = 1200
MIN_MAX_EDGE = 256
MAX_MAX_EDGE = 1600
MAX_PNG_BYTES = 2 * 1024 * 1024
# Raster sizes tried when a busy page encodes above the byte limit. Each step is
# a fixed fraction of the previous one, so the same page always lands on the
# same size.
SHRINK_FACTOR = 0.8
MIN_SHRUNK_EDGE = 64
MAX_SHRINK_STEPS = 12
# Largest displayed page side PDFium is asked to open, in points.
MAX_PAGE_POINTS = 20_000
# Representable scale steps tried when rounding would allocate one pixel over.
MAX_SCALE_STEPS = 8

COMMAND_KEYS = frozenset({"cmd", "binder", "page", "max_edge"})
# Everything the exporter reads for a flattened recipient copy. `output`,
# `output_guard` and `session` are deliberately absent.
PLAN_KEYS = ("sources", "graphicAssets", "source_fingerprints", "pages",
             "bookmark_index_preview_id", "bookmarks", "links", "annotations")

# The digest the probe reports: lowercase hex of the raw source bytes.
_SHA256 = re.compile(r"[0-9a-f]{64}")

MESSAGES = {
    "INVALID_REQUEST": "The preview request is not valid.",
    "INVALID_PAGE": "Choose a physical page as a whole number of 1 or more.",
    "INVALID_MAX_EDGE": "The image size must be a whole number from 256 to 1600.",
    "INVALID_BINDER": "The binder export plan is not valid for a recipient preview.",
    "PAGE_OUT_OF_RANGE": "The page is past the end of the outgoing PDF. Choose an existing physical page.",
    "SOURCE_IDENTITY_REQUIRED": (
        "Every source needs its SHA-256 identity. Probe each source and keep its "
        "fingerprint in the export plan's source_fingerprints, then preview and "
        "export that same plan."),
    "SOURCE_CHANGED": "A source file changed since it was imported. Reload it and preview again.",
    "SOURCE_UNAVAILABLE": "A source file is missing or cannot be read.",
    "SOURCE_UNSUPPORTED": "A source file is damaged, protected or not supported.",
    "INDEX_STALE": "The printable index preview is stale. Preview the current index again.",
    "INDEX_INVALID": "The printable index cannot be prepared for this binder.",
    "EXPORT_FAILED": "The recipient PDF could not be prepared.",
    "OUTPUT_INVALID": "The prepared recipient PDF did not pass validation.",
    "TOO_LARGE": "The prepared recipient PDF or page image exceeds the preview size limit.",
    "RENDER_FAILED": "The selected page could not be rendered reliably.",
}

# bookmark_index.py and binder.py raise these for a bad or stale printable
# index. They are matched by prefix only to choose a fixed public code.
_STALE_PREFIXES = ("The workpaper index preview is stale",
                   "The assembled binder page count changed after index preview")
_INDEX_PREFIXES = ("A printable index requires", "Index preview needs",
                   "A printable workpaper index needs", "Source fingerprints are required",
                   "Physical page ", "Index row ", "The printable index exceeds",
                   "The workpaper bookmark tree", "A distinct workpaper index",
                   "An index row", "An index character", "Unique workpaper index",
                   "Rendered index page count differs")


class RecipientPreviewRefusal(ValueError):
    """A refusal whose whole text is fixed and safe to show."""

    recipient_preview_public = True

    def __init__(self, code: str):
        self.code = code
        super().__init__(f"RECIPIENT_PREVIEW_{code}: {MESSAGES[code]}")


def _request(command: dict) -> tuple[int, int, dict]:
    if not isinstance(command, dict) or set(command) - COMMAND_KEYS:
        raise RecipientPreviewRefusal("INVALID_REQUEST")
    page = command.get("page")
    if type(page) is not int or page < 1:
        raise RecipientPreviewRefusal("INVALID_PAGE")
    max_edge = command.get("max_edge", DEFAULT_MAX_EDGE)
    if type(max_edge) is not int or not MIN_MAX_EDGE <= max_edge <= MAX_MAX_EDGE:
        raise RecipientPreviewRefusal("INVALID_MAX_EDGE")
    binder = command.get("binder")
    if not isinstance(binder, dict):
        raise RecipientPreviewRefusal("INVALID_BINDER")
    spec = {key: binder[key] for key in PLAN_KEYS if key in binder}
    pages, sources = spec.get("pages"), spec.get("sources")
    # The printable-index page cap bounds indexed plans only. An ordinary
    # export has no such limit, so neither does its preview.
    indexed = "bookmark_index_preview_id" in spec
    if (not isinstance(pages, list) or not pages or
            (indexed and len(pages) > MAX_BINDER_PAGES) or
            not all(isinstance(entry, dict) for entry in pages) or
            not isinstance(sources, dict) or not sources or
            not all(isinstance(key, str) and isinstance(value, str) and value
                    for key, value in sources.items())):
        raise RecipientPreviewRefusal("INVALID_BINDER")
    fingerprints = spec.get("source_fingerprints", {})
    if not isinstance(fingerprints, dict) or not all(
            key in sources and isinstance(value, dict) and
            isinstance(value.get("sha256"), (str, type(None)))
            for key, value in fingerprints.items()):
        raise RecipientPreviewRefusal("INVALID_BINDER")
    # Every source that contributes a page needs the raw-byte identity the
    # caller already holds (the `fingerprint` of the engine probe). It is never
    # computed here from the current path: the export would then compare the
    # file with its own fresh digest and could not notice a replacement.
    contributing = set()
    for entry in pages:
        name = entry.get("source")
        if not isinstance(name, str) or name not in sources:
            raise RecipientPreviewRefusal("INVALID_BINDER")
        contributing.add(name)
    incomplete = False
    for key, value in fingerprints.items():
        digest = value.get("sha256")
        if digest is None or digest == "":
            # An empty entry would also make the exporter report a change.
            incomplete = True
        elif not _SHA256.fullmatch(digest):
            raise RecipientPreviewRefusal("INVALID_BINDER")
    if incomplete or not contributing <= set(fingerprints):
        raise RecipientPreviewRefusal("SOURCE_IDENTITY_REQUIRED")
    token = spec.get("bookmark_index_preview_id")
    if "bookmark_index_preview_id" in spec and not isinstance(token, str):
        raise RecipientPreviewRefusal("INVALID_BINDER")
    # Page selection that is already out of range needs no export at all.
    if not indexed and page > len(pages):
        raise RecipientPreviewRefusal("PAGE_OUT_OF_RANGE")
    return page, max_edge, spec


def _export_refusal(exc: Exception, indexed: bool) -> RecipientPreviewRefusal:
    message = str(exc)
    if message.startswith("source changed"):
        return RecipientPreviewRefusal("SOURCE_CHANGED")
    if isinstance(exc, ValueError) and indexed:
        if message.startswith(_STALE_PREFIXES):
            return RecipientPreviewRefusal("INDEX_STALE")
        if message.startswith(_INDEX_PREFIXES):
            return RecipientPreviewRefusal("INDEX_INVALID")
    if isinstance(exc, (FileNotFoundError, PermissionError, NotADirectoryError, IsADirectoryError)):
        return RecipientPreviewRefusal("SOURCE_UNAVAILABLE")
    if isinstance(exc, pikepdf.PdfError):
        return RecipientPreviewRefusal("SOURCE_UNSUPPORTED")
    return RecipientPreviewRefusal("EXPORT_FAILED")


def _check_output(path: Path, expected_pages: int) -> tuple[bytes, pikepdf.Pdf]:
    """Read the generated PDF back and prove it is a flattened recipient copy."""
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise RecipientPreviewRefusal("TOO_LARGE")
    data = path.read_bytes()
    pdf = pikepdf.open(BytesIO(data))
    try:
        if (pdf.is_encrypted or len(pdf.pages) != expected_pages or
                not bool(pdf.Root.get(session_store.WPT_FLATTENED, False)) or
                session_store.read_session(pdf)["found"] is not False or
                list(pdf.check_pdf_syntax())):
            raise RecipientPreviewRefusal("OUTPUT_INVALID")
        for page in pdf.pages:
            for annotation in page.obj.get("/Annots", []):
                # Flattened marks are page content. Internal navigation links
                # keep a tiny ownership marker, but any other editable mark
                # would mean the exporter did not honour flattened semantics.
                if (isinstance(annotation, pikepdf.Dictionary) and
                        session_store.WPT_DATA in annotation and
                        annotation.get(pikepdf.Name.Subtype) != pikepdf.Name.Link):
                    raise RecipientPreviewRefusal("OUTPUT_INVALID")
    except BaseException:
        pdf.close()
        raise
    return data, pdf


def _png(image: Image.Image) -> bytes:
    stream = BytesIO()
    image.save(stream, format="PNG", optimize=True)
    return stream.getvalue()


def _check_png(png: bytes, size: tuple[int, int]) -> None:
    with Image.open(BytesIO(png)) as decoded:
        decoded.load()
        if decoded.format != "PNG" or decoded.mode != "RGB" or decoded.size != size:
            raise RecipientPreviewRefusal("OUTPUT_INVALID")


def _fit_scale(width_pt: float, height_pt: float, edge: int) -> float:
    """Scale that puts the displayed page's long edge at `edge` pixels.

    The scale is the plain long-edge ratio, so a page whose long side already
    measures `edge` points renders at exactly native scale. PDFium sizes its
    bitmap as the ceiling of each side times the scale, and floating-point
    rounding can push the ceiling one pixel past the cap. Only then is the
    scale lowered, one representable step at a time, until the bitmap fits.
    Nothing is allocated until the size is known to be within the cap.
    """
    scale = edge / max(width_pt, height_pt)
    for _ in range(MAX_SCALE_STEPS):
        if max(math.ceil(width_pt * scale), math.ceil(height_pt * scale)) <= edge:
            return scale
        scale = math.nextafter(scale, 0.0)
    raise RecipientPreviewRefusal("RENDER_FAILED")


def _render(data: bytes, index: int, edge: int) -> Image.Image:
    """The page as ordinary PDFium shows it: white paper, annotations, forms.

    This is PDFium's normal page render of the exported file, with the form
    environment initialised before the page loads so widget appearances are
    drawn as a reader draws them. The displayed width and height used to pick
    the scale are the render reader's own.
    """
    with pdfium.PdfDocument(data) as doc:
        doc.init_forms()
        page = doc[index]
        try:
            width_pt, height_pt = page.get_size()
            if (not math.isfinite(width_pt) or not math.isfinite(height_pt) or
                    width_pt <= 0 or height_pt <= 0 or
                    max(width_pt, height_pt) > MAX_PAGE_POINTS):
                raise RecipientPreviewRefusal("RENDER_FAILED")
            scale = _fit_scale(width_pt, height_pt, edge)
            bitmap = page.render(scale=scale, may_draw_forms=True, draw_annots=True,
                                 fill_color=(255, 255, 255, 255))
            try:
                return bitmap.to_pil().convert("RGB").copy()
            finally:
                bitmap.close()
        finally:
            page.close()


def _raster(data: bytes, index: int, edge: int) -> tuple[bytes, tuple[int, int]]:
    """Render the displayed page with its long edge at `edge` pixels.

    Tiny pages scale up and huge pages scale down to the same bounded frame. A
    page whose encoding is over the byte limit is rendered again at a smaller
    long edge.
    """
    for _ in range(MAX_SHRINK_STEPS + 1):
        flat = _render(data, index, edge)
        if min(flat.size) < 1 or max(flat.size) > edge:
            raise RecipientPreviewRefusal("RENDER_FAILED")
        png = _png(flat)
        if len(png) <= MAX_PNG_BYTES:
            _check_png(png, flat.size)
            return png, flat.size
        edge = math.floor(edge * SHRINK_FACTOR)
        if edge < MIN_SHRUNK_EDGE:
            break
    raise RecipientPreviewRefusal("TOO_LARGE")


def _preview(page: int, max_edge: int, spec: dict) -> dict:
    binder_pages = len(spec["pages"])
    indexed = "bookmark_index_preview_id" in spec
    phase = "export"
    with tempfile.TemporaryDirectory(prefix="ledgerpdf-recipient-preview-") as work:
        output = Path(work) / "recipient-preview.pdf"
        try:
            exported = export_binder({**spec, "flatten": True, "output": str(output)})
            phase = "validate"
            index_pages = exported.get("bookmark_index_pages", 0) if indexed else 0
            total = binder_pages + index_pages
            if (type(index_pages) is not int or index_pages < (1 if indexed else 0) or
                    index_pages > MAX_INDEX_PAGES or
                    exported.get("flattened") is not True or exported.get("pages") != total):
                raise RecipientPreviewRefusal("OUTPUT_INVALID")
            if page > total:
                raise RecipientPreviewRefusal("PAGE_OUT_OF_RANGE")
            data, pdf = _check_output(output, total)
            try:
                phase = "render"
                geometry, geom = _geometry(pdf.pages[page - 1])
            finally:
                pdf.close()
            _verify_pdfium(data, total, page - 1, geometry, geom)
            png, (width, height) = _raster(data, page - 1, max_edge)
        except RecipientPreviewRefusal:
            raise
        except Exception as exc:  # noqa: BLE001 - private diagnostics stop here
            if phase == "export":
                raise _export_refusal(exc, indexed) from None
            if phase == "validate":
                raise RecipientPreviewRefusal("OUTPUT_INVALID") from None
            raise RecipientPreviewRefusal("RENDER_FAILED") from None
    return {
        "page": page,
        "page_count": total,
        "binder_page_count": binder_pages,
        "index_page_count": index_pages,
        "page_kind": "binder" if page <= binder_pages else "index",
        "width_px": width,
        "height_px": height,
        "png_base64": base64.b64encode(png).decode("ascii"),
    }


def recipient_page_preview(command: dict) -> dict:
    page, max_edge, spec = _request(command)
    try:
        return _preview(page, max_edge, spec)
    except RecipientPreviewRefusal:
        raise
    except Exception:  # noqa: BLE001 - nothing private may escape
        raise RecipientPreviewRefusal("EXPORT_FAILED") from None
