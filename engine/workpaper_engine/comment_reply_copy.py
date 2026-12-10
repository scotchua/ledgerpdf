"""Add one plain-text reply to a listed Text or Highlight comment in a separate copy of a PDF.

The reply is an ordinary visible /Text annotation (no /WPT_Kind, no /WPT_Data, no private
binder payload) whose /IRT is an indirect reference to the REAL parent annotation object and
whose /RT is /R. Any PDF reader shows it as a reply, and `source_comments` lists it under that
parent. The parent is never named by an author, a text, a place on the page or an object
number from a caller: a caller passes the opaque comment id `source_comments` returned for the
pinned source revision, and this module re-reads the page, recomputes that identity over the
parent's page, slot and object number, and refuses anything that does not match exactly.

Reuses the guarded note machinery: the immutable source snapshot (`pdf_snapshot`), the
eligibility scan that refuses signed, scripted, layered or encrypted files, the native note
appearance and placement geometry (`appearance.make_native_note`), the shared comment reader
and the exclusive publisher (`edit_copy_io.publish_new_pdf`). `info`, `preview` and `apply`
rebuild and verify the same candidate from the same pinned bytes; `apply` then publishes it to
a new file. The source is never written, and every earlier object (unsupported status entries
included) is kept exactly as it was.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re

import pikepdf
from pikepdf import Array, Name
import pypdfium2 as pdfium
from PIL import ImageChops

from . import appearance
from .appearance import NATIVE_NOTE_SIZE, _display_author
from .edit_copy_io import publish_new_pdf
from .geometry import user_to_visual
from .native_note_copy import (MAX_AUTHOR_CHARS, MAX_CONTENTS_CHARS, NoteRefusal, _binder_rotation,
                               _content_digests, _eligible, _name, _open, _png, _render, _serialized,
                               _snapshot, _text, _turn)
from .source_comments import (MAX_ANNOTATIONS_PER_PAGE, MAX_REPLIES_PER_PAGE, MAX_REPLIES_PER_PARENT,
                              MAX_TEXT_BYTES, _geometry, _identity, _raw_length, _read)

SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_NOTE_CODE = re.compile(r"NOTE_([A-Z_]+): (.*)\Z", re.S)
_CODES = {"INVALID_PLACEMENT": "INVALID_PARENT"}
# Replies to one parent are drawn a little apart so each icon stays visible.
STACK_STEP = 6.0


class ReplyRefusal(ValueError):
    """Known, path-free refusal; the code is the only thing a caller needs."""

    def __init__(self, code, message):
        super().__init__(f"REPLY_{code}: {message}")


def _unsupported(message="Choose an ordinary, unencrypted, unsigned saved PDF."):
    raise ReplyRefusal("UNSUPPORTED_PDF", message)


def _translated(refusal: NoteRefusal) -> ReplyRefusal:
    """The shared PDF helpers speak NOTE_*; this module's callers only ever see REPLY_*."""
    found = _NOTE_CODE.match(str(refusal))
    if found is None:
        return ReplyRefusal("OPERATION_REFUSED", "The reply copy could not be prepared.")
    return ReplyRefusal(_CODES.get(found.group(1), found.group(1)), found.group(2))


# ---------------------------------------------------------------- the parent


def _find_parent(data: bytes, digest: str, page, index: int, parent_id):
    """The listed parent whose identity is exactly `parent_id`, with its slot and real object."""
    if not isinstance(parent_id, str) or SHA256.fullmatch(parent_id) is None:
        raise ReplyRefusal("INVALID_PARENT", "Choose a listed note or highlight to reply to.")
    read = _read(data, digest, [index])["pages"][0]
    if read["status"] != "ok":
        _unsupported("The page's existing comments cannot be read reliably.")
    row = next((item for item in read["rows"] if item["id"] == parent_id), None)
    annots = page.obj.get("/Annots")
    if row is None or not isinstance(annots, pikepdf.Array) or row["slot"] >= len(annots):
        raise ReplyRefusal("PARENT_NOT_FOUND", "That comment is not on this page of the PDF. Reload the comments.")
    parent = annots[row["slot"]]
    if not isinstance(parent, pikepdf.Dictionary) or parent.objgen == (0, 0):
        raise ReplyRefusal("PARENT_UNSUPPORTED", "That comment is stored inside the page itself and cannot be replied to.")
    if _identity(digest, index, row["slot"], parent.objgen) != parent_id:
        raise ReplyRefusal("PARENT_NOT_FOUND", "That comment is not on this page of the PDF. Reload the comments.")
    replies = row.get("replies", [])
    if len(replies) >= MAX_REPLIES_PER_PARENT or sum(
            len(item.get("replies", [])) for item in read["rows"]) >= MAX_REPLIES_PER_PAGE:
        raise ReplyRefusal("LIMIT_REACHED", "This comment already has as many replies as can be listed.")
    return read, row, parent


# ---------------------------------------------------------------- plan


def _plan(cmd, geom, turn, digest, index, parent_id, row):
    by = cmd.get("by", "user")
    if by not in ("user", "agent"):
        raise ReplyRefusal("INVALID_TEXT", "The reply's author kind is not recognized.")
    author = _text(cmd.get("author"), "author", MAX_AUTHOR_CHARS, multiline=False)
    contents = _text(cmd.get("contents"), "reply text", MAX_CONTENTS_CHARS, multiline=True)
    visible = _display_author({"author": author, "by": by})
    try:
        for value in (visible, contents):
            if _raw_length(pikepdf.String(value)) > MAX_TEXT_BYTES:
                raise ValueError
    except (ValueError, TypeError, RuntimeError):
        raise ReplyRefusal("INVALID_TEXT", "The author or reply text is too long to save as a PDF comment.") from None
    width, height = geom.display_size
    size = NATIVE_NOTE_SIZE
    if width < size or height < size:
        raise ReplyRefusal("INVALID_PARENT", "The page is too small to hold a reply.")
    left, top, right, _bottom = row["rect"]
    half = size / 2
    existing = len(row.get("replies", []))
    cy = min(max(top * height + half + STACK_STEP * min(existing, 8), half), height - half)
    cx = right * width + half + 2
    if cx > width - half:  # No room to the right of the parent: use the left side.
        cx = left * width - half - 2
    cx = min(max(cx, half), width - half)
    sx, sy = cx / width, cy / height
    shown = _turn(sx, sy, turn)
    token = sha256(json.dumps(["comment-reply-v1", digest, index, turn, parent_id, row["kind"],
                               row.get("author"), row.get("contents"), author, contents, by],
                              separators=(",", ":")).encode("utf-8")).hexdigest()
    return dict(by=by, author=author, contents=contents, visible=visible, source_x=sx, source_y=sy,
                shown=shown, token=token)


def _shape(row):
    """A row without identity, so rows of two different revisions of one page can be compared."""
    shaped = {key: value for key, value in row.items() if key not in ("id", "replyTo")}
    if "replies" in shaped:
        shaped["replies"] = [_shape(item) for item in shaped["replies"]]
    return shaped


# ---------------------------------------------------------------- verification


def _verify(source, digest, candidate, baseline, index, geom, plan, before, scale, turn, had_file_id,
            before_content, slot, parent_row):
    verify = lambda: ReplyRefusal("VERIFY_FAILED",
                                  "The saved reply could not be verified. The source PDF was not modified.")
    try:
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
            added = annots[len(annots) - 1]
            parent = annots[slot]
            if (not isinstance(added, pikepdf.Dictionary) or _name(added.get("/Subtype")) != "/Text" or
                    any(str(key).startswith("/WPT") for key in added.keys()) or "/AP" not in added or
                    added.get("/Contents") is None or str(added.get("/Contents")) != plan["contents"] or
                    str(added.get("/T")) != plan["visible"] or int(added.get("/F", 0)) & (1 | 2 | 32) or
                    any(key in added for key in ("/OC", "/A", "/AA", "/RC", "/FS", "/State", "/StateModel")) or
                    _name(added.get("/RT")) != "/R" or "/P" not in added or
                    added["/P"].objgen != selected.objgen):
                raise verify()
            # The reply's /IRT is the parent's own indirect object, not a copy and not a lookalike.
            target = added.get("/IRT")
            if (not isinstance(target, pikepdf.Dictionary) or target.objgen == (0, 0) or
                    not isinstance(parent, pikepdf.Dictionary) or target.objgen != parent.objgen or
                    _name(parent.get("/Subtype")) != "/" + parent_row["kind"]):
                raise verify()
            if (parent_row.get("contents") is not None and
                    str(parent.get("/Contents")) != parent_row["contents"]):
                raise verify()
            rect = [float(value) for value in added["/Rect"]]
            center = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
            seen = user_to_visual(geom, center[0], center[1])
            if (abs(seen[0] - plan["source_x"]) > 1e-4 or abs(seen[1] - plan["source_y"]) > 1e-4 or
                    abs(abs(rect[2] - rect[0]) - NATIVE_NOTE_SIZE) > 1e-2 or
                    abs(abs(rect[3] - rect[1]) - NATIVE_NOTE_SIZE) > 1e-2):
                raise verify()
            # Remove only the reply; everything else must serialize exactly as the source did.
            del annots[len(annots) - 1]
            if not had_file_id and "/ID" in saved.trailer:
                del saved.trailer["/ID"]
            if _serialized(saved, comparison=True) != baseline:
                raise verify()
    except NoteRefusal as refusal:
        raise _translated(refusal) from None

    # The comment reader that backs binder_comments must list the reply under the same parent, and
    # change nothing else on the page.
    after_read = _read(candidate, sha256(candidate).hexdigest(), [index])["pages"][0]
    if after_read["status"] != "ok" or after_read["omitted"] != before["read"]["omitted"]:
        raise verify()
    old_rows, new_rows = before["read"]["rows"], after_read["rows"]
    if len(old_rows) != len(new_rows):
        raise verify()
    for old, new in zip(old_rows, new_rows):
        if old["slot"] != new["slot"]:
            raise verify()
        if old["slot"] != slot:
            if _shape(old) != _shape(new):
                raise verify()
            continue
        old_replies, new_replies = old.get("replies", []), new.get("replies", [])
        added_row = new_replies[-1] if new_replies else None
        if (added_row is None or len(new_replies) != len(old_replies) + 1 or
                [_shape(item) for item in new_replies[:-1]] != [_shape(item) for item in old_replies] or
                {key: value for key, value in _shape(old).items() if key != "replies"} !=
                {key: value for key, value in _shape(new).items() if key != "replies"} or
                added_row["depth"] != 1 or added_row["replyTo"] != new["id"] or
                added_row["slot"] != before["annotations"] or added_row["contents"] != plan["contents"] or
                added_row.get("author") != plan["visible"]):
            raise verify()

    # An independent renderer may draw the reply icon, and nothing outside it may change.
    old_image = _render(source, index, scale, turn)
    new_image = _render(candidate, index, scale, turn)
    if old_image.size != new_image.size:
        raise verify()
    changed = ImageChops.difference(old_image, new_image).getbbox()
    if changed is not None:
        reach = NATIVE_NOTE_SIZE * scale / 2 + 3
        cx, cy = plan["shown"][0] * new_image.width, plan["shown"][1] * new_image.height
        if changed[0] < cx - reach or changed[1] < cy - reach or changed[2] > cx + reach or changed[3] > cy + reach:
            raise verify()
    return old_image, new_image


# ---------------------------------------------------------------- command


def _run(cmd, mode):
    if not isinstance(cmd, dict):
        raise ReplyRefusal("OPERATION_REFUSED", "The reply request is not valid.")
    path = cmd.get("path")
    expected = cmd.get("source_sha256")
    if mode != "info" or expected is not None:
        if not isinstance(expected, str) or SHA256.fullmatch(expected) is None:
            raise ReplyRefusal("SOURCE_CHANGED", "Open a source revision before adding a reply.")
    data, digest = _snapshot(path, expected)
    index = cmd.get("page_index")
    turn = _binder_rotation(cmd)
    images = cmd.get("include_images") is True and mode != "apply"
    with _open(data) as pdf:
        _eligible(pdf)
        count = len(pdf.pages)
        if type(index) is not int or not 0 <= index < count:
            raise ReplyRefusal("INVALID_PARENT", "Choose a valid physical page.")
        page = pdf.pages[index]
        geom = _geometry(page.obj)
        if geom is None:
            _unsupported("The page has unsupported dimensions.")
        annots = page.obj.get("/Annots")
        if (not isinstance(annots, pikepdf.Array) or len(annots) >= MAX_ANNOTATIONS_PER_PAGE):
            raise ReplyRefusal("PARENT_NOT_FOUND", "That comment is not on this page of the PDF. Reload the comments.")
        if annots.is_indirect and sum(1 for other in pdf.pages
                                      if "/Annots" in other.obj and
                                      other.obj["/Annots"].objgen == annots.objgen) != 1:
            _unsupported("The page shares its annotation list with another page.")
        parent_id = cmd.get("parent_id")
        read, row, parent = _find_parent(data, digest, page, index, parent_id)
        slot = row["slot"]
        width, height = geom.display_size
        shown = (height, width) if turn in (90, 270) else (width, height)
        if not all(1 <= value <= 20_000 for value in shown):
            _unsupported("The page dimensions exceed the supported range.")
        summary = {"id": parent_id, "kind": row["kind"], "ordinal": slot + 1,
                   "reply_count": len(row.get("replies", []))}
        for key in ("author", "contents"):
            if key in row:
                summary[key] = row[key]
        result = dict(source_sha256=digest, page_count=count, page_index=index, rotation=geom.rotate,
                      binder_rotation=turn, crop_box=list(geom.crop), display_size=list(shown),
                      parent=summary, existing_annotations=len(annots))
        scale = min(2.0, 1400 / max(shown))
        if images:
            result["before_png"] = _png(_render(data, index, scale, turn))
        if mode == "info":
            return result
        plan = _plan(cmd, geom, turn, digest, index, parent_id, row)
        if mode == "apply" and cmd.get("preview_id") != plan["token"]:
            raise ReplyRefusal("SOURCE_CHANGED", "Preview this exact reply again before saving.")
        before_content = [_content_digests(item.obj) for item in pdf.pages]
        before = {"annotations": len(annots), "read": read}
        had_file_id = "/ID" in pdf.trailer
        baseline = _serialized(pdf, comparison=True)
        note = appearance.make_native_note(
            pdf, geom, {"nx": plan["source_x"], "ny": plan["source_y"], "author": plan["author"],
                        "contents": plan["contents"], "by": plan["by"]},
            "reply-" + plan["token"][:32])
        note[Name("/P")] = page.obj
        note[Name("/IRT")] = parent
        note[Name("/RT")] = Name("/R")
        annots.append(note)
        candidate = _serialized(pdf)
    _, after = _verify(data, digest, candidate, baseline, index, geom, plan, before, scale, turn,
                       had_file_id, before_content, slot, row)
    if images:
        result["after_png"] = _png(after)
    result.update(author=plan["visible"], contents=plan["contents"], attribution=plan["by"],
                  preview_id=plan["token"], reply_center=[round(plan["shown"][0], 6), round(plan["shown"][1], 6)])
    if mode == "apply":
        try:
            result["output_path"] = publish_new_pdf(cmd.get("output_path"), candidate,
                                                    before_publish=lambda: _snapshot(path, digest))
        except FileExistsError:
            raise ReplyRefusal("OUTPUT_EXISTS", "Choose a new PDF filename.") from None
        except (ReplyRefusal, NoteRefusal):
            raise
        except (OSError, ValueError):
            raise ReplyRefusal("WRITE_FAILED", "The PDF copy could not be saved. Choose a writable folder "
                                               "and a new PDF filename.") from None
        result["output_sha256"] = sha256(candidate).hexdigest()
    return result


def comment_reply(cmd, mode):
    """`mode` is "info", "preview" or "apply"."""
    try:
        return _run(cmd, mode)
    except ReplyRefusal:
        raise
    except NoteRefusal as refusal:
        raise _translated(refusal) from None
    except (pikepdf.PdfError, pdfium.PdfiumError, TypeError, ValueError, RuntimeError, IndexError,
            KeyError, OSError, AttributeError, ArithmeticError, RecursionError, OverflowError):
        raise ReplyRefusal("UNSUPPORTED_PDF", "Choose an ordinary saved PDF.") from None
