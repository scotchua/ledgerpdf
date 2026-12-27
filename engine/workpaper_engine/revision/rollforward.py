"""Accounting workpaper rollforward preview and execution engine (Stage 8).

Strictly conforms to the real LedgerPDF Session schema in
`app/src/renderer/src/session.ts` (`parseSession`), `footing-exceptions.ts`,
`section-signoff-record.ts`, `graphic-stamps.ts`, and `handoff.ts`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pikepdf
from pikepdf import Name
from PIL import ImageChops
import pypdfium2 as pdfium

from .. import binder as binder_mod
from .. import session_store
from ..pdf_snapshot import read_pdf_snapshot
from .descriptors import RevisionInputError, _image_stream_sha256, _page_geometry
from ..form_calc import AppearanceReadBudget
from .diff_engine import _render_rgb, compare_aligned_pair

_VALID_MARK_KINDS = frozenset({"tick", "cross", "text", "note", "conn", "date", "graphic"})
_VALID_SHAPE_KINDS = frozenset({"rect", "ellipse", "line", "arrow", "highlight", "textbox"})
_VALID_SHAPE_COLORS = frozenset({"red", "green", "blue", "black", "orange", "grey"})
_VALID_TAPE_OPS = frozenset({"+", "-", "×", "÷"})


def _rotate_normalized_point(nx: float, ny: float, delta_deg: int) -> tuple[float, float]:
    """Transform normalized top-left point (nx, ny) by quarter-turn rotation delta."""
    d = delta_deg % 360
    if d == 90:
        return round(1.0 - ny, 6), round(nx, 6)
    if d == 180:
        return round(1.0 - nx, 6), round(1.0 - ny, 6)
    if d == 270:
        return round(ny, 6), round(1.0 - nx, 6)
    return round(nx, 6), round(ny, 6)


def _rotate_normalized_rect(rect: list[float], delta_deg: int) -> list[float]:
    """Rotate normalized [l, t, r, b] rect by quarter-turn delta and normalize."""
    x0, y0, x1, y1 = rect
    p1 = _rotate_normalized_point(x0, y0, delta_deg)
    p2 = _rotate_normalized_point(x1, y1, delta_deg)
    nx0, nx1 = min(p1[0], p2[0]), max(p1[0], p2[0])
    ny0, ny1 = min(p1[1], p2[1]), max(p1[1], p2[1])
    return [round(nx0, 6), round(ny0, 6), round(nx1, 6), round(ny1, 6)]


def _is_valid_rect(raw: Any) -> bool:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return False
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in raw):
        return False
    x0, y0, x1, y1 = (float(v) for v in raw)
    return 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0


def _is_valid_point(nx: Any, ny: Any) -> bool:
    return (
        isinstance(nx, (int, float)) and not isinstance(nx, bool) and math.isfinite(float(nx))
        and isinstance(ny, (int, float)) and not isinstance(ny, bool) and math.isfinite(float(ny))
        and 0.0 <= float(nx) <= 1.0 and 0.0 <= float(ny) <= 1.0
    )


def _normalize_for_digest(value: Any) -> Any:
    """Normalize whole-number floats to ints so Python and JS JSON serialize identically."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_normalize_for_digest(v) for v in value]
    if isinstance(value, tuple):
        return [_normalize_for_digest(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _normalize_for_digest(v) for k, v in value.items()}
    return value


def _canon_preview_digest(
    before_sha: str,
    after_sha: str,
    items: list[dict[str, Any]],
    page_index_map: dict[str, int] | None = None,
) -> str:
    """Compute tamper-evident SHA-256 over the FULL canonical preview contents (RF-8, RF-16)."""
    canonical_items = []
    for it in items:
        canonical_items.append({
            "itemId": it.get("itemId"),
            "kind": it.get("kind"),
            "classification": it.get("classification"),
            "reason": it.get("reason"),
            "beforePage": it.get("beforePage"),
            "afterPage": it.get("afterPage"),
            "targetBeforePage": it.get("targetBeforePage"),
            "targetAfterPage": it.get("targetAfterPage"),
            "rotationDelta": it.get("rotationDelta", 0),
            "beforePoint": it.get("beforePoint"),
            "afterPoint": it.get("afterPoint"),
            "beforePoint2": it.get("beforePoint2"),
            "afterPoint2": it.get("afterPoint2"),
            "beforeRect": it.get("beforeRect"),
            "afterRect": it.get("afterRect"),
            "droppedDetails": it.get("droppedDetails") or [],
            "payload": it.get("payload"),
        })
    doc: dict[str, Any] = {
        "beforeSha256": str(before_sha).lower(),
        "afterSha256": str(after_sha).lower(),
        "items": canonical_items,
    }
    if page_index_map is not None:
        doc["pageIndexMap"] = {str(k): int(v) for k, v in sorted(page_index_map.items())}
    blob = json.dumps(
        _normalize_for_digest(doc),
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return sha256(blob).hexdigest()


def _load_prior_session(prior_binder_path: str | Path | None, prior_session: dict[str, Any] | None) -> dict[str, Any]:
    if prior_session is not None:
        return prior_session
    if prior_binder_path is None:
        raise RevisionInputError("MISSING_PRIOR_BINDER", "Provide prior_binder_path or prior_session.")
    with pikepdf.open(str(prior_binder_path)) as pdf:
        read = session_store.read_session(pdf)
    if not read or not read.get("session"):
        raise RevisionInputError("NO_EMBEDDED_SESSION", "Prior PDF has no recoverable LedgerPDF working session.")
    return read["session"]


def _image_pixels_signature(pikepdf_doc: pikepdf.Pdf, page_idx: int) -> str:
    """Sorted digest of decoded /Image XObject pixel bytes (immune to zlib recompression)."""
    res = pikepdf_doc.pages[page_idx].obj.get("/Resources")
    if not hasattr(res, "get"):
        return ""
    xo = res.get("/XObject")
    if not hasattr(xo, "get"):
        return ""
    digests: list[str] = []
    for obj in xo.values():
        if not (hasattr(obj, "get") and obj.get("/Subtype") == Name("/Image")):
            continue
        try:
            pdf_img = pikepdf.PdfImage(obj)
            pil = pdf_img.as_pil_image().convert("RGB")
            raw = pil.tobytes()
            digests.append(f"{pil.size[0]}x{pil.size[1]}:{sha256(raw).hexdigest()}")
        except Exception:
            try:
                raw = bytes(obj.read_bytes())
                digests.append(f"raw:{len(raw)}:{sha256(raw).hexdigest()}")
            except Exception:
                continue
    if not digests:
        return ""
    digests.sort()
    return sha256("|".join(digests).encode("ascii")).hexdigest()


def _page_identity_signature(pdf_bytes: bytes, pikepdf_doc: pikepdf.Pdf, page_idx: int) -> tuple[str, str]:
    """Content-only page identity (normalized native text hash + decoded image pixel hash)."""
    with pdfium.PdfDocument(pdf_bytes) as fdoc:
        fp = fdoc[page_idx]
        tp = fp.get_textpage()
        try:
            count = tp.count_chars()
            raw_text = tp.get_text_range(0, min(count, 200_000)) if count > 0 else ""
        finally:
            tp.close()
            fp.close()
    norm_text = "\n".join(ln.strip() for ln in raw_text.splitlines() if ln.strip())
    text_hash = sha256(norm_text.encode("utf-8")).hexdigest() if norm_text else ""
    img_hash = _image_pixels_signature(pikepdf_doc, page_idx)
    return text_hash, img_hash


def _verify_prior_binder_matches_before(
    prior_binder_path: str | Path,
    prior_session: dict[str, Any],
    before_pdf_path: str | Path,
    expected_before_sha256: str,
    expected_before_page_count: int,
) -> None:
    """Verify the prior binder's cleaned, un-turned content matches the 'before' PDF (RF-6, RF-14)."""
    b_bytes, b_sha = read_pdf_snapshot(str(before_pdf_path), operation="Verify rollforward before PDF")
    if b_sha != expected_before_sha256.lower():
        raise RevisionInputError("SOURCE_CHANGED", "The 'before' PDF changed since alignment.")
    pb_bytes, _pb_sha = read_pdf_snapshot(str(prior_binder_path), operation="Verify prior binder PDF")

    sess_pages = prior_session.get("pages", [])
    if len(sess_pages) != expected_before_page_count:
        raise RevisionInputError(
            "PRIOR_BINDER_MISMATCH",
            f"Prior binder session lists {len(sess_pages)} pages, expected {expected_before_page_count}.",
        )

    # Produce an in-memory cleaned copy of the prior binder with all LedgerPDF annotations,
    # session data, and per-page binder rotation deltas removed so genuine app-saved binders
    # (with marks, tapes, shapes, page numbers, and turned pages) pass while altered images
    # or vector-only pages are refused (RF-6 & RF-14).
    with pikepdf.open(BytesIO(pb_bytes), attempt_recovery=False) as pb_pdf:
        if len(pb_pdf.pages) != expected_before_page_count:
            raise RevisionInputError(
                "PRIOR_BINDER_MISMATCH",
                f"Prior binder has {len(pb_pdf.pages)} pages, expected {expected_before_page_count} matching the before PDF.",
            )
        session_store.strip_wpt_annotations(pb_pdf)
        session_store.strip_embedded_session(pb_pdf)
        for idx in range(expected_before_page_count):
            b_rot = int(sess_pages[idx].get("rotate", 0)) % 360
            if b_rot:
                cur_rot = int(pb_pdf.pages[idx].obj.get(Name.Rotate, 0))
                pb_pdf.pages[idx].obj[Name.Rotate] = (cur_rot - b_rot) % 360
        clean_buf = BytesIO()
        pb_pdf.save(clean_buf)
        clean_pb_bytes = clean_buf.getvalue()

    with pikepdf.open(BytesIO(b_bytes), attempt_recovery=False) as b_pdf, \
         pikepdf.open(BytesIO(clean_pb_bytes), attempt_recovery=False) as clean_pb_pdf:
        if len(b_pdf.pages) != expected_before_page_count:
            raise RevisionInputError("PRIOR_BINDER_MISMATCH", "Before PDF page count disagrees with alignment.")

        # If all binder pages come from one source whose fingerprint matches the before PDF,
        # require exact un-reordered indices [0, 1, ..., N-1].
        sources_by_id = {str(s.get("id")): s for s in prior_session.get("sources", []) if isinstance(s, dict)}
        src_ids = {str(p.get("source")) for p in sess_pages}
        if len(src_ids) == 1:
            sole_src = sources_by_id.get(next(iter(src_ids)))
            sole_fp = (sole_src or {}).get("fingerprint") or {}
            if sole_fp.get("sha256") == b_sha:
                indices = [p.get("index") for p in sess_pages]
                if indices != list(range(expected_before_page_count)):
                    raise RevisionInputError(
                        "PRIOR_BINDER_MISMATCH",
                        "Prior binder pages are reordered relative to the compared before PDF.",
                    )

        # Page-by-page verification: text, image XObject digest (EVEN on text pages!),
        # AND rendered RGB content pixels (catches vector-only & mixed text+image differences!).
        for idx in range(expected_before_page_count):
            b_txt, b_img = _page_identity_signature(b_bytes, b_pdf, idx)
            p_txt, p_img = _page_identity_signature(clean_pb_bytes, clean_pb_pdf, idx)
            if b_txt != p_txt:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} text content does not match before PDF page {idx + 1}.",
                )
            if b_img != p_img:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} image content does not match before PDF page {idx + 1}.",
                )
            img_b = _render_rgb(b_bytes, idx, 512)
            img_p = _render_rgb(clean_pb_bytes, idx, 512)
            if img_b.size != img_p.size:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} rendered dimensions differ from before PDF page {idx + 1}.",
                )
            diff_arr = np.asarray(ImageChops.difference(img_b, img_p).convert("L"), dtype=np.uint8)
            if int(diff_arr.max()) > 2:
                raise RevisionInputError(
                    "PRIOR_BINDER_MISMATCH",
                    f"Prior binder page {idx + 1} visual content does not match before PDF page {idx + 1}.",
                )


def _compute_changed_before_pages(
    alignment: dict[str, Any],
    before_pdf_path: str | Path,
    after_pdf_path: str | Path,
) -> set[int]:
    """Compute changed 'before' pages directly across every matched pair (RF-7)."""
    changed: set[int] = set()
    before_budget = AppearanceReadBudget()
    after_budget = AppearanceReadBudget()
    for m in alignment.get("mappings", []):
        bi = int(m["beforePage"])
        ai = int(m["afterPage"])
        try:
            diff = compare_aligned_pair(
                before_pdf_path,
                after_pdf_path,
                bi,
                ai,
                suppress_scan_noise=False,
                suppress_background=False,
                before_appearance_budget=before_budget,
                after_appearance_budget=after_budget,
            )
            if diff.get("verdict") != "unchanged":
                changed.add(bi)
        except Exception:
            changed.add(bi)
    return changed


def _format_tape_lines(tape: dict[str, Any]) -> list[str]:
    """Format simple printable appearance lines for binder.export_binder."""
    lines: list[str] = []
    if tape.get("title"):
        lines.append(str(tape["title"])[:28])
    total = Decimal("0")
    entries = tape.get("entries") or []
    for e in entries:
        op = str(e.get("op", "+"))
        val = Decimal(str(e.get("value", 0)))
        if op == "-":
            total -= val
        elif op == "×":
            total *= val
        elif op == "÷" and val != 0:
            total /= val
        else:
            total += val
        lines.append(f"{op} {val:,.2f}")
    lines.append(f"= {total:,.2f}")
    return lines


def _valid_followup(fu: Any) -> bool:
    if not isinstance(fu, dict):
        return False
    actor = fu.get("actor")
    if actor not in ("human", "agent"):
        return False
    if (actor == "agent") != bool(fu.get("run")):
        return False
    for k in ("reason", "by", "at"):
        if not isinstance(fu.get(k), str) or not fu[k].strip():
            return False
    return True


def preview_rollforward(
    alignment: dict[str, Any],
    *,
    prior_binder_path: str | Path | None = None,
    prior_session: dict[str, Any] | None = None,
    before_pdf_path: str | Path | None = None,
    after_pdf_path: str | Path | None = None,
    changed_before_pages: set[int] | None = None,
) -> dict[str, Any]:
    """Inventory and classify EVERY prior workpaper session item for rollforward."""
    sess = _load_prior_session(prior_binder_path, prior_session)

    # Marks on a cropped page are placed on its visible part, and the pages compared here are whole.
    for number, page in enumerate(sess.get("pages", []), 1):
        origin = page.get("evidenceOrigin") if isinstance(page, dict) else None
        if isinstance(page, dict) and (page.get("crop") is not None or
                                       isinstance(origin, dict) and origin.get("kept") is not None):
            raise RevisionInputError(
                "PRIOR_BINDER_CROPPED",
                f"Page {number} of the prior binder is cropped, so its marks cannot be lined up with the whole "
                "page. Remove the crop in the prior binder, save it, and try again.",
            )

    # RF-6 & RF-14: Tie cleaned, un-turned prior binder to the compared "before" PDF.
    if prior_binder_path is not None:
        if before_pdf_path is None:
            raise RevisionInputError(
                "MISSING_BEFORE_PDF",
                "before_pdf_path is required to verify the prior binder matches the compared before PDF.",
            )
        _verify_prior_binder_matches_before(
            prior_binder_path,
            sess,
            before_pdf_path,
            str(alignment["beforeSha256"]),
            int(alignment["beforePageCount"]),
        )

    # RF-7: Compute changed pages directly from matched PDF pairs whenever paths are available.
    computed_changed: set[int] = set()
    if before_pdf_path is not None and after_pdf_path is not None:
        computed_changed = _compute_changed_before_pages(alignment, before_pdf_path, after_pdf_path)
    changed_pages = computed_changed | set(changed_before_pages or ())

    # Map prior page ID -> (physical 0-based page index, binder rotation delta)
    pages = sess.get("pages", [])
    page_id_to_idx: dict[str, int] = {}
    binder_rot_by_idx: dict[int, int] = {}
    for idx, p in enumerate(pages):
        pid = p.get("id")
        if pid is not None:
            page_id_to_idx[str(pid)] = idx
        binder_rot_by_idx[idx] = int(p.get("rotate", 0)) % 360

    by_before: dict[int, dict[str, Any]] = {}
    for m in alignment.get("mappings", []):
        by_before[int(m["beforePage"])] = m
    ambiguous_before = {int(u["beforePage"]) for u in alignment.get("unresolved", []) if u.get("side") == "before"}
    graphic_assets: dict[str, Any] = sess.get("graphicAssets") or {}
    prior_marks_by_id = {str(m.get("id")): m for m in (sess.get("marks") or []) if m.get("id")}
    prior_tapes_by_id = {str(t.get("id")): t for t in (sess.get("tapes") or []) if t.get("id")}
    page_index_map = {str(int(m["beforePage"])): int(m["afterPage"]) for m in alignment.get("mappings", [])}

    items: list[dict[str, Any]] = []
    dropped_notices: list[str] = []

    def _note_dropped(msg: str, item_drops: list[str]) -> None:
        item_drops.append(msg)
        if msg not in dropped_notices:
            dropped_notices.append(msg)

    def _classify_target(
        before_idx: int | None,
        *,
        force_policy_refuse: str | None = None,
        force_unsupported: str | None = None,
        check_changed: bool = False,
    ) -> tuple[str, str, int | None, int]:
        if force_policy_refuse:
            return "refused_policy", force_policy_refuse, None, 0
        if force_unsupported:
            return "unsupported", force_unsupported, None, 0
        if before_idx is None:
            return "unsupported", "item_missing_page_reference", None, 0
        if before_idx in ambiguous_before:
            return "uncertain", "ambiguous_target_page_alignment", None, 0
        m = by_before.get(before_idx)
        if m is None:
            return "obsolete", "prior_page_removed_in_revision", None, 0
        # RF-14: Account for the prior binder page's own rotation delta!
        align_rot = int(m.get("rotationDelta", 0)) % 360
        binder_rot = binder_rot_by_idx.get(before_idx, 0)
        net_rot_delta = (align_rot - binder_rot) % 360
        if m.get("needsReview"):
            return "uncertain", "target_alignment_needs_review", int(m["afterPage"]), net_rot_delta
        if check_changed and before_idx in changed_pages:
            return "uncertain", "page_content_changed_fresh_corroboration_required", int(m["afterPage"]), net_rot_delta
        return "transferable", "target_aligned_high_confidence", int(m["afterPage"]), net_rot_delta

    # 1. Bookmarks (`UserBookmark[]`) — safe label (no private notes)
    for i, bm in enumerate(sess.get("bookmarks") or []):
        b_idx = page_id_to_idx.get(str(bm.get("page", "")))
        cls, reason, a_idx, rot = _classify_target(b_idx, check_changed=False)
        items.append({
            "itemId": f"bm:{bm.get('id', i)}",
            "kind": "bookmark",
            "label": str(bm.get("title", f"Bookmark {i + 1}"))[:120],
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "classification": cls,
            "reason": reason,
            "droppedDetails": [],
            "payload": bm,
        })

    # 2. Review marks (`Mark[]`) — RF-16 (refTarget/peerMarkId disclosure), RF-18 (no note text in label!)
    for i, mk in enumerate(sess.get("marks") or []):
        mk_kind = str(mk.get("kind", ""))
        b_idx = page_id_to_idx.get(str(mk.get("page", "")))
        unsupported = None
        if mk_kind not in _VALID_MARK_KINDS:
            unsupported = f"unsupported_mark_kind:{mk_kind}"
        elif mk_kind == "graphic" and str(mk.get("assetId", "")) not in graphic_assets:
            unsupported = "missing_graphic_asset"
        elif not _is_valid_point(mk.get("nx"), mk.get("ny")):
            unsupported = "invalid_mark_coordinates"
        cls, reason, a_idx, rot = _classify_target(b_idx, force_unsupported=unsupported, check_changed=True)
        bp = [float(mk["nx"]), float(mk["ny"])] if _is_valid_point(mk.get("nx"), mk.get("ny")) else None
        ap = list(_rotate_normalized_point(bp[0], bp[1], rot)) if (bp is not None and a_idx is not None) else None
        drops: list[str] = []
        if mk.get("refTarget") is not None:
            rt_idx = page_id_to_idx.get(str(mk.get("refTarget")))
            if rt_idx is None or rt_idx not in by_before:
                _note_dropped(f"Mark {mk.get('id', i)}: refTarget dropped (target page not aligned in revision).", drops)
        if mk.get("peerMarkId") is not None:
            peer_id = str(mk.get("peerMarkId"))
            peer = prior_marks_by_id.get(peer_id)
            peer_b_idx = page_id_to_idx.get(str((peer or {}).get("page", "")))
            if peer is None or peer_b_idx is None or peer_b_idx not in by_before:
                _note_dropped(f"Connector mark {mk.get('id', i)}: peerMarkId dropped (peer mark unavailable in revision).", drops)
            else:
                _note_dropped(f"Connector mark {mk.get('id', i)}: peerMarkId requires both paired marks to be selected.", drops)
        items.append({
            "itemId": f"mark:{mk.get('id', i)}",
            "kind": "mark",
            "label": f"{mk_kind} mark on p.{(b_idx or 0) + 1}",
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp,
            "afterPoint": ap,
            "classification": cls,
            "reason": reason,
            "droppedDetails": drops,
            "payload": mk,
        })

    # 3. Cross-reference links (`Link[]`) — RF-4 (`rect`/`target`), RF-14, RF-16 (connector ids)
    for i, lnk in enumerate(sess.get("links") or []):
        b_from = page_id_to_idx.get(str(lnk.get("page", "")))
        b_to = page_id_to_idx.get(str(lnk.get("target", "")))
        rect = lnk.get("rect")
        drops = []
        if lnk.get("connectorFromMarkId") or lnk.get("connectorToMarkId"):
            _note_dropped(
                f"Link {lnk.get('id', i)}: connectorFromMarkId/connectorToMarkId require both marks to be selected.",
                drops,
            )
        if not _is_valid_rect(rect):
            items.append({
                "itemId": f"link:{lnk.get('id', i)}",
                "kind": "link",
                "label": f"Cross-reference p.{(b_from or 0) + 1} -> p.{(b_to or 0) + 1}",
                "beforePage": b_from,
                "afterPage": None,
                "targetBeforePage": b_to,
                "targetAfterPage": None,
                "rotationDelta": 0,
                "beforeRect": None,
                "afterRect": None,
                "classification": "unsupported",
                "reason": "missing_or_invalid_link_rect",
                "droppedDetails": drops,
                "payload": lnk,
            })
            continue
        cls1, r1, a_from, rot1 = _classify_target(b_from, check_changed=True)
        cls2, r2, a_to, _rot2 = _classify_target(b_to, check_changed=True)
        if cls1 == "transferable" and cls2 == "transferable":
            cls, reason = "transferable", "both_link_endpoints_aligned_and_unchanged"
        elif "obsolete" in (cls1, cls2):
            cls, reason = "obsolete", "link_endpoint_removed"
        elif "unsupported" in (cls1, cls2):
            cls, reason = "unsupported", f"{r1}; {r2}"
        else:
            cls, reason = "uncertain", f"{r1}; {r2}"
        b_rect = [float(v) for v in rect]
        a_rect = _rotate_normalized_rect(b_rect, rot1) if a_from is not None else None
        items.append({
            "itemId": f"link:{lnk.get('id', i)}",
            "kind": "link",
            "label": f"Cross-reference p.{(b_from or 0) + 1} -> p.{(b_to or 0) + 1}",
            "beforePage": b_from,
            "afterPage": a_from,
            "targetBeforePage": b_to,
            "targetAfterPage": a_to,
            "rotationDelta": rot1,
            "beforeRect": b_rect,
            "afterRect": a_rect,
            "classification": cls,
            "reason": reason,
            "droppedDetails": drops,
            "payload": lnk,
        })

    # 4. Calculator tapes (`Tape[]`) — RF-3, RF-7, RF-14, RF-16 (disclose dropped source links)
    for i, tape in enumerate(sess.get("tapes") or []):
        b_idx = page_id_to_idx.get(str(tape.get("page", "")))
        unsupported = None if _is_valid_point(tape.get("nx"), tape.get("ny")) else "invalid_tape_coordinates"
        cls, reason, a_idx, rot = _classify_target(b_idx, force_unsupported=unsupported, check_changed=True)
        bp = [float(tape["nx"]), float(tape["ny"])] if _is_valid_point(tape.get("nx"), tape.get("ny")) else None
        ap = list(_rotate_normalized_point(bp[0], bp[1], rot)) if (bp is not None and a_idx is not None) else None
        entries = tape.get("entries") or []
        drops = []
        src_link_count = sum(1 for e in entries if isinstance(e, dict) and e.get("source") is not None)
        has_stated = isinstance(tape.get("footing"), dict) and tape["footing"].get("statedSource") is not None
        if src_link_count or has_stated:
            parts = []
            if src_link_count:
                parts.append(f"{src_link_count} entry source link(s)")
            if has_stated:
                parts.append("stated-total source link")
            _note_dropped(
                f"Tape {tape.get('id', i)}: {', '.join(parts)} dropped because revised PDF bytes differ.",
                drops,
            )
        items.append({
            "itemId": f"tape:{tape.get('id', i)}",
            "kind": "tape",
            "label": f"Calculator tape on p.{(b_idx or 0) + 1} ({len(entries)} lines)",
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp,
            "afterPoint": ap,
            "classification": cls,
            "reason": reason,
            "droppedDetails": drops,
            "payload": tape,
        })

    # 5. Drawn shapes (`Shape[]`) — RF-3, RF-7, RF-14, RF-18 (safe label)
    for i, sh in enumerate(sess.get("shapes") or []):
        sh_kind = str(sh.get("kind", ""))
        b_idx = page_id_to_idx.get(str(sh.get("page", "")))
        unsupported = None
        if sh_kind not in _VALID_SHAPE_KINDS:
            unsupported = f"unsupported_shape_kind:{sh_kind}"
        elif not (_is_valid_point(sh.get("nx"), sh.get("ny")) and _is_valid_point(sh.get("nx2"), sh.get("ny2"))):
            unsupported = "invalid_shape_coordinates"
        cls, reason, a_idx, rot = _classify_target(b_idx, force_unsupported=unsupported, check_changed=True)
        bp1 = [float(sh["nx"]), float(sh["ny"])] if _is_valid_point(sh.get("nx"), sh.get("ny")) else None
        bp2 = [float(sh["nx2"]), float(sh["ny2"])] if _is_valid_point(sh.get("nx2"), sh.get("ny2")) else None
        ap1 = list(_rotate_normalized_point(bp1[0], bp1[1], rot)) if (bp1 is not None and a_idx is not None) else None
        ap2 = list(_rotate_normalized_point(bp2[0], bp2[1], rot)) if (bp2 is not None and a_idx is not None) else None
        items.append({
            "itemId": f"shape:{sh.get('id', i)}",
            "kind": "shape",
            "label": f"{sh_kind} shape on p.{(b_idx or 0) + 1}",
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "beforePoint": bp1,
            "afterPoint": ap1,
            "beforePoint2": bp2,
            "afterPoint2": ap2,
            "classification": cls,
            "reason": reason,
            "droppedDetails": [],
            "payload": sh,
        })

    # 6. Graphic stamp palette definitions (`GraphicStamp[]`) — RF-3
    for i, gs in enumerate(sess.get("graphicStamps") or []):
        aid = str(gs.get("assetId", ""))
        has_asset = aid in graphic_assets
        items.append({
            "itemId": f"gstamp:{gs.get('label', i)}",
            "kind": "graphic_stamp",
            "label": f"Graphic stamp '{gs.get('label', i + 1)}'"[:120],
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "transferable" if has_asset else "unsupported",
            "reason": "graphic_palette_definition" if has_asset else "missing_graphic_asset",
            "droppedDetails": [],
            "payload": {"stamp": gs, "asset": graphic_assets.get(aid)},
        })

    # 6b. Tick mark legend (`session["legend"]`) and custom stamps (`session["stamps"]`) — RF-16
    if isinstance(sess.get("legend"), dict) and len(sess["legend"]) > 0:
        items.append({
            "itemId": "legend:current",
            "kind": "legend",
            "label": f"Tick mark legend ({len(sess['legend'])} entries)",
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "transferable",
            "reason": "binder_tick_legend",
            "droppedDetails": [],
            "payload": dict(sess["legend"]),
        })
    if isinstance(sess.get("stamps"), list) and len(sess["stamps"]) > 0:
        items.append({
            "itemId": "stamps:current",
            "kind": "stamps",
            "label": f"Custom stamp palette ({len(sess['stamps'])} stamps)",
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "transferable",
            "reason": "binder_custom_stamps",
            "droppedDetails": [],
            "payload": list(sess["stamps"]),
        })

    # 7. Footing exceptions (`FootingException[]`) — RF-1, RF-16 (followUps), RF-18 (safe label!)
    for i, exc in enumerate(sess.get("footingExceptions") or []):
        has_disp = exc.get("disposition") is not None
        is_detached = exc.get("removedPage") is not None
        b_idx = page_id_to_idx.get(str(exc.get("page", "")))
        drops = []
        if has_disp:
            disp_decision = str((exc.get("disposition") or {}).get("decision", "closed"))
            cls, reason, a_idx, rot = _classify_target(
                b_idx,
                force_policy_refuse=f"prior_disposition_{disp_decision}_never_transfers_automatically",
            )
            status_label = disp_decision
        elif is_detached:
            cls, reason, a_idx, rot = "obsolete", "detached_exception_prior_page_removed", None, 0
            status_label = "open_detached"
        else:
            cls, reason, a_idx, rot = _classify_target(b_idx, check_changed=True)
            status_label = "open"
            raw_fus = exc.get("followUps") or []
            bad_fus = sum(1 for fu in raw_fus if not _valid_followup(fu))
            if bad_fus:
                _note_dropped(f"Exception {exc.get('id', i)}: {bad_fus} malformed follow-up entry dropped.", drops)
            if exc.get("proposals"):
                _note_dropped(f"Exception {exc.get('id', i)}: prior agent disposition proposal(s) dropped.", drops)
            if exc.get("tapeId") is not None:
                tid = str(exc["tapeId"])
                t_obj = prior_tapes_by_id.get(tid)
                t_b_idx = page_id_to_idx.get(str((t_obj or {}).get("page", "")))
                if t_obj is None or t_b_idx is None or t_b_idx not in by_before:
                    _note_dropped(
                        f"Exception {exc.get('id', i)}: tapeId '{tid}' link will be dropped (tape unavailable in revision).",
                        drops,
                    )
                else:
                    _note_dropped(
                        f"Exception {exc.get('id', i)}: tapeId '{tid}' link will be lost unless tape '{tid}' is also selected.",
                        drops,
                    )
            if exc.get("markId") is not None:
                mid = str(exc["markId"])
                m_obj = prior_marks_by_id.get(mid)
                m_b_idx = page_id_to_idx.get(str((m_obj or {}).get("page", "")))
                if m_obj is None or m_b_idx is None or m_b_idx not in by_before:
                    _note_dropped(
                        f"Exception {exc.get('id', i)}: markId '{mid}' link will be dropped (mark unavailable in revision).",
                        drops,
                    )
                else:
                    _note_dropped(
                        f"Exception {exc.get('id', i)}: markId '{mid}' link will be lost unless mark '{mid}' is also selected.",
                        drops,
                    )
        items.append({
            "itemId": f"exc:{exc.get('id', i)}",
            "kind": "footing_exception",
            "status": status_label,
            "label": f"Footing exception {exc.get('id', i)} ({status_label})",
            "beforePage": b_idx,
            "afterPage": a_idx,
            "rotationDelta": rot,
            "classification": cls,
            "reason": reason,
            "droppedDetails": drops,
            "payload": exc,
        })

    # 8. Page statuses (`Record<pageId, PageStatus>`) — RF-3: ALWAYS refused_policy!
    for pid, st_obj in (sess.get("statuses") or {}).items():
        b_idx = page_id_to_idx.get(str(pid))
        st_id = str((st_obj or {}).get("status", "status"))
        items.append({
            "itemId": f"status:{pid}",
            "kind": "page_status",
            "label": f"Page status ({st_id}) on p.{(b_idx or 0) + 1}",
            "beforePage": b_idx,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "page_status_never_transfers_automatically",
            "droppedDetails": [],
            "payload": st_obj,
        })

    # 9. Section sign-offs (`SectionSignoff[]`) — RF-3: ALWAYS refused_policy!
    for i, so in enumerate(sess.get("sectionSignoffs") or []):
        role = str(so.get("role", "reviewer"))
        items.append({
            "itemId": f"signoff:{so.get('id', i)}",
            "kind": "section_signoff",
            "label": f"Section sign-off {so.get('id', i)} ({role})",
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "section_signoff_never_transfers_automatically",
            "droppedDetails": [],
            "payload": so,
        })

    # 10. Compilation handoff (`CompilationHandoff`) — RF-3: ALWAYS refused_policy!
    if sess.get("handoff") is not None:
        items.append({
            "itemId": "handoff:current",
            "kind": "handoff",
            "label": "Compilation handoff record",
            "beforePage": None,
            "afterPage": None,
            "rotationDelta": 0,
            "classification": "refused_policy",
            "reason": "compilation_handoff_bound_to_prior_inputs",
            "droppedDetails": [],
            "payload": sess["handoff"],
        })

    counts = {
        "total": len(items),
        "transferable": sum(1 for it in items if it["classification"] == "transferable"),
        "uncertain": sum(1 for it in items if it["classification"] == "uncertain"),
        "obsolete": sum(1 for it in items if it["classification"] == "obsolete"),
        "refused_policy": sum(1 for it in items if it["classification"] == "refused_policy"),
        "unsupported": sum(1 for it in items if it["classification"] == "unsupported"),
    }
    preview_id = _canon_preview_digest(
        str(alignment["beforeSha256"]),
        str(alignment["afterSha256"]),
        items,
        page_index_map,
    )

    return {
        "previewId": preview_id,
        "beforeSha256": alignment["beforeSha256"],
        "afterSha256": alignment["afterSha256"],
        "pageIndexMap": page_index_map,
        "changedBeforePages": sorted(changed_pages),
        "droppedNotices": dropped_notices,
        "counts": counts,
        "items": items,
    }


def apply_rollforward(
    preview: dict[str, Any],
    *,
    revised_after_path: str | Path,
    output_binder_path: str | Path,
    selected_item_ids: list[str],
    expected_preview_id: str,
    expected_after_sha256: str,
    actor_kind: str = "human",
    agent_run: str | None = None,
    prior_binder_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create a NEW valid LedgerPDF working binder containing only explicitly selected eligible items."""
    if actor_kind not in ("human", "agent"):
        raise RevisionInputError("INVALID_ACTOR", "actorKind must be 'human' or 'agent'.")

    # RF-8: Recompute and verify canonical previewId over ALL items (classification + payload!).
    items_list = preview.get("items")
    if not isinstance(items_list, list):
        raise RevisionInputError("PREVIEW_TAMPERED", "Preview items list is missing or malformed.")
    computed_pid = _canon_preview_digest(
        str(preview.get("beforeSha256", "")),
        str(preview.get("afterSha256", "")),
        items_list,
        preview.get("pageIndexMap"),
    )
    if (
        expected_preview_id != preview.get("previewId")
        or computed_pid != preview.get("previewId")
        or computed_pid != expected_preview_id
    ):
        raise RevisionInputError("PREVIEW_TAMPERED", "Rollforward preview digest does not match its contents.")

    after_resolved = Path(revised_after_path).expanduser().resolve()
    after_bytes, cur_after_sha = read_pdf_snapshot(str(after_resolved), operation="Rollforward revised source")
    if cur_after_sha != expected_after_sha256.lower() or cur_after_sha != str(preview.get("afterSha256", "")).lower():
        raise RevisionInputError("AFTER_HASH_CHANGED", "Revised PDF changed since preview.")

    dest = Path(output_binder_path).expanduser().resolve()
    if os.path.lexists(dest):
        raise RevisionInputError("OUTPUT_EXISTS", f"Destination already exists: {dest.name}")

    with pikepdf.open(BytesIO(after_bytes), attempt_recovery=False) as pdf:
        after_page_count = len(pdf.pages)
        page_sizes: list[tuple[float, float]] = []
        for idx in range(after_page_count):
            _m, _c, _eff, _rot, _uu, disp = _page_geometry(pdf.pages[idx].obj)
            page_sizes.append((float(disp[0]), float(disp[1])))

    # RF-5: Strictly validate EVERY selected item BEFORE writing anything!
    by_id = {str(it["itemId"]): it for it in items_list}
    selected_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    _palette_kinds = {"graphic_stamp", "legend", "stamps"}
    for item_id in selected_item_ids:
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        item = by_id.get(item_id)
        if item is None:
            raise RevisionInputError("UNKNOWN_ITEM", f"Unknown rollforward item: {item_id}")
        cls = item.get("classification")
        if cls in ("refused_policy", "obsolete", "unsupported"):
            raise RevisionInputError(
                "ITEM_NOT_ELIGIBLE",
                f"Selected item {item_id} cannot be transferred automatically ({cls}: {item.get('reason')}).",
            )
        kind = str(item.get("kind", ""))
        if kind not in _palette_kinds:
            a_page = item.get("afterPage")
            if not isinstance(a_page, int) or not (0 <= a_page < after_page_count):
                raise RevisionInputError(
                    "MISSING_TARGET_PAGE",
                    f"Selected item {item_id} has no valid target page in the revised PDF.",
                )
        if kind == "link":
            t_page = item.get("targetAfterPage")
            if not isinstance(t_page, int) or not (0 <= t_page < after_page_count):
                raise RevisionInputError(
                    "MISSING_TARGET_PAGE",
                    f"Selected link {item_id} has no valid destination page in the revised PDF.",
                )
            if not _is_valid_rect(item.get("afterRect")):
                raise RevisionInputError(
                    "INVALID_LINK_RECT",
                    f"Selected link {item_id} has no valid rotated rectangle.",
                )
        selected_items.append(item)

    # Read prior pageId -> new pageId map & optional graphicAssets for remapping refTarget (RF-16)
    prior_graphic_assets: dict[str, Any] = {}
    old_page_id_to_new: dict[str, str] = {}
    if prior_binder_path is not None:
        prior_sess = _load_prior_session(prior_binder_path, None)
        prior_graphic_assets = dict(prior_sess.get("graphicAssets") or {})
        prior_idx_to_after: dict[int, int] = {}
        raw_page_map = preview.get("pageIndexMap")
        if isinstance(raw_page_map, dict):
            for k, v in raw_page_map.items():
                prior_idx_to_after[int(k)] = int(v)
        else:
            for it in items_list:
                if it.get("beforePage") is not None and it.get("afterPage") is not None:
                    prior_idx_to_after[int(it["beforePage"])] = int(it["afterPage"])
        for idx, p in enumerate(prior_sess.get("pages") or []):
            if p.get("id") and idx in prior_idx_to_after:
                old_page_id_to_new[str(p["id"])] = f"rf_p_{prior_idx_to_after[idx]}"

    # Build strict real Session pages & sources (RF-2)
    st = os.stat(after_resolved)
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    run_id = (agent_run or f"rev_agent_{uuid4().hex[:12]}") if actor_kind == "agent" else None

    new_pages = [
        {
            "id": f"rf_p_{i}",
            "source": "R",
            "index": i,
            "rotate": 0,
            "w": page_sizes[i][0],
            "h": page_sizes[i][1],
        }
        for i in range(after_page_count)
    ]
    new_sources = [
        {
            "id": "R",
            "path": str(after_resolved),
            "name": after_resolved.name,
            "nPages": after_page_count,
            "kind": "pdf",
            "fingerprint": {
                "sha256": cur_after_sha,
                "size": int(st.st_size),
                "mtime_ns": int(st.st_mtime_ns),
            },
            "outline": [],
        }
    ]

    # RF-15: Preserve ORIGINAL agent attribution whoever applies the item!
    def _prov_for(payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("by") == "agent" and payload.get("run"):
            return {"by": "agent", "run": str(payload["run"])}
        if actor_kind == "agent":
            return {"by": "agent", "run": run_id}
        return {}

    seq = 1

    def _next_id(prefix: str) -> str:
        nonlocal seq
        val = f"{prefix}_{seq}"
        seq += 1
        return val

    # Pre-allocate IDs for all selected marks & tapes so reciprocal connector pairs & exception links remap cleanly (RF-16)
    carried_mark_ids: dict[str, str] = {}
    carried_tape_ids: dict[str, str] = {}
    for item in selected_items:
        p = item.get("payload") or {}
        if item["kind"] == "mark" and p.get("id"):
            carried_mark_ids[str(p["id"])] = _next_id("mk")
        elif item["kind"] == "tape" and p.get("id"):
            carried_tape_ids[str(p["id"])] = _next_id("tp")

    new_bookmarks: list[dict[str, Any]] = []
    export_bookmarks: list[dict[str, Any]] = []
    new_marks: list[dict[str, Any]] = []
    new_links: list[dict[str, Any]] = []
    export_links: list[dict[str, Any]] = []
    new_tapes: list[dict[str, Any]] = []
    new_shapes: list[dict[str, Any]] = []
    new_graphic_stamps: list[dict[str, Any]] = []
    new_graphic_assets: dict[str, Any] = {}
    new_legend: dict[str, str] | None = None
    new_stamps: list[str] | None = None
    new_exceptions: list[dict[str, Any]] = []
    new_annotations: list[dict[str, Any]] = []

    for item in selected_items:
        kind = str(item["kind"])
        payload = item.get("payload") or {}
        if kind == "graphic_stamp":
            gs = dict(payload.get("stamp") or {})
            asset = payload.get("asset")
            aid = str(gs.get("assetId", ""))
            if not gs or not isinstance(asset, dict) or not aid:
                raise RevisionInputError("MISSING_GRAPHIC_ASSET", f"Graphic stamp {item['itemId']} lacks asset bytes.")
            new_graphic_stamps.append({
                "label": str(gs["label"]),
                "meaning": str(gs["meaning"]),
                "assetId": aid,
            })
            new_graphic_assets[aid] = asset
            continue
        if kind == "legend":
            if isinstance(payload, dict) and payload:
                new_legend = {str(k).strip(): str(v)[:120] for k, v in payload.items() if str(k).strip()}
            continue
        if kind == "stamps":
            if isinstance(payload, list) and payload:
                new_stamps = [str(s) for s in payload if isinstance(s, str) and s.strip()]
            continue

        pg_id = f"rf_p_{int(item['afterPage'])}"
        if kind == "bookmark":
            bm_id = _next_id("bm")
            bm_obj: dict[str, Any] = {
                "id": bm_id,
                "page": pg_id,
                "title": str(payload.get("title", item["label"])),
                "depth": int(payload.get("depth", 0)),
                **_prov_for(payload),
            }
            if payload.get("section") is True:
                bm_obj["section"] = True
            new_bookmarks.append(bm_obj)
            export_bookmarks.append({"title": bm_obj["title"], "page": pg_id, "children": []})
        elif kind == "mark":
            old_id = str(payload.get("id", ""))
            mk_id = carried_mark_ids.get(old_id) or _next_id("mk")
            pt = item["afterPoint"]
            nx, ny = float(pt[0]), float(pt[1])
            mk_kind = str(payload.get("kind", "tick"))
            sz = max(10.0, min(72.0, float(payload.get("size", 24))))
            mk_obj: dict[str, Any] = {
                "id": mk_id,
                "page": pg_id,
                "kind": mk_kind,
                "nx": nx,
                "ny": ny,
                "size": sz,
                "author": str(payload.get("author", "")),
                "created": str(payload.get("created") or now_iso),
                **_prov_for(payload),
            }
            for opt_key in ("text", "date", "note", "meaning", "assetId"):
                if payload.get(opt_key) is not None:
                    mk_obj[opt_key] = payload[opt_key]
            # RF-16: Remap refTarget & reciprocal peerMarkId when both ends carry!
            if payload.get("refTarget") is not None:
                remapped_rt = old_page_id_to_new.get(str(payload["refTarget"]))
                if remapped_rt:
                    mk_obj["refTarget"] = remapped_rt
            if payload.get("peerMarkId") is not None:
                remapped_peer = carried_mark_ids.get(str(payload["peerMarkId"]))
                if remapped_peer and remapped_peer != mk_id:
                    mk_obj["peerMarkId"] = remapped_peer
            if mk_kind == "graphic":
                aid = str(mk_obj.get("assetId", ""))
                if aid not in new_graphic_assets and aid in prior_graphic_assets:
                    new_graphic_assets[aid] = prior_graphic_assets[aid]
                if aid not in new_graphic_assets:
                    raise RevisionInputError("MISSING_GRAPHIC_ASSET", f"Graphic mark {item['itemId']} lacks asset bytes.")
            new_marks.append(mk_obj)
            new_annotations.append({
                "kind": mk_kind,
                "page": pg_id,
                "nx": nx,
                "ny": ny,
                "size": sz,
                **({k: mk_obj[k] for k in ("text", "date", "note", "meaning", "assetId", "author", "by", "run") if k in mk_obj}),
            })
        elif kind == "link":
            lk_id = _next_id("lk")
            tgt_id = f"rf_p_{int(item['targetAfterPage'])}"
            rect = [float(v) for v in item["afterRect"]]
            lk_obj: dict[str, Any] = {
                "id": lk_id,
                "page": pg_id,
                "target": tgt_id,
                "rect": rect,
                "created": str(payload.get("created") or now_iso),
                **_prov_for(payload),
            }
            if payload.get("label") is not None:
                lk_obj["label"] = str(payload["label"])
            # RF-16: Remap connector mark IDs only when BOTH endpoints were carried!
            old_from = payload.get("connectorFromMarkId")
            old_to = payload.get("connectorToMarkId")
            if old_from and old_to:
                nf = carried_mark_ids.get(str(old_from))
                nt = carried_mark_ids.get(str(old_to))
                if nf and nt and nf != nt:
                    lk_obj["connectorFromMarkId"] = nf
                    lk_obj["connectorToMarkId"] = nt
            new_links.append(lk_obj)
            export_links.append({
                "page": pg_id,
                "target_page": tgt_id,
                "rect_n": rect,
            })
        elif kind == "tape":
            old_id = str(payload.get("id", ""))
            tp_id = carried_tape_ids.get(old_id) or _next_id("tp")
            pt = item["afterPoint"]
            nx, ny = float(pt[0]), float(pt[1])
            clean_entries: list[dict[str, Any]] = []
            for e in payload.get("entries") or []:
                if not isinstance(e, dict):
                    continue
                op = str(e.get("op", "+"))
                if op not in _VALID_TAPE_OPS:
                    continue
                val = e.get("value")
                if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
                    continue
                ce: dict[str, Any] = {"value": float(val), "op": op}
                if e.get("note") is not None:
                    ce["note"] = str(e["note"])
                if e.get("addedBy") == "agent":
                    ce["addedBy"] = "agent"
                clean_entries.append(ce)
            tp_obj: dict[str, Any] = {
                "id": tp_id,
                "page": pg_id,
                "nx": nx,
                "ny": ny,
                "entries": clean_entries,
                "created": str(payload.get("created") or now_iso),
                **_prov_for(payload),
            }
            if payload.get("title") is not None:
                tp_obj["title"] = str(payload["title"])[:28]
            if payload.get("author") is not None:
                tp_obj["author"] = str(payload["author"])
            if isinstance(payload.get("size"), (int, float)) and 6 <= float(payload["size"]) <= 18:
                tp_obj["size"] = float(payload["size"])
            if isinstance(payload.get("section"), int) and not isinstance(payload.get("section"), bool):
                tp_obj["section"] = payload["section"]
            if isinstance(payload.get("footing"), dict):
                ft = payload["footing"]
                if (
                    isinstance(ft.get("expectedCents"), int) and not isinstance(ft.get("expectedCents"), bool)
                    and isinstance(ft.get("toleranceCents"), int) and not isinstance(ft.get("toleranceCents"), bool)
                    and ft["toleranceCents"] >= 0
                ):
                    tp_obj["footing"] = {
                        "expectedCents": ft["expectedCents"],
                        "toleranceCents": ft["toleranceCents"],
                    }
            new_tapes.append(tp_obj)
            new_annotations.append({
                "kind": "tape",
                "page": pg_id,
                "nx": nx,
                "ny": ny,
                "lines": _format_tape_lines(tp_obj),
                "tape": tp_obj,
                "author": tp_obj.get("author", ""),
                **({k: tp_obj[k] for k in ("by", "run", "size") if k in tp_obj}),
            })
        elif kind == "shape":
            sh_id = _next_id("sh")
            p1 = item["afterPoint"]
            p2 = item["afterPoint2"]
            sh_kind = str(payload.get("kind", "rect"))
            sh_color = str(payload.get("color", "red"))
            if sh_color not in _VALID_SHAPE_COLORS:
                sh_color = "red"
            sh_width = max(0.5, min(8.0, float(payload.get("width", 1.5))))
            sh_obj: dict[str, Any] = {
                "id": sh_id,
                "page": pg_id,
                "kind": sh_kind,
                "nx": float(p1[0]),
                "ny": float(p1[1]),
                "nx2": float(p2[0]),
                "ny2": float(p2[1]),
                "color": sh_color,
                "width": sh_width,
                "created": str(payload.get("created") or now_iso),
                **_prov_for(payload),
            }
            for opt_key in ("text", "author", "note"):
                if payload.get(opt_key) is not None:
                    sh_obj[opt_key] = str(payload[opt_key])
            new_shapes.append(sh_obj)
            new_annotations.append({
                "kind": sh_kind,
                "page": pg_id,
                "nx": sh_obj["nx"],
                "ny": sh_obj["ny"],
                "nx2": sh_obj["nx2"],
                "ny2": sh_obj["ny2"],
                "color": sh_color,
                "width": sh_width,
                **({k: sh_obj[k] for k in ("text", "author", "note", "by", "run") if k in sh_obj}),
            })

    # Pass 2: open footing exceptions — RF-1 (no disposition/proposals), RF-15 (keep original agent actor/run), RF-16 (carry valid followUps)
    for item in selected_items:
        if item["kind"] != "footing_exception":
            continue
        payload = item.get("payload") or {}
        if payload.get("disposition") is not None:
            raise RevisionInputError(
                "ITEM_NOT_ELIGIBLE",
                f"Exception {item['itemId']} carries a prior disposition and cannot transfer.",
            )
        pg_id = f"rf_p_{int(item['afterPage'])}"
        exc_id = _next_id("fx")
        # RF-15: Preserve original agent attribution whoever applies!
        if payload.get("actor") == "agent" and payload.get("run"):
            exc_actor = "agent"
            exc_run: str | None = str(payload["run"])
        elif actor_kind == "agent":
            exc_actor = "agent"
            exc_run = run_id
        else:
            exc_actor = "human"
            exc_run = None
        # RF-16: Carry valid followUps strictly matching followUpSchema
        carried_fus = [
            {
                "actor": fu["actor"],
                **({"run": str(fu["run"])} if fu["actor"] == "agent" else {}),
                "reason": str(fu["reason"]).strip(),
                "by": str(fu["by"]).strip(),
                "at": str(fu["at"]).strip(),
            }
            for fu in (payload.get("followUps") or [])
            if _valid_followup(fu)
        ]
        exc_obj: dict[str, Any] = {
            "id": exc_id,
            "page": pg_id,
            "detail": str(payload.get("detail") or item["label"]).strip() or "Open footing exception",
            "created": str(payload.get("created") or now_iso),
            "actor": exc_actor,
            "followUps": carried_fus,
        }
        if exc_run is not None:
            exc_obj["run"] = exc_run
        if payload.get("author") is not None:
            exc_obj["author"] = str(payload["author"])
        if payload.get("tapeId") in carried_tape_ids:
            exc_obj["tapeId"] = carried_tape_ids[payload["tapeId"]]
        if payload.get("markId") in carried_mark_ids:
            exc_obj["markId"] = carried_mark_ids[payload["markId"]]
        new_exceptions.append(exc_obj)

    written_total = (
        len(new_bookmarks)
        + len(new_marks)
        + len(new_links)
        + len(new_tapes)
        + len(new_shapes)
        + len(new_graphic_stamps)
        + (1 if new_legend else 0)
        + (1 if new_stamps else 0)
        + len(new_exceptions)
    )

    session_obj: dict[str, Any] = {
        "formatVersion": 12,
        "sources": new_sources,
        "pages": new_pages,
        "seq": seq,
    }
    if new_bookmarks:
        session_obj["bookmarks"] = new_bookmarks
    if new_marks:
        session_obj["marks"] = new_marks
    if new_links:
        session_obj["links"] = new_links
    if new_tapes:
        session_obj["tapes"] = new_tapes
    if new_shapes:
        session_obj["shapes"] = new_shapes
    if new_graphic_stamps:
        session_obj["graphicStamps"] = new_graphic_stamps
    if new_graphic_assets:
        session_obj["graphicAssets"] = new_graphic_assets
    if new_legend:
        session_obj["legend"] = new_legend
    if new_stamps:
        session_obj["stamps"] = new_stamps
    if new_exceptions:
        session_obj["footingExceptions"] = new_exceptions
    if actor_kind == "agent":
        session_obj["journal"] = [
            {
                "id": _next_id("j"),
                "at": now_iso,
                "by": "agent",
                "run": run_id,
                "action": "revision_rollforward",
                "what": f"Rolled forward {written_total} selected item(s) onto {after_resolved.name}.",
            }
        ]
        session_obj["seq"] = seq

    spec: dict[str, Any] = {
        "sources": {"R": str(after_resolved)},
        "pages": new_pages,
        "bookmarks": export_bookmarks,
        "annotations": new_annotations,
        "links": export_links,
        "flatten": False,
        "session": session_obj,
        "output": str(dest),
    }
    if new_graphic_assets:
        spec["graphicAssets"] = new_graphic_assets

    binder_mod.export_binder(spec)

    # Verify reopen through the existing binder reader!
    with pikepdf.open(str(dest)) as reopened_pdf:
        reopened = session_store.read_session(reopened_pdf)
    if not reopened or not reopened.get("session"):
        raise RevisionInputError("REOPEN_VERIFY_FAILED", "Exported rollforward binder could not be reopened.")

    return {
        "outputPath": str(dest),
        "outputSha256": read_pdf_snapshot(str(dest), operation="Rollforward output hash")[1],
        "transferredCount": written_total,
        "transferredBookmarks": len(new_bookmarks),
        "transferredMarks": len(new_marks),
        "transferredLinks": len(new_links),
        "transferredTapes": len(new_tapes),
        "transferredShapes": len(new_shapes),
        "transferredGraphicStamps": len(new_graphic_stamps),
        "transferredLegend": bool(new_legend),
        "preservedOpenExceptions": len(new_exceptions),
        "agentRun": run_id,
        "reopenVerified": True,
    }
