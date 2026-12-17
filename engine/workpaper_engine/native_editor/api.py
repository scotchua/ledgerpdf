"""Public JSON-command API for native PDF inspection, preview, atomic apply, and comparison."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from typing import Any

import numpy as np
import pikepdf
from PIL import Image
import pypdfium2 as pdfium

from .. import session_store
from ..edit_copy import (
    _logical_tape_links,
    _session_and_anchors,
    next_evidence_revisions,
    read_edit_provenance,
    write_edit_provenance,
)
from ..edit_copy_io import MAX_SOURCE_BYTES, publish_new_pdf, read_source_snapshot, require_current_snapshot
from ..pdf_snapshot import pdf_path
from .content_parser import inspect_page, validate_editable_pdf
from .fonts import inspect_font_capabilities
from .models import NativeEditRefusal, Rect
from .object_editor import (
    align_objects_bytes,
    delete_object_bytes,
    distribute_objects_bytes,
    duplicate_object_bytes,
    insert_image_bytes,
    insert_vector_bytes,
    reorder_objects_bytes,
    transform_image_bytes,
)
from .paragraph_editor import (
    delete_in_paragraph_bytes,
    insert_in_paragraph_bytes,
    join_paragraphs_bytes,
    replace_paragraph_bytes,
    split_paragraph_bytes,
)
from .tagged_editor import (
    insert_tagged_image_bytes,
    insert_tagged_textbox_bytes,
    inspect_structure_tree,
    replace_tagged_paragraph_bytes,
    validate_tagged_consistency,
)
from .textbox_editor import (
    delete_text_box_bytes,
    duplicate_text_box_bytes,
    insert_text_box_bytes,
    update_text_box_bytes,
)


RETAINED_HISTORY_NOTICE = (
    "Ordinary native PDF edits may retain prior objects in PDF edit history or incremental structure. "
    "Use Redact a copy for permanent removal of confidential content."
)


def _render_png_b64(pdf_bytes: bytes, page_index: int, scale: float = 1.5) -> tuple[str, int, int, np.ndarray]:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        if not 0 <= page_index < len(doc):
            raise NativeEditRefusal("PAGE_OUT_OF_RANGE", f"Page {page_index} out of range.")
        pil = doc[page_index].render(scale=max(0.5, min(scale, 3.0))).to_pil().convert("RGB")
        buf = BytesIO()
        pil.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}", pil.width, pil.height, np.asarray(pil, dtype=np.int16)
    finally:
        doc.close()


def _render_diff_b64(before_arr: np.ndarray, after_arr: np.ndarray) -> str:
    if before_arr.shape != after_arr.shape:
        h, w = after_arr.shape[:2]
        out = Image.new("RGB", (w, h), (255, 220, 220))
    else:
        diff = np.abs(after_arr - before_arr).max(axis=2) > 8
        vis = (after_arr * 0.35 + 255 * 0.65).astype(np.uint8)
        vis[diff] = np.array([220, 38, 38], dtype=np.uint8)
        out = Image.fromarray(vis, mode="RGB")
    buf = BytesIO()
    out.save(buf, format="PNG")
    return f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"


def _canonical_preview_id(source_sha: str, page_index: int, ops: list[dict[str, Any]]) -> str:
    payload = json.dumps({"sha256": source_sha, "pageIndex": page_index, "ops": ops}, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()[:32]


def _check_evidence_impact(pdf_bytes: bytes, page_index: int, edited_rects: list[Rect], display_w: float, display_h: float) -> dict[str, Any]:
    """Inspect whether an open binder session has tape operands or stated totals linked to this page or overlapping edited rects."""
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        saved, _anchors = _session_and_anchors(pdf)
    if not saved.get("found") or not saved.get("payload_intact"):
        return {"hasBinderSession": False, "pageLinkedCount": 0, "invalidatedLinks": [], "waiversPreserved": True}

    session = saved.get("session") or {}
    pages = session.get("pages") or []
    page_id = pages[page_index].get("id") if 0 <= page_index < len(pages) else None
    page_linked = _logical_tape_links(session, page_index)

    invalidated: list[dict[str, Any]] = []
    norm_edited = [r.to_norm(display_w, display_h) for r in edited_rects]

    def overlaps_edited(norm_box: Any) -> bool:
        if not isinstance(norm_box, list) or len(norm_box) != 4:
            return False
        bx0, by0, bx1, by1 = [float(v) for v in norm_box]
        return any(bx0 < ex1 and bx1 > ex0 and by0 < ey1 and by1 > ey0 for ex0, ey0, ex1, ey1 in norm_edited)

    for tape in session.get("tapes") or []:
        if not isinstance(tape, dict):
            continue
        entries = tape.get("entries") or tape.get("rows") or []
        for r_idx, row in enumerate(entries):
            if not isinstance(row, dict):
                continue
            src = row.get("source")
            if isinstance(src, dict) and src.get("page") == page_id and overlaps_edited(src.get("rect")):
                invalidated.append({"kind": "tape-operand", "tapeId": tape.get("id"), "rowIndex": r_idx, "text": src.get("text")})
        footing = tape.get("footing")
        stated = footing.get("statedSource") if isinstance(footing, dict) else None
        if isinstance(stated, dict) and stated.get("page") == page_id and overlaps_edited(stated.get("rect")):
            invalidated.append({"kind": "stated-total", "tapeId": tape.get("id"), "text": stated.get("text")})

    return {
        "hasBinderSession": True,
        "pageId": page_id,
        "pageLinkedCount": page_linked,
        "invalidatedLinks": invalidated,
        "affectedEvidenceLinks": len(invalidated) if invalidated else page_linked,
        "waiversPreserved": True,
    }


def _load_image_bytes(op: dict[str, Any]) -> bytes:
    if isinstance(op.get("imageBase64"), str) and op["imageBase64"]:
        raw = op["imageBase64"]
        if "," in raw and raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        return base64.b64decode(raw)
    if isinstance(op.get("imagePath"), str) and op["imagePath"]:
        p = Path(op["imagePath"])
        if not p.is_file():
            raise NativeEditRefusal("IMAGE_NOT_FOUND", "Selected image file could not be read.")
        data = p.read_bytes()
        if len(data) > 16 * 1024 * 1024:
            raise NativeEditRefusal("INVALID_IMAGE_SIZE", "Image file exceeds 16 MiB limit.")
        return data
    raise NativeEditRefusal("IMAGE_INPUT_MISSING", "Image operation requires imagePath or imageBase64.")


def _execute_single_op(cur_bytes: bytes, page_index: int, op: dict[str, Any], tagged: bool) -> tuple[bytes, dict[str, Any]]:
    kind = str(op.get("kind") or "")
    if kind == "replace_paragraph":
        pid = str(op.get("paragraphId") or "")
        if tagged:
            return replace_tagged_paragraph_bytes(
                cur_bytes,
                page_index,
                pid,
                str(op.get("text") or ""),
                approved_substitution=op.get("approvedSubstitution"),
                allow_expand_into_clear_space=bool(op.get("allowExpandIntoClearSpace", False)),
            )
        return replace_paragraph_bytes(
            cur_bytes,
            page_index,
            pid,
            op.get("text"),
            spans=op.get("spans"),
            alignment=op.get("alignment"),
            leading_pt=op.get("leadingPt"),
            approved_substitution=op.get("approvedSubstitution"),
            allow_expand_into_clear_space=bool(op.get("allowExpandIntoClearSpace", False)),
        )
    if kind == "insert_in_paragraph":
        return insert_in_paragraph_bytes(
            cur_bytes,
            page_index,
            str(op.get("paragraphId") or ""),
            int(op.get("charOffset", 0)),
            str(op.get("text") or ""),
            approved_substitution=op.get("approvedSubstitution"),
            allow_expand_into_clear_space=bool(op.get("allowExpandIntoClearSpace", False)),
        )
    if kind == "delete_in_paragraph":
        return delete_in_paragraph_bytes(
            cur_bytes,
            page_index,
            str(op.get("paragraphId") or ""),
            int(op.get("startOffset", 0)),
            int(op.get("endOffset", 0)),
            approved_substitution=op.get("approvedSubstitution"),
            allow_expand_into_clear_space=bool(op.get("allowExpandIntoClearSpace", False)),
        )
    if kind == "split_paragraph":
        return split_paragraph_bytes(
            cur_bytes,
            page_index,
            str(op.get("paragraphId") or ""),
            int(op.get("charOffset", 0)),
            approved_substitution=op.get("approvedSubstitution"),
        )
    if kind == "join_paragraphs":
        return join_paragraphs_bytes(
            cur_bytes,
            page_index,
            str(op.get("firstParagraphId") or ""),
            str(op.get("secondParagraphId") or ""),
            approved_substitution=op.get("approvedSubstitution"),
        )
    if kind == "insert_textbox":
        spec = dict(op.get("spec") or op)
        if tagged:
            return insert_tagged_textbox_bytes(
                cur_bytes,
                page_index,
                spec,
                role=str(op.get("role") or "P"),
                reading_order_index=op.get("readingOrderIndex"),
                refuse_overlap=bool(op.get("refuseOverlap", True)),
            )
        return insert_text_box_bytes(
            cur_bytes,
            page_index,
            spec,
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "update_textbox":
        return update_text_box_bytes(
            cur_bytes,
            page_index,
            str(op.get("objectId") or ""),
            dict(op.get("patch") or {}),
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "delete_textbox":
        return delete_text_box_bytes(cur_bytes, page_index, str(op.get("objectId") or ""))
    if kind == "duplicate_textbox":
        return duplicate_text_box_bytes(
            cur_bytes,
            page_index,
            str(op.get("objectId") or ""),
            dx_pt=float(op.get("dxPt", 18.0)),
            dy_pt=float(op.get("dyPt", 18.0)),
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "insert_image":
        img_bytes = _load_image_bytes(op)
        spec = dict(op.get("spec") or op)
        if tagged:
            return insert_tagged_image_bytes(
                cur_bytes,
                page_index,
                img_bytes,
                spec,
                reading_order_index=op.get("readingOrderIndex"),
                refuse_overlap=bool(op.get("refuseOverlap", True)),
            )
        return insert_image_bytes(
            cur_bytes,
            page_index,
            img_bytes,
            spec,
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "transform_image":
        return transform_image_bytes(
            cur_bytes,
            page_index,
            str(op.get("objectId") or ""),
            dict(op.get("patch") or {}),
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "insert_vector":
        spec = dict(op.get("spec") or op)
        return insert_vector_bytes(
            cur_bytes,
            page_index,
            spec,
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "delete_object":
        return delete_object_bytes(cur_bytes, page_index, str(op.get("objectId") or ""))
    if kind == "duplicate_object":
        return duplicate_object_bytes(
            cur_bytes,
            page_index,
            str(op.get("objectId") or ""),
            dx_pt=float(op.get("dxPt", 18.0)),
            dy_pt=float(op.get("dyPt", 18.0)),
            refuse_overlap=bool(op.get("refuseOverlap", True)),
        )
    if kind == "align_objects":
        return align_objects_bytes(cur_bytes, page_index, list(op.get("objectIds") or []), str(op.get("alignment") or "left"))
    if kind == "distribute_objects":
        return distribute_objects_bytes(cur_bytes, page_index, list(op.get("objectIds") or []), str(op.get("axis") or "horizontal"))
    if kind == "reorder_object":
        return reorder_objects_bytes(cur_bytes, page_index, str(op.get("objectId") or ""), str(op.get("action") or "bring_forward"))
    raise NativeEditRefusal("UNSUPPORTED_OPERATION", f"Unsupported native edit operation '{kind}'.")


def _edited_rects_from_results(results: list[dict[str, Any]]) -> list[Rect]:
    rects: list[Rect] = []
    for res in results:
        for key in ("beforeRect", "afterRect", "bbox"):
            box = res.get(key)
            if isinstance(box, list) and len(box) == 4:
                rects.append(Rect(*[float(v) for v in box]))
    return rects


def _normalize_ops(command: dict[str, Any]) -> list[dict[str, Any]]:
    ops = command.get("operations")
    if ops is None and isinstance(command.get("operation"), dict):
        ops = [command["operation"]]
    if not isinstance(ops, list) or not 1 <= len(ops) <= 64:
        raise NativeEditRefusal("INVALID_OPERATIONS", "Provide 1 to 64 native edit operations.")
    return [dict(o) for o in ops]


def _open_pdf(data: bytes) -> pikepdf.Pdf:
    try:
        return pikepdf.open(BytesIO(data))
    except pikepdf.PasswordError as exc:
        raise NativeEditRefusal("UNSUPPORTED_ENCRYPTED", "Encrypted PDFs cannot be edited natively.") from exc
    except Exception as exc:
        raise NativeEditRefusal("CORRUPT_PDF", f"PDF could not be opened safely: {type(exc).__name__}") from exc


def _read_snap(path: str) -> tuple[bytes, str]:
    try:
        return read_source_snapshot(path)
    except ValueError as exc:
        msg = str(exc)
        code = "CORRUPT_PDF" if ("not a readable PDF" in msg or "PDF" in msg) else "SOURCE_UNREADABLE"
        raise NativeEditRefusal(code, msg) from exc


def native_edit_inspect(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _read_snap(str(command.get("path") or ""))
    expected = command.get("expectedSha256")
    if expected is not None and expected != digest:
        raise NativeEditRefusal("SOURCE_CHANGED", "The selected PDF changed on disk. Reopen it.")
    page_index = int(command.get("pageIndex", 0))
    include_img = bool(command.get("includePageImage", True))
    scale = float(command.get("scale", 1.5))

    with _open_pdf(data) as pdf:
        tagged = validate_editable_pdf(pdf)
        page_count = len(pdf.pages)
        model = inspect_page(pdf, page_index)
        provenance = read_edit_provenance(pdf)
        fonts = inspect_font_capabilities(pdf, page_index)

    page_dict = model.to_public_dict()
    page_dict["fontCapabilities"] = fonts
    result: dict[str, Any] = {
        "sha256": digest,
        "parentSha256": provenance.get("parentSha256") if provenance else None,
        "pageCount": page_count,
        "pageIndex": page_index,
        "tagged": tagged,
        "page": page_dict,
        "retainedHistoryNotice": RETAINED_HISTORY_NOTICE,
    }
    if include_img:
        b64, w_px, h_px, _ = _render_png_b64(data, page_index, scale=scale)
        result["pageImage"] = {"pngDataUrl": b64, "width": w_px, "height": h_px}
    return result


def native_edit_inspect_fonts(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _read_snap(str(command.get("path") or ""))
    expected = command.get("expectedSha256")
    if expected is not None and expected != digest:
        raise NativeEditRefusal("SOURCE_CHANGED", "The selected PDF changed on disk. Reopen it.")
    page_index = int(command.get("pageIndex", 0))
    with _open_pdf(data) as pdf:
        validate_editable_pdf(pdf)
        if not 0 <= page_index < len(pdf.pages):
            raise NativeEditRefusal("PAGE_OUT_OF_RANGE", "Page index out of range.")
        fonts = inspect_font_capabilities(pdf, page_index)
    return {"sha256": digest, "pageIndex": page_index, "fonts": fonts}


def native_edit_inspect_accessibility(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _read_snap(str(command.get("path") or ""))
    expected = command.get("expectedSha256")
    if expected is not None and expected != digest:
        raise NativeEditRefusal("SOURCE_CHANGED", "The selected PDF changed on disk. Reopen it.")
    with _open_pdf(data) as pdf:
        tagged = validate_editable_pdf(pdf)
        structure = inspect_structure_tree(pdf) if tagged else None
    validation = validate_tagged_consistency(data) if tagged else {
        "valid": False,
        "issues": ["Document is not tagged (/MarkInfo /Marked and /StructTreeRoot absent)."],
        "warnings": [],
        "pdfUaClaimed": False,
        "scope": "Structural MCID, ParentTree, /P back-pointer, and /Figure /Alt consistency check.",
    }
    return {
        "sha256": digest,
        "tagged": tagged,
        "validation": validation,
        "structure": structure,
    }


def _run_operations(data: bytes, page_index: int, ops: list[dict[str, Any]]) -> tuple[bytes, list[dict[str, Any]], bool, float, float]:
    with _open_pdf(data) as pdf:
        tagged = validate_editable_pdf(pdf)
        m0 = inspect_page(pdf, page_index)
        dw, dh = m0.display_width_pt, m0.display_height_pt
    cur = data
    results: list[dict[str, Any]] = []
    for op in ops:
        cur, meta = _execute_single_op(cur, page_index, op, tagged)
        results.append(meta)
    return cur, results, tagged, dw, dh


def native_edit_preview(command: dict[str, Any]) -> dict[str, Any]:
    data, digest = _read_snap(str(command.get("path") or ""))
    expected = command.get("expectedSha256")
    if expected is not None and expected != digest:
        raise NativeEditRefusal("SOURCE_CHANGED", "The PDF changed on disk. Reopen it before previewing.")
    page_index = int(command.get("pageIndex", 0))
    ops = _normalize_ops(command)
    scale = float(command.get("scale", 1.5))

    edited_bytes, results, tagged, dw, dh = _run_operations(data, page_index, ops)
    preview_id = _canonical_preview_id(digest, page_index, ops)
    evidence_impact = _check_evidence_impact(data, page_index, _edited_rects_from_results(results), dw, dh)

    before_b64, bw, bh, before_arr = _render_png_b64(data, page_index, scale=scale)
    after_b64, aw, ah, after_arr = _render_png_b64(edited_bytes, page_index, scale=scale)
    diff_b64 = _render_diff_b64(before_arr, after_arr)

    return {
        "sha256": digest,
        "pageIndex": page_index,
        "previewId": preview_id,
        "tagged": tagged,
        "results": results,
        "evidenceImpact": evidence_impact,
        "beforePngDataUrl": before_b64,
        "afterPngDataUrl": after_b64,
        "diffPngDataUrl": diff_b64,
        "width": aw,
        "height": ah,
        "retainedHistoryNotice": RETAINED_HISTORY_NOTICE,
    }


def native_edit_apply(command: dict[str, Any]) -> dict[str, Any]:
    src_path = str(command.get("path") or "")
    out_path = str(command.get("output") or "")
    expected = str(command.get("expectedSha256") or "")
    preview_id = str(command.get("previewId") or "")
    actor = str(command.get("actor") or "user")
    who = command.get("who")
    if actor not in ("user", "agent"):
        raise NativeEditRefusal("INVALID_ACTOR", "Edit actor must be 'user' or 'agent'.")
    if not expected or len(expected) != 64:
        raise NativeEditRefusal("EXPECTED_SHA_REQUIRED", "Apply requires expectedSha256 of the source PDF.")
    if not out_path:
        raise NativeEditRefusal("OUTPUT_PATH_REQUIRED", "Apply requires a new output PDF path.")
    if pdf_path(out_path) == pdf_path(src_path):
        raise NativeEditRefusal("OVERWRITE_REFUSED", "Edited output path must differ from the source PDF.")

    data, digest = _read_snap(src_path)
    if digest != expected:
        raise NativeEditRefusal("SOURCE_CHANGED", "The source PDF changed since inspection/preview. Reopen and preview again.")

    page_index = int(command.get("pageIndex", 0))
    ops = _normalize_ops(command)
    expected_preview = _canonical_preview_id(digest, page_index, ops)
    if preview_id != expected_preview:
        raise NativeEditRefusal("PREVIEW_MISMATCH", "Preview ID does not match the current source, page, and edit parameters.")

    edited_bytes, results, tagged, dw, dh = _run_operations(data, page_index, ops)
    evidence_impact = _check_evidence_impact(data, page_index, _edited_rects_from_results(results), dw, dh)

    edited_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with pikepdf.open(BytesIO(edited_bytes)) as pdf:
        saved = session_store.read_session(pdf)
        prov: dict[str, Any] = {
            "parentSha256": digest,
            "pageIndex": page_index,
            "targetId": preview_id,
            "before": str(results[0].get("beforeText", results[0].get("kind", "")))[:120],
            "after": str(results[-1].get("afterText", results[-1].get("text", "edited")))[:120],
            "actor": actor,
            "editedAt": edited_at,
        }
        if isinstance(who, str) and who.strip():
            prov["who"] = who.strip()[:80]
        if saved.get("found") and saved.get("payload_intact"):
            pages = saved["session"].get("pages") or []
            if 0 <= page_index < len(pages) and isinstance(pages[page_index].get("id"), str):
                pid = pages[page_index]["id"]
                prov["pageId"] = pid
                prov["evidenceRevisions"] = next_evidence_revisions(pdf, pid, digest, preview_id, edited_at)
        write_edit_provenance(pdf, prov)
        out_buf = BytesIO()
        pdf.save(out_buf)
        final_bytes = out_buf.getvalue()
        if len(final_bytes) > MAX_SOURCE_BYTES:
            raise NativeEditRefusal("OUTPUT_TOO_LARGE", "Edited PDF exceeds maximum supported size.")

    published = publish_new_pdf(
        out_path,
        final_bytes,
        before_publish=lambda: require_current_snapshot(src_path, expected),
    )
    out_sha = sha256(final_bytes).hexdigest()

    return {
        "sha256": digest,
        "output": published,
        "outputSha256": out_sha,
        "pageIndex": page_index,
        "previewId": preview_id,
        "tagged": tagged,
        "results": results,
        "evidenceImpact": evidence_impact,
        "retainedHistoryNotice": RETAINED_HISTORY_NOTICE,
    }


def native_edit_compare(command: dict[str, Any]) -> dict[str, Any]:
    src_bytes, src_sha = read_source_snapshot(str(command.get("sourcePath") or ""))
    edt_bytes, edt_sha = read_source_snapshot(str(command.get("editedPath") or ""))
    page_index = int(command.get("pageIndex", 0))
    scale = float(command.get("scale", 1.5))

    with pikepdf.open(BytesIO(src_bytes)) as ps, pikepdf.open(BytesIO(edt_bytes)) as pe:
        ms = inspect_page(ps, page_index)
        me = inspect_page(pe, page_index)
        provenance = read_edit_provenance(pe)

    b_b64, _bw, _bh, b_arr = _render_png_b64(src_bytes, page_index, scale=scale)
    a_b64, _aw, _ah, a_arr = _render_png_b64(edt_bytes, page_index, scale=scale)
    diff_b64 = _render_diff_b64(b_arr, a_arr)
    changed_pixels = int((np.abs(a_arr - b_arr).max(axis=2) > 8).sum()) if b_arr.shape == a_arr.shape else -1

    before_lines = [ln.text for ln in ms.lines]
    after_lines = [ln.text for ln in me.lines]
    return {
        "sourceSha256": src_sha,
        "editedSha256": edt_sha,
        "pageIndex": page_index,
        "changedPixels": changed_pixels,
        "beforeLineCount": len(before_lines),
        "afterLineCount": len(after_lines),
        "beforeTextPreview": "\n".join(before_lines)[:4000],
        "afterTextPreview": "\n".join(after_lines)[:4000],
        "beforePngDataUrl": b_b64,
        "afterPngDataUrl": a_b64,
        "diffPngDataUrl": diff_b64,
        "provenance": provenance,
        "retainedHistoryNotice": RETAINED_HISTORY_NOTICE,
    }
