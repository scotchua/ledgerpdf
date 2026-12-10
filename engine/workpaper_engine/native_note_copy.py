"""Add one ordinary native sticky note to a separate copy of one PDF page.

The result is a plain visible /Text annotation (no /WPT_Kind, no /WPT_Data, no
private binder payload) that any PDF reader shows as a note and that
`source_comments` lists. It is NOT a workpaper mark: `binder_add_note` and
`binder_place_mark` keep exporting their own annotations through `binder.py`.

Reuses the engine's note appearance, rotation compensation and placement
geometry (`appearance.make_native_note`, `geometry`), the immutable source
snapshot (`pdf_snapshot`), the comment reader (`source_comments`) and the
exclusive publisher (`edit_copy_io.publish_new_pdf`). The source is never
written. `info`, `preview` and `apply` all rebuild and verify the same
candidate from the same pinned source bytes; `apply` then publishes it to a new
file. Coordinates are normalized to the page as displayed: x right, y DOWN, 0..1,
after the page's own /Rotate and CropBox, plus an optional extra clockwise
`binder_rotate` that a binder page instance adds on top. The selected point is
the center of the 24 pt note (the size native PDFKit reports, so its center and the
stored center agree); a note that would overhang the page is moved
inward (reported as `clamped`), never cut off.
"""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from hashlib import sha256
from io import BytesIO
import itertools
import json
import math
import re

import pikepdf
from pikepdf import Array, Name
import pypdfium2 as pdfium
from PIL import ImageChops

from . import appearance
from .appearance import NATIVE_NOTE_SIZE, _display_author
from .edit_copy_io import publish_new_pdf
from .geometry import user_to_visual
from .pdf_snapshot import MAX_SOURCE_BYTES, read_pdf_snapshot
from .source_comments import (MAX_ANNOTATIONS_PER_PAGE, MAX_SOURCE_PAGES, MAX_TEXT_BYTES,
                              _geometry, _raw_length, _read)

MAX_AUTHOR_CHARS = 120
MAX_CONTENTS_CHARS = 2_000
SHA256 = re.compile(r"[0-9a-f]{64}\Z")

# Bidi controls and C0/C1 controls never belong in a name or a note: they can
# reorder or hide neighbouring text in a comments list.
_BIDI = r"؜‎‏  ‪-‮⁦-⁩�"
_UNSAFE_AUTHOR = re.compile(r"[\u0000-\u001f\u007f-\u009f" + _BIDI + r"]")
_UNSAFE_CONTENTS = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f" + _BIDI + r"]")

# A copy that carries any of these cannot be rewritten safely or honestly.
UNSAFE_ROOT = {"/Perms", "/AA", "/Collection", "/AF", "/OCProperties", "/NeedsRendering", "/Legal"}
UNSAFE_ANNOTATIONS = {"/Movie", "/Screen", "/Sound", "/RichMedia", "/3D", "/FileAttachment"}
UNSAFE_ACTIONS = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/Rendition", "/Movie",
                  "/Sound", "/SetOCGState"}
UNSAFE_KEYS = ("/JS", "/JavaScript", "/ByteRange", "/EF", "/AA", "/OC", "/XFA", "/SigFlags")
UNSAFE_TYPES = {"/Sig", "/DocTimeStamp", "/EmbeddedFile", "/Filespec", "/OCG", "/OCMD"}
# Eligibility scan bounds: direct-container nesting depth and total children examined.
MAX_SCAN_DEPTH = 64
MAX_SCAN_WORK = 5_000_000


class NoteRefusal(ValueError):
    """Known, path-free refusal; the code is the only thing a caller needs."""

    def __init__(self, code, message):
        super().__init__(f"NOTE_{code}: {message}")


def _unsupported(message="Choose an ordinary, unencrypted, unsigned saved PDF."):
    raise NoteRefusal("UNSUPPORTED_PDF", message)


def _snapshot(path, expected):
    try:
        data, digest = read_pdf_snapshot(path, operation="Sticky note")
    except OSError:
        raise NoteRefusal("SOURCE_CHANGED", "The selected source is no longer available.") from None
    except ValueError:
        raise NoteRefusal("UNSUPPORTED_PDF", "Choose a readable ordinary PDF up to 128 MiB.") from None
    if expected is not None and digest != expected:
        raise NoteRefusal("SOURCE_CHANGED", "The source changed. Open the PDF again.")
    return data, digest


def _open(data):
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PdfError, pikepdf.PasswordError):
        _unsupported("Choose a readable, unencrypted ordinary PDF.")
    if pdf.is_encrypted:
        pdf.close()
        _unsupported("Encrypted PDFs cannot receive a note copy.")
    return pdf


def _name(value):
    return str(value) if isinstance(value, pikepdf.Name) else None


def _eligible(pdf):
    """Refuse documents a rewrite would damage or whose content is hidden or active."""
    if not 1 <= len(pdf.pages) <= MAX_SOURCE_PAGES:
        _unsupported("Choose a PDF with 1 to 5000 pages.")
    root = pdf.Root
    if UNSAFE_ROOT.intersection(root.keys()):
        _unsupported("Signed, layered or private PDFs cannot receive a note copy.")
    if len({page.obj.objgen for page in pdf.pages}) != len(pdf.pages):
        _unsupported("The PDF reuses a page object and cannot be changed reliably.")
    _scan_unsafe(pdf)


def _is_unsafe(obj):
    return (any(key in obj for key in UNSAFE_KEYS) or _name(obj.get("/Type")) in UNSAFE_TYPES or
            _name(obj.get("/S")) in UNSAFE_ACTIONS or _name(obj.get("/FT")) == "/Sig" or
            _name(obj.get("/Subtype")) in UNSAFE_ANNOTATIONS)


def _scan_unsafe(pdf):
    """Inspect the trailer and every indirect object, plus every direct dictionary and array nested in them.

    Direct containers (an action under /OpenAction or /A, an /AcroForm with /SigFlags) are reached from
    dictionaries, stream dictionaries and arrays alike. Indirect children are not followed from their
    referrers: each is scanned once, as its own top-level entry, so repeats and reference cycles cost
    nothing. Work is bounded; a stream's data is never read or decoded.
    """
    containers = (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)
    seen = set()
    work = 0
    tops = itertools.chain([pdf.trailer], pdf.objects)
    for top in tops:
        if not isinstance(top, containers):
            continue
        if top.objgen != (0, 0):
            if top.objgen in seen:
                continue
            seen.add(top.objgen)
        stack = [(top, 0)]
        work += 1
        if work > MAX_SCAN_WORK:
            _unsupported("The PDF is too large to inspect for notes.")
        while stack:
            obj, depth = stack.pop()
            if depth > MAX_SCAN_DEPTH:
                _unsupported("The PDF nests its objects too deeply to inspect.")
            if not isinstance(obj, pikepdf.Array) and _is_unsafe(obj):
                _unsupported("The PDF contains signatures, scripts, attachments, media or hidden layers.")
            for child in (obj if isinstance(obj, pikepdf.Array) else obj.values()):
                work += 1
                if work > MAX_SCAN_WORK:
                    _unsupported("The PDF is too large to inspect for notes.")
                if isinstance(child, containers) and child.objgen == (0, 0):
                    stack.append((child, depth + 1))


def _content_digests(page_obj):
    contents = page_obj.get("/Contents")
    if contents is None:
        return []
    streams = [contents] if isinstance(contents, pikepdf.Stream) else (
        list(contents) if isinstance(contents, pikepdf.Array) else None)
    if streams is None or any(not isinstance(stream, pikepdf.Stream) for stream in streams):
        _unsupported("A page has an unreadable content stream.")
    return [sha256(stream.read_raw_bytes()).digest() for stream in streams]


def _serialized(pdf, *, comparison=False):
    output = BytesIO()
    options = {} if comparison else {"compress_streams": False}
    pdf.save(output, static_id=comparison, deterministic_id=not comparison,
             object_stream_mode=pikepdf.ObjectStreamMode.disable, **options)
    if output.tell() > MAX_SOURCE_BYTES:
        _unsupported("The saved copy would exceed 128 MiB.")
    return output.getvalue()


def _text(value, label, limit, *, multiline):
    if not isinstance(value, str):
        raise NoteRefusal("INVALID_TEXT", f"Enter the {label}.")
    if multiline:
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    text = value.strip()
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise NoteRefusal("INVALID_TEXT", f"The {label} contains characters that cannot be saved.") from None
    pattern = _UNSAFE_CONTENTS if multiline else _UNSAFE_AUTHOR
    if not text or len(text) > limit or pattern.search(text):
        raise NoteRefusal("INVALID_TEXT", f"Enter a {label} of 1 to {limit} characters without control characters.")
    return text


def _unit(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 <= value <= 1:
        raise NoteRefusal("INVALID_PLACEMENT", "Choose a point on the displayed page.")
    return float(value)


def _turn(x, y, degrees):
    """Clockwise quarter turns of a normalized point, as the binder turns a page."""
    turn = degrees % 360
    if turn == 90:
        return (1 - y, x)
    if turn == 180:
        return (1 - x, 1 - y)
    if turn == 270:
        return (y, 1 - x)
    return (x, y)


def _binder_rotation(cmd):
    turn = cmd.get("binder_rotate", 0)
    if type(turn) is not int or turn not in (0, 90, 180, 270):
        raise NoteRefusal("INVALID_PLACEMENT", "The binder page rotation is not a quarter turn.")
    return turn


def _plan(cmd, geom, turn, digest, index):
    nx, ny = _unit(cmd.get("nx")), _unit(cmd.get("ny"))
    by = cmd.get("by", "user")
    if by not in ("user", "agent"):
        raise NoteRefusal("INVALID_TEXT", "The note's author kind is not recognized.")
    author = _text(cmd.get("author"), "author", MAX_AUTHOR_CHARS, multiline=False)
    contents = _text(cmd.get("contents"), "note text", MAX_CONTENTS_CHARS, multiline=True)
    visible = _display_author({"author": author, "by": by})
    try:
        for value in (visible, contents):
            if _raw_length(pikepdf.String(value)) > MAX_TEXT_BYTES:
                raise ValueError
    except (ValueError, TypeError, RuntimeError):
        raise NoteRefusal("INVALID_TEXT", "The author or note text is too long to save as a PDF comment.") from None
    width, height = geom.display_size
    size = NATIVE_NOTE_SIZE
    if width < size or height < size:
        raise NoteRefusal("INVALID_PLACEMENT", "The page is too small to hold a note.")
    sx, sy = _turn(nx, ny, 360 - turn)
    half = size / 2
    cx = min(max(sx * width, half), width - half)
    cy = min(max(sy * height, half), height - half)
    clamped = abs(cx - sx * width) > 1e-6 or abs(cy - sy * height) > 1e-6
    if clamped:
        sx, sy = cx / width, cy / height
    shown_x, shown_y = _turn(sx, sy, turn)
    token = sha256(json.dumps(["native-note-v1", digest, index, turn, nx, ny, author, contents, by],
                              separators=(",", ":")).encode("utf-8")).hexdigest()
    return dict(nx=nx, ny=ny, by=by, author=author, contents=contents, visible=visible,
                source_x=sx, source_y=sy, shown=(shown_x, shown_y), clamped=clamped, token=token)


def _png(image):
    stream = BytesIO()
    image.save(stream, format="PNG")
    if stream.tell() > 5 * 1024 * 1024:
        _unsupported("The page image exceeds the preview limit.")
    return b64encode(stream.getvalue()).decode("ascii")


def _render(data, index, scale, turn):
    with pdfium.PdfDocument(data) as document:
        page = document[index]
        try:
            bitmap = page.render(scale=scale, rotation=turn, draw_annots=True)
            try:
                return bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()


def _row_key(row):
    return json.dumps([row["kind"], row["rect"], row.get("author"), row.get("contents"), row.get("quads")])


def _verify(source, digest, candidate, baseline, index, geom, plan, before, scale, turn, had_file_id,
            before_content):
    verify = lambda: NoteRefusal("VERIFY_FAILED", "The saved note could not be verified. The source PDF was not modified.")
    with _open(candidate) as saved:
        if len(saved.pages) != len(before_content):
            raise verify()
        for position, page in enumerate(saved.pages):
            if _content_digests(page.obj) != before_content[position]:
                raise verify()
        selected = saved.pages[index].obj
        annots = selected.get("/Annots")
        if not isinstance(annots, pikepdf.Array) or len(annots) != before["annotations"] + 1:
            raise verify()
        slot = len(annots) - 1
        added = annots[slot]
        if (not isinstance(added, pikepdf.Dictionary) or _name(added.get("/Subtype")) != "/Text" or
                any(str(key).startswith("/WPT") for key in added.keys()) or "/AP" not in added or
                added.get("/Contents") is None or str(added.get("/Contents")) != plan["contents"] or
                str(added.get("/T")) != plan["visible"] or int(added.get("/F", 0)) & (1 | 2 | 32) or
                "/OC" in added or "/A" in added or "/IRT" in added):
            raise verify()
        rect = [float(value) for value in added["/Rect"]]
        center = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
        seen = user_to_visual(geom, center[0], center[1])
        if (abs(seen[0] - plan["source_x"]) > 1e-4 or abs(seen[1] - plan["source_y"]) > 1e-4 or
                abs(abs(rect[2] - rect[0]) - NATIVE_NOTE_SIZE) > 1e-2 or
                abs(abs(rect[3] - rect[1]) - NATIVE_NOTE_SIZE) > 1e-2):
            raise verify()
        # Remove only the note; everything else must serialize exactly as the source did.
        if before["had_annots"]:
            del annots[slot]
        else:
            del selected["/Annots"]
        if not had_file_id and "/ID" in saved.trailer:
            del saved.trailer["/ID"]
        if _serialized(saved, comparison=True) != baseline:
            raise verify()

    # The same reader that backs binder_comments must list the new note, and only it.
    after_read = _read(candidate, sha256(candidate).hexdigest(), [index])["pages"][0]
    if after_read["status"] != "ok" or after_read["omitted"] != before["read"]["omitted"]:
        raise verify()
    after_keys = Counter(_row_key(row) for row in after_read["rows"])
    before_keys = Counter(_row_key(row) for row in before["read"]["rows"])
    gained, lost = after_keys - before_keys, before_keys - after_keys
    if lost or sum(gained.values()) != 1:
        raise verify()
    row = next(row for row in after_read["rows"] if _row_key(row) in gained)
    row_center = ((row["rect"][0] + row["rect"][2]) / 2, (row["rect"][1] + row["rect"][3]) / 2)
    if (row["kind"] != "Text" or row.get("contents") != plan["contents"] or row.get("author") != plan["visible"]
            or "quads" in row or abs(row_center[0] - plan["source_x"]) > 2e-4
            or abs(row_center[1] - plan["source_y"]) > 2e-4):
        raise verify()

    # An independent renderer must draw the note, and only at the chosen spot.
    old_image = _render(source, index, scale, turn)
    new_image = _render(candidate, index, scale, turn)
    changed = ImageChops.difference(old_image, new_image).getbbox() if old_image.size == new_image.size else None
    if changed is None:
        raise verify()
    reach = NATIVE_NOTE_SIZE * scale / 2 + 3
    cx, cy = plan["shown"][0] * new_image.width, plan["shown"][1] * new_image.height
    if changed[0] < cx - reach or changed[1] < cy - reach or changed[2] > cx + reach or changed[3] > cy + reach:
        raise verify()
    return old_image, new_image


def _run(cmd, mode):
    if not isinstance(cmd, dict):
        raise NoteRefusal("OPERATION_REFUSED", "The sticky-note request is not valid.")
    path = cmd.get("path")
    expected = cmd.get("source_sha256")
    if mode != "info" or expected is not None:
        if not isinstance(expected, str) or SHA256.fullmatch(expected) is None:
            raise NoteRefusal("SOURCE_CHANGED", "Open a source revision before adding a note.")
    data, digest = _snapshot(path, expected)
    index = cmd.get("page_index")
    turn = _binder_rotation(cmd)
    images = cmd.get("include_images") is True and mode != "apply"
    with _open(data) as pdf:
        _eligible(pdf)
        count = len(pdf.pages)
        if type(index) is not int or not 0 <= index < count:
            raise NoteRefusal("INVALID_PLACEMENT", "Choose a valid physical page.")
        page = pdf.pages[index]
        geom = _geometry(page.obj)
        if geom is None:
            _unsupported("The page has unsupported dimensions.")
        annots = page.obj.get("/Annots")
        if annots is not None:
            if not isinstance(annots, pikepdf.Array) or len(annots) >= MAX_ANNOTATIONS_PER_PAGE:
                _unsupported("The page's annotations cannot be extended safely.")
            if annots.is_indirect and sum(1 for other in pdf.pages
                                           if "/Annots" in other.obj and
                                           other.obj["/Annots"].objgen == annots.objgen) != 1:
                _unsupported("The page shares its annotation list with another page.")
        width, height = geom.display_size
        shown = (height, width) if turn in (90, 270) else (width, height)
        if not all(1 <= value <= 20_000 for value in shown):
            _unsupported("The page dimensions exceed the supported range.")
        result = dict(source_sha256=digest, page_count=count, page_index=index, rotation=geom.rotate,
                      binder_rotation=turn, crop_box=list(geom.crop), display_size=list(shown),
                      note_size=NATIVE_NOTE_SIZE, existing_annotations=0 if annots is None else len(annots))
        scale = min(2.0, 1400 / max(shown))
        if images:
            result["before_png"] = _png(_render(data, index, scale, turn))
        if mode == "info":
            return result
        plan = _plan(cmd, geom, turn, digest, index)
        if mode == "apply" and cmd.get("preview_id") != plan["token"]:
            raise NoteRefusal("SOURCE_CHANGED", "Preview this exact note again before saving.")
        before_content = [_content_digests(item.obj) for item in pdf.pages]
        before = {"annotations": 0 if annots is None else len(annots), "had_annots": annots is not None,
                  "read": _read(data, digest, [index])["pages"][0]}
        if before["read"]["status"] != "ok":
            _unsupported("The page's existing comments cannot be read reliably.")
        had_file_id = "/ID" in pdf.trailer
        baseline = _serialized(pdf, comparison=True)
        note = appearance.make_native_note(
            pdf, geom, {"nx": plan["source_x"], "ny": plan["source_y"], "author": plan["author"],
                        "contents": plan["contents"], "by": plan["by"]},
            "note-" + plan["token"][:32])
        note[Name("/P")] = page.obj
        if annots is None:
            page.obj[Name("/Annots")] = Array([note])
        else:
            annots.append(note)
        candidate = _serialized(pdf)
    _, after = _verify(data, digest, candidate, baseline, index, geom, plan, before, scale, turn,
                       had_file_id, before_content)
    if images:
        result["after_png"] = _png(after)
    result.update(nx=plan["nx"], ny=plan["ny"], center_nx=round(plan["shown"][0], 6),
                  center_ny=round(plan["shown"][1], 6), clamped=plan["clamped"], author=plan["visible"],
                  contents=plan["contents"], attribution=plan["by"], preview_id=plan["token"])
    if mode == "apply":
        try:
            result["output_path"] = publish_new_pdf(cmd.get("output_path"), candidate,
                                                    before_publish=lambda: _snapshot(path, digest))
        except FileExistsError:
            raise NoteRefusal("OUTPUT_EXISTS", "Choose a new PDF filename.") from None
        except NoteRefusal:
            raise
        except (OSError, ValueError):
            raise NoteRefusal("WRITE_FAILED", "The PDF copy could not be saved. Choose a writable folder "
                                              "and a new PDF filename.") from None
        result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def native_note(cmd, mode):
    """`mode` is "info", "preview" or "apply"."""
    try:
        return _run(cmd, mode)
    except NoteRefusal:
        raise
    except (pikepdf.PdfError, pdfium.PdfiumError, TypeError, ValueError, RuntimeError, IndexError,
            KeyError, OSError, AttributeError, ArithmeticError, RecursionError, OverflowError):
        raise NoteRefusal("UNSUPPORTED_PDF", "Choose an ordinary saved PDF.") from None
